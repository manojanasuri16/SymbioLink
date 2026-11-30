# Feature ops (0.6): events (new SMS, missed calls), SMS, contacts, a Python
# REPL, camera, microphone recording. Mixed into handlers.Handlers.
#
# Plain Python 2.2 (PyS60 1.4.5). Every PyS60 module is looked up through
# self.fmod(name) so the PC tests can hand in fakes (self.fmods); on the phone
# it is a normal import. A missing module turns into Unsupported with a reason.

import os
import sys
import time

CRASH_LOG = 'E:\\symbiolink_crash_log.txt'
REC_PATH = 'C:\\Data\\symbiolink_rec.wav'
SNAP_PATH = 'C:\\Data\\symbiolink_snap.jpg'
IMPORT_VCF = 'C:\\Data\\symbiolink_import.vcf'
EVENT_QUEUE_MAX = 50
MISSED_POLL_S = 10.0
PY_OUT_MAX = 32768
SMS_LIMIT_MAX = 500

SMS_FOLDERS = {'inbox': 'EInbox', 'sent': 'ESent', 'outbox': 'EOutbox',
               'draft': 'EDraft'}
NUMBER_FIELDS = ('mobile_number', 'phone_number', 'fax_number', 'pager_number')


class FeatureError(Exception):
    pass


class _Capture(object):
    def __init__(self):
        self.parts = []

    def write(self, text):
        self.parts.append(text)

    def flush(self):
        pass

    def text(self):
        out = []
        for p in self.parts:
            if type(p) is type(u''):
                p = p.encode('utf-8')
            out.append(str(p))
        return ''.join(out)


def _u(value):
    if value is None:
        return u''
    if type(value) is type(u''):
        return value
    try:
        return unicode(str(value), 'utf-8')
    except:
        return unicode(repr(value))


def _clip(text, limit):
    if len(text) > limit:
        return text[:limit] + '\n...[truncated]'
    return text


class Features(object):
    fmods = None        # tests: {'inbox': fake, ...}
    event_push = None   # set by linkserver: push(seq, obj) -> DATA frame
    event_conn = None   # set by linkserver: () -> current connection object

    # ------------------------------------------------------------- helpers
    def fmod(self, name):
        if self.fmods is not None:
            if self.fmods.has_key(name):
                return self.fmods[name]
            raise self._unsup(name, 'module not available')
        try:
            return __import__(name)
        except Exception, e:
            raise self._unsup(name, str(e))

    def _unsup(self, name, why):
        import handlers
        return handlers.Unsupported('PyS60 module %s: %s' % (name, why))

    def _fail(self, text):
        import handlers
        return handlers.Unsupported(text)

    def _fstate(self):
        st = getattr(self, '_feat', None)
        if st is None:
            st = {'queue': [], 'sub_seq': None, 'sub_conn': None,
                  'inbox': None, 'missed_last': None, 'missed_timer': None,
                  'watching': 0, 'ns': None, 'rec': None, 'rec_timer': None,
                  'watch_errors': []}
            self._feat = st
        return st

    def _mod_state(self, name, what):
        try:
            self.fmod(name)
            return {'state': 'ok', 'detail': what}
        except Exception, e:
            return {'state': 'unsupported', 'detail': str(e)}

    def feature_caps(self):
        """Merged into caps by Handlers.caps."""
        cam = self._mod_state('_camera', 'camera.take_photo (camera.snap)')
        if cam['state'] == 'ok' and self.fmods is None:
            cam['state'] = 'unverified'
            cam['detail'] = 'camera module present; opened only on camera.snap'
        caps = {
            'events': self._events_cap(),
            'sms': self._mod_state('inbox', 'inbox.Inbox (sms.list)'),
            'sms_send': self._mod_state('messaging', 'messaging.sms_send (sms.send)'),
            'contacts': self._mod_state('contacts', 'contacts.open (vCard export/import)'),
            'calllog': self._mod_state('logs', 'logs.calls (missed-call events)'),
            'camera': cam,
            'audio': self._mod_state('audio', 'audio.Sound.record to a file (no live stream)'),
            'py': {'state': 'ok', 'detail': 'py.exec in a persistent namespace'},
            'crashlog': {'state': 'ok', 'detail':
                         'apps that import symbiolink_crash log tracebacks to %s'
                         % CRASH_LOG},
        }
        return caps

    def _events_cap(self):
        have = []
        missing = []
        for name, what in (('inbox', 'sms'), ('logs', 'missed_call')):
            try:
                self.fmod(name)
                have.append(what)
            except Exception, e:
                missing.append('%s (%s)' % (what, str(e)))
        if not have:
            return {'state': 'unsupported', 'detail': 'no inbox/logs module: ' +
                    ', '.join(missing)}
        cap = {'state': 'ok', 'detail': 'events.subscribe / events.poll',
               'kinds': have}
        if missing:
            cap['state'] = 'degraded'
            cap['detail'] = cap['detail'] + '; missing ' + ', '.join(missing)
        return cap

    def _timer(self):
        return self.fmod('e32').Ao_timer()

    # -------------------------------------------------------------- events
    def _emit(self, event):
        st = self._fstate()
        event['ts'] = int(time.time())
        st['queue'].append(event)
        if len(st['queue']) > EVENT_QUEUE_MAX:
            del st['queue'][0]
        seq = st['sub_seq']
        if seq is None or self.event_push is None:
            return
        if self.event_conn is not None:
            try:
                now = self.event_conn()
            except:
                now = None
            if now is None or now is not st['sub_conn']:
                st['sub_seq'] = None    # the subscriber went away
                return
        try:
            self.event_push(seq, event)
        except:
            pass

    def _start_watchers(self):
        st = self._fstate()
        if st['watching']:
            return
        st['watching'] = 1
        try:
            inbox = self.fmod('inbox')
            box = inbox.Inbox()
            box.bind(self._on_sms)
            st['inbox'] = box   # keep referenced or the binding dies
        except Exception, e:
            st['watch_errors'].append('sms: %s' % str(e))
        try:
            self.fmod('logs')
            st['missed_last'] = self._missed_newest()
            st['missed_timer'] = self._timer()
            st['missed_timer'].after(MISSED_POLL_S, self._poll_missed)
        except Exception, e:
            st['watch_errors'].append('missed_call: %s' % str(e))

    def _on_sms(self, msg_id):
        ev = {'type': 'sms', 'id': msg_id}
        try:
            box = self._fstate()['inbox']
            ev['from'] = _u(box.address(msg_id))
            ev['text'] = _u(box.content(msg_id))
            ev['time'] = int(box.time(msg_id))
        except Exception, e:
            ev['error'] = str(e)
        self._emit(ev)

    def _missed_list(self):
        return self.fmod('logs').calls(mode='missed')

    def _missed_newest(self):
        best = None
        for entry in self._missed_list():
            t = entry.get('time') or 0
            if best is None or t > best:
                best = t
        return best

    def _poll_missed(self):
        st = self._fstate()
        try:
            last = st['missed_last']
            newest = last
            fresh = []
            for entry in self._missed_list():
                t = entry.get('time') or 0
                if last is None or t > last:
                    fresh.append(entry)
                if newest is None or t > newest:
                    newest = t
            st['missed_last'] = newest
            for entry in fresh:
                self._emit({'type': 'missed_call',
                            'number': _u(entry.get('number')),
                            'name': _u(entry.get('name')),
                            'time': int(entry.get('time') or 0)})
        except:
            pass
        try:
            st['missed_timer'].after(MISSED_POLL_S, self._poll_missed)
        except:
            pass

    def events_subscribe(self, args):
        st = self._fstate()
        self._start_watchers()
        # The server sends RES first, then DATA frames with this request's seq.
        seq = args.get('_seq')
        st['sub_seq'] = seq
        st['sub_conn'] = None
        if self.event_conn is not None:
            try:
                st['sub_conn'] = self.event_conn()
            except:
                st['sub_conn'] = None
        pending = st['queue'][:]
        return {'ok': True, 'push': self.event_push is not None and seq is not None,
                'pending': pending, 'errors': st['watch_errors']}, None

    def events_unsubscribe(self, args):
        self._fstate()['sub_seq'] = None
        return {'ok': True}, None

    def events_poll(self, args):
        st = self._fstate()
        self._start_watchers()
        out = st['queue'][:]
        if args.get('clear', 1):
            del st['queue'][:]
        return {'ok': True, 'events': out, 'errors': st['watch_errors']}, None

    # ----------------------------------------------------------------- sms
    def sms_list(self, args):
        inbox = self.fmod('inbox')
        folder = str(args.get('folder') or 'inbox').lower()
        if not SMS_FOLDERS.has_key(folder):
            raise self._fail('folder must be one of: %s' %
                             ', '.join(SMS_FOLDERS.keys()))
        try:
            limit = int(args.get('limit') or 50)
        except:
            limit = 50
        if limit <= 0 or limit > SMS_LIMIT_MAX:
            limit = SMS_LIMIT_MAX
        box = inbox.Inbox(getattr(inbox, SMS_FOLDERS[folder]))
        rows = []
        for mid in box.sms_messages():
            try:
                t = int(box.time(mid))
            except:
                t = 0
            rows.append((t, mid))
        rows.sort()
        rows.reverse()
        total = len(rows)
        out = []
        for t, mid in rows[:limit]:
            item = {'id': mid, 'time': t}
            try:
                item['address'] = _u(box.address(mid))
                item['text'] = _u(box.content(mid))
            except Exception, e:
                item['error'] = str(e)
            if folder == 'inbox':
                try:
                    item['unread'] = box.unread(mid) and True or False
                except:
                    pass
            out.append(item)
        return {'ok': True, 'folder': folder, 'total': total,
                'messages': out}, None

    def sms_send(self, args):
        number = str(args.get('number') or '').strip()
        text = args.get('text') or u''
        if not args.get('confirm'):
            raise self._fail('sms.send needs confirm=true (symdb sms send --yes)')
        if not number:
            raise self._fail('sms.send needs a number')
        for ch in number:
            if ch not in '+0123456789':
                raise self._fail('bad number %r' % number)
        if not text:
            raise self._fail('sms.send needs text')
        messaging = self.fmod('messaging')
        try:
            messaging.sms_send(number, _u(text))
        except Exception, e:
            raise self._fail('sending failed: %s' % str(e))
        return {'ok': True, 'number': number, 'length': len(text)}, None

    # ------------------------------------------------------------ contacts
    def _contacts_db(self):
        return self.fmod('contacts').open()

    def contacts_list(self, args):
        db = self._contacts_db()
        out = []
        for cid in db.keys():
            try:
                c = db[cid]
            except:
                continue
            nums = []
            for ftype in NUMBER_FIELDS:
                try:
                    for f in c.find(ftype):
                        nums.append(_u(f.value))
                except:
                    pass
            out.append({'id': cid, 'name': _u(getattr(c, 'title', u'')),
                        'numbers': nums})
        return {'ok': True, 'count': len(out), 'contacts': out}, None

    def contacts_export(self, args):
        db = self._contacts_db()
        ids = db.keys()
        if not ids:
            data = ''
        else:
            data = db.export_vcards(tuple(ids))
        if type(data) is type(u''):
            data = data.encode('utf-8')
        return {'ok': True, 'count': len(ids), 'size': len(data),
                'mime': 'text/vcard'}, data

    def contacts_import(self, args):
        path = str(args.get('path') or IMPORT_VCF)
        try:
            fh = open(path, 'rb')
            try:
                data = fh.read()
            finally:
                fh.close()
        except Exception, e:
            raise self._fail('cannot read %s: %s' % (path, str(e)))
        db = self._contacts_db()
        try:
            added = db.import_vcards(data)
        except Exception, e:
            raise self._fail('import failed: %s' % str(e))
        try:
            n = len(added)
        except:
            n = -1
        if args.get('remove'):
            try:
                os.remove(path)
            except:
                pass
        return {'ok': True, 'imported': n, 'path': path}, None

    # ------------------------------------------------------------ py shell
    def py_exec(self, args):
        st = self._fstate()
        if st['ns'] is None or args.get('reset'):
            st['ns'] = {'__name__': '__symdb__'}
        ns = st['ns']
        src = args.get('code') or ''
        if type(src) is type(u''):
            src = src.encode('utf-8')
        src = src.replace('\r\n', '\n')
        code = None
        mode = 'exec'
        try:
            code = compile(src, '<symdb>', 'eval')
            mode = 'eval'
        except SyntaxError:
            try:
                code = compile(src + '\n', '<symdb>', 'exec')
            except SyntaxError, e:
                return {'ok': False, 'mode': 'exec', 'out': '',
                        'error': 'SyntaxError: %s' % str(e)}, None
        cap = _Capture()
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = cap
        sys.stderr = cap
        result = None
        error = None
        try:
            try:
                if mode == 'eval':
                    value = eval(code, ns)
                    if value is not None:
                        result = repr(value)
                        ns['_'] = value
                else:
                    eval(code, ns)
            except:
                import traceback
                error = ''.join(traceback.format_exception(
                    sys.exc_info()[0], sys.exc_info()[1], sys.exc_info()[2]))
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        out = {'ok': error is None, 'mode': mode,
               'out': _clip(cap.text(), PY_OUT_MAX)}
        if result is not None:
            out['result'] = _clip(result, PY_OUT_MAX)
        if error is not None:
            out['error'] = _clip(error, PY_OUT_MAX)
        return out, None

    # -------------------------------------------------------------- camera
    def camera_snap(self, args):
        camera = self.fmod('camera')
        size = args.get('size')
        try:
            if size:
                size = (int(size[0]), int(size[1]))
            else:
                size = (640, 480)
        except:
            raise self._fail('size must be [width, height]')
        try:
            quality = int(args.get('quality') or 75)
        except:
            quality = 75
        try:
            sizes = camera.image_sizes()
        except:
            sizes = []
        if sizes and size not in sizes:
            raise self._fail('size %dx%d not offered; sizes: %s' % (
                size[0], size[1],
                ', '.join(['%dx%d' % (s[0], s[1]) for s in sizes])))
        try:
            img = camera.take_photo(size=size,
                                    position=int(args.get('position') or 0))
        except Exception, e:
            raise self._fail('take_photo failed: %s' % str(e))
        path = SNAP_PATH
        try:
            img.save(path, quality=quality)
        except Exception, e:
            raise self._fail('cannot save the photo: %s' % str(e))
        try:
            camera.release()
        except:
            pass
        fh = open(path, 'rb')
        try:
            data = fh.read()
        finally:
            fh.close()
        try:
            os.remove(path)
        except:
            pass
        return {'ok': True, 'mime': 'image/jpeg', 'width': size[0],
                'height': size[1], 'size': len(data)}, data

    # --------------------------------------------------------------- audio
    def audio_record(self, args):
        st = self._fstate()
        if st['rec'] is not None:
            raise self._fail('a recording is already running')
        try:
            seconds = float(args.get('seconds') or 5)
        except:
            seconds = 5.0
        if seconds <= 0 or seconds > 600:
            raise self._fail('seconds must be 0-600')
        path = str(args.get('path') or REC_PATH)
        audio = self.fmod('audio')
        try:
            os.remove(path)
        except:
            pass
        try:
            snd = audio.Sound.open(_u(path))
            snd.record()
        except Exception, e:
            raise self._fail('recording failed: %s' % str(e))
        st['rec'] = {'sound': snd, 'path': path, 'started': time.time(),
                     'seconds': seconds}
        timer = self._timer()
        timer.after(seconds, self._rec_stop)
        st['rec_timer'] = timer
        return {'ok': True, 'path': path, 'seconds': seconds}, None

    def _rec_stop(self):
        st = self._fstate()
        rec, st['rec'] = st['rec'], None
        st['rec_timer'] = None
        if rec is None:
            return None
        try:
            rec['sound'].stop()
        except:
            pass
        try:
            rec['sound'].close()
        except:
            pass
        st['rec_done'] = rec['path']
        return rec

    def audio_stop(self, args):
        st = self._fstate()
        if st['rec_timer'] is not None:
            try:
                st['rec_timer'].cancel()
            except:
                pass
        rec = self._rec_stop()
        return {'ok': True, 'stopped': rec is not None}, None

    def audio_status(self, args):
        st = self._fstate()
        rec = st['rec']
        out = {'ok': True, 'recording': rec is not None}
        path = st.get('rec_done')
        if rec is not None:
            out['elapsed'] = time.time() - rec['started']
            out['path'] = rec['path']
        elif path:
            out['path'] = path
            try:
                out['size'] = os.path.getsize(path)
            except:
                out['size'] = 0
        return out, None

    FEATURE_OPS = ('events.subscribe', 'events.unsubscribe', 'events.poll',
                   'sms.list', 'sms.send', 'contacts.list', 'contacts.export',
                   'contacts.import', 'py.exec', 'camera.snap', 'audio.record',
                   'audio.stop', 'audio.status')
