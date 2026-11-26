"""The client side of the SB/1 conversation: requests, data frames, capabilities."""

import json
import os

from . import proto
from .transport import TcpTransport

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
    def hello(self, client="symadb"):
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

    def close(self):
        self.transport.close()


def connect(host, port, timeout=8.0, hello=True):
    device = Device(TcpTransport(host, port, timeout).open())
    if hello:
        device.hello()
    return device


# --------------------------------------------------------------------- state
def state_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "symbianbridge", "state.json")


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
