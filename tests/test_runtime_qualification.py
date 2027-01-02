from copy import deepcopy
import json

import pytest

from tests.bundle_fixtures import synthetic_foundation_profile

from artifact.bundle import create_bundle
from artifact.inspection import verify_bundle
from core.manifest import Manifest, ManifestError
from runtime.providers import resolve_manifest_runtime, resolve_runtime
from runtime.release_candidate import LOCK_SCHEMA, capture_release_metadata, identity, select, write_json
from runtime.release_discovery import SCHEMA as DISCOVERY
from runtime.release_publish import channel_baseline, compare, gate, promote, version_key
from runtime.release_report import REQUIRED, SCHEMA, markdown


DIGEST = "@sha256:" + "f" * 64
IMAGE = "ghcr.io/pelagians/cage-wine-development" + DIGEST
REVISION = "c" * 40


def recipe(**overrides):
    runtime = {"provider": "wine", "version": "11.23", "channel": "development", "image": IMAGE}
    return {"schemaVersion": "cage.app/v0", "name": "probe", "version": "1",
            "runtime": {**runtime, **overrides}}


def test_release_version_requires_an_explicit_digest_binding():
    manifest = Manifest.from_dict(recipe())
    binding = resolve_runtime(manifest.runtime)
    assert (binding.version, binding.oci_image, binding.family) == ("11.23", IMAGE, "wine-development")
    with pytest.raises(ManifestError, match="unsupported runtime version"):
        Manifest.from_dict(recipe(image="ghcr.io/pelagians/cage-wine-development:qualified-development"))
    with pytest.raises(ManifestError, match="unsupported runtime version"):
        Manifest.from_dict(recipe(image="ghcr.io/pelagians/cage-wine" + DIGEST))
    with pytest.raises(ManifestError, match="unsupported runtime version"):
        Manifest.from_dict(recipe(channel=None))


def test_soda_uses_its_own_channel_and_numeric_release_order():
    soda = "ghcr.io/pelagians/cage-soda" + DIGEST
    manifest = Manifest.from_dict(recipe(version="11.0-10", channel="soda", image=soda))
    binding = resolve_runtime(manifest.runtime)
    assert (binding.version, binding.oci_image, binding.family) == ("11.0-10", soda, "soda")
    assert version_key("11.0-10") > version_key("11.0-9")
    with pytest.raises(ManifestError, match="unsupported runtime version"):
        Manifest.from_dict(recipe(version="11.0-10", channel="development"))
    with pytest.raises(ManifestError, match="unsupported runtime version"):
        Manifest.from_dict(recipe(version="11.0-39", channel="soda-experimental", image=soda))
    experimental = Manifest.from_dict(recipe(version="11.0-39", channel="soda-experimental",
                                             image="ghcr.io/pelagians/cage-soda-experimental" + DIGEST))
    assert resolve_runtime(experimental.runtime).family == "soda-experimental"


@pytest.mark.parametrize("family", ["soda", "soda-experimental"])
def test_soda_locks_wayland_dependencies_for_both_unix_loaders(tmp_path, monkeypatch, family):
    from runtime import release_candidate

    source = {"family": family, "sourceRevision": REVISION, "version": "11.0-10", "platform": "linux/amd64"}
    monkeypatch.setattr(release_candidate, "select", lambda *_: (source, "selection-key"))
    monkeypatch.setattr(release_candidate, "soda_asset", lambda *_: {})
    monkeypatch.setattr(release_candidate, "fetch", lambda *args, **kwargs: {})
    destination = tmp_path / "candidate"
    release_candidate.prepare(tmp_path / "discovery.json", destination, family, REVISION)
    packages = json.loads((destination / "inputs.json").read_bytes())["debianPackages"]
    assert {"libxkbregistry0", "libxkbregistry0:i386"} <= set(packages)


def test_paired_soda_selection_binds_platform_and_revision(tmp_path, monkeypatch):
    from runtime import release_candidate as rc, release_discovery as discovery

    pin = rc.load_catalog()["releaseSources"]["soda"]["paired"]
    tags = f"{pin['revision']}\trefs/tags/{pin['tag']}\n{REVISION}\trefs/tags/soda-99.0-1\n"
    monkeypatch.setattr(rc.subprocess, "check_output", lambda command, **kwargs: tags if "ls-remote" in command else "tree")
    path = tmp_path / "source.json"
    keys = set()
    candidates = []
    for target in ("linux/amd64", "linux/arm64"):
        observed = discovery.discover(family="soda", paired_platform=target)
        write_json(path, observed)
        source, key = select(path, "soda", REVISION)
        keys.add(key)
        candidates.extend(observed["candidates"])
        assert (source["platform"], source["tag"]) == (target, pin["tag"])
    assert len(keys) == len({c["id"] for c in candidates}) == 2
    write_json(path, dict(schemaVersion=DISCOVERY, candidates=candidates))
    with pytest.raises(ValueError, match="ambiguous"):
        select(path, "soda", REVISION)
    tags = tags.replace(pin["revision"], REVISION)
    with pytest.raises(ValueError, match="moved"):
        discovery.discover(family="soda", paired_platform="linux/arm64")
    with pytest.raises(ValueError, match="unsupported"):
        discovery.discover(family="soda-experimental", paired_platform="linux/arm64")


def test_paired_soda_rejects_mismatched_asset_prior_to_download(tmp_path, monkeypatch):
    from runtime import release_candidate as rc

    policy = rc.load_catalog()["releaseSources"]["soda"]
    pin = policy["paired"]
    asset = pin["assets"]["linux/arm64"]
    source = dict(family="soda", version="11.0-10", tag=pin["tag"], repository=policy["repository"],
                  tagObject=pin["revision"], sourceRevision=pin["revision"], platform="linux/arm64")
    name = pin["tag"] + "-aarch64.tar.xz"
    provider = dict(repository="bottlesdevs/wine")
    url = f"https://github.com/bottlesdevs/wine/releases/download/{pin['tag']}/{name}"
    metadata = tmp_path / "release.json"
    monkeypatch.setattr(rc, "fetch", lambda *a, **k: pytest.fail("must not fetch"))
    for damage in [dict(id=1), dict(size=1), dict(digest="sha256:" + "0"*64), dict(name=name.replace("aarch64", "x86_64"))]:
        uploaded = dict(name=name, state="uploaded", id=asset["id"], browser_download_url=url,
                        size=asset["size"], digest="sha256:" + asset["sha256"])
        write_json(metadata, dict(id=pin["releaseId"], tag_name=pin["tag"], target_commitish=pin["revision"],
                                  draft=False, prerelease=False, assets=[{**uploaded, **damage}]))
        with pytest.raises(ValueError):
            rc.soda_asset(provider, source, tmp_path, tmp_path, metadata)
    required = rc.soda_inventory("aarch64")
    assert required["lib/wine/aarch64-unix/libwow64fex.so"] == 183
    assert required["lib/wine/aarch64-windows/libarm64ecfex.dll"] == 0x8664
    with pytest.raises(ValueError, match="ELF"):
        rc.soda_member("bin/wine", b"\x7fELF\x02\x01" + bytes(12) + b">\0", 183)
    with pytest.raises(ValueError, match="FEX"):
        rc.soda_member("Config.json", b"{}", None)


def test_existing_catalog_alias_does_not_follow_qualified_channels():
    manifest = Manifest.from_dict(recipe(version="latest", image=None, channel=None))
    binding = resolve_runtime(manifest.runtime)
    assert binding.requested_version == "latest"
    assert binding.version == "11.0"
    assert binding.oci_image == "ghcr.io/pelagians/cage-wine:11.0"


def test_migrated_channel_uses_new_repository_and_preserves_original_report(monkeypatch):
    digest = "sha256:" + "f" * 64
    config = "sha256:" + "a" * 64
    original = {"schemaVersion": SCHEMA, "source": {"family": "wine-development"},
                "manifest": digest, "configId": config,
                "publishedImage": "ghcr.io/pelagians/cage-wine@" + digest,
                "capabilities": {key: {"status": "PASS"} for key in REQUIRED}}
    live_config = {"digest": config}

    def inspect(reference):
        assert reference == "ghcr.io/pelagians/cage-wine-development:qualified-development"
        return digest, {"config": live_config}

    monkeypatch.setattr("runtime.release_publish.registry_manifest", inspect)
    monkeypatch.setattr("runtime.release_publish.published_report", lambda manifest: original)
    assert channel_baseline("wine-development") == (digest, original)
    live_config["digest"] = "sha256:" + "b" * 64
    with pytest.raises(ValueError, match="previous qualification record"):
        channel_baseline("wine-development")


def test_compatibility_markdown_does_not_imply_untested_capabilities_passed():
    report = {"source": {"family": "soda", "version": "11.0-10"}, "capabilities": {
        "graphicsInteraction": {"status": "NOT TESTED", "owner": "Cage | Shell", "detail": "No observation"},
    }}
    rendered = markdown(report)
    assert r"| graphicsInteraction | NOT TESTED | Cage \| Shell |" in rendered


def test_bottles_metadata_lookup_uses_the_selected_release_endpoint(tmp_path, monkeypatch):
    tag = "soda-11.0-39-experimental"
    source = {"tag": tag}
    monkeypatch.setattr("runtime.release_candidate.select", lambda *args: (source, "selection-key"))

    def gh_api(argv, *, timeout):
        assert argv == ["gh", "api", f"repos/bottlesdevs/wine/releases/tags/{tag}"]
        assert timeout == 30
        return json.dumps({"tag_name": tag}).encode()

    monkeypatch.setattr("runtime.release_candidate.subprocess.check_output", gh_api)
    output = tmp_path / "release.json"
    capture_release_metadata(tmp_path / "discovery.json", "soda-experimental", REVISION, output)
    assert json.loads(output.read_text()) == {"tag_name": tag}
    source["tag"] = "--hostname"
    with pytest.raises(ValueError, match="invalid Soda release tag"):
        capture_release_metadata(tmp_path / "discovery.json", "soda-experimental", REVISION, output)


def test_development_foundation_requires_the_same_exact_wine_version_and_image(tmp_path):
    definition = recipe()
    definition["modules"] = [{"type": "chocolatey", "install": {"packages": []}}]
    from foundations.service import select

    with pytest.raises(ManifestError, match="outside the reviewed Stable default"):
        select(Manifest.from_dict(definition))
    definition["modules"][0]["install"]["runtimeArtifact"] = {
        **synthetic_foundation_profile(), "wineVersions": ["wine-11.23"], "wineImage": IMAGE,
    }
    assert resolve_manifest_runtime(Manifest.from_dict(definition)).oci_image == IMAGE
    bundle = create_bundle(Manifest.from_dict(definition), tmp_path, dry_run=True)
    result = verify_bundle(bundle)
    assert result["valid"], result["errors"]
    path = bundle / "manifest.cage.json"
    serialized = json.loads(path.read_text())
    serialized["modules"][0]["install"]["runtimeArtifact"]["wineVersions"] = ["wine-11.22"]
    write_json(path, serialized)
    checks = {check["id"]: check["ok"] for check in verify_bundle(bundle)["checks"]}
    assert not checks["foundation-trust-root"]


def test_selection_key_uses_source_identity_and_qualification_tree(tmp_path, monkeypatch):
    monkeypatch.setattr("runtime.release_candidate.subprocess.check_output", lambda *args, **kwargs: "test-tree")
    candidate = {
        "family": "wine-development", "version": "11.23", "tag": "wine-11.23", "tagObject": "1" * 40,
        "sourceRevision": "2" * 40, "repository": "https://gitlab.winehq.org/wine/wine.git",
        "platform": "linux/amd64",
    }
    discovery = tmp_path / "discovery.json"
    write_json(discovery, {"schemaVersion": DISCOVERY, "candidates": [candidate]})
    _, key = select(discovery, "wine-development", REVISION)
    assert select(discovery, "wine-development", "d" * 40)[1] == key
    candidate["sourceRevision"] = "3" * 40
    write_json(discovery, {"schemaVersion": DISCOVERY, "candidates": [candidate]})
    assert select(discovery, "wine-development", REVISION)[1] != key


def test_publish_requires_exact_qualified_manifest_and_required_capabilities(tmp_path, monkeypatch):
    source = {"family": "wine-development", "version": "11.23"}
    inputs = {"schemaVersion": LOCK_SCHEMA, "source": source, "cageRevision": REVISION, "selectionKey": "7" * 64}
    record = {**inputs, "schemaVersion": SCHEMA, "candidateId": identity(inputs),
              "configId": "sha256:" + "0" * 64, "manifest": "sha256:" + "1" * 64,
              "archiveSha256": "2" * 64,
              "capabilities": {key: {"status": "PASS"} for key in REQUIRED}}
    write_json(tmp_path / "candidate.json", {"id": identity(inputs), **inputs})
    write_json(tmp_path / "qualification.json", record)
    monkeypatch.setattr("runtime.release_publish.verify_archive", lambda *args, **kwargs:
                        {"transportManifest": record["manifest"]})
    assert gate(tmp_path, REVISION)[1]["manifest"] == record["manifest"]
    previous = deepcopy(record)
    previous["source"]["version"] = "11.9"
    assert compare(record, previous) == {"previousCandidate": record["candidateId"], "olderVersion": False,
                                         "regressions": []}
    failed_resolution = deepcopy(record)
    failed_resolution["source"].pop("version")
    failed_resolution["capabilities"]["build"]["status"] = "INFRASTRUCTURE FAILURE"
    assert compare(failed_resolution, previous)["regressions"] == ["build"]
    with pytest.raises(ValueError, match="checkout"):
        gate(tmp_path, "a" * 40)
    write_json(tmp_path / "acquisition.json", {
        "candidateId": record["candidateId"], "manifest": "sha256:" + "a" * 64,
        "configId": record["configId"], "status": "PASS",
    })
    with pytest.raises(ValueError, match="acquisition receipt"):
        promote(tmp_path, REVISION)
    tampered = json.loads((tmp_path / "qualification.json").read_text())
    tampered["capabilities"]["pe32"]["status"] = "NOT TESTED"
    write_json(tmp_path / "qualification.json", tampered)
    with pytest.raises(ValueError, match="have not all passed"):
        gate(tmp_path, REVISION)
    tampered["capabilities"]["graphicsInteraction"] = {"status": "NOT TESTED"}
    tampered["capabilities"]["pe32"]["status"] = "PASS"
    write_json(tmp_path / "qualification.json", tampered)
    assert gate(tmp_path, REVISION)[1]["manifest"] == record["manifest"]
    tampered["capabilities"]["mono"]["status"] = "FAIL"
    write_json(tmp_path / "qualification.json", tampered)
    with pytest.raises(ValueError, match="have not all passed"):
        gate(tmp_path, REVISION)


def test_arm_soda_binds_the_overlay_separately_from_the_upstream_archive(tmp_path, monkeypatch):
    from runtime import fex, release_candidate as rc

    source = {"family": "soda", "sourceRevision": REVISION, "version": "11.0-10", "platform": "linux/arm64"}
    binary = {"inventory": {"stock": "digest"}, "sha256": "a" * 64}
    monkeypatch.setattr(rc, "select", lambda *_: (source, "selection-key"))
    monkeypatch.setattr(rc, "soda_asset", lambda *_: binary)
    monkeypatch.setattr(rc, "fetch", lambda *args, **kwargs: {"sha256": "b" * 64})

    def stage(runner, inventory, archive, cache):
        assert runner == "soda" and inventory == binary["inventory"]
        archive.write_bytes(b"overlay")
        return {"sha256": rc.digest(archive)}

    monkeypatch.setattr(fex, "stage", stage)
    dest = tmp_path / "candidate"
    rc.prepare(tmp_path / "discovery.json", dest, "soda", REVISION)
    inputs = dest / "context/inputs"
    (inputs / "debs").mkdir()
    (inputs / "debs/pkg.deb").touch()
    (inputs / "dependencies.tsv").write_text("pkg.deb\tpkg\tarm64\t1\n")
    rc.finalize(dest)
    lock = json.loads((dest / "candidate.json").read_text())
    assert lock.pop("id") == identity(lock)
    assert lock["binary"] == binary
    assert lock["fex"]["sha256"] == rc.digest(inputs / "fex.tar")
    assert f'{lock["fex"]["sha256"]}  fex.tar' in (inputs / "SHA256SUMS").read_text().splitlines()
