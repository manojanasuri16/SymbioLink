"""symdb - Symbian Debug Bridge: what adb is for Android, for Symbian S60 3rd
Edition phones running the SymbioLink app. Connect over Wi-Fi or a USB
cable, copy files, take screenshots, press keys, type text and read device
info. For the live screen mirror use symcast.
"""

import argparse
import json
import os
import subprocess
import sys

from symbiolink import __version__, discover, proto
from symbiolink.device import (
    RemoteError,
    connect,
    is_usb_spec,
    load_state,
    save_state,
)
from symbiolink.transport import DEFAULT_PORT

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
UDEV_RULE = "70-symbiolink.rules"
UDEV_DEST = "/etc/udev/rules.d/" + UDEV_RULE


def sis_path():
    """The SymbioLink.sis phone installer bundled with this package."""
    return os.path.join(DATA_DIR, "SymbioLink.sis")


def udev_rule_path():
    return os.path.join(DATA_DIR, UDEV_RULE)


def target_from_args(args):
    """-s host[:port] > $SYMDB_DEVICE > last connect > single discovered phone."""
    spec = args.device or os.environ.get("SYMDB_DEVICE")
    if spec:
        return parse_spec(spec)
    last = load_state().get("last")
    if last:
        return parse_spec(last)
    found = discover(2.0)
    if len(found) == 1:
        return found[0].host, found[0].port
    if not found:
        raise SystemExit("no phone: run 'symdb devices --discover', then 'symdb connect <ip>'")
    raise SystemExit(
        "several phones found: " + ", ".join("%s:%d" % (a.host, a.port) for a in found)
    )


def parse_spec(spec):
    if is_usb_spec(spec):
        return spec, 0
    host, _, port = spec.partition(":")
    return host, int(port or DEFAULT_PORT)


def open_device(args):
    host, port = target_from_args(args)
    return connect(host, port, timeout=args.timeout)


def cmd_devices(args):
    found = discover(args.wait)
    if not found:
        print("no phones announced (start the SymbioLink app on the phone)")
        return 1
    last = load_state().get("last")
    for ann in found:
        mark = "*" if last == "%s:%d" % (ann.host, ann.port) else " "
        print("%s %-15s:%-5d %s" % (mark, ann.host, ann.port, ann.label))
    return 0


def cmd_connect(args):
    if args.usb:
        host, port = ("usb" if args.usb == "auto" else "usb:" + args.usb), 0
    else:
        host, port = parse_spec(args.address) if args.address else target_from_args(args)
    dev = connect(host, port, timeout=args.timeout)
    info = dev.hello_info or {}
    if is_usb_spec(host):
        # remember "usb" for auto-detect, or the exact tty when one was given
        where = host
        label = "USB %s" % dev.transport.path
    else:
        where = label = "%s:%d" % (host, port)
    dev.close()
    save_state({"last": where})
    print("connected to %s" % label)
    print("  device: %s" % info.get("device", {}).get("model", "unknown"))
    print("  server: %s" % info.get("server", "?"))
    return 0


def cmd_disconnect(args):
    state = load_state()
    if not state.get("last"):
        print("nothing to disconnect")
        return 0
    print("forgot %s" % state["last"])
    save_state({"last": None})
    return 0


def cmd_caps(args):
    dev = open_device(args)
    try:
        print(json.dumps(dev.caps(), indent=2, sort_keys=True))
    finally:
        dev.close()
    return 0


def cmd_shell(args):
    dev = open_device(args)
    try:
        what = args.what
        if what == "info":
            print(json.dumps(dev.info(), indent=2, sort_keys=True))
        elif what == "battery":
            print(json.dumps(dev.battery(), indent=2, sort_keys=True))
        elif what == "ls":
            path = args.path or "C:\\"
            listing = dev.ls(path)
            for entry in listing.get("entries", []):
                kind = "d" if entry.get("dir") else "-"
                print("%s %10d %s" % (kind, int(entry.get("size", 0)), entry.get("name")))
            if listing.get("error"):
                print("error: %s" % listing["error"], file=sys.stderr)
                return 1
        elif what in ("mkdir", "rm"):
            if not args.path:
                raise SystemExit("symdb shell %s needs a path" % what)
            (dev.mkdir if what == "mkdir" else dev.rm)(args.path)
            print("ok")
        else:
            raise SystemExit("unknown shell command %r" % what)
    finally:
        dev.close()
    return 0


def cmd_push(args):
    local, remote = args.local, args.remote
    if remote.endswith("/") or remote.endswith("\\"):
        remote = remote + os.path.basename(local)
    dev = open_device(args)
    try:
        sent = dev.write_file(remote, local_path=local)
        print("pushed %s -> %s (%d bytes)" % (local, remote, sent))
    finally:
        dev.close()
    return 0


def cmd_pull(args):
    remote, local = args.remote, args.local
    if os.path.isdir(local):
        local = os.path.join(local, remote.replace("\\", "/").rsplit("/", 1)[-1])
    dev = open_device(args)
    try:
        blob = dev.read_file(remote)
    finally:
        dev.close()
    with open(local, "wb") as fh:
        fh.write(blob)
    print("pulled %s -> %s (%d bytes)" % (remote, local, len(blob)))
    return 0


def cmd_screencap(args):
    dev = open_device(args)
    try:
        head, blob = dev.screencap()
    finally:
        dev.close()
    with open(args.output, "wb") as fh:
        fh.write(blob)
    print(
        "saved %s (%dx%d %s, %d bytes)"
        % (
            args.output,
            int(head.get("width", 0)),
            int(head.get("height", 0)),
            head.get("mime", "application/octet-stream"),
            len(blob),
        )
    )
    return 0


KEY_HELP = ("up down left right select lsk rsk call end menu clear "
            "0-9 star hash")


def cmd_input(args):
    """adb shell input keyevent / text, for Symbian."""
    dev = open_device(args)
    try:
        if args.kind == "key":
            for name in args.values:
                dev.request("input.key", key=name, action=args.action)
        else:
            dev.request("input.text", text=" ".join(args.values))
        print("ok")
    finally:
        dev.close()
    return 0


def cmd_sis_path(args):
    path = sis_path()
    if not os.path.isfile(path):
        print("symdb: bundled SymbioLink.sis missing (%s)" % path, file=sys.stderr)
        return 1
    print(path)
    return 0


def cmd_install_app(args):
    local = sis_path()
    if not os.path.isfile(local):
        print("symdb: bundled SymbioLink.sis missing (%s)" % local, file=sys.stderr)
        return 1
    remote = args.to
    if remote.endswith("/") or remote.endswith("\\"):
        remote = remote + "SymbioLink.sis"
    dev = open_device(args)
    try:
        sent = dev.write_file(remote, local_path=local)
    finally:
        dev.close()
    print("pushed SymbioLink.sis -> %s (%d bytes)" % (remote, sent))
    if remote.upper().startswith("C:\\DATA\\"):
        print("open Files > Phone memory > %s on the phone to install"
              % remote[len("C:\\Data\\"):])
    else:
        print("open %s in Files on the phone to install" % remote)
    return 0


def cmd_setup_udev(args):
    rule = udev_rule_path()
    if not sys.platform.startswith("linux"):
        print("setup-udev is only needed on Linux; other systems need no rule "
              "(the USB cable transport is only supported on Linux for now)")
        return 0
    cmds = [
        ["sudo", "install", "-m644", rule, UDEV_DEST],
        ["sudo", "udevadm", "control", "--reload"],
    ]
    if not args.install:
        print("# %s (bundled at %s)" % (UDEV_RULE, rule))
        with open(rule, encoding="utf-8") as fh:
            print(fh.read().rstrip())
        print()
        print("# install it (then unplug and replug the phone):")
        for cmd in cmds:
            print(" ".join(cmd))
        print()
        print("# or let symdb run these: symdb setup-udev --install")
        return 0
    if not args.yes:
        print("will run:")
        for cmd in cmds:
            print("  " + " ".join(cmd))
        try:
            answer = input("continue? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("aborted")
            return 1
    for cmd in cmds:
        rc = subprocess.call(cmd)
        if rc != 0:
            print("symdb: %s failed (exit %d)" % (" ".join(cmd), rc), file=sys.stderr)
            return rc
    print("installed %s; unplug and replug the phone" % UDEV_DEST)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="symdb", description=__doc__)
    parser.add_argument("--version", action="version", version="symdb " + __version__)
    parser.add_argument("-s", "--device", help="host[:port], usb or usb:/dev/ttyACMn (before the command)")
    parser.add_argument("--timeout", type=float, default=8.0)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("devices", help="list phones announcing on the network")
    p.add_argument("--discover", action="store_true", help="(default) listen for announcements")
    p.add_argument("--wait", type=float, default=2.0, help="seconds to listen (default 2)")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("connect", help="connect and remember the phone")
    p.add_argument("address", nargs="?", help="host[:port]; omit to use discovery/last")
    p.add_argument("--usb", nargs="?", const="auto", metavar="DEV",
                   help="use the USB cable (auto-detects /dev/ttyACM*, or give DEV)")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("disconnect", help="forget the remembered phone")
    p.set_defaults(func=cmd_disconnect)

    p = sub.add_parser("caps", help="capability report from the phone")
    p.set_defaults(func=cmd_caps)

    p = sub.add_parser("shell", help="run a command on the phone")
    p.add_argument("what", choices=["info", "battery", "ls", "mkdir", "rm"])
    p.add_argument("path", nargs="?", help="path for 'ls'")
    p.set_defaults(func=cmd_shell)

    p = sub.add_parser("push", help="copy a file to the phone")
    p.add_argument("local")
    p.add_argument("remote", nargs="?", default="C:\\Data\\",
                   help="destination file or folder (default C:\\Data\\)")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("pull", help="copy a file from the phone")
    p.add_argument("remote")
    p.add_argument("local", nargs="?", default=".")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("screencap", help="save a JPEG screenshot")
    p.add_argument("output", nargs="?", default="screenshot.jpg")
    p.set_defaults(func=cmd_screencap)

    p = sub.add_parser("input", help="press keys or type text on the phone (adb shell input)")
    p.add_argument("kind", choices=["key", "text"])
    p.add_argument("values", nargs="+", help="key names (%s) or the text to type" % KEY_HELP)
    p.add_argument("--action", choices=["press", "down", "up"], default="press",
                   help="for keys: press (default), or hold with down/up")
    p.set_defaults(func=cmd_input)

    p = sub.add_parser("install-app", help="push the bundled SymbioLink.sis to the phone")
    p.add_argument("--to", default="C:\\Data\\SymbioLink.sis", metavar="PATH",
                   help="destination on the phone (default C:\\Data\\SymbioLink.sis)")
    p.set_defaults(func=cmd_install_app)

    p = sub.add_parser("sis-path", help="print the path of the bundled SymbioLink.sis")
    p.set_defaults(func=cmd_sis_path)

    p = sub.add_parser("setup-udev", help="show (or --install) the Linux udev rule for USB")
    p.add_argument("--install", action="store_true", help="run the sudo commands")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_setup_udev)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (RemoteError, proto.ProtocolError) as exc:
        print("symdb: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("symdb: connection failed: %s" % exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
