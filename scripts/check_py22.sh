#!/bin/sh
# Rejects Python newer than 2.2 in the device-side sources. PyS60 1.4.5 runs
# Python 2.2.2, so a decorator or a conditional expression is a runtime
# SyntaxError on the phone and nothing else would catch it here.
#
#   sh scripts/check_py22.sh
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
CHECKER=${CHECKER:-$ROOT/../retrosend/pys60/tools/check_py22.py}

[ -f "$CHECKER" ] || {
    echo "no check_py22.py at $CHECKER (set CHECKER=...)" >&2
    echo "the device side was not checked" >&2
    exit 1
}

out=$(python3 "$CHECKER" "$ROOT"/phone/server/*.py "$ROOT"/phone/platforms/*.py \
    "$ROOT"/phone/devices/*.py "$ROOT"/phone/lib/*.py 2>&1) || true
printf '%s\n' "$out"
case "$out" in
    *"issue(s)"*) echo "python 2.2 syntax: FAILED" >&2; exit 1 ;;
esac
echo "python 2.2 syntax: ok"
