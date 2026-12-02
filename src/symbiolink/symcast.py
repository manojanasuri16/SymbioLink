"""symcast - scrcpy-style live mirror and keypad for SymbioLink phones.

    symcast 192.168.1.20            # real phone
    symcast --discover              # first phone announcing on the LAN
    symcast --usb                   # USB cable (symbiolink_usb.exe relay on the phone)
    symcast --fake                  # demo against the fake phone (from a clone)
    symcast --record out.mp4        # also record (ffmpeg)

Drop a .sis/.sisx on the window to install it, any other file to push it to E:\\.
"""

import argparse
import os
import sys

from symbiolink import __version__, discover
from symbiolink.transport import DEFAULT_PORT


def _fake_phone_dir():
    """tests/ of a source checkout (the fake phone is not part of the wheel)."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    tests = os.path.join(root, "tests")
    if os.path.isfile(os.path.join(tests, "fake_phone.py")):
        return tests
    return None


def _try(host, port):
    from symbiolink.device import connect
    try:
        connect(host, port, timeout=3.0).close()
        return True
    except Exception:
        return False


def _auto_target(discover_only=False):
    """USB cable first, then the last Wi-Fi phone symdb used, then discovery."""
    from symbiolink.device import load_state
    from symbiolink.transport import find_usb_ports
    if not discover_only:
        if find_usb_ports() and _try("usb", 0):
            print("using USB")
            return "usb", 0
        state = load_state()
        cands = [state.get("last")] + list(state.get("wifi") or [])
        for spec in cands:
            if not spec or spec.startswith("usb"):
                continue
            h, _, p = spec.partition(":")
            p = int(p or DEFAULT_PORT)
            if _try(h, p):
                print("using %s:%d (last used)" % (h, p))
                return h, p
    found = discover(3.0)
    if found:
        print("using %s:%d %s" % (found[0].host, found[0].port, found[0].label))
        return found[0].host, found[0].port
    return None, None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="symcast", description="live screen mirror for SymbioLink phones")
    ap.add_argument("host", nargs="?", help="phone IP (or host:port)")
    ap.add_argument("-s", "--serial", metavar="SPEC",
                    help="device like symdb -s: IP[:port], usb, usblib, bt:MAC, id:<id>")
    ap.add_argument("--discover", action="store_true", help="use the first phone found by UDP discovery")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--usb", nargs="?", const="auto", metavar="DEV",
                    help="use the USB cable (auto-detects /dev/ttyACM*, or give DEV)")
    ap.add_argument("--scale", type=float, default=2.0, help="initial window scale (default 2)")
    ap.add_argument("--quality", type=int, default=50, help="JPEG quality 1-100 (default 50)")
    ap.add_argument("--record", metavar="FILE",
                    help="record to a video file, e.g. out.mp4 (variable frame rate, real frame "
                         "times; needs ffmpeg, else a JPEG directory + timestamps.txt)")
    ap.add_argument("--format", choices=["rgb565z", "jpeg"], default="rgb565z",
                    help="stream format: rgb565z = changed areas only, lossless, faster "
                         "(default; falls back to jpeg on old phones), jpeg = whole frames")
    ap.add_argument("--fake", action="store_true", help="start the fake phone on localhost (source checkout only)")
    ap.add_argument("--version", action="version", version="symcast " + __version__)
    args = ap.parse_args(argv)

    fake = None
    host, port = args.host, args.port
    if args.serial:
        from symbiolink.targets import normalize_spec
        host, port = normalize_spec(args.serial), 0
    elif args.usb:
        host, port = ("usb" if args.usb == "auto" else "usb:" + args.usb), 0
    elif host and ":" in host and not host.startswith("usb"):
        host, p = host.rsplit(":", 1)
        port = int(p)
    if args.fake:
        tests = _fake_phone_dir()
        if not tests:
            ap.error("--fake needs a source checkout (git clone, then: uv run symcast --fake)")
        sys.path.insert(0, tests)
        from fake_phone import FakePhone
        fake = FakePhone("/tmp/symbiolink-fake", port).start()
        host = "127.0.0.1"
    elif args.usb or args.serial:
        pass
    elif args.discover or not host:
        # Bare `symcast`, like bare `scrcpy`: find the phone by itself.
        host, port = _auto_target(args.discover)
        if host is None:
            ap.error("no phone found over USB or Wi-Fi: start SymbioLink on the phone, "
                     "or pass its IP (symcast 192.168.1.8)")

    from PyQt5 import QtWidgets
    from symbiolink.mirror import MirrorWindow

    app = QtWidgets.QApplication(sys.argv[:1])
    win = MirrorWindow(host, port, args.scale, args.quality, args.record, args.format)
    win.show()
    # Ctrl-C / SIGTERM: quit the event loop cleanly (so a recording is finished).
    # A KeyboardInterrupt raised inside a Qt slot would abort the process instead.
    import signal
    from PyQt5 import QtCore
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    wake = QtCore.QTimer()          # lets the interpreter run the handler
    wake.start(250)
    wake.timeout.connect(lambda: None)
    rc = app.exec_()
    if fake:
        fake.stop()
    return rc


if __name__ == "__main__":
    sys.exit(main())
