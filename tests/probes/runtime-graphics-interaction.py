"""Require an application dialog in response to keyboard input through Selkies."""
import asyncio
import json
import os
import socket
import ssl
import sys

from websockets.asyncio.client import connect


def views():
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(2)
        client.connect(os.path.join(os.environ["XDG_RUNTIME_DIR"], "labwc.sock"))
        client.sendall(b"LIST\n")
        with client.makefile("rb") as stream:
            return json.load(stream)["views"]


async def dialog(client):
    initial = {view["id"] for view in views()}
    await client.send("kd,65507")  # Control_L
    try:
        await client.send("kd,111")  # o
        await asyncio.sleep(0.1)
        await client.send("ku,111")
    finally:
        await client.send("ku,65507")
    for _ in range(40):
        found = [view for view in views()
                 if view["id"] not in initial and view["title"].strip().casefold() == "open"]
        if len(found) == 1:
            break
        await asyncio.sleep(0.25)
    else:
        raise ValueError("Notepad did not open its file dialog after Ctrl+O")
    await client.send("kd,65307")  # Escape
    await asyncio.sleep(0.1)
    await client.send("ku,65307")
    for _ in range(40):
        remaining = views()
        if not any(view["id"] == found[0]["id"] for view in remaining) and any(
                view["id"] in initial and "notepad" in view["title"].casefold() for view in remaining):
            return
        await asyncio.sleep(0.25)
    raise ValueError("Notepad dialog did not close after Escape")


async def main():
    # This service is the test container's own loopback-only HTTPS endpoint.
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.check_hostname = False
    tls.verify_mode = ssl.CERT_NONE
    async with connect("wss://127.0.0.1:3001/websockets", ssl=tls, open_timeout=5) as client:
        await dialog(client)


if __name__ == "__main__":
    asyncio.run(main())
    sys.stdout.write("Notepad opened and dismissed a file dialog after streamed keyboard input\n")
