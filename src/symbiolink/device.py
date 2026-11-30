"""The client side of the SL/1 conversation: requests, data frames, capabilities."""

import json
import os
import random
import struct
import zlib

from . import auth as auth_mod
from . import proto
from .transport import (BtTransport, SerialTransport, TcpTransport, UsbLibTransport,
                        find_usb_ports)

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
        # USB cable: skip stale bytes/replies from an earlier session before
        # each reply (see request); set by connect_usb
        self.resync = False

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

    def _recv_reply(self, seq):
        """The RES/ERR for request ``seq``. With ``resync`` (USB), garbage and
        replies to other sequence numbers (left over from an earlier session
        on the same tty) are skipped instead of failing the command."""
        if not self.resync:
            return self._recv()
        errors = 0
        while True:
            try:
                frame = proto.read_frame_resync(self.transport)
            except proto.ProtocolError as exc:
                if "closed" in str(exc):
                    raise
                errors += 1
                if errors > 8:
                    raise
                continue
            if frame.ftype in (proto.TYPE_RES, proto.TYPE_ERR) and frame.seq != seq:
                continue      # a stale reply
            if frame.ftype == proto.TYPE_DATA and frame.seq != seq:
                continue      # stale stream/file data
            return frame

    def request(self, op, **args):
        """Send a REQ and return the JSON RES payload as a dict."""
        self._send_json(proto.TYPE_REQ, {"op": op, "args": args})
        frame = self._recv_reply(self.seq)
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
    def hello(self, client="symdb", pc_id=None):
        args = {"client": client, "proto": PROTO_VERSION, "hello": auth_mod.HELLO_VERSION}
        if pc_id:
            args["pc_id"] = pc_id
        info = self.request("hello", **args)
        self.hello_info = info
        return info

    @property
    def auth_info(self):
        """The phone's `auth` object from hello ({} for servers before 0.6)."""
        return (self.hello_info or {}).get("auth") or {}

    @property
    def phone_id(self):
        return self.auth_info.get("phone_id")

    def handshake(self, client="symdb", store=None, authenticate=True):
        """hello, then the challenge-response when the phone asks for it.

        Raises auth.NotPaired when this PC has no key for the phone."""
        store = store or auth_mod.KeyStore()
        pc_id = store.data.get("pc_id")
        info = self.hello(client, pc_id)
        state = self.auth_info.get("state")
        if state == "required" and authenticate:
            auth_mod.authenticate(self, store, self.auth_info)
            info = self.hello(client, pc_id)
        if self.phone_id:
            store.note(self.phone_id, model=(info.get("device") or {}).get("model"),
                       last=getattr(self.transport, "spec", None))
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


def is_usblib_spec(host):
    return host == "usblib" or (host or "").startswith("usblib:")


def is_bt_spec(host):
    return (host or "").startswith("bt:")


def is_id_spec(host):
    return (host or "").startswith("id:")


def _finish(device, hello, store, spec):
    device.transport.spec = spec
    if hello:
        try:
            device.handshake(store=store)
        except BaseException:
            device.close()
            raise
    return device


def connect(host, port=0, timeout=8.0, hello=True, store=None, authenticate=True):
    """Open a phone. host is one of

    - an IP address or hostname (Wi-Fi, ``port`` = 47020 by default)
    - ``usb`` / ``usb:/dev/ttyACMn``: the cable through the Linux serial driver
    - ``usblib`` / ``usblib:BUS-ADDR``: the cable through libusb (pyusb), for
      Windows/macOS or Linux without the udev rule
    - ``bt:AA:BB:CC:DD:EE:FF[/CH]``: Bluetooth RFCOMM
    - ``id:<phone id>``: whichever transport finds the phone with that id

    With hello (default) the connection is authenticated when the phone
    requires it (pairing, see auth.py).
    """
    if is_id_spec(host):
        from .targets import resolve_id
        host, port = resolve_id(host[3:], timeout=timeout)
    if is_usb_spec(host):
        return connect_usb(host[4:] or None, timeout, hello, store=store)
    if is_usblib_spec(host):
        t = UsbLibTransport(host[7:] or None, timeout).open()
        return _finish(Device(t), hello, store, host)
    if is_bt_spec(host):
        t = BtTransport.from_spec(host, timeout).open()
        return _finish(Device(t), hello, store, "bt:%s/%d" % (t.addr, t.channel))
    if ":" in (host or "") and not port:
        host, _, p = host.rpartition(":")
        port = int(p)
    device = Device(TcpTransport(host, port or DEFAULT_TCP_PORT, timeout).open())
    return _finish(device, hello, store, "%s:%d" % (host, port or DEFAULT_TCP_PORT))


DEFAULT_TCP_PORT = 47020


def connect_usb(path=None, timeout=8.0, hello=True, probe_timeout=3.0, store=None):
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
                          "the phone and start SymbioLink (Linux needs "
                          "'symdb setup-udev'; elsewhere use -s usblib)")
    errors = []
    for dev in candidates:
        device = None
        # two tries per port: the first may meet a session the phone has not
        # finished tearing down (stale bytes, a reply still queued)
        for attempt in (1, 2):
            t = SerialTransport(dev, probe_timeout if (hello and len(candidates) > 1) else timeout)
            try:
                t.open()
            except PermissionError:
                raise
            except OSError as exc:
                errors.append("%s: %s" % (dev, exc))
                break
            t.spec = "usb:" + dev
            device = Device(t)
            device.resync = True
            # a random start makes replies from an earlier session (which
            # also counted from 1) distinguishable; < 2**30 keeps PyS60 ints
            device.seq = random.randint(0x10000, 0x3FFF0000)
            if not hello and len(candidates) == 1:
                t.settimeout(timeout)
                return device
            try:
                device.hello()
            except RemoteError:
                # the SymbioLink server answered (e.g. an old-client refusal)
                t.close()
                raise
            except Exception as exc:  # a modem ACM port may echo or babble
                t.close()
                device = None
                if attempt == 2:
                    errors.append("%s: no answer (%s)" % (dev, exc or type(exc).__name__))
                continue
            break
        if device is None:
            continue
        t.settimeout(timeout)
        if not hello:
            # probed only to find the answering port (several ACM ports);
            # the caller sends its own hello, e.g. symdb pair
            return device
        try:
            device.handshake(store=store)
        except BaseException:
            t.close()
            raise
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
