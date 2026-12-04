# Port forwarding over the SL/1 connection (symdb forward / reverse), phone
# side. Python 2.2, main thread, callback sockets only (see linkserver.py).
#
#   CHAN frame (type 4): seq = channel id, payload = bytes for that channel;
#                        an empty payload closes the channel (either side).
#   ACK frame  (type 5): seq = channel id, payload = ASCII decimal count of
#                        bytes the receiver has written to its local socket.
#   Each side keeps at most WINDOW unacknowledged bytes in flight per channel,
#   so neither the phone nor the PC buffers more than that per channel.
#
#   chan.open   {"id": n, "host": h, "port": p}  phone connects (forward)
#   chan.listen {"port": p}   phone listens on 127.0.0.1:p (reverse); every
#               accepted connection is announced as a RES on the listen's
#               seq: {"ok": true, "event": "accept", "id": n, "port": p}
#   chan.unlisten {"port": p}, chan.close {"id": n}, chan.list {}
#
# Channel ids: 1..0x7fff are chosen by the PC (forward), 0x8000.. by the
# phone (reverse). Sockets are never close()d (that would stop the shared
# socket server and Wi-Fi): shutdown(2) and drop, as for the client.

import e32
import socket
import time
import types

import proto

WINDOW = 65536
RECV_SIZE = 8192
ACK_EVERY = 16384
MAX_CHANNELS = 4             # ~16 socket server message slots in all
MAX_LISTENERS = 2
REVERSE_BASE = 0x8000
REVERSE_LAST = 0xFFFF
ZOMBIE_SECONDS = 0.5
LINK_BUSY = 8                # blocks queued to the PC: stop reading channels


def is_err(res):
    return (type(res) is types.TupleType and len(res) == 2 and
            type(res[0]) in (types.ClassType, types.TypeType))


def raw(sock):
    return getattr(sock, '_sock', sock)


class TunnelError(Exception):
    pass


class Tunnels(object):
    """bridge must offer send_raw(bytes), send_json(ftype, seq, obj),
    send_err(seq, text), outq (list), and log(text)."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.chans = {}
        self.listeners = {}
        self.next_rev = REVERSE_BASE
        self.gen = 0
        self.opened = 0
        self.zombies = []        # closed sockets kept a few seconds so their last bytes drain
        self.zombie_timer = e32.Ao_timer()
        self.reap_armed = 0

    def log(self, msg):
        try:
            self.bridge.log(msg)
        except Exception:
            pass

    def _gen(self):
        self.gen = self.gen + 1
        return self.gen

    # ---------------------------------------------------------- requests
    OPS = ('chan.open', 'chan.listen', 'chan.unlisten', 'chan.close', 'chan.list')

    def request(self, seq, op, args):
        try:
            if op == 'chan.open':
                return self.op_open(seq, args)
            if op == 'chan.listen':
                return self.op_listen(seq, args)
            if op == 'chan.unlisten':
                port = int(args.get('port', 0))
                lis = self.listeners.get(port)
                if lis is not None:
                    lis['active'] = 0
                self.bridge.send_json(proto.TYPE_RES, seq, {'ok': True, 'port': port})
                return
            if op == 'chan.close':
                ch = self.chans.get(int(args.get('id', 0)))
                if ch is not None:
                    self.close(ch, 0)
                self.bridge.send_json(proto.TYPE_RES, seq, {'ok': True})
                return
            if op == 'chan.list':
                out = []
                for cid in self.chans.keys():
                    ch = self.chans[cid]
                    out.append({'id': cid, 'state': ch['state'], 'rx': ch['rx'],
                                'tx': ch['tx'], 'target': ch['target']})
                ports = []
                for port in self.listeners.keys():
                    if self.listeners[port]['active']:
                        ports.append(port)
                self.bridge.send_json(proto.TYPE_RES, seq,
                                      {'ok': True, 'channels': out, 'listening': ports,
                                       'max_channels': MAX_CHANNELS, 'window': WINDOW})
                return
            raise TunnelError('unknown op %r' % op)
        except TunnelError, e:
            self.bridge.send_err(seq, str(e))
        except Exception, e:
            self.log(u'tunnel %s failed: %s' % (op, str(e)))
            self.bridge.send_err(seq, '%s failed: %s' % (op, str(e)))

    def _check_room(self):
        if len(self.chans) >= MAX_CHANNELS:
            raise TunnelError('too many channels (%d at a time on the phone)'
                              % MAX_CHANNELS)

    def _new_chan(self, cid, sock, target, state):
        ch = {'id': cid, 'sock': sock, 'gen': self._gen(), 'state': state,
              'wq': [], 'sending': 0, 'recv_pending': 0, 'unacked': 0,
              'to_ack': 0, 'rx': 0, 'tx': 0, 'target': target}
        self.chans[cid] = ch
        self.opened = self.opened + 1
        return ch

    def op_open(self, seq, args):
        cid = int(args.get('id', 0))
        if cid < 1 or cid >= REVERSE_BASE:
            raise TunnelError('channel id must be 1..%d' % (REVERSE_BASE - 1))
        if self.chans.has_key(cid):
            raise TunnelError('channel %d is already open' % cid)
        self._check_room()
        host = str(args.get('host') or '127.0.0.1')
        port = int(args.get('port', 0))
        if port < 1 or port > 65535:
            raise TunnelError('bad port %d' % port)
        if host == 'localhost':
            host = '127.0.0.1'
        try:
            addr = socket.gethostbyname(host)
        except Exception, e:
            raise TunnelError('cannot resolve %s: %s' % (host, str(e)))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ch = self._new_chan(cid, raw(sock), '%s:%d' % (host, port), 'connecting')
        ch['wrapper'] = sock
        ch['open_seq'] = seq
        gen = ch['gen']
        try:
            raw(sock).connect((addr, port),
                              lambda res, c=cid, g=gen, s=self: s.on_connect(res, c, g))
        except Exception, e:
            del self.chans[cid]
            raise TunnelError('connect %s:%d: %s' % (host, port, str(e)))

    def on_connect(self, res, cid, gen):
        ch = self._live(cid, gen)
        if ch is None:
            return
        seq = ch.get('open_seq')
        if is_err(res):
            del self.chans[cid]
            self.bridge.send_err(seq, 'connect %s failed: %s' % (ch['target'], str(res[1])))
            return
        ch['state'] = 'open'
        self.bridge.send_json(proto.TYPE_RES, seq, {'ok': True, 'id': cid,
                                                    'target': ch['target']})
        self.log(u'chan %d open -> %s' % (cid, ch['target']))
        self.arm_recv(ch)
        self.pump(ch)

    def op_listen(self, seq, args):
        port = int(args.get('port', 0))
        if port < 1024 or port > 65535:
            raise TunnelError('phone port must be 1024..65535')
        lis = self.listeners.get(port)
        if lis is None:
            if len(self.listeners) >= MAX_LISTENERS:
                raise TunnelError('at most %d reverse ports' % MAX_LISTENERS)
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                # loopback only: phone apps can reach it, the Wi-Fi cannot
                sock.bind(('127.0.0.1', port))
                sock.listen(2)
            except Exception, e:
                raise TunnelError('listen on 127.0.0.1:%d failed: %s' % (port, str(e)))
            lis = {'port': port, 'sock': sock, 'pending': 0, 'gen': self._gen()}
            self.listeners[port] = lis
            self.log(u'reverse: listening on 127.0.0.1:%d' % port)
        lis['seq'] = seq
        lis['active'] = 1
        self.bridge.send_json(proto.TYPE_RES, seq, {'ok': True, 'port': port,
                                                    'max_channels': MAX_CHANNELS,
                                                    'window': WINDOW})
        self.arm_accept(lis)

    def arm_accept(self, lis):
        if lis['pending']:
            return
        lis['pending'] = 1
        try:
            raw(lis['sock']).accept(
                lambda res, p=lis['port'], s=self: s.on_accept(res, p))
        except Exception, e:
            lis['pending'] = 0
            self.log(u'reverse accept arming failed: %s' % str(e))

    def on_accept(self, res, port):
        lis = self.listeners.get(port)
        if lis is None:
            return
        lis['pending'] = 0
        try:
            self._on_accept(res, lis)
        except Exception, e:
            self.log(u'reverse accept failed: %s' % str(e))
        self.arm_accept(lis)

    def _on_accept(self, res, lis):
        if is_err(res) or type(res) is not types.TupleType:
            return
        conn = res[0]
        if not hasattr(conn, 'recv'):
            return
        if not lis['active'] or self.bridge.conn is None or len(self.chans) >= MAX_CHANNELS:
            # no PC behind it, or no room: refuse this connection
            try:
                conn.shutdown(2)
            except Exception:
                pass
            return
        cid = self._alloc_rev()
        ch = self._new_chan(cid, conn, 'reverse:%d' % lis['port'], 'open')
        self.bridge.send_json(proto.TYPE_RES, lis['seq'],
                              {'ok': True, 'event': 'accept', 'id': cid,
                               'port': lis['port']})
        self.arm_recv(ch)

    def _alloc_rev(self):
        for i in range(REVERSE_LAST - REVERSE_BASE + 1):
            cid = self.next_rev
            self.next_rev = self.next_rev + 1
            if self.next_rev > REVERSE_LAST:
                self.next_rev = REVERSE_BASE
            if not self.chans.has_key(cid):
                return cid
        raise TunnelError('no free channel id')

    # ------------------------------------------------------------ frames
    def on_frame(self, frame):
        ch = self.chans.get(frame.seq)
        if ch is None:
            return               # closed already; a late frame is harmless
        if frame.ftype == proto.TYPE_ACK:
            try:
                n = int(frame.payload)
            except ValueError:
                n = 0
            ch['unacked'] = ch['unacked'] - n
            if ch['unacked'] < 0:
                ch['unacked'] = 0
            self.arm_recv(ch)
            return
        if not frame.payload:
            # The PC closed it. Bytes still queued for the phone's socket
            # must be written first (a reply sent as several frames followed
            # by the close lost its tail when this closed at once).
            if ch['wq'] or ch['sending']:
                ch['pc_closed'] = 1
            else:
                self.close(ch, 0)
            return
        ch['wq'].append(frame.payload)
        self.pump(ch)

    def _live(self, cid, gen):
        ch = self.chans.get(cid)
        if ch is None or ch['gen'] != gen:
            return None
        return ch

    # ------------------------------------------------------- phone -> PC
    def arm_recv(self, ch):
        if (ch['recv_pending'] or ch['state'] != 'open' or
                ch['unacked'] >= WINDOW or self.bridge.conn is None or
                len(self.bridge.outq) > LINK_BUSY):
            return
        ch['recv_pending'] = 1
        cid = ch['id']
        gen = ch['gen']
        try:
            raw(ch['sock']).recv(RECV_SIZE, 0,
                                 lambda res, c=cid, g=gen, s=self: s.on_recv(res, c, g))
        except Exception, e:
            ch['recv_pending'] = 0
            self.log(u'chan %d recv failed: %s' % (cid, str(e)))
            self.close(ch, 1)

    def on_recv(self, res, cid, gen):
        ch = self._live(cid, gen)
        if ch is None:
            return
        ch['recv_pending'] = 0
        if is_err(res) or res is None or res == '':
            self.close(ch, 1)    # the phone app closed it: tell the PC
            return
        ch['unacked'] = ch['unacked'] + len(res)
        ch['tx'] = ch['tx'] + len(res)
        self.bridge.send_raw(proto.pack(proto.TYPE_CHAN, cid, res))
        self.arm_recv(ch)

    def kick(self):
        """The link drained: resume channels paused for the PC link."""
        for ch in self.chans.values():
            self.arm_recv(ch)

    # ------------------------------------------------------- PC -> phone
    def pump(self, ch):
        if ch['sending'] or not ch['wq'] or ch['state'] != 'open':
            return
        ch['sending'] = 1
        cid = ch['id']
        gen = ch['gen']
        if len(ch['wq']) > 1:
            # one send for everything queued: back-to-back async sends on the
            # same socket lost the later chunks (a reply's body after its headers)
            ch['wq'] = [''.join(ch['wq'])]
        try:
            res = raw(ch['sock']).send(ch['wq'][0], 0,
                                       lambda r, c=cid, g=gen, s=self: s.on_sent(r, c, g))
        except Exception, e:
            ch['sending'] = 0
            self.log(u'chan %d send failed: %s' % (cid, str(e)))
            self.close(ch, 1)
            return
        if res is not None:
            ch['sending'] = 0
            self._sent(ch, res)

    def on_sent(self, res, cid, gen):
        ch = self._live(cid, gen)
        if ch is None:
            return
        ch['sending'] = 0
        self._sent(ch, res)

    def _sent(self, ch, res):
        if type(res) is types.TupleType and len(res) == 1:
            res = res[0]
        if is_err(res):
            self.close(ch, 1)
            return
        try:
            n = int(res)
        except Exception:
            n = 0
        if n <= 0:
            n = len(ch['wq'][0])
        ch['wq'][0] = ch['wq'][0][n:]
        if not ch['wq'][0]:
            ch['wq'].pop(0)
        ch['rx'] = ch['rx'] + n
        ch['to_ack'] = ch['to_ack'] + n
        if ch['to_ack'] >= ACK_EVERY or not ch['wq']:
            self.bridge.send_raw(proto.pack(proto.TYPE_ACK, ch['id'], str(ch['to_ack'])))
            ch['to_ack'] = 0
        if not ch['wq'] and ch.get('pc_closed'):
            self.close(ch, 0)    # everything written: now honour the PC's close
            return
        self.pump(ch)

    # ------------------------------------------------------------- close
    def close(self, ch, notify):
        cid = ch['id']
        if self.chans.get(cid) is ch:
            del self.chans[cid]
        ch['state'] = 'closed'
        ch['gen'] = -1
        if notify and self.bridge.conn is not None:
            self.bridge.send_raw(proto.pack(proto.TYPE_CHAN, cid, ''))
        # No shutdown(): on Symbian shutdown(2) (the only option PyS60 has) is
        # an immediate abort that dropped the bytes still on their way to the
        # local peer (a reply's body after its headers). Releasing the socket
        # closes it gracefully, after the queued data.
        # Kept alive for a moment, then shut down from a timer (never inside
        # their own callback): the data still on its way is delivered first.
        self.zombies.append((time.time(), ch['sock'], ch.get('wrapper')))
        if not self.reap_armed:
            self.reap_armed = 1
            self.zombie_timer.after(ZOMBIE_SECONDS, self.reap)
        ch['sock'] = None
        ch['wrapper'] = None
        self.log(u'chan %d closed (%s, rx %d tx %d)' % (cid, ch['target'], ch['rx'], ch['tx']))

    def reap(self):
        # Free the socket server slots (there are only ~16): a closed socket
        # is shut down once it has been kept ZOMBIE_SECONDS, long enough for
        # the bytes on their way to be delivered, so the abort loses none.
        self.reap_armed = 0
        now = time.time()
        keep = []
        for entry in self.zombies:
            if now - entry[0] >= ZOMBIE_SECONDS:
                try:
                    entry[1].shutdown(2)
                except Exception:
                    pass
            else:
                keep.append(entry)
        self.zombies = keep
        if keep:
            self.reap_armed = 1
            self.zombie_timer.after(ZOMBIE_SECONDS, self.reap)

    def reset(self):
        """The PC went away: close every channel, stop answering reverse ports
        (the listening sockets stay bound for the next client)."""
        for ch in self.chans.values():
            self.close(ch, 0)
        for lis in self.listeners.values():
            lis['active'] = 0
