"""The guest can exit successfully even if Wine rounded away both FEX guards."""
import pytest

from tests.probes.fex_pages import check


def trace(bits=64, page=16384, *, worker_page=None, offset=0):
    module = "libarm64ecfex" if bits == 64 else "libwow64fex"
    lines = [rf'0024:trace:loaddll:build_module Loaded L"C:\\windows\\system32\\{module}.dll" at 1234: builtin']
    lines.append(rf'0024:trace:loaddll:build_module Loaded L"C:\\pages{bits}.exe" at 1234: native')
    for tid, start, guard in (("0024", 0x1000000, page), ("00d8", 0x2000000, worker_page or page)):
        base = start + guard + offset
        end = base + 0x400000
        for lo, hi, flags in ((start + offset, base, "-----"), (base, end, "c-rw-"), (end, end + guard, "-----")):
            lines.append(f"{tid}:trace:virtual:dump_view       {lo:#x} - {hi - 1:#x} {flags}")
    return "\n".join(lines + [f"FEX pages {bits} 0024 00d8\r\n"])


@pytest.mark.parametrize("bits", [32, 64])
@pytest.mark.parametrize("page", [4096, 16384, 65536])
def test_host_sized_guards(bits, page):
    assert str(page) in check(trace(bits, page), bits, page)


@pytest.mark.parametrize("log", [
    trace().replace("pages64.exe", "unrelated.exe"), trace().replace("0024 00d8", "0024 0024"),
    trace().replace("0x1407fff -----", "0x1404fff -----"),
    trace(page=4096), trace(worker_page=4096), trace(offset=4096),
    trace().replace("-----", "c-rw-", 1), trace().replace("00d8:trace", "00dc:trace"),
    trace().replace("libarm64ecfex", "libwow64fex"), trace(32),
    trace().split("FEX pages")[0], trace() * 2,
])
def test_reject_wrong_or_incomplete_stack_evidence(log):
    with pytest.raises(ValueError):
        check(log, 64, 16384)


def test_interleaved_wine_message_requires_matching_fex_thread():
    lines = trace(32).splitlines()
    lines[1] = 'Loaded L"C:\\pages32.exe" at 1234: native'
    log = "\n".join(["D 24 Load module pages32.exe (pages32.exe-0123456789abcdef): 1234", *lines])
    check(log, 32, 16384)
    with pytest.raises(ValueError, match="pages32.exe"):
        check(log.replace("D 24 ", "D 28 "), 32, 16384)
