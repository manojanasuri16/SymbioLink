#!/bin/sh
# Builds phone/native/_symbiolink into phone/native/out/_symbiolink.pyd and
# phone/native/symbiolink_usb into phone/native/out/symbiolink_usb.exe with the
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
cd "$ROOT/phone/native/_symbiolink/group"

bldmake bldfiles >/dev/null
abld build gcce urel

OUT="$EPOCROOT/epoc32/release/gcce/urel/_symbiolink.pyd"
if [ ! -f "$OUT" ]; then
    echo "build failed: $OUT missing" >&2
    exit 1
fi
cp "$OUT" "$ROOT/phone/native/out/_symbiolink.pyd"
echo "built phone/native/out/_symbiolink.pyd"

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
ls -l "$ROOT/phone/native/out/_symbiolink.pyd" "$ROOT/phone/native/out/symbiolink_usb.exe"
