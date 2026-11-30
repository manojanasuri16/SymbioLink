"""Transports and discovery.

A transport is anything that gives us a byte stream to a phone:

- TcpTransport: Wi-Fi, straight to the PyS60 server on port 47020.
- SerialTransport: the USB cable. The N79 in "PC Suite" mode exposes USB
  CDC-ACM interfaces (/dev/ttyACM*); symbiolink_usb.exe on the phone relays one of them
  to the same server on 127.0.0.1:47020, so SL/1 frames are identical.
"""

import errno
import glob
import json
import os
import select
import socket
import termios
import time

ANNOUNCE_PORT = 47021
DEFAULT_PORT = 47020
ANNOUNCE_MAGIC = "symbiolink"
ANNOUNCE_MAGICS = ("symbiolink",)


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

    def settimeout(self, timeout):
        self.timeout = timeout
        if self.sock is not None:
            self.sock.settimeout(timeout)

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


NOKIA_VENDOR = "0421"
USB_PERMISSION_HINT = (
    "permission denied on %s: add yourself to the serial group and log in "
    "again:  sudo usermod -aG uucp $USER   (Manjaro/Arch; 'dialout' on "
    "Debian/Ubuntu)"
)


class SerialTransport:
    """USB CDC-ACM tty in raw mode, stdlib only (os + termios + select).

    Same interface as TcpTransport. ``sock`` is the transport itself so code
    that does ``transport.sock.settimeout(None)`` or ``.shutdown()`` (the
    mirror's reader thread) works unchanged.
    """

    def __init__(self, path, timeout=8.0, baud=115200):
        self.path = path
        self.host = path
        self.port = 0
        self.timeout = timeout
        self.baud = baud
        self.fd = None
        self._wake_r = self._wake_w = None
        self.sock = None

    # -------------------------------------------------------------- open
    def open(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise PermissionError(errno.EACCES, USB_PERMISSION_HINT % self.path)
        try:
            self._configure(fd)
        except termios.error:
            pass      # a pty or a tty that refuses some flags still works raw
        self.fd = fd
        self._wake_r, self._wake_w = os.pipe()
        self.sock = self
        self._drain()
        return self

    def _configure(self, fd):
        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        iflag = 0
        oflag = 0
        lflag = 0
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)
        cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL | termios.HUPCL
        if hasattr(termios, "CRTSCTS"):
            cflag &= ~termios.CRTSCTS
        speed = getattr(termios, "B%d" % self.baud, termios.B115200)
        cc = list(cc)
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, speed, speed, cc])
        termios.tcflush(fd, termios.TCIOFLUSH)

    def _drain(self, quiet=0.15, limit=1.0):
        """Discard bytes left over from an earlier session (stale frames)."""
        end = time.time() + limit
        while time.time() < end:
            ready, _, _ = select.select([self.fd], [], [], quiet)
            if not ready:
                return
            try:
                if not os.read(self.fd, 65536):
                    return
            except OSError:
                return

    # ----------------------------------------------------- socket-alikes
    def settimeout(self, timeout):
        self.timeout = timeout

    def shutdown(self, how=None):
        """Wake a reader blocked in recv(); it then sees end of stream."""
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass

    def recv(self, n):
        if self.fd is None:
            return b""
        while True:
            ready, _, _ = select.select([self.fd, self._wake_r], [], [], self.timeout)
            if not ready:
                raise socket.timeout("serial read timed out")
            if self._wake_r in ready:
                return b""
            try:
                data = os.read(self.fd, n)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno == errno.EIO:     # cable pulled / device gone
                    return b""
                raise
            if data:
                return data
            # readable but empty: the tty hung up
            return b""

    def sendall(self, data):
        view = memoryview(data)
        while len(view):
            _, ready, _ = select.select([], [self.fd], [], self.timeout)
            if not ready:
                raise socket.timeout("serial write timed out")
            try:
                sent = os.write(self.fd, view)
            except BlockingIOError:
                continue
            view = view[sent:]

    def close(self):
        for name in ("fd", "_wake_r", "_wake_w"):
            fd = getattr(self, name)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, name, None)
        self.sock = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()
        return False


def _usb_vendor(tty_name):
    """idVendor of the USB device behind /dev/<tty_name>, or None."""
    node = os.path.realpath("/sys/class/tty/%s/device" % tty_name)
    for _ in range(4):
        path = os.path.join(node, "idVendor")
        if os.path.exists(path):
            try:
                with open(path) as fh:
                    return fh.read().strip().lower()
            except OSError:
                return None
        node = os.path.dirname(node)
    return None


def find_usb_ports(vendor=NOKIA_VENDOR):
    """/dev/ttyACM* nodes whose USB parent is a Nokia (idVendor 0421)."""
    ports = []
    for dev in sorted(glob.glob("/dev/ttyACM*")):
        if _usb_vendor(os.path.basename(dev)) == vendor:
            ports.append(dev)
    return ports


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
            if info.get("magic") not in ANNOUNCE_MAGICS:
                continue
            key = (addr[0], info.get("port"))
            if key in seen:
                continue
            seen.add(key)
            found.append(Announcement(addr[0], info))
    finally:
        sock.close()
    return found
