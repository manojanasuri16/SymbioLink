# Phase 1 command handlers. Hardware access goes through the platform object
# (phone/platforms/s60v3.py); everything here is plain Python 2.2 so it can be
# unit-tested on a PC against a fake platform.
#
# Every handler returns (result_dict, payload_or_None). An unsupported
# capability raises Unsupported with a reason, which the server turns into a
# TYPE_ERR frame instead of failing silently.

import os
import time

import features
import clipboard

UPLOAD_CHUNK_LIMIT = 65536
FRAME_LIMIT = 65536          # one SL/1 payload: a stream frame is one DATA frame
DEFAULT_QUALITY = 50
MIN_QUALITY = 10

try:
    import n79
    KEYS = n79.KEYS
except Exception:
    KEYS = {}

KEY_ACTIONS = {'press': 0, 'down': 1, 'up': 2}
TOUCH_ACTIONS = {'down': 0, 'move': 1, 'up': 2}
SWIPE_MAX_MS = 5000            # a swipe / long press blocks the server
SWIPE_STEP_MS = 20             # one EPointerMove per step

SELF_UID = 'e7a3d601'          # the SymbioLink app package / SID
RELAY_SID = 'e7a3d5f8'         # symbiolink_usb.exe
EXIT_PENDING = 3               # TExitType: Kill 0, Terminate 1, Panic 2, Pending 3
EXIT_TYPES = {0: 'kill', 1: 'terminate', 2: 'panic', 3: 'running'}
SELF_RESTART_S = 40            # what pkg.install tells the PC to wait
UPDATER_EXE = u'symbiolink_updater.exe'   # own package, UID 0xE7A3D5F9
BOOT_WINDOW_S = 120            # started this soon after boot = started at boot
LOG_READ_MAX = 65536
BOOT_OFF_FLAG = 'C:\\Data\\symbiolink_boot_off.txt'
# Remembered Wi-Fi access point (IAP id), so the app never asks again.
AP_FILE = 'C:\\Data\\symbiolink_ap.txt'


def saved_ap():
    try:
        fh = open(AP_FILE, 'r')
        try:
            return int(fh.read().strip())
        finally:
            fh.close()
    except Exception:
        return None


def save_ap(apid):
    fh = open(AP_FILE, 'w')
    fh.write('%d\n' % apid)
    fh.close()


_ACTIVE_AP = []


def apply_ap(apid):
    """Make apid the default and bring the connection up now (setting the
    default alone does not connect, so the phone stayed off Wi-Fi)."""
    import socket
    ap = socket.access_point(apid)
    socket.set_default_access_point(ap)
    try:
        ap.start()
    except Exception:
        pass  # already up, or out of range: the next socket use retries
    del _ACTIVE_AP[:]
    _ACTIVE_AP.append(ap)  # keep it referenced or the link may drop


def list_access_points():
    import socket
    out = []
    try:
        for ap in socket.access_points():
            out.append({'id': ap['iapid'], 'name': ap['name']})
    except Exception:
        pass
    return out


def pick_access_point(title=u'Wi-Fi network'):
    """Let the user pick an access point from our own list. Returns its id
    or None. socket.select_access_point() is never used: on an N82 (FP1,
    PyS60 1.4.5) its dialog killed the app natively (no traceback) when an
    access point was chosen while our sockets were open (0.6.0/0.6.1,
    Options > Wi-Fi network, reproduced 2026-11-30)."""
    import appuifw
    aps = list_access_points()
    if not aps:
        appuifw.note(u'No access points defined', 'error')
        return None
    names = []
    for ap in aps:
        name = ap['name']
        if type(name) is not type(u''):
            try:
                name = unicode(name, 'utf-8')
            except Exception:
                name = u'%s' % ap['id']
        names.append(name)
    idx = appuifw.popup_menu(names, title)
    if idx is None:
        return None
    return aps[idx]['id']


def ensure_access_point(ask=1):
    """Use the remembered access point silently; ask once if none is saved
    (ask=0 at boot: no dialog). Returns the id in use or None."""
    import socket
    apid = saved_ap()
    if apid is not None:
        try:
            apply_ap(apid)
            return apid
        except Exception:
            apid = None  # deleted access point: ask again
    if not ask:
        return None
    try:
        apid = pick_access_point()
    except Exception:
        return None
    if apid is None:
        return None
    try:
        apply_ap(apid)
        save_ap(apid)
    except Exception:
        return None
    return apid
LOG_DIRS = ['E:\\', 'C:\\Data\\', 'C:\\']

# Processes proc.kill refuses without force: killing these reboots or
# wedges the phone (several are system-critical). Lower-case, no ".exe".
CORE_PROCS = ['ekern', 'efile', 'estart', 'domainsrv', 'starter', 'sysap',
              'ewsrv', 'fbserv', 'c32exe', 'etelserver', 'esock', 'sysstatemgr',
              'ssmserver', 'apsrv', 'phone', 'avkon', 'akncapserver',
              'swinstsvrui', 'sisregistryserver', 'installserver', 'iaupdater',
              'centralrepositorysrv', 'msexe', 'rfs']

# Symbian error codes -> text (e32err.h plus SwiUI::KSWInstErr* from
# swinstdefs.h).
ERRORS = {
    0: 'ok', -1: 'KErrNotFound', -2: 'KErrGeneral', -3: 'KErrCancel',
    -4: 'KErrNoMemory', -5: 'KErrNotSupported', -6: 'KErrArgument',
    -9: 'KErrOverflow', -11: 'KErrAlreadyExists', -12: 'KErrPathNotFound',
    -13: 'KErrDied', -14: 'KErrInUse', -15: 'KErrServerTerminated',
    -16: 'KErrServerBusy', -18: 'KErrNotReady', -20: 'KErrCorrupt',
    -21: 'KErrAccessDenied', -26: 'KErrDiskFull', -28: 'KErrBadName',
    -33: 'KErrTimedOut', -46: 'KErrPermissionDenied',
    -30471: 'KSWInstErrUserCancel: cancelled',
    -30472: 'KSWInstErrFileCorrupted: the SIS file is corrupt',
    -30473: 'KSWInstErrInsufficientMemory: not enough space on the drive',
    -30474: 'KSWInstErrPackageNotSupported: package not supported (wrong platform?)',
    -30475: 'KSWInstErrSecurityFailure: certificate/capability refused (Open4All off?)',
    -30476: 'KSWInstErrMissingDependency: a dependency is not installed',
    -30477: 'KSWInstErrFileInUse: a file in the package is in use',
    -30478: 'KSWInstErrGeneralError: installer error',
    -30479: 'KSWInstErrNoRights: no rights for the operation',
    -30480: 'KSWInstErrNetworkFailure',
    -30481: 'KSWInstErrBusy: the installer is busy',
    -30482: 'KSWInstErrAccessDenied: target location not accessible',
    -30483: 'KSWInstUpgradeError: invalid upgrade (UID clash?)',
}


def error_text(code):
    try:
        code = int(code)
    except:
        return str(code)
    return ERRORS.get(code, 'error %d' % code)


def norm_uid(value):
    """'0xE7A3D601' / 'e7a3d601' / 123 -> 'e7a3d601' (8 lower-case hex digits)."""
    if type(value) is type(0):
        if value < 0:
            raise Unsupported('bad uid %r' % value)
        text = '%x' % value
    else:
        text = str(value or '').strip().lower()
        if text[:2] == '0x':
            text = text[2:]
    if not text or len(text) > 8:
        raise Unsupported('bad uid %r' % value)
    for ch in text:
        if ch not in '0123456789abcdef':
            raise Unsupported('bad uid %r' % value)
    return '0' * (8 - len(text)) + text


def sis_uid(path):
    """Package UID of a SIS (Symbian 9) file as 8 hex digits, or None.

    The file starts with UID1 0x10201A7A, UID2, UID3 = package UID, each
    little-endian; built from the bytes so no long ints appear on Python 2.2.
    """
    try:
        fh = open(path, 'rb')
        try:
            head = fh.read(12)
        finally:
            fh.close()
    except:
        return None
    if len(head) < 12 or head[:4] != '\x7a\x1a\x20\x10':
        return None
    out = ''
    for i in (11, 10, 9, 8):
        out = out + '%02x' % ord(head[i])
    return out


def proc_base(fullname):
    """'SymbioLink_0xe7a3d601[e7a3d601]0001' -> 'symbiolink_0xe7a3d601'."""
    base = str(fullname)
    at = base.find('[')
    if at >= 0:
        base = base[:at]
    base = base.lower()
    if base[-4:] == '.exe':
        base = base[:-4]
    return base


class Unsupported(Exception):
    """This device cannot do that (yet); the message is shown to the user."""


def _size_of(path):
    try:
        return os.path.getsize(path)
    except:
        return 0


REBOOT_REASON = ('no restart API in the public S60 3rd SDKs (RStarterSession / '
                 'starterclient.h is not shipped; UserHal::SwitchOff only powers '
                 'off and Power::PowerDown needs the domain manager)')


class Handlers(features.Features, clipboard.Clipboard):
    def __init__(self, platform, server_version):
        self.platform = platform
        self.server_version = server_version
        self.upload = None   # dict(fh, got, path, want)
        self.foreground = 1  # updated by the app's focus callback
        self.after_reply = None  # callable the server runs once the reply is out
        self.link_caps = None    # callable -> dict, set by linkserver.py
        # Uptime when the server started: decides "started_at_boot".
        self.start_uptime = -1
        try:
            self.start_uptime = int(platform.uptime_s())
        except:
            self.start_uptime = -1

    def _native_cap(self, func, cap, what):
        try:
            return self.platform.native_capability(func, cap, what)
        except Exception, e:
            return {'state': 'unsupported', 'detail': str(e)}

    # ------------------------------------------------------------ packages
    def pkg_install(self, args):
        path = str(args.get('path') or '')
        if not path:
            raise Unsupported('pkg.install needs a path')
        if not os.path.isfile(path):
            raise Unsupported('no such file: %s' % path)
        drive = str(args.get('drive') or 'C').upper()[:1]
        if drive not in ('C', 'E'):
            raise Unsupported('drive must be C or E')
        overwrite = 1
        if args.has_key('overwrite') and not args.get('overwrite'):
            overwrite = 0
        uid = sis_uid(path)
        if uid is None and args.get('uid'):
            uid = norm_uid(args.get('uid'))
        out = {'ok': True, 'path': path, 'drive': drive, 'uid': uid}
        if uid == SELF_UID:
            # The running app cannot replace its own package (the installer
            # fails with KSWInstErrFileInUse, -30477). Answer first; once the
            # reply is out the server runs `later`: it starts
            # symbiolink_updater.exe (own package), which waits for the app
            # and the USB relay to exit, installs and starts the new version.
            # The server then exits.
            detail = ('handing over to the updater, reconnect in ~%d s'
                      % SELF_RESTART_S)
            out['self'] = True
            out['detail'] = detail
            out['message'] = detail
            out['reconnect_after'] = SELF_RESTART_S
            platform = self.platform

            def later(platform=platform, path=path, drive=drive, overwrite=overwrite):
                try:
                    platform.start_updater(path, drive, SELF_UID)
                    return {'exit': 1, 'detail': 'updater started'}
                except Exception, e:
                    error = 'updater not started (%s): trying in-process install' % str(e)
                # Old in-process attempt (fails with -30477 on a real phone,
                # but works when the files are not locked).
                try:
                    for name, sid, prio, exit_type, is_self in platform.procs():
                        if sid == RELAY_SID and exit_type == EXIT_PENDING:
                            platform.kill_proc(name)
                except:
                    pass
                rc = platform.install(path, drive, overwrite)
                return {'exit': 0, 'code': rc, 'error': error}
            self.after_reply = later
            return out, None
        rc = self.platform.install(path, drive, overwrite)
        out['code'] = rc
        out['result'] = error_text(rc)
        if rc != 0:
            out['ok'] = False
        return out, None

    def pkg_uninstall(self, args):
        uid = norm_uid(args.get('uid'))
        if uid == SELF_UID and not args.get('force'):
            raise Unsupported('refusing to uninstall SymbioLink itself '
                              '(pass force to do it anyway)')
        rc = self.platform.uninstall(uid)
        out = {'ok': rc == 0, 'uid': uid, 'code': rc, 'result': error_text(rc)}
        return out, None

    # ----------------------------------------------------------------- apps
    def app_list(self, args):
        apps = []
        for uid, caption, exe in self.platform.apps():
            apps.append({'uid': uid, 'caption': caption, 'exe': exe})
        return {'ok': True, 'apps': apps}, None

    def _find_app(self, args):
        if args.get('uid'):
            return norm_uid(args.get('uid'))
        name = (args.get('name') or u'').lower()
        if not name:
            raise Unsupported('app.start needs uid or name')
        hits = []
        for uid, caption, exe in self.platform.apps():
            if caption.lower() == name:
                return uid
            if caption.lower().find(name) >= 0:
                hits.append(uid)
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise Unsupported('no app called %r' % name)
        raise Unsupported('%r matches %d apps, use the uid' % (name, len(hits)))

    def app_start(self, args):
        uid = self._find_app(args)
        rc = self.platform.start_app(uid)
        return ({'ok': rc == 0, 'uid': uid, 'code': rc,
                 'result': error_text(rc)}, None)

    # ------------------------------------------------------------ processes
    def proc_list(self, args):
        out = []
        for name, sid, prio, exit_type, is_self in self.platform.procs():
            out.append({'name': name, 'sid': sid, 'priority': prio,
                        'exit_type': EXIT_TYPES.get(exit_type, str(exit_type)),
                        'running': exit_type == EXIT_PENDING,
                        'self': is_self and True or False})
        return {'ok': True, 'procs': out}, None

    def proc_kill(self, args):
        force = args.get('force') and 1 or 0
        want_uid = None
        if args.get('uid'):
            want_uid = norm_uid(args.get('uid'))
        name = str(args.get('name') or '').lower()
        if want_uid is None and not name:
            raise Unsupported('proc.kill needs uid or name')
        if name[-4:] == '.exe':
            name = name[:-4]
        # Also match by app: caption ("Calculator") or the exe file name from
        # the app list ("Calcsoft", "calcsoft.exe"), case-insensitive.
        names = {}
        uids = {}
        if name:
            names[name] = 1
            try:
                for auid, caption, exe in self.platform.apps():
                    base = proc_base(str(exe).split('\\')[-1])
                    if base == name or (u'%s' % caption).lower() == name:
                        names[base] = 1
                        uids[auid] = 1
            except:
                pass
        targets = []
        for full, sid, prio, exit_type, is_self in self.platform.procs():
            if exit_type != EXIT_PENDING:
                continue
            if want_uid is not None:
                hit = sid == want_uid
            else:
                hit = (names.has_key(proc_base(full)) or str(full).lower() == name
                       or uids.has_key(sid))
            if not hit:
                continue
            if is_self or sid == SELF_UID:
                raise Unsupported('refusing to kill the SymbioLink server itself')
            if proc_base(full) in CORE_PROCS and not force:
                raise Unsupported('%s is a core system process (use force)' % full)
            targets.append(full)
        if not targets:
            raise Unsupported('no running process matches')
        killed = []
        for full in targets:
            rc = self.platform.kill_proc(full)
            if rc != 0:
                raise Unsupported('kill %s failed: %s' % (full, error_text(rc)))
            killed.append(full)
        return {'ok': True, 'killed': killed}, None

    # ------------------------------------------------------------------ sys
    def sys_reboot(self, args):
        raise Unsupported('reboot not available: ' + REBOOT_REASON)

    def bootstart_state(self):
        if os.path.exists(BOOT_OFF_FLAG):
            return {'state': 'ok', 'enabled': False,
                    'detail': 'off (%s exists)' % BOOT_OFF_FLAG}
        return {'state': 'ok', 'enabled': True,
                'detail': 'starts at boot (startup list [e7a3d601].rsc); '
                          'needs install to C:'}

    def sys_bootstart(self, args):
        if args.has_key('enable'):
            if args.get('enable'):
                if os.path.exists(BOOT_OFF_FLAG):
                    os.remove(BOOT_OFF_FLAG)
            else:
                fh = open(BOOT_OFF_FLAG, 'w')
                fh.write('SymbioLink: delete this file to start at boot again\n')
                fh.close()
        st = self.bootstart_state()
        return {'ok': True, 'enabled': st['enabled'], 'detail': st['detail']}, None

    # ------------------------------------------------------------- Wi-Fi AP
    def net_ap(self, args):
        """List access points; with id/name, remember one. It is used from
        the next app start: switching the default access point while the
        server's sockets are open killed the app on an N82 (0.6.0, menu
        Options > Wi-Fi network), so it is never applied live."""
        aps = list_access_points()
        want = args.get('id')
        name = args.get('name')
        if args.get('clear'):
            if os.path.exists(AP_FILE):
                os.remove(AP_FILE)
            return {'ok': True, 'saved': None, 'aps': aps}, None
        if want is None and name:
            for ap in aps:
                if ap['name'].lower() == name.lower():
                    want = ap['id']
            if want is None:
                raise Unsupported('no access point named %r' % name)
        if want is not None:
            save_ap(int(want))
            return {'ok': True, 'saved': saved_ap(), 'aps': aps,
                    'applies': 'after a restart of the app'}, None
        return {'ok': True, 'saved': saved_ap(), 'aps': aps}, None

    # ----------------------------------------------------------------- logs
    def log_read(self, args):
        path = str(args.get('path') or '')
        if not path:
            raise Unsupported('log.read needs a path')
        try:
            offset = int(args.get('offset') or 0)
        except:
            offset = 0
        try:
            limit = int(args.get('max') or LOG_READ_MAX)
        except:
            limit = LOG_READ_MAX
        if limit <= 0 or limit > LOG_READ_MAX:
            limit = LOG_READ_MAX
        try:
            total = os.path.getsize(path)
        except:
            raise Unsupported('no such file: %s' % path)
        if offset < 0:
            offset = total + offset
            if offset < 0:
                offset = 0
        if offset > total:
            # the file was truncated or recreated: start over
            offset = 0
        data = ''
        if offset < total:
            fh = open(path, 'rb')
            try:
                fh.seek(offset)
                data = fh.read(limit)
            finally:
                fh.close()
        return ({'ok': True, 'path': path, 'offset': offset + len(data),
                 'start': offset, 'size': len(data), 'file_size': total}, data)

    def log_list(self, args):
        out = []
        for folder in LOG_DIRS:
            try:
                names = os.listdir(folder)
            except:
                continue
            names.sort()
            for name in names:
                if name.lower()[-8:] != '_log.txt':
                    continue
                full = folder + name
                out.append({'path': full, 'size': _size_of(full)})
        return {'ok': True, 'logs': out}, None

    # ------------------------------------------------------------------ meta
    def caps(self, args):
        caps = {'screen': self.platform.screen_capability(),
                'input': self._input_capability(),
                'apps': self._native_cap('apps', None,
                                         'RApaLsSession GetAllApps/StartApp'),
                'processes': self._native_cap('procs', None, 'TFindProcess'),
                'kill': self._native_cap('kill_proc', 'PowerMgmt',
                                         'RProcess::Kill (PowerMgmt)'),
                'install': self._native_cap('install', 'TrustedUI',
                                            'SwiUI::RSWInstSilentLauncher (TrustedUI)'),
                'reboot': {'state': 'unsupported', 'detail': REBOOT_REASON},
                'logs': {'state': 'ok', 'detail': 'log.read / log.list'},
                'bootstart': self.bootstart_state(),
                'fs': {'state': 'ok', 'detail': 'os module'},
                'battery': self.platform.battery_capability()}
        try:
            caps.update(self.feature_caps())
            caps['clipboard'] = self.clip_caps()
        except Exception, e:
            caps['features'] = {'state': 'unsupported', 'detail': str(e)}
        caps.update(self.platform.extra_capabilities())
        if self.link_caps is not None:
            try:
                caps.update(self.link_caps())   # linkserver: auth, tunnels, bluetooth
            except Exception:
                pass
        return {'caps': caps}, None

    def _input_capability(self):
        try:
            cap = self.platform.input_capability()
        except Exception, e:
            cap = {'state': 'unsupported', 'detail': str(e)}
        cap['keys'] = self.key_names()
        cap['text'] = cap.get('state') == 'ok'
        touch = {'state': 'unsupported', 'detail': 'platform has no touch support'}
        f = getattr(self.platform, 'touch_capability', None)
        if f is not None:
            try:
                touch = f()
            except Exception, e:
                touch = {'state': 'unsupported', 'detail': str(e)}
        cap['touch'] = touch.get('state') == 'ok'
        cap['touch_detail'] = touch
        return cap

    def key_names(self):
        """The keys this phone physically has (device profile); input.key
        still accepts every name in KEYS."""
        keys = KEYS
        dev = getattr(self.platform, 'device', None)
        if dev is not None and getattr(dev, 'keys', None):
            keys = dev.keys
        names = keys.keys()
        names.sort()
        return names

    def hello(self, args):
        info = self.platform.info()
        caps = self.caps({})[0]['caps']
        return ({'ok': True, 'proto': 1, 'server': self.server_version,
                 'device': info, 'caps': caps}, None)

    def info(self, args):
        out = self.platform.info()
        up = -1
        try:
            up = int(self.platform.uptime_s())
        except:
            up = -1
        out['uptime_s'] = up
        out['started_at_boot'] = (self.start_uptime >= 0 and
                                  self.start_uptime < BOOT_WINDOW_S)
        return out, None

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
        if len(data) > FRAME_LIMIT:
            # a big screen (360x640) at the default quality can pass one
            # SL/1 payload: re-encode at a quality that fits
            data, width, height, q = self.encode_frame(85)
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
        fmt = self.stream_format(args.get('format'))
        mime = 'image/jpeg'
        if fmt == 'rgb565z':
            mime = 'application/x-symbiolink-rgb565z'
        return ({'ok': True, 'mime': mime, 'format': fmt,
                 'quality': self._quality(args),
                 'interval_ms': interval, 'max_frames': max_frames,
                 'source': self.platform.screen_source()}, None)

    def screen_formats(self):
        f = getattr(self.platform, 'screen_formats', None)
        if f is None:
            return ['jpeg']
        try:
            return f()
        except Exception:
            return ['jpeg']

    def stream_format(self, wanted):
        """The stream format to use: the requested one when this phone has it,
        else jpeg (the client falls back on the 'format' in the reply)."""
        wanted = str(wanted or 'jpeg')
        if wanted in self.screen_formats():
            return wanted
        return 'jpeg'

    def encode_delta(self, full):
        """rgb565z: list of DATA payloads, [] when the screen is unchanged."""
        return self.platform.screen_delta(full)

    def stream_stopped(self):
        f = getattr(self.platform, 'delta_free', None)
        if f is not None:
            f()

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

    def _point(self, args, xk, yk):
        try:
            return int(args.get(xk)), int(args.get(yk))
        except:
            raise Unsupported('%s and %s must be integers (screen pixels)' % (xk, yk))

    def _touch_ready(self):
        f = getattr(self.platform, 'inject_pointer', None)
        if f is None:
            raise Unsupported('touch input is not available on this platform')
        cap = self.platform.touch_capability()
        if cap.get('state') != 'ok':
            raise Unsupported('touch input %s: %s' % (cap.get('state'), cap.get('detail')))
        return f

    def input_touch(self, args):
        """One pointer event: action down / move / up at x, y."""
        action = str(args.get('action') or '')
        if not TOUCH_ACTIONS.has_key(action):
            raise Unsupported('unknown touch action %r (down, move, up)' % action)
        x, y = self._point(args, 'x', 'y')
        self._touch_ready()(x, y, TOUCH_ACTIONS[action])
        return {'ok': True, 'action': action, 'x': x, 'y': y}, None

    def input_tap(self, args):
        x, y = self._point(args, 'x', 'y')
        inject = self._touch_ready()
        inject(x, y, 0)
        inject(x, y, 2)
        return {'ok': True, 'x': x, 'y': y}, None

    def input_swipe(self, args):
        """Down at (x1, y1), moves to (x2, y2) over duration_ms, up. The
        same point twice with a duration is a long press (adb input swipe)."""
        x1, y1 = self._point(args, 'x1', 'y1')
        x2, y2 = self._point(args, 'x2', 'y2')
        try:
            ms = int(args.get('duration_ms') or 300)
        except:
            ms = 300
        if ms < 0:
            ms = 0
        if ms > SWIPE_MAX_MS:
            ms = SWIPE_MAX_MS
        inject = self._touch_ready()
        steps = ms / SWIPE_STEP_MS
        if steps < 1:
            steps = 1
        inject(x1, y1, 0)
        try:
            i = 1
            while i <= steps:
                time.sleep(float(ms) / steps / 1000.0)
                if x1 != x2 or y1 != y2:
                    inject(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, 1)
                i = i + 1
        finally:
            inject(x2, y2, 2)
        return {'ok': True, 'x1': x1, 'y1': y1, 'x2': x2, 'y2': y2,
                'duration_ms': ms}, None

    def input_text(self, args):
        text = args.get('text') or u''
        if len(text) > 256:
            raise Unsupported('text too long (max 256 characters)')
        # Touch phones (Belle virtual keypad): the editor's multi-tap FEP turns
        # a bare '8' into 't'. A long press of the digit key types the digit.
        longdigit = False
        f = getattr(self.platform, 'touch_capability', None)
        if f is not None:
            try:
                longdigit = f().get('state') == 'ok'
            except Exception:
                longdigit = False
        for ch in text:
            if longdigit and ch in u'0123456789' and ch in KEYS:
                scan = KEYS[ch][0]
                self.platform.inject_key(scan, KEY_ACTIONS['down'])
                time.sleep(1.0)
                self.platform.inject_key(scan, KEY_ACTIONS['up'])
                time.sleep(0.1)
            else:
                self.platform.send_char(ord(ch))
        return {'ok': True, 'sent': len(text)}, None

    # -------------------------------------------------------------- dispatch
    OPS = ('caps', 'hello', 'info', 'battery', 'fs.list', 'fs.read', 'fs.write',
           'fs.write.end', 'fs.mkdir', 'fs.rm', 'screen.capture', 'screen.frame',
           'screen.stream', 'input.key', 'input.text',
           'input.touch', 'input.tap', 'input.swipe',
           'pkg.install', 'pkg.uninstall', 'app.list', 'app.start',
           'proc.list', 'proc.kill', 'sys.reboot', 'sys.bootstart', 'net.ap',
           'log.read', 'log.list') + features.Features.FEATURE_OPS + \
        clipboard.Clipboard.CLIP_OPS

    def dispatch(self, op, args):
        if op not in self.OPS:
            raise Unsupported('unknown op %r' % op)
        return getattr(self, op.replace('.', '_'))(args)
