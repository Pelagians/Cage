import json

import pytest

from runtime import cfw_discovery
from runtime.release_cfw import maintenance_key


IMAGE = "ghcr.io/pelagians/cage-wine-staging@sha256:" + "d" * 64
TARGET = {
    "schemaVersion": "cfw.runner-target/v1", "family": "wine-staging", "version": "11.10",
    "wineVersion": "11.10", "image": IMAGE, "configId": "sha256:" + "5" * 64,
    "sourceRevision": None, "candidateId": None, "platform": "linux/amd64",
    "windowsArchitectures": ["pe32", "amd64"], "prefixArchitecture": "win64",
    "loaderMode": "split-unix", "profile": "winehq-staging", "sessionContract": "cage.selkies-wayland/v1",
}


def release(digest, published, image=IMAGE):
    tag = cfw_discovery.TAG_PREFIX + digest
    base = f"{cfw_discovery.DOWNLOADS}/{tag}"
    profile = {
        "id": "staging", "manifestSha256": digest, "wineImage": image,
        "wineVersions": ["wine-11.10 (Staging)"], "runnerTarget": {**TARGET, "image": image},
        "sessionContract": TARGET["sessionContract"], "environment": {"WINEDLLOVERRIDES": ""},
        "runnerBindingSha256": "6" * 64,
        **{field: f"{base}/{name}" for field, name in cfw_discovery.ASSETS.items()},
    }
    return {
        "tag_name": tag, "published_at": published, "immutable": True, "draft": False,
        "body": json.dumps({
            "schemaVersion": cfw_discovery.ENTRY_SCHEMA, "profile": profile,
            "producerRevision": "1" * 40, "dependencyLockSha256": "2" * 64, "archiveSha256": "3" * 64,
            "publication": {"releaseTag": tag},
            "qualification": {"producer": "PASS", "consumer": "PASS", "publication": "PASS"},
        }),
    }


def test_discovery_preserves_history_and_chooses_the_newest_exact_match(monkeypatch):
    releases = [
        release("a" * 64, "2026-10-01T00:00:00Z"),
        release("b" * 64, "2026-11-01T00:00:00Z", IMAGE[:-1] + "e"),
        release("c" * 64, "2026-10-02T00:00:00Z"),
    ]
    monkeypatch.setattr(cfw_discovery, "fetch", lambda url: json.dumps(releases).encode())
    assert cfw_discovery.discover_foundation(IMAGE, "staging", None, "11.10")["manifestSha256"] == "c" * 64
    assert cfw_discovery.discover_foundation(IMAGE, "wine", None, "11.10") is None
    assert cfw_discovery.discover_foundation(IMAGE[:-1] + "f", "staging", None, "11.10") is None
    releases[-1]["immutable"] = False
    with pytest.raises(ValueError, match="Invalid CFW producer index entry"):
        cfw_discovery.discover_foundation(IMAGE, "staging", None, "11.10")


def test_foundation_key_changes_without_a_new_plain_runner(tmp_path, monkeypatch):
    producer = tmp_path / "producer"
    (producer / "compat").mkdir(parents=True)
    contract = producer / "compat/contract.json"
    lock = producer / "compat/runtime-inputs.json"
    target = tmp_path / "target.json"
    contract.write_text("{}")
    lock.write_text('{"powershell":"7.6.4"}')
    target.write_text(json.dumps(TARGET))
    git = {"revision": "1" * 40, "consumer": "first"}

    def git_output(command, **kwargs):
        return git["revision"] if command[-1] == "HEAD" else git["consumer"]

    monkeypatch.setattr("runtime.release_cfw.subprocess.check_output", git_output)
    observed = maintenance_key(target, producer, "c" * 40)
    assert maintenance_key(target, producer, "d" * 40) == observed
    for path, content in (
        (lock, '{"powershell":"7.6.5"}'),
        (contract, '{"newProof":true}'),
        (target, json.dumps({**TARGET, "image": IMAGE[:-1] + "e"})),
    ):
        before = maintenance_key(target, producer, "c" * 40)
        path.write_text(content)
        assert maintenance_key(target, producer, "c" * 40) != before
    for field, value in (("revision", "2" * 40), ("consumer", "changed fixture")):
        before = maintenance_key(target, producer, "c" * 40)
        git[field] = value
        assert maintenance_key(target, producer, "c" * 40) != before
