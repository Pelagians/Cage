"""Lock upstream binary inputs before building an isolated Cage carrier."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from urllib.request import Request, urlopen
from urllib.parse import urljoin

from compat.static_analysis import pe_identity
from runtime.catalog import host_architecture, load_catalog
from runtime.release_discovery import SCHEMA


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "container/runtimes/candidate"
LOCK_SCHEMA = "cage.runtime-candidate/v1"
INPUT_PATHS = ("artifact", "builder", "cage", "core", "runtime", "tests", "pyproject.toml",
               ".github/workflows/containers.yml", "container")


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def select(discovery: Path, family: str, cage_revision: str) -> tuple[dict, str]:
    observed = json.loads(discovery.read_text())
    if observed["schemaVersion"] != SCHEMA or not re.fullmatch(r"[a-f0-9]{40}", cage_revision):
        raise ValueError("unsupported discovery or Cage revision")
    releases = [entry for entry in observed["candidates"] if entry["family"] == family]
    if len({entry["platform"] for entry in releases}) > 1:
        raise ValueError("ambiguous candidate platform")
    candidate = next(iter(releases), None)
    if candidate is None:
        raise ValueError(f"no release observed for {family}")
    source = {key: candidate[key] for key in ("family", "version", "tag", "tagObject", "sourceRevision",
                                             "repository", "platform")}
    tree = subprocess.check_output(["git", "-C", str(ROOT), "ls-tree", "-r", cage_revision, "--",
                                    *INPUT_PATHS], text=True, timeout=10)
    return source, identity({"source": source, "qualificationInputs": tree})


def fetch(url: str, path: Path, *, limit: int, sha256: str | None = None, size: int | None = None) -> dict:
    hashed = hashlib.sha256()
    length = 0
    with urlopen(Request(url, headers={"User-Agent": "Cage-runtime-qualification"}), timeout=30) as response:
        if not response.url.startswith("https://"):
            raise ValueError("download was redirected outside HTTPS")
        with path.open("xb") as stream:
            while chunk := response.read(1024 * 1024):
                length += len(chunk)
                if length > limit:
                    raise ValueError(f"oversized upstream input: {url}")
                hashed.update(chunk)
                stream.write(chunk)
    actual = hashed.hexdigest()
    if (sha256 is not None and actual != sha256) or (size is not None and length != size):
        raise ValueError(f"upstream input identity mismatch: {url}")
    return {"url": url, "sha256": actual, "size": length, "filename": path.name}


def deb822(body: str) -> list[dict[str, str]]:
    records = []
    for paragraph in body.strip().split("\n\n"):
        records.append({line.split(":", 1)[0]: line.split(":", 1)[1].strip()
                        for line in paragraph.splitlines() if line and not line[0].isspace()})
    return records


def winehq_packages(policy: dict, version: str, evidence: Path, output: Path) -> list[dict]:
    archive = policy["winehqArchive"]
    evidence.mkdir(mode=0o700)
    output.mkdir()
    fetch(urljoin(archive, "../winehq.key"), evidence / "winehq.key", limit=65_536)
    subprocess.run(["gpg", "--homedir", str(evidence), "--batch", "--dearmor", "--output",
                    str(evidence / "winehq.gpg"), str(evidence / "winehq.key")], timeout=20, check=True)
    release = evidence / "InRelease"
    fetch(archive + "dists/trixie/InRelease", release, limit=256_000)
    # gpgv's VALIDSIG records distinguish the signing subkey from its primary key.
    status = subprocess.check_output(["gpgv", "--status-fd", "1", "--keyring",
                                     str(evidence / "winehq.gpg"), str(release)], text=True, timeout=20)
    if not any(line.startswith("[GNUPG:] VALIDSIG ")
               and policy["winehqKey"] in (line.split()[2], line.split()[-1])
               for line in status.splitlines()):
        raise ValueError("WineHQ Release was not signed by the pinned authority")
    entries = {}
    contents = release.read_text()
    signed = deb822(contents.split("\n\n", 1)[1].split("\n-----BEGIN", 1)[0])[0]
    block = re.search(r"^SHA256:\n((?:[ \t].+\n)+)", contents, re.M)
    if not block or signed.get("Codename") != "trixie":
        raise ValueError("unsupported WineHQ Release layout")
    for arch in ("amd64", "i386"):
        relative = f"main/binary-{arch}/Packages.gz"
        # InRelease hash lists are continuation fields, ordered under the SHA256 header.
        matches = [line.split() for line in block[1].splitlines() if line.split()[-1] == relative]
        if len(matches) != 1:
            raise ValueError(f"missing signed package index: {relative}")
        hash_value, size, _ = matches[0]
        index = evidence / f"Packages-{arch}.gz"
        fetch(archive + "dists/trixie/" + relative, index, limit=4_000_000, sha256=hash_value, size=int(size))
        for entry in deb822(gzip.decompress(index.read_bytes()).decode()):
            entries[entry["Package"], entry["Architecture"], entry["Version"]] = entry
    package_version = f"{version}~trixie-1"
    packages = [(name, "amd64") for name in ("winehq-devel", "wine-devel", "wine-devel-amd64")]
    packages.append(("wine-devel-i386", "i386"))

    def download(package: tuple[str, str]) -> dict:
        name, arch = package
        entry = entries.get((name, arch, package_version))
        if not entry:
            raise ValueError(f"WineHQ has not published {name}:{arch}={package_version}")
        relative = entry["Filename"]
        if not re.fullmatch(r"pool/main/w/wine/[A-Za-z0-9._+~-]+\.deb", relative):
            raise ValueError("unexpected path in WineHQ package index")
        return {"package": name, "architecture": arch, "version": package_version,
                **fetch(archive + relative, output / Path(relative).name, limit=512 * 1024**2,
                        sha256=entry["SHA256"], size=int(entry["Size"]))}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(download, packages))


def soda_release_endpoint(provider: dict, source: dict) -> str:
    repository = provider["repository"]
    tag = source["tag"]
    if not re.fullmatch(r"soda-\d+\.\d+-\d+(?:-experimental)?", tag):
        raise ValueError("invalid Soda release tag")
    return f"repos/{repository}/releases/tags/{tag}"


def capture_release_metadata(discovery: Path, family: str, revision: str, destination: Path) -> None:
    provider = json.loads((BUILD / "policy.json").read_text())["producers"][family]
    if provider["format"] != "github-tar-xz":
        raise ValueError("producer does not use GitHub release metadata")
    source, _ = select(discovery, family, revision)
    endpoint = soda_release_endpoint(provider, source)
    response = subprocess.check_output(["gh", "api", endpoint], timeout=30)
    if len(response) > 512_000:
        raise ValueError("GitHub release metadata exceeds the size limit")
    with destination.open("xb") as stream:
        stream.write(response)


def uploaded_asset(release: dict, repository: str, tag: str, name: str) -> dict:
    """Match a single uploaded file. The caller verifies the release's source binding."""
    matches = [a for a in release["assets"] if a["name"] == name and a["state"] == "uploaded"]
    if len(matches) != 1:
        raise ValueError("expected one uploaded release asset")
    asset, = matches
    expected = f"https://github.com/{repository}/releases/download/{tag}/{name}"
    if asset["browser_download_url"] != expected or not re.fullmatch(r"sha256:[a-f0-9]{64}", asset["digest"] or ""):
        raise ValueError("unexpected release asset URL or digest")
    return asset


def soda_inventory(arch: str) -> dict[str, int | None]:
    """Expected ELF e_machine and PE Machine of the paired producer's own files."""
    native = 183 if arch == "aarch64" else 62
    files = {"bin/wine": native, "bin/wineserver": native,
             "lib/wine/x86_64-windows/ntdll.dll": 0x8664, "lib/wine/i386-windows/ntdll.dll": 0x14c,
             f"lib/wine/{arch}-unix/ntdll.so": native, f"lib/wine/{arch}-unix/winex11.so": native}
    if arch == "aarch64":
        files.update({"lib/wine/aarch64-windows/ntdll.dll": 0xaa64,
                      "lib/wine/aarch64-windows/libarm64ecfex.dll": 0x8664,
                      "lib/wine/aarch64-windows/libwow64fex.dll": 0xaa64,
                      "lib/wine/aarch64-unix/libarm64ecfex.so": native,
                      "lib/wine/aarch64-unix/libwow64fex.so": native,
                      "share/fex-emu/Config.json": None})
    else:
        files.update({"lib/wine/i386-unix/ntdll.so": 3, "lib/wine/i386-unix/winex11.so": 3})
    return files


def soda_member(path: str, data: bytes, machine: int | None) -> str:
    if machine is None:
        if not json.loads(data).get("Config"):
            raise ValueError("missing Soda FEX configuration")
    elif path.endswith(".dll"):
        if pe_identity(data)[1] != machine:
            raise ValueError(f"wrong Soda PE machine in {path}")
    elif (data[:6] != b"\x7fELF" + bytes([1 if machine == 3 else 2, 1])
          or int.from_bytes(data[18:20], "little") != machine):
        raise ValueError(f"wrong Soda ELF machine in {path}")
    return hashlib.sha256(data).hexdigest()


def soda_asset(provider: dict, source: dict, evidence: Path, inputs: Path,
               release_metadata: Path | None = None) -> dict:
    repository = provider["repository"]
    tag = source["tag"]
    endpoint = soda_release_endpoint(provider, source)
    meta = evidence / "github-release.json"
    if release_metadata is None:
        fetch(f"https://api.github.com/{endpoint}", meta, limit=512_000)
    else:
        if release_metadata.stat().st_size > 512_000:
            raise ValueError("GitHub release metadata exceeds the size limit")
        shutil.copyfile(release_metadata, meta)
    release = json.loads(meta.read_text())
    target = release["target_commitish"]
    if release["tag_name"] != tag or release["draft"] or target != source["sourceRevision"]:
        raise ValueError("Soda release does not bind the observed build revision")
    policy = load_catalog()["releaseSources"]["soda"]
    pin = policy["paired"]
    platform = source["platform"]
    if platform != "linux/amd64" and (platform != "linux/arm64" or tag != pin["tag"]):
        raise ValueError("unsupported Soda platform or release")
    arch = host_architecture(platform.split("/")[1])
    archive_name = f"{tag}-{arch}.tar.xz"
    asset = uploaded_asset(release, repository, tag, archive_name)
    required = {}
    if tag == pin["tag"]:
        locked = pin["assets"][platform]
        if (source["family"] != "soda" or source["repository"] != policy["repository"]
                or tag != f"soda-{source['version']}" or source["tagObject"] != pin["revision"]
                or target != pin["revision"] or release["prerelease"] or release["id"] != pin["releaseId"]
                or asset["id"] != locked["id"] or asset["size"] != locked["size"]
                or asset["digest"] != "sha256:" + locked["sha256"]):
            raise ValueError("paired Soda release identity mismatch")
        required = soda_inventory(arch)
    expected = asset["browser_download_url"]
    tar = inputs / "runner.tar.xz"
    downloaded = fetch(expected, tar, limit=384 * 1024**2, sha256=asset["digest"][7:], size=asset["size"])
    top = archive_name.removesuffix(".tar.xz")
    with tarfile.open(tar, "r:xz") as archive:
        total = 0
        members = set()
        inventory = {}
        for member in archive:
            path = Path(member.name)
            total += member.size
            if (not path.parts or path.parts[0] != top or ".." in path.parts or member.name in members
                    or total > 2 * 1024**3 or len(members) >= 30_000):
                raise ValueError("unexpected Soda archive layout or size")
            members.add(member.name)
            relative = str(path.relative_to(top))
            if relative in required:
                if not member.isfile() or member.size > 64 * 1024**2 or relative in inventory:
                    raise ValueError(f"invalid Soda member {relative}")
                with archive.extractfile(member) as stream:
                    inventory[relative] = soda_member(relative, stream.read(), required[relative])
        if inventory.keys() != required.keys():
            raise ValueError("missing required Soda runner files")
        mono = [name for name in members if re.fullmatch(
            rf"{re.escape(top)}/share/wine/mono/wine-mono-\d+\.\d+\.\d+-x86\.msi", name)]
        if len(mono) != 1:
            raise ValueError("no unique bundled Mono installer in Soda")
        with archive.extractfile(mono[0]) as stream:
            bundled = {"member": mono[0], "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return {**downloaded, "platform": platform, "inventory": inventory, "releaseId": release["id"], "assetId": asset["id"], "bundledMono": bundled}


def prepare(discovery: Path, destination: Path, family: str, cage_revision: str,
            release_metadata: Path | None = None) -> None:
    policy = json.loads((BUILD / "policy.json").read_text())
    source, selection_key = select(discovery, family, cage_revision)
    provider = policy["producers"][family]
    revision = source["sourceRevision"]
    arm = source["platform"] == "linux/arm64" and family == "soda"
    if (not re.fullmatch(r"[a-f0-9]{40}", revision) or (source["platform"] != "linux/amd64" and not arm)
            or not re.fullmatch(r"\d+\.\d+(?:-\d+)?", source["version"])):
        raise ValueError("invalid upstream release identity")
    destination.mkdir()
    context = destination / "context"
    inputs = context / "inputs"
    inputs.mkdir(parents=True)
    evidence = destination / "metadata"
    evidence.mkdir(mode=0o700)
    dependency_policy = policy["producers"][provider.get("dependencyPolicy", family)]
    package_names = policy["debianPackages"] + dependency_policy.get("debianPackages", [])
    if arm:
        policy = {**policy, **provider["arm64"]}
        package_names = policy["debianPackages"]
    if provider["format"] == "winehq-deb":
        packages = winehq_packages(policy, source["version"], evidence / "winehq", inputs / "wine")
        source_file = fetch(f"https://raw.githubusercontent.com/wine-mirror/wine/{revision}/dlls/appwiz.cpl/addons.c",
                            evidence / "addons.c", limit=256_000)
        addon = (evidence / "addons.c").read_text()
        mono_version = re.search(r'^#define MONO_VERSION "(\d+\.\d+\.\d+)"$', addon, re.M)
        mono_hash = re.search(r'^#define MONO_SHA "([0-9a-f]{64})"$', addon, re.M)
        if not mono_version or not mono_hash:
            raise ValueError("cannot lock the x86 Wine Mono MSI expected by this source revision")
        filename = f"wine-mono-{mono_version[1]}-x86.msi"
        (inputs / "mono").mkdir()
        mono = fetch(f"https://github.com/wine-mono/wine-mono/releases/download/wine-mono-{mono_version[1]}/{filename}",
                     inputs / "mono" / filename, limit=256 * 1024**2, sha256=mono_hash[1])
        metadata_dir = evidence / "winehq"
        producer_inputs = {
            "packages": packages, "mono": mono, "monoSource": source_file,
            "winehqSigningKey": policy["winehqKey"],
            "winehqMetadata": {name: digest(metadata_dir / name)
                               for name in ("InRelease", "Packages-amd64.gz", "Packages-i386.gz")},
        }
        package_names.append("winehq-devel")
    elif provider["format"] == "github-tar-xz":
        producer_inputs = {"binary": soda_asset(provider, source, evidence, inputs, release_metadata)}
    else:
        raise ValueError(f"unknown producer format for {family}")
    winetricks = policy["winetricks"]
    script = fetch(f"https://raw.githubusercontent.com/Winetricks/winetricks/{winetricks['revision']}/src/winetricks",
                   inputs / "winetricks", limit=4_000_000, sha256=winetricks["sha256"])
    if arm:
        from runtime.fex import stage
        producer_inputs["fex"] = stage("soda", producer_inputs["binary"]["inventory"], inputs / "fex.tar", evidence)
        shutil.copy2(ROOT / "runtime/container_init.py", context)
    else:
        shutil.copytree(ROOT / "container/selkies/root", context / "root", symlinks=True)
    shutil.copy2(ROOT / "container/common/wine-env.sh", context)
    shutil.copy2(ROOT / "runtime/pixelflux.py", context)
    shutil.copy2(BUILD / "Dockerfile", context)
    definition = {
        "schemaVersion": LOCK_SCHEMA, "cageRevision": cage_revision, "selectionKey": selection_key, "source": source,
        "baseImage": policy["baseImage"], "baseConfig": policy["baseConfig"],
        "debianSnapshot": policy["debianSnapshot"], "debianInReleaseSha256": policy["debianInReleaseSha256"],
        "debianPackages": package_names, "format": provider["format"], "channel": provider["channel"],
        **producer_inputs,
        "winetricks": {**script, "revision": winetricks["revision"]},
    }
    write_json(destination / "inputs.json", definition)


def finalize(destination: Path) -> None:
    definition = json.loads((destination / "inputs.json").read_text())
    inputs = destination / "context/inputs"
    dependencies = []
    listed = set()
    allowed = {"arm64", "all"} if definition["source"]["platform"] == "linux/arm64" else {"amd64", "i386", "all"}
    for line in (inputs / "dependencies.tsv").read_text().splitlines():
        filename, name, architecture, version = line.split("\t")
        if not re.fullmatch(r"[A-Za-z0-9.%+_~:-]+\.deb", filename) or filename in listed:
            raise ValueError("invalid resolved dependency filename")
        if architecture not in allowed:
            raise ValueError("wrong native dependency architecture")
        listed.add(filename)
        package = inputs / "debs" / filename
        dependencies.append({"package": name, "architecture": architecture, "version": version,
                             "filename": package.name, "sha256": digest(package), "size": package.stat().st_size})
    if not listed or listed != {file.name for file in (inputs / "debs").glob("*.deb")}:
        raise ValueError("resolved dependency list does not match downloaded artifacts")
    artifacts = {f"debs/{item['filename']}": item for item in dependencies}
    artifacts.update({f"wine/{item['filename']}": item for item in definition.get("packages", [])})
    if "mono" in definition:
        artifacts[f"mono/{definition['mono']['filename']}"] = definition["mono"]
    if "binary" in definition:
        artifacts["runner.tar.xz"] = definition["binary"]
    if "fex" in definition:
        artifacts["fex.tar"] = definition["fex"]
    artifacts["winetricks"] = definition["winetricks"]
    (inputs / "SHA256SUMS").write_text("".join(f"{item['sha256']}  {name}\n" for name, item in sorted(artifacts.items())))
    definition["dependencies"] = sorted(dependencies, key=lambda item: (item["package"], item["architecture"]))
    write_json(destination / "candidate.json", {**definition, "id": identity(definition)})


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare(Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(), sys.argv[4], sys.argv[5],
                Path(sys.argv[6]).resolve() if len(sys.argv) > 6 else None)
    elif sys.argv[1] == "metadata":
        capture_release_metadata(Path(sys.argv[2]), sys.argv[3], sys.argv[4], Path(sys.argv[5]))
    elif sys.argv[1] == "finalize":
        finalize(Path(sys.argv[2]).resolve())
    elif sys.argv[1] == "select":
        print(select(Path(sys.argv[2]), sys.argv[3], sys.argv[4])[1])
    else:
        raise SystemExit("expected metadata, prepare, finalize or select")
