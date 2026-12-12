"""Let the camera board find this server on any network (PC, laptop, phone hotspot) without re-uploading.

Every 2 s the server broadcasts "SEATSAVER port=8000" on UDP port 37020 from each of its network addresses,
and it answers a board's "SEATSAVER?" question directly. Only the port is announced; the board still needs the
right device key to send anything.
"""
from __future__ import annotations

import select
import socket
import threading
import time

FIND_PORT = 37020


def local_ipv4() -> list[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:  # the address used for the default route (no packet is sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.")))


def primary_ipv4() -> str | None:
    """The address phones on the same Wi-Fi use: the one on the default route, else the first local one."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))   # no packet is sent
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith(("127.", "169.254.", "0.")):
            return ip
    except OSError:
        pass
    ips = local_ipv4()
    return ips[0] if ips else None


class Finder:
    def __init__(self, http_port: int):
        self.http_port = http_port
        self.message = f"SEATSAVER port={http_port}".encode()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.answered = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="seatsaver-finder", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _broadcast(self) -> None:
        for ip in local_ipv4():
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.bind((ip, 0))
                s.sendto(self.message, ("255.255.255.255", FIND_PORT))
                s.close()
            except OSError:
                pass

    def _run(self) -> None:
        listener = None
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            listener.bind(("0.0.0.0", FIND_PORT))
        except OSError as exc:  # port taken: still send beacons
            print(f"finder: can't listen on UDP {FIND_PORT} ({exc}); sending announcements only")
            listener = None
        next_beacon = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now >= next_beacon:
                self._broadcast()
                next_beacon = now + 2
            if listener is None:
                time.sleep(0.5)
                continue
            ready, _, _ = select.select([listener], [], [], 0.5)
            if not ready:
                continue
            try:
                data, addr = listener.recvfrom(256)
            except OSError:
                continue
            if data.startswith(b"SEATSAVER?"):
                for target in {addr, (addr[0], FIND_PORT)}:
                    try:
                        listener.sendto(self.message, target)
                    except OSError:
                        pass
                self.answered += 1
        if listener:
            listener.close()
