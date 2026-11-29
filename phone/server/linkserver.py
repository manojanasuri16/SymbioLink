# SymbioLink device server (PyS60 1.4.5, Python 2.2).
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
import time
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

VERSION = 'symbiolink 0.4.4'
PORT = 47020
ANNOUNCE_PORT = 47021
TICK = 0.4
ANNOUNCE_EVERY = 12          # ticks between UDP announcements (~5 s)

LOG_PATHS = ['E:\\symbiolink_log.txt', 'C:\\Data\\symbiolink_log.txt',
             'C:\\symbiolink_log.txt']
_logpath = [None]


def trace_text():
    try:
        import traceback
        return ''.join(traceback.format_exception(*sys.exc_info()))
    except:
        return 'unknown error'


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
        self.saw_first_chunk = 0
        self.send_ticks = 0
        self.stream = None           # dict(seq, quality, interval, max, frames)
        self.stream_timer = e32.Ao_timer()
        self.stream_armed = 0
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
        # Wrap: the screen is 240 px wide, a long diagnostic would be clipped.
        while len(text) > 36:
            self.lines.append(text[:36])
            text = text[36:]
        self.lines.append(text)
        while len(self.lines) > 12:
            self.lines.pop(0)

    def on_focus(self, fg):
        try:
            self.handlers.foreground = fg and 1 or 0
        except:
            pass

    def setup_ui(self):
        self.canvas = appuifw.Canvas(redraw_callback=self.redraw)
        appuifw.app.body = self.canvas
        appuifw.app.title = u'SymbioLink'
        appuifw.app.exit_key_handler = self.on_exit
        # Track foreground: the End (red) key closes the foreground app on the
        # N79, so input.key 'end' must first move us to the background.
        try:
            appuifw.app.focus = self.on_focus
        except:
            pass
        try:
            self.canvas.bind(key_codes.EKeySelect, self.toggle_announce)
        except:
            pass
        try:
            appuifw.app.menu = [(u'Start USB relay', self.start_usb),
                                (u'Toggle announce', self.toggle_announce)]
        except:
            pass

    def redraw(self, rect=None):
        c = self.canvas
        if c is None:
            return
        w, h = c.size
        c.clear(0x101820)
        y = 18
        c.text((6, y), u'SymbioLink ' + VERSION.split(' ')[1], fill=0xFFFFFF)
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
        y = y + 16
        # CRC self-test: 4f11dbf1 is what the PC computes for the same bytes,
        # so these two halves must print exactly that.
        _hi, _lo = proto.crc32_pair('{"op":"hello"}')
        c.text((6, y), u'crc selftest %04x%04x' % (_hi, _lo), fill=0x808080)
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

    def start_usb(self):
        # symbiolink_usb.exe relays the USB CDC-ACM port to this listener on
        # 127.0.0.1; it is single-instance, so starting it again is harmless.
        try:
            e32.start_exe(u'symbiolink_usb.exe', u'')
            self.platform.usb_state = ('ok', 'relay started (symbiolink_usb.exe, '
                                       'log E:\\symbiolink_usb_log.txt)')
            self.log(u'usb relay started')
        except Exception, e:
            self.platform.usb_state = ('error', 'start_exe symbiolink_usb.exe: %s' % str(e))
            self.log(u'usb relay failed: %s' % str(e))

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
        # Accept stays armed while a client is connected: a new client (USB
        # relay or Wi-Fi) replaces a stale one instead of being locked out.
        if self.exiting or self.sock is None:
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
            conn = res[0]
        except:
            conn = None
        # An error tuple's first element is an exception class, not a socket.
        if conn is None or not hasattr(conn, 'recv'):
            self.status = u'accept failed, retrying'
            return
        if self.conn is not None:
            self.log(u'new client replaces the old one')
            self.drop_client()
        self.gen = getattr(self, 'gen', 0) + 1
        self.recv_pending = 0
        self.conn = conn
        self.parser = proto.Parser()
        self.saw_first_chunk = 0
        self.outq = []
        self.sending = 0
        self.send_ticks = 0
        self.status = u'client connected'
        self.log(u'client connected')
        self.redraw()

    def arm_recv(self):
        if self.exiting or self.conn is None or self.recv_pending:
            return
        self.recv_pending = 1
        try:
            gen = getattr(self, 'gen', 0)
            self.raw(self.conn).recv(16384, 0,
                                     lambda res, g=gen, s=self: s.on_recv(res, g))
        except Exception, e:
            self.recv_pending = 0
            self.log(u'recv arming failed: %s' % str(e))
            self.drop_client()

    def on_recv(self, res, gen=None):
        if gen is not None and gen != getattr(self, 'gen', 0):
            return              # callback from a replaced connection
        self.recv_pending = 0
        if self.exiting:
            return
        if is_err(res) or res is None or res == '':
            self.log(u'client went away')
            self.drop_client()
            return
        self.rx = self.rx + len(res)
        if not self.saw_first_chunk:
            self.saw_first_chunk = 1
            self.log(u'rx[%d] %s' % (len(res), proto.hexdump(res, 16)))
        try:
            frames = self.parser.feed(res)
        except Exception, e:
            self.log(u'protocol error: %s' % str(e))
            self.drop_client()
            return
        # Re-arm at once: waiting for the 0.4 s tick capped uploads and added
        # input lag.
        self.arm_recv()
        for frame in frames:
            if self.stream is None:
                self.log(u'frame type=%d seq=%d len=%d' % (frame.ftype, frame.seq, len(frame.payload)))
            # Exceptions escaping a socket callback vanish silently in PyS60,
            # so catch and log everything here.
            try:
                self.handle_frame(frame)
            except:
                self.log(u'handle_frame crashed: %s' % trace_text())
                try:
                    self.send_err(frame.seq, 'server crashed, see phone log')
                except:
                    pass
        self.redraw()

    def drop_client(self):
        self.stream_stop()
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
        block = self.outq[0]
        self.sending = 1
        self.send_ticks = 0
        if self.stream is None:
            self.log(u'pump: before send %d' % len(block))
        try:
            gen = getattr(self, 'gen', 0)
            res = self.raw(self.conn).send(block, 0,
                                           lambda r, g=gen, s=self: s.on_sent(r, g))
        except Exception, e:
            self.sending = 0
            self.log(u'send raised: %s' % str(e))
            self.drop_client()
            return
        # With a callback PyS60 returns None and calls on_sent from the active
        # scheduler; anything else came back synchronously and no callback will
        # follow, so hand it to the same handler or the queue would stall.
        if self.stream is None:
            self.log(u'pump: send returned %s' % repr(res))
        if res is not None:
            self.sending = 0
            self.on_sent((res,))

    def on_sent(self, res, gen=None):
        if gen is not None and gen != getattr(self, 'gen', 0):
            return              # callback from a replaced connection
        self.sending = 0
        if self.exiting or self.conn is None or not self.outq:
            return
        # PyS60 wraps every callback value in a 1-tuple, and a failed call
        # arrives as ((exception_class, value),).
        if type(res) is types.TupleType and len(res) == 1:
            res = res[0]
        if is_err(res):
            self.log(u'send error: %s' % (res,))
            self.drop_client()
            return
        sent = 0
        try:
            sent = int(res)
        except:
            sent = 0
        if self.stream is None:
            self.log(u'sent %d of %d' % (sent, len(self.outq[0])))
        if sent <= 0:
            sent = len(self.outq[0])
        self.tx = self.tx + sent
        self.outq[0] = self.outq[0][sent:]
        if not self.outq[0]:
            self.outq.pop(0)
        self.pump()
        self.stream_kick()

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
        if op == 'screen.stream.stop':
            frames = 0
            if self.stream is not None:
                frames = self.stream['frames']
            self.stream_stop()
            self.send_json(proto.TYPE_RES, frame.seq, {'ok': True, 'frames': frames})
            return
        if self.stream is not None and op == 'screen.stream':
            self.send_err(frame.seq, 'a stream is already running')
            return
        if self.stream is None:
            self.log(u'dispatch %s' % op)
        try:
            result, payload = self.handlers.dispatch(op, args)
        except Unsupported, e:
            self.send_err(frame.seq, str(e))
            return
        except Exception, e:
            self.log(u'command %s failed: %s' % (op, trace_text()))
            self.send_err(frame.seq, 'command failed: %s' % str(e))
            return
        if self.stream is None:
            self.log(u'dispatch %s done, encoding reply' % op)
        self.send_json(proto.TYPE_RES, frame.seq, result)
        if op == 'screen.stream':
            self.stream = {'seq': frame.seq, 'quality': result['quality'],
                           'interval': result['interval_ms'] / 1000.0,
                           'max': result['max_frames'], 'frames': 0}
            self.log(u'stream start q=%d' % result['quality'])
            self.stream_kick()
            return
        if payload is not None:
            for part in chunks(payload):
                self.send_raw(proto.pack(proto.TYPE_DATA, frame.seq, part))

    # --------------------------------------------------------------- stream
    # One frame in flight at a time: the next capture is only scheduled once
    # the send queue is empty, so a slow link lowers the frame rate instead of
    # piling frames up in memory. Every stream frame is one DATA frame holding
    # a complete JPEG, carrying the seq of the screen.stream request.
    def stream_kick(self):
        st = self.stream
        if (st is not None and st.has_key('sent_at') and not self.sending
                and not self.outq):
            st['t_send'] = st.get('t_send', 0.0) + (time.clock() - st['sent_at'])
            del st['sent_at']
        if (self.stream is None or self.stream_armed or self.conn is None or
                self.sending or self.outq):
            return
        self.stream_armed = 1
        delay = self.stream['interval']
        if delay < 0.01:
            delay = 0.01
        self.stream_timer.after(delay, self.stream_push)

    def stream_push(self):
        self.stream_armed = 0
        st = self.stream
        if st is None or self.conn is None or self.exiting:
            return
        t0 = time.clock()
        try:
            data, w, h, q = self.handlers.encode_frame(st['quality'])
        except Exception, e:
            # A capture can collide with another one ("Image object busy"
            # when a request runs during the encode): skip this frame and
            # retry; give up only after many failures in a row.
            st['fails'] = st.get('fails', 0) + 1
            if st['fails'] <= 25:
                self.log(u'frame failed (%d): %s, retrying' % (st['fails'], str(e)))
                self.stream_armed = 1
                self.stream_timer.after(0.2, self.stream_push)
                return
            self.stream_stop()
            self.send_err(st['seq'], 'stream stopped: %s' % str(e))
            return
        st['fails'] = 0
        if self.stream is not st or self.conn is None:
            # The encode (Image.save) runs a nested scheduler: a stop or a
            # disconnect can arrive meanwhile. Drop this frame so nothing is
            # sent after the stop reply.
            return
        t1 = time.clock()
        st['t_enc'] = st.get('t_enc', 0.0) + (t1 - t0)
        st['t_cap'] = st.get('t_cap', 0.0) + getattr(self.handlers.platform, 'last_capture_s', 0.0)
        st['bytes'] = st.get('bytes', 0) + len(data)
        st['sent_at'] = t1
        st['quality'] = q
        st['frames'] = st['frames'] + 1
        self.send_raw(proto.pack(proto.TYPE_DATA, st['seq'], data))
        if st['max'] and st['frames'] >= st['max']:
            self.stream_stop()
            self.send_json(proto.TYPE_RES, st['seq'],
                           {'ok': True, 'end': True, 'frames': st['frames']})
            return
        self.stream_kick()

    def stream_stop(self):
        if self.stream is not None:
            st = self.stream
            n = st['frames'] or 1
            self.log(u'stream stop after %d frames; per frame ms: capture %d, capture+encode %d, send %d; avg %d bytes' % (
                st['frames'], int(st.get('t_cap', 0) * 1000 / n),
                int(st.get('t_enc', 0) * 1000 / n), int(st.get('t_send', 0) * 1000 / n),
                st.get('bytes', 0) / n))
        self.stream = None
        if self.stream_armed:
            self.stream_armed = 0
            try:
                self.stream_timer.cancel()
            except:
                pass

    # ---------------------------------------------------------------- timer
    def announce(self):
        if self.udp is None or not self.announce_on:
            return
        info = {'magic': 'symbiolink', 'proto': 1, 'port': PORT,
                'name': 'symbiolink', 'model': self.model}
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
        if self.ticks % 25 == 0:
            log('tick %d, conn=%s, sending=%d, outq=%d' %
                (self.ticks, self.conn is not None, self.sending, len(self.outq)))
        if self.sock is None:
            if self.ticks % 4 == 0:
                self.open_listener()
            return
        self.arm_accept()
        if self.conn is not None:
            # Keep the display on while a PC is connected: a key pressed while
            # the screen is off only wakes it and is lost.
            try:
                e32.reset_inactivity()
            except:
                pass
            # A write that never completes would otherwise hang the client for
            # ever with nothing in the log.
            if self.sending:
                self.send_ticks = self.send_ticks + 1
                if self.send_ticks > 8:
                    self.log(u'write stuck, dropping client')
                    self.drop_client()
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
        self.stream_stop()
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
        log('symbiolink ' + VERSION + ' starting')
        try:
            self.model = u'%s' % (self.platform.info().get('model') or u'Symbian')
        except Exception:
            self.model = u'Symbian'
        self.setup_ui()
        self.redraw()
        self.open_listener()
        self.open_announcer()
        self.start_usb()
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
        log('symbiolink exit')
        return self


def main():
    bridge = Bridge()
    bridge.start()
    return bridge


try:
    _SB_NO_MAIN
except NameError:
    _APP = main()
