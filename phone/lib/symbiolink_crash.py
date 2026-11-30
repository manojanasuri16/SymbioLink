# symbiolink_crash: crash capture for PyS60 apps (Python 2.2, PyS60 1.4.5).
#
# The SymbioLink SIS installs this module to \resource\, which is on every
# PyS60 app's import path. An app opts in with two lines at the top:
#
#     import symbiolink_crash
#     symbiolink_crash.install(u'MyApp')
#
# From then on any uncaught exception (including ones raised in appuifw menu
# and key callbacks, which PyS60 reports through sys.excepthook) is appended
# to E:\symbiolink_crash_log.txt (C:\Data\ when there is no memory card) with a
# timestamp and the app name, then shown as usual. `symdb logcat` shows that
# file by default.
#
# Not captured: crashes of apps that do not import this module, native
# panics (KERN-EXEC etc.), and errors the app catches itself. For those, wrap
# code with symbiolink_crash.guard(func) or call symbiolink_crash.log_exc().

import sys
import time

PATHS = ['E:\\symbiolink_crash_log.txt', 'C:\\Data\\symbiolink_crash_log.txt']
MAX_SIZE = 262144

_app = ['python']
_old_hook = [None]


def _stamp():
    t = time.localtime(time.time())
    return '%04d-%02d-%02d %02d:%02d:%02d' % (t[0], t[1], t[2], t[3], t[4], t[5])


def write(text):
    """Append text to the crash log; returns the path used or None."""
    if type(text) is type(u''):
        text = text.encode('utf-8')
    for path in PATHS:
        try:
            mode = 'a'
            try:
                import os
                if os.path.getsize(path) > MAX_SIZE:
                    mode = 'w'   # keep the file small: start over
            except:
                pass
            fh = open(path, mode)
            try:
                fh.write(text)
            finally:
                fh.close()
            return path
        except:
            continue
    return None


def format_exc(etype, value, tb):
    import traceback
    return ''.join(traceback.format_exception(etype, value, tb))


def log_exc(where=None):
    """Log the exception being handled now (call from an except: block)."""
    info = sys.exc_info()
    _log(info[0], info[1], info[2], where)


def _log(etype, value, tb, where=None):
    head = '--- %s %s crash' % (_stamp(), _app[0])
    if where:
        head = head + ' in %s' % where
    try:
        body = format_exc(etype, value, tb)
    except:
        body = '%s: %s\n' % (etype, value)
    write(head + '\n' + body)


def _hook(etype, value, tb):
    try:
        _log(etype, value, tb)
    except:
        pass
    old = _old_hook[0]
    if old is not None:
        try:
            old(etype, value, tb)
            return
        except:
            pass
    try:
        sys.__excepthook__(etype, value, tb)
    except:
        pass


def install(app=None):
    if app:
        if type(app) is type(u''):
            app = app.encode('utf-8')
        _app[0] = str(app)
    if sys.excepthook is not _hook:
        _old_hook[0] = sys.excepthook
        sys.excepthook = _hook


def guard(func, where=None):
    """Wrap a callback so its exception is logged, then re-raised."""
    def wrapped(*args, **kw):
        try:
            return func(*args, **kw)
        except SystemExit:
            raise
        except:
            log_exc(where or getattr(func, '__name__', None))
            raise
    return wrapped


def run(func, *args):
    """Run the app's main function; an escaping exception is logged."""
    try:
        return func(*args)
    except SystemExit:
        raise
    except:
        log_exc('main')
        raise
