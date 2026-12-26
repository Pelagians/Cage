"""Guest-only WineBridge checks. Never attach to an existing prefix or endpoint."""
import os
import sys
from pathlib import Path
import subprocess
from time import monotonic, sleep

import grpc
from google.protobuf.empty_pb2 import Empty
import winebridge_pb2 as pb
from winebridge_pb2_grpc import WineBridgeStub


def run(*command):
    subprocess.run(command, check=True, timeout=60)


def report(label, start):
    print(label, round((monotonic() - start) * 1000, 2), "ms", flush=True)


def sample(label):
    sizes = []
    for status in Path("/proc").glob("[0-9]*/status"):
        try:
            sizes.extend(int(row.split()[1]) for row in status.read_text().splitlines() if row.startswith("VmRSS:"))
        except FileNotFoundError:
            pass
    print(label, "processes", len(sizes), "sum RSS KiB", sum(sizes))


def missing(read, request):
    try:
        read(request, timeout=5)
    except grpc.RpcError as error:
        if error.code() != grpc.StatusCode.NOT_FOUND:
            raise
    else:
        raise RuntimeError("deleted item readable")


def exercise(rpc):
    key = dict(hive=pb.REGISTRY_HIVE_CURRENT_USER, subkey=r"Software\CageProbe")
    tree = pb.RegistryKeyRequest(**key)
    assert len(rpc.GetRegistryKey(tree, timeout=5).values) == 100
    rpc.DeleteRegistryTree(tree, timeout=5)
    rpc.CreateRegistryKey(tree, timeout=5)
    values = [dict(string="日本語"), dict(dword=0xffffffff), dict(qword=2**60),
              dict(binary=b"\x00\xff"), dict(expand_string=r"%TEMP%\probe")]
    for index, fields in enumerate(values):
        request = pb.RegistryValueRequest(**key, name=str(index) if index else "")
        value = pb.RegistryValue(**fields)
        write = pb.SetRegistryValueRequest(**key, name=request.name, value=value)
        rpc.SetRegistryValue(write, timeout=5)
        assert rpc.GetRegistryValue(request, timeout=5) == value
    start = monotonic()
    for _ in range(100):
        rpc.GetRegistryValue(request, timeout=5)
    report("100 warm reads", start)
    start = monotonic()
    for i in range(100):
        write.name = f"bulk{i}"
        rpc.SetRegistryValue(write, timeout=5)
    report("100 writes", start)
    sample("after writes")
    rpc.DeleteRegistryValue(request, timeout=5)
    missing(rpc.GetRegistryValue, request)
    rpc.DeleteRegistryTree(tree, timeout=5)
    missing(rpc.GetRegistryKey, tree)
    rpc.CreateRegistryKey(tree, timeout=5)
    rpc.SetRegistryValue(write, timeout=5)
    # The released x64 bridge has no view selector. Seed a separate PE32
    # value through Wine and verify both views again after full shutdown.
    view = dict(hive=pb.REGISTRY_HIVE_LOCAL_MACHINE, subkey=r"Software\CageView", name="bits")
    run("wine", "reg", "add", r"HKLM\Software\CageView", "/v", "bits", "/d", "PE32", "/reg:32", "/f")
    request = pb.RegistryValueRequest(**view)
    rpc.CreateRegistryKey(pb.RegistryKeyRequest(hive=request.hive, subkey=request.subkey), timeout=5)
    missing(rpc.GetRegistryValue, request)
    rpc.SetRegistryValue(pb.SetRegistryValueRequest(**view, value=pb.RegistryValue(string="AMD64")), timeout=5)
    assert rpc.GetRegistryValue(request, timeout=5).string == "AMD64"
    dll = pb.DllOverrideRequest(dll="cageprobe")
    rpc.SetDllOverride(pb.SetDllOverrideRequest(dll=dll.dll, mode=pb.NATIVE_BUILTIN), timeout=5)
    assert rpc.GetDllOverride(dll, timeout=5).mode == pb.NATIVE_BUILTIN
    rpc.DeleteDllOverride(dll, timeout=5)
    print("services", len(rpc.ListServices(Empty(), timeout=10).services))
    assert any(d.letter.startswith("C") for d in rpc.ListDrives(Empty(), timeout=10).drives)
    job = pb.LaunchProcessRequest(id="probe", executable=r"C:\windows\system32\notepad.exe")
    pid = rpc.LaunchProcess(job, timeout=10).pid
    assert pid in {p.pid for p in rpc.ListProcesses(Empty(), timeout=5).processes}
    rpc.KillProcess(pb.KillProcessRequest(id=job.id), timeout=5)
    for _ in range(50):
        if pid not in {p.pid for p in rpc.ListProcesses(Empty(), timeout=5).processes}:
            break
        sleep(.1)
    else:
        raise RuntimeError("job still visible")
    print("registry, DLL and process checks passed")


def benchmark():
    if (Path("/proc/self/ns/net").stat().st_ino == int(sys.argv[1]) or Path("/work/other-prefix").exists()
            or not Path("/run/.containerenv").exists() or os.getenv("WINEPREFIX") != "/work/home/prefix"
            or Path("/work/home/prefix").exists() or set(os.listdir("/sys/class/net")) != {"lo"}):
        raise RuntimeError("requires a fresh network-isolated producer")
    Path("/work/home").mkdir()
    start = monotonic()
    run("env", "WINEDLLOVERRIDES=mscoree,mshtml=", "wineboot", "--init")
    run("wineserver", "-w")
    report("bare prefix", start)
    start = monotonic()
    run("wine", "cmd", "/c", "exit 0")
    report("ordinary cold cmd", start)
    run("wineserver", "-w")
    sample("idle")
    start = monotonic()
    run("wine", "regedit", "/S", "/probe/baseline.reg")
    report("cold regedit 100 writes", start)
    start = monotonic()
    run("wine", "regedit", "/S", "/probe/baseline.reg")
    report("warm regedit 100 writes", start)
    run("wineserver", "-w")
    port = Path("/work/home/prefix/drive_c/bridge.port")
    session(port)
    run("wineserver", "-w")
    sample("quiescent")
    run("wine", "reg", "query", r"HKCU\Software\CageProbe", "/v", "bulk99")
    run("wineserver", "-w")
    for bits, marker in (("32", b"PE32"), ("64", b"AMD64")):
        result = subprocess.check_output(["wine", "reg", "query", r"HKLM\Software\CageView",
                                          "/v", "bits", "/reg:" + bits], timeout=30)
        if marker not in result:
            raise RuntimeError("registry view mismatch after restart")
    print("separate PE32 / AMD64 registry views persisted")
    run("wineserver", "-w")
    session(port, interrupt=True)
    run("wineserver", "-w")
    if not port.is_file():
        raise RuntimeError("expected stale discovery after forced interruption")
    try:
        session(port)
    except FileExistsError:
        print("stale discovery refused after crash")
    else:
        raise RuntimeError("reused stale endpoint")


def session(port, interrupt=False):
    if os.path.lexists(port):
        raise FileExistsError(port)
    start = monotonic()
    agent = subprocess.Popen(["wine", "/probe/bottles-winebridge.exe"],
        env=dict(os.environ, WINEBRIDGE_PORT_FILE=r"C:\bridge.port", RUST_LOG="warn"))
    try:
        while not port.is_file():
            if agent.poll() is not None or monotonic() - start > 40:
                raise RuntimeError(f"bridge unavailable, status {agent.poll()}")
            sleep(.02)
        number = int(port.read_text())
        if not 1 <= number <= 65535:
            raise RuntimeError("invalid port")
        with grpc.insecure_channel(f"127.0.0.1:{number}", options=[("grpc.enable_http_proxy", 0)]) as channel:
            rpc = WineBridgeStub(channel)
            rpc.ListProcesses(Empty(), timeout=10, wait_for_ready=True)
            if interrupt:
                return
            report("cold bridge and first list", start)
            sample("bridge")
            exercise(rpc)
            rpc.Shutdown(Empty(), timeout=5)
        assert agent.wait(timeout=15) == 0 and not port.exists()
    finally:
        if agent.poll() is None:
            agent.kill()
            agent.wait(timeout=5)


if __name__ == "__main__":
    benchmark()
