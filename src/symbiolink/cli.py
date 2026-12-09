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
import time

from symbiolink import __version__, discover, proto
from symbiolink.device import (
    RemoteError,
    connect,
    is_usb_spec,
    load_state,
    save_state,
    sis_package_uid,
    sis_packages,
)
from symbiolink.auth import AuthError
from symbiolink.targets import normalize_spec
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
    spec = normalize_spec(args.device or os.environ.get("SYMDB_DEVICE") or "")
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
    spec = normalize_spec(spec)
    if is_usb_spec(spec) or spec.startswith(("usblib", "bt:", "id:")):
        return spec, 0
    host, _, port = spec.partition(":")
    return host, int(port or DEFAULT_PORT)


def open_device(args):
    host, port = target_from_args(args)
    return connect(host, port, timeout=args.timeout)


def cmd_devices(args):
    if not args.discover:
        from symbiolink import targets
        last = load_state().get("last")
        rows = []
        for f in targets.list_devices(args.wait, bt=args.bt, probe=not args.no_probe):
            mark = "*" if last == f.spec else " "
            rows.append((mark + f.spec, f.transport, f.model, f.phone_id or "-", f.state))
        if not rows:
            print("no phones found (USB, Wi-Fi%s); start the SymbioLink app on the phone"
                  % (", Bluetooth" if args.bt else ""))
            print("Wi-Fi: this PC's firewall may block UDP port 47021 "
                  "(e.g. sudo ufw allow from 192.168.0.0/16 to any port 47021 "
                  "proto udp), or connect directly: symdb connect <phone-ip>")
            return 1
        print_table(rows, ("SPEC", "VIA", "MODEL", "ID", "STATE"))
        return 0
    found = discover(args.wait)
    if not found:
        print("no phones announced (start the SymbioLink app on the phone)")
        print("if it is running: this PC's firewall may block UDP port 47021 "
              "(e.g. sudo ufw allow from 192.168.0.0/16 to any port 47021 "
              "proto udp), or connect directly: symdb connect <phone-ip>")
        return 1
    last = load_state().get("last")
    for ann in found:
        mark = "*" if last == "%s:%d" % (ann.host, ann.port) else " "
        print("%s %-15s:%-5d %s" % (mark, ann.host, ann.port, ann.label))
    return 0


def cmd_connect(args):
    if args.usb:
        host, port = ("usb" if args.usb == "auto" else "usb:" + args.usb), 0
    elif args.usblib:
        host, port = ("usblib" if args.usblib == "auto" else "usblib:" + args.usblib), 0
    else:
        host, port = parse_spec(args.address) if args.address else target_from_args(args)
    dev = connect(host, port, timeout=args.timeout)
    info = dev.hello_info or {}
    if is_usb_spec(host) or host.startswith(("usblib", "bt:", "id:")):
        # remember "usb" for auto-detect, or the exact tty when one was given
        where = host
        label = "%s %s" % ("USB" if host.startswith("usb") else host.split(":")[0],
                           getattr(dev.transport, "path", None) or getattr(dev.transport, "spec", host))
    else:
        where = label = "%s:%d" % (host, port)
    dev.close()
    state = load_state()
    wifi = [w for w in (state.get("wifi") or []) if w != where]
    if not (is_usb_spec(host) or host.startswith(("usblib", "bt:", "id:"))):
        wifi.insert(0, where)
    save_state({"last": where, "wifi": wifi[:5]})
    auth = dev.auth_info
    if auth.get("phone_id"):
        print("  id:     %s (%s)" % (auth["phone_id"], "USB, trusted" if auth.get("trusted")
                                     else "paired" if auth.get("state") == "ok" else auth.get("state")))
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
    state["last"] = None
    save_state(state)
    return 0


def cmd_caps(args):
    dev = open_device(args)
    try:
        print(json.dumps(dev.caps(), indent=2, sort_keys=True))
    finally:
        dev.close()
    return 0


SELF_UID = "e7a3d601"
def _temp_sis(stem):
    """A fresh name per install: a file left locked by an earlier, interrupted
    install (the phone's installer keeps it open) can never block a new one."""
    if stem not in _TEMP_NAMES:
        import time as _t
        _TEMP_NAMES[stem] = "C:\\Data\\%s_%d.sis" % (stem, int(_t.time() * 10) % 1000000)
    return _TEMP_NAMES[stem]


_TEMP_NAMES = {}


INSTALL_TEMP = None
UPDATER_UID = "e7a3d5f9"
UPDATER_TEMP = None
APP_ONLY_NAME = "SymbioLink-app.sis"
# SymbioLink.sis no longer embeds the runtime (0.6.3+): users install it first.
PYS60_URL = "https://github.com/manojanasuri16/SymbioLink/raw/main/phone/vendor/PythonForS60_1_4_5_3rdEd.sis"
UPDATER_NAME = "SymbioLink-updater.sis"
# pkg.install results that still leave a usable updater on the phone:
# 0 ok, KErrAlreadyExists, KSWInstUpgradeError (same or newer already there).
UPDATER_OK_CODES = (0, -11, -30483)


def self_install_files(local):
    """For a SymbioLink (0xE7A3D601) SIS: (app-only SIS to hand over, updater
    SIS or None). Never returns a bundle that embeds other packages: the
    installer would close the running updater (the install's own client)
    to replace package 0xE7A3D5F9, and the self-update aborts (0.5.1)."""
    folder = os.path.dirname(os.path.abspath(local))
    pkgs = sis_packages(local)
    app = local
    # A bundle that embeds only other packages (the Python runtime) is handed
    # over as it is: the phone keeps SymbioLink's embedded packages with it, so
    # an app-only package can't upgrade a SymbioLink installed from the bundle
    # (-30478 on an N82). Only a bundle with the updater inside is swapped.
    if UPDATER_UID in pkgs[1:]:
        sibling = os.path.join(folder, APP_ONLY_NAME)
        if not os.path.isfile(sibling) or sis_packages(sibling) != [SELF_UID]:
            raise SystemExit(
                "symdb: %s is a bundle (embeds %s); a self-update needs the app-only "
                "package. Build it with scripts/build_sis.sh (%s next to the bundle) "
                "and pass that file." % (local, ", ".join("0x" + u for u in pkgs[1:]),
                                         APP_ONLY_NAME))
        print("%s is a bundle (embeds %s): using %s for the self-update"
              % (os.path.basename(local), ", ".join("0x" + u for u in pkgs[1:]), sibling))
        app = sibling
    updater = None
    for cand in (os.path.join(folder, UPDATER_NAME), os.path.join(DATA_DIR, UPDATER_NAME)):
        if os.path.isfile(cand) and sis_packages(cand) == [UPDATER_UID]:
            updater = cand
            break
    return app, updater


def install_updater(dev, updater, timeout):
    """Installs the updater package first, as an ordinary (not self) silent
    install. Failure is not fatal: the updater already on the phone still
    handles an app-only SIS."""
    sent = dev.write_file(_temp_sis("symdb_updater"), local_path=updater)
    print("pushed %s -> %s (%d bytes), package uid 0x%s"
          % (updater, _temp_sis("symdb_updater"), sent, UPDATER_UID))
    try:
        res = dev.install(_temp_sis("symdb_updater"), drive="C", uid=UPDATER_UID, timeout=timeout)
    except RemoteError as e:
        res = {"ok": False, "code": None, "result": str(e)}
    code = res.get("code")
    if res.get("ok") or code in UPDATER_OK_CODES:
        print("updater package: %s (code %s)" % (res.get("result") or "ok", code))
    else:
        print("warning: updater package not installed: %s (code %s); continuing with "
              "the updater already on the phone" % (res.get("result"), code),
              file=sys.stderr)
    try:
        dev.rm(_temp_sis("symdb_updater"))
    except RemoteError:
        pass


def looks_like_uid(text):
    t = text.lower()
    if t.startswith("0x"):
        t = t[2:]
    return 0 < len(t) <= 8 and all(c in "0123456789abcdef" for c in t) and (
        text.lower().startswith("0x") or len(t) == 8)


def norm_uid(text):
    t = text.lower()
    if t.startswith("0x"):
        t = t[2:]
    return t.rjust(8, "0")


def print_table(rows, headers):
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    fmt = "  ".join("%%-%ds" % w for w in widths[:-1]) + "  %s"
    print(fmt % tuple(headers))
    for row in rows:
        print(fmt % tuple(str(c) for c in row))


def cmd_shell(args):
    what = args.what
    rest = list(args.rest or [])
    dev = open_device(args)
    try:
        if what == "info":
            print(json.dumps(dev.info(), indent=2, sort_keys=True))
        elif what == "battery":
            print(json.dumps(dev.battery(), indent=2, sort_keys=True))
        elif what == "ls":
            path = rest[0] if rest else "C:\\"
            listing = dev.ls(path)
            for entry in listing.get("entries", []):
                kind = "d" if entry.get("dir") else "-"
                print("%s %10d %s" % (kind, int(entry.get("size", 0)), entry.get("name")))
            if listing.get("error"):
                print("error: %s" % listing["error"], file=sys.stderr)
                return 1
        elif what in ("mkdir", "rm"):
            if not rest:
                raise SystemExit("symdb shell %s needs a path" % what)
            (dev.mkdir if what == "mkdir" else dev.rm)(rest[0])
            print("ok")
        elif what == "pm":
            if rest[:1] != ["list"]:
                raise SystemExit("usage: symdb shell pm list [FILTER]")
            needle = (rest[1] if len(rest) > 1 else "").lower()
            rows = [("0x" + a["uid"], a.get("caption", ""), a.get("exe", ""))
                    for a in dev.apps()
                    if not needle or needle in (a.get("caption", "") + a.get("exe", "")).lower()]
            rows.sort(key=lambda r: r[1].lower())
            print_table(rows, ("UID", "CAPTION", "EXE"))
        elif what in ("start", "am"):
            if what == "am":
                if rest[:1] != ["start"]:
                    raise SystemExit("usage: symdb shell am start <uid|name>")
                rest = rest[1:]
            if not rest:
                raise SystemExit("usage: symdb shell start <uid|name>")
            target = " ".join(rest)
            if looks_like_uid(target):
                res = dev.start_app(uid=norm_uid(target))
            else:
                res = dev.start_app(name=target)
            print("started 0x%s: %s" % (res.get("uid"), res.get("result")))
            return 0 if res.get("ok") else 1
        elif what == "ps":
            rows = []
            for p in dev.procs():
                rows.append(("0x" + p.get("sid", ""), p.get("priority", ""),
                             p.get("exit_type", ""), ("*" if p.get("self") else "") + p.get("name", "")))
            print_table(rows, ("SID", "PRIO", "STATE", "NAME"))
        elif what == "kill":
            if not rest:
                raise SystemExit("usage: symdb shell kill <uid|name> [--force]")
            target = rest[0]
            if looks_like_uid(target):
                res = dev.kill(uid=norm_uid(target), force=args.force)
            else:
                res = dev.kill(name=target, force=args.force)
            for name in res.get("killed", []):
                print("killed %s" % name)
        elif what == "py":
            from symbiolink import featurecli
            return featurecli.shell_py(args, dev, rest)
        else:
            raise SystemExit("unknown shell command %r" % what)
    finally:
        dev.close()
    return 0


def cmd_install(args):
    local = args.sis
    if not os.path.isfile(local):
        raise SystemExit("no such file: %s" % local)
    uid = sis_package_uid(local)
    drive = args.drive.upper()
    is_self = uid == SELF_UID
    updater = None
    if is_self:
        local, updater = self_install_files(local)
        if args.skip_updater:
            updater = None
    dev = open_device(args)
    old_server = (dev.hello_info or {}).get("server", "?")
    try:
        if updater:
            install_updater(dev, updater, args.install_timeout)
        sent = dev.write_file(_temp_sis("symdb_install"), local_path=local)
        print("pushed %s -> %s (%d bytes), package uid %s"
              % (local, _temp_sis("symdb_install"), sent, ("0x" + uid) if uid else "unknown"))
        res = dev.install(_temp_sis("symdb_install"), drive=drive, uid=uid, timeout=args.install_timeout)
        if res.get("self"):
            print(res.get("detail") or res.get("message") or "installing self")
        elif res.get("ok"):
            print("installed to %s: (%s)" % (drive, res.get("result")))
        else:
            print("install failed: %s (code %s)" % (res.get("result"), res.get("code")),
                  file=sys.stderr)
        if not res.get("self"):
            try:
                dev.rm(_temp_sis("symdb_install"))
            except RemoteError:
                pass
    finally:
        dev.close()
    if is_self and res.get("self"):
        if args.no_wait:
            return 0
        return wait_self_update(args, old_server)
    return 0 if res.get("ok") else 1


def wait_self_update(args, old_server):
    """After a self install: wait for the phone to come back with a new server."""
    print("waiting up to %d s for SymbioLink to come back (was %s) ..."
          % (args.wait_timeout, old_server))
    deadline = time.time() + args.wait_timeout
    time.sleep(5)       # the old server may still answer for a moment
    new_server = None
    while time.time() < deadline:
        if wait_for_device(args, max(1.0, deadline - time.time())) != 0:
            break
        try:
            dev = open_device(args)
        except (OSError, RemoteError, SystemExit):
            time.sleep(2)
            continue
        try:
            new_server = (dev.hello_info or {}).get("server", "?")
            if new_server != old_server:
                try:
                    dev.rm(_temp_sis("symdb_install"))
                except RemoteError:
                    pass
                print("updated: %s -> %s" % (old_server, new_server))
                return 0
        finally:
            dev.close()
        time.sleep(3)   # still the old server (not exited yet), try again
    hint = ("look at the updater log: symdb logcat E:\\symbiolink_updater_log.txt "
            "(C:\\Data\\symbiolink_updater_log.txt when there is no memory card)")
    if new_server is None:
        print("symdb: the phone did not come back within %d s; %s"
              % (args.wait_timeout, hint), file=sys.stderr)
    else:
        print("symdb: self-update failed, server version unchanged (%s); %s"
              % (new_server, hint), file=sys.stderr)
    return 1


def cmd_uninstall(args):
    dev = open_device(args)
    try:
        res = dev.uninstall(norm_uid(args.uid), force=args.force)
    finally:
        dev.close()
    if res.get("ok"):
        print("uninstalled 0x%s" % res.get("uid"))
        return 0
    print("uninstall failed: %s (code %s)" % (res.get("result"), res.get("code")), file=sys.stderr)
    return 1


def logcat_all(dev, args):
    """No PATH: every *_log.txt the phone lists (crash log included), each
    line prefixed with its file name; -f keeps following all of them."""
    offsets = {}
    while True:
        logs = [e["path"] for e in dev.log_list()]
        crash = "E:\\symbiolink_crash_log.txt"
        if not args.list and crash not in logs and not offsets:
            print("(no %s yet: apps log crashes there after "
                  "'import symbiolink_crash; symbiolink_crash.install()')" % crash,
                  file=sys.stderr)
        for path in logs:
            if path not in offsets:
                offsets[path] = 0 if args.from_start else -args.tail
            while True:
                try:
                    head, blob = dev.log_read(path, offset=offsets[path])
                except RemoteError:
                    break
                if blob:
                    name = path.rsplit("\\", 1)[-1]
                    for line in blob.decode("utf-8", "replace").splitlines():
                        print("[%s] %s" % (name, line))
                    sys.stdout.flush()
                offsets[path] = int(head.get("offset", 0))
                if not (int(head.get("size", 0)) and offsets[path] < int(head.get("file_size", 0))):
                    break
        if not args.follow:
            return 0
        time.sleep(args.interval)


def cmd_logcat(args):
    dev = open_device(args)
    try:
        if args.list:
            for entry in dev.log_list():
                print("%10d %s" % (int(entry.get("size", 0)), entry.get("path")))
            return 0
        if not args.path:
            return logcat_all(dev, args)
        offset = 0 if args.from_start else -args.tail
        out = sys.stdout.buffer
        while True:
            try:
                head, blob = dev.log_read(args.path, offset=offset)
            except RemoteError as err:
                if is_locked_error(str(err)):
                    print("symdb: %s is open in a running app, so the phone will not let it be "
                          "read.\n  Close the app first (symdb shell kill <app>), or use\n"
                          "  symdb pull --stop <app> %s" % (args.path, args.path), file=sys.stderr)
                    return 1
                raise
            if blob:
                out.write(blob)
                out.flush()
            offset = int(head.get("offset", offset if offset > 0 else 0))
            if int(head.get("size", 0)) and offset < int(head.get("file_size", 0)):
                continue  # more to read right away
            if not args.follow:
                return 0
            time.sleep(args.interval)
    finally:
        dev.close()


def cmd_reboot(args):
    dev = open_device(args)
    try:
        dev.reboot()
    finally:
        dev.close()
    print("rebooting")
    return 0


def cmd_bootstart(args):
    dev = open_device(args)
    try:
        enable = None if args.state is None else (args.state == "on")
        res = dev.bootstart(enable)
    finally:
        dev.close()
    print("start at boot: %s (%s)" % ("on" if res.get("enabled") else "off", res.get("detail")))
    return 0


def cmd_wifi(args):
    dev = open_device(args)
    try:
        req = {}
        if args.clear:
            req["clear"] = True
        elif args.ap is not None:
            if args.ap.isdigit():
                req["id"] = int(args.ap)
            else:
                req["name"] = args.ap
        res = dev.request("net.ap", **req)
    finally:
        dev.close()
    saved = res.get("saved")
    for ap in res.get("aps", []):
        mark = "*" if ap.get("id") == saved else " "
        print("%s %4s  %s" % (mark, ap.get("id"), ap.get("name")))
    print("remembered access point: %s" % (saved if saved is not None else
          "none (the app asks once on next start)"))
    if res.get("applies"):
        print("used %s (exit SymbioLink on the phone and open it again)" % res["applies"])
    return 0


def wait_targets(args):
    """Where to look: only -s/$SYMDB_DEVICE when given (like adb -s); else the
    last device, USB, remembered Wi-Fi addresses and UDP discovery."""
    explicit = args.device or os.environ.get("SYMDB_DEVICE")
    if explicit:
        return [parse_spec(explicit)], False
    out = []
    spec = load_state().get("last")
    if spec:
        out.append(parse_spec(spec))
    if ("usb", 0) not in out and not (spec and is_usb_spec(spec)):
        out.append(("usb", 0))
    for remembered in load_state().get("wifi", []) or []:
        t = parse_spec(remembered)
        if t not in out:
            out.append(t)
    return out, True


def wait_for_device(args, timeout):
    deadline = time.time() + timeout
    targets, scan = wait_targets(args)
    last_err = None
    while time.time() < deadline:
        for host, port in targets:
            try:
                dev = connect(host, port, timeout=min(args.timeout, 5.0))
            except Exception as exc:  # not up yet
                last_err = exc
                continue
            dev.close()
            where = host if is_usb_spec(host) else "%s:%d" % (host, port)
            print("device ready: %s" % where)
            return 0
        if not scan:
            time.sleep(1.0)
            continue
        try:
            for ann in discover(1.0):
                t = (ann.host, ann.port)
                if t not in targets:
                    targets.append(t)
        except OSError:
            pass
        time.sleep(1.0)
    print("symdb: no device within %d s (%s)" % (timeout, last_err), file=sys.stderr)
    return 1


def cmd_wait_for_device(args):
    return wait_for_device(args, args.wait_timeout)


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


def is_locked_error(text):
    """True for the phone's 'file in use' errors (Errno 13 / KErrInUse -14 / KErrAccessDenied -21)."""
    low = text.lower()
    return ("errno 13" in low or "permission denied" in low or "errno -14" in low
            or "errno -21" in low or "kerrinuse" in low)


def cmd_pull(args):
    remote, local = args.remote, args.local
    if os.path.isdir(local):
        local = os.path.join(local, remote.replace("\\", "/").rsplit("/", 1)[-1])
    dev = open_device(args)
    try:
        if args.stop:
            res = dev.kill(uid=norm_uid(args.stop), force=False) if looks_like_uid(args.stop) \
                else dev.kill(name=args.stop, force=False)
            for name in res.get("killed", []):
                print("stopped %s" % name)
            time.sleep(1.0)
        try:
            blob = dev.read_file(remote)
        except RemoteError as err:
            if is_locked_error(str(err)):
                print("symdb: %s is open in a running app, so the phone will not let it be read.\n"
                      "  Close the app (symdb shell ps / symdb shell kill <app>), or run\n"
                      "  symdb pull --stop <app> %s\n"
                      "  which stops the app first. (Copying it on the phone does not help: "
                      "the lock covers copies too.)" % (remote, remote), file=sys.stderr)
                return 1
            raise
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
            "0-9 star hash volup voldown focus camera")

TOUCH_USAGE = {
    "tap": "input tap X Y",
    "swipe": "input swipe X1 Y1 X2 Y2 [MS]",
    "longpress": "input longpress X Y [MS]",
    "touch": "input touch down|move|up X Y",
}


def touch_request(kind, values):
    """(op, args) for the touch forms of `symdb input` (adb input tap/swipe).
    Coordinates are screen pixels in the current orientation, as in a
    screencap. Raises ValueError with the usage on bad arguments."""
    usage = "usage: symdb " + TOUCH_USAGE[kind]
    vals = list(values)
    action = None
    if kind == "touch":
        if not vals or vals[0] not in ("down", "move", "up"):
            raise ValueError(usage)
        action = vals.pop(0)
    try:
        nums = [int(v) for v in vals]
    except ValueError:
        raise ValueError(usage) from None
    if kind in ("tap", "touch") and len(nums) == 2:
        args = {"x": nums[0], "y": nums[1]}
        if action:
            args["action"] = action
            return "input.touch", args
        return "input.tap", args
    if kind == "swipe" and len(nums) in (4, 5):
        args = dict(zip(("x1", "y1", "x2", "y2"), nums[:4]))
        args["duration_ms"] = nums[4] if len(nums) == 5 else 300
        return "input.swipe", args
    if kind == "longpress" and len(nums) in (2, 3):
        return "input.swipe", {"x1": nums[0], "y1": nums[1], "x2": nums[0],
                               "y2": nums[1],
                               "duration_ms": nums[2] if len(nums) == 3 else 1000}
    raise ValueError(usage)


def cmd_input(args):
    """adb shell input keyevent / text, for Symbian."""
    touch = None
    if args.kind in TOUCH_USAGE:
        try:
            touch = touch_request(args.kind, args.values)
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
    dev = open_device(args)
    try:
        if touch:
            op, req = touch
            timeout = 30.0 + req.get("duration_ms", 0) / 1000.0
            dev.request_slow(op, timeout, **req)
        elif args.kind == "key":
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
    print("needs Python for S60 1.4.5 on the phone; install it first if missing:\n  %s"
          % PYS60_URL)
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
    parser.add_argument("-s", "--device", metavar="SERIAL",
                        help="which phone (like adb -s, before the command): host[:port], "
                             "usb, usb:/dev/ttyACMn, usblib[:BUS-ADDR], bt:MAC[/CH], a phone "
                             "id from 'symdb devices', or a Bluetooth address")
    parser.add_argument("--timeout", type=float, default=8.0)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("devices", help="list phones: USB, Wi-Fi announcements, --bt Bluetooth")
    p.add_argument("--discover", action="store_true",
                   help="only Wi-Fi announcements (the 0.5 output)")
    p.add_argument("--bt", action="store_true",
                   help="also probe the Bluetooth devices BlueZ knows (pair the phone first)")
    p.add_argument("--no-probe", action="store_true",
                   help="do not open USB/Bluetooth ports to ask the phone (faster)")
    p.add_argument("--wait", type=float, default=2.0, help="seconds to listen (default 2)")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("connect", help="connect and remember the phone")
    p.add_argument("address", nargs="?", help="host[:port]; omit to use discovery/last")
    p.add_argument("--usb", nargs="?", const="auto", metavar="DEV",
                   help="use the USB cable (auto-detects /dev/ttyACM*, or give DEV)")
    p.add_argument("--usblib", nargs="?", const="auto", metavar="BUS-ADDR",
                   help="the USB cable through libusb (pip install 'symbiolink[usb]'; "
                        "Windows/macOS, or Linux without the udev rule)")
    p.set_defaults(func=cmd_connect)

    p = sub.add_parser("disconnect", help="forget the remembered phone")
    p.set_defaults(func=cmd_disconnect)

    p = sub.add_parser("caps", help="capability report from the phone")
    p.set_defaults(func=cmd_caps)

    p = sub.add_parser("shell", help="run a command on the phone",
                       description="info | battery | ls [PATH] | mkdir PATH | rm PATH | "
                                   "pm list [FILTER] | start <uid|name> | am start <uid|name> | "
                                   "ps | kill <uid|name> [--force] | py [-c CODE]")
    p.add_argument("what", choices=["info", "battery", "ls", "mkdir", "rm",
                                     "pm", "start", "am", "ps", "kill", "py"])
    p.add_argument("-c", dest="code", help="py: run CODE on the phone and exit")
    p.add_argument("rest", nargs="*", help="arguments of the command")
    p.add_argument("--force", action="store_true",
                   help="kill: allow core system processes")
    p.add_argument("--timeout", dest="py_timeout", type=float, default=None, metavar="SECONDS",
                   help="py: give up when the phone does not answer in SECONDS (default 120)")
    p.set_defaults(func=cmd_shell)

    p = sub.add_parser("install", help="install a .sis/.sisx silently (needs a developer-unlocked phone)")
    p.add_argument("sis")
    p.add_argument("--drive", choices=["C", "E", "c", "e"], default="C")
    p.add_argument("--install-timeout", type=float, default=300.0)
    p.add_argument("--skip-updater", action="store_true",
                   help="self-update: do not install SymbioLink-updater.sis first")
    p.add_argument("--wait-timeout", type=float, default=150.0,
                   help="self-update: seconds to wait for the phone to come back")
    p.add_argument("--no-wait", action="store_true",
                   help="self-update: do not wait for the phone to come back")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("uninstall", help="uninstall a package by UID (needs a developer-unlocked phone)")
    p.add_argument("uid")
    p.add_argument("--force", action="store_true", help="allow uninstalling SymbioLink itself")
    p.set_defaults(func=cmd_uninstall)

    p = sub.add_parser("logcat", help="print or follow a log file on the phone")
    p.add_argument("path", nargs="?")
    p.add_argument("-f", "--follow", action="store_true", help="keep polling (0.5 s)")
    p.add_argument("--from-start", action="store_true", help="from the first byte")
    p.add_argument("--tail", type=int, default=4096,
                   help="without --from-start: bytes before the end to start at (default 4096)")
    p.add_argument("--interval", type=float, default=0.5)
    p.add_argument("--list", action="store_true", help="list *_log.txt on E:\\ and C:\\Data")
    p.set_defaults(func=cmd_logcat)

    p = sub.add_parser("reboot", help="restart the phone (reports why when unavailable)")
    p.set_defaults(func=cmd_reboot)

    p = sub.add_parser("bootstart", help="show or set SymbioLink start at boot")
    p.add_argument("state", nargs="?", choices=["on", "off"])
    p.set_defaults(func=cmd_bootstart)

    p = sub.add_parser("wifi", help="list access points, or set the one SymbioLink "
                       "uses without asking (id or name)")
    p.add_argument("ap", nargs="?")
    p.add_argument("--clear", action="store_true", help="forget the remembered one")
    p.set_defaults(func=cmd_wifi)

    p = sub.add_parser("wait-for-device", help="wait until SymbioLink answers (USB or Wi-Fi)")
    p.add_argument("--timeout", dest="wait_timeout", type=float, default=120.0)
    p.set_defaults(func=cmd_wait_for_device)

    p = sub.add_parser("push", help="copy a file to the phone")
    p.add_argument("local")
    p.add_argument("remote", nargs="?", default="C:\\Data\\",
                   help="destination file or folder (default C:\\Data\\)")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("pull", help="copy a file from the phone")
    p.add_argument("remote")
    p.add_argument("local", nargs="?", default=".")
    p.add_argument("--stop", metavar="APP",
                   help="stop this app (uid or name) first, for a file it keeps open")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("screencap", help="save a JPEG screenshot")
    p.add_argument("output", nargs="?", default="screenshot.jpg")
    p.set_defaults(func=cmd_screencap)

    p = sub.add_parser("input", help="press keys, type text or touch the screen (adb shell input)")
    p.add_argument("kind", choices=["key", "text", "tap", "swipe", "longpress", "touch"])
    p.add_argument("values", nargs="+",
                   help="key names (%s), the text to type, or touch coordinates in screen "
                        "pixels: %s" % (KEY_HELP, "; ".join(TOUCH_USAGE.values())))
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

    from symbiolink import featurecli
    featurecli.add_parsers(sub)

    from symbiolink import linkcli
    linkcli.add_parsers(sub)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (RemoteError, proto.ProtocolError, AuthError) as exc:
        print("symdb: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("symdb: connection failed: %s" % exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
