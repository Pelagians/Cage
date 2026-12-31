"""Proton owns prefix setup and runs under its own container runtime."""
import fcntl

from core.sources import sha256_file
from runtime import desktop_launch as desktop
from runtime.catalog import get_provider

# The parent pins the branch of each extension. Keep the launcher paths stable.
PAYLOADS = {"depot": "io.github.Pelagians.Cage.SteamRT", "ge": "io.github.Pelagians.Cage.Proton"}
PV = "share/cage/depot/extra/pv"


def lock(provider):
    entry = get_provider(provider)
    if entry and entry.get("launcher") == "umu":
        return entry.get("sharedFlatpak")
    return None


def verify_installed(root, target):
    # Flatpak authenticates the archives, but the extracted files are outside
    # the OSTree commit. Check every byte and link before starting UMU.
    payload = []
    for name in PAYLOADS:
        path = root / name
        extra = f"share/cage/{name}/extra"
        if not path.is_symlink() or str(path.readlink()) != f"../{extra}/{name}":
            raise desktop.DesktopError("unexpected Proton deployment layout")
        # The Tools approval covers the assembled pv subtree separately.
        base = desktop._real_path(root.parent, extra)
        if {p.name for p in base.iterdir()} != ({"depot", "pv"} if name == "depot" else {"ge"}):
            raise desktop.DesktopError("unexpected Proton inventory")
        payload.extend(r for r in desktop.inventory_tree(base, state_snapshot=True)
                       if r["path"].split("/", 1)[0] == name)
    if desktop.digest_json(payload) != target["extraDigest"]:
        raise desktop.DesktopError("unexpected installed Proton inventory")
    verify(root, target)


def verify(root, target):
    for name, expected in target["pins"].items():
        path = root / name
        if not path.is_file() or sha256_file(path) != expected:
            raise desktop.DesktopError(f"unexpected Proton component: {name}")


def quiescent(root):
    """The portal can outlive the launcher. Check PV's actual preparation and view locks."""
    directory = desktop._real_path(root, "pv")
    for path in [directory / ".ref", *directory.glob("tmp-*/usr/.ref")]:
        path = desktop._real_path(directory, path.relative_to(directory))
        if path.exists():
            with path.open("r+b") as stream:
                try:
                    fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise desktop.DesktopError("Proton is still using this application's runtime") from exc


def check_setup(generation):
    # A launcher that stopped before Proton initialized the prefix cannot commit a trial.
    for name in ("tracked_files", "version", "pfx/system.reg"):
        path = desktop._real_path(generation, name)
        if not path.is_file() or not path.stat().st_size:
            raise desktop.DesktopError("Proton did not finish prefix setup")


def command(root, generation, environment):
    # UMU replaces a missing or linked pfx with a self-reference.
    if not desktop._real_path(generation, "pfx/drive_c").is_dir():
        raise desktop.DesktopError("missing Proton prefix")
    for key in list(environment):
        if key.startswith(("WINE", "UMU_", "STEAM_", "PROTON", "PRESSURE_VESSEL_")):
            del environment[key]
    scratch = desktop._real_path(root, "pv")
    scratch.mkdir(exist_ok=True)
    environment.update(WINEPREFIX=str(generation), GAMEID="umu-default",
                       PROTONPATH="/usr/cage/ge", RUNTIMEPATH="/usr/cage/depot",
                       PRESSURE_VESSEL_PREFIX="/usr/cage/tools/pv", PRESSURE_VESSEL_VARIABLE_DIR=str(scratch),
                       UMU_FOLDERS_PATH=str(root), PROTONFIXES_DISABLE="1", PROTONFIXES_DISABLE_UPSCALERS="1",
                       PROTON_ENABLE_NGX_UPDATER="0", WINETRICKS_LATEST_VERSION_CHECK="disabled")
    return ["/usr/bin/python3", "-B", "/usr/cage/tools/pv/bin/umu-run"]
