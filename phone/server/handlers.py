# Phase 1 command handlers. Hardware access goes through the platform object
# (phone/platforms/s60v3.py); everything here is plain Python 2.2 so it can be
# unit-tested on a PC against a fake platform.
#
# Every handler returns (result_dict, payload_or_None). An unsupported
# capability raises Unsupported with a reason, which the server turns into a
# TYPE_ERR frame instead of failing silently.

import os
import time

UPLOAD_CHUNK_LIMIT = 65536
FRAME_LIMIT = 65536          # one SB/1 payload: a stream frame is one DATA frame
DEFAULT_QUALITY = 50
MIN_QUALITY = 10

try:
    import n79
    KEYS = n79.KEYS
except Exception:
    KEYS = {}

KEY_ACTIONS = {'press': 0, 'down': 1, 'up': 2}


class Unsupported(Exception):
    """This device cannot do that (yet); the message is shown to the user."""


def _size_of(path):
    try:
        return os.path.getsize(path)
    except:
        return 0


class Handlers(object):
    def __init__(self, platform, server_version):
        self.platform = platform
        self.server_version = server_version
        self.upload = None   # dict(fh, got, path, want)
        self.foreground = 1  # updated by the app's focus callback

    # ------------------------------------------------------------------ meta
    def caps(self, args):
        caps = {'screen': self.platform.screen_capability(),
                'input': self._input_capability(),
                'apps': {'state': 'blocked',
                         'detail': 'needs a native helper (RApaLsSession), Phase 4'},
                'processes': {'state': 'blocked',
                              'detail': 'needs a native helper (TFindProcess), Phase 4'},
                'install': {'state': 'blocked',
                            'detail': 'SIS install API not public, Phase 4'},
                'fs': {'state': 'ok', 'detail': 'os module'},
                'battery': self.platform.battery_capability()}
        caps.update(self.platform.extra_capabilities())
        return {'caps': caps}, None

    def _input_capability(self):
        try:
            cap = self.platform.input_capability()
        except Exception, e:
            cap = {'state': 'unsupported', 'detail': str(e)}
        cap['keys'] = self.key_names()
        cap['text'] = cap.get('state') == 'ok'
        return cap

    def key_names(self):
        names = KEYS.keys()
        names.sort()
        return names

    def hello(self, args):
        info = self.platform.info()
        caps = self.caps({})[0]['caps']
        return ({'ok': True, 'proto': 1, 'server': self.server_version,
                 'device': info, 'caps': caps}, None)

    def info(self, args):
        return self.platform.info(), None

    def battery(self, args):
        return self.platform.battery(), None

    # -------------------------------------------------------------------- fs
    def fs_list(self, args):
        path = args.get('path') or 'C:\\'
        try:
            names = os.listdir(path)
        except Exception, e:
            return {'path': path, 'entries': [], 'error': str(e)}, None
        names.sort()
        entries = []
        for name in names:
            full = os.path.join(path, name)
            try:
                isdir = os.path.isdir(full)
            except:
                isdir = 0
            entries.append({'name': name, 'dir': isdir and True or False,
                            'size': isdir and 0 or _size_of(full)})
        return {'path': path, 'entries': entries}, None

    def fs_read(self, args):
        path = args['path']
        fh = open(path, 'rb')
        try:
            data = fh.read()
        finally:
            fh.close()
        return {'ok': True, 'size': len(data), 'path': path}, data

    def fs_write(self, args):
        path = args['path']
        if self.upload is not None:
            raise Unsupported('another upload is in progress')
        fh = open(path, 'wb')
        self.upload = {'fh': fh, 'got': 0, 'path': path,
                       'want': int(args.get('size') or 0)}
        return {'ok': True}, None

    def fs_write_chunk(self, payload):
        """Not a JSON op: the server calls this for each TYPE_DATA frame."""
        if self.upload is None:
            raise Unsupported('no upload in progress')
        self.upload['fh'].write(payload)
        self.upload['got'] = self.upload['got'] + len(payload)
        return self.upload['got']

    def fs_write_end(self, args):
        if self.upload is None:
            raise Unsupported('no upload in progress')
        upload, self.upload = self.upload, None
        upload['fh'].close()
        want = int(args.get('size') or upload['want'] or 0)
        if want and upload['got'] != want:
            raise Unsupported('size mismatch: got %d want %d' % (upload['got'], want))
        return {'ok': True, 'size': upload['got'], 'path': upload['path']}, None

    def fs_mkdir(self, args):
        path = args['path']
        if not os.path.isdir(path):
            os.makedirs(path)
        return {'ok': True, 'path': path}, None

    def fs_rm(self, args):
        path = args['path']
        if os.path.isdir(path):
            for name in os.listdir(path):
                os.remove(os.path.join(path, name))
            os.rmdir(path)
        else:
            os.remove(path)
        return {'ok': True, 'path': path}, None

    # ---------------------------------------------------------------- screen
    def screen_capture(self, args):
        image, width, height = self.platform.screen_image()
        path = self.platform.temp_path('symbiolink_cap.jpg')
        try:
            image.save(path)
        except Exception, e:
            raise Unsupported('cannot save the screenshot: %s' % str(e))
        fh = open(path, 'rb')
        try:
            data = fh.read()
        finally:
            fh.close()
        try:
            os.remove(path)
        except:
            pass
        return ({'ok': True, 'mime': 'image/jpeg', 'width': width,
                 'height': height, 'size': len(data),
                 'source': self.platform.screen_source()}, data)

    def _quality(self, args):
        try:
            q = int(args.get('quality') or DEFAULT_QUALITY)
        except:
            q = DEFAULT_QUALITY
        if q < MIN_QUALITY:
            q = MIN_QUALITY
        if q > 95:
            q = 95
        return q

    def encode_frame(self, quality):
        """(jpeg, width, height, quality_used); always <= FRAME_LIMIT bytes."""
        q = quality
        while 1:
            data, width, height = self.platform.screen_jpeg(q)
            if len(data) <= FRAME_LIMIT:
                return data, width, height, q
            if q <= MIN_QUALITY:
                raise Unsupported('frame too large (%d bytes) even at quality %d'
                                  % (len(data), q))
            q = q - 20
            if q < MIN_QUALITY:
                q = MIN_QUALITY

    def screen_frame(self, args):
        data, width, height, q = self.encode_frame(self._quality(args))
        return ({'ok': True, 'mime': 'image/jpeg', 'width': width,
                 'height': height, 'size': len(data), 'quality': q,
                 'source': self.platform.screen_source()}, data)

    def screen_stream(self, args):
        """Validates the stream settings; the server runs the stream itself."""
        try:
            interval = int(args.get('interval_ms') or 0)
        except:
            interval = 0
        if interval < 0:
            interval = 0
        try:
            max_frames = int(args.get('max_frames') or 0)
        except:
            max_frames = 0
        return ({'ok': True, 'mime': 'image/jpeg', 'quality': self._quality(args),
                 'interval_ms': interval, 'max_frames': max_frames,
                 'source': self.platform.screen_source()}, None)

    # ----------------------------------------------------------------- input
    def input_key(self, args):
        name = str(args.get('key') or '').lower()
        if not KEYS.has_key(name):
            raise Unsupported('unknown key %r (known: %s)' %
                              (name, ', '.join(self.key_names())))
        action = str(args.get('action') or 'press')
        if not KEY_ACTIONS.has_key(action):
            raise Unsupported('unknown action %r (press, down, up)' % action)
        scan, code = KEYS[name]
        # Only when the bridge itself is on screen (End would close it);
        # otherwise End must keep its normal meaning (clear dialer, hang up).
        # If the native check is unavailable, assume foreground (safe side).
        fg = None
        if name == 'end' and action != 'up':
            try:
                fg = self.platform.is_foreground()
            except:
                fg = None
        if name == 'end' and action != 'up' and fg != 0:
            # End closes the foreground app on S60; open the menu first so the
            # bridge keeps running in the background.
            mscan = KEYS['menu'][0]
            self.platform.inject_key(mscan, KEY_ACTIONS['press'])
            time.sleep(0.8)
        self.platform.inject_key(scan, KEY_ACTIONS[action])
        return {'ok': True, 'key': name, 'action': action, 'scan': scan,
                'code': code}, None

    def input_text(self, args):
        text = args.get('text') or u''
        if len(text) > 256:
            raise Unsupported('text too long (max 256 characters)')
        for ch in text:
            self.platform.send_char(ord(ch))
        return {'ok': True, 'sent': len(text)}, None

    # -------------------------------------------------------------- dispatch
    OPS = ('caps', 'hello', 'info', 'battery', 'fs.list', 'fs.read', 'fs.write',
           'fs.write.end', 'fs.mkdir', 'fs.rm', 'screen.capture', 'screen.frame',
           'screen.stream', 'input.key', 'input.text')

    def dispatch(self, op, args):
        if op not in self.OPS:
            raise Unsupported('unknown op %r' % op)
        return getattr(self, op.replace('.', '_'))(args)
