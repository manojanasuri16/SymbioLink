"""The client side of the SL/1 conversation: requests, data frames, capabilities."""

import json
import os
import struct
import zlib

from . import proto
from .transport import SerialTransport, TcpTransport, find_usb_ports

PROTO_VERSION = 1


class RemoteError(Exception):
    pass


class Device:
    """A connected phone."""

    def __init__(self, transport):
        self.transport = transport
        self.seq = 0
        self.hello_info = None
        self.pending = None  # last DATA-expected length, for convenience

    # ---------------------------------------------------------------- plumbing
    def _next_seq(self):
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq

    def _send(self, ftype, payload):
        self.transport.sendall(proto.pack(ftype, self._next_seq(), payload))

    def _send_json(self, ftype, obj):
        self.transport.sendall(
            proto.pack(ftype, self._next_seq(), json.dumps(obj, separators=(",", ":")).encode("utf-8"))
        )

    def _recv(self):
        return proto.read_frame(self.transport)

    def request(self, op, **args):
        """Send a REQ and return the JSON RES payload as a dict."""
        self._send_json(proto.TYPE_REQ, {"op": op, "args": args})
        frame = self._recv()
        if frame.ftype == proto.TYPE_ERR:
            raise RemoteError(frame.json.get("error", "remote error"))
        if frame.ftype != proto.TYPE_RES:
            raise proto.ProtocolError("expected RES, got %r" % frame)
        return frame.json

    def send_data(self, blob):
        self._send(proto.TYPE_DATA, blob)

    def recv_data(self, size):
        """Read exactly size bytes that arrive as DATA frames."""
        out = bytearray()
        while len(out) < size:
            frame = self._recv()
            if frame.ftype != proto.TYPE_DATA:
                raise proto.ProtocolError("expected DATA, got %r" % frame)
            out.extend(frame.payload)
        if len(out) != size:
            raise proto.ProtocolError("DATA overrun: %d > %d" % (len(out), size))
        return bytes(out)

    # -------------------------------------------------------------------- verbs
    def hello(self, client="symdb"):
        info = self.request("hello", client=client, proto=PROTO_VERSION)
        self.hello_info = info
        return info

    def caps(self):
        return self.request("caps")

    def info(self):
        return self.request("info")

    def battery(self):
        return self.request("battery")

    def ls(self, path):
        return self.request("fs.list", path=path)

    def mkdir(self, path):
        return self.request("fs.mkdir", path=path)

    def rm(self, path):
        return self.request("fs.rm", path=path)

    def read_file(self, path):
        head = self.request("fs.read", path=path)
        size = int(head.get("size", 0))
        return self.recv_data(size) if size else b""

    def write_file(self, remote_path, local_path=None, data=None, chunk_size=32768):
        if data is None:
            with open(local_path, "rb") as fh:
                data = fh.read()
        self.request("fs.write", path=remote_path, size=len(data))
        for part in proto.chunk(data, chunk_size):
            if part:
                self.send_data(part)
        result = self.request("fs.write.end", path=remote_path, size=len(data))
        if not result.get("ok"):
            raise RemoteError(result.get("error", "write failed"))
        return len(data)

    def screencap(self):
        head = self.request("screen.capture")
        size = int(head.get("size", 0))
        return head, self.recv_data(size) if size else b""

    # ------------------------------------------------- packages, apps, procs
    def request_slow(self, op, timeout, **args):
        """A request that may take long on the phone (installer, app list)."""
        old = getattr(self.transport, "timeout", None)
        if hasattr(self.transport, "settimeout"):
            self.transport.settimeout(timeout)
        try:
            return self.request(op, **args)
        finally:
            if old is not None and hasattr(self.transport, "settimeout"):
                self.transport.settimeout(old)

    def install(self, remote_path, drive="C", uid=None, timeout=300.0):
        args = {"path": remote_path, "drive": drive}
        if uid:
            args["uid"] = uid
        return self.request_slow("pkg.install", timeout, **args)

    def uninstall(self, uid, force=False, timeout=180.0):
        args = {"uid": uid}
        if force:
            args["force"] = True
        return self.request_slow("pkg.uninstall", timeout, **args)

    def apps(self):
        return self.request_slow("app.list", 60.0).get("apps", [])

    def start_app(self, uid=None, name=None):
        args = {"uid": uid} if uid else {"name": name}
        return self.request_slow("app.start", 30.0, **args)

    def procs(self):
        return self.request("proc.list").get("procs", [])

    def kill(self, uid=None, name=None, force=False):
        args = {"uid": uid} if uid else {"name": name}
        if force:
            args["force"] = True
        return self.request("proc.kill", **args)

    def reboot(self):
        return self.request("sys.reboot")

    def bootstart(self, enable=None):
        args = {} if enable is None else {"enable": bool(enable)}
        return self.request("sys.bootstart", **args)

    def log_read(self, path, offset=0, max_bytes=65536):
        head = self.request("log.read", path=path, offset=offset, max=max_bytes)
        size = int(head.get("size", 0))
        return head, self.recv_data(size) if size else b""

    def log_list(self):
        return self.request("log.list").get("logs", [])

    def close(self):
        self.transport.close()


def sis_package_uid(path):
    """Package UID of a Symbian 9 SIS file as 8 hex digits, or None."""
    with open(path, "rb") as fh:
        head = fh.read(12)
    if len(head) < 12 or head[:4] != bytes.fromhex("7a1a2010"):
        return None
    return "%08x" % int.from_bytes(head[8:12], "little")


def _sis_field(data, pos):
    """(type, data start, data end, next field) of the SISField at pos."""
    ftype, flen = struct.unpack_from("<LL", data, pos)
    hdr = 8
    if flen & 0x80000000:
        hi = struct.unpack_from("<L", data, pos + 8)[0]
        flen = (flen & 0x7FFFFFFF) | (hi << 31)
        hdr = 12
    start = pos + hdr
    end = start + flen
    if end > len(data):
        raise ValueError("SIS field runs past the end of the file")
    return ftype, start, end, (end + 3) & ~3


def sis_packages(path):
    """Package UIDs in a Symbian 9 SIS file, outer package first, then every
    embedded package (8 hex digits each). [] when the file is not a SIS or
    its controller cannot be read.

    Minimal parse: SISContents (12) -> SISCompressed (3) controller, inflated
    with zlib; then every SISInfo field (14) whose first sub-field is a
    SISUid (9) names one package. Embedded controllers sit in a SISArray
    without their own type tag, but their SISInfo keeps its tag, so a scan
    for the Info+Uid header pattern finds the outer and all embedded ones.
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 24 or data[:4] != bytes.fromhex("7a1a2010"):
        return []
    try:
        ftype, start, end, _ = _sis_field(data, 16)
        if ftype != 12:
            return []
        pos = start
        ctrl = None
        while pos + 8 <= end:
            ftype, fstart, fend, pos = _sis_field(data, pos)
            if ftype == 3:
                algo = struct.unpack_from("<L", data, fstart)[0]
                body = data[fstart + 12:fend]
                ctrl = zlib.decompress(body) if algo == 1 else body
                break
        if ctrl is None:
            return []
    except (ValueError, struct.error, zlib.error):
        return []
    uids = []
    needle = struct.pack("<LL", 9, 4)
    at = ctrl.find(needle)
    while at >= 0:
        if at >= 8 and struct.unpack_from("<L", ctrl, at - 8)[0] == 14 \
                and at + 12 <= len(ctrl):
            uid = "%08x" % struct.unpack_from("<L", ctrl, at + 8)[0]
            if uid not in uids:
                uids.append(uid)
        at = ctrl.find(needle, at + 1)
    return uids


def is_usb_spec(host):
    return host == "usb" or (host or "").startswith("usb:")


def connect(host, port, timeout=8.0, hello=True):
    """host is an IP/hostname, or "usb" / "usb:/dev/ttyACMn" for the cable."""
    if is_usb_spec(host):
        return connect_usb(host[4:] or None, timeout, hello)
    device = Device(TcpTransport(host, port, timeout).open())
    if hello:
        device.hello()
    return device


def connect_usb(path=None, timeout=8.0, hello=True, probe_timeout=3.0):
    """Open the USB cable transport.

    With no path, every Nokia /dev/ttyACM* is tried with a short ``hello``
    and the first that answers is kept (the phone exposes several ACM
    interfaces in PC Suite mode; only the one symbiolink_usb.exe holds answers).
    """
    if path:
        candidates = [path]
    else:
        candidates = find_usb_ports()
        if not candidates:
            raise OSError("no Nokia USB serial port (/dev/ttyACM* with idVendor "
                          "0421): plug the cable in, pick 'PC Suite' mode on "
                          "the phone and start SymbioLink")
    errors = []
    for dev in candidates:
        t = SerialTransport(dev, probe_timeout if (hello and len(candidates) > 1) else timeout)
        try:
            t.open()
        except PermissionError:
            raise
        except OSError as exc:
            errors.append("%s: %s" % (dev, exc))
            continue
        device = Device(t)
        if not hello:
            t.settimeout(timeout)
            return device
        try:
            device.hello()
        except Exception as exc:  # a modem ACM port may echo or babble
            errors.append("%s: no answer (%s)" % (dev, exc or type(exc).__name__))
            t.close()
            continue
        t.settimeout(timeout)
        return device
    raise OSError("no SymbioLink answer over USB: " + "; ".join(errors))


# --------------------------------------------------------------------- state
def state_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "symbiolink", "state.json")


def load_state():
    path = state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_state(state):
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
