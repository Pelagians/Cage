"""Small, stdlib-only desktop launch contract, also shipped inside exports."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import re


# Standalone exports include the complete inventory module first. Unbundled
# container adapters load the same module beside this file under Python -I.
if __package__:
    from .desktop_inventory import DesktopError, _members, _real_path, digest_json, inventory_tree
elif "inventory_tree" not in globals():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from desktop_inventory import DesktopError, _members, _real_path, digest_json, inventory_tree


def standalone_bytes():
    """Keep one sealed launcher, without a second lookup in exported applications."""
    path = Path(__file__)
    return path.with_name("desktop_inventory.py").read_bytes() + b"\n" + path.read_bytes()


def desktop_entry(plan, command, *, icon=None, suffix=''):
    """Shared desktop metadata; offer Open With without changing defaults."""
    desktop = plan['desktop']
    def value(text):
        return text.replace('\\', '\\\\')
    return ('[Desktop Entry]\nType=Application\nName=' + value(desktop['name']) + suffix
            + '\nComment=' + value(desktop['summary']) + '\nExec=' + command
            + '\nIcon=' + (icon or desktop['id']) + '\nCategories='
            + ';'.join(desktop['categories']) + ';\nTerminal=false\n'
            + ('MimeType=' + ';'.join(plan['mimeTypes']) + ';\n' if plan.get('mimeTypes') else ''))


def document_arguments(files):
    """Translate selected local files, including new files in accessible folders."""
    from urllib.parse import urlsplit, unquote
    arguments = []
    for name in files:
        if not name or any(ord(c) < 32 for c in name):
            raise DesktopError('document path must be a nonempty single-line path')
        if name.startswith('file:'):
            uri = urlsplit(name)
            if uri.netloc not in ('', 'localhost') or uri.query or uri.fragment or not uri.path.startswith('/'):
                raise DesktopError('only local file URIs are supported')
            name = unquote(uri.path)
        elif '://' in name:
            raise DesktopError('only local document paths are supported')
        path = Path(name).absolute()
        if any(ord(c) < 32 or c in '\\:*?"<>|' for c in str(path)):
            raise DesktopError('document path contains characters Wine cannot represent: ' + str(path))
        if path.exists():
            if not path.is_file() or not os.access(path, os.R_OK):
                raise DesktopError('document is not a readable file: ' + str(path))
        elif path.is_symlink() or not path.parent.is_dir() or not os.access(path.parent, os.W_OK):
            raise DesktopError('file is missing or inaccessible with this package\'s permissions: ' + str(path))
        arguments.append('Z:' + str(path).replace('/', '\\'))
    return arguments


def host_dpi():
    """Read the X11/XWayland logical DPI, never infer scale from physical size."""
    import ctypes
    try:
        xlib = ctypes.CDLL('libX11.so.6')
        xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        xlib.XOpenDisplay.restype = ctypes.c_void_p
        xlib.XResourceManagerString.argtypes = [ctypes.c_void_p]
        xlib.XResourceManagerString.restype = ctypes.c_char_p
        xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = xlib.XOpenDisplay(None)
        if not display:
            return 96
        try:
            resource = (xlib.XResourceManagerString(display) or b'').decode('utf-8', errors='replace')
        finally:
            xlib.XCloseDisplay(display)
        match = re.search(r'(?mi)^Xft[.*]dpi\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*$', resource)
        return max(96, min(384, round(float(match[1])))) if match else 96
    except (OSError, ValueError):
        return 96


def display_preferences(root):
    path = _real_path(root, 'display.json')
    if path.exists() and not path.is_file():
        raise DesktopError('display preference is not a regular file; state retained')
    value = json.loads(path.read_text()) if path.exists() else {'dpi': 'auto'}
    if not isinstance(value, dict) or set(value) != {'dpi'} or not (value['dpi'] in ('auto', 'preserve') or
            type(value['dpi']) is int and 96 <= value['dpi'] <= 384):
        raise DesktopError('invalid display preference; state retained')
    return value


def verify_wayland_driver(wine, target=None):
    """Inspect modules in the exact native runtime before touching a prefix."""
    executable=Path(shutil.which(str(wine)) or wine).resolve()
    root=executable.parent.parent
    arm = target is not None and target.get('architecture')=='aarch64' and target.get('provider')=='wine-arm64ec'
    architecture = 'aarch64' if arm else 'x86_64'
    directories = ('lib64/wine-wow64/wine',) if arm else ('lib/wine','lib64/wine')
    files=[]
    for suffix in (architecture+'-windows/winewayland.drv',architecture+'-unix/winewayland.so'):
        matches=list({(root/base/suffix).resolve():root/base/suffix for base in directories
                      if (root/base/suffix).is_file() and (root/base/suffix).stat().st_size>0}.values())
        if len(matches)!=1:
            raise DesktopError('selected runtime lacks an unambiguous native Wayland driver: '+suffix)
        path=matches[0]
        files.append({'path':str(path.relative_to(root)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    return {'backend':'wayland','files':files}


def prefix_dpi(prefix):
    path = _real_path(prefix, 'user.reg')
    if not path.is_file():
        return None
    content = path.read_text(errors='replace')
    section = re.search(r'(?m)^\[Control Panel\\\\Desktop\][^\n]*\n([^\[]*)', content)
    match = re.search(r'(?m)^"LogPixels"=dword:([a-fA-F0-9]+)$', section[1]) if section else None
    return int(match[1], 16) if match else None


def configure_fonts(plan, prefix, wine, server, environment, root, lock_fd):
    if not plan.get('display'):
        return
    # Wine's GDI family enumeration does not use fontconfig aliases as Windows
    # font names. Replacements apply only when the real family is absent; keep
    # all existing user replacements and application font preferences.
    replacements = {'Courier New': 'Liberation Mono', 'Consolas': 'DejaVu Sans Mono',
                    'Lucida Console': 'DejaVu Sans Mono', 'Arial': 'Liberation Sans',
                    'Times New Roman': 'Liberation Serif', 'Tahoma': 'DejaVu Sans',
                    'MS Sans Serif': 'Liberation Sans', 'Segoe UI': 'Carlito'}
    registry = _real_path(prefix, 'user.reg')
    content = registry.read_text(errors='replace') if registry.exists() else ''
    section = re.search(r'(?m)^\[Software\\\\Wine\\\\Fonts\\\\Replacements\][^\n]*\n([^\[]*)', content)
    existing = {name.casefold() for name in re.findall(r'(?m)^"([^"]+)"=', section[1])} if section else set()
    missing = {name: target for name, target in replacements.items() if name.casefold() not in existing}
    if not missing:
        return
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-16', suffix='.reg',
                                     dir=_real_path(prefix, 'drive_c'), delete=False) as handle:
        path = Path(handle.name)
        handle.write('Windows Registry Editor Version 5.00\n\n[HKEY_CURRENT_USER\\Software\\Wine\\Fonts\\Replacements]\n')
        handle.writelines('"' + name + '"="' + target + '"\n' for name, target in missing.items())
    try:
        result = _run_application([wine, 'reg.exe', 'import', 'C:\\' + path.name], server,
                                 environment, prefix, root, locked=True, lock_fd=lock_fd)
        if result:
            raise DesktopError('could not configure missing font fallbacks; state retained')
    finally:
        path.unlink(missing_ok=True)


def monitor_size():
    """Prefer an active primary monitor over a multi-monitor root size."""
    import ctypes as c

    class Monitor(c.Structure):
        _fields_ = [('name', c.c_ulong), *((name, c.c_int) for name in
                    'primary automatic count x y width height mm_width mm_height'.split()),
                    ('outputs', c.POINTER(c.c_ulong))]

    try:
        x = c.CDLL('libX11.so.6')
        rr = c.CDLL('libXrandr.so.2')
    except OSError as exc:
        raise DesktopError('monitor selection requires XRandR') from exc
    x.XOpenDisplay.restype = c.c_void_p
    x.XDefaultRootWindow.restype = c.c_ulong
    rr.XRRGetMonitors.restype = c.POINTER(Monitor)
    display = c.c_void_p(x.XOpenDisplay(None))
    if not display:
        raise DesktopError('cannot open X11 display to select a resolution')
    try:
        count = c.c_int()
        root = c.c_ulong(x.XDefaultRootWindow(display))
        monitors = rr.XRRGetMonitors(display, root, 1, c.byref(count))
        if monitors:
            try:
                active = [m for m in monitors[:count.value] if m.width > 0 and m.height > 0]
                if active:
                    primary = next((m for m in active if m.primary), active[0])
                    return primary.width, primary.height
            finally:
                rr.XRRFreeMonitors(monitors)
    finally:
        x.XCloseDisplay(display)
    raise DesktopError('cannot determine the active monitor resolution')


RESOLUTION_FIELDS = {
    "resolutionRegistry": {"key", "width", "height"},
    "resolutionIni": {"path", "section", "width", "height"},
    "resolutionArgs": {"args"},
}
DISPLAY_DEFAULTS = {"dpi", *RESOLUTION_FIELDS}


def validate_display_defaults(result):
    if "dpi" in result and (type(result["dpi"]) is not int or not 96 <= result["dpi"] <= 384):
        raise DesktopError("desktop.dpi must be an integer from 96 to 384")
    targets = RESOLUTION_FIELDS.keys() & result.keys()
    if not targets:
        return
    if len(targets) != 1:
        raise DesktopError("choose only one desktop resolution target")
    (name,) = targets
    target = result[name]
    fields = RESOLUTION_FIELDS[name]
    if not isinstance(target, dict) or set(target) - {"modes"} != fields:
        raise DesktopError(f"invalid desktop.{name} fields")
    if "modes" in target:
        modes = target["modes"]
        if (not isinstance(modes, list) or not modes
                or any(not isinstance(pair, list) or len(pair) != 2
                       or any(type(n) is not int or not 1 <= n <= 65535 for n in pair) for pair in modes)):
            raise DesktopError(f"desktop.{name}.modes needs a nonempty list of [width, height] pairs")
    if name == "resolutionArgs":
        args = target["args"]
        if not isinstance(args, list) or not all(isinstance(a, str) and a and a.isprintable() for a in args):
            raise DesktopError("desktop.resolutionArgs.args must be a list of nonempty strings")
        text = " ".join(args)
        remaining = text.replace("{width}", "").replace("{height}", "")
        if "{width}" not in text or "{height}" not in text or "{" in remaining or "}" in remaining:
            raise DesktopError("desktop.resolutionArgs requires {width} and {height} and no other placeholders")
    elif (not all(isinstance(target[k], str) and target[k].strip() and target[k].isprintable() for k in fields)
          or target["width"].casefold() == target["height"].casefold()):
        raise DesktopError(f"desktop.{name} needs nonempty fields and distinct width and height names")
    elif name == "resolutionRegistry":
        if (not re.fullmatch(r"HK(?:CU|LM)\\Software(?:\\[^\\\[\]]+)+", target["key"])
                or any(part in (".", "..") for part in target["key"].split("\\"))
                or any(target[k].startswith(("/", "-")) for k in ("width", "height"))):
            raise DesktopError("desktop.resolutionRegistry needs a Software key and valid value names")
    elif (not target["path"].lower().startswith(("c:/", "c:\\"))
          or not target["path"].lower().endswith(".ini")
          or any(not re.fullmatch(r"[\w./ -]+", target[k], re.ASCII) or target[k] != target[k].strip()
                 for k in ("section", "width", "height"))):
        raise DesktopError("desktop.resolutionIni needs a C: INI path and simple section and key names")
    return target


def select_resolution(monitor, modes):
    """Prefer the closest aspect ratio, then the largest fitting mode."""
    from fractions import Fraction

    width, height = monitor
    fits = [(w, h) for w, h in modes if w <= width and h <= height]
    if not fits:
        raise DesktopError("no configured resolution fits the active monitor")
    aspect = Fraction(width, height)
    return min(fits, key=lambda m: (abs(Fraction(*m) - aspect), -m[0] * m[1]))


def resolve_display(plan, root, prefix, *, previous_prefix=None):
    """Resolve without writes so diagnostics and launch use identical precedence."""
    desktop = plan.get('desktop', {})
    target = validate_display_defaults(desktop)
    preference = display_preferences(root)
    explicit = (root / 'display.json').exists()
    selected = preference['dpi']
    source = previous_prefix or prefix
    current = prefix_dpi(prefix)
    original = prefix_dpi(source) if previous_prefix else current
    marker = _real_path(source, '.cage-display.json')
    last = None
    if marker.exists():
        value = json.loads(marker.read_text())
        if (not isinstance(value, dict) or set(value) != {'dpi'}
                or value['dpi'] is not None and type(value['dpi']) is not int):
            raise DesktopError('invalid Wine DPI marker')
        last = value['dpi']
    custom = selected == 'auto' and original is not None and original != (96 if last is None else last)
    host = host_dpi()
    if selected == 'preserve' or custom:
        if previous_prefix and original is not None and not 96 <= original <= 384:
            raise DesktopError('custom Wine DPI outside the qualified migration range; old state retained')
        mode, desired = ('custom' if custom else 'preserve'), original
    elif selected != 'auto':
        mode, desired = 'user', selected
    elif not explicit and 'dpi' in desktop:
        mode, desired = 'recipe', desktop['dpi']
    else:
        mode, desired = 'host', host
    info = dict(preference=preference, preferenceExplicit=explicit, recipeDpi=desktop.get('dpi'),
                hostDpi=host, currentDpi=current, effectiveDpi=desired, dpiSource=mode)
    if target:
        monitor = monitor_size()
        info['monitorSize'] = monitor
        info['resolution'] = select_resolution(monitor, target['modes']) if 'modes' in target else monitor
    return info


def _set_ini_resolution(prefix, target, resolution):
    """Replace only two existing decimal values, preserving the rest byte for byte."""
    path = windows_path(prefix, target["path"])
    path = _real_path(prefix, path.relative_to(prefix))
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 1024 * 1024:
        raise DesktopError("resolutionIni needs an existing private INI file up to 1 MiB")
    original = path.read_bytes()
    if b"\0" in original:
        raise DesktopError("resolutionIni needs ASCII-compatible text")
    section = target["section"].lower().encode()
    values = {target[k].lower().encode(): str(n).encode() for k, n in zip(("width", "height"), resolution)}
    active = seen = False
    found = set()
    lines = original.splitlines(keepends=True)
    for i, line in enumerate(lines):
        text = line.removeprefix(b"\xef\xbb\xbf") if i == 0 else line
        if text.lstrip().startswith(b"["):
            header = re.fullmatch(rb"\[([^\]]+)\]\s*([;#].*)?", text.strip())
            active = bool(header and header[1].strip().lower() == section)
            if active and seen:
                raise DesktopError("duplicate resolutionIni section")
            seen |= active
        elif active:
            label, sep, value = line.partition(b"=")
            key = label.strip().lower()
            if sep and key in values:
                match = re.fullmatch(rb"[ \t]*([0-9]+)[ \t]*(?:[;#][^\r\n]*)?[\r\n]*", value)
                if key in found or not match:
                    raise DesktopError("duplicate or nonnumeric resolutionIni value")
                found.add(key)
                lines[i] = label + sep + value[:match.start(1)] + values[key] + value[match.end(1):]
    if found != values.keys():
        raise DesktopError("missing resolutionIni section or dimension")
    updated = b"".join(lines)
    if updated != original:
        _atomic_write(path, updated)


def configure_display(plan, root, prefix, wine, server, environment, lock_fd, *, previous_prefix=None):
    if not plan.get('display'):
        return []
    info = resolve_display(plan, root, prefix, previous_prefix=previous_prefix)
    desired = info['effectiveDpi']
    marker = _real_path(prefix, '.cage-display.json')
    desktop = plan.get('desktop', {})
    args = []
    registry = desktop.get('resolutionRegistry')
    if registry:
        for dimension, value in zip(('width', 'height'), info['resolution']):
            command = [wine, 'reg.exe', 'add', registry['key'], '/v', registry[dimension],
                       '/t', 'REG_DWORD', '/d', str(value), '/f']
            if _run_application(command, server, environment, prefix, root, locked=True, lock_fd=lock_fd):
                raise DesktopError('could not set application display ' + dimension)
    elif 'resolutionIni' in desktop:
        _set_ini_resolution(prefix, desktop['resolutionIni'], info['resolution'])
    elif 'resolutionArgs' in desktop:
        width, height = map(str, info['resolution'])
        args = [a.replace('{width}', width).replace('{height}', height) for a in desktop['resolutionArgs']['args']]
    if desired is None:
        return args
    if info['currentDpi'] != desired:
        result = _run_application([wine, 'reg.exe', 'add', r'HKCU\Control Panel\Desktop',
                                  '/v', 'LogPixels', '/t', 'REG_DWORD', '/d', str(desired), '/f'],
                                 server, environment, prefix, root, locked=True, lock_fd=lock_fd)
        if result:
            raise DesktopError('could not configure Wine display DPI; application state retained')
    if info['dpiSource'] == 'custom':
        _write_state_record(root / 'display.json', {'dpi': desired if 96 <= desired <= 384 else 'preserve'})
    if info['dpiSource'] != 'preserve' and 96 <= desired <= 384:
        _write_state_record(marker, {'dpi': desired})
    return args


# Run outside the launcher's process. Loader faults, X errors and hangs must
# never reach Wine or cause a second application launch.
_GLX_PROBE = r"""
import ctypes as c, json
P, I, U = c.c_void_p, c.c_int, c.c_uint
gl = c.CDLL("libGL.so.1")
x = c.CDLL("libX11.so.6")
def call(lib, name, result, *args):
    return c.CFUNCTYPE(result, *(type(a) for a in args))((name, lib))(*args)

display = P(call(x, "XOpenDisplay", P, P()))
if not display:
    raise SystemExit(1)
screen = I(call(x, "XDefaultScreen", I, display))
# GLX_DRAWABLE_TYPE=PBUFFER_BIT, GLX_RENDER_TYPE=RGBA_BIT
attrs = (I*5)(0x8010, 4, 0x8011, 1, 0)
count = I()
configs = call(gl, "glXChooseFBConfig", c.POINTER(P), display, screen, c.cast(attrs, P), c.pointer(count))
if not configs or not count.value:
    raise SystemExit(1)
config = P(configs[0])
size = (I*5)(0x8041, 1, 0x8040, 1, 0)
surface = c.c_ulong(call(gl, "glXCreatePbuffer", c.c_ulong, display, config, c.cast(size, P)))
ctx = P(call(gl, "glXCreateNewContext", P, display, config, I(0x8014), P(), I(1)))
if not ctx or not surface or not call(gl, "glXMakeCurrent", I, display, surface, ctx):
    raise SystemExit(1)
extensions = call(gl, "glXQueryExtensionsString", c.c_char_p, display, screen) or b""
if b"GLX_MESA_query_renderer" not in extensions.split() or not call(gl, "glXIsDirect", I, display, ctx):
    raise SystemExit(1)
address = call(gl, "glXGetProcAddressARB", P, c.c_char_p(b"glXQueryCurrentRendererIntegerMESA"))
accelerated = U()
if not address or not c.CFUNCTYPE(I, I, P)(address)(0x8186, c.byref(accelerated)):
    raise SystemExit(1)
renderer, version = (call(gl, "glGetString", c.c_char_p, U(k)).decode() for k in (0x1f01, 0x1f02))
print(json.dumps(dict(renderer=renderer, version=version, accelerated=bool(accelerated.value))))
"""


def _probe_glx(environment):
    try:
        proc = subprocess.run([sys.executable, "-I", "-S", "-c", _GLX_PROBE], env=environment,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        if not proc.returncode:
            return json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


class GraphicsError(DesktopError):
    """Safe, actionable preflight errors, including for the shared launcher."""


def renderer_mode(mode):
    if mode not in ("auto", "hardware", "software"):
        raise GraphicsError("renderer must be auto, hardware or software")
    return mode


def select_renderer(environment, mode, permitted):
    """Verify Mesa GLX in the actual namespace, before touching application state."""
    renderer_mode(mode)
    for key in list(environment):
        if key.startswith(("LIBGL_DRIVERS_", "__GLX_", "__EGL_VENDOR_", "GBM_", "MESA_LOADER_", "GALLIUM_PIPE_")):
            environment.pop(key)
    if mode == "hardware" and not permitted:
        raise GraphicsError("hardware rendering requires GPU permission")
    if not environment.get("DISPLAY"):
        raise GraphicsError("OpenGL verification requires an X11/XWayland display")
    reason = None
    if permitted and mode != "software":
        observed = _probe_glx(environment)
        if observed and observed["accelerated"]:
            if mode == "hardware":
                # Keep the loader's existing exclusions and skip Mesa's CPU ICD.
                key = "VK_LOADER_DRIVERS_DISABLE"
                environment[key] = ",".join(filter(None, (environment.get(key), "lvp_icd*")))
            return observed, None
        reason = "native GLX initialization failed" if not observed else "native GLX selected software"
        if mode == "hardware":
            raise GraphicsError("hardware rendering unavailable: " + reason + "; check DRI access and Mesa drivers")
    elif mode == "auto":
        reason = "GPU access unavailable"
    environment.update(LIBGL_ALWAYS_SOFTWARE="true", GALLIUM_DRIVER="llvmpipe")
    observed = _probe_glx(environment)
    if not observed or observed["accelerated"] or not observed["renderer"].lower().startswith("llvmpipe"):
        raise GraphicsError("cannot verify LLVMpipe; check the display and Mesa software driver")
    # GL variables do not affect Vulkan when DRI remains visible (e.g. Flatpak).
    # Filter discovered manifests, without injecting host paths or changing DLLs.
    environment["VK_LOADER_DRIVERS_SELECT"] = "lvp_icd*"
    return observed, reason


def configure_renderer(environment, mode, permitted):
    observed, reason = select_renderer(environment, mode, permitted)
    if environment.get("CAGE_GRAPHICS_DIAGNOSTICS") == "1":
        print("Cage graphics " + json.dumps(dict(requested=mode, permitted=permitted,
              verified="GLX", fallback=reason, **observed)), file=sys.stderr, flush=True)


def desktop_renderer(plan, environment):
    """A mode can restrict a grant. Only the host/Flatpak may confer it."""
    if plan.get("state", {}).get("managerVersion") == 2:
        capabilities = plan["capabilities"]
        requested = capabilities["contract"]["execution"].get("renderer")
        mode = environment.pop("CAGE_RENDERER", requested)
        allowed = environment.pop("CAGE_GPU_ALLOWED", None) == "1" and any(
            (item["grant"] or {}).get("class") == "gpu" for item in capabilities["requests"])
        if requested is None:
            return
    elif plan.get("format") == "flatpak":
        allowed = "--device=dri" in plan.get("permissions", [])
        mode = os.environ.get("CAGE_RENDERER", plan.get("renderer", "auto" if allowed else None))
        if allowed:
            import configparser
            info = configparser.ConfigParser(interpolation=None)
            info.read("/.flatpak-info")
            allowed = "dri" in info.get("Context", "devices", fallback="").split(";")
    elif plan.get("format") == "appimage":
        allowed = plan.get("permissions", {}).get("explicitHostAccessAccepted") is True
        mode = os.environ.get("CAGE_RENDERER")
    else:
        return
    if mode is not None:
        configure_renderer(environment, mode, allowed)


def plan_identity(plan):
    if plan.get('state', {}).get('managerVersion') == 2:
        target = json.loads(json.dumps(plan['target']))
        if isinstance(target.get('runtime'), dict):
            target['runtime'].pop('network', None)
        # Compatibility deliberately excludes policy/source-manifest digests,
        # deployment/cache paths and adapter implementation hashes. Exact source
        # bytes remain verified by the signed release and runtime closure seal.
        inputs = {'applicationId': plan['desktop']['id'], 'application': plan.get('application'),
                  'seedDigest': plan['seedDigest'], 'target': target,
                  'launch': plan['launch'], 'environment': plan.get('environment', {}),
                  'compatibility': plan.get('recipe',{}).get('compatibility',{}),
                  'updatePolicy': plan['desktop'].get('updates'),
                  'lifecycleABI': 'cage.desktop-generations/v1',
                  'closure': plan.get('runtimeClosureDigest'),
                  'materializerABI': plan.get('materializerABI')}
        if "foundation" in plan:
            inputs["foundation"] = plan["foundation"]
        return {'schemaVersion': 'cage.desktop-state/v2', 'seedDigest': plan['seedDigest'],
                'runtimeDigest': digest_json({'target': target, 'closure': inputs['closure'],
                                              'materializerABI': inputs['materializerABI']}),
                'contractDigest': digest_json(inputs)}
    identity = {"schemaVersion": "cage.desktop-state/v0", "seedDigest": plan["seedDigest"],
                "runtimeDigest": digest_json(plan["target"])}
    if plan.get("state", {}).get("managerVersion") == 1:
        identity.update(schemaVersion="cage.desktop-state/v1", contractDigest=digest_json(plan))
    return identity



def verify_inventory(root, inventory, *, state_snapshot=False):
    if inventory_tree(root, state_snapshot=state_snapshot) != inventory:
        raise DesktopError("desktop payload inventory mismatch; rebuild from trusted inputs")


def _flush_tree(root):
    def fail(error):
        raise error

    for _, _, names, directory in os.fwalk(root, topdown=False, onerror=fail):
        for name in names:
            mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
            if stat.S_ISLNK(mode):
                continue
            if not stat.S_ISREG(mode):
                raise DesktopError("special file in generation; promotion paused")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise DesktopError("changed file in generation; promotion paused")
                os.fsync(fd)
            finally:
                os.close(fd)
        os.fsync(directory)


def migration_space(root, source):
    """Admit a full copy even when a sample file can be cloned."""
    root, source = Path(root), Path(source)
    files = [p for p in _members(source) if not p.is_symlink() and p.is_file()]
    logical = sum(p.stat().st_size for p in files)
    clone = False
    sample = next((p for p in files if p.stat().st_size), None)
    if sample:
        import fcntl
        with sample.open('rb') as src, tempfile.TemporaryFile(dir=root) as dst:
            try:
                fcntl.ioctl(dst.fileno(), 0x40049409, src.fileno())
                clone = True
            except OSError:
                pass
    reserve = 128 * 1024 * 1024
    required = reserve + logical + len(files) * 16384
    available = shutil.disk_usage(root).free
    if available < required:
        raise DesktopError('insufficient space for migration; old state retained (required '
                           + str(required) + ', available ' + str(available) + ' bytes)')
    return {'logicalBytes': logical, 'reflinkAvailable': clone, 'requiredFreeBytes': required,
            'availableBytes': available}


def snapshot_legacy(root, identity, *, reuse=True):
    """Under the lifecycle lock: retain and verify v0 state without following links.

    This is a recovery inventory, never a trusted export/seed inventory. Absolute
    Wine drive mappings are recorded literally, never traversed or promoted.
    """
    root = Path(root)
    record = _read_generations(root)
    if not record or len(record['generations']) != 1 or record['active'] != 'prefix':
        raise DesktopError('migration requires recorded legacy state; managed generations retained')
    old = _generation(record, 'prefix')['identity']
    if old.get('schemaVersion') != 'cage.desktop-state/v0' or identity.get('schemaVersion') != 'cage.desktop-state/v1':
        raise DesktopError('migration requires a recorded v0 prefix and a generation-aware baseline')
    if old.get('runtimeDigest') != identity.get('runtimeDigest'):
        raise DesktopError('runtime changes require separate migration qualification; all state retained')
    source = _real_path(root, 'prefix')
    inventory = inventory_tree(source, state_snapshot=True)
    journal = _real_path(root, 'legacy-migration.json')
    if reuse and journal.is_file():
        previous = json.loads(journal.read_text())
        backup = _real_path(root, previous['snapshot'])
        receipt = _real_path(backup, 'snapshot.json')
        if receipt.is_file():
            saved = json.loads(receipt.read_text())
            if (saved['identity'] == old and saved['targetIdentity'] == identity
                    and saved['inventory'] == inventory
                    and inventory_tree(backup / 'prefix', state_snapshot=True) == inventory
                    and (backup / 'state.json').read_bytes() == (root / 'state.json').read_bytes()):
                return backup
    space = migration_space(root, source)
    import uuid
    parent = _real_path(root, 'legacy-snapshots')
    parent.mkdir(mode=0o700, exist_ok=True)
    backup = parent / uuid.uuid4().hex
    backup.mkdir(mode=0o700)
    _write_state_record(journal, {'status': 'preparing', 'snapshot': str(backup.relative_to(root))})
    shutil.copytree(source, backup / 'prefix', symlinks=True, copy_function=copy_file)
    copy_file(root / 'state.json', backup / 'state.json')
    preference = _real_path(root, 'display.json')
    if preference.exists():
        display_preferences(root)
        copy_file(preference, backup / 'display.json')
    if (inventory_tree(backup / 'prefix', state_snapshot=True) != inventory
            or inventory_tree(source, state_snapshot=True) != inventory
            or _generation(_read_generations(backup), 'prefix')['identity'] != old):
        raise DesktopError('legacy snapshot changed during copying; all state retained')
    _write_state_record(backup / 'snapshot.json', {'schemaVersion': 'cage.legacy-snapshot/v1',
        'identity': old, 'targetIdentity': identity, 'inventory': inventory, 'space': space,
        'externalDocuments': 'not traversed or rewritten; retained in their host locations'})
    _flush_tree(backup)
    _write_state_record(journal, {'status': 'snapshotted', 'snapshot': str(backup.relative_to(root)),
                                'identity': old, 'targetIdentity': identity})
    return backup


def windows_path(prefix, value):
    normalized = value.replace("\\", "/")
    if not normalized.lower().startswith("c:/"):
        raise DesktopError("desktop executable/working directory must use an absolute C: path")
    parts = normalized[3:].split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise DesktopError("unsafe Windows application path")
    path = Path(prefix) / "drive_c"
    for part in parts:
        direct = path / part
        if not direct.exists() and path.is_dir():
            matches = [p for p in path.iterdir() if p.name.casefold() == part.casefold()]
            if len(matches) == 1:
                direct = matches[0]
        path = direct
    if not path.resolve().is_relative_to((Path(prefix) / "drive_c").resolve()):
        raise DesktopError("Windows application path escapes its prefix")
    return path


def _sync_directory(path, *, follow_symlinks=False):
    flags = os.O_RDONLY | os.O_DIRECTORY
    fd = os.open(path, flags if follow_symlinks else flags | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_state_record(path, identity):
    _atomic_write(path, (json.dumps(identity, sort_keys=True) + "\n").encode())


def _atomic_write(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".state-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        _sync_directory(path.parent, follow_symlinks=True)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def require_empty_history(root):
    """An absent ledger is not a fresh install if recovery records survive."""
    history = ("generations", "transaction.json", "editor-trial.json", "origin.json")
    if any(os.path.lexists(root / name) for name in history):
        raise DesktopError("missing state ledger with retained history; restore it before launching")


def initialize_state(seed, inventory, state_root, identity, *, durable=False, authorize=None, proton=False):
    """Copy once under a lock and atomically commit; never migrate an old prefix."""
    import fcntl
    seed, root = Path(seed), Path(state_root)
    if root.is_symlink():
        raise DesktopError("application state directory cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root / "initialize.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prefix, partial, record = root / "prefix", root / "prefix.partial", root / "state.json"
        if any(p.is_symlink() for p in (prefix, partial, record)):
            raise DesktopError("linked state paths are unsupported")
        if record.exists():
            if json.loads(record.read_text()) != identity:
                raise DesktopError("state belongs to a different seed/runtime; previous data retained; migration is not implemented")
            if not _has_drive(prefix, proton=proton):
                raise DesktopError("persistent prefix is incomplete; restore it before launching")
            return prefix
        require_empty_history(root)
        if prefix.exists():
            marker = prefix / ".cage-state.json"
            if (not proton and _has_drive(prefix, proton=False) and marker.is_file()
                    and not marker.is_symlink() and json.loads(marker.read_text()) == identity):
                # The directory promotion committed; only its external receipt
                # was interrupted. Recover without replacing the prefix.
                _write_state_record(record, identity)
                return prefix
            raise DesktopError("uncommitted prefix retained; move it aside for recovery before retrying")
        if partial.exists():
            if durable:
                raise DesktopError("unverified partial construction retained")
            # Older partials have no ownership proof. Keep them for recovery.
            partial = root / (".initial-" + os.urandom(16).hex())
        verify_inventory(seed, inventory, state_snapshot=proton)
        partial.mkdir(mode=0o700)
        owned = partial.lstat()
        try:
            if durable:
                _write_state_record(root / "partial.json", dict(inode=owned.st_ino, identity=identity))
            shutil.copytree(seed, partial, symlinks=True, copy_function=copy_file, dirs_exist_ok=True)
            verify_inventory(partial, inventory, state_snapshot=proton)
            if not _has_drive(partial, proton=proton):
                raise DesktopError("incomplete initial prefix")
            with (partial / ".cage-state.json").open("x") as marker:
                marker.write(json.dumps(identity, sort_keys=True) + "\n")
            _flush_tree(partial)

            def publish():
                if not os.path.samestat(owned, partial.lstat()) or os.path.lexists(prefix):
                    raise DesktopError("state changed during initialization; data retained")
                partial.rename(prefix)
                if not proton:
                    _write_state_record(record, identity)

            if authorize:
                authorize(operation=publish)
            else:
                publish()
        except BaseException:
            if partial.exists() and os.path.samestat(owned, partial.lstat()):
                shutil.rmtree(partial)
            raise
        return prefix


# Generations are private to one adapter/application state root. Package managers
# own package bytes; this transaction owns only mutable Windows state.
def validate_update_policy(policy):
    required = {"profile", "settings", "documents"}
    if not isinstance(policy, dict) or not required <= set(policy) or set(policy) - required - {"runtimeMigrations", "rollbackRepairs", "nativeFoundationUpdateFrom"}:
        raise DesktopError("desktop.updates requires profile, settings and documents")
    import re
    if 'nativeFoundationUpdateFrom' in policy:
        previous = policy['nativeFoundationUpdateFrom']
        if (not isinstance(previous, dict) or set(previous) != {'schemaVersion', 'seedDigest', 'runtimeDigest', 'contractDigest'}
                or previous['schemaVersion'] != 'cage.desktop-state/v2'
                or any(not isinstance(previous[key], str) or not re.fullmatch('[a-f0-9]{64}', previous[key])
                       for key in ('seedDigest', 'runtimeDigest', 'contractDigest'))
                or {'runtimeMigrations', 'rollbackRepairs'} & policy.keys()):
            raise DesktopError('native foundation update requires an exact v2 predecessor and no runtime migration')
    if not isinstance(policy["profile"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/v[0-9]+", policy["profile"]):
        raise DesktopError("invalid update compatibility profile")
    paths = []
    for kind in ("settings", "documents"):
        if not isinstance(policy[kind], list):
            raise DesktopError("update paths must be lists")
        for value in policy[kind]:
            # Only one wildcard, for the Wine account name. Never accept hives,
            # program files, globbing of arbitrary trees or arbitrary host paths.
            parts = value.split("/") if isinstance(value, str) else []
            if (len(parts) < 4 or parts[:3] != ["drive_c", "users", "*"]
                    or any(p in {"", ".", ".."} or any(c in p for c in "*?[]\\:\0") for p in parts[3:])
                    or (kind == "settings" and (len(parts) < 6 or parts[3:5] not in
                        (["AppData", "Roaming"], ["AppData", "Local"])))
                    or (kind == "documents" and parts[3] not in {"Documents", "Desktop", "Pictures", "Music", "Videos"})):
                raise DesktopError("update paths must name qualified user settings or documents")
            folded = value.casefold()
            if any(folded == old or folded.startswith(old + "/") or old.startswith(folded + "/") for old in paths):
                raise DesktopError("overlapping update paths")
            paths.append(folded)
    for key in ("runtimeMigrations", "rollbackRepairs"):
        if key not in policy:
            continue
        migrations = policy[key]
        if not isinstance(migrations, list) or not 1 <= len(migrations) <= 16:
            raise DesktopError(key + " requires 1 to 16 explicit runtime transitions")
        seen = set()
        for migration in migrations:
            if (not isinstance(migration, dict) or not {"from", "toRuntimeDigest"} <= set(migration)
                    or set(migration)-{"from", "toRuntimeDigest", "displayBackend"}
                    or ('displayBackend' in migration and (key!='runtimeMigrations' or migration['displayBackend']!='wayland'))):
                raise DesktopError("runtime migration requires from identity and toRuntimeDigest")
            previous = migration["from"]
            if (not isinstance(previous, dict) or set(previous) != {"schemaVersion", "seedDigest", "runtimeDigest", "contractDigest"}
                    or previous["schemaVersion"] != "cage.desktop-state/v1"
                    or any(not isinstance(previous[k], str) or not re.fullmatch(r"[a-f0-9]{64}", previous[k])
                           for k in ("seedDigest", "runtimeDigest", "contractDigest"))
                    or not isinstance(migration["toRuntimeDigest"], str)
                    or not re.fullmatch(r"[a-f0-9]{64}", migration["toRuntimeDigest"])
                    or previous["runtimeDigest"] == migration["toRuntimeDigest"]):
                raise DesktopError("runtime migration requires exact, different managed runtime identities")
            edge = digest_json({k:migration[k] for k in ('from','toRuntimeDigest')})
            if edge in seen:
                raise DesktopError("duplicate runtime migration")
            seen.add(edge)
    return policy


def runtime_migration(previous, identity, plan, *, repair=False):
    """Authorize one directed transition, never a blanket runtime mismatch bypass.

    The old contract includes its runtime, seed, adapter and recipe policy. Only
    the candidate's already verified runtime seed supplies Windows system files.
    Historical v0 prefixes must first be adopted with their original runtime.
    """
    if previous['identity'].get('runtimeDigest') == identity.get('runtimeDigest'):
        return None
    policy = validate_update_policy(plan.get('desktop', {}).get('updates'))
    application = plan.get('application', {})
    edge = {'from': previous['identity'], 'toRuntimeDigest': identity.get('runtimeDigest')}
    match = next((rule for rule in policy.get('rollbackRepairs' if repair else 'runtimeMigrations', [])
                  if all(rule.get(k)==v for k,v in edge.items())), None)
    if (match is None
            or identity.get('schemaVersion') != 'cage.desktop-state/v1'
            or previous.get('profile') != policy['profile']
            or not application.get('name') or not application.get('version')
            or previous.get('application') != application):
        raise DesktopError('runtime changes require an exact qualified runtime migration and the same application version; all state retained')
    target = plan.get('target', {})
    if (target.get('graphics') == 'wayland') != (match.get('displayBackend') == 'wayland'):
        raise DesktopError('runtime migration cannot change architecture, adapter or data policy '
                           'without an exact explicit Wayland display edge; all state retained')
    return match


def validate_runtime_update(previous_plan, plan, *, repair=False):
    """Package-side preflight before deployment or ledger changes."""
    if plan.get('state', {}).get('managerVersion') == 2 or previous_plan.get('state', {}).get('managerVersion') == 2:
        before, after = plan_identity(previous_plan), plan_identity(plan)
        if not repair and before == after:
            return None
        policy = plan.get('desktop', {}).get('updates') or {}
        old_policy = previous_plan.get('desktop', {}).get('updates') or {}
        old_foundation, foundation = (p.get('foundation', {}) for p in (previous_plan, plan))
        if (repair or before['schemaVersion'] != 'cage.desktop-state/v2'
                or after['schemaVersion'] != 'cage.desktop-state/v2'
                or policy.get('nativeFoundationUpdateFrom') != before
                or before['runtimeDigest'] != after['runtimeDigest']
                or plan.get('format') not in {'flatpak', 'appimage'}
                or plan.get('format') != previous_plan.get('format')
                or plan['desktop']['id'] != previous_plan['desktop']['id']
                or plan.get('application', {}).get('name') != previous_plan.get('application', {}).get('name')
                or plan.get('capabilities', {}).get('contractDigest') != previous_plan.get('capabilities', {}).get('contractDigest')
                or foundation.get('construction', {}).get('schemaVersion') != 'cage.desktop-mono-construction/v2'
                or foundation['construction'].get('format') != plan['format']
                or foundation['construction'] != old_foundation.get('construction')
                or not foundation.get('producerReceiptSha256')
                or foundation['producerReceiptSha256'] != old_foundation.get('producerReceiptSha256')
                or not old_policy
                or any(policy.get(key) != old_policy.get(key) for key in ('profile', 'settings', 'documents'))):
            raise DesktopError('v2 state-affecting transition lacks a qualified migration; all prefixes and recovery generations retained')
        validate_update_policy(policy)
        validate_update_policy(old_policy)
        return {'from': before, 'to': after}
    old_policy = previous_plan['desktop']['updates']
    if old_policy['profile'] != plan['desktop']['updates']['profile']:
        raise DesktopError('runtime or migration profile changed; no deployment changed')
    transition = runtime_migration({'identity': plan_identity(previous_plan), 'profile': old_policy['profile'],
                                   'application': previous_plan.get('application')}, plan_identity(plan), plan, repair=repair)
    if repair and transition is None:
        raise DesktopError('repaired rollback requires a different, explicitly qualified runtime')
    if transition:
        display_change = previous_plan['target'].get('graphics') != plan['target'].get('graphics')
        explicit_wayland = (transition.get('displayBackend')=='wayland'
                            and previous_plan['target'].get('graphics')=='x11'
                            and plan['target'].get('graphics')=='wayland')
        if display_change != explicit_wayland or ('displayBackend' in transition and not explicit_wayland):
            raise DesktopError('runtime migration cannot change architecture, adapter or data policy without an exact explicit Wayland display edge; no deployment changed')
        # A runtime-only transition cannot also change its adapter, application
        # identity, user-data selection or a declared architecture/graphics ABI.
        if (previous_plan['desktop']['id'] != plan['desktop']['id']
                or previous_plan.get('format') != plan.get('format')
                or any(previous_plan['target'].get(k) != plan['target'].get(k)
                       for k in ('architecture', 'windowsArchitecture', 'prefixArchitecture', 'provider'))
                or any(previous_plan['target'].get('runtime', {}).get(k) != plan['target'].get('runtime', {}).get(k)
                       for k in ('architecture', 'provider', 'launcher', 'sessionContract'))
                or any(old_policy[k] != plan['desktop']['updates'][k] for k in ('settings', 'documents'))):
            raise DesktopError('runtime migration cannot change architecture, adapter or data policy; no deployment changed')
    return transition


def runtime_migration_rule(previous_plan, plan, *, repair=False, display_backend=None):
    """Producer proposal only; signing additionally requires a completed proof."""
    rule = {'from': plan_identity(previous_plan), 'toRuntimeDigest': digest_json(plan['target'])}
    if display_backend is not None:rule['displayBackend']=display_backend
    candidate = json.loads(json.dumps(plan))
    candidate['desktop']['updates']['rollbackRepairs' if repair else 'runtimeMigrations'] = [rule]
    validate_update_policy(candidate['desktop']['updates'])
    validate_runtime_update(previous_plan, candidate, repair=repair)
    return rule


def rollback_repair_source(record, identity, plan):
    """Prefer the retained rollback target; also repair an already rolled-back app.

    Only a full identity explicitly named by this package may be selected. Never
    search arbitrary older generations or relabel the original runtime.
    """
    policy = validate_update_policy(plan.get('desktop', {}).get('updates'))
    if record:
        for name in dict.fromkeys((record.get('previous'), record['active'])):
            if name is None:
                continue
            source = _generation(record, name)
            rule = {'from': source['identity'], 'toRuntimeDigest': identity.get('runtimeDigest')}
            if rule in policy.get('rollbackRepairs', []):
                return source, runtime_migration(source, identity, plan, repair=True)
    raise DesktopError('no exact qualified rollback repair for the previous or active generation; all state retained')


def copy_file(source, destination):
    """Reflink where supported, with a bounded-memory ordinary copy fallback."""
    import fcntl
    info = Path(source).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o6000:
        raise DesktopError("state copies require ordinary files; source retained")
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        if not os.path.samestat(info, os.fstat(src.fileno())):
            raise DesktopError("state copy source changed")
        # Only clean up a file this call actually created.
        with open(destination, "xb") as dst:
            created = os.fstat(dst.fileno())
            try:
                try:
                    fcntl.ioctl(dst.fileno(), 0x40049409, src.fileno())  # FICLONE
                except OSError:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                dst.flush()
                shutil.copystat(src.fileno(), dst.fileno())
            except BaseException:
                if os.path.samestat(created, os.lstat(destination)):
                    Path(destination).unlink()
                raise
    return destination


def _migration_path(root, relative, external_documents, workspace=None):
    parts = Path(relative).parts
    if (not external_documents or len(parts) != 4 or parts[:2] != ('drive_c', 'users')
            or parts[-1] not in {'Documents', 'Desktop', 'Pictures', 'Music', 'Videos'}):
        return _real_path(root, relative)
    # Wine creates these mappings when a portable seed meets a different Unix
    # login. Only the terminal, standard host-folder mapping is permitted. Never
    # traverse it, treat settings as mappings, or accept linked parent paths.
    path = _real_path(root, Path(relative).parent) / parts[-1]
    if path.is_symlink():
        target = (Path(workspace) if workspace is not None and parts[2:] == ('Public', 'Documents')
                  else Path.home() / parts[-1])
        if os.readlink(path) != str(target) or target.is_relative_to(Path(root).absolute()):
            raise DesktopError('unrecognized document mapping; data retained')
    return path


def _wine_accounts(source, destination=None, *, proton=False):
    users = _real_path(source, "drive_c/users")
    accounts = {p.name for p in users.iterdir()} if users.exists() else set()
    if destination is not None:
        target_users = _real_path(destination, "drive_c/users")
        if target_users.exists():
            accounts.update(p.name for p in target_users.iterdir())
    for name in sorted(accounts):
        account = users / name
        if proton and account.is_symlink() and account.readlink() == Path("steamuser") and name != "steamuser":
            # UMU's Unix login alias. Migrate the real account exactly once.
            if not _real_path(users, "steamuser").is_dir():
                raise DesktopError("missing Proton account")
            continue
        if account.is_symlink() or (account.exists() and not account.is_dir()):
            raise DesktopError("linked or invalid Wine user; migration refused")
        yield name


def _migrate_paths(source, destination, patterns, *, replace_missing=False, external_documents=False,
                   workspace=None, proton=False):
    for name in _wine_accounts(source, destination if replace_missing else None, proton=proton):
        for pattern in patterns:
            relative = pattern.replace("/users/*/", "/users/" + name + "/", 1)
            src = _migration_path(source, relative, external_documents, workspace)
            dst = _migration_path(destination, relative, external_documents, workspace)
            mapped = workspace is not None and relative == "drive_c/users/Public/Documents"
            if mapped and not src.is_symlink():
                raise DesktopError("missing document mapping; restore the workspace")
            if not src.is_symlink() and not src.exists() and not replace_missing:
                continue
            # Replace only the copy in this unpublished candidate. A new
            # workspace alias must never hide or discard local documents.
            if dst.is_symlink():
                dst.unlink()
            elif dst.is_dir():
                if mapped:
                    dst.rmdir()  # refuse nonempty seeds
                else:
                    shutil.rmtree(dst)
            elif dst.exists():
                if mapped:
                    raise DesktopError("occupied document mapping")
                dst.unlink()
            if src.is_symlink():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.symlink_to(os.readlink(src))
                continue
            if not src.exists():
                continue
            # inspect before copying; no escaping, special or linked user data.
            # Even an in-tree link could alias settings to application binaries.
            members = [src, *_members(src)] if src.is_dir() else [src]
            for member in members:
                mode = member.lstat().st_mode
                if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)) or mode & 0o6000:
                    raise DesktopError("migration requires ordinary files/directories; data retained")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst, copy_function=copy_file)
            else:
                copy_file(src, dst)


def _has_drive(generation, *, proton):
    # A ledger read without a launch plan must recognize either layout.
    if proton is None:
        return _has_drive(generation, proton=False) or _has_drive(generation, proton=True)
    return _real_path(generation, "pfx/drive_c" if proton else "drive_c").is_dir()


def _read_generations(root, *, proton=None):
    path = _real_path(root, "state.json")
    if not path.is_file():
        return None
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise DesktopError("invalid state record; data retained")
    legacy = value.get("schemaVersion") != "cage.desktop-generations/v1"
    if legacy:
        value = {"schemaVersion": "cage.desktop-generations/v1", "active": "prefix", "previous": None,
                 "generations": [{"prefix": "prefix", "identity": value}]}
    entries = value.get("generations")
    if (not isinstance(entries, list) or not entries or any(not isinstance(g, dict) for g in entries)
            or len({g["prefix"] for g in entries}) != len(entries)):
        raise DesktopError("missing or ambiguous state generation")
    import re
    for entry in entries:
        if entry["prefix"] != "prefix" and not re.fullmatch(r"generations/[a-f0-9]{32}", entry["prefix"]):
            raise DesktopError("invalid generation path")
        prefix = _real_path(root, entry["prefix"])
        marker = _real_path(prefix, ".cage-state.json")
        if (not _has_drive(prefix, proton=proton) or not marker.is_file()
                or json.loads(marker.read_text()) != entry["identity"]):
            if legacy:
                raise DesktopError("incomplete legacy generation; data retained")
            raise DesktopError("incomplete generation; data retained for recovery")
    _generation(value, value["active"])
    return value


def _generation(record, name):
    matches = [entry for entry in record["generations"] if entry["prefix"] == name]
    if len(matches) != 1:
        raise DesktopError("missing or ambiguous state generation")
    return matches[0]


def state_info(root, identity):
    root = Path(root)
    record = _read_generations(root)
    known = {g["prefix"] for g in record["generations"]} if record else set()
    directory = _real_path(root, "generations")
    retained = [p.relative_to(root).as_posix() for p in directory.iterdir()
                if p.relative_to(root).as_posix() not in known] if directory.is_dir() else []
    return {"state": record, "packageIdentity": identity, "stateDirectory": str(root.absolute()),
            "retainedCandidates": sorted(retained)}


def generation_transaction(entry, previous, status):
    value = dict(action=entry["action"], candidate=entry["prefix"], previous=previous, status=status)
    if "runtimeMigration" in entry:
        value["runtimeMigration"] = entry["runtimeMigration"]
    return value


def prepare_generation(seed, inventory, root, identity, plan, action, *, rollback_source=None, workspace=None,
                       migration_from=None):
    """Called with the lifecycle lock held. Return prefix and pending commit.

    A pending generation is never the active one. Interrupted/failed candidates
    remain available for recovery, but are never automatically reused.
    """
    root = Path(root)
    proton = plan.get("target", {}).get("launcher") == "umu"
    record = _read_generations(root, proton=proton)
    policy = plan.get("desktop", {}).get("updates")
    if policy:
        validate_update_policy(policy)
    if record is None:
        if action == 'update' and identity.get('schemaVersion') == 'cage.desktop-state/v2':
            raise DesktopError('native v2 update requires a committed predecessor generation')
        if action == 'migrate':
            raise DesktopError('migration requires existing recorded legacy state; nothing imported')
        if action in {"rollback", "rollback-repair"}:
            raise DesktopError("no previous generation to roll back")
        if proton:
            raise DesktopError("Proton requires a prepared first launch")
        initialize_state(seed, inventory, root, identity)
        record = _read_generations(root, proton=False)
    current = _generation(record, record["active"])
    native_v2 = identity.get('schemaVersion') == 'cage.desktop-state/v2'
    if native_v2 and (action not in {'launch', 'update'}
                      or current['identity'] != identity and (
                          action != 'update'
                          or plan.get('foundation', {}).get('construction', {}).get('schemaVersion') != 'cage.desktop-mono-construction/v2'
                          or (policy or {}).get('nativeFoundationUpdateFrom') != current['identity']
                          or current['identity'].get('runtimeDigest') != identity['runtimeDigest'])):
        raise DesktopError('v2 state-affecting transition is unqualified; all prefixes and recovery generations retained')
    # Shared Flatpaks can authenticate a newer deployment of this same prefix.
    previous = current
    if migration_from is not None:
        if action != "update" or migration_from != current["deployment"]["identity"]:
            raise DesktopError("changed deployment before migration")
        previous = dict(current, identity=migration_from)

    def windows(generation):
        return _real_path(generation, "pfx") if proton else generation

    transition = runtime_migration(previous, identity, plan) if not native_v2 and action in {'update', 'migrate'} else None
    repair_source = None
    if action == 'rollback-repair':
        repair_source, transition = rollback_repair_source(record, identity, plan)
    if action == 'migrate':
        # v0 markers do not record application versions. Bind explicit adoption
        # to the same pinned executable instead of guessing from a directory.
        previous_exe = windows_path(_real_path(root, current['prefix']), plan['launch']['entrypoint'])
        baseline_exe = windows_path(seed, plan['launch']['entrypoint'])
        if not previous_exe.is_file() or not baseline_exe.is_file():
            raise DesktopError('migration requires the same pinned application executable baseline')
        with previous_exe.open('rb') as previous, baseline_exe.open('rb') as baseline:
            if hashlib.file_digest(previous, 'sha256').digest() != hashlib.file_digest(baseline, 'sha256').digest():
                raise DesktopError('migration requires the same pinned application executable baseline; adopt it before updating')
    if action == 'migrate' or (action == 'update' and current['identity'].get('schemaVersion') == 'cage.desktop-state/v0'
                              and identity.get('schemaVersion') == 'cage.desktop-state/v1'):
        if not policy:
            raise DesktopError('migration requires a qualified update policy; all state retained')
        migration_space(root, seed)
        snapshot_legacy(root, identity)
        action = 'update'
    # An authorized migration can return to the physical builder after reuse.
    # Matching that old marker must never skip the new trial.
    if migration_from is None and current["identity"] == identity and action not in {"rollback", "rollback-repair"}:
        if policy and identity.get("schemaVersion") == "cage.desktop-state/v1" and not current.get("profile"):
            current.update(profile=policy["profile"], application=plan.get("application", {}))
            _write_state_record(root / "state.json", record)
        return _real_path(root, current["prefix"]), None
    if action not in {"update", "rollback", "rollback-repair"}:
        raise DesktopError("different seed/runtime; close the app and use --cage-update, or restore the previous package and use --cage-rollback")
    if not policy:
        raise DesktopError("this recipe has no qualified update policy; all state retained")
    if current.get("profile", policy["profile"]) != policy["profile"]:
        raise DesktopError("incompatible update profiles; all state retained")
    if action == "rollback":
        if not record.get("previous"):
            raise DesktopError("no previous generation to roll back")
        # An opt-in caller can supply a verified logical parent after consecutive
        # rollbacks. Ordinary exports always use the previous active generation.
        original = _generation(record, record["previous"] if rollback_source is None else rollback_source)
        if rollback_source is not None and (original == current or original["identity"] != identity):
            raise DesktopError("rollback source must match the exact retained contract")
        legacy_match = (original["identity"].get("schemaVersion") == "cage.desktop-state/v0"
                        and all(original["identity"].get(key) == identity.get(key) for key in ("seedDigest", "runtimeDigest")))
        if original["identity"] != identity and not legacy_match:
            raise DesktopError("rollback requires the previous package/runtime; see --cage-state-info")
        source = _real_path(root, original["prefix"])
    else:
        source = Path(seed)
        verify_inventory(source, inventory, state_snapshot=proton)
        if not _has_drive(source, proton=proton):
            raise DesktopError("incomplete update prefix")
        if transition:
            # Runtime upgrades deliberately keep application bytes fixed. Update
            # the application separately after this transition has committed.
            settings_source = repair_source or current
            old_executable = windows_path(windows(_real_path(root, settings_source['prefix'])), plan['launch']['entrypoint'])
            new_executable = windows_path(windows(source), plan['launch']['entrypoint'])
            for executable, base in ((old_executable, _real_path(root, settings_source['prefix'])), (new_executable, source)):
                _real_path(base, executable.relative_to(base))
                if not executable.is_file():
                    raise DesktopError('runtime migration requires the same pinned executable; old state retained')
            with old_executable.open('rb') as old, new_executable.open('rb') as new:
                if hashlib.file_digest(old, 'sha256').digest() != hashlib.file_digest(new, 'sha256').digest():
                    raise DesktopError('runtime migration requires the same pinned executable; update the application separately')
    migration_space(root, source)
    import uuid
    parent = _real_path(root, "generations")
    parent.mkdir(mode=0o700, exist_ok=True)
    relative = "generations/" + uuid.uuid4().hex
    prefix = root / relative
    entry = dict(prefix=relative, identity=identity, profile=policy["profile"],
                 application=plan.get("application", {}), action=action)
    if repair_source:
        entry["rollbackRepair"] = {"source": repair_source["prefix"], "from": repair_source["identity"], "to": identity}
    elif transition:
        entry["runtimeMigration"] = transition
    # Record preparation before any copy. Only the standalone adapter can repair.
    transaction = generation_transaction(entry, record["active"], "preparing")
    if repair_source:
        transaction["rollbackRepair"] = entry["rollbackRepair"]
    _write_state_record(root / "transaction.json", transaction)
    ignore = None
    if workspace is not None:
        documents = "drive_c/users/Public/Documents"
        active = _real_path(root, current["prefix"])
        if ("drive_c/users/*/Documents" not in policy["documents"]
                or not _migration_path(active, documents, True, workspace).is_symlink()):
            raise DesktopError("missing document mapping; restore the workspace")
        if action == "rollback":
            # A previous generation may predate the grant. Never clone stale local documents.
            parent = _real_path(source, Path(documents).parent)
            def ignore(path, names):
                return {"Documents"} if Path(path) == parent else set()
    shutil.copytree(source, prefix, symlinks=True, copy_function=copy_file, ignore=ignore)
    if action in {"update", "rollback-repair"}:
        verify_inventory(prefix, inventory, state_snapshot=proton)
        _migrate_paths(windows(_real_path(root, (repair_source or current)["prefix"])), windows(prefix),
                       policy["settings"], proton=proton)
    _migrate_paths(windows(_real_path(root, current["prefix"])), windows(prefix), policy["documents"],
                   replace_missing=True, external_documents=True, workspace=workspace, proton=proton)
    _write_state_record(prefix / ".cage-state.json", identity)
    # Check the application before it can write to the candidate.
    if not windows_path(windows(prefix), plan["launch"]["entrypoint"]).is_file():
        raise DesktopError("updated application executable is missing; old generation retained")
    current.setdefault("profile", policy["profile"])
    record["previous"] = record["active"]
    record["active"] = relative
    record["generations"].append(entry)
    return prefix, record


def select_retained_generation(root, record, active, previous):
    """Repoint a managed v2 rollback at the exact prior, untouched generation."""
    if not record.get('previous') or _generation(record, record['active'])['identity'] != active:
        raise DesktopError('active state does not have an exact retained rollback generation')
    if _generation(record, record['previous'])['identity'] != previous:
        raise DesktopError('previous state does not match the retained rollback package')
    record['active'], record['previous'] = record['previous'], record['active']
    _write_state_record(Path(root) / 'state.json', record)


def commit_generation(root, record, *, before_commit=None, proton=False):
    # Prefix contents must reach disk before the active pointer. Wine has already
    # stopped. syncfs is not portable Python; fsync every regular file/directory.
    prefix = _real_path(root, record["active"])
    entry = _generation(record, record["active"])
    if (not _has_drive(prefix, proton=proton)
            or json.loads(_real_path(prefix, ".cage-state.json").read_bytes()) != entry["identity"]):
        raise DesktopError("candidate changed during launch; previous state retained")
    _flush_tree(prefix)
    _sync_directory(prefix.parent)
    def publish():
        _write_state_record(root / "state.json", record)

    if before_commit:
        before_commit(prefix, publish)
    else:
        publish()
    try:
        _write_state_record(root / "transaction.json", {"status": "committed", "active": record["active"]})
    except OSError:
        pass  # state.json is the authoritative durable commit record.


@contextmanager
def lifecycle_lock(root):
    import fcntl
    root = Path(root)
    if root.is_symlink():
        raise DesktopError("application state directory cannot be a symlink")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(root / "launch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DesktopError("this application is already running; close it before updating or launching") from exc
        try:
            yield descriptor
        finally:
            # Wine may pass inherited descriptors to detached Unix helpers. A
            # clean lifecycle must release the shared open-file-description lock
            # explicitly; SIGKILL still leaves the inherited crash guard held.
            fcntl.flock(lock, fcntl.LOCK_UN)


def launch(metadata_path, files):
    metadata_path = Path(metadata_path)
    plan = json.loads(metadata_path.read_text())
    if plan.get('state', {}).get('managerVersion') == 2:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from capability_guard import check
        check(plan)
    page_sizes = plan["target"].get("translation", {}).get("hostPageSizes")
    if page_sizes and os.sysconf("SC_PAGE_SIZE") not in page_sizes:
        raise DesktopError("Wine/FEX runtime does not qualify this kernel page size")
    inventory = json.loads((metadata_path.parent / "seed-inventory.json").read_text())
    if digest_json(inventory) != plan["seedDigest"]:
        raise DesktopError("seed inventory digest mismatch")
    # Flatpak sets per-app XDG_DATA_HOME; future adapters provide their own base.
    state_root = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    namespace = plan.get("state", {}).get("namespace")
    if namespace:
        if namespace != "cage/appimage":
            raise DesktopError("unsupported desktop state namespace")
        state_root /= namespace
    state_root /= plan["desktop"]["id"]
    identity = plan_identity(plan)
    seed = Path(plan["layout"]["seed"]) if plan["layout"].get("seed") else metadata_path.parent / "seed"
    if files == ['--cage-display-info']:
        with lifecycle_lock(state_root):
            record = _read_generations(state_root, proton=False)
            prefix = _real_path(state_root, record['active']) if record else seed
            info = resolve_display(plan, state_root, prefix)
            info.update(range=[96, 384], scope='X11/XWayland session; restart after scale changes')
            print(json.dumps(info))
        return 0
    if files[:1] == ['--cage-dpi']:
        if len(files) != 2 or not (files[1] in ('auto', 'preserve') or files[1].isdigit() and 96 <= int(files[1]) <= 384):
            raise DesktopError('--cage-dpi requires auto, preserve or an integer from 96 to 384')
        with lifecycle_lock(state_root):
            _write_state_record(state_root / 'display.json', {'dpi': int(files[1]) if files[1].isdigit() else files[1]})
            if files[1] == 'auto':
                record = _read_generations(state_root, proton=False)
                if record:
                    prefix = _real_path(state_root, record['active'])
                    # Explicitly returning to auto adopts the current value,
                    # so a prior custom DPI does not immediately disable auto.
                    _write_state_record(prefix / '.cage-display.json', {'dpi': prefix_dpi(prefix)})
        return 0
    action = "launch"
    if files[:1] in (["--cage-update"], ["--cage-rollback"], ["--cage-migrate"], ["--cage-rollback-repair"]):
        action = files[0][7:]
        files = files[1:]
    elif files == ["--cage-state-info"]:
        with lifecycle_lock(state_root):
            print(json.dumps(state_info(state_root, identity), indent=2, sort_keys=True))
        return 0
    elif files and files[0].startswith("--cage-"):
        raise DesktopError("unknown Cage lifecycle option")
    if files[:1] == ["--"]:
        files = files[1:]
    with lifecycle_lock(state_root) as lock_fd:
        return _launch_locked(metadata_path, files, plan, inventory, state_root, identity, seed, action, lock_fd)


def _launch_locked(metadata_path, files, plan, inventory, state_root, identity, seed, action, lock_fd, *,
                   rollback_source=None, before_trial=None, workspace=None, session=None, before_commit=None,
                   authorize=None, migration_from=None, after_quiescent=None):
    runtime_root = Path(plan["layout"]["runtime"])
    if plan.get("format") == "appimage" and not plan.get('managedNamespace'):
        # AppImage mounts and extracted AppDirs relocate between launches.
        runtime_root = metadata_path.parents[3] / "wine"
    umu = plan["target"].get("launcher") == "umu"
    if umu:
        from runtime.shared_flatpak import proton
        if session is None or plan.get("format") != "flatpak":
            raise DesktopError("Proton requires signed shared Flatpak delivery")
    else:
        wine = str(runtime_root / plan["target"]["wine"])
        server = str(runtime_root / plan["target"]["wineserver"])
    environment = {k: v for k, v in os.environ.items() if not (
        k.startswith(("WINE", "LD_", "DYLD_")) or k in {"PROTONPATH", "STEAM_COMPAT_DATA_PATH"}
    )}
    environment.update(plan["environment"])
    environment.update(WINEARCH="win64")
    if plan.get("format") == "flatpak" and "wineDllDirectory" in plan["target"]:
        environment["WINEDLLPATH"] = str(runtime_root / plan["target"]["wineDllDirectory"])
    if plan.get('display') and plan.get('format') == 'flatpak':
        environment['FONTCONFIG_FILE'] = str(runtime_root / 'share/cage/fonts.conf')
        environment['FONTCONFIG_PATH'] = str(runtime_root / 'share/cage')
    if plan.get("format") == "appimage":
        usr = Path('/run/cage/native/usr') if plan.get('managedNamespace') else metadata_path.parents[3]
        if not plan['target'].get('privateRuntime'):
            environment["LD_LIBRARY_PATH"] = str(usr / "lib/cage-native")
        else:
            environment['GCONV_PATH'] = str(usr / 'lib/cage-native/gconv')
        environment["WINEDLLPATH"] = str(runtime_root / plan["target"]["wineDllDirectory"])
        environment["FONTCONFIG_FILE"] = str(usr / "share/cage/fonts.conf")
        environment["FONTCONFIG_PATH"] = str(usr / "share/cage")
        environment["XLOCALEDIR"] = str(usr / "share/X11/locale")
        environment["XKB_CONFIG_ROOT"] = str(usr / "share/X11/xkb")
    environment.setdefault("WINEDEBUG", "-all")
    component_locks = plan.get("foundation", {}).get("construction", {}).get("componentLocks", {})
    if "sourceXdt" in component_locks:
        # This seed includes Wine Mono; PowerShell's bundled CoreCLR also
        # needs Wine's built-in mscoree to load managed assemblies.
        environment.setdefault("WINEDLLOVERRIDES", "winemenubuilder.exe=d;mscoree=b;mshtml=")
    else:
        environment.setdefault("WINEDLLOVERRIDES", "winemenubuilder.exe=d;mscoree,mshtml=")
    if plan["target"]["graphics"] == "x11":
        environment.pop("WAYLAND_DISPLAY", None)
        environment.pop("WAYLAND_SOCKET", None)
    elif plan['target']['graphics'] == 'wayland':
        verify_wayland_driver(wine, plan['target'])
        environment.pop('DISPLAY', None)
        environment.pop('XAUTHORITY', None)
        environment.pop('WAYLAND_SOCKET', None)
        if not environment.get('WAYLAND_DISPLAY') or not environment.get('XDG_RUNTIME_DIR'):
            raise DesktopError('native Wayland requires its granted compositor socket')
    desktop_renderer(plan, environment)
    if umu:
        proton.quiescent(state_root)
    else:
        assert_quiescent(state_root, server, environment, authorize=authorize)
    if after_quiescent:
        after_quiescent()
    folder = workspace(_real_path(state_root, _read_generations(state_root, proton=False)["active"])) if workspace else None

    def prepare():
        if umu and action == "initialize":
            return seed, None
        return prepare_generation(seed, inventory, state_root, identity, plan, action,
                                  rollback_source=rollback_source, workspace=folder, migration_from=migration_from)

    prefix, pending = authorize(prepare) if authorize else prepare()
    generation = prefix
    display_args = []
    if umu:
        command = proton.command(state_root, generation, environment)
        prefix = _real_path(generation, "pfx")
    else:
        command = [wine]
        environment["WINEPREFIX"] = str(prefix)
        previous_prefix = (_real_path(state_root, pending['previous']) if pending is not None
                           and _generation(pending, pending['active']).get('runtimeMigration') else None)
        if pending is not None and (repair := _generation(pending, pending['active']).get('rollbackRepair')):
            previous_prefix = _real_path(state_root, repair['source'])
        display_args = configure_display(plan, state_root, prefix, wine, server, environment, lock_fd,
                                         previous_prefix=previous_prefix)
        configure_fonts(plan, prefix, wine, server, environment, state_root, lock_fd)
    # This maps the Flatpak namespace, not an unrestricted host filesystem.
    zdrive = prefix / "dosdevices/z:"
    if not zdrive.exists() and not zdrive.is_symlink():
        zdrive.symlink_to("/")
    if workspace is not None:
        _configure_drives(prefix, {'D': str(folder)})
    elif plan.get('state', {}).get('managerVersion') == 2:
        configure_managed_drives(prefix, environment)
    arguments = document_arguments(files)
    contract = plan["launch"]
    executable = windows_path(prefix, contract["entrypoint"])
    if not executable.is_file():
        raise DesktopError("application executable is missing from persistent state")
    cwd = windows_path(prefix, contract["workingDirectory"]) if contract.get("workingDirectory") else executable.parent
    if not cwd.is_dir():
        raise DesktopError("application working directory is missing")
    if before_trial is not None and pending is not None:
        before_trial(generation, pending)
    if workspace:
        workspace(prefix)
    command.extend([str(executable) if umu else contract["entrypoint"],
                    *contract.get("args", []), *display_args, *arguments])
    if umu:
        result = session(command, env=environment, cwd=cwd, pass_fds=(lock_fd,), prefix=prefix)
        proton.quiescent(state_root)
        if result == 0:
            proton.check_setup(generation)
    else:
        result = _run_application(command, server, environment, cwd, state_root, locked=True,
                                  lock_fd=lock_fd, session=session)

    if pending is not None and result == 0:
        if workspace:
            workspace(prefix)
        if not _real_path(prefix, executable.relative_to(prefix)).is_file():
            raise DesktopError("application missing after trial; previous state retained")
        commit_generation(state_root, pending, before_commit=before_commit, proton=umu)
    return result


def configure_managed_drives(prefix, environment):
    _configure_drives(prefix, json.loads(environment.get('CAGE_WINE_DRIVES', '{}')))


def _configure_drives(prefix, drives):
    """Aliases reflect current grants; actual namespace mounts enforce access."""
    def valid(mapping):
        return isinstance(mapping, dict) and all(
            isinstance(name, str) and re.fullmatch('[A-BD-Y]', name)
            and isinstance(target, str) and target.startswith('/')
            for name, target in mapping.items())

    if not valid(drives):
        raise DesktopError('invalid host-resolved Wine drive receipt')
    marker = _real_path(Path(prefix), '.cage-capability-drives.json')
    previous = json.loads(marker.read_text()) if marker.is_file() and not marker.is_symlink() else {}
    if not valid(previous):
        raise DesktopError('invalid retained Wine drive receipt; aliases retained')
    directory = _real_path(Path(prefix), 'dosdevices')
    directory.mkdir(exist_ok=True)
    for name in set(previous)|set(drives):
        path = directory/(name.lower()+':')
        if path.is_symlink() or path.exists():
            if name in drives and path.is_symlink() and os.readlink(path) == drives[name]:
                continue
            if not path.is_symlink() or os.readlink(path) not in {previous.get(name),drives.get(name)}:
                raise DesktopError('unowned Wine drive alias retained; reconcile before binding')
            path.unlink()
        if name in drives:path.symlink_to(drives[name])
    _write_state_record(marker,drives)


def assert_quiescent(root, server, environment, *, authorize=None):
    """An orphan Wine service must not race migration after a killed launcher."""
    root = Path(root)
    prefixes = [_real_path(root, "prefix")]
    directory = _real_path(root, "generations")
    if directory.exists():
        prefixes.extend(_real_path(root, p.relative_to(root)) for p in directory.iterdir())
    for prefix in prefixes:
        if not prefix.is_dir():
            continue

        def probe(path=prefix):
            subprocess.run([server, "-w"], env={**environment, "WINEPREFIX": str(path)},
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1, check=True)
        try:
            if authorize:
                authorize(probe)
            else:
                probe()
        except subprocess.TimeoutExpired as exc:
            raise DesktopError("Wine is still running in retained state; close it before updating or launching") from exc


def _run_application(command, server, environment, cwd, state_root, *, locked=False, lock_fd=None, session=None):
    """Own one prefix lifecycle; Wine services must not outlive its GUI app."""
    if not locked:
        with lifecycle_lock(state_root) as lock_fd:
            return _run_application(command, server, environment, cwd, state_root, locked=True, lock_fd=lock_fd, session=session)

    def finish():
        subprocess.run([server, "-k"], env=environment, timeout=15, check=False)
        subprocess.run([server, "-w"], env=environment, timeout=30, check=True)

    if session is not None:
        return session(command, env=environment, cwd=cwd, pass_fds=(lock_fd,), finish=finish)
    try:
        return subprocess.run(command, env=environment, cwd=cwd,
                              pass_fds=() if lock_fd is None else (lock_fd,)).returncode
    finally:
        finish()


if __name__ == "__main__":
    try:
        raise SystemExit(launch(sys.argv[1], sys.argv[2:]))
    except (DesktopError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"Cage desktop launch failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
