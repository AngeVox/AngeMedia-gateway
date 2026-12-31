"""Bounded, local-only readiness check for the native fnOS launcher."""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import sys
from time import monotonic, sleep


def _process_stamp(pid: int) -> str | None:
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[-1].split()
        return fields[19] if fields[0] != "Z" else None
    except (OSError, ValueError, IndexError):
        return None


def _owns_listener(pid: int, port: int) -> bool:
    """Require the intended process to own the IPv4 listener probed by main."""
    # cmd/main launches Uvicorn on 0.0.0.0; we probe 127.0.0.1. Do not
    # accept listeners for other addresses, ports or unrelated processes.
    loopback = int.from_bytes(socket.inet_aton("127.0.0.1"), sys.byteorder)
    endpoints = {f"{address:08X}:{port:04X}" for address in (0, loopback)}
    try:
        with open(f"/proc/{pid}/net/tcp", encoding="ascii") as table:
            listeners = set()
            for line in table:
                fields = line.split()
                if len(fields) > 9 and fields[1] in endpoints and fields[3] == "0A":
                    listeners.add(f"socket:[{fields[9]}]")
        if not listeners:
            return False
        owned = set()
        with os.scandir(f"/proc/{pid}/fd") as descriptors:
            for fd in descriptors:
                try:
                    owned.add(os.readlink(fd.path))
                except FileNotFoundError:
                    continue  # Ordinary descriptor churn.
        return listeners.issubset(owned)
    except OSError:
        # An unavailable proc entry must never be taken as evidence of readiness.
        return False


def wait_for_api(port: int, pid: int, timeout: float = 30.0, *, once: bool = False) -> bool:
    stamp = _process_stamp(pid)
    if stamp is None:
        return False
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if _process_stamp(pid) != stamp:
            return False
        if _owns_listener(pid, port):
            # The local probe never follows redirects or uses a system proxy.
            conn = HTTPConnection("127.0.0.1", port, timeout=0.5)
            try:
                conn.request("GET", "/health")
                reply = conn.getresponse()
                if (reply.status == 200 and json.loads(reply.read(256)) == {"status": "ok"}
                        and _process_stamp(pid) == stamp and _owns_listener(pid, port)):
                    return True
            except (OSError, HTTPException, ValueError):
                pass
            finally:
                conn.close()
        if once:
            return False
        sleep(0.25)
    return False


if __name__ == "__main__":
    raise SystemExit(0 if wait_for_api(int(sys.argv[1]), int(sys.argv[2]), once="--once" in sys.argv[3:]) else 1)
