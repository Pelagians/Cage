"""Signed, seed-free transitions bound to the installed generation ledger."""
import re

from runtime import desktop_launch as cage

RECOVERY = "cage.flatpak-recovery/v1"


def validate_transition(destination, source=None):
    """The reviewer sees two seed-free launch contracts, never local state."""
    updates = cage.validate_update_policy(destination["desktop"]["updates"])
    if set(updates) != {"profile", "settings", "documents"} or "seedDigest" in destination:
        raise cage.DesktopError("expected a seed-free migration contract")
    for contract in (destination,) if source is None else (destination, source):
        target = contract["target"]
        if (not re.fullmatch("[0-9a-f]{64}", contract["constructionDigest"])
                or not re.fullmatch("[0-9a-f]{64}", contract.get("payloadSha256", ""))
                or not re.fullmatch("[0-9a-f]{64}", target["commit"])
                or not re.fullmatch(r"[A-Za-z0-9._-]+/x86_64/[A-Za-z0-9._-]+", target["flatpakRef"])):
            raise cage.DesktopError("expected exact construction and deployment")
    if source is not None:
        # An application-only release needs its own signed edge. Never combine
        # an application change with a runtime migration.
        if source["target"] == destination["target"]:
            app = destination["application"]
            if (dict(source, constructionDigest=destination["constructionDigest"],
                     payloadSha256=destination["payloadSha256"],
                     application=dict(source["application"], version=app["version"])) != destination
                    or source["application"] == app or source["constructionDigest"] == destination["constructionDigest"]):
                raise cage.DesktopError("invalid application-only update")
            return
        target = source["target"]
        changes = {"version", "wineVersionOutput", "commit", "flatpakRef"}
        if (set(target) != set(destination["target"])
                or dict(source, target=destination["target"],
                        constructionDigest=destination["constructionDigest"]) != destination
                or any(target[k] != v for k, v in destination["target"].items() if k not in changes)
                or target["commit"] == destination["target"]["commit"]
                or source["constructionDigest"] == destination["constructionDigest"]):
            raise cage.DesktopError("expected a runtime-only transition")


def recovery_approval(destination, ancestors, commits):
    """Each release signs its ordered seed-free predecessors and one exact destination."""
    if not isinstance(ancestors, list):
        raise cage.DesktopError("invalid signed migration path")
    contracts = [*ancestors, destination]
    if len({c["constructionDigest"] for c in contracts}) != len(contracts):
        raise cage.DesktopError("repeated migration deployment")
    for i, contract in enumerate(contracts):
        validate_transition(contract, contracts[i - 1] if i else None)
    if (not isinstance(commits, list) or len(commits) != len(ancestors)
            or any(not isinstance(c, str) or not re.fullmatch("[0-9a-f]{64}", c) for c in commits)
            or len(set(commits)) != len(commits)):
        raise cage.DesktopError("expected one unique app commit per predecessor")
    return dict(schemaVersion=RECOVERY, ancestors=ancestors, appCommits=commits,
                destination=cage.digest_json(destination),
                constructionDigest=destination["constructionDigest"], updates=destination["desktop"]["updates"])


def lineage(record):
    """Replay committed entries only. A rollback copies its logical parent into a new prefix."""
    entries = record["generations"]
    if (not entries or entries[0]["prefix"] != "prefix" or entries[0].get("action")
            or len({g["prefix"] for g in entries}) != len(entries)
            or record["active"] != entries[-1]["prefix"]
            or record["previous"] != (entries[-2]["prefix"] if len(entries) > 1 else None)):
        raise cage.DesktopError("inconsistent migration history")
    path = [entries[0]]
    for g in entries[1:]:
        if g.get("action") == "update":
            expected = {"from": path[-1]["identity"], "toRuntimeDigest": g["identity"]["runtimeDigest"]}
            if expected["from"]["runtimeDigest"] == expected["toRuntimeDigest"]:
                expected = None
            if g.get("runtimeMigration") != expected:
                raise cage.DesktopError("broken migration link")
            path.append(g)
        elif (g.get("action") == "rollback" and len(path) > 1 and "runtimeMigration" not in g
              and g["identity"] == path[-2]["identity"]):
            path[-2:] = [g]
        else:
            raise cage.DesktopError("invalid rollback history")
    return path


def bind_chain(destination, ancestors, receipt, record, action):
    """Rebuild each v1 contract including its installation-specific incoming rule."""
    path = lineage(record)
    if action == "rollback":
        path = path[:-1]
    if (action not in {"update", "launch", "rollback"} or not path
            or len(path) != len(ancestors) + (action != "update")):
        raise cage.DesktopError("wrong migration step")
    first = ancestors[0] if ancestors else destination
    if receipt != dict(constructionDigest=first["constructionDigest"], identity=path[0]["identity"]):
        raise cage.DesktopError("wrong chain origin")
    previous = None
    for i, contract in enumerate([*ancestors, destination]):
        if previous is not None and previous["target"] != contract["target"]:
            rule = cage.runtime_migration_rule(previous, dict(contract, seedDigest=None))
            desktop = contract["desktop"]
            updates = dict(desktop["updates"], runtimeMigrations=[rule])
            contract = dict(contract, desktop=dict(desktop, updates=updates))
        if i == len(path):  # Only the new seed is unknown.
            return contract, path[-1]
        generation = path[i]
        previous = dict(contract, seedDigest=generation["identity"]["seedDigest"])
        bare_origin = (len(record["generations"]) == 1 and action == "launch"
                       and set(generation) == {"prefix", "identity"})
        if (cage.plan_identity(previous) != generation["identity"]
                or (not bare_origin and (generation.get("application") != contract["application"]
                    or generation.get("profile") != contract["desktop"]["updates"]["profile"]))):
            raise cage.DesktopError("unverified migration history")
    return previous, path[-1]


def recovery_path(destination, policy, tip, receipt, record):
    """Called under the lock after verifying the signed policy and mounted tip."""
    ancestors, commits = policy["ancestors"], policy["appCommits"]
    if (policy != recovery_approval(destination, ancestors, commits)
            or not re.fullmatch("[0-9a-f]{64}", tip) or tip in commits):
        raise cage.DesktopError("invalid recovery target")
    contracts = [*ancestors, destination]
    index = len(lineage(record)) - 1
    if index >= len(contracts):
        raise cage.DesktopError("installed target predates the active generation")
    # Depth alone cannot identify the current release. Rebuild its entire local contract.
    bind_chain(contracts[index], ancestors[:index], receipt, record, "launch")
    result = []
    for i in range(index, len(contracts)):
        contract = contracts[i]
        expected = recovery_approval(contract, ancestors[:i], commits[:i])
        result.append(dict(appCommit=commits[i] if i < len(commits) else tip,
                           runtime=contract["target"]["flatpakRef"],
                           runtimeCommit=contract["target"]["commit"],
                           policyDigest=cage.digest_json(expected)))
    return result


# Desktop delivery. Each alternative is a complete reviewer-approved
# history ending at the mounted release. Never infer A -> C from A -> B -> C.
ROUTES = "cage.flatpak-desktop-routes/v1"


def desktop_routes(destination, routes, *, mandatory=False):
    if not isinstance(routes, list) or not routes:
        raise cage.DesktopError("expected desktop migration routes")
    histories = set()
    for route in routes:
        if route != recovery_approval(destination, route["ancestors"], route["appCommits"]):
            raise cage.DesktopError("unexpected desktop migration route")
        history = (tuple(cage.digest_json(c) for c in route["ancestors"]), tuple(route["appCommits"]))
        if history in histories:
            raise cage.DesktopError("duplicate desktop migration route")
        histories.add(history)
    result = dict(schemaVersion=ROUTES, routes=routes, constructionDigest=destination["constructionDigest"],
                  updates=destination["desktop"]["updates"])
    if mandatory:
        # Exactly one reviewed A -> B -> C, plus fresh B and C histories.
        # An additional A -> C route would make the required step optional.
        by_depth = {len(r["ancestors"]): r for r in routes}
        if (len(routes) != 3 or set(by_depth) != {0, 1, 2}
                or by_depth[2]["ancestors"][1:] != by_depth[1]["ancestors"]
                or by_depth[2]["appCommits"][1:] != by_depth[1]["appCommits"]):
            raise cage.DesktopError("inconsistent mandatory intermediate")
        result["mandatoryIntermediate"] = True
    return result
