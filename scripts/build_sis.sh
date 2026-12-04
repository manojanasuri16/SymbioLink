#!/bin/sh
# Packages the device side into three files in src/symbiolink/data/, all
# bundled in the Python package (symdb install-app / symdb sis-path / symdb
# install). dist/ is left to `uv build` for the wheel and sdist.
#
#   SymbioLink.sis          the app package (first installs, from a memory card
#                           or install-app); same as SymbioLink-app.sis. The
#                           Python for S60 1.4.5 runtime is NOT bundled (0.6.3+):
#                           install it first, the package depends on 0x2000b1a0
#   SymbioLink-app.sis      the app package alone, no embedded packages (what
#                           a self-update hands to the updater)
#   SymbioLink-updater.sis  the updater package 0xE7A3D5F9 alone (symdb
#                           install puts it on the phone before a self-update)
#
# A self-update must never hand over a bundle that embeds the updater: the
# installer closes the running updater (the install's own client) to replace
# that package and the install aborts (0.5.1 on an N82).
#
#   sh scripts/build_native.sh      # optional: the native binaries
#   sh scripts/build_sis.sh
#
# Needs Python 2 for ensymble (PyS60 apps are packaged by a Python 2 tool). By
# default it uses the interpreter that ships with the RetroSend checkout next
# to this project; override with PY2=/path/to/python2 and
# ENSYMBLE=/path/to/ensymble.py.
#
# The package is self-signed (valid 2008-2037, so it also installs while the
# phone's clock is wrong). The Python for S60 1.4.5 runtime is a separate
# install (https://manojanasuri16.github.io/RetroArchive/sdks/pys60-runtime/).
set -e

# The PC package and the phone server must carry the same version.
PCV=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$(dirname "$0")/../src/symbiolink/__init__.py")
PHV=$(sed -n "s/^VERSION = 'symbiolink \(.*\)'/\1/p" "$(dirname "$0")/../phone/server/linkserver.py")
if [ "$PCV" != "$PHV" ]; then
    echo "version mismatch: PC $PCV, phone $PHV (bump both)" >&2
    exit 1
fi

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
APPONLY="$ROOT/src/symbiolink/data/SymbioLink-app.sis"
mkdir -p "$ROOT/build/app" "$(dirname "$OUT")" "$ROOT/cert"
rm -rf "$ROOT/build/app"
mkdir -p "$ROOT/build/app"

# Flat module set: PyS60 apps run from one directory, and every module here is
# imported by name from the starter (default.py).
cp "$ROOT"/phone/server/*.py "$ROOT/build/app/"
cp "$ROOT"/phone/platforms/s60v3.py "$ROOT/build/app/"
cp "$ROOT"/phone/devices/n79.py "$ROOT/build/app/"
# Crash-capture helper for any PyS60 app: \resource\ is on every PyS60
# app's import path (see phone/lib/symbiolink_crash.py).
mkdir -p "$ROOT/build/app/extras/resource"
cp "$ROOT"/phone/lib/symbiolink_crash.py "$ROOT/build/app/extras/resource/"

if [ -f "$CHECKER" ]; then
    echo "checking Python 2.2 syntax"
    python3 "$CHECKER" "$ROOT"/build/app/*.py
else
    echo "warning: no check_py22.py at $CHECKER, skipping the 2.2 syntax check"
fi

# Native helper: only the installer may write \sys\bin, so it goes in the SIS.
EXTRAS="--extrasdir=extras"   # always: resource/symbiolink_crash.py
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

# Background server (UID 0xE7A3D5FB): core ops in C++ while the app is closed.
# Part of the app package; the startup list below starts it at boot.
BOOT_EXE="\\sys\\bin\\SymbioLink_0x$(echo $UID_APP | sed 's/^0x//' | tr 'A-F' 'a-f').exe"
if [ -f "$ROOT/phone/native/out/symbiolinkd.exe" ]; then
    mkdir -p "$ROOT/build/app/extras/sys/bin"
    cp "$ROOT/phone/native/out/symbiolinkd.exe" "$ROOT/build/app/extras/sys/bin/"
    BOOT_EXE="\\sys\\bin\\symbiolinkd.exe"
    echo "including symbiolinkd.exe (background server, UID 0xE7A3D5FB, started at boot)"
else
    echo "note: no symbiolinkd.exe (run scripts/build_native.sh); the app starts at boot instead"
fi

# Any drive: symbiolink_rscfix.exe (UID 0xE7A3D5FA), run once by the installer,
# copies appuifw's resource file onto SymbioLink's drive. PyS60 1.4.5 loads it
# from the APP's drive, so without it SymbioLink on E: with Python on C: (or
# the other way round) closes at once. Needs an unlocked phone (Open4All).
if [ -f "$ROOT/phone/native/out/symbiolink_rscfix.exe" ]; then
    mkdir -p "$ROOT/build/app/extras/sys/bin" "$ROOT/build/app/extras/resource/symbiolink"
    cp "$ROOT/phone/native/out/symbiolink_rscfix.exe" "$ROOT/build/app/extras/sys/bin/"
    cp "$ROOT/phone/vendor/rscfix/appuifwmodule.rsc" "$ROOT/build/app/extras/resource/symbiolink/"
    EXTRAS="--extrasdir=extras"
    echo "including symbiolink_rscfix.exe (install on any drive)"
else
    echo "note: no symbiolink_rscfix.exe: SymbioLink must go on Python's drive"
fi

# Start at boot: a STARTUP_ITEM_INFO resource in the startup list import
# folder. Not ensymble's --autostart: with the default --drive=any that one
# writes "!:\sys\bin\..." literally into the resource. The path below has no
# drive letter so the loader searches \sys\bin on every drive. The installer
# only picks the resource up from the drive it lands on, so boot start is
# reliable when SymbioLink is installed to C: (symdb install --drive C).
# The app checks C:\Data\symbiolink_boot_off.txt and exits at boot when it
# exists (menu "Start at boot on/off", op sys.bootstart).
# With symbiolinkd.exe in the package the startup list names it instead of
# the app (it starts the app at boot only when C:\Data\symbiolink_boot_app.txt
# exists).
mkdir -p "$ROOT/build/app/extras/private/101f875a/import"
"$PY2" "$HERE/make_startup_rsc.py" "$ENSYMBLE" "$BOOT_EXE" \
    "$ROOT/build/app/extras/private/101f875a/import/[$(echo $UID_APP | sed 's/^0x//' | tr 'A-F' 'a-f')].rsc"
EXTRAS="--extrasdir=extras"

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
# (_symbiolink.pyd inject_key), TrustedUI for the silent installer
# (RSWInstSilentLauncher) and PowerMgmt for killing other processes. These are
# system capabilities: self-signed they install only on a patched (Open4All)
# phone or with a developer certificate. --runinstall starts the app when the
# installer finishes, so a self-update (symdb install SymbioLink.sis) comes
# back on its own.
"$PY2" "$HERE/py2sis_rscfix.py" "$(dirname "$ENSYMBLE")" \
    --uid=$UID_APP \
    --appname=SymbioLink \
    --version="$VERSION" \
    --caption=SymbioLink \
    --shortcaption=SymbioLink \
    --vendor=SymbioLink \
    --caps=NetworkServices+LocalServices+ReadUserData+WriteUserData+UserEnvironment+SwEvent+TrustedUI+PowerMgmt \
    --heapsize=4k,8M \
    --runinstall \
    $EXTRAS \
    --cert="$ROOT/cert/symbiolink_cert.pem" \
    --privkey="$ROOT/cert/symbiolink_key.pem" \
    "$ROOT/build/app" "$APPONLY" </dev/null

# symbiolink_updater.exe in its OWN package (UID 0xE7A3D5F9): the self-update
# helper must not be part of the SymbioLink package, or installing SymbioLink
# would have to replace the updater while it runs. The installer skips an
# embedded package whose version is already installed, so bump
# UPDATER_VERSION only when the updater itself changes.
UPDATER_VERSION=0.6.1
UPDATER_SIS="$ROOT/src/symbiolink/data/SymbioLink-updater.sis"
UPDATER_EXE="$ROOT/phone/native/out/symbiolink_updater.exe"
if [ -f "$UPDATER_EXE" ]; then
    rm -rf "$ROOT/build/updater"
    mkdir -p "$ROOT/build/updater/sys/bin"
    cp "$UPDATER_EXE" "$ROOT/build/updater/sys/bin/"
    "$PY2" "$ENSYMBLE" simplesis \
        --uid=0xE7A3D5F9 \
        --version="$UPDATER_VERSION" \
        --caption="SymbioLink updater" \
        --vendor=SymbioLink \
        --cert="$ROOT/cert/symbiolink_cert.pem" \
        --privkey="$ROOT/cert/symbiolink_key.pem" \
        "$ROOT/build/updater" "$UPDATER_SIS" </dev/null
    rm -f "$ROOT/build/SymbioLinkUpdater.sis" "$ROOT/build/SymbioLink-app-only.sis"
    # NOT embedded in the bundle: an embedded package becomes part of the
    # SymbioLink package, and a later app-only self-update then makes the
    # installer remove it while it runs the install (-30478 on an N82).
    # symdb install puts the updater on the phone on its own first.
    echo "including SymbioLinkUpdater.sis $UPDATER_VERSION (symbiolink_updater.exe, UID 0xE7A3D5F9)"
else
    echo "note: no symbiolink_updater.exe (run scripts/build_native.sh); no self-update helper"
    rm -f "$UPDATER_SIS"
fi

# SymbioLink.sis is the app package itself: no embedded Python runtime (the
# user installs Python for S60 1.4.5 first; py2sis declares the dependency).
cp "$APPONLY" "$OUT"

echo "built src/symbiolink/data/SymbioLink.sis (app only; needs Python for S60 1.4.5)"
echo "built src/symbiolink/data/SymbioLink-app.sis (app only, for self-updates)"
[ -f "$UPDATER_SIS" ] && echo "built src/symbiolink/data/SymbioLink-updater.sis (updater $UPDATER_VERSION)"
ls -l "$ROOT"/src/symbiolink/data/*.sis
