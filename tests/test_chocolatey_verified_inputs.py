import hashlib
import json
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from builder import chocolatey_inputs, executor
from artifact.bundle import create_bundle
from core.chocolatey import load_asset
from core.manifest import Manifest
from core.modules.chocolatey import ChocolateyModule


def package_bytes(tmp_path, package, version="1.2.3", dependencies=""):
    archive = tmp_path / f"{package}-{version}.zip"
    with ZipFile(archive, "w") as package_file:
        package_file.writestr(f"{package}.nuspec", f"""
            <package><metadata><id>{package}</id><version>{version}</version>
            <dependencies>{dependencies}</dependencies></metadata></package>
        """)
        package_file.writestr("tools/chocolateyInstall.ps1", "throw 'unverified script must never start'")
    return archive.read_bytes()


def request(package, content):
    return {"id": package, "version": "1.2.3", "sha512": hashlib.sha512(content).hexdigest()}


def module(packages):
    return ChocolateyModule(install={"packages": packages}, package_source="https://packages.example/api/v2/")


def test_acquisition_records_explicit_closure_and_keeps_recipe_order(tmp_path, monkeypatch):
    main = package_bytes(tmp_path, "main", dependencies='<dependency id="item" version="[1.2.3]" />')
    dependency = package_bytes(tmp_path, "item")
    downloads = []

    def download(url, output, timeout):
        downloads.append(url)
        output.write_bytes(dependency if "/item/" in url else main)

    monkeypatch.setattr(chocolatey_inputs, "_download", download)
    manifest = SimpleNamespace(modules=[module([request("item", dependency), request("main", main)])])
    result = chocolatey_inputs.acquire(manifest, tmp_path / "feed", None, timeout=1)
    assert list(result["packages"]) == ["item", "main"]
    assert result["packages"]["main"]["dependencies"] == [
        {"id": "item", "versionRange": "[1.2.3]", "targetFramework": None}
    ]
    assert all(path.stat().st_mode & 0o222 == 0 for path in (tmp_path / "feed").iterdir())
    assert [url.split("/")[-2] for url in downloads] == ["item", "main"]


@pytest.mark.parametrize("fault", ["hash", "identity", "dependency"])
def test_acquisition_failures_never_start_the_install_container(tmp_path, monkeypatch, fault):
    payload = package_bytes(tmp_path, "item", "2.0.0" if fault == "identity" else "1.2.3",
                            '<dependency id="missing" />' if fault == "dependency" else "")
    declared = request("item", payload)
    if fault == "hash":
        declared["sha512"] = "0" * 128
    chocolatey = module([declared]).to_dict()
    chocolatey["install"]["runtimeArtifact"] = json.loads(load_asset("cfw-runtime-v1.0.7-wine-11.0.json"))
    manifest = Manifest.from_dict({
        "schemaVersion": "cage.app/v0", "name": "verified-proof", "version": "1",
        "runtime": {"provider": "wine", "version": "11.0"},
        "modules": [chocolatey],
    })
    bundle = create_bundle(manifest, tmp_path / "bundles", dry_run=False)
    monkeypatch.setattr(chocolatey_inputs, "_download", lambda _url, output, _timeout: output.write_bytes(payload))
    monkeypatch.setattr(executor, "_run_container_command",
                        lambda *a, **k: pytest.fail("package scripts could have executed"))
    result = executor.execute_inside_container(manifest, bundle, engine="podman", verified_chocolatey_inputs=True)
    assert not result.success and "before build execution" in result.error
    assert not (bundle / "metadata/chocolatey-verified-inputs.json").exists()
    assert {"hash": "SHA-512 mismatch", "identity": "identity differs",
            "dependency": "declare exact dependencies"}[fault] in result.error


def test_verified_feed_replaces_the_package_source_without_disabling_nuget_checks():
    script = module([request("item", b"input")]).build()[0].commands[0]
    assert "CAGE_CHOCOLATEY_VERIFIED_FEED" in script
    assert "-s 'Q:\\'" in script
    assert "--ignore-dependencies" not in script
    assert "--ignore-checksums" not in script
