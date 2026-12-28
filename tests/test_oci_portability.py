import gzip
import hashlib
import io
import json
import tarfile
from unittest.mock import patch

import pytest

from container.oci_transport import digest, import_image, verify_archive


def archive(path, *, compressed=True, omit_layer=False, corrupt=False, reference="", wrong_diff=False):
    files = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}

    def descriptor(content, media_type):
        digest = hashlib.sha256(content).hexdigest()
        files["blobs/sha256/" + digest] = content
        return {"digest": "sha256:" + digest, "size": len(content), "mediaType": media_type}

    body = b"synthetic uncompressed layer"
    media_type = "application/vnd.oci.image.layer.v1.tar"
    layer = descriptor(gzip.compress(body), media_type + "+gzip") if compressed else descriptor(body, media_type)
    diff_id = "sha256:" + hashlib.sha256(body if not wrong_diff else b"different").hexdigest()
    config = descriptor(json.dumps({"os": "linux", "architecture": "amd64", "config": {},
                                    "rootfs": {"type": "layers", "diff_ids": [diff_id]}}).encode(),
                        "application/vnd.oci.image.config.v1+json")
    manifest = descriptor(json.dumps({"schemaVersion": 2, "config": config, "layers": [layer]}).encode(),
                          "application/vnd.oci.image.manifest.v1+json")
    if reference:
        manifest["annotations"] = {"org.opencontainers.image.ref.name": reference}
    files["index.json"] = json.dumps({"schemaVersion": 2, "manifests": [manifest]}).encode()
    layer_name = "blobs/sha256/" + layer["digest"][7:]
    if omit_layer:
        del files[layer_name]
    if corrupt:
        files[layer_name] = b"x" * layer["size"]
    with tarfile.open(path, "w") as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    return config["digest"], manifest["digest"], layer["digest"], diff_id


@pytest.mark.parametrize("compressed", [False, True])
def test_records_separate_identities(tmp_path, compressed):
    path = tmp_path / "image.tar"
    config, manifest, layer, diff_id = archive(path, compressed=compressed)
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    with patch("container.oci_transport.digest", wraps=digest) as hashed:
        result = verify_archive(path, expected_config=config, architecture="amd64", expected_sha256=checksum)
    # Archive, manifest, config and layer, plus the decoded stream only for gzip.
    assert hashed.call_count == (5 if compressed else 4)
    assert result["archiveSha256"] == checksum
    assert result["configId"] == config
    assert result["transportManifest"] == manifest
    assert result["layers"][0]["digest"] == layer
    assert result["layers"][0]["diffId"] == diff_id


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize(("options", "error"), [
    ({"omit_layer": True}, "missing OCI blob"),
    ({"corrupt": True}, "blob checksum"),
    ({"wrong_diff": True}, "diff-id mismatch"),
    ({"reference": "localhost/cage@sha256:" + "0" * 64}, "digest-name annotation"),
])
def test_refuses_incomplete_or_inconsistent_transport(tmp_path, compressed, options, error):
    path = tmp_path / "image.tar"
    config, _, _, _ = archive(path, compressed=compressed, **options)
    with pytest.raises(ValueError, match=error):
        verify_archive(path, expected_config=config, architecture="amd64")


def test_requires_the_expected_runtime_and_platform(tmp_path):
    path = tmp_path / "image.tar"
    config, _, _, _ = archive(path)
    with pytest.raises(ValueError, match="pinned runtime config"):
        verify_archive(path, expected_config="sha256:" + "0" * 64, architecture="amd64")
    with pytest.raises(ValueError, match="runtime platform"):
        verify_archive(path, expected_config=config, architecture="arm64")


def test_import_refuses_mutable_archive_tag_without_calling_engine(tmp_path):
    path = tmp_path / "image.tar"
    config, _, _, _ = archive(path, reference="localhost/cage:latest")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    with patch("container.oci_transport.subprocess.run") as run:
        with pytest.raises(ValueError, match="without mutable tags"):
            import_image("podman", path, expected_config=config, architecture="amd64", expected_sha256=checksum)
        run.assert_not_called()
