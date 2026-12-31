"""Publisher-side staging. Flatpak handles repository signing and deployment."""
import base64
from datetime import date
import gzip
import hashlib
from importlib import metadata
from pathlib import Path
import subprocess
import tempfile

from artifact.flatpak import stage_desktop_files
from artifact.revisions import planned_counter
from runtime.desktop_launch import DesktopError
from runtime.shared_flatpak import authorization, first_launch, policy
from runtime.shared_flatpak.extra_data import verify_file


def _extra_data_args(downloads):
    return [f"--extra-data={d['name']}:{d['sha256']}:{d['size']}:{d.get('installedSize', d['size'])}:{d['url']}"
            for d in downloads]


def _stage_launcher(files, *, mono=False, check=False):
    """Copy only hash-checked wheel members. Never walk a development checkout."""
    packages = {"artifact", "builder", "compat", "core", "runtime"}
    dist = metadata.distribution("cage")
    root = files / "libexec/cage"
    for member in dist.files or []:
        if ".." in member.parts or member.is_absolute():
            continue
        asset = (mono and member.parts[:3] == ("core", "chocolatey", "assets")
                 and (member.suffix == ".sh" or member.name == "cage-chocolatey-smoke.0.1.0.nupkg"))
        if asset or member.parts[0] in packages and member.suffix in {".py", ".json"}:
            dest = root / member
        elif member.parts[1:2] == ("licenses",) and member.parts[0].endswith(".dist-info"):
            dest = files / "share/licenses/cage" / Path(*member.parts[2:])
        else:
            continue
        data = Path(dist.locate_file(member)).read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        if not member.hash or member.hash.mode != "sha256" or member.hash.value != digest:
            raise DesktopError("installed Cage wheel has been modified")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    if (not (root / "runtime/shared_flatpak/launch.py").is_file()
            or not (files / "share/licenses/cage/COPYING").is_file()):
        raise DesktopError("install a complete non-editable Cage wheel before staging")
    (files / "bin").mkdir()
    commands = {"cage-desktop-launch": "main()"}
    if check:
        commands["cage-check"] = "main(check_only=True)"
    for name, call in commands.items():
        wrapper = files / "bin" / name
        wrapper.write_text('#!/bin/sh\nexec /usr/bin/python3 -I -S -c \'import sys; '
                           'sys.path.insert(0, "/app/libexec/cage"); from runtime.shared_flatpak.launch import main; '
                           f'sys.exit({call})\' "$@"\n')
        wrapper.chmod(0o755)


def _public_key(reviewer):
    """Never copy an unchecked input or a signing key into the application."""
    with tempfile.TemporaryDirectory() as home:
        gpg = ["gpg", "--no-options", "--batch", "--no-autostart", "--homedir", home]
        rows = subprocess.check_output([*gpg, "--with-colons", "--show-keys"], input=reviewer)
        types = [row.partition(b":")[0] for row in rows.splitlines()]
        if types.count(b"pub") != 1 or {b"sec", b"ssb"}.intersection(types):
            raise DesktopError("one public reviewer key required")
        subprocess.run([*gpg, "--import"], input=reviewer, check=True)
        return subprocess.check_output([*gpg, "--export"])


def _signed(path, value, sign, keyring):
    raw = first_launch.canonical(value)
    signature = path.with_suffix(".json.sig")
    signature.write_bytes(sign(raw))
    with tempfile.TemporaryDirectory() as home:
        subprocess.run(["gpgv", "--homedir", home, "--keyring", keyring.absolute(), signature, "-"],
                       input=raw, check=True)
    path.write_bytes(raw)


def stage_policy(output, parent_ref, decision, sign, *, reviewer):
    """One data-only extension per architecture and policy authority."""
    if not policy.REF.fullmatch(parent_ref):
        raise DesktopError("invalid policy parent")
    policy.accept_runtime_policy(decision, None)
    output = Path(output)
    output.mkdir()
    (output / "files").mkdir()
    with tempfile.TemporaryDirectory() as home:
        keyring = Path(home) / "reviewer.gpg"
        keyring.write_bytes(_public_key(reviewer))
        _signed(output / "files/runtime-policy.json", decision, sign, keyring)
    return _extension(output, parent_ref, policy.EXTENSION)


def stage_tools(output, parent_ref, source, *, inventory_digest, stock_bin, stock_digest):
    """Stage the three pinned builds and only relative links to reviewed depot companions."""
    from artifact.shared_runtime import _check_elf
    from runtime.desktop_launch import copy_file, digest_json, inventory_tree, verify_inventory

    match = policy.REF.fullmatch(parent_ref)
    rows = inventory_tree(source)
    if not match or digest_json(rows) != inventory_digest:
        raise DesktopError("unexpected tools parent or inventory")
    if ({row["path"] for row in rows} != policy.TOOL_PROGRAMS
            or any(r["type"] != "file" or r["mode"] != 0o755 or not r["bytes"] for r in rows)):
        raise DesktopError("expected exactly three executable Proton tools")
    stock = inventory_tree(stock_bin, state_snapshot=True)
    names = {r["path"] for r in stock}
    if (digest_json(stock) != stock_digest or "pv-verify" not in names or names & (policy.TOOL_PROGRAMS | {".ref"})
            or any("/" in name for name in names)):
        raise DesktopError("unexpected Proton companion inventory")
    files = Path(output) / "files"
    Path(output).mkdir()
    files.mkdir()
    for name in policy.TOOL_PROGRAMS:
        copy_file(Path(source) / name, files / name)
    verify_inventory(files, rows)
    _check_elf(files / "pressure-vessel-wrap", match["architecture"])
    for name in names:
        (files / name).symlink_to("../stock-bin/" + name)
    return _extension(output, parent_ref, policy.TOOLS)


def _extension(output, parent_ref, name, *, download=None):
    output = Path(output)
    (output / "metadata").write_text(
        f"[Runtime]\nname={name}\nruntime={parent_ref}\n"
        f"[ExtensionOf]\nref=runtime/{parent_ref}\n")
    if download is None:
        (output / "export").mkdir()
    else:
        subprocess.run(["flatpak", "build-finish", "--metadata=Extra Data=NoRuntime=true",
                        *_extra_data_args([download]), output], check=True)
    return output


def stage_application(output, recipe, ref, commit, *, updates, reviewer, sign, release_date, histories=(),
                      wine_version=None, mandatory=False, reuse_commit=None, mono=None, multiarch_for=None, portable=None):
    """Sign one recipe and reviewed paths. Return the seed-free contract for successor review.

    portable supplies the publisher copy of a recipe-pinned ZIP or executable.
    reviewer is a trusted, independently provisioned binary public keyring.
    multiarch_for names one reviewed app ID. The grant lasts for the entire deployment.
    sign takes bytes and returns a detached OpenPGP signature from the offline reviewer.
    """
    if type(release_date) is not date or mandatory and reuse_commit:
        raise DesktopError("expected a release date and unambiguous migration authorization")
    if mono is not None:
        from runtime.shared_flatpak.chocolatey import acquisition
        mono = acquisition(recipe, *mono)
    size = None
    if portable is not None:
        portable = Path(portable)
        if portable.is_symlink() or not portable.is_file():
            raise DesktopError("expected a regular publisher input")
        size = portable.stat().st_size
    envelope, manifest, plan, _ = first_launch.compile_plan(
        recipe, ref, commit, wine_version=wine_version, mono=mono, multiarch_for=multiarch_for, portable_size=size)
    if counter := planned_counter(manifest):
        first_launch.bind_revision(envelope, plan, counter)
    if portable is not None:
        verify_file(portable, manifest.sources[0].sha256)
    downloads = plan.get("mono", plan).get("downloads", [])
    extra = _extra_data_args(downloads)
    if plan.get("gpu"):
        extra.append("--device=dri")
    if "multiarchFor" in plan:
        extra.append("--allow=multiarch")
    if manifest.desktop.get("updates", updates) != updates:
        raise DesktopError("conflicting update policies")
    launch = first_launch.launch_plan(manifest.to_dict(), plan, updates)
    migration = authorization.compile_routes(launch, [([], []), *histories], mandatory=mandatory)
    if reuse_commit and len(migration["routes"]) == 1:
        raise DesktopError("prefix reuse requires a signed predecessor history and app commit")
    output = Path(output)
    output.mkdir()
    files = output / "files"
    data = files / "share/cage"
    data.mkdir(parents=True)
    proton = plan["target"].get("launcher") == "umu"
    _stage_launcher(files, mono=mono is not None, check=proton)
    keyring = data / "reviewer.gpg"
    keyring.write_bytes(_public_key(reviewer))
    _signed(data / "plan.json", envelope, sign, keyring)
    _signed(data / "migration.json", migration, sign, keyring)
    if reuse_commit:
        overlap, _ = first_launch.compile_overlap(envelope, plan, reuse_commit)
        _signed(data / "overlap.json", overlap, sign, keyring)
    app = manifest.desktop["id"]
    metadata_text = f"[Application]\nname={app}\nruntime={ref}\nsdk={ref}\n"
    if proton and downloads:
        metadata_text += f"\n[X-Cage]\nruntime-commit={commit}\n"
    (output / "metadata").write_text(metadata_text)
    mime = sorted({m for item in manifest.file_associations for m in item["mime"]})
    xml = stage_desktop_files(files, dict(desktop=manifest.desktop, mimeTypes=mime),
                              "cage-desktop-launch" + (" %F" if mime else ""), release=(manifest.version, release_date))
    catalog = files / "share/app-info/xmls" / (app + ".xml.gz")
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(gzip.compress(("<components>" + xml + "</components>").encode(), mtime=0))
    subprocess.run(["flatpak", "build-finish", "--command=cage-desktop-launch", "--socket=x11",
                    "--share=ipc", "--unshare=network", *extra, output], check=True)
    return launch
