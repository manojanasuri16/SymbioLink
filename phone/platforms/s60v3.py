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
import sys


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
        try:
            import symbridge          # the native module, phone/native/symbridge
            self.native = symbridge
        except Exception, e:
            self.native_error = str(e)

    # --------------------------------------------------------------- identity
    def info(self):
        facts = {}
        try:
            facts = self.native.device_facts()
        except Exception:
            facts = {}
        out = {
            'model': facts.get('model') or self.device and self.device.model or 'Symbian',
            'platform': 'S60 3rd Edition',
            'os_version': self._sysinfo('sw_version'),
            'imei_present': bool(self._sysinfo('imei')),
            'screen': {'width': int(facts.get('display_w') or 0),
                       'height': int(facts.get('display_h') or 0),
                       'touch': False},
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

    def screen_capability(self):
        if self.native is not None:
            return {'state': 'ok', 'detail': 'CWsScreenDevice via symbridge.pyd'}
        try:
            import graphics
            image = graphics.screenshot()
            return {'state': 'degraded',
                    'detail': 'PyS60 graphics.screenshot() (%s); build symbridge.pyd '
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
                image = graphics.Image.new((width, height), 'RGB16')
                rc = self.native.capture(image)
                if rc == 0:
                    return image, width, height
                self.log('native capture failed rc=%d, falling back' % rc)
            except Exception, e:
                self.log('native capture raised: %s' % str(e))
        image = graphics.screenshot()
        return image, image.size[0], image.size[1]

    # -------------------------------------------------------------------- misc
    def temp_path(self, name):
        for drive in ['C:\\Data\\', 'E:\\', 'C:\\']:
            try:
                if os.path.isdir(drive):
                    return drive + name
            except:
                pass
        return name

    def extra_capabilities(self):
        return {'transport': {'state': 'ok', 'detail': 'TCP over Wi-Fi'},
                'usb': {'state': 'unverified',
                        'detail': 'PyS60 has TCP/UDP only; see docs/FEASIBILITY.md'}}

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
