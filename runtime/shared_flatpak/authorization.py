"""Signed, seed-free transitions bound to the installed generation ledger."""
import re

from artifact.revisions import revision_fields
from runtime import desktop_launch as cage
from runtime.shared_flatpak import REF

RECOVERY = "cage.flatpak-recovery/v1"


def validate_transition(destination, source=None):
    """The reviewer sees two seed-free launch contracts, never local state."""
    updates = cage.validate_update_policy(destination["desktop"]["updates"])
    if set(updates) != {"profile", "settings", "documents"} or "seedDigest" in destination:
        raise cage.DesktopError("expected a seed-free migration contract")
    if destination["target"].get("launcher") == "umu" and "drive_c/users/*/Documents" in updates["documents"]:
        raise cage.DesktopError("Proton does not support a shared Documents folder")
    for contract in (destination,) if source is None else (destination, source):
        target = contract["target"]
        app = contract["application"]
        fields = revision_fields(app)
        if set(app) != {"name", "version", *fields}:
            raise cage.DesktopError("unexpected application identity")
        if (not re.fullmatch("[0-9a-f]{64}", contract["constructionDigest"])
                or not re.fullmatch("[0-9a-f]{64}", contract.get("payloadSha256", ""))
                or not re.fullmatch("[0-9a-f]{64}", target["commit"])
                or not REF.fullmatch(target["flatpakRef"])):
            raise cage.DesktopError("expected exact construction and deployment")
    if source is not None:
        # An application-only release needs its own signed edge. Never combine
        # an application change with a runtime migration.
        if source["target"] == destination["target"]:
            old, new = source["application"], destination["application"]
            expected = dict(source, constructionDigest=destination["constructionDigest"],
                            payloadSha256=destination["payloadSha256"], application=new)
            if "appRevision" not in old and "appRevision" in new:
                # Only an exact signed legacy edge can introduce the new metadata.
                if "activation" in destination:
                    expected["activation"] = destination["activation"]
            elif "appRevision" in old and "appRevision" not in new:
                raise cage.DesktopError("cannot drop application revision")
            if (expected != destination or old["name"] != new["name"]
                    or source["constructionDigest"] == destination["constructionDigest"]):
                raise cage.DesktopError("invalid application-only update")
            if old["version"] == new["version"]:
                if ("appRevision" not in new or new["appRevision"] <= old.get("appRevision", 0)
                        or new["inputsSha256"] == old.get("inputsSha256")
                        or "appRevision" not in old and new["appRevision"] != 1):
                    raise cage.DesktopError("invalid application-only revision update")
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


def deployed(generation):
    """Only the deployment moves on reuse. The generation retains its construction identity."""
    return generation.get("deployment", generation)


def incoming(parent, identity):
    source = deployed(parent)["identity"]
    if source["runtimeDigest"] != identity["runtimeDigest"]:
        return {"from": source, "toRuntimeDigest": identity["runtimeDigest"]}


def lineage(record):
    """Replay committed entries only. A rollback copies its logical parent into a new prefix."""
    entries = record["generations"]
    if (not entries or entries[0]["prefix"] != "prefix" or entries[0].get("action") or "appCommit" in entries[0]
            or len({g["prefix"] for g in entries}) != len(entries)
            or record["active"] != entries[-1]["prefix"]
            or record["previous"] != (entries[-2]["prefix"] if len(entries) > 1 else None)):
        raise cage.DesktopError("inconsistent migration history")
    path = [entries[0]]
    for g in entries[1:]:
        if g.get("action") == "update":
            if g.get("runtimeMigration") != incoming(path[-1], g["identity"]):
                raise cage.DesktopError("broken migration link")
            path.append(g)
        elif (g.get("action") == "rollback" and len(path) > 1 and "runtimeMigration" not in g
              and g["identity"] == path[-2]["identity"]):
            path[-2:] = [g]
        else:
            raise cage.DesktopError("invalid rollback history")
    return path


def deployment_path(record, rollback=False, *, origin=None):
    """A successful compatible launch establishes a new signed route origin, not a new prefix."""
    path = lineage(record)
    end = len(path) - int(rollback)
    for i in range(len(path) - 1, -1, -1):
        if "deployment" in path[i]:
            value = path[i]["deployment"].copy()
            proof = value.pop("historyDigest", None)
            if origin is None or proof != _provenance(record, origin, path[i], value):
                raise cage.DesktopError("changed deployment history")
            if i < end:
                return path[i:end]
    return path[:end]


def _provenance(record, origin, entry, deployment):
    # Local consistency check, not a signature. Include the original receipt and all
    # physical parents even when the signed route now begins at a reused deployment.
    index = record["generations"].index(entry)
    base = {k: v for k, v in entry.items() if k != "deployment"}
    return cage.digest_json([origin, record["generations"][:index], base, deployment])


def remember(record, origin, deployment):
    entry = cage._generation(record, record["active"])
    value = {k: v for k, v in deployment.items() if k != "historyDigest"}
    entry["deployment"] = dict(value, historyDigest=_provenance(record, origin, entry, value))


def physical(contract, generation):
    """Restore the two fields a signed same-recipe platform rebuild may change."""
    if "deployment" not in generation:
        return contract
    saved = generation["deployment"]
    return dict(contract, target=dict(contract["target"], commit=saved["builtCommit"]),
                constructionDigest=saved["builtDigest"])


def validate_origin(receipt, record):
    if (not receipt or set(receipt) != {"identity", "constructionDigest", "appCommit"}
            or receipt["identity"] != record["generations"][0]["identity"]
            or not all(isinstance(receipt[k], str) and re.fullmatch("[a-f0-9]{64}", receipt[k])
                       for k in ("constructionDigest", "appCommit"))):
        raise cage.DesktopError("missing or inconsistent construction origin")


def _verify_origin(first, receipt, record, start):
    origin = record["generations"][0]
    if receipt.get("identity") != origin["identity"] or set(receipt) != {"identity", "constructionDigest"}:
        raise cage.DesktopError("wrong chain origin")
    original = first
    if "deployment" in start:
        # Reconstruct the immutable physical contract independently of the
        # logical deployment. Rollback copies the same marker and seed.
        original = dict(physical(first, start), seedDigest=start["identity"]["seedDigest"])
        built = next(g for g in record["generations"] if g["identity"] == start["identity"])
        if "runtimeMigration" in built:
            desktop = original["desktop"]
            original["desktop"] = dict(desktop, updates=dict(desktop["updates"],
                                                            runtimeMigrations=[built["runtimeMigration"]]))
        if cage.plan_identity(original) != start["identity"]:
            raise cage.DesktopError("wrong reused generation")
    if start["identity"] == origin["identity"] and receipt["constructionDigest"] != original["constructionDigest"]:
        raise cage.DesktopError("wrong chain origin")


def bind_chain(destination, ancestors, receipt, record, action, *, path=None):
    """Rebuild each contract with its local seed and exact incoming migration."""
    if path is None:
        path = deployment_path(record, action == "rollback")
    if (action not in {"update", "launch", "rollback"} or not path
            or len(path) != len(ancestors) + (action != "update")):
        raise cage.DesktopError("wrong migration step")
    _verify_origin(ancestors[0] if ancestors else destination, receipt, record, path[0])
    previous = None
    for i, contract in enumerate([*ancestors, destination]):
        if previous is not None and previous["target"] != contract["target"]:
            rule = cage.runtime_migration_rule(previous, dict(contract, seedDigest=None))
            desktop = contract["desktop"]
            updates = dict(desktop["updates"], runtimeMigrations=[rule])
            contract = dict(contract, desktop=dict(desktop, updates=updates))
        if i == len(path):
            return contract, path[-1]
        generation = path[i]
        previous = dict(contract, seedDigest=generation["identity"]["seedDigest"])
        bare_origin = (len(record["generations"]) == 1 and action == "launch"
                       and set(generation) == {"prefix", "identity"})
        if not bare_origin:
            revision_fields(generation.get("application", {}))
        if (cage.plan_identity(previous) != deployed(generation)["identity"]
                or (not bare_origin and (generation.get("application") != contract["application"]
                    or generation.get("profile") != contract["desktop"]["updates"]["profile"]))):
            raise cage.DesktopError("unverified migration history")
    return previous, path[-1]


# Desktop delivery. Each alternative is a complete reviewer-approved
# history ending at the mounted release. Never infer A -> C from A -> B -> C.
ROUTES = "cage.flatpak-desktop-routes/v1"


def desktop_routes(destination, routes, *, mandatory=False):
    if not isinstance(routes, list):
        raise cage.DesktopError("expected desktop migration routes")
    histories = [(r["ancestors"], r["appCommits"]) for r in routes]
    result = compile_routes(destination, histories, mandatory=mandatory)
    if routes != result["routes"]:
        raise cage.DesktopError("unexpected desktop migration route")
    return result


def compile_routes(destination, histories, *, mandatory=False):
    routes = [recovery_approval(destination, ancestors, commits) for ancestors, commits in histories]
    if not routes:
        raise cage.DesktopError("expected desktop migration routes")
    seen = set()
    for route in routes:
        history = (tuple(cage.digest_json(c) for c in route["ancestors"]), tuple(route["appCommits"]))
        if history in seen:
            raise cage.DesktopError("duplicate desktop migration route")
        seen.add(history)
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
