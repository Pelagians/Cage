"""The guest can exit successfully even if Wine rounded away both FEX guards."""
import hashlib
import tarfile

import pytest

from tests.probes.fex_pages import check


def trace(bits=64, page=16384, *, worker_page=None, offset=0, worker_start=0x2000000):
    module = "libarm64ecfex" if bits == 64 else "libwow64fex"
    lines = [rf'0024:trace:loaddll:build_module Loaded L"C:\\windows\\system32\\{module}.dll" at 1234: builtin']
    lines.append(rf'0024:trace:loaddll:build_module Loaded L"C:\\pages{bits}.exe" at 1234: native')
    for tid, start, guard in (("0024", 0x1000000, page), ("00d8", worker_start, worker_page or page)):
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


@pytest.mark.parametrize("start", [0x1000000, 0x1200000, 0x1404000])
def test_reject_shared_or_overlapping_stacks_including_guards(start):
    with pytest.raises(ValueError, match="overlapping"):
        check(trace(worker_start=start), 64, 16384)


def test_only_consistent_stack_observations_before_completion_count():
    lines = trace().splitlines()
    worker = lines[-4:-1]
    unrelated = [line.replace("240", "220") for line in worker]  # a smaller allocation
    check("\n".join([*lines[:-1], *unrelated, *worker, lines[-1]]), 64, 16384)
    for other in (trace(worker_page=4096), trace(worker_start=0x3000000)):
        conflict = other.splitlines()[-4:-1]
        for records in (worker + conflict, conflict + worker):
            with pytest.raises(ValueError, match="distinct"):
                check("\n".join([*lines[:-4], *records, lines[-1]]), 64, 16384)
    with pytest.raises(ValueError):
        check("\n".join([*lines[:-4], lines[-1], *worker]), 64, 16384)


def test_interleaved_wine_message_requires_matching_fex_thread():
    lines = trace(32).splitlines()
    lines[1] = 'Loaded L"C:\\pages32.exe" at 1234: native'
    log = "\n".join(["D 24 Load module pages32.exe (pages32.exe-0123456789abcdef): 1234", *lines])
    check(log, 32, 16384)
    with pytest.raises(ValueError, match="pages32.exe"):
        check(log.replace("D 24 ", "D 28 "), 32, 16384)


def test_ge_arm64_layout_only_follows_the_pinned_bin_alias(tmp_path):
    from runtime.fex import RUNNER_FILES, ge_inventory

    (tmp_path / "bin-arm64").mkdir()
    (tmp_path / "bin").symlink_to("bin-arm64")
    for name in RUNNER_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    assert set(ge_inventory(tmp_path)) == set(RUNNER_FILES)
    (tmp_path / "bin").unlink()
    (tmp_path / "bin").symlink_to("other")
    with pytest.raises(ValueError, match="bin layout"):
        ge_inventory(tmp_path)


def test_shared_fex_pairs_are_pinned_and_reproducible(tmp_path, monkeypatch):
    from runtime import fex

    stock = dict.fromkeys(fex.RUNNER_FILES, "stock")
    for runner in ("ge", "soda"):
        with pytest.raises(ValueError, match="inventory"):
            fex.stage(runner, stock, tmp_path / "rejected", tmp_path)
        monkeypatch.setitem(fex.STOCK, runner, fex.digest_json(stock))

    def extract(package, root):
        assert package == "fex-emu-wine"
        for name in fex.MODULES:
            path = root / fex.arm64ec.WINE_DLL_DIRECTORY / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        notices = root / "share/licenses"
        notices.mkdir(parents=True)
        (notices / "LICENSE").write_text("license")
        (root / "unrelated").touch()

    monkeypatch.setattr(fex.arm64ec, "acquire_packages", lambda cache, only: [only])
    monkeypatch.setattr(fex.arm64ec, "extract_rpm", extract)
    monkeypatch.setattr(fex.arm64ec, "install_termination_guard", lambda root: None)
    with pytest.raises(ValueError, match="module set"):
        fex.stage("ge", stock, tmp_path / "rejected", tmp_path)
    assert not (tmp_path / "rejected").exists()
    modules = {f"lib/wine/{p}": hashlib.sha256(p.encode()).hexdigest() for p in fex.MODULES}
    monkeypatch.setattr(fex, "WINE_MODULES", fex.digest_json(modules))
    for runner in ("ge", "soda"):
        archive = tmp_path / runner
        receipt = fex.stage(runner, stock, archive, tmp_path)
        assert receipt["modules"] == modules and len(modules) == 4
        with tarfile.open(archive) as overlay:
            assert set(overlay.getnames()) == {*modules, "share/licenses/LICENSE"}
    assert (tmp_path / "ge").read_bytes() == (tmp_path / "soda").read_bytes()
