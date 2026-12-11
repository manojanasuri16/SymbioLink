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
import handlers as handlers_mod
import auth as auth_mod
import tunnel as tunnel_mod
import ui as ui_mod

try:
    import n79
    DEVICE = n79.DEVICE
except Exception:
    DEVICE = None


def pick_device(platform):
    """The device profile for this phone (0.7.0): the 808 profile when the
    model says so, else the N79 reference profile (S60 3rd Edition keypad)."""
    try:
        import n808
        if n808.matches(platform.info().get('model')):
            return n808.DEVICE
    except Exception:
        pass
    return DEVICE

VERSION = 'symbiolink 0.7.4'
PORT = 47020                 # default; Options > Port can change it
PORT_FILE = 'C:\\Data\\symbiolink_port.txt'   # also read by symbiolink_usb.exe
# Self-update (symbiolink_updater.exe, docs/ARCHITECTURE.md): its mark file
# and SID. Global mutex that keeps the app to one process.
UPDATING_FLAG = 'C:\\Data\\symbiolink_updating.txt'
UPDATER_SID = 'e7a3d5f9'
INSTANCE_MUTEX = u'SymbioLink_E7A3D601_app'


def load_port():
    try:
        fh = open(PORT_FILE, 'r')
        try:
            v = int(fh.read().strip())
        finally:
            fh.close()
        if v >= 1024 and v <= 65535 and v != 47021:
            return v
    except Exception:
        pass
    return PORT
ANNOUNCE_PORT = 47021
TICK = 0.4
STREAM_IDLE_S = 0.03         # rgb565z: re-check an unchanged screen after this
ANNOUNCE_EVERY = 12          # ticks between UDP announcements (~5 s)
# Per-frame / per-send trace lines: off unless DEBUG is set here or the file
# C:\Data\symbiolink_debug.txt exists when the app starts.
DEBUG = 0
DEBUG_FLAG = 'C:\\Data\\symbiolink_debug.txt'
BT_FLAG = 'C:\\Data\\symbiolink_bt_on.txt'   # Bluetooth transport on
BOOT_WINDOW_S = 120          # started this soon after boot = started by the startup list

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
        self.platform.device = pick_device(self.platform)
        self.model = u'Symbian'
        self.handlers = Handlers(self.platform, VERSION)
        # Unsolicited event frames (features.py events.subscribe).
        self.handlers.event_push = lambda seq, obj, s=self: s.send_json(proto.TYPE_DATA, seq, obj)
        self.handlers.event_conn = lambda s=self: s.conn
        self.port = load_port()
        self.debug = DEBUG
        try:
            if os.path.exists(DEBUG_FLAG):
                self.debug = 1
        except:
            pass
        self.quit_app = 0
        self.after_tries = 0
        # Pairing / authentication (auth.py) and port forwarding (tunnel.py).
        # self.sess is the active connection's auth state; self.probe holds a
        # second connection that arrived while an authenticated client was
        # connected: it replaces that client only once it authenticates, so
        # an unpaired device on the Wi-Fi cannot kick a working session.
        self.next_gen = 0
        self.sess = None
        self.probe = None
        self.pair_code = None
        self.pair_note_at = 0
        self.auth = auth_mod.Auth(log=self.log, notify=self.on_pair_code)
        self.tunnels = tunnel_mod.Tunnels(self)
        self.bt_sock = None
        self.bt_channel = None
        self.bt_accept_pending = 0
        self.bt_state = ('unverified', 'not started')
        self.handlers.link_caps = self.link_caps
        self.ui = ui_mod.Ui(self)       # 0.7.1 screen: tabs, sheet, touch
        self.buf = None                 # off-screen image (no flicker)

    # ------------------------------------------------------------------- ui
    def dbg(self, msg):
        if self.debug:
            self.log(msg)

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
        # event_callback brings pointer events on runtimes that have them
        # (PyS60 2.x); PyS60 1.4.5 only sends key events through it, which
        # on_event ignores (keys go through bind below).
        # PyS60 2.0 on touch phones reserves the lower third of a canvas for
        # an on-screen arrow pad; our UI is touch-ready, so turn it off.
        try:
            appuifw.app.directional_pad = False
        except Exception:
            pass
        try:
            self.canvas = appuifw.Canvas(redraw_callback=self.redraw,
                                         event_callback=self.on_event)
        except Exception:
            self.canvas = appuifw.Canvas(redraw_callback=self.redraw)
        appuifw.app.body = self.canvas
        appuifw.app.title = u'SymbioLink'
        appuifw.app.exit_key_handler = self.on_back
        # Track foreground: the End (red) key closes the foreground app on the
        # N79, so input.key 'end' must first move us to the background.
        try:
            appuifw.app.focus = self.on_focus
        except:
            pass
        # left/right = tab, up/down = focus, select = activate (on the Status
        # tab the Wi-Fi chip has the focus, so Select still toggles announce)
        for code, name in ((key_codes.EKeyLeftArrow, 'left'),
                           (key_codes.EKeyRightArrow, 'right'),
                           (key_codes.EKeyUpArrow, 'up'),
                           (key_codes.EKeyDownArrow, 'down'),
                           (key_codes.EKeySelect, 'select')):
            try:
                self.canvas.bind(code, lambda n=name, s=self: s.ui_key(n))
            except:
                pass
        self.set_menu()

    def version_text(self):
        return VERSION.split(' ')[1]

    def ui_key(self, name):
        try:
            if self.ui.key(name):
                self.redraw()
        except Exception:
            self.log(u'ui key failed: %s' % trace_text())

    def on_event(self, ev):
        """Canvas event_callback: pointer events only (PyS60 2.x)."""
        try:
            t = ev.get('type')
            kind = None
            if t == getattr(key_codes, 'EButton1Down', -1001):
                kind = 'down'
            elif t == getattr(key_codes, 'EDrag', -1002):
                kind = 'drag'
            elif t == getattr(key_codes, 'EButton1Up', -1003):
                kind = 'up'
            if kind is None or not ev.has_key('pos'):
                return
            x, y = ev['pos']
            if self.ui.pointer(kind, x, y):
                self.redraw()
        except Exception:
            self.log(u'ui touch failed: %s' % trace_text())

    def on_back(self):
        """Back / Exit softkey: leave a page first, else exit."""
        try:
            if self.ui.back():
                self.redraw()
                return
        except Exception:
            pass
        self.on_exit()

    def cancel_pairing(self):
        if self.auth.pairing is not None:
            self.auth.pairing = None
            self.log(u'pairing cancelled on the phone')
        self.on_pair_code(None)

    def forget_one(self, pc_id):
        name = pc_id
        try:
            name = self.auth.keys[pc_id][1].decode('utf-8', 'replace')
        except Exception:
            pass
        try:
            if not appuifw.query(u'Forget %s?' % name, 'query'):
                return
        except Exception:
            pass
        try:
            self.auth.forget(pc_id)
        except Exception, e:
            appuifw.note(u'Forget failed: %s' % str(e), 'error')
            return
        self.log(u'forgot paired PC %s' % name)
        if (self.sess is not None and not self.sess['trusted'] and self.conn is not None
                and self.sess.get('pc_id') == pc_id):
            self.drop_client()
        self.set_menu()
        self.redraw()

    def set_menu(self):
        try:
            on = self.handlers.bootstart_state()['enabled']
        except Exception:
            on = 1
        if on:
            label = u'Start at boot (on)'
        else:
            label = u'Start at boot (off)'
        try:
            appuifw.app.menu = [(u'Start USB relay', lambda: self.start_usb(1)),
                                (u'Toggle announce', self.toggle_announce),
                                (label, ((u'On', self.bootstart_on),
                                         (u'Off', self.bootstart_off))),
                                (u'Wi-Fi network', self.choose_wifi),
                                (u'Port (%d)' % self.port, self.choose_port),
                                (u'Paired PCs (%d)' % len(self.auth.keys),
                                 ((u'Show', self.show_paired),
                                  (u'Forget all', self.forget_paired))),
                                (u'Bluetooth (%s)' % (self.bt_enabled() and u'on' or u'off'),
                                 ((u'On', self.bt_on), (u'Off', self.bt_off)))]
        except:
            pass

    def link_caps(self):
        sess = self.sess or {}
        return {'auth': {'state': 'ok', 'detail': 'pairing (SPAKE2, 6-digit code) + '
                         'HMAC-MD5 challenge; %d paired PCs; this session: %s'
                         % (len(self.auth.keys), sess.get('trusted') and 'USB (trusted)'
                            or 'paired'), 'paired': len(self.auth.keys)},
                'forward': {'state': 'unverified', 'detail': 'chan.open / chan.listen, '
                            'max %d channels, window %d' % (tunnel_mod.MAX_CHANNELS,
                                                            tunnel_mod.WINDOW),
                            'max_channels': tunnel_mod.MAX_CHANNELS},
                'bluetooth': {'state': self.bt_state[0], 'detail': self.bt_state[1],
                              'channel': self.bt_channel}}

    # ------------------------------------------------------------ pairing
    def on_pair_code(self, text):
        """auth.py: a PC asked to pair (text = the code) or it ended (None)."""
        self.pair_code = text
        if text is None:
            self.status = u'pairing ended'
            self.redraw()
            return
        self.status = u'pairing code %s' % text
        try:
            e32.reset_inactivity()
        except:
            pass
        self.pair_note(text)
        self.redraw()

    def pair_note(self, text):
        # A global note is visible even while SymbioLink is in the background
        # and does not block (appuifw.note would run a nested scheduler inside
        # a socket callback).
        self.pair_note_at = time.time()
        try:
            import globalui
            globalui.global_note(u'SymbioLink pairing code: %s' % text, 'info')
        except Exception, e:
            self.log(u'pairing note failed: %s' % str(e))

    def show_paired(self):
        pcs = self.auth.paired()
        if not pcs:
            appuifw.note(u'No paired PCs', 'info')
            return
        names = []
        for pc_id, name in pcs:
            names.append(u'%s (%s)' % (name.decode('utf-8', 'replace'), pc_id[:6]))
        appuifw.selection_list(names)

    def forget_paired(self):
        if not self.auth.keys:
            appuifw.note(u'No paired PCs', 'info')
            return
        if not appuifw.query(u'Forget all %d paired PCs?' % len(self.auth.keys), 'query'):
            return
        try:
            n = self.auth.forget(None)
        except Exception, e:
            appuifw.note(u'Forget failed: %s' % str(e), 'error')
            return
        self.log(u'forgot %d paired PCs' % n)
        # the connected PC (unless USB-trusted) must pair again too
        if self.sess is not None and not self.sess['trusted'] and self.conn is not None:
            self.drop_client()
        appuifw.note(u'Paired PCs forgotten', 'conf')
        self.set_menu()
        self.redraw()

    def auth_op(self, sess, seq, op, args, reply):
        """Auth gate shared by the active connection and the probe. Returns 1
        when the frame was handled here (hello, auth ops, refusal)."""
        if op == 'hello':
            try:
                fields = self.auth.hello_fields(sess, args)
            except auth_mod.AuthError, e:
                reply(proto.TYPE_ERR, seq, {'error': str(e)})
                return 1
            if sess['authed']:
                result = self.handlers.hello(args)[0]
            else:
                result = {'ok': True, 'proto': 1, 'server': VERSION,
                          'device': {'model': self.model}}
            result['hello'] = auth_mod.HELLO_VERSION
            result['auth'] = fields
            reply(proto.TYPE_RES, seq, result)
            return 1
        if op in auth_mod.Auth.OPS:
            if op in ('pair.list', 'pair.forget') and not sess['authed']:
                reply(proto.TYPE_ERR, seq, {'error': self.auth.denied_text(sess)})
                return 1
            try:
                result = self.auth.handle(sess, op, args)
            except auth_mod.AuthError, e:
                reply(proto.TYPE_ERR, seq, {'error': str(e)})
                return 1
            except Exception, e:
                self.log(u'auth %s failed: %s' % (op, trace_text()))
                reply(proto.TYPE_ERR, seq, {'error': '%s failed: %s' % (op, str(e))})
                return 1
            if result is not None:
                reply(proto.TYPE_RES, seq, result)
            if op == 'pair.confirm' or op == 'pair.forget':
                self.set_menu()
            return 1
        if not sess['authed']:
            reply(proto.TYPE_ERR, seq, {'error': self.auth.denied_text(sess)})
            return 1
        return 0

    def choose_wifi(self):
        """Pick the Wi-Fi access point SymbioLink uses from now on."""
        try:
            apid = handlers_mod.pick_access_point()
        except Exception, e:
            appuifw.note(u'Wi-Fi list failed: %s' % str(e), 'error')
            return
        if apid is None:
            return
        try:
            # Only save it: switching the default access point while our
            # sockets (and symbiolinkd's connection) are open killed the app
            # on an N82 (0.6.0). The next start applies it before any socket.
            handlers_mod.save_ap(apid)
            self.ap_id = apid
            self.status = u'Wi-Fi saved, restart SymbioLink'
            self.log(u'access point set to %s from the menu (used after a restart)' % apid)
            appuifw.note(u'Wi-Fi network saved. Exit and start SymbioLink '
                         u'again to use it.', 'conf')
        except Exception, e:
            appuifw.note(u'Wi-Fi change failed: %s' % str(e), 'error')
        self.redraw()

    def choose_port(self):
        """Optional: another TCP port (default 47020). Saved to PORT_FILE,
        used from the next start; the USB relay reads the same file."""
        v = appuifw.query(u'Port (1024-65535, 47020 = default)', 'number', self.port)
        if v is None:
            return
        v = int(v)
        if v < 1024 or v > 65535 or v == ANNOUNCE_PORT:
            appuifw.note(u'Use 1024-65535, not %d' % ANNOUNCE_PORT, 'error')
            return
        try:
            if v == PORT:
                if os.path.exists(PORT_FILE):
                    os.remove(PORT_FILE)
            else:
                fh = open(PORT_FILE, 'w')
                fh.write('%d\n' % v)
                fh.close()
        except Exception, e:
            appuifw.note(u'Saving the port failed: %s' % str(e), 'error')
            return
        self.log(u'port set to %d, used after a restart' % v)
        appuifw.note(u'Port %d saved. Restart SymbioLink to use it.' % v, 'conf')
        self.status = u'port %d after restart' % v
        self.redraw()

    def bootstart_on(self):
        self.set_bootstart(1)

    def bootstart_off(self):
        self.set_bootstart(0)

    def redraw(self, rect=None):
        c = self.canvas
        if c is None:
            return
        w, h = c.size
        # Draw off-screen and blit (no flicker); straight on the canvas if
        # the image cannot be made.
        target = c
        try:
            import graphics
            if self.buf is None or self.buf.size != (w, h):
                self.buf = graphics.Image.new((w, h))
            target = self.buf
        except Exception:
            self.buf = None
            target = c
        try:
            self.ui.draw(target, w, h)
        except Exception:
            self.log(u'redraw failed: %s' % trace_text())
            if target is not c:
                return
        if target is not c:
            try:
                c.blit(target)
            except Exception:
                self.buf = None

    def stop_usb(self):
        """Kill a relay left over from an earlier run or install. A stale
        one holds the single-instance mutex, so every new relay exited with
        'already running' while the old one no longer served the cable."""
        try:
            for name, sid, prio, exit_type, is_self in self.platform.procs():
                if (sid == handlers_mod.RELAY_SID and
                        exit_type == handlers_mod.EXIT_PENDING):
                    self.platform.kill_proc(name)
                    self.log(u'stale usb relay killed: %s' % name)
        except Exception, e:
            self.log(u'usb relay cleanup failed: %s' % str(e))

    def start_usb(self, restart=0):
        # symbiolink_usb.exe relays the USB CDC-ACM port to this listener on
        # 127.0.0.1; it is single-instance, so starting it again is harmless.
        # The relay gets the per-install token on its command line and sends
        # it (link.relay) as the first frame of every session, which is how
        # the server knows a connection came over the cable (0.6.0 relays;
        # older ones ignore it and their sessions need pairing like Wi-Fi).
        # restart=1 (app start, menu) replaces any running relay first.
        try:
            if restart:
                self.stop_usb()
                e32.ao_sleep(1)
            e32.start_exe(u'symbiolink_usb.exe', unicode(self.auth.relay_token or ''))
            self.platform.usb_state = ('ok', 'relay started (symbiolink_usb.exe, '
                                       'log E:\\symbiolink_usb_log.txt)')
            self.log(u'usb relay started')
        except Exception, e:
            self.platform.usb_state = ('error', 'start_exe symbiolink_usb.exe: %s' % str(e))
            self.log(u'usb relay failed: %s' % str(e))

    def set_bootstart(self, enable):
        try:
            res = self.handlers.sys_bootstart({'enable': enable})[0]
            self.status = u'start at boot: %s' % (res['enabled'] and u'on' or u'off')
            self.log(self.status)
            try:
                appuifw.note(self.status, 'conf')
            except:
                pass
        except Exception, e:
            self.log(u'boot setting failed: %s' % str(e))
            try:
                appuifw.note(u'Start at boot: failed', 'error')
            except:
                pass
        self.set_menu()
        self.redraw()

    def run_after_reply(self):
        # Make sure the reply really left (queue empty) before acting; give
        # up waiting after ~5 s.
        if (self.outq or self.sending) and self.after_tries < 10:
            self.after_tries = self.after_tries + 1
            self.after_timer.after(0.5, self.run_after_reply)
            return
        self.after_tries = 0
        job, self.handlers.after_reply = self.handlers.after_reply, None
        if job is None:
            return
        self.log(u'running deferred job (self install)')
        try:
            res = job()
        except Exception, e:
            self.log(u'deferred job failed: %s' % str(e))
            self.start_usb()
            return
        if type(res) is types.DictType and res.get('exit'):
            # symbiolink_updater.exe waits for us (and the relay) to exit,
            # installs the new SIS and starts the app again.
            # 0.5.1 on an N82: the app was still running 30 s later and the
            # updater had to kill it. Exit for real: close everything, ask
            # appuifw to exit, and as the last step kill our own process.
            self.exit_t0 = time.time()
            self.log(u'self update: updater started, exiting for update')
            self.quit_app = 1
            self.on_exit()
            return
        if type(res) is types.DictType:
            self.log(u'self update: %s' % res.get('error'))
            rc = res.get('code')
        else:
            rc = res
        # Still alive: the installer did not replace us (an error).
        self.log(u'deferred job returned %s (%s)' %
                 (rc, handlers_mod.error_text(rc)))
        self.start_usb()

    def toggle_announce(self):
        self.announce_on = 1 - self.announce_on
        self.redraw()

    # -------------------------------------------------------------- sockets
    def raw(self, sock):
        return getattr(sock, '_sock', sock)

    def open_listener(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # rebind quickly after symbiolinkd hands the port over
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except Exception:
                pass
            sock.bind(('0.0.0.0', self.port))
            sock.listen(1)
            self.sock = sock
            self.status = u'listening'
            self.log(u'listening on %d' % self.port)
            return 1
        except Exception, e:
            self.sock = None
            self.status = u'listen failed: %s' % str(e)
            self.log(u'listen failed: %s' % str(e))
            return 0

    # ----------------------------------------------------------- bluetooth
    # Optional third transport: an RFCOMM server advertised as "SymbioLink".
    # Off by default (Options > Bluetooth > On writes BT_FLAG) so a phone with
    # Bluetooth off never gets asked about it. Same SL/1 bytes, same pairing.
    def bt_enabled(self):
        try:
            return os.path.exists(BT_FLAG)
        except:
            return 0

    def bt_on(self):
        try:
            fh = open(BT_FLAG, 'w')
            fh.write('on\n')
            fh.close()
        except Exception, e:
            appuifw.note(u'Saving failed: %s' % str(e), 'error')
            return
        self.open_bt()
        if self.bt_sock is not None:
            appuifw.note(u'Bluetooth on, channel %s' % self.bt_channel, 'conf')
        else:
            appuifw.note(u'Bluetooth failed: %s' % self.bt_state[1], 'error')
        self.set_menu()

    def bt_off(self):
        try:
            if os.path.exists(BT_FLAG):
                os.remove(BT_FLAG)
        except:
            pass
        appuifw.note(u'Bluetooth off after a restart of SymbioLink', 'info')
        self.set_menu()

    def open_bt(self):
        if self.bt_sock is not None or not self.bt_enabled():
            if not self.bt_enabled():
                self.bt_state = ('unsupported', 'off (Options > Bluetooth > On)')
            return
        try:
            sock = socket.socket(socket.AF_BT, socket.SOCK_STREAM)
            ch = socket.bt_rfcomm_get_available_server_channel(sock)
            sock.bind(('', ch))
            sock.listen(1)
            socket.bt_advertise_service(u'SymbioLink', sock, True, socket.RFCOMM)
            self.bt_sock = sock
            self.bt_channel = ch
            self.bt_state = ('ok', 'RFCOMM channel %d, service SymbioLink' % ch)
            self.log(u'bluetooth: RFCOMM channel %d' % ch)
            try:
                self.platform.bt_state = self.bt_state
            except:
                pass
        except Exception, e:
            self.bt_sock = None
            self.bt_state = ('unsupported', 'RFCOMM server failed: %s' % str(e))
            self.log(u'bluetooth failed: %s' % str(e))

    def arm_bt_accept(self):
        if self.exiting or self.bt_sock is None or self.bt_accept_pending:
            return
        self.bt_accept_pending = 1
        try:
            self.raw(self.bt_sock).accept(lambda res, s=self: s.on_accept(res, 'bt'))
        except Exception, e:
            self.bt_accept_pending = 0
            self.log(u'bt accept arming failed: %s' % str(e))
            self.bt_sock = None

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

    def new_gen(self):
        # One counter for the active connection and the probe, so a callback
        # can always tell which connection it belongs to.
        self.next_gen = self.next_gen + 1
        return self.next_gen

    def on_accept(self, res, via='tcp'):
        if via == 'bt':
            self.bt_accept_pending = 0
        else:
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
        if self.conn is not None and self.sess is not None and self.sess['authed']:
            # Keep the authenticated client until the newcomer authenticates
            # (a reconnecting PC or the USB relay does so at once).
            self.drop_probe()
            self.probe = {'conn': conn, 'gen': self.new_gen(), 'parser': proto.Parser(),
                          'outq': [], 'sending': 0, 'recv_pending': 0,
                          'sess': self.auth.session(via),
                          'deadline': time.time() + 20}
            self.log(u'second client (%s) on probation' % via)
            self.arm_probe_recv()
            return
        if self.conn is not None:
            self.log(u'new client replaces the old one')
            self.drop_client()
        self.gen = self.new_gen()
        self.recv_pending = 0
        self.conn = conn
        self.sess = self.auth.session(via)
        self.parser = proto.Parser()
        self.saw_first_chunk = 0
        self.outq = []
        self.sending = 0
        self.send_ticks = 0
        self.status = u'client connected (%s)' % via
        self.log(u'client connected (%s)' % via)
        self.redraw()

    # ---------------------------------------------------------- probation
    def drop_probe(self):
        p, self.probe = self.probe, None
        if p is None:
            return
        self.auth.end_session(p['sess'])
        try:
            p['conn'].shutdown(2)
        except:
            pass

    def arm_probe_recv(self):
        p = self.probe
        if p is None or p['recv_pending'] or self.exiting:
            return
        p['recv_pending'] = 1
        try:
            self.raw(p['conn']).recv(4096, 0,
                                     lambda res, g=p['gen'], s=self: s.on_recv(res, g))
        except Exception, e:
            self.log(u'probe recv failed: %s' % str(e))
            self.drop_probe()

    def probe_reply(self, ftype, seq, obj):
        p = self.probe
        if p is None:
            return
        p['outq'].append(proto.pack(ftype, seq, minijson.dumps(obj)))
        self.probe_pump()

    def probe_pump(self):
        p = self.probe
        if p is None or p['sending'] or not p['outq']:
            return
        p['sending'] = 1
        try:
            res = self.raw(p['conn']).send(p['outq'][0], 0,
                                           lambda r, g=p['gen'], s=self: s.on_sent(r, g))
        except Exception, e:
            self.log(u'probe send failed: %s' % str(e))
            self.drop_probe()
            return
        if res is not None:
            p['sending'] = 0
            self.probe_sent((res,))

    def probe_sent(self, res):
        p = self.probe
        p['sending'] = 0
        if type(res) is types.TupleType and len(res) == 1:
            res = res[0]
        if is_err(res):
            self.drop_probe()
            return
        try:
            sent = int(res)
        except:
            sent = 0
        if sent <= 0:
            sent = len(p['outq'][0])
        p['outq'][0] = p['outq'][0][sent:]
        if not p['outq'][0]:
            p['outq'].pop(0)
        self.probe_pump()

    def probe_recv(self, res):
        p = self.probe
        p['recv_pending'] = 0
        if is_err(res) or res is None or res == '':
            self.drop_probe()
            return
        self.auth.pool.stir(len(res))
        try:
            frames = p['parser'].feed(res)
        except Exception, e:
            self.log(u'probe protocol error: %s' % str(e))
            self.drop_probe()
            return
        promoted = 0
        for frame in frames:
            if promoted:
                self.handle_frame_safe(frame)
                continue
            sess = p['sess']
            sess['frames'] = sess['frames'] + 1
            if frame.ftype != proto.TYPE_REQ:
                self.probe_reply(proto.TYPE_ERR, frame.seq,
                                 {'error': self.auth.denied_text(sess)})
                continue
            try:
                msg = minijson.loads(frame.payload)
                op = msg.get('op')
                args = msg.get('args') or {}
            except Exception, e:
                self.probe_reply(proto.TYPE_ERR, frame.seq, {'error': 'bad request'})
                continue
            if sess['authed'] or not self.auth_op(sess, frame.seq, op, args,
                                                  self.probe_reply):
                self.probe_reply(proto.TYPE_ERR, frame.seq,
                                 {'error': 'another PC is connected; authenticate first'})
            if self.probe is None:
                return
            if sess['authed'] and self.probe is p:
                self.promote_probe()
                promoted = 1
        if not promoted and self.probe is p:
            self.arm_probe_recv()
        self.redraw()

    def promote_probe(self):
        p, self.probe = self.probe, None
        self.log(u'authenticated client (%s) replaces the old one' % p['sess']['via'])
        self.drop_client()
        self.gen = p['gen']
        self.conn = p['conn']
        self.sess = p['sess']
        self.parser = p['parser']
        self.outq = p['outq']
        self.sending = p['sending']
        self.recv_pending = p['recv_pending']
        self.saw_first_chunk = 1
        self.send_ticks = 0
        self.status = u'client connected (%s)' % self.sess['via']
        self.pump()
        self.arm_recv()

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
        if self.probe is not None and gen == self.probe['gen']:
            try:
                self.probe_recv(res)
            except:
                self.log(u'probe crashed: %s' % trace_text())
                self.drop_probe()
            return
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
        self.auth.pool.stir(len(res))
        if not self.saw_first_chunk:
            self.saw_first_chunk = 1
            self.dbg(u'rx[%d] %s' % (len(res), proto.hexdump(res, 16)))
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
                self.dbg(u'frame type=%d seq=%d len=%d' % (frame.ftype, frame.seq, len(frame.payload)))
            self.handle_frame_safe(frame)
        self.redraw()

    def handle_frame_safe(self, frame):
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

    def drop_client(self):
        self.stream_stop()
        try:
            self.tunnels.reset()
        except:
            self.log(u'tunnel reset failed: %s' % trace_text())
        if self.sess is not None:
            self.auth.end_session(self.sess)
            self.sess = None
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
            self.dbg(u'pump: before send %d' % len(block))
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
            self.dbg(u'pump: send returned %s' % repr(res))
        if res is not None:
            self.sending = 0
            self.on_sent((res,))

    def on_sent(self, res, gen=None):
        if self.probe is not None and gen == self.probe['gen']:
            try:
                self.probe_sent(res)
            except:
                self.drop_probe()
            return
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
            self.dbg(u'sent %d of %d' % (sent, len(self.outq[0])))
        if sent <= 0:
            sent = len(self.outq[0])
        self.tx = self.tx + sent
        self.outq[0] = self.outq[0][sent:]
        if not self.outq[0]:
            self.outq.pop(0)
        self.pump()
        self.stream_kick()
        if len(self.outq) <= tunnel_mod.LINK_BUSY:
            self.tunnels.kick()

    def handle_frame(self, frame):
        sess = self.sess
        if sess is None:
            sess = self.sess = self.auth.session('tcp')
        sess['frames'] = sess['frames'] + 1
        if frame.ftype == proto.TYPE_CHAN or frame.ftype == proto.TYPE_ACK:
            if sess['authed']:
                self.tunnels.on_frame(frame)
            return
        if frame.ftype != proto.TYPE_REQ and not sess['authed']:
            self.send_err(frame.seq, self.auth.denied_text(sess))
            return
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
        if self.auth_op(sess, frame.seq, op, args, self.send_json):
            self.last_op = u'%s' % op
            self.ui.note_op(op, {})
            return
        self.last_op = u'%s' % op
        self.ui.note_op(op, args)
        if op in tunnel_mod.Tunnels.OPS:
            self.tunnels.request(frame.seq, op, args)
            return
        if op == 'events.subscribe':
            args['_seq'] = frame.seq
        if op == 'screen.stream.stop':
            frames = 0
            if self.stream is not None:
                frames = self.stream['frames']
            self.stream_stop()
            self.send_json(proto.TYPE_RES, frame.seq, {'ok': True, 'frames': frames})
            return
        if op == 'screen.stream.key':
            # rgb565z: the client lost its framebuffer (or wants a fresh one):
            # the next pushed frame is a keyframe.
            if self.stream is not None:
                self.stream['key'] = 1
            self.send_json(proto.TYPE_RES, frame.seq,
                           {'ok': True, 'streaming': self.stream is not None})
            return
        if self.stream is not None and op == 'screen.stream':
            self.send_err(frame.seq, 'a stream is already running')
            return
        if self.stream is None:
            self.dbg(u'dispatch %s' % op)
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
            self.dbg(u'dispatch %s done, encoding reply' % op)
        self.send_json(proto.TYPE_RES, frame.seq, result)
        if op == 'screen.stream':
            self.stream = {'seq': frame.seq, 'quality': result['quality'],
                           'interval': result['interval_ms'] / 1000.0,
                           'max': result['max_frames'], 'frames': 0,
                           'format': result.get('format', 'jpeg'), 'key': 1}
            self.log(u'stream start %s q=%d' % (self.stream['format'], result['quality']))
            self.stream_kick()
            return
        if payload is not None:
            for part in chunks(payload):
                self.send_raw(proto.pack(proto.TYPE_DATA, frame.seq, part))
        if self.handlers.after_reply is not None:
            # e.g. pkg.install of SymbioLink itself: give the reply time to
            # leave (Wi-Fi or the USB relay) before the installer kills us.
            self.after_timer = e32.Ao_timer()
            self.after_tries = 0
            self.after_timer.after(1.0, self.run_after_reply)
        elif op in ('pkg.install', 'pkg.uninstall'):
            # The installer may have stopped the relay (killed exes, file in
            # use): start it again. It is single-instance, so this is harmless.
            self.log(u'%s: %s' % (op, result.get('result', result.get('ok'))))
            self.start_usb()

    # --------------------------------------------------------------- stream
    # One frame in flight at a time: the next capture is only scheduled once
    # the send queue is empty, so a slow link lowers the frame rate instead of
    # piling frames up in memory. Every stream frame is one DATA frame holding
    # a complete JPEG, carrying the seq of the screen.stream request.
    # Format rgb565z (native capture_delta) sends only the changed bands as
    # zlib'd RGB565, one or more DATA frames per screen update and nothing
    # while the screen is unchanged (polled every STREAM_IDLE_S).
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
            if st['format'] == 'rgb565z':
                pieces = self.handlers.encode_delta(st['key'])
                st['key'] = 0
                q = st['quality']
            else:
                data, w, h, q = self.handlers.encode_frame(st['quality'])
                pieces = [data]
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
        if not pieces:
            # rgb565z and nothing changed: look again shortly, send nothing.
            # After ~0.3 s of a still screen poll less often (CPU, battery).
            st['idle'] = st.get('idle', 0) + 1
            st['idle_run'] = st.get('idle_run', 0) + 1
            self.stream_armed = 1
            delay = st['interval']
            idle = STREAM_IDLE_S
            if st['idle_run'] > 10:
                idle = STREAM_IDLE_S * 4
            if delay < idle:
                delay = idle
            self.stream_timer.after(delay, self.stream_push)
            return
        st['idle_run'] = 0
        st['t_enc'] = st.get('t_enc', 0.0) + (t1 - t0)
        st['t_cap'] = st.get('t_cap', 0.0) + getattr(self.handlers.platform, 'last_capture_s', 0.0)
        st['sent_at'] = t1
        st['quality'] = q
        st['frames'] = st['frames'] + 1
        for data in pieces:
            st['bytes'] = st.get('bytes', 0) + len(data)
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
            self.log(u'stream stop (%s) after %d frames (%d idle polls); per frame ms: capture %d, capture+encode %d, send %d; avg %d bytes' % (
                st.get('format', 'jpeg'), st['frames'], st.get('idle', 0),
                int(st.get('t_cap', 0) * 1000 / n),
                int(st.get('t_enc', 0) * 1000 / n), int(st.get('t_send', 0) * 1000 / n),
                st.get('bytes', 0) / n))
            try:
                self.handlers.stream_stopped()
            except:
                pass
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
        info = {'magic': 'symbiolink', 'proto': 1, 'port': self.port,
                'name': 'symbiolink', 'model': self.model,
                'id': self.auth.phone_id, 'auth': 1}
        if self.bt_channel is not None:
            info['bt'] = self.bt_channel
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
        self.arm_bt_accept()
        if self.probe is not None and time.time() > self.probe['deadline']:
            self.log(u'probe did not authenticate, dropped')
            self.drop_probe()
        p = self.auth.pairing
        if p is not None and time.time() > p['expires']:
            self.auth.pairing = None
            self.on_pair_code(None)
        elif self.pair_code and time.time() - self.pair_note_at > 20:
            self.pair_note(self.pair_code)
        if self.conn is not None:
            self.last_client_t = time.time()
        if time.time() - getattr(self, 'last_client_t', 0) < 60:
            # Keep the display on while a PC is connected and for 60 s after:
            # symdb connects once per command, and a key pressed while the
            # screen is off only wakes it and is lost.
            try:
                e32.reset_inactivity()
            except:
                pass
        if self.conn is not None:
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
            self.ui.sample()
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
        for t in ('stream_timer', 'after_timer'):
            try:
                getattr(self, t).cancel()
            except:
                pass
        if self.conn is not None:
            try:
                self.conn.shutdown(2)
            except:
                pass
            if self.quit_app:
                try:
                    self.conn.close()
                except:
                    pass
            self.conn = None
        appuifw.app.exit_key_handler = None
        # Graceful exit request; it takes effect when the script returns
        # (PyS60 1.4.5 has no immediate exit call). Without it a user Exit
        # left the process alive on the 808 for minutes, so symbiolinkd
        # did not take the port back.
        try:
            appuifw.app.set_exit()
        except:
            pass
        self.lock.signal()

    def exit_for_update(self):
        """Last step of a self-update handover: the process must be gone so
        symbiolink_updater.exe can replace it. set_exit() alone was not
        enough on the N82 (0.5.1: still running after 30 s), so the app
        kills its own process (RProcess::Kill via _symbiolink.pyd)."""
        t0 = getattr(self, 'exit_t0', None) or time.time()
        log('exiting for update: %.1f s after handover, set_exit + self kill'
            % (time.time() - t0))
        try:
            appuifw.app.set_exit()
        except:
            pass
        # kill_proc refuses the own process (it returned -21 unnoticed up to
        # 0.6.0); kill_self is RProcess().Kill on ourselves.
        try:
            log('exiting for update: killing own process')
            self.platform.kill_self()
        except Exception, e:
            log('exiting for update: self kill failed (%s), returning' % str(e))

    def at_boot(self):
        try:
            up = self.platform.uptime_s()
        except Exception:
            return 0
        return up >= 0 and up < BOOT_WINDOW_S

    def boot_disabled(self):
        """True when started by the startup list while boot start is off."""
        try:
            if self.handlers.bootstart_state()['enabled']:
                return 0
        except Exception:
            return 0
        up = self.platform.uptime_s()
        return up >= 0 and up < BOOT_WINDOW_S

    def only_instance(self):
        """False when this process must not serve: a self-update is running
        (symbiolink_updater.exe and its mark), or another SymbioLink app
        process already runs (0.6.0 had two after a self-update: the
        installer's --runinstall start plus the updater's)."""
        try:
            if (os.path.exists(UPDATING_FLAG) and
                    self.platform.proc_running(UPDATER_SID)):
                log('a self-update is running (symbiolink_updater.exe): exiting')
                return 0
        except Exception, e:
            log('self-update check failed: %s' % str(e))
        try:
            rc = self.platform.claim_instance(INSTANCE_MUTEX)
        except Exception, e:
            log('single-instance check failed: %s' % str(e))
            return 1
        if rc != 0:
            log('another SymbioLink app is already running (%s): exiting' % rc)
            return 0
        return 1

    def start(self):
        log('symbiolink ' + VERSION + ' starting')
        if self.boot_disabled():
            log('started at boot but boot start is off (%s): exiting'
                % handlers_mod.BOOT_OFF_FLAG)
            return self
        if not self.only_instance():
            try:
                appuifw.app.set_exit()
            except:
                pass
            return self
        self.platform.start_daemon()
        try:
            self.model = u'%s' % (self.platform.info().get('model') or u'Symbian')
        except Exception:
            self.model = u'Symbian'
        self.setup_ui()
        self.redraw()
        try:
            self.ap_id = handlers_mod.ensure_access_point(not self.at_boot())
            log('access point: %s' % self.ap_id)
        except Exception, e:
            log('access point setup failed: %s' % str(e))
        self.open_listener()
        self.open_announcer()
        self.start_usb(1)
        self.open_bt()
        self.timer.after(TICK, self.on_tick)
        self.lock.wait()
        if self.quit_app:
            log('exiting for update: main loop left %.1f s after handover'
                % (time.time() - (getattr(self, 'exit_t0', None) or time.time())))
        try:
            self.timer.cancel()
        except:
            pass
        if not self.quit_app:
            # A socket with an accept still armed may block close(); on a
            # self-update the process is killed below instead.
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
        if self.quit_app:
            self.exit_for_update()
        return self


def main():
    bridge = Bridge()
    bridge.start()
    return bridge


try:
    _SB_NO_MAIN
except NameError:
    _APP = main()
