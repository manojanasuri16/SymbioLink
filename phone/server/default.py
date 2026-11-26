# SymbianBridge starter, installed as default.py by scripts/build_sis.sh.
#
# Deliberately tiny: it finds the app folder, then imports sbserver.py and
# shows any load error on screen and in a log instead of the app silently
# not opening. Python 2.2 compatible.

import os
import sys
import appuifw

UID = 'e7a3d601'


def log(msg):
    for base in ['E:\\', 'C:\\Data\\', 'C:\\']:
        try:
            fh = open(base + 'symbridge_log.txt', 'a')
            fh.write(msg + '\n')
            fh.close()
            return
        except:
            pass


log('')
log('== starter running, python ' + sys.version.split(' ')[0])

here = None
for drive in ['C', 'E']:
    folder = drive + ':\\private\\' + UID + '\\'
    if os.path.exists(folder + 'sbserver.py'):
        here = folder
        if folder not in sys.path:
            sys.path.insert(0, folder)
log('starter: app folder ' + str(here))

for extra in ['platforms', 'devices', 'native']:
    for drive in ['C', 'E']:
        folder = drive + ':\\private\\' + UID + '\\' + extra + '\\'
        if os.path.isdir(folder) and folder not in sys.path:
            sys.path.append(folder)
            break


def fail(where, exc_info):
    detail = str(exc_info[1])
    try:
        import traceback
        detail = ''.join(apply(traceback.format_exception, exc_info))
    except:
        pass
    log('LAUNCH ERROR in ' + where + ':\n' + detail)
    try:
        appuifw.note(u'SymbianBridge could not start (' + where + ')', 'error')
        appuifw.query(u'Details (also in symbridge_log.txt): ' +
                      unicode(detail[:400]), 'text')
    except:
        pass


try:
    import sbserver
    sbserver.main()
except:
    fail('sbserver', sys.exc_info())
