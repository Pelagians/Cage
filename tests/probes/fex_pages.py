"""Check Wine's virtual memory trace for the two threads of fex_pages.c."""
import os
from pathlib import Path
import platform
import re
import sys

MODULES = {32: "libwow64fex.dll", 64: "libarm64ecfex.dll"}
STACK = 4 * 1024 * 1024  # FEX InternalThreadState::CALLRET_STACK_SIZE
SPAN = re.compile(r"dump_view\s+(0x[0-9a-f]+) - (0x[0-9a-f]+) (-----|c-rw-)$")


def guards(lines, tid):
    """Find the reserved / committed / reserved spans of one FEX stack."""
    layouts = set()
    spans = []
    for line in lines:
        if not line.startswith(f"{tid}:trace:virtual:"):
            continue
        match = SPAN.search(line)
        if not match:
            spans.clear()
            continue
        # Wine prints inclusive ends.
        spans.append((int(match[1], 16), int(match[2], 16) + 1, match[3]))
        if len(spans) >= 3:
            (lo, a, left), (base, end, middle), (b, hi, right) = spans[-3:]
            if (left == right == "-----" and middle == "c-rw-" and end - base == STACK
                    and a == base and b == end):
                # Wine can dump a view repeatedly. Only complete, contiguous
                # guarded 4 MiB regions identify a candidate stack.
                layouts.add((lo, base, end, hi))
    if len(layouts) != 1:
        raise ValueError(f"expected one distinct FEX stack layout for thread {tid}, got {len(layouts)}")
    return layouts.pop()


def check(log, bits, page):
    markers = list(re.finditer(r"^FEX pages (\d+) ([0-9a-f]+) ([0-9a-f]+)\r?$", log, re.M))
    if len(markers) != 1 or markers[0][1] != str(bits):
        raise ValueError(f"expected one completed {bits}-bit guest probe")
    marker, = markers
    _, main, worker = marker.groups()
    ids = {int(main, 16), int(worker, 16)}
    if 0 in ids or len(ids) != 2:
        raise ValueError("expected two guest threads")
    lines = log[:marker.start()].splitlines()
    module = MODULES[bits]
    loaded = [line.lower() for line in lines if line.startswith(f"{main}:trace:loaddll:build_module Loaded ")]
    if not any(f'\\{module}" at ' in line for line in loaded):
        raise ValueError(f"missing {module} on guest thread {main}")
    # UMU can interleave the Wine loader prefix and its message. FEX
    # independently logs the executable with the same hexadecimal thread ID.
    exe = f"pages{bits}.exe"
    if not (any(f'\\{exe}" at ' in line for line in loaded) or
            any(line.lower().startswith(f"d {int(main, 16):x} load module {exe} (") for line in lines)):
        raise ValueError(f"missing {exe} on guest thread {main}")
    stacks = {tid: guards(lines, tid) for tid in (main, worker)}
    for tid, (lo, base, end, hi) in stacks.items():
        if min(base - lo, hi - end) < page or any(addr % page for addr in (lo, base, end, hi)):
            raise ValueError(f"{module} thread {tid}: host page {page}, guards {base-lo}/{hi-end}, "
                             f"stack {base:#x}..{end:#x}")
    first, second = sorted(stacks.values())
    if first[3] > second[0]:
        raise ValueError("overlapping main and worker FEX stacks")
    evidence = " ".join(f"{tid}=" + "/".join(map(hex, layout)) for tid, layout in stacks.items())
    return f"{module}: main and worker stacks guarded on both sides (host page {page}) {evidence}"


if __name__ == "__main__":
    if platform.machine() != "aarch64":
        sys.exit("requires an ARM64 host")
    if len(sys.argv) != 3 or sys.argv[1] not in ("32", "64"):
        sys.exit("usage: fex_pages.py 32|64 WINE_LOG")
    try:
        print(check(Path(sys.argv[2]).read_text(errors="replace"), int(sys.argv[1]), os.sysconf("SC_PAGE_SIZE")))
    except ValueError as error:
        sys.exit(str(error))
