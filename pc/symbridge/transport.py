"""Transports and discovery.

A transport is anything that gives us a byte stream to a phone. Only TCP exists
today; a serial transport for the CDC-ACM interface the N79 exposes in PC Suite
mode is deliberately not implemented until the phone-side path is proven (see
docs/FEASIBILITY.md, section 6).
"""

import json
import socket
import time

ANNOUNCE_PORT = 47021
DEFAULT_PORT = 47020
ANNOUNCE_MAGIC = "symbianbridge"


class TcpTransport:
    """TCP to the phone server, one connection, blocking with a timeout."""

    def __init__(self, host, port=DEFAULT_PORT, timeout=8.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = None

    def open(self):
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock.settimeout(self.timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return self

    def recv(self, n):
        return self.sock.recv(n)

    def sendall(self, data):
        self.sock.sendall(data)

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False


class Announcement:
    """One phone seen by UDP discovery."""

    def __init__(self, host, info):
        self.host = host
        self.info = info

    @property
    def port(self):
        return int(self.info.get("port", DEFAULT_PORT))

    @property
    def label(self):
        name = self.info.get("name") or "symbian"
        model = self.info.get("model") or "?"
        return "%s (%s)" % (name, model)

    def __repr__(self):
        return "<Announcement %s:%d %s>" % (self.host, self.port, self.label)


def discover(seconds=2.0, port=ANNOUNCE_PORT):
    """Listen for phone announcements.

    The phone cannot learn a client's address (PyS60 has no getpeername, see
    docs/PYS60-NOTES-equivalent notes), so the phone broadcasts and the PC takes
    the address from the datagram itself.
    """
    found = []
    seen = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.settimeout(0.25)
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            if info.get("magic") != ANNOUNCE_MAGIC:
                continue
            key = (addr[0], info.get("port"))
            if key in seen:
                continue
            seen.add(key)
            found.append(Announcement(addr[0], info))
    finally:
        sock.close()
    return found
