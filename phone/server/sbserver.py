# SymbianBridge device server (PyS60 1.4.5, Python 2.2).
#
# One client at a time, everything on the main thread with callback sockets -
# PyS60 has no active scheduler on other threads and socket.close() would shut
# down the shared socket server and Wi-Fi (see docs/PYS60-NOTES.md in RetroSend,
# summarised in docs/ARCHITECTURE.md here). Sockets are never closed while the
# app runs: a finished connection is shutdown(2) and dropped.
#
# Keys: Select = toggle the announcement, Back = exit.

import os
import socket
import sys
import types
import e32
import appuifw
import key_codes

import proto
import minijson
import s60v3
from handlers import Handlers, Unsupported

try:
    import n79
    DEVICE = n79.DEVICE
except Exception:
    DEVICE = None

VERSION = 'symbianbridge 0.1.0'
PORT = 47020
ANNOUNCE_PORT = 47021
TICK = 0.4
ANNOUNCE_EVERY = 12          # ticks between UDP announcements (~5 s)

LOG_PATHS = ['E:\\symbridge_log.txt', 'C:\\Data\\symbridge_log.txt',
             'C:\\symbridge_log.txt']
_logpath = [None]


def is_err(res):
    # e32socket callbacks get (exception_class, value) when a call fails.
    return (type(res) is types.TupleType and len(res) == 2 and
            type(res[0]) in (types.ClassType, types.TypeType))


def log(msg):
    paths = LOG_PATHS
    if _logpath[0] is not None:
        paths = [_logpath[0]]
    for path in paths:
        try:
            fh = open(path, 'a')
            fh.write(msg + '\n')
            fh.close()
            _logpath[0] = path
            return
        except:
            pass


def chunks(data, size=32768):
    out = []
    at = 0
    while at < len(data):
        out.append(data[at:at + size])
        at = at + size
    if not out:
        out.append('')
    return out


class Bridge(object):
    def __init__(self):
        self.lines = []
        self.canvas = None
        self.lock = e32.Ao_lock()
        self.timer = e32.Ao_timer()
        self.exiting = 0
        self.sock = None
        self.conn = None
        self.udp = None
        self.accept_pending = 0
        self.recv_pending = 0
        self.outq = []
        self.sending = 0
        self.parser = proto.Parser()
        self.ticks = 0
        self.rx = 0
        self.tx = 0
        self.announce_on = 1
        self.last_op = u'-'
        self.status = u'starting'
        self.platform = s60v3.S60v3Platform(log=self.log, device=DEVICE)
        self.model = u'Symbian'
        self.handlers = Handlers(self.platform, VERSION)

    # ------------------------------------------------------------------- ui
    def log(self, msg):
        text = u'%s' % msg
        try:
            log(str(msg))
        except:
            pass
        self.lines.append(text)
        while len(self.lines) > 6:
            self.lines.pop(0)

    def setup_ui(self):
        self.canvas = appuifw.Canvas(redraw_callback=self.redraw)
        appuifw.app.body = self.canvas
        appuifw.app.title = u'SymbianBridge'
        appuifw.app.exit_key_handler = self.on_exit
        try:
            self.canvas.bind(key_codes.EKeySelect, self.toggle_announce)
        except:
            pass

    def redraw(self, rect=None):
        c = self.canvas
        if c is None:
            return
        w, h = c.size
        c.clear(0x101820)
        y = 18
        c.text((6, y), u'SymbianBridge ' + VERSION.split(' ')[1], fill=0xFFFFFF)
        y = y + 20
        state = u'client: waiting'
        if self.conn is not None:
            state = u'client: connected'
        c.text((6, y), u'port %d  %s' % (PORT, state), fill=0x8FD3FF)
        y = y + 16
        c.text((6, y), u'announce: %s  rx %d tx %d' %
               (self.announce_on and u'on' or u'off', self.rx, self.tx), fill=0x8FD3FF)
        y = y + 16
        c.text((6, y), u'last: ' + self.last_op, fill=0xC0C0C0)
        y = y + 20
        if self.status:
            c.text((6, y), self.status, fill=0xFFD060)
            y = y + 16
        for line in self.lines:
            if y > h - 10:
                break
            c.text((6, y), line, fill=0xA0A0A0)
            y = y + 14
        c.text((6, h - 8), u'Back = exit   Select = announce', fill=0x606060)

    def toggle_announce(self):
        self.announce_on = 1 - self.announce_on
        self.redraw()

    # -------------------------------------------------------------- sockets
    def raw(self, sock):
        return getattr(sock, '_sock', sock)

    def open_listener(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('0.0.0.0', PORT))
            sock.listen(1)
            self.sock = sock
            self.status = u'listening'
            self.log(u'listening on %d' % PORT)
            return 1
        except Exception, e:
            self.sock = None
            self.status = u'listen failed: %s' % str(e)
            self.log(u'listen failed: %s' % str(e))
            return 0

    def open_announcer(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.udp = sock
            return 1
        except Exception, e:
            self.udp = None
            self.log(u'announcer failed: %s' % str(e))
            return 0

    def arm_accept(self):
        if self.exiting or self.conn is not None or self.sock is None:
            return
        if self.accept_pending:
            return
        self.accept_pending = 1
        try:
            self.raw(self.sock).accept(self.on_accept)
        except Exception, e:
            self.accept_pending = 0
            self.log(u'accept arming failed: %s' % str(e))

    def on_accept(self, res):
        self.accept_pending = 0
        if self.exiting:
            return
        if is_err(res) or res is None or type(res) is not type(()):
            self.status = u'accept failed, retrying'
            return
        try:
            self.conn = res[0]
        except:
            self.conn = None
            return
        self.parser = proto.Parser()
        self.outq = []
        self.sending = 0
        self.status = u'client connected'
        self.log(u'client connected')
        self.redraw()

    def arm_recv(self):
        if self.exiting or self.conn is None or self.recv_pending:
            return
        self.recv_pending = 1
        try:
            self.raw(self.conn).recv(16384, 0, self.on_recv)
        except Exception, e:
            self.recv_pending = 0
            self.log(u'recv arming failed: %s' % str(e))
            self.drop_client()

    def on_recv(self, res):
        self.recv_pending = 0
        if self.exiting:
            return
        if is_err(res) or res is None or res == '':
            self.log(u'client went away')
            self.drop_client()
            return
        self.rx = self.rx + len(res)
        try:
            frames = self.parser.feed(res)
        except Exception, e:
            self.log(u'protocol error: %s' % str(e))
            self.drop_client()
            return
        for frame in frames:
            self.handle_frame(frame)
        self.redraw()

    def drop_client(self):
        conn, self.conn = self.conn, None
        self.outq = []
        self.sending = 0
        self.parser = proto.Parser()
        self.status = u'client disconnected'
        if conn is not None:
            try:
                conn.shutdown(2)
            except:
                pass
            conn = None

    # ------------------------------------------------------------- protocol
    def send_raw(self, data):
        if self.conn is None:
            return
        self.outq.append(data)
        self.pump()

    def send_json(self, ftype, seq, obj):
        self.send_raw(proto.pack(ftype, seq, minijson.dumps(obj)))

    def send_err(self, seq, message):
        self.send_json(proto.TYPE_ERR, seq, {'error': message})

    def pump(self):
        if self.sending or self.conn is None or not self.outq:
            return
        self.sending = 1
        try:
            self.raw(self.conn).send(self.outq[0], 0, self.on_sent)
        except Exception, e:
            self.sending = 0
            self.log(u'send failed: %s' % str(e))
            self.drop_client()

    def on_sent(self, res):
        self.sending = 0
        if self.exiting or self.conn is None or not self.outq:
            return
        sent = 0
        if not is_err(res):
            try:
                sent = int(res)
            except:
                sent = len(self.outq[0])
        if sent > 0:
            self.tx = self.tx + sent
            self.outq[0] = self.outq[0][sent:]
            if not self.outq[0]:
                self.outq.pop(0)
        self.pump()

    def handle_frame(self, frame):
        if frame.ftype == proto.TYPE_DATA:
            try:
                self.handlers.fs_write_chunk(frame.payload)
            except Exception, e:
                self.send_err(frame.seq, str(e))
            return
        if frame.ftype != proto.TYPE_REQ:
            self.send_err(frame.seq, 'unexpected frame type %d' % frame.ftype)
            return
        try:
            msg = minijson.loads(frame.payload)
            op = msg.get('op')
            args = msg.get('args') or {}
        except Exception, e:
            self.send_err(frame.seq, 'bad request: %s' % str(e))
            return
        self.last_op = u'%s' % op
        try:
            result, payload = self.handlers.dispatch(op, args)
        except Unsupported, e:
            self.send_err(frame.seq, str(e))
            return
        except Exception, e:
            self.send_err(frame.seq, 'command failed: %s' % str(e))
            return
        self.send_json(proto.TYPE_RES, frame.seq, result)
        if payload is not None:
            for part in chunks(payload):
                self.send_raw(proto.pack(proto.TYPE_DATA, frame.seq, part))

    # ---------------------------------------------------------------- timer
    def announce(self):
        if self.udp is None or not self.announce_on:
            return
        info = {'magic': 'symbianbridge', 'proto': 1, 'port': PORT,
                'name': 'symbianbridge', 'model': self.model}
        try:
            self.raw(self.udp).sendto(minijson.dumps(info), 0,
                                      ('255.255.255.255', ANNOUNCE_PORT))
        except:
            pass

    def on_tick(self):
        if self.exiting:
            return
        self.ticks = self.ticks + 1
        self.timer.after(TICK, self.on_tick)
        if self.sock is None:
            if self.ticks % 4 == 0:
                self.open_listener()
            return
        if self.conn is None:
            self.arm_accept()
        else:
            self.arm_recv()
        if self.ticks % ANNOUNCE_EVERY == 0:
            self.announce()
        if self.ticks % 6 == 0:
            self.redraw()

    # ----------------------------------------------------------------- exit
    def on_exit(self):
        if self.exiting:
            return
        self.exiting = 1
        self.log(u'exit requested')
        try:
            self.timer.cancel()
        except:
            pass
        if self.conn is not None:
            try:
                self.conn.shutdown(2)
            except:
                pass
            self.conn = None
        appuifw.app.exit_key_handler = None
        self.lock.signal()

    def start(self):
        log('symbianbridge ' + VERSION + ' starting')
        try:
            self.model = u'%s' % (self.platform.info().get('model') or u'Symbian')
        except Exception:
            self.model = u'Symbian'
        self.setup_ui()
        self.redraw()
        self.open_listener()
        self.open_announcer()
        self.timer.after(TICK, self.on_tick)
        self.lock.wait()
        try:
            self.timer.cancel()
        except:
            pass
        try:
            if self.sock is not None:
                self.sock.close()
        except:
            pass
        try:
            if self.udp is not None:
                self.udp.close()
        except:
            pass
        log('symbianbridge exit')
        return self


def main():
    bridge = Bridge()
    bridge.start()
    return bridge


try:
    _SB_NO_MAIN
except NameError:
    _APP = main()
