# The SymbioLink phone screen (0.7.1): tabs Status / Activity / Settings, a
# Paired PCs page and a pairing sheet. Pure drawing + input logic over a
# canvas-like object (PyS60 Canvas or graphics.Image), so it runs in the PC
# tests with a fake canvas.
#
# Sizes come from the canvas: u = min(w, h) / 240, so 240x320 keypad phones
# and 360x640 / 640x360 touch phones get the same layout, scaled; landscape
# puts the status light beside the cards.
#
# Input: keys everywhere (left/right = tab, up/down = focus, select =
# activate, Back = leave a page). Touch arrives only on runtimes whose Canvas
# delivers pointer events (PyS60 2.x: key_codes.EButton1Down/EDrag/
# EButton1Up with ev['pos']); PyS60 1.4.5 has none, so there the Options
# menu and the keys stay the way in. Python 2.2 syntax.

import time

BG = 0x000000
CARD = 0x12141A
LINE = 0x20232C
FG = 0xF2F4F8
SUB = 0x8C93A3
ACC = 0x3DDC84
ONACC = 0x03170B
AMBER = 0xF0B429
RED = 0xFF6B6B
OFF = 0x2B2F3A
GREY = 0x5A6070
FOCUS = 0x7C83FF

TABS = (u'Status', u'Activity', u'Settings')
VIA = {'tcp': u'Wi-Fi', 'usb': u'USB', 'bt': u'Bluetooth'}
BARS = 20
MAX_ACTIVITY = 20
DETAIL_KEYS = ('path', 'key', 'uid', 'name', 'text', 'format')


def scale(color, k):
    r = (color >> 16) & 255
    g = (color >> 8) & 255
    b = color & 255
    return (int(r * k) << 16) | (int(g * k) << 8) | int(b * k)


def fmt_bytes(n):
    if n < 1024:
        return u'%d B' % n
    if n < 1048576:
        return u'%d KB' % (n / 1024)
    return u'%.1f MB' % (n / 1048576.0)


def op_detail(op, args):
    """A short text for an Activity row."""
    try:
        if args.has_key('x') and args.has_key('y'):
            return u'%s, %s' % (args['x'], args['y'])
        if args.has_key('x1'):
            return u'%s,%s to %s,%s' % (args.get('x1'), args.get('y1'),
                                        args.get('x2'), args.get('y2'))
        for k in DETAIL_KEYS:
            if args.has_key(k):
                v = args[k]
                if k == 'text':
                    return u'%d characters' % len(v)
                return u'%s' % v
    except Exception:
        pass
    return u''


class Painter(object):
    """Thin wrapper: font sizes in pixels, guarded optional calls."""

    def __init__(self, c):
        self.c = c

    def font(self, size):
        return (u'normal', int(size))

    def text(self, x, y, s, color, size):
        """y is the top of the text line (the canvas wants the baseline)."""
        s = u'%s' % s
        base = int(y + size * 0.8)
        try:
            self.c.text((int(x), base), s, fill=color, font=self.font(size))
        except Exception:
            self.c.text((int(x), base), s, fill=color)

    def width(self, s, size):
        try:
            box = self.c.measure_text(u'%s' % s, font=self.font(size))[0]
            return box[2] - box[0]
        except Exception:
            return int(len(s) * size * 0.55)

    def fit(self, s, size, maxw):
        s = u'%s' % s
        if self.width(s, size) <= maxw:
            return s
        while len(s) > 1 and self.width(s + u'..', size) > maxw:
            s = s[:-1]
        return s + u'..'

    def rect(self, x1, y1, x2, y2, fill=None, outline=None, width=1):
        box = (int(x1), int(y1), int(x2), int(y2))
        if fill is not None:
            self.c.rectangle(box, outline=outline or fill, fill=fill)
        elif outline is not None:
            try:
                self.c.rectangle(box, outline=outline, width=int(width))
            except Exception:
                self.c.rectangle(box, outline=outline)

    def circle(self, cx, cy, r, color):
        self.c.ellipse((int(cx - r), int(cy - r), int(cx + r), int(cy + r)),
                       outline=color, fill=color)

    def line(self, pts, color, width):
        flat = []
        for x, y in pts:
            flat.append((int(x), int(y)))
        try:
            self.c.line(flat, outline=color, width=int(width))
        except Exception:
            self.c.line(flat, outline=color)


class Ui(object):
    def __init__(self, app):
        self.app = app
        self.tab = 0
        self.page = None              # 'paired' or None
        self.focus = {0: 1, 2: 0, 'paired': 0, 'sheet': 0}   # Status: Wi-Fi chip
        self.scroll = {}
        self.max_scroll = {}
        self.hits = []                # (x1, y1, x2, y2, action)
        self.order = []               # [(action, (x1, y1, x2, y2))] focusable
        self.area = (0, 0)            # content top, bottom
        self.traffic = []
        self.last_rx = 0
        self.last_tx = 0
        self.activity = []            # (time, op, detail)
        self.drag = None
        self.u = 1.0

    # ------------------------------------------------------------ state
    def view(self):
        if self.app.pair_code:
            return 'sheet'
        if self.page:
            return self.page
        return self.tab

    def note_op(self, op, args):
        try:
            detail = op_detail(op, args or {})
        except Exception:
            detail = u''
        self.activity.insert(0, (time.strftime('%H:%M:%S'), u'%s' % op, detail))
        del self.activity[MAX_ACTIVITY:]

    def sample(self):
        rx, tx = self.app.rx, self.app.tx
        d = (rx - self.last_rx) + (tx - self.last_tx)
        if d < 0:
            d = 0
        self.last_rx, self.last_tx = rx, tx
        self.traffic.append(d)
        del self.traffic[:-BARS]

    def client(self):
        """(name, via text, trusted) of the connected PC, or None."""
        app = self.app
        if app.conn is None:
            return None
        sess = app.sess or {}
        name = None
        pc_id = sess.get('pc_id')
        try:
            if pc_id and app.auth.keys.has_key(pc_id):
                name = app.auth.keys[pc_id][1]
        except Exception:
            name = None
        if name:
            try:
                name = name.decode('utf-8', 'replace')
            except Exception:
                pass
        else:
            name = u'PC'
        return name, VIA.get(sess.get('via'), u'Wi-Fi'), sess.get('trusted')

    # ------------------------------------------------------------ input
    def key(self, name):
        """left/right/up/down/select. Returns 1 when the screen changed."""
        v = self.view()
        if name == 'left' or name == 'right':
            if v == 'sheet':
                return 0
            if self.page:
                if name == 'left':
                    self.page = None
                    return 1
                return 0
            step = 1
            if name == 'left':
                step = -1
            self.tab = (self.tab + step) % len(TABS)
            return 1
        if name == 'up' or name == 'down':
            n = len(self.order)
            if n == 0:
                # nothing focusable (Activity): scroll
                step = int(30 * self.u)
                if name == 'up':
                    step = -step
                self.set_scroll(v, self.scroll.get(v, 0) + step)
                return 1
            i = self.focus.get(v, 0)
            if name == 'up':
                i = max(0, i - 1)
            else:
                i = min(n - 1, i + 1)
            self.focus[v] = i
            self.reveal(v, self.order[i][1])
            return 1
        if name == 'select':
            i = self.focus.get(v, 0)
            if 0 <= i < len(self.order):
                self.activate(self.order[i][0])
                return 1
        return 0

    def back(self):
        """Back softkey: leave a page. 0 = nothing to leave (exit the app)."""
        if self.page and not self.app.pair_code:
            self.page = None
            return 1
        return 0

    def set_scroll(self, v, s):
        s = min(max(0, s), self.max_scroll.get(v, 0))
        self.scroll[v] = s

    def reveal(self, v, box):
        top, bottom = self.area
        s = self.scroll.get(v, 0)
        if box[3] > bottom:
            self.set_scroll(v, s + box[3] - bottom + int(6 * self.u))
        elif box[1] < top:
            self.set_scroll(v, s - (top - box[1]) - int(6 * self.u))

    def pointer(self, kind, x, y):
        """kind 'down', 'drag' or 'up' (screen pixels). 1 = redraw."""
        v = self.view()
        if kind == 'down':
            self.drag = [x, y, self.scroll.get(v, 0), 0]
            return 0
        if self.drag is None:
            return 0
        if kind == 'drag':
            dy = y - self.drag[1]
            if self.drag[3] or abs(dy) > 10 * self.u:
                self.drag[3] = 1
                self.set_scroll(v, self.drag[2] - dy)
                return 1
            return 0
        moved = self.drag[3]
        self.drag = None
        if moved:
            return 1
        hits = self.hits[:]
        hits.reverse()               # the last drawn (sheet) wins
        for x1, y1, x2, y2, action in hits:
            if x1 <= x <= x2 and y1 <= y <= y2:
                self.activate(action)
                return 1
        return 0

    def activate(self, action):
        app = self.app
        v = self.view()
        for i in range(len(self.order)):
            if self.order[i][0] == action:
                self.focus[v] = i
        if action[:4] == 'tab:':
            self.tab = int(action[4:])
            self.page = None
        elif action == 'chip:usb' or action == 'set:usb':
            app.start_usb(1)
        elif action == 'chip:wifi' or action == 'set:announce':
            app.toggle_announce()
        elif action == 'chip:bt' or action == 'set:bt':
            if app.bt_enabled():
                app.bt_off()
            else:
                app.bt_on()
        elif action == 'set:wifi':
            app.choose_wifi()
        elif action == 'set:port':
            app.choose_port()
        elif action == 'set:boot':
            app.set_bootstart(not self.boot_on())
        elif action == 'set:paired':
            self.page = 'paired'
        elif action == 'back':
            self.page = None
        elif action == 'pcs:all':
            app.forget_paired()
        elif action[:3] == 'pc:':
            app.forget_one(action[3:])
        elif action == 'pair:cancel':
            app.cancel_pairing()

    def boot_on(self):
        try:
            return self.app.handlers.bootstart_state()['enabled']
        except Exception:
            return 1

    # ------------------------------------------------------------ drawing
    def draw(self, c, w, h):
        p = Painter(c)
        u = min(w, h) / 240.0
        self.u = u
        self.hits = []
        self.order = []
        head = int(28 * u)
        tabs = int(36 * u)
        top, bottom = head, h - tabs
        self.area = (top, bottom)
        c.clear(BG)
        v = self.view()
        content = v
        if v == 'sheet':
            content = self.page or self.tab
        s = self.scroll.get(content, 0)
        if content == 0:
            end = self.draw_status(p, w, top - s, u, top, bottom)
        elif content == 1:
            end = self.draw_activity(p, w, top - s, u)
        elif content == 2:
            end = self.draw_settings(p, w, top - s, u)
        else:
            end = self.draw_paired(p, w, top - s, u)
        self.max_scroll[content] = max(0, end + s - bottom)
        # header and tab bar over the scrolled content
        p.rect(0, 0, w, head, fill=BG)
        self.draw_header(p, w, head, u)
        p.rect(0, bottom, w, h, fill=BG)
        self.draw_tabs(p, w, bottom, h, u)
        if v == 'sheet':
            self.order = []
            self.draw_sheet(p, w, h, u)
        if self.order:
            i = min(self.focus.get(v, 0), len(self.order) - 1)
            self.focus[v] = i
            box = self.order[i][1]
            if v == 'sheet' or (box[3] > top and box[1] < bottom):
                p.rect(box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2,
                       outline=FOCUS, width=max(2, int(2 * u)))

    def hit(self, box, action, focusable=1):
        self.hits.append((box[0], box[1], box[2], box[3], action))
        if focusable:
            self.order.append((action, box))

    def draw_header(self, p, w, head, u):
        pad = int(8 * u)
        app = self.app
        if self.page == 'paired' and not app.pair_code:
            p.text(pad, int(6 * u), u'<  Paired PCs', FG, int(15 * u))
            self.hit((0, 0, int(w * 0.6), head), 'back', 0)
        else:
            p.text(pad, int(6 * u), u'SymbioLink', FG, int(15 * u))
            x = pad + p.width(u'SymbioLink', int(15 * u)) + int(6 * u)
            p.text(x, int(9 * u), app.version_text(), SUB, int(11 * u))
        if app.sock is not None:
            label, color = u'Running', ACC
        else:
            label, color = u'Starting', AMBER
        tw = p.width(label, int(11 * u))
        p.text(w - pad - tw, int(9 * u), label, color, int(11 * u))
        p.circle(w - pad - tw - int(7 * u), int(15 * u), int(3 * u), color)
        p.rect(0, head - 1, w, head - 1, fill=LINE)

    def draw_tabs(self, p, w, y, h, u):
        p.rect(0, y, w, y, fill=LINE)
        cw = w / float(len(TABS))
        for i in range(len(TABS)):
            x1 = int(i * cw)
            x2 = int((i + 1) * cw)
            on = (i == self.tab and not self.page)
            color = SUB
            if on:
                color = ACC
                p.rect(x1 + int(cw * 0.25), y + 1, x2 - int(cw * 0.25), y + int(3 * u), fill=ACC)
            size = int(12 * u)
            tw = p.width(TABS[i], size)
            p.text(x1 + (x2 - x1 - tw) / 2, y + (h - y - size) / 2, TABS[i], color, size)
            self.hit((x1, y, x2, h), 'tab:%d' % i, 0)

    # -------------------------------------------------------------- status
    def state(self):
        app = self.app
        if app.pair_code:
            name = u'a PC'
            try:
                name = app.auth.pairing['name'].decode('utf-8', 'replace')
            except Exception:
                pass
            return u'Pairing', AMBER, u'with %s' % name
        cl = self.client()
        if cl is not None:
            return u'Connected', ACC, u'%s over %s' % (cl[0], cl[1])
        return u'Waiting', GREY, u'for a PC on port %d' % app.port

    def draw_status(self, p, w, y, u, top, bottom):
        pad = int(8 * u)
        land = w > (bottom - top) * 1.3
        # short portrait screens (240x320): smaller light, no status line
        compact = not land and (bottom - top) < 300 * u
        label, color, sub = self.state()
        if land:
            lx1, lx2 = 0, int(w * 0.4)
            ix1, ix2 = lx2, w
            r = int(min((lx2 - lx1) * 0.3, (bottom - top) * 0.25))
            cy = y + (bottom - top) / 2 - int(24 * u)
        else:
            lx1, lx2 = 0, w
            ix1, ix2 = 0, w
            r = int(min(w * 0.2, (bottom - top) * 0.1))
            if compact:
                r = int((bottom - top) * 0.08)
            cy = y + pad + int(r * 1.3)
        cx = (lx1 + lx2) / 2
        p.circle(cx, cy, int(r * 1.3), scale(color, 0.22))
        p.circle(cx, cy, r, color)
        if color == ACC:
            k = r / 30.0
            p.line([(cx - 13 * k, cy + 1 * k), (cx - 4 * k, cy + 10 * k),
                    (cx + 14 * k, cy - 9 * k)], ONACC, max(2, int(5 * k)))
        ty = cy + int(r * 1.3) + int(4 * u)
        for text, col, size in ((label, FG, int(18 * u)), (sub, SUB, int(12 * u)),
                                (self.app.status or u'', AMBER, int(10 * u))):
            if not text or (compact and col == AMBER):
                continue
            text = p.fit(text, size, lx2 - lx1 - 2 * pad)
            p.text(cx - p.width(text, size) / 2, ty, text, col, size)
            ty = ty + int(size * 1.3)
        if land:
            y = y + pad
        else:
            y = ty + int(4 * u)
        # client + address cards
        cw = (ix2 - ix1 - 3 * pad) / 2
        ch = int(46 * u)
        cl = self.client()
        cards = ((u'Client', cl and cl[0] or u'-',
                  cl and (u'%s, %s' % (cl[1], cl[2] and u'trusted' or u'paired')) or u'none'),
                 (u'Port', u':%d' % self.app.port,
                  u'announce %s' % (self.app.announce_on and u'on' or u'off')))
        x = ix1 + pad
        for title, value, small in cards:
            p.rect(x, y, x + cw, y + ch, fill=CARD)
            p.text(x + pad, y + int(4 * u), title, SUB, int(10 * u))
            p.text(x + pad, y + int(16 * u), p.fit(value, int(14 * u), cw - 2 * pad), FG, int(14 * u))
            p.text(x + pad, y + int(32 * u), p.fit(small, int(10 * u), cw - 2 * pad), SUB, int(10 * u))
            x = x + cw + pad
        y = y + ch + pad
        # traffic
        th = int(44 * u)
        if compact:
            th = int(34 * u)
        x1, x2 = ix1 + pad, ix2 - pad
        p.rect(x1, y, x2, y + th, fill=CARD)
        p.text(x1 + pad, y + int(4 * u), u'Traffic', SUB, int(10 * u))
        t = u'rx %s  tx %s' % (fmt_bytes(self.app.rx), fmt_bytes(self.app.tx))
        p.text(x2 - pad - p.width(t, int(10 * u)), y + int(4 * u), t, FG, int(10 * u))
        bx, by, bh = x1 + pad, y + th - int(4 * u), th - int(20 * u)
        step = (x2 - x1 - 2 * pad) / float(BARS)
        peak = 1
        for d in self.traffic:
            peak = max(peak, d)
        start = BARS - len(self.traffic)
        for i in range(len(self.traffic)):
            hh = max(1, int(bh * self.traffic[i] / float(peak)))
            bx1 = int(bx + (start + i) * step)
            col = FOCUS
            if i % 2:
                col = 0x4B4F8A
            p.rect(bx1, by - hh, bx1 + max(1, int(step * 0.6)), by, fill=col)
        y = y + th + pad
        # transport chips (tap / select toggles)
        app = self.app
        usb = getattr(app.platform, 'usb_state', None) or ('off', '')
        bt_on = app.bt_enabled()
        chips = (('chip:usb', u'USB', usb[0] == 'ok', usb[0] == 'ok' and u'relay up' or u'start'),
                 ('chip:wifi', u'Wi-Fi', app.announce_on,
                  app.announce_on and u'announce on' or u'announce off'),
                 ('chip:bt', u'Bluetooth', bt_on,
                  bt_on and (app.bt_channel and u'ch %s' % app.bt_channel or u'on') or u'off'))
        kw = (ix2 - ix1 - 4 * pad) / 3
        kh = int(44 * u)
        x = ix1 + pad
        for action, title, on, small in chips:
            fill, fg, sf = CARD, FG, SUB
            if on:
                fill, fg, sf = ACC, ONACC, ONACC
            p.rect(x, y, x + kw, y + kh, fill=fill)
            size = int(13 * u)
            p.text(x + (kw - p.width(title, size)) / 2, y + int(7 * u), title, fg, size)
            small = p.fit(small, int(10 * u), kw - 4)
            p.text(x + (kw - p.width(small, int(10 * u))) / 2, y + int(25 * u), small, sf, int(10 * u))
            self.hit((x, y, x + kw, y + kh), action)
            x = x + kw + pad
        return y + kh + pad

    # ------------------------------------------------------------ activity
    def draw_activity(self, p, w, y, u):
        pad = int(8 * u)
        y = y + int(4 * u)
        if not self.activity:
            p.text(pad, y + pad, u'No requests yet', SUB, int(12 * u))
            y = y + int(30 * u)
        for t, op, detail in self.activity:
            rh = int(32 * u)
            tw = p.width(t, int(10 * u))
            p.text(pad, y + int(3 * u), p.fit(op, int(13 * u), w - 3 * pad - tw), FG, int(13 * u))
            p.text(w - pad - tw, y + int(5 * u), t, SUB, int(10 * u))
            if detail:
                p.text(pad, y + int(18 * u), p.fit(detail, int(10 * u), w - 2 * pad), SUB, int(10 * u))
            p.rect(pad, y + rh - 1, w - pad, y + rh - 1, fill=LINE)
            y = y + rh
        y = y + int(6 * u)
        p.text(pad, y, u'LOG', SUB, int(10 * u))
        y = y + int(16 * u)
        for line in self.app.lines:
            p.text(pad, y, p.fit(line, int(10 * u), w - 2 * pad), 0xA0A0A0, int(10 * u))
            y = y + int(13 * u)
        return y + pad

    # ------------------------------------------------------------ settings
    def toggle(self, p, x2, cy, on, u):
        tw, th = int(30 * u), int(16 * u)
        x1 = x2 - tw
        fill = OFF
        if on:
            fill = ACC
        p.rect(x1, cy - th / 2, x2, cy + th / 2, fill=fill)
        kx = x1 + th / 2
        if on:
            kx = x2 - th / 2
        p.circle(kx, cy, int(th * 0.35), FG)

    def row(self, p, w, y, u, action, title, sub, right):
        """right: 1/0 = a switch, a string = value + '>'."""
        pad = int(8 * u)
        rh = int(36 * u)
        tsize, ssize = int(13 * u), int(10 * u)
        if sub:
            p.text(pad, y + int(4 * u), title, FG, tsize)
            p.text(pad, y + int(20 * u), p.fit(sub, ssize, w * 0.6), SUB, ssize)
        else:
            p.text(pad, y + (rh - tsize) / 2, title, FG, tsize)
        if not isinstance(right, type(u'')) and not isinstance(right, type('')):
            self.toggle(p, w - pad, y + rh / 2, right, u)
        else:
            t = u'%s  >' % right
            p.text(w - pad - p.width(t, ssize), y + (rh - ssize) / 2, t, SUB, ssize)
        p.rect(pad, y + rh - 1, w - pad, y + rh - 1, fill=LINE)
        self.hit((0, y, w, y + rh - 2), action)
        return y + rh

    def section(self, p, y, u, title):
        p.text(int(8 * u), y + int(6 * u), title, SUB, int(10 * u))
        return y + int(20 * u)

    def draw_settings(self, p, w, y, u):
        app = self.app
        bt = app.bt_enabled() and 1 or 0
        y = self.section(p, y, u, u'CONNECTIONS')
        y = self.row(p, w, y, u, 'set:announce', u'Wi-Fi announce',
                     u'PCs on the Wi-Fi find this phone', app.announce_on and 1 or 0)
        y = self.row(p, w, y, u, 'set:bt', u'Bluetooth',
                     bt and (app.bt_channel and u'channel %s' % app.bt_channel or u'on')
                     or u'off', bt)
        y = self.row(p, w, y, u, 'set:wifi', u'Wi-Fi network', u'', u'choose')
        y = self.row(p, w, y, u, 'set:port', u'Port', u'used after a restart', u'%d' % app.port)
        y = self.row(p, w, y, u, 'set:usb', u'USB relay', u'', u'restart')
        y = self.section(p, y, u, u'PHONE')
        y = self.row(p, w, y, u, 'set:boot', u'Start at boot', u'', self.boot_on() and 1 or 0)
        y = self.row(p, w, y, u, 'set:paired', u'Paired PCs', u'', u'%d' % len(app.auth.keys))
        return y + int(8 * u)

    def draw_paired(self, p, w, y, u):
        pad = int(8 * u)
        pcs = []
        try:
            pcs = self.app.auth.paired()
        except Exception:
            pcs = []
        y = y + int(4 * u)
        if not pcs:
            p.text(pad, y + pad, u'No paired PCs', SUB, int(12 * u))
            y = y + int(30 * u)
        for pc_id, name in pcs:
            rh = int(44 * u)
            try:
                name = name.decode('utf-8', 'replace')
            except Exception:
                pass
            bw = int(40 * u)
            p.text(pad, y + int(6 * u), p.fit(name, int(13 * u), w - 3 * pad - bw), FG, int(13 * u))
            p.text(pad, y + int(24 * u), u'id %s' % pc_id[:12], SUB, int(10 * u))
            bx = w - pad - bw
            p.rect(bx, y + int(4 * u), w - pad, y + rh - int(4 * u), outline=LINE)
            p.text(bx + (bw - p.width(u'x', int(16 * u))) / 2, y + int(12 * u), u'x', RED, int(16 * u))
            self.hit((bx, y + int(4 * u), w - pad, y + rh - int(4 * u)), 'pc:%s' % pc_id)
            p.rect(pad, y + rh - 1, w - pad, y + rh - 1, fill=LINE)
            y = y + rh
        y = y + pad
        for t in (u'A PC paired once connects again', u'without a code. USB is trusted.'):
            p.text(pad, y, t, SUB, int(10 * u))
            y = y + int(13 * u)
        y = y + pad
        if pcs:
            bh = int(36 * u)
            p.rect(pad, y, w - pad, y + bh, outline=LINE)
            t = u'Forget all'
            p.text((w - p.width(t, int(13 * u))) / 2, y + (bh - int(13 * u)) / 2, t, RED, int(13 * u))
            self.hit((pad, y, w - pad, y + bh), 'pcs:all')
            y = y + bh
        return y + pad

    # -------------------------------------------------------- pairing sheet
    def draw_sheet(self, p, w, h, u):
        pad = int(12 * u)
        code = u'%s' % self.app.pair_code
        digits = code.replace(u' ', u'')
        sh = int(190 * u)
        if sh > h - int(20 * u):
            sh = h - int(20 * u)
        y = h - sh
        # everything behind the sheet is inactive
        self.hits = []
        p.rect(0, y, w, h, fill=CARD)
        p.rect(0, y, w, y, fill=LINE)
        p.rect(w / 2 - int(18 * u), y + int(6 * u), w / 2 + int(18 * u), y + int(8 * u), fill=OFF)
        y = y + int(16 * u)
        name = self.state()[2][5:]
        p.text(pad, y, p.fit(u'Pair with %s?' % name, int(16 * u), w - 2 * pad), FG, int(16 * u))
        y = y + int(22 * u)
        p.text(pad, y, u'Type this code on the PC', SUB, int(11 * u))
        y = y + int(20 * u)
        n = max(1, len(digits))
        gap = int(5 * u)
        bw = min((w - 2 * pad - (n - 1) * gap) / n, int(40 * u))
        bh = int(bw * 1.4)
        x = (w - (n * bw + (n - 1) * gap)) / 2
        size = int(bh * 0.6)
        for ch in digits:
            p.rect(x, y, x + bw, y + bh, fill=BG)
            p.text(x + (bw - p.width(ch, size)) / 2, y + (bh - size) / 2, ch, AMBER, size)
            x = x + bw + gap
        y = y + bh + int(14 * u)
        bh2 = int(34 * u)
        p.rect(pad, y, w - pad, y + bh2, outline=SUB)
        t = u'Cancel'
        p.text((w - p.width(t, int(13 * u))) / 2, y + (bh2 - int(13 * u)) / 2, t, FG, int(13 * u))
        self.hit((pad, y, w - pad, y + bh2), 'pair:cancel')
