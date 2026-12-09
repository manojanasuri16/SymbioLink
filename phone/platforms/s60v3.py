# Platform adapter for S60 3rd Edition / Symbian OS 9.x (N79, N82, N95, E71...).
#
# Everything device-specific lives here or in phone/devices/<model>.py, never
# in the server or the protocol. Each capability reports a state and a reason:
#   ok          usable
#   degraded    usable with a documented limitation
#   unsupported the API is missing or refused
#   blocked     needs native code that is not written yet
#
# Python 2.2 / PyS60 1.4.5.

import os
import time
import sys



# Nokia product codes (RM-xxx in the firmware string) of common S60 3rd Edition
# phones. RM-348 (N79) and RM-313 (N82) are confirmed on hardware; unknown codes
# are reported as "Nokia RM-xxx" rather than guessed.
MODEL_BY_RM = {
    'RM-348': 'Nokia N79', 'RM-313': 'Nokia N82', 'RM-159': 'Nokia N95',
    'RM-320': 'Nokia N95 8GB', 'RM-346': 'Nokia E71', 'RM-235': 'Nokia N78',
    'RM-333': 'Nokia N85', 'RM-247': 'Nokia N96', 'RM-133': 'Nokia N73',
    'RM-244': 'Nokia E51', 'RM-243': 'Nokia 6120 classic',
    # Symbian Belle (0.7.0): same native API family, touch screen. Runs this
    # adapter; only the screen/touch facts differ and come from the pyd.
    'RM-807': 'Nokia 808 PureView',
}


def model_from_firmware(sw):
    """'V 35.0.002 17-11-09 RM-313 ...' -> 'Nokia N82' (or 'Nokia RM-313')."""
    text = str(sw or '')
    at = text.find('RM-')
    if at < 0:
        return None
    code = 'RM-'
    for ch in text[at + 3:]:
        if ch not in '0123456789':
            break
        code = code + ch
    if len(code) <= 3:
        return None
    return MODEL_BY_RM.get(code, 'Nokia ' + code)

EXIT_PENDING = 3       # TExitType EExitPending: the process is alive


class Unsupported(Exception):
    pass


class S60v3Platform(object):
    name = 's60v3'

    def __init__(self, log=None, device=None):
        self.log = log or (lambda msg: None)
        self.device = device
        self.native = None
        self.native_error = None
        self._screen_reason = None
        self._image = None           # reused capture bitmap (no per-frame alloc)
        try:
            import _symbiolink          # the native module, phone/native/_symbiolink
            self.native = _symbiolink
        except Exception, e:
            self.native_error = str(e)

    def start_daemon(self):
        """Start symbiolinkd.exe, the background server (single instance:
        harmless when it already runs). It waits while this app runs and
        takes the port over when the app exits (docs/ARCHITECTURE.md).
        Called by the server once it knows it is the one instance and no
        self-update runs (0.6.1; it used to start from __init__)."""
        try:
            import e32
            e32.start_exe(u'symbiolinkd.exe', u'')
        except Exception, e:
            self.log('symbiolinkd not started: %s' % str(e))

    # --------------------------------------------------------------- identity
    def info(self):
        facts = {}
        try:
            facts = self.native.device_facts()
        except Exception:
            facts = {}
        out = {
            'model': facts.get('model') or model_from_firmware(self._sysinfo('sw_version')) or 'Symbian',
            'platform': 'S60 3rd Edition',
            'os_version': self._sysinfo('sw_version'),
            # sysinfo.imei() waits on CTelephony; inside a socket callback it
            # can block the app (0.1.7/0.2.0 hello hang), so it is not called.
            'screen': {'width': int(facts.get('display_w') or 0),
                       'height': int(facts.get('display_h') or 0),
                       'rotation': int(facts.get('rotation') or 0) * 90,
                       'touch': not not facts.get('touch')},
            'memory': {'ram_free': self._int(self._sysinfo('free_ram')),
                       'ram_total': self._int(self._sysinfo('total_ram'))},
            'native': {'loaded': self.native is not None,
                       'error': self.native_error},
        }
        if self.device is not None:
            out['profile'] = self.device.name
        try:
            import sysinfo
            out['battery_percent'] = int(sysinfo.battery())
        except Exception:
            pass
        return out

    def battery(self):
        try:
            import sysinfo
        except Exception, e:
            raise Unsupported('sysinfo module missing: %s' % str(e))
        out = {'percent': int(sysinfo.battery())}
        try:
            import appuifw
            out['charging'] = bool(appuifw.battery())
        except Exception:
            pass
        return out

    def battery_capability(self):
        try:
            import sysinfo
            sysinfo.battery()
            return {'state': 'ok', 'detail': 'sysinfo'}
        except Exception, e:
            return {'state': 'unsupported', 'detail': str(e)}

    # ----------------------------------------------------------------- screen
    def screen_source(self):
        if self.native is not None:
            return 'native'
        return 'pys60'

    def screen_formats(self):
        """Stream formats this phone can produce, best first."""
        if self.native is not None and hasattr(self.native, 'capture_delta'):
            return ['rgb565z', 'jpeg']
        return ['jpeg']

    def screen_capability(self):
        if self.native is not None:
            return {'state': 'ok', 'detail': 'CWsScreenDevice via _symbiolink.pyd',
                    'formats': self.screen_formats()}
        try:
            import graphics
            image = graphics.screenshot()
            return {'state': 'degraded',
                    'detail': 'PyS60 graphics.screenshot() (%s); build _symbiolink.pyd '
                              'for the native path' % (self.native_error or 'no module')}
        except Exception, e:
            return {'state': 'unsupported', 'detail': str(e)}

    def screen_image(self):
        """Return (graphics.Image, width, height).

        Native first: it can capture into a bitmap we control the format of and
        is the base for the Phase 2 fast path. PyS60's graphics.screenshot() is
        the documented fallback, so a missing .pyd is not fatal.
        """
        import graphics
        if self.native is not None:
            try:
                width, height = self.native.screen_size()
                image = self._image
                if image is None or image.size != (width, height):
                    image = graphics.Image.new((width, height), 'RGB16')
                    self._image = image
                rc = self.native.capture(image)
                if rc == 0:
                    return image, width, height
                self.log('native capture failed rc=%d, falling back' % rc)
            except Exception, e:
                self.log('native capture raised: %s' % str(e))
        image = graphics.screenshot()
        return image, image.size[0], image.size[1]

    def screen_jpeg(self, quality):
        """Capture and JPEG-encode the screen: (bytes, width, height).

        The encode is PyS60's Image.save (ICL, synchronous) into a file on the
        RAM drive D: when it exists, which is the cheapest place to write.
        """
        t0 = time.clock()
        image, width, height = self.screen_image()
        self.last_capture_s = time.clock() - t0
        path = self.temp_path('symbiolink_frame.jpg')
        image.save(path, quality=quality)
        fh = open(path, 'rb')
        try:
            data = fh.read()
        finally:
            fh.close()
        return data, width, height

    def screen_delta(self, full, level=1):
        """rgb565z stream: list of DATA payloads for the changed part of the
        screen since the last call ([] = unchanged). full=1 forces a keyframe."""
        t0 = time.clock()
        res = self.native.capture_delta(full and 1 or 0, level)
        self.last_capture_s = time.clock() - t0
        if type(res) is type(0):
            raise Unsupported('capture_delta failed rc=%d' % res)
        return res

    def delta_free(self):
        try:
            if self.native is not None and hasattr(self.native, 'delta_free'):
                self.native.delta_free()
        except:
            pass

    # ------------------------------------------------------------------ input
    def input_capability(self):
        if self.native is None:
            return {'state': 'unsupported',
                    'detail': '_symbiolink.pyd not loaded (%s)' % self.native_error}
        if not hasattr(self.native, 'inject_key'):
            return {'state': 'unsupported', 'detail': '_symbiolink.pyd too old'}
        try:
            caps = self.native.capabilities()
        except Exception:
            caps = ()
        if 'SwEvent' not in caps:
            return {'state': 'blocked',
                    'detail': 'process lacks SwEvent (reinstall the SIS on an '
                              'Open4All phone)'}
        return {'state': 'ok', 'detail': 'SimulateRawEvent via _symbiolink.pyd'}

    def is_foreground(self):
        """1/0 from the native module, None when it cannot tell."""
        try:
            r = self.native.is_foreground()
        except:
            return None
        if r < 0:
            return None
        return r

    def keep_awake(self):
        try:
            import e32
            e32.reset_inactivity()
        except:
            pass

    def inject_key(self, scan, action):
        if self.native is None:
            raise Unsupported('key injection needs _symbiolink.pyd')
        self.keep_awake()
        rc = self.native.inject_key(scan, action)
        if rc != 0:
            raise Unsupported('inject_key failed rc=%d' % rc)

    def screen_geometry(self):
        """(w, h, rotation 0-3, touch 0/1) from the native module, or None."""
        try:
            res = self.native.screen_geometry()
        except:
            return None
        if type(res) is type(0):
            return None
        return res

    def touch_capability(self):
        geo = self.screen_geometry()
        if geo is None:
            return {'state': 'unsupported',
                    'detail': '_symbiolink.pyd missing or too old (no screen_geometry)'}
        if not geo[3]:
            return {'state': 'unsupported', 'detail': 'no touch screen (HAL EPen = 0)'}
        if 'SwEvent' not in self.native_caps():
            return {'state': 'blocked',
                    'detail': 'process lacks SwEvent (reinstall the SIS on an '
                              'Open4All phone)'}
        return {'state': 'ok', 'detail': 'SimulateRawEvent pointer events via _symbiolink.pyd'}

    def inject_pointer(self, x, y, action):
        """action 0 down, 1 move, 2 up; x, y in screen (frame) pixels."""
        f = self._need('inject_pointer', 'SwEvent')
        self.keep_awake()
        rc = f(int(x), int(y), int(action))
        if rc != 0:
            raise Unsupported('inject_pointer failed rc=%d' % rc)

    def send_char(self, code):
        if self.native is None:
            raise Unsupported('text input needs _symbiolink.pyd')
        rc = self.native.send_char(code)
        if rc != 0:
            raise Unsupported('send_char failed rc=%d' % rc)

    # ------------------------------------------- packages, apps, processes
    def native_caps(self):
        try:
            return self.native.capabilities()
        except Exception:
            return ()

    def _need(self, func, cap=None):
        """The native function, or Unsupported with the reason."""
        if self.native is None:
            raise Unsupported('needs _symbiolink.pyd (%s)' % self.native_error)
        if not hasattr(self.native, func):
            raise Unsupported('_symbiolink.pyd is too old (no %s)' % func)
        if cap and cap not in self.native_caps():
            raise Unsupported('process lacks %s (reinstall the SIS on an '
                              'Open4All phone)' % cap)
        return getattr(self.native, func)

    def native_capability(self, func, cap, what):
        try:
            self._need(func, cap)
        except Unsupported, e:
            state = 'unsupported'
            if cap and str(e).find('lacks') >= 0:
                state = 'blocked'
            return {'state': state, 'detail': str(e)}
        return {'state': 'ok', 'detail': what}

    def install(self, path, drive, overwrite=1):
        """0 or a negative Symbian / SW installer error code (blocks)."""
        return self._need('install', 'TrustedUI')(unicode(path), drive, overwrite)

    def uninstall(self, uidhex):
        return self._need('uninstall', 'TrustedUI')(uidhex)

    def apps(self):
        res = self._need('apps')()
        if type(res) is type(0):
            raise Unsupported('RApaLsSession failed rc=%d' % res)
        return res

    def start_app(self, uidhex):
        return self._need('start_app')(uidhex)

    def procs(self):
        return self._need('procs')()

    def kill_proc(self, fullname):
        return self._need('kill_proc', 'PowerMgmt')(unicode(fullname))

    def kill_self(self):
        """Ends this process at once (a self-update handover)."""
        return self._need('kill_self')()

    def claim_instance(self, name):
        """0 when this process is the only one holding the global mutex
        name, else an error (-11 another instance holds it). Falls back to
        a process scan with a pyd older than 0.6.1."""
        if self.native is not None and hasattr(self.native, 'claim_instance'):
            return self.native.claim_instance(unicode(name))
        for pname, sid, prio, exit_type, is_self in self.procs():
            if str(sid).lower() == 'e7a3d601' and not is_self and exit_type == EXIT_PENDING:
                return -11
        return 0

    def proc_running(self, sidhex):
        """True when a live process with this SID (hex, no 0x) exists."""
        want = str(sidhex).lower()
        for pname, sid, prio, exit_type, is_self in self.procs():
            if str(sid).lower() == want and exit_type == EXIT_PENDING and not is_self:
                return 1
        return 0

    def clip_get(self):
        """The clipboard's plain text (unicode, u'' when empty)."""
        res = self._need('clip_get')()
        if type(res) is type(0):
            raise Unsupported('clipboard read failed rc=%d' % res)
        return res

    def clip_set(self, text):
        rc = self._need('clip_set')(unicode(text))
        if rc != 0:
            raise Unsupported('clipboard write failed rc=%d' % rc)

    def start_updater(self, path, drive, uidhex):
        """Starts symbiolink_updater.exe (raises when it is not installed)."""
        import e32
        e32.start_exe(u'symbiolink_updater.exe',
                      u'%s %s %s' % (path, drive, uidhex))

    def uptime_s(self):
        try:
            return int(self.native.uptime_s())
        except Exception:
            return -1

    # -------------------------------------------------------------------- misc
    def temp_path(self, name):
        for drive in ['D:\\', 'C:\\Data\\', 'E:\\', 'C:\\']:
            try:
                if os.path.isdir(drive):
                    return drive + name
            except:
                pass
        return name

    def extra_capabilities(self):
        usb = getattr(self, 'usb_state', None)
        if usb is None:
            usb = ('unverified', 'symbiolink_usb.exe relay not started')
        return {'transport': {'state': 'ok', 'detail': 'TCP over Wi-Fi'},
                'usb': {'state': usb[0], 'detail': usb[1]}}

    def _sysinfo(self, name):
        try:
            import sysinfo
            return getattr(sysinfo, name)()
        except Exception:
            return None

    def _int(self, value):
        try:
            return int(value)
        except:
            return 0
