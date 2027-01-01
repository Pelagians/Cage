"""Admission negatives for the offline specialist trial. No downloads or Wine."""
import io
import json
import tarfile

import pytest

from scripts import qualify_specialist as lab


def metadata(tag):
    rid, aid, commit, name, size, sha = lab.PINS[tag]
    ref = dict(ref="refs/tags/" + tag, object=dict(type="commit", sha=commit))
    asset = dict(name=name, state="uploaded", size=size, digest="sha256:" + sha, id=aid,
                 browser_download_url=f"https://github.com/{lab.REPO}/releases/download/{tag}/{name}")
    return dict(id=rid, tag_name=tag, draft=False, target_commitish="main", assets=[asset]), ref


def test_shared_version_distinct_identity():
    a, b = [lab.reviewed(tag, *metadata(tag)) for tag in lab.PINS]
    assert a["wine"] == b["wine"] == "11.22"
    for identity in (a, b):
        assert "sourceRevision" not in identity
        assert identity["builderRevision"] == lab.PINS[identity["tag"]][2]
    for field in ("builderRevision", "tag", "sha256", "assetId", "releaseId"):
        assert a[field] != b[field]
    assert lab.PAYLOADS[a["tag"]] != lab.PAYLOADS[b["tag"]]


@pytest.mark.parametrize("change", ["id", "size", "digest", "browser_download_url", "state", "duplicate", "tag"])
def test_release_substitution(change):
    tag = "11.22-r4"
    release, ref = metadata(tag)
    if change == "duplicate":
        release["assets"] *= 2
    elif change == "tag":
        ref["object"]["sha"] = "0" * 40
    else:
        release["assets"][0][change] = "wrong"
    with pytest.raises(ValueError):
        lab.reviewed(tag, release, ref)


@pytest.mark.parametrize("name,kind,mode,link", [
    ("bin", tarfile.DIRTYPE, 0o755, ""),  # duplicate
    ("bin/../../escape", tarfile.REGTYPE, 0o644, ""),
    ("bin/link", tarfile.SYMTYPE, 0o777, "/tmp/x"),
    ("bin/link", tarfile.SYMTYPE, 0o777, "../x"),
    ("bin/link", tarfile.LNKTYPE, 0o644, "wine"),
    ("bin/wine", tarfile.REGTYPE, 0o4755, ""),
    ("bin/wine", tarfile.FIFOTYPE, 0o644, ""),
    ("bin/alias/nested", tarfile.REGTYPE, 0o644, ""),
    ("bin/wine", tarfile.REGTYPE, 0o755, ""),
])
def test_archive_boundary(tmp_path, name, kind, mode, link):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for path, t, bits, target in [
            (lab.ROOT, tarfile.DIRTYPE, 0o755, ""),
            (lab.ROOT + "/bin", tarfile.DIRTYPE, 0o755, ""),
            (lab.ROOT + "/bin/alias", tarfile.SYMTYPE, 0o777, "wine"),
            (lab.ROOT + "/" + name, kind, mode, link),
        ]:
            item = tarfile.TarInfo(path)
            item.type, item.mode, item.linkname = t, bits, target
            archive.addfile(item)
    data.seek(0)
    with tarfile.open(fileobj=data) as archive:
        if name == "bin/wine" and mode == 0o755:
            tree = lab.unpack(archive, tmp_path)
            assert (tree / "bin/alias").samefile(tree / name)
        else:
            with pytest.raises(ValueError):
                lab.unpack(archive, tmp_path)


def test_inputs_only_verifies_bytes_without_building_a_runner(tmp_path, monkeypatch):
    tag = "11.22-r3"
    archive = tmp_path / "input.xz"
    archive.write_bytes(b"reviewed")
    expected = lab.digest(archive)
    monkeypatch.setitem(lab.PINS, tag, (*lab.PINS[tag][:4], archive.stat().st_size, expected))
    release, ref = tmp_path / "release", tmp_path / "ref"
    for path, data in zip((release, ref), metadata(tag)):
        path.write_text(json.dumps(data))
    result = lab.stage(tag, release, ref, archive, None)
    assert result["sha256"] == expected and result["scope"] == "inputs only"
    assert "payloadInventory" not in result and set(tmp_path.iterdir()) == {archive, release, ref}
    archive.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="digest"):
        lab.stage(tag, release, ref, archive, None)


def test_changed_archive_never_extracted(tmp_path, monkeypatch):
    tag = "11.22-r3"
    release, ref = metadata(tag)
    bad = tmp_path / "changed.xz"
    bad.write_bytes(b"bad")
    pin = lab.PINS[tag]
    monkeypatch.setitem(lab.PINS, tag, (*pin[:4], bad.stat().st_size, pin[5]))
    release["assets"][0]["size"] = bad.stat().st_size
    (tmp_path / "release").write_text(json.dumps(release))
    (tmp_path / "tag").write_text(json.dumps(ref))
    with pytest.raises(ValueError, match="digest"):
        lab.stage(tag, tmp_path / "release", tmp_path / "tag", bad, tmp_path / "new")
    assert not list((tmp_path / "new").iterdir())
