"""Signed deployment paths and local receipts for shared Wine runtimes."""
from copy import deepcopy
import json

import pytest

from runtime import desktop_launch as cage
from runtime.shared_flatpak import authorization as auth
from runtime.shared_flatpak.launch import _select
from runtime.shared_flatpak import policy as recovery


def contract(version, digit):
    return dict(format="flatpak", state=dict(managerVersion=1), constructionDigest=digit * 64, payloadSha256="e" * 64,
                application=dict(name="portable", version="1"), launch=dict(entrypoint="C:/portable.exe"),
                desktop=dict(id="org.example.Portable", updates=dict(profile="portable/v1",
                                                                     settings=[], documents=[])),
                target=dict(provider="wine", version=version, architecture="x86_64",
                            flatpakRef="org.example.Wine/x86_64/" + version, commit=digit * 64))


OLD = contract("11", "a")
NEW = contract("11.21", "b")


def local(seed):
    identity = cage.plan_identity(dict(OLD, seedDigest=seed * 64))
    return (dict(constructionDigest=OLD["constructionDigest"], identity=identity),
            dict(identity=identity, application=OLD["application"], profile="portable/v1"))


def bind_first(destination, old, receipt, generation):
    record = dict(active="prefix", previous=None, generations=[dict(generation, prefix="prefix")])
    return auth.bind_chain(destination, [old], receipt, record, "update")[0]


def test_same_approval_reconstructs_two_distinct_exact_edges():
    approval = auth.recovery_approval(NEW, [OLD], ["1"*64])
    untouched = deepcopy(approval)
    assert approval["destination"] == cage.digest_json(NEW)
    for seed, other in (("1", "2"), ("2", "1")):
        receipt, generation = local(seed)
        bound = bind_first(NEW, approval["ancestors"][0], receipt, generation)
        launch = dict(bound, seedDigest="c" * 64)
        edge = cage.validate_runtime_update(dict(OLD, seedDigest=seed * 64), launch)
        assert edge == {"from": generation["identity"], "toRuntimeDigest": cage.digest_json(NEW["target"])}
        with pytest.raises(cage.DesktopError):
            cage.validate_runtime_update(dict(OLD, seedDigest=other * 64), launch)
        with pytest.raises(cage.DesktopError):
            bind_first(NEW, OLD, local(other)[0], generation)
    assert approval == untouched


@pytest.mark.parametrize("field", ["seedDigest", "contractDigest", "runtimeDigest", "schemaVersion"])
def test_matching_edited_markers_cannot_replace_verified_contract(field):
    receipt, generation = local("1")
    # Even editing both copies cannot preserve the original contract.
    receipt["identity"][field] = "f" * 64
    with pytest.raises(cage.DesktopError):
        bind_first(NEW, OLD, receipt, generation)


@pytest.mark.parametrize("field", ["application", "profile", "constructionDigest", "extra"])
def test_refuse_wrong_origin_or_generation_metadata(field):
    receipt, generation = local("1")
    (generation if field in {"application", "profile"} else receipt)[field] = "wrong"
    with pytest.raises(cage.DesktopError):
        bind_first(NEW, OLD, receipt, generation)


@pytest.mark.parametrize("path", ["application.version", "desktop.id", "desktop.updates.profile",
                                  "desktop.updates.documents", "target.architecture", "target.provider",
                                  "launch.entrypoint", "target.commit", "constructionDigest", "seedDigest"])
def test_reject_unscoped_or_combined_source_changes(path):
    prior = deepcopy(OLD)
    node = prior
    *parents, key = path.split(".")
    for name in parents:
        node = node[name]
    node[key] = "*"
    with pytest.raises(cage.DesktopError):
        auth.validate_transition(NEW, prior)


def test_reject_same_version_and_prebound_grants():
    with pytest.raises(cage.DesktopError):
        auth.validate_transition(NEW, NEW)
    target = deepcopy(NEW)
    target["desktop"]["updates"]["runtimeMigrations"] = []
    with pytest.raises(cage.DesktopError):
        auth.validate_transition(target, OLD)


LAST = contract("11.22", "c")


def history(seed="1", depth=3):
    receipt, start = local(seed)
    start.update(prefix="prefix")
    record = dict(active="prefix", previous=None, generations=[start])
    steps = ((NEW, [OLD]), (LAST, [OLD, NEW]))
    for i, (target, ancestors) in enumerate(steps[:depth-1], 1):
        plan, parent = auth.bind_chain(target, ancestors, receipt, record, "update")
        plan["seedDigest"] = str(i + 1) * 64
        entry = dict(prefix=f"generations/{i:032x}", action="update", identity=cage.plan_identity(plan),
                     runtimeMigration=plan["desktop"]["updates"]["runtimeMigrations"][0],
                     profile=start["profile"], application=start["application"])
        assert entry["runtimeMigration"]["from"] == parent["identity"]
        record.update(active=entry["prefix"], previous=parent["prefix"])
        record["generations"].append(entry)
    return receipt, record


def review(destination, ancestors):
    return auth.recovery_approval(destination, ancestors, [str(i)*64 for i in range(len(ancestors))])


def test_rebind_second_hop_and_rollback_twice():
    receipt, record = history()
    other_receipt, other = history("4")
    assert receipt != other_receipt
    assert record["generations"][-1]["identity"] != other["generations"][-1]["identity"]
    signed = review(LAST, [OLD, NEW])
    assert "seedDigest" not in str(signed) and "runtimeMigrations" not in str(signed)
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(LAST, [OLD, NEW], other_receipt, record, "launch")
    for i, (target, ancestors) in enumerate(((NEW, [OLD]), (OLD, [])), 3):
        plan, parent = auth.bind_chain(target, ancestors, receipt, record, "rollback")
        assert parent == record["generations"][4 - i]
        assert cage.plan_identity(plan) == parent["identity"]
        entry = dict(parent, action="rollback", prefix=f"generations/{i:032x}")
        entry.pop("runtimeMigration", None)
        record.update(previous=record["active"], active=entry["prefix"])
        record["generations"].append(entry)
        assert auth.bind_chain(target, ancestors, receipt, record, "launch")[1] == entry
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(OLD, [], receipt, record, "rollback")
    # The new A copy can start a new branch. The last chronological entry was B.
    assert auth.bind_chain(NEW, [OLD], receipt, record, "update")[1] == entry


@pytest.mark.parametrize("damage", ["missing", "duplicate", "swapped", "parent", "rule", "profile",
                                    "action", "previous", "active", "paired", "changed-contract"])
def test_damaged_chain_is_refused(damage):
    receipt, record = history()
    entries = record["generations"]
    ancestors = [OLD, NEW]
    if damage == "missing":
        entries.pop(0)
    if damage == "duplicate":
        entries[1]["prefix"] = entries[0]["prefix"]
    if damage == "swapped":
        entries[0], entries[1] = entries[1], entries[0]
    if damage == "parent":
        entries[1]["runtimeMigration"]["from"] = history("4")[0]["identity"]
    if damage == "rule":
        entries[2]["runtimeMigration"]["toRuntimeDigest"] = "a" * 64
    if damage == "profile":
        entries[1]["profile"] = "other/v1"
    if damage == "action":
        entries[1]["action"] = "rollback"
    if damage in {"active", "previous"}:
        record[damage] = "prefix"
    if damage == "paired":
        # Rewrite both the middle identity and its copy in the next edge.
        entries[1]["identity"]["contractDigest"] = "e" * 64
        entries[2]["runtimeMigration"]["from"] = entries[1]["identity"]
    if damage == "changed-contract":
        ancestors[1] = dict(NEW, constructionDigest="f" * 64)
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(LAST, ancestors, receipt, record, "launch")


def test_no_replay_shortcut_or_cycle():
    receipt, record = history()
    with pytest.raises(cage.DesktopError):
        review(OLD, [OLD, NEW])
    with pytest.raises(cage.DesktopError):
        review(LAST, [OLD, dict(NEW, application=dict(name="other", version="1"))])
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(OLD, [], receipt, record, "rollback")
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(LAST, [OLD, NEW], receipt, record, "update")
    assert review(LAST, [OLD, NEW]) != review(LAST, [OLD])


def test_default_rollback_stays_on_previous_and_explicit_source_requires_exact_match(tmp_path):
    _, record = history()
    record["schemaVersion"] = "cage.desktop-generations/v1"
    document = "drive_c/users/Public/Documents/Local48.txt"
    for g in record["generations"]:
        prefix = tmp_path / g["prefix"]
        (prefix / document).parent.mkdir(parents=True)
        (prefix / document).write_text(g["prefix"])
        (prefix / "drive_c/portable.exe").write_text(g["prefix"])
        cage._write_state_record(prefix / ".cage-state.json", g["identity"])
    cage._write_state_record(tmp_path / "state.json", record)
    identity = record["generations"][0]["identity"]
    with cage.lifecycle_lock(tmp_path):
        args = (None, None, tmp_path, identity, OLD, "rollback")
        with pytest.raises(cage.DesktopError, match="previous package"):
            cage.prepare_generation(*args)
        with pytest.raises(cage.DesktopError, match="exact retained"):
            cage.prepare_generation(*args, rollback_source=record["previous"])
        with pytest.raises(cage.DesktopError, match="missing or ambiguous"):
            cage.prepare_generation(*args, rollback_source="../other")
        assert not (tmp_path / "transaction.json").exists()
        trial, pending = cage.prepare_generation(*args, rollback_source="prefix")
        assert json.loads((tmp_path / "transaction.json").read_bytes()) == dict(
            status="preparing", action="rollback", previous=record["active"], candidate=pending["active"])
        assert (trial / "drive_c/portable.exe").read_text() == "prefix"
        # documents=[] keeps each local version with its generation.
        assert (trial / document).read_text() == "prefix"
        (trial / document).write_text("new edit")
        for g in record["generations"]:
            assert (tmp_path / g["prefix"] / document).read_text() == g["prefix"]
        assert pending["previous"] == record["active"]
        assert cage._read_generations(tmp_path) == record


@pytest.mark.parametrize("length", [1, 2, 3])
def test_recovery_selects_missing_steps_from_signed_history(length):
    chain = auth.recovery_approval(LAST, [OLD, NEW], ["1"*64, "2"*64])
    assert "seedDigest" not in str(chain)
    assert chain["ancestors"] == [OLD, NEW] and chain["appCommits"] == ["1"*64, "2"*64]
    assert chain["destination"] == cage.digest_json(LAST)
    for seed in ("1", "7"):
        receipt, record = history(seed, length)
        if length == 1:
            with pytest.raises(recovery.Refusal, match="intermediate release " + "2"*12):
                choose([chain], record, receipt, revoked=False)
        else:
            assert choose([chain], record, receipt) == ("update" if length == 2 else "launch")


@pytest.mark.parametrize("bad", [None, [], ["a" * 64], ["1" * 64] * 2, [None, "2" * 64],
                                 ["*", "2" * 64], ["../elsewhere", "a" * 64], ["1"*64, "2"*64, "3"*64]])
def test_no_missing_repeated_or_symbolic_intermediate(bad):
    with pytest.raises(cage.DesktopError):
        auth.recovery_approval(LAST, [OLD, NEW], bad)


def test_recovery_refuses_stale_tip_and_foreign_or_altered_history():
    receipt, record = history()
    route = auth.recovery_approval(LAST, [OLD, NEW], ["1"*64, "2"*64])
    for wrong in (dict(route, destination="0" * 64), dict(route, unknown=True)):
        with pytest.raises(cage.DesktopError):
            auth.desktop_routes(LAST, [wrong])
    with pytest.raises(cage.DesktopError):
        choose([route], record, receipt, tip="2"*64)
    with pytest.raises(cage.DesktopError):
        choose([route], record, history("8", depth=1)[0])
    stale = auth.recovery_approval(NEW, [OLD], ["1"*64])
    with pytest.raises(cage.DesktopError):
        choose([stale], record, receipt, destination=NEW, tip="2"*64)
    record["generations"][1]["identity"]["contractDigest"] = "e" * 64
    with pytest.raises(cage.DesktopError):
        choose([route], record, receipt)


def test_recovery_after_two_rollbacks_does_not_use_chronological_depth():
    receipt, record = history()
    for i, parent in enumerate(reversed(record["generations"][:2]), start=3):
        restored = dict(parent, prefix=f"generations/{i:032x}", action="rollback",
                        appCommit=str(5-i)*64)
        restored.pop("runtimeMigration", None)
        record.update(previous=record["active"], active=restored["prefix"])
        record["generations"].append(restored)
    route = auth.recovery_approval(LAST, [OLD, NEW], ["1"*64, "2"*64])
    with pytest.raises(recovery.Refusal, match="intermediate release " + "2"*12):
        choose([route], record, receipt, revoked=False)


@pytest.mark.parametrize("seq", [True, False, None, 0, -1, "2", 1.5])
def test_runtime_policy_requires_positive_sequence(seq):
    with pytest.raises(cage.DesktopError):
        recovery.runtime_policy(seq, [], approved={}, retired={})


@pytest.mark.parametrize("revoked", [None, ["*"], ["0" * 63], ["A" * 64], [123],
                                     ["a" * 64] * 2, ["b" * 64, "a" * 64]])
def test_runtime_policy_requires_exact_ordered_commits(revoked):
    with pytest.raises(cage.DesktopError):
        recovery.runtime_policy(1, revoked, approved={}, retired={})


def test_revocations_are_cumulative_scoped_and_idempotent():
    old, head = "a" * 64, "b" * 64
    ref = "org.example.Cage.Wine/x86_64/11.21"
    initial = recovery.runtime_policy(1, [], approved={old: ref, head: ref}, retired={})
    deny = recovery.runtime_policy(2, [old], approved={head: ref}, retired={})
    both = recovery.runtime_policy(3, [old, head], approved={}, retired={})
    recovery.accept_runtime_policy(initial, None)
    recovery.accept_runtime_policy(deny, initial)
    recovery.accept_runtime_policy(deny, deny)
    recovery.accept_runtime_policy(both, deny)
    recovery.require_runtime(deny, ref, head)
    for bad in [initial, recovery.runtime_policy(2, [head], approved={}, retired={}), recovery.runtime_policy(4, [], approved={}, retired={}),
                dict(both, runner="other"), dict(both, schemaVersion="unknown"), dict(both, seed="x")]:
        with pytest.raises(cage.DesktopError):
            recovery.accept_runtime_policy(bad, deny)
    for refused in (old, head):
        with pytest.raises(cage.DesktopError, match="withdrawn"):
            recovery.require_runtime(both, ref, refused)
    with pytest.raises(cage.DesktopError):
        recovery.require_runtime(deny, "other/x86_64/11.21", head)


def choose(routes, record=None, receipt=None, *, destination=LAST, tip="3"*64, revoked=True):
    if record:
        record = deepcopy(record)
        receipt = dict(receipt, appCommit="1" * 64)
        for i, generation in enumerate(record["generations"][1:], 2):
            generation.setdefault("appCommit", str(i) * 64)
    middle = NEW["target"]
    decision = recovery.runtime_policy(1, [middle["commit"]] if revoked else [], retired={},
                                       approved={} if revoked else {middle["commit"]: middle["flatpakRef"]})
    return _select(destination, routes, record, receipt, tip, False, decision)[2]


def test_desktop_routes_require_an_explicit_start_and_an_explicit_jump():
    receipt, record = history()
    chain = auth.recovery_approval(LAST, [OLD, NEW], ["1" * 64, "2" * 64])
    direct = auth.recovery_approval(LAST, [OLD], ["1" * 64])
    fresh = auth.recovery_approval(LAST, [], [])
    assert choose([chain], record, receipt) == "launch"
    assert choose([fresh, chain]) == "initialize"
    with pytest.raises(cage.DesktopError):
        choose([chain, direct])
    receipt, record = history(depth=1)
    with pytest.raises(cage.DesktopError):
        choose([chain, fresh], record, receipt)
    assert choose([chain, fresh, direct], record, receipt) == "update"
    bound, _ = auth.bind_chain(LAST, [OLD], receipt, record, "update")
    bound["seedDigest"] = "f" * 64
    record["generations"].append(dict(prefix="generations/" + "f" * 32, action="update",
        identity=cage.plan_identity(bound), runtimeMigration=bound["desktop"]["updates"]["runtimeMigrations"][0],
        profile="portable/v1", application=LAST["application"]))
    record.update(active=record["generations"][-1]["prefix"], previous="prefix")
    with pytest.raises(cage.DesktopError):
        choose([direct], record, receipt)  # wrong app commit on the same runtime
    record["generations"][-1]["appCommit"] = "3"*64
    assert choose([fresh, direct, chain], record, receipt) == "launch"
    record["generations"][-1]["identity"]["contractDigest"] = "0" * 64
    with pytest.raises(cage.DesktopError):
        choose([direct], record, receipt)


def test_desktop_routes_reject_duplicate_or_mismatched_destinations():
    direct = auth.recovery_approval(LAST, [OLD], ["1" * 64])
    for routes in ([], [direct, direct], [dict(direct, destination="0" * 64)],
                   [auth.recovery_approval(NEW, [], [])]):
        with pytest.raises(cage.DesktopError):
            auth.desktop_routes(LAST, routes)


def test_mandatory_route_forbids_shortcut_and_resumes_at_committed_middle():
    chain = auth.recovery_approval(LAST, [OLD, NEW], ["1" * 64, "2" * 64])
    direct = auth.recovery_approval(LAST, [OLD], ["1" * 64])
    fresh = auth.recovery_approval(LAST, [], [])
    middle = auth.recovery_approval(LAST, [NEW], ["2" * 64])
    routes = [fresh, middle, chain]
    assert auth.desktop_routes(LAST, routes, mandatory=True)["mandatoryIntermediate"]
    assert choose(routes) == "initialize"
    for bad in ([fresh, chain], [*routes, direct], [fresh, direct, chain],
                [fresh, dict(middle, appCommits=["4" * 64]), chain]):
        with pytest.raises(cage.DesktopError):
            auth.desktop_routes(LAST, bad, mandatory=True)
    for depth in (3, 2, 1):
        receipt, record = history(depth=depth)
        if depth == 1:
            with pytest.raises(cage.DesktopError, match="intermediate runtime"):
                choose(routes, record, receipt)
        else:
            assert choose(routes, record, receipt) == ("update" if depth == 2 else "launch")
        with pytest.raises(cage.DesktopError, match="approved recovery"):
            choose([chain], record, dict(receipt, constructionDigest="0"*64), revoked=False)


def test_authorized_origin_after_interruption_before_initial_launch(tmp_path):
    receipt, entry = local("7")
    origin = tmp_path / "prefix"
    (origin / "drive_c").mkdir(parents=True)
    cage._write_state_record(origin / ".cage-state.json", entry["identity"])
    cage._write_state_record(tmp_path / "state.json", entry["identity"])
    policy = auth.recovery_approval(NEW, [OLD], ["1"*64])
    record = cage._read_generations(tmp_path)
    assert auth.bind_chain(OLD, [], receipt, record, "launch")[1]["identity"] == entry["identity"]
    with pytest.raises(cage.DesktopError):
        auth.bind_chain(NEW, [OLD], receipt, record, "update")
    with cage.lifecycle_lock(tmp_path):
        cage.prepare_generation(None, None, tmp_path, entry["identity"], OLD, "launch")
    contract, source = auth.bind_chain(NEW, [OLD], receipt, cage._read_generations(tmp_path), "update")
    assert choose([policy], cage._read_generations(tmp_path), receipt, destination=NEW, tip="2"*64) == "update"
    assert source["identity"] == entry["identity"]
    assert contract["desktop"]["updates"]["runtimeMigrations"][0]["from"] == entry["identity"]


def test_signed_predecessor_commits_are_checked_and_same_runner_updates_are_distinct():
    receipt, old = local("1")
    record = dict(active="prefix", previous=None, generations=[dict(old, prefix="prefix")])
    wrong = auth.recovery_approval(LAST, [OLD], ["4" * 64])
    with pytest.raises(cage.DesktopError):
        choose([wrong], record, receipt)
    app2 = dict(OLD, application=dict(OLD["application"], version="2"), constructionDigest="e" * 64)
    app3 = dict(app2, application=dict(app2["application"], version="3"), constructionDigest="f" * 64)
    routes = [auth.recovery_approval(app3, [before], [commit * 64])
              for before, commit in ((OLD, "1"), (app2, "2"))]
    assert len(auth.desktop_routes(app3, routes)["routes"]) == 2
    bound, source, action = _select(app3, routes, record, dict(receipt, appCommit="1" * 64), "3" * 64, False, {})
    assert action == "update" and source["prefix"] == "prefix"
    assert "runtimeMigrations" not in bound["desktop"]["updates"]


def test_a_changed_archive_requires_an_application_only_edge():
    with pytest.raises(cage.DesktopError, match="runtime-only"):
        auth.validate_transition(dict(NEW, payloadSha256="f" * 64), OLD)
    app = dict(OLD, application=dict(OLD["application"], version="2"),
               payloadSha256="f" * 64, constructionDigest="c" * 64)
    auth.validate_transition(app, OLD)
    routes = [auth.recovery_approval(app, [OLD], [commit * 64]) for commit in "12"]
    assert auth.desktop_routes(app, routes)["routes"] == routes
    with pytest.raises(cage.DesktopError, match="duplicate"):
        auth.desktop_routes(app, [routes[0], routes[0]])


def revision(number, digest):
    return dict(OLD, constructionDigest=digest * 64,
                application=dict(OLD["application"], appRevision=number, inputsSha256=digest * 64))


@pytest.mark.parametrize("change", [dict(appRevision=n) for n in (None, False, True, 0, -1, 1, 2, 3.0, "3")] +
                         [dict(inputsSha256=d) for d in (None, [], "a", "B"*64, "b"*64)] +
                         [dict(name="other")])
def test_false_revision_cannot_authorize_a_different_construction(change):
    after = revision(3, "c")
    after["application"].update(change)
    with pytest.raises(cage.DesktopError):
        auth.recovery_approval(after, [revision(2, "b")], ["1"*64])


def test_revision_is_a_pair_and_never_allows_policy_or_runtime_changes():
    before, after = revision(1, "b"), revision(2, "c")
    auth.validate_transition(after, before)
    for field in ("appRevision", "inputsSha256"):
        partial = deepcopy(after)
        del partial["application"][field]
        with pytest.raises(cage.DesktopError):
            auth.validate_transition(partial)
    for change in (dict(launch=dict(entrypoint="C:/other.exe")), dict(permissions=["--device=dri"]),
                   dict(activation={"fileAssociations": []}), dict(target=NEW["target"]),
                   dict(application=OLD["application"]), dict(desktop=dict(OLD["desktop"], id="org.example.Other")),
                   dict(desktop=dict(OLD["desktop"], updates=dict(profile="other/v1", settings=[], documents=[])))):
        with pytest.raises(cage.DesktopError):
            auth.validate_transition(dict(after, **change), before)
    with pytest.raises(cage.DesktopError):
        auth.validate_transition(after, OLD)  # Ambiguous adoption of r2.
    with pytest.raises(cage.DesktopError):
        auth.validate_transition(dict(after, application=dict(OLD["application"], version="2")), before)
    auth.validate_transition(dict(after, application=dict(after["application"], version="2", appRevision=1)), before)


def test_same_version_gap_still_requires_signed_history_and_mandatory_intermediate():
    first, middle, last = (revision(i, c) for i, c in enumerate("bcd", 1))
    identity = cage.plan_identity(dict(first, seedDigest="a"*64))
    receipt = dict(constructionDigest=first["constructionDigest"], identity=identity)
    record = dict(active="prefix", previous=None, generations=[
        dict(identity=identity, prefix="prefix", application=first["application"], profile="portable/v1")])
    required = [([], []), ([middle], ["2"*64]), ([first, middle], ["1"*64, "2"*64])]
    routes = auth.compile_routes(last, required, mandatory=True)["routes"]
    with pytest.raises(recovery.Refusal, match="intermediate release"):
        _select(last, routes, record, dict(receipt, appCommit="1"*64), "3"*64, False,
                recovery.runtime_policy(1, [], approved={OLD["target"]["commit"]: OLD["target"]["flatpakRef"]}, retired={}))
    direct = ([first], ["1"*64])
    with pytest.raises(cage.DesktopError, match="mandatory"):
        auth.compile_routes(last, [*required, direct], mandatory=True)
    assert choose(auth.compile_routes(last, [direct])["routes"], record, receipt, destination=last) == "update"
    with pytest.raises(recovery.Refusal):
        choose([auth.recovery_approval(last, [first], ["4"*64])], record, receipt, destination=last)
