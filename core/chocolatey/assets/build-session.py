"""Find and actually connect to the container-private display of older images."""
import ctypes
import os
from pathlib import Path
import re
import signal
import stat
import time


DISPLAY = re.compile(r":([0-9]+)(?:\.[0-9]+)?\Z")
SOCKET = re.compile(r"X([0-9]+)\Z")


def select_display(environment, root):
    sockets = set()
    for path in root.glob("X*"):
        match = SOCKET.fullmatch(path.name)
        try:
            if match and stat.S_ISSOCK(path.lstat().st_mode):
                sockets.add(match[1])
        except FileNotFoundError:
            continue
    selected = environment.get("DISPLAY", "")
    match = DISPLAY.fullmatch(selected)
    if match and match[1] in sockets:
        return selected
    if len(sockets) > 1:
        raise ValueError("ambiguous container-private XWayland displays")
    if sockets:
        return ":" + sockets.pop()
    return None


def main():
    # XOpenDisplay can block even if a socket is already listening.
    signal.alarm(60)
    deadline = time.monotonic() + 59
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    while time.monotonic() < deadline:
        try:
            display = select_display(os.environ, Path("/tmp/.X11-unix"))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        connection = x11.XOpenDisplay(display.encode("ascii")) if display else None
        if connection:
            x11.XCloseDisplay(connection)
            print(display)
            return
        time.sleep(0.1)
    raise SystemExit("no usable container-private XWayland display within 60s")


if __name__ == "__main__":
    main()
