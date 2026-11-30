# SymbioLink starter, installed as default.py by scripts/build_sis.sh.
#
# Deliberately tiny: it finds the app folder, then imports linkserver.py and
# shows any load error on screen and in a log instead of the app silently
# not opening. Python 2.2 compatible.

import os
import sys
import appuifw

UID = 'e7a3d601'


def log(msg):
    for base in ['E:\\', 'C:\\Data\\', 'C:\\']:
        try:
            fh = open(base + 'symbiolink_log.txt', 'a')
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
    if os.path.exists(folder + 'linkserver.py'):
        here = folder
        if folder not in sys.path:
            sys.path.insert(0, folder)
log('starter: app folder ' + str(here))
# Developer override: newer .py files in C:\Data\symbiolink\dev\ win
# (installed files are read-only), so fixes can be pushed over the bridge.
# Only active when the folder holds a file named ENABLED, so a leftover dev
# copy can never shadow a newer installed version.
DEV = 'C:\\Data\\symbiolink\\dev\\'
# Files pushed while the app runs land in DEV\incoming\ (the running copy
# is locked); move them into place before anything is imported.
INCOMING = DEV + 'incoming\\'
DEV_ON = os.path.exists(DEV + 'ENABLED')
if DEV_ON and os.path.isdir(INCOMING):
    for name in os.listdir(INCOMING):
        try:
            data = open(INCOMING + name, 'rb').read()
            fh = open(DEV + name, 'wb')
            fh.write(data)
            fh.close()
            os.remove(INCOMING + name)
            log('starter: updated dev file ' + name)
        except:
            log('starter: could not update dev file ' + name + ': ' + str(sys.exc_info()[1]))
if DEV_ON:
    sys.path.insert(0, DEV)
    log('starter: dev override folder active: ' + DEV)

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
        appuifw.note(u'SymbioLink could not start (' + where + ')', 'error')
        appuifw.query(u'Details (also in symbiolink_log.txt): ' +
                      unicode(detail[:400]), 'text')
    except:
        pass


try:
    import linkserver
    # Importing linkserver already runs it (module level _APP = main()) and
    # returns only when the app exits. Calling main() again here started a
    # second server in the same process after every exit: on a self-update
    # it restarted symbiolinkd and the relay under the updater (0.6.0).
    if getattr(linkserver, '_APP', None) is None:
        linkserver.main()
except:
    fail('linkserver', sys.exc_info())
