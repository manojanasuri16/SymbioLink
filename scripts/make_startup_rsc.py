# Writes the S60 3rd Edition startup list resource for SymbioLink:
# STRUCT STARTUP_ITEM_INFO (startupitem.rh: BYTE version, LTEXT
# executable_name, WORD recovery, LONG, BYTE, BYTE), compiled the same way as
# ensymble py2sis --autostart does it (utils/rscfile.py).
#
#   python2 scripts/make_startup_rsc.py ENSYMBLE_SRC_DIR EXE_PATH OUT.rsc
#
# Installed by the SIS to !:\private\101f875a\import\[e7a3d601].rsc; the
# Startup List Management task of the installer picks it up and the phone
# starts EXE_PATH on every boot.
import sys
import os

ens, exe, out = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(ens))))
from ensymble.utils import rscfile

rw = rscfile.RSCWriter(uid2=0, offset="    ")
res = rscfile.Resource(["BYTE", "LTEXT", "WORD", "LONG", "BYTE", "BYTE"],
                       0, exe.decode("ascii"), 0, 0, 0, 0)
rw.addresource(res)
fh = open(out, "wb")
fh.write(rw.tostring())
fh.close()
print "startup resource %s -> %s" % (out, exe)
