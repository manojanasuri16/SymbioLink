"""Port forwarding over the SL/1 connection: `symdb forward`, `symdb reverse`
and the HTTP/HTTPS proxy that gives phone apps the PC's internet.

Wire format (docs/PROTOCOL.md, "Port forwarding"):

- CHAN frame (type 4): seq = channel id, payload = bytes; empty = close.
- ACK frame (type 5): seq = channel id, payload = ASCII decimal bytes the
  receiver wrote to its local socket. At most WINDOW bytes in flight per
  channel and direction.
- REQ chan.open {id, host, port}: the phone connects (forward).
- REQ chan.listen {port}: the phone listens on 127.0.0.1:port (reverse) and
  reports each accepted connection as a RES on the listen's seq:
  {"event": "accept", "id": n, "port": p}.

One process owns the phone's single client connection, so every tunnel of
a session runs in one `symdb forward/reverse` invocation (see -L/-R).
"""

import queue
import select
import socket
import socketserver
import sys
import threading
import urllib.parse

from . import proto
from .device import RemoteError

WINDOW = 65536
READ_SIZE = 16384
FIRST_FORWARD_ID = 1
LAST_FORWARD_ID = 0x7FFF


class Mux:
    """Owns an authenticated Device: one reader thread demultiplexes RES/ERR
    (by seq), CHAN and ACK frames (by channel id)."""

    def __init__(self, device, log=None):
        self.dev = device
        self.t = device.transport
        self.log = log or (lambda msg: print(msg, file=sys.stderr))
        self.send_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.pending = {}      # seq -> [threading.Event, frame]
        self.handlers = {}     # seq -> callable(dict) for pushed events
        self.chans = {}
        self.next_id = FIRST_FORWARD_ID
        self.closed = threading.Event()
        self.error = None
        self.t.settimeout(None)
        self.reader = threading.Thread(target=self._read, name="symdb-mux", daemon=True)
        self.reader.start()

    # ------------------------------------------------------------ frames
    def send(self, ftype, seq, payload=b""):
        if self.closed.is_set():
            raise OSError("link to the phone is closed")
        with self.send_lock:
            self.t.sendall(proto.pack(ftype, seq, payload))

    def call(self, op, timeout=30.0, on_event=None, **args):
        with self.state_lock:
            seq = self.dev._next_seq()
            slot = [threading.Event(), None]
            self.pending[seq] = slot
            if on_event is not None:
                self.handlers[seq] = on_event
        self.send(proto.TYPE_REQ, seq, proto.json_bytes({"op": op, "args": args}))
        if not slot[0].wait(timeout):
            with self.state_lock:
                self.pending.pop(seq, None)
            raise OSError("%s: no answer from the phone in %d s" % (op, timeout))
        frame = slot[1]
        if frame is None:
            raise OSError("link to the phone closed (%s)" % (self.error or "?"))
        if frame.ftype == proto.TYPE_ERR:
            with self.state_lock:
                self.handlers.pop(seq, None)
            raise RemoteError(frame.json.get("error", "remote error"))
        return frame.json

    def new_id(self):
        with self.state_lock:
            for _ in range(LAST_FORWARD_ID):
                cid = self.next_id
                self.next_id = cid + 1 if cid < LAST_FORWARD_ID else FIRST_FORWARD_ID
                if cid not in self.chans:
                    return cid
        raise OSError("no free channel id")

    def _read(self):
        try:
            while True:
                frame = proto.read_frame(self.t)
                if frame.ftype in (proto.TYPE_CHAN, proto.TYPE_ACK):
                    ch = self.chans.get(frame.seq)
                    if ch is None:
                        continue
                    if frame.ftype == proto.TYPE_ACK:
                        try:
                            ch.on_ack(int(frame.payload or b"0"))
                        except ValueError:
                            pass
                    elif frame.payload:
                        ch.on_data(frame.payload)
                    else:
                        ch.on_remote_close()
                    continue
                if frame.ftype in (proto.TYPE_RES, proto.TYPE_ERR):
                    with self.state_lock:
                        slot = self.pending.pop(frame.seq, None)
                        handler = self.handlers.get(frame.seq)
                    if slot is not None:
                        slot[1] = frame
                        slot[0].set()
                    elif handler is not None:
                        try:
                            handler(frame.json if frame.ftype == proto.TYPE_RES
                                    else {"event": "error", "error": frame.json.get("error")})
                        except Exception as exc:  # noqa: BLE001
                            self.log("symdb: event handler failed: %s" % exc)
                # DATA frames (event pushes of other features) are ignored here
        except Exception as exc:  # noqa: BLE001 - link gone
            self.error = str(exc) or type(exc).__name__
        finally:
            self.closed.set()
            with self.state_lock:
                slots = list(self.pending.values())
                self.pending.clear()
            for slot in slots:
                slot[0].set()
            for ch in list(self.chans.values()):
                ch.on_remote_close()

    def close(self):
        try:
            self.t.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError, TypeError):
            try:
                self.t.sock.shutdown(socket.SHUT_RDWR)
            except Exception:  # noqa: BLE001
                pass
        self.dev.close()


class Channel:
    """One tunnelled TCP connection. A reader thread moves local bytes to the
    phone (stalls at WINDOW unacked bytes); a writer thread writes the
    phone's bytes to the local socket and acknowledges them."""

    def __init__(self, mux, cid, sock=None, label=""):
        self.mux = mux
        self.cid = cid
        self.sock = sock
        self.label = label
        self.inflight = 0
        self.cv = threading.Condition()
        self.closed = False
        self.wq = queue.Queue()
        self.ready = threading.Event()
        if sock is not None:
            self.ready.set()
        self.rx = self.tx = 0
        mux.chans[cid] = self
        threading.Thread(target=self._writer, daemon=True,
                         name="symdb-chan%d-w" % cid).start()

    def attach(self, sock):
        self.sock = sock
        self.ready.set()

    def start(self):
        threading.Thread(target=self._reader, daemon=True,
                         name="symdb-chan%d-r" % self.cid).start()

    # local -> phone
    def _reader(self):
        try:
            while not self.closed:
                with self.cv:
                    while self.inflight >= WINDOW and not self.closed:
                        self.cv.wait(1.0)
                if self.closed:
                    return
                data = self.sock.recv(READ_SIZE)
                if not data:
                    break
                with self.cv:
                    self.inflight += len(data)
                self.tx += len(data)
                self.mux.send(proto.TYPE_CHAN, self.cid, data)
        except OSError:
            pass
        self._close(notify=True)

    def on_ack(self, n):
        with self.cv:
            self.inflight = max(0, self.inflight - n)
            self.cv.notify_all()

    # phone -> local
    def on_data(self, data):
        self.wq.put(data)

    def on_remote_close(self):
        self.wq.put(None)

    def _writer(self):
        self.ready.wait()
        while True:
            data = self.wq.get()
            if data is None or self.sock is None:
                break
            try:
                self.sock.sendall(data)
            except OSError:
                break
            self.rx += len(data)
            try:
                self.mux.send(proto.TYPE_ACK, self.cid, str(len(data)).encode("ascii"))
            except OSError:
                break
        self._close(notify=data is not None)

    def _close(self, notify):
        with self.cv:
            if self.closed:
                return
            self.closed = True
            self.cv.notify_all()
        if self.mux.chans.get(self.cid) is self:
            del self.mux.chans[self.cid]
        if notify:
            try:
                self.mux.send(proto.TYPE_CHAN, self.cid, b"")
            except OSError:
                pass
        self.wq.put(None)
        self.ready.set()
        if self.sock is not None:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.sock.close()


# ------------------------------------------------------------- forward
def parse_tcp(text, need_host=False, default_host="127.0.0.1"):
    """'tcp:8080' / '8080' -> (default_host, 8080); 'tcp:host:80' / 'host:80'."""
    t = text[4:] if text.startswith("tcp:") else text
    host, _, port = t.rpartition(":")
    if not host:
        if need_host:
            raise ValueError("%r: need host:port" % text)
        host = default_host
    try:
        port = int(port)
    except ValueError:
        raise ValueError("%r: bad port" % text)
    if not 0 < port < 65536:
        raise ValueError("%r: port out of range" % text)
    return host, port


class Forward:
    """PC listens on local_addr; each connection becomes a channel the phone
    connects to remote_host:remote_port."""

    def __init__(self, mux, local_addr, remote_host, remote_port):
        self.mux = mux
        self.remote = (remote_host, remote_port)
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(local_addr)
        self.srv.listen(8)
        self.local = self.srv.getsockname()
        threading.Thread(target=self._accept, daemon=True, name="symdb-fwd").start()

    def _accept(self):
        while not self.mux.closed.is_set():
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._open, args=(conn,), daemon=True).start()

    def _open(self, conn):
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        cid = self.mux.new_id()
        ch = Channel(self.mux, cid, conn, "%s:%d" % self.remote)
        try:
            self.mux.call("chan.open", 30.0, id=cid, host=self.remote[0], port=self.remote[1])
        except (RemoteError, OSError) as exc:
            self.mux.log("symdb forward: %s:%d via the phone: %s" % (self.remote + (exc,)))
            ch._close(notify=False)
            return
        ch.start()

    def close(self):
        self.srv.close()


class Reverse:
    """The phone listens on 127.0.0.1:phone_port; each connection is joined
    to a new TCP connection from the PC to target."""

    def __init__(self, mux, phone_port, target):
        self.mux = mux
        self.phone_port = phone_port
        self.target = target
        self.res = mux.call("chan.listen", 30.0, on_event=self._event, port=phone_port)

    def _event(self, ev):
        if ev.get("event") == "error":
            self.mux.log("symdb reverse: %s" % ev.get("error"))
            return
        if ev.get("event") != "accept":
            return
        # Registered here, in the reader thread, before the next frame (this
        # channel's first bytes) is read.
        ch = Channel(self.mux, int(ev["id"]), None, "reverse %d" % self.phone_port)
        threading.Thread(target=self._join, args=(ch,), daemon=True).start()

    def _join(self, ch):
        try:
            sock = socket.create_connection(self.target, 15)
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as exc:
            self.mux.log("symdb reverse: cannot reach %s:%d: %s" % (self.target + (exc,)))
            ch._close(notify=True)
            return
        ch.attach(sock)
        ch.start()


# --------------------------------------------------------------- proxy
HOP_HEADERS = {"proxy-connection", "connection", "keep-alive", "proxy-authorization",
               "te", "trailer", "upgrade"}


class ProxyHandler(socketserver.StreamRequestHandler):
    """Minimal HTTP proxy: CONNECT host:port (HTTPS and any TCP) and plain
    http:// requests (absolute URI), one request per connection."""

    timeout = 120
    rbufsize = 0    # unbuffered: nothing past the headers is read ahead

    def handle(self):
        try:
            line = self.rfile.readline(8192).decode("latin-1")
        except OSError:
            return
        parts = line.split()
        if len(parts) != 3:
            return
        method, target, version = parts
        headers = []
        while True:
            h = self.rfile.readline(8192).decode("latin-1")
            if h in ("\r\n", "\n", ""):
                break
            headers.append(h.rstrip("\r\n"))
        log = self.server.log
        try:
            if method.upper() == "CONNECT":
                host, _, port = target.rpartition(":")
                up = socket.create_connection((host.strip("[]"), int(port or 443)), 20)
                self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.wfile.flush()
                log("proxy CONNECT %s" % target)
                self._splice(up, b"")
                return
            url = urllib.parse.urlsplit(target)
            if url.scheme != "http" or not url.hostname:
                self._error(400, "absolute http:// URL or CONNECT expected")
                return
            up = socket.create_connection((url.hostname, url.port or 80), 20)
        except (OSError, ValueError) as exc:
            self._error(502, "cannot reach %s: %s" % (target, exc))
            return
        path = url.path or "/"
        if url.query:
            path += "?" + url.query
        out = ["%s %s %s" % (method, path, version)]
        has_host = False
        for h in headers:
            name = h.split(":", 1)[0].strip().lower()
            if name in HOP_HEADERS:
                continue
            has_host = has_host or name == "host"
            out.append(h)
        if not has_host:
            out.append("Host: %s" % url.netloc)
        out.append("Connection: close")
        log("proxy %s %s" % (method, target))
        self._splice(up, ("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))

    def _error(self, code, text):
        body = text.encode("utf-8", "replace")
        try:
            self.wfile.write(b"HTTP/1.1 %d Error\r\nContent-Type: text/plain\r\n"
                             b"Content-Length: %d\r\nConnection: close\r\n\r\n%s"
                             % (code, len(body), body))
        except OSError:
            pass

    def _splice(self, up, first):
        client = self.connection
        try:
            if first:
                up.sendall(first)
            socks = [client, up]
            while True:
                ready, _, _ = select.select(socks, [], [], self.timeout)
                if not ready:
                    return
                for s in ready:
                    data = s.recv(65536)
                    if not data:
                        return
                    (up if s is client else client).sendall(data)
        except OSError:
            return
        finally:
            up.close()


class Proxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr=("127.0.0.1", 0), log=None):
        self.log = log or (lambda m: None)
        super().__init__(addr, ProxyHandler)
        threading.Thread(target=self.serve_forever, daemon=True, name="symdb-proxy").start()
