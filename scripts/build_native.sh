#!/bin/sh
# Builds phone/native/_symbiolink into phone/native/out/_symbiolink.pyd and
# phone/native/symbiolink_usb into phone/native/out/symbiolink_usb.exe and
# phone/native/symbiolink_updater into phone/native/out/symbiolink_updater.exe with the
# GnuPoc S60 3rd Edition FP2 toolchain (CodeSourcery GCCE 3.4.3 + S60 3.2 SDK).
#
#   sh scripts/build_native.sh
#   SYMBIAN_SDK=/path/to/symbian-s60v3-toolchain sh scripts/build_native.sh
#
# A .pyd is only useful on the phone when it is installed through the SIS (only
# the installer can write C:\sys\bin); scripts/build_sis.sh puts it there.
set -e

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
S=${SYMBIAN_SDK:-$ROOT/../symbian-s60v3-toolchain}

if [ ! -x "$S/csl-gcc/bin/arm-none-symbianelf-gcc" ]; then
    echo "no Symbian toolchain at $S" >&2
    echo "set SYMBIAN_SDK to a symbian-s60v3-toolchain checkout" >&2
    exit 1
fi

export EPOCROOT="$S/s60_32/"          # the trailing slash matters
export PATH="$S/gnupoc-bin:$S/csl-gcc/bin:$PATH"

mkdir -p "$ROOT/phone/native/out"

# SW Installer Launcher API (RSWInstSilentLauncher): the headers ship only in
# the S60 3.2 API Plug-In Pack, not in the base SDKs. Unpack them next to the
# module (git-ignored). Only the headers are used: swinstcli.dll is loaded by
# ordinal at run time, so no import library is needed.
SWZIP=${SWINST_ZIP:-}
for z in "$S/apipack/SWInstallerLauncherAPI.zip" \
         "$ROOT/../symbian-sdk/apipack/SWInstallerLauncherAPI.zip"; do
    [ -z "$SWZIP" ] && [ -f "$z" ] && SWZIP=$z
done
[ -n "$SWZIP" ] || { echo "SWInstallerLauncherAPI.zip not found (set SWINST_ZIP)" >&2; exit 1; }
SWDIR="$ROOT/phone/native/_symbiolink/swinst"
SWTMP="$ROOT/build/swinst-unpack"
rm -rf "$SWTMP"; mkdir -p "$SWTMP" "$SWDIR"
unzip -q -o "$SWZIP" 'epoc32/include/*' -d "$SWTMP"
# the headers include each other as SWInstDefs.h / SWInstDefs.inl
cp "$SWTMP/epoc32/include/swinstapi.h" "$SWDIR/swinstapi.h"
cp "$SWTMP/epoc32/include/swinstdefs.h" "$SWDIR/swinstdefs.h"
cp "$SWTMP/epoc32/include/swinstdefs.h" "$SWDIR/SWInstDefs.h"
cp "$SWTMP/epoc32/include/swinstdefs.inl" "$SWDIR/SWInstDefs.inl"

cd "$ROOT/phone/native/_symbiolink/group"

bldmake bldfiles >/dev/null
abld build gcce urel _symbiolink
if [ -f "$EPOCROOT/epoc32/release/armv5/lib/python25.dso" ]; then
    abld build gcce urel _symbiolink_py25
fi

OUT="$EPOCROOT/epoc32/release/gcce/urel/_symbiolink.pyd"
if [ ! -f "$OUT" ]; then
    echo "build failed: $OUT missing" >&2
    exit 1
fi
cp "$OUT" "$ROOT/phone/native/out/_symbiolink.pyd"
echo "built phone/native/out/_symbiolink.pyd"

# The PyS60 2.0 build of the same source (kf__symbiolink.pyd, python25.lib).
# Needs the PyS60 2.0 SDK plug-in in the SDK (docs/PYS60-2.0.md); skipped
# with a note when it is not installed, so 1.4.5-only setups still build.
if [ -f "$EPOCROOT/epoc32/release/armv5/lib/python25.dso" ]; then
    OUT="$EPOCROOT/epoc32/release/gcce/urel/kf__symbiolink.pyd"
    [ -f "$OUT" ] || { echo "build failed: $OUT missing" >&2; exit 1; }
    cp "$OUT" "$ROOT/phone/native/out/kf__symbiolink.pyd"
    echo "built phone/native/out/kf__symbiolink.pyd (PyS60 2.0)"
else
    echo "note: no PyS60 2.0 SDK plug-in (python25.dso), kf__symbiolink.pyd not built"
fi

# symbiolink_usb.exe: the USB CDC-ACM <-> TCP relay (phone/native/symbiolink_usb).
cd "$ROOT/phone/native/symbiolink_usb/group"
bldmake bldfiles >/dev/null
abld build gcce urel
OUT="$EPOCROOT/epoc32/release/gcce/urel/symbiolink_usb.exe"
if [ ! -f "$OUT" ]; then
    echo "build failed: $OUT missing" >&2
    exit 1
fi
cp "$OUT" "$ROOT/phone/native/out/symbiolink_usb.exe"
echo "built phone/native/out/symbiolink_usb.exe"

# symbiolink_updater.exe: self-update helper, own package (UID 0xE7A3D5F9).
cd "$ROOT/phone/native/symbiolink_updater/group"
bldmake bldfiles >/dev/null
abld build gcce urel
OUT="$EPOCROOT/epoc32/release/gcce/urel/symbiolink_updater.exe"
if [ ! -f "$OUT" ]; then
    echo "build failed: $OUT missing" >&2
    exit 1
fi
cp "$OUT" "$ROOT/phone/native/out/symbiolink_updater.exe"
echo "built phone/native/out/symbiolink_updater.exe"
# symbiolink_rscfix.exe: run on install, puts appuifwmodule.rsc on the app's
# drive (cross-drive installs; UID 0xE7A3D5FA).
cd "$ROOT/phone/native/symbiolink_rscfix/group"
bldmake bldfiles >/dev/null
abld build gcce urel
OUT="$EPOCROOT/epoc32/release/gcce/urel/symbiolink_rscfix.exe"
[ -f "$OUT" ] || { echo "build failed: $OUT missing" >&2; exit 1; }
cp "$OUT" "$ROOT/phone/native/out/symbiolink_rscfix.exe"
echo "built phone/native/out/symbiolink_rscfix.exe"
# symbiolinkd.exe: the background server (core ops in C++, UID 0xE7A3D5FB).
cd "$ROOT/phone/native/symbiolinkd/group"
bldmake bldfiles >/dev/null
abld build gcce urel
OUT="$EPOCROOT/epoc32/release/gcce/urel/symbiolinkd.exe"
[ -f "$OUT" ] || { echo "build failed: $OUT missing" >&2; exit 1; }
cp "$OUT" "$ROOT/phone/native/out/symbiolinkd.exe"
echo "built phone/native/out/symbiolinkd.exe"
ls -l "$ROOT/phone/native/out/_symbiolink.pyd" "$ROOT/phone/native/out/symbiolink_usb.exe" \
    "$ROOT/phone/native/out/symbiolink_updater.exe" "$ROOT/phone/native/out/symbiolinkd.exe"
