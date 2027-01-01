"""Fresh desktop consumer state inside the current qualification's workspace."""
import os
from pathlib import Path
import shutil
import subprocess


def private_profile(work):
    """Isolate application data even for two consumers of the same installation."""
    home = work / "home"
    home.mkdir(mode=0o700)
    os.environ.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
                      XDG_CACHE_HOME=str(home / ".cache"), XDG_STATE_HOME=str(home / ".local/state"))
    return home


def private_home(work, *, runtime=True, installed=False):
    home = private_profile(work)
    (home / ".config").mkdir()
    (home / "Documents").mkdir()
    (home / ".config/user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Documents"\n')
    if installed:
        # Borrow only an explicit existing store for a launch-only proof.
        os.environ["FLATPAK_USER_DIR"] = str(Path(os.environ["FLATPAK_USER_DIR"]).resolve(strict=True))
    else:
        store = work / "flatpak"
        store.mkdir(mode=0o700)
        system = home / "system"
        os.environ.update(FLATPAK_USER_DIR=str(store), FLATPAK_SYSTEM_DIR=str(system))
        # Desktop exports and identity checks search both scopes. Older
        # Flatpak clients fail if the private system repository is missing.
        # Open the new empty path as a user store, without a system helper.
        if shutil.which("flatpak"):
            subprocess.run(["flatpak", "config", "--user", "--unset", "languages"], check=True, timeout=60,
                           env=dict(os.environ, FLATPAK_USER_DIR=str(system)))
    if runtime:
        (work / "run").mkdir(mode=0o700)
        os.environ["XDG_RUNTIME_DIR"] = str(work / "run")
    return home


def desktop_candidate(package, receipt, app):
    """Adapt an already checked local desktop export for managed launch trials."""
    plan = receipt["plan"]
    entry = dict(format=plan["format"], architecture="x86_64", plan=plan, recipeDigest=plan["sourceManifestDigest"],
                 package=dict(name=package.name, sha256=receipt["sha256"]))
    if plan["format"] == "flatpak":
        entry["flatpakCommit"] = receipt["commit"]
    return dict(entry=entry, directory=str(package.parent), digest=receipt["sha256"], manifest={"application": {"id": app}})


def verify_platform(store, target, evidence=None):
    from builder.flatpak import run_flatpak
    ref = "runtime/" + "/".join(target[key] for key in ("platform", "architecture", "branch"))
    commit = run_flatpak(["info", "--user", "--show-commit", ref], store=store, timeout=60)
    if evidence:
        if __package__:
            from .qualification import save_receipt
        else:
            from qualification import save_receipt
        evidence.parent.mkdir(parents=True, exist_ok=True)
        save_receipt(evidence, {"expected": target["platformCommit"], "observed": commit})
    if commit != target["platformCommit"]:
        raise ValueError(f"wrong pinned Flatpak runtime in {store}")


def install_pinned_platform(work, donor, target, evidence=None):
    """The managed adapter requires a user-scope runtime. Import just its commit offline."""
    if not donor or not (Path(donor) / "repo").is_dir():
        raise ValueError("provide a prepared Flatpak user installation")
    store = Path(os.environ["FLATPAK_USER_DIR"])
    if store != work / "flatpak" or store.is_symlink() or any(store.iterdir()):
        raise ValueError("expected an empty private Flatpak user installation")
    platform, arch, branch = (target[key] for key in ("platform", "architecture", "branch"))
    verify_platform(donor, target)
    bundle = work / "platform.flatpak"
    if bundle.exists() or bundle.is_symlink():
        raise FileExistsError(bundle)
    subprocess.run(["flatpak", "build-bundle", "--runtime", "--arch=" + arch,
                    Path(donor) / "repo", bundle, platform, branch], check=True, timeout=600)
    subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-deps",
                    "--no-related", "--bundle", bundle], check=True, timeout=600)
    verify_platform(store, target, evidence)
    bundle.unlink()
