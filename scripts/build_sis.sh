#!/bin/sh
# Packages the device side into src/symbiolink/data/SymbioLink.sis, the copy
# bundled in the Python package (symdb install-app / symdb sis-path). dist/ is
# left to `uv build` for the wheel and sdist.
#
#   sh scripts/build_native.sh      # optional: the native _symbiolink.pyd
#   sh scripts/build_sis.sh         # -> src/symbiolink/data/SymbioLink.sis
#
# Needs Python 2 for ensymble (PyS60 apps are packaged by a Python 2 tool). By
# default it uses the interpreter that ships with the RetroSend checkout next
# to this project; override with PY2=/path/to/python2 and
# ENSYMBLE=/path/to/ensymble.py.
#
# The package is self-signed (valid 2008-2037, so it also installs while the
# phone's clock is wrong). It needs Python for S60 1.4.5 already installed on
# the phone, as every PyS60 app does.
set -e

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
SIBLING=$(cd "$ROOT/.." && pwd)

PY2=${PY2:-$SIBLING/retrosend/tools/mamba/py27/bin/python2}
ENSYMBLE=${ENSYMBLE:-$SIBLING/retrosend/tools/ensymble/src/ensymble.py}
CHECKER=${CHECKER:-$SIBLING/retrosend/pys60/tools/check_py22.py}

UID_APP=0xE7A3D601
VERSION=$(sed -n "s/^VERSION = 'symbiolink \([0-9.]*\)'.*/\1/p" \
    "$ROOT/phone/server/linkserver.py" | head -1)
[ -n "$VERSION" ] || { echo "VERSION not found in phone/server/linkserver.py" >&2; exit 1; }

[ -x "$PY2" ] || { echo "no Python 2 at $PY2 (set PY2=...)" >&2; exit 1; }
[ -f "$ENSYMBLE" ] || { echo "no ensymble at $ENSYMBLE (set ENSYMBLE=...)" >&2; exit 1; }

echo "building SymbioLink $VERSION"
OUT="$ROOT/src/symbiolink/data/SymbioLink.sis"
mkdir -p "$ROOT/build/app" "$(dirname "$OUT")" "$ROOT/cert"
rm -rf "$ROOT/build/app"
mkdir -p "$ROOT/build/app"

# Flat module set: PyS60 apps run from one directory, and every module here is
# imported by name from the starter (default.py).
cp "$ROOT"/phone/server/*.py "$ROOT/build/app/"
cp "$ROOT"/phone/platforms/s60v3.py "$ROOT/build/app/"
cp "$ROOT"/phone/devices/n79.py "$ROOT/build/app/"

if [ -f "$CHECKER" ]; then
    echo "checking Python 2.2 syntax"
    python3 "$CHECKER" "$ROOT"/build/app/*.py
else
    echo "warning: no check_py22.py at $CHECKER, skipping the 2.2 syntax check"
fi

# Native helper: only the installer may write \sys\bin, so it goes in the SIS.
EXTRAS=""
if [ -f "$ROOT/phone/native/out/_symbiolink.pyd" ]; then
    mkdir -p "$ROOT/build/app/extras/sys/bin"
    cp "$ROOT/phone/native/out/_symbiolink.pyd" "$ROOT/build/app/extras/sys/bin/"
    EXTRAS="--extrasdir=extras"
    echo "including _symbiolink.pyd (native screen capture + capability report)"
else
    echo "note: no _symbiolink.pyd (run scripts/build_native.sh); the app falls back"
    echo "      to PyS60 graphics.screenshot() and reports no capability list"
fi
if [ -f "$ROOT/phone/native/out/symbiolink_usb.exe" ]; then
    mkdir -p "$ROOT/build/app/extras/sys/bin"
    cp "$ROOT/phone/native/out/symbiolink_usb.exe" "$ROOT/build/app/extras/sys/bin/"
    EXTRAS="--extrasdir=extras"
    echo "including symbiolink_usb.exe (USB cable relay, UID 0xE7A3D5F8)"
else
    echo "note: no symbiolink_usb.exe (run scripts/build_native.sh); no USB cable transport"
fi

if [ ! -f "$ROOT/cert/symbiolink_key.pem" ]; then
    openssl req -x509 -newkey rsa:1024 -sha1 -nodes \
        -not_before 20080101000000Z -not_after 20371231000000Z \
        -subj "/CN=SymbioLink/O=SymbioLink" \
        -keyout "$ROOT/cert/symbiolink_key.pem" \
        -out "$ROOT/cert/symbiolink_cert.pem"
    openssl rsa -in "$ROOT/cert/symbiolink_key.pem" -traditional \
        -out "$ROOT/cert/symbiolink_key.pem" 2>/dev/null
fi

# Capabilities: the user-grantable set plus SwEvent for key injection
# (_symbiolink.pyd inject_key). SwEvent is a system capability: self-signed it
# installs only on a patched (Open4All) phone or with a developer certificate.
"$PY2" "$ENSYMBLE" py2sis \
    --uid=$UID_APP \
    --appname=SymbioLink \
    --version="$VERSION" \
    --caption=SymbioLink \
    --shortcaption=SymLink \
    --vendor=SymbioLink \
    --caps=NetworkServices+LocalServices+ReadUserData+WriteUserData+UserEnvironment+SwEvent \
    --heapsize=4k,8M \
    $EXTRAS \
    --cert="$ROOT/cert/symbiolink_cert.pem" \
    --privkey="$ROOT/cert/symbiolink_key.pem" \
    "$ROOT/build/app" "$OUT" </dev/null

echo "built src/symbiolink/data/SymbioLink.sis"
ls -l "$OUT"
