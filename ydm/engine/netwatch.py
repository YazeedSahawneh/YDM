"""Watches the network connection: dropped, back, or a different network (Wi-Fi to cable, another Wi-Fi, a VPN).

How it knows, without sending anything: it asks the system which local address it would use to reach the
internet (a UDP "connect" picks a route and sends no packet). No address = offline. A different address =
a different network. On Windows the Wi-Fi's name is read too (netsh), only when the address changes.

A reading has to repeat before it counts, so a blip of a second doesn't pause everything.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable

ROUTE_PROBE = ("192.0.2.1", 9)          # TEST-NET-1: never answered, never sent to (UDP connect only picks a route)


@dataclass(frozen=True)
class NetState:
    online: bool
    address: str = ""
    name: str = ""                       # the Wi-Fi's name, or "" (cable, unknown)

    @property
    def label(self) -> str:
        if not self.online:
            return "Offline"
        return f"{self.name} · {self.address}" if self.name else self.address


def local_address() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(ROUTE_PROBE)
        ip = s.getsockname()[0]
        return "" if ip.startswith(("0.", "127.")) else ip
    except OSError:
        return ""
    finally:
        s.close()


def wifi_name() -> str:
    if os.name != "nt":
        return ""
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=4,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    connected = re.search(r"^\s*State\s*:\s*connected", out, re.M | re.I)
    m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
    return m.group(1).strip() if connected and m else ""


def read_state() -> NetState:
    ip = local_address()
    return NetState(True, ip, wifi_name()) if ip else NetState(False)


class NetWatch:
    """Calls on_change(kind, old, new) with kind "offline" | "online" | "changed", from its own thread."""

    def __init__(self, on_change: Callable[[str, NetState, NetState], None],
                 reader: Callable[[], NetState] = read_state, interval: float = 2.0, confirm: int = 2):
        self.on_change = on_change
        self.reader = reader
        self.interval = interval
        self.confirm = confirm
        self.state: NetState = NetState(True)
        self._seen: NetState | None = None
        self._same = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        try:
            self.state = self.reader()
        except Exception:  # noqa: BLE001
            self.state = NetState(True)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="netwatch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.poll()

    def poll(self) -> None:
        """One reading (the thread calls this; tests call it directly)."""
        try:
            now = self.reader()
        except Exception:  # noqa: BLE001
            return
        if now == self.state:
            self._seen, self._same = None, 0
            return
        if now != self._seen:
            self._seen, self._same = now, 1
        else:
            self._same += 1
        if self._same < self.confirm:
            return
        old, self.state = self.state, now
        self._seen, self._same = None, 0
        if old.online and not now.online:
            kind = "offline"
        elif not old.online and now.online:
            kind = "online"
        elif old.address == now.address and old.name == now.name:
            return
        else:
            kind = "changed"
        try:
            self.on_change(kind, old, now)
        except Exception:  # noqa: BLE001
            pass
