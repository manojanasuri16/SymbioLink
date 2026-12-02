"""symdb subcommands for the 0.6 feature ops: notify, sms, contacts, camera,
audio, backup, restore and the phone-side Python shell (symdb shell py).
Registered from cli.build_parser via add_parsers()."""

import json
import socket
import os
import sys
import time

from . import events as phone_events

BIG_FILE = 256 * 1024       # bigger files are pulled in log.read chunks
CHUNK = 65536
IMPORT_VCF = "C:\\Data\\symbiolink_import.vcf"


def _open(args):
    from .cli import open_device
    return open_device(args)


# ------------------------------------------------------------------ notify
def cmd_notify(args):
    dev = _open(args)
    desktop = not args.no_desktop
    try:
        for ev in phone_events.listen(dev, pending=not args.new_only):
            title, body = phone_events.describe(ev)
            stamp = time.strftime("%H:%M:%S", time.localtime(ev.get("ts") or time.time()))
            if args.json:
                print(json.dumps(ev, ensure_ascii=False), flush=True)
            else:
                print("%s %s: %s" % (stamp, title, body), flush=True)
            if desktop and not phone_events.desktop_notify(ev):
                desktop = False
                print("(notify-send not found: desktop notifications off)",
                      file=sys.stderr)
    finally:
        dev.close()
    return 0


# --------------------------------------------------------------------- sms
def cmd_sms(args):
    dev = _open(args)
    try:
        if args.action == "list":
            res = dev.request("sms.list", folder=args.folder, limit=args.limit)
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                return 0
            for m in res.get("messages", []):
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(m.get("time") or 0))
                flag = "*" if m.get("unread") else " "
                print("%s%s %-16s %s" % (flag, when, m.get("address", ""),
                                          (m.get("text") or "").replace("\n", " ")))
            print("(%d of %d in %s)" % (len(res.get("messages", [])),
                                        res.get("total", 0), res.get("folder")),
                  file=sys.stderr)
            return 0
        # send
        if not args.number or not args.text:
            raise SystemExit("usage: symdb sms send NUMBER TEXT --yes")
        text = " ".join(args.text)
        if not args.yes:
            print("not sent: this sends a real SMS (costs money) to %s; add --yes"
                  % args.number, file=sys.stderr)
            return 1
        res = dev.request_slow("sms.send", 60.0, number=args.number, text=text,
                               confirm=True)
        print("sent %d characters to %s" % (res.get("length", 0), res.get("number")))
        return 0
    finally:
        dev.close()


# ---------------------------------------------------------------- contacts
def export_contacts(dev):
    head = dev.request_slow("contacts.export", 120.0)
    size = int(head.get("size", 0))
    return head, dev.recv_data(size) if size else b""


def import_contacts(dev, data):
    dev.write_file(IMPORT_VCF, data=data)
    return dev.request_slow("contacts.import", 120.0, path=IMPORT_VCF, remove=True)


def cmd_contacts(args):
    dev = _open(args)
    try:
        if args.action == "list":
            res = dev.request_slow("contacts.list", 120.0)
            for c in res.get("contacts", []):
                print("%-30s %s" % (c.get("name", ""), ", ".join(c.get("numbers", []))))
            print("(%d contacts)" % res.get("count", 0), file=sys.stderr)
        elif args.action == "export":
            out = args.file or "contacts.vcf"
            head, data = export_contacts(dev)
            with open(out, "wb") as fh:
                fh.write(data)
            print("exported %d contacts -> %s (%d bytes)" % (head.get("count", 0), out, len(data)))
        else:  # import
            if not args.file:
                raise SystemExit("usage: symdb contacts import FILE.vcf")
            with open(args.file, "rb") as fh:
                res = import_contacts(dev, fh.read())
            print("imported %s contacts" % res.get("imported"))
    finally:
        dev.close()
    return 0


# ------------------------------------------------------------------ camera
def cmd_camera(args):
    size = None
    if args.size:
        try:
            w, h = args.size.lower().split("x")
            size = [int(w), int(h)]
        except ValueError:
            raise SystemExit("--size must look like 640x480")
    dev = _open(args)
    try:
        req = {"quality": args.quality}
        if size:
            req["size"] = size
        if args.front:
            req["position"] = 1
        head = dev.request_slow("camera.snap", 60.0, **req)
        blob = dev.recv_data(int(head.get("size", 0)))
    finally:
        dev.close()
    with open(args.output, "wb") as fh:
        fh.write(blob)
    print("saved %s (%dx%d, %d bytes)" % (args.output, head.get("width", 0),
                                          head.get("height", 0), len(blob)))
    return 0


# ------------------------------------------------------------------- audio
def cmd_audio(args):
    remote = "C:\\Data\\symbiolink_rec" + os.path.splitext(args.output)[1].lower()
    if not remote.endswith((".wav", ".amr")):
        raise SystemExit("output must end in .wav or .amr (the phone picks the format by name)")
    dev = _open(args)
    try:
        dev.request_slow("audio.record", 30.0, path=remote, seconds=args.seconds)
        print("recording %.1f s on the phone..." % args.seconds, file=sys.stderr)
        deadline = time.time() + args.seconds + 30
        time.sleep(args.seconds)
        while True:
            st = dev.request("audio.status")
            if not st.get("recording"):
                break
            if time.time() > deadline:
                dev.request("audio.stop")
                break
            time.sleep(0.5)
        data = read_file_any(dev, remote, int(st.get("size", 0) or 0))
        try:
            dev.rm(remote)
        except Exception:
            pass
    finally:
        dev.close()
    with open(args.output, "wb") as fh:
        fh.write(data)
    print("saved %s (%d bytes)" % (args.output, len(data)))
    return 0


# -------------------------------------------------------- backup / restore
def read_file_any(dev, path, size):
    """fs.read for small files; log.read chunks for big ones so the phone
    never holds a whole video in RAM."""
    if size <= BIG_FILE:
        return dev.read_file(path)
    out = bytearray()
    offset = 0
    while True:
        head, blob = dev.log_read(path, offset=offset, max_bytes=CHUNK)
        out.extend(blob)
        offset = int(head.get("offset", offset))
        if not blob or offset >= int(head.get("file_size", 0)):
            return bytes(out)


def walk(dev, root):
    """(remote_path, size) of every file under root (phone paths)."""
    stack = [root.rstrip("\\") + "\\"]
    while stack:
        folder = stack.pop()
        listing = dev.ls(folder)
        if listing.get("error"):
            print("skip %s: %s" % (folder, listing["error"]), file=sys.stderr)
            continue
        for e in listing.get("entries", []):
            full = folder + e["name"]
            if e.get("dir"):
                stack.append(full + "\\")
            else:
                yield full, int(e.get("size", 0))


def _local_for(base, remote):
    drive, _, rest = remote.partition(":")
    parts = [p for p in rest.split("\\") if p]
    return os.path.join(base, "files", drive.upper(), *parts)


def cmd_backup(args):
    os.makedirs(args.dir, exist_ok=True)
    dev = _open(args)
    manifest = {"files": [], "skipped": [], "time": int(time.time())}
    try:
        files = list(walk(dev, args.root))
        total = sum(s for _, s in files) or 1
        done = 0
        for i, (remote, size) in enumerate(files, 1):
            sys.stderr.write("\r[%d/%d] %3d%% %s" % (i, len(files), done * 100 // total,
                                                     remote[-50:].ljust(50)))
            sys.stderr.flush()
            try:
                data = read_file_any(dev, remote, size)
            except Exception as exc:  # locked or vanished file
                manifest["skipped"].append({"path": remote, "error": str(exc)})
                continue
            local = _local_for(args.dir, remote)
            os.makedirs(os.path.dirname(local), exist_ok=True)
            with open(local, "wb") as fh:
                fh.write(data)
            manifest["files"].append({"path": remote, "size": len(data)})
            done += size
        sys.stderr.write("\n")
        if not args.no_sms:
            sms = {}
            for folder in ("inbox", "sent"):
                try:
                    sms[folder] = dev.request_slow("sms.list", 120.0, folder=folder,
                                                   limit=500).get("messages", [])
                except Exception as exc:
                    sms[folder] = {"error": str(exc)}
            with open(os.path.join(args.dir, "sms.json"), "w", encoding="utf-8") as fh:
                json.dump(sms, fh, indent=1, ensure_ascii=False)
            print("sms: %s" % ", ".join("%s %s" % (k, len(v) if isinstance(v, list) else "failed")
                                        for k, v in sms.items()))
        if not args.no_contacts:
            try:
                head, vcf = export_contacts(dev)
                with open(os.path.join(args.dir, "contacts.vcf"), "wb") as fh:
                    fh.write(vcf)
                print("contacts: %d" % head.get("count", 0))
            except Exception as exc:
                print("contacts: failed (%s)" % exc, file=sys.stderr)
    finally:
        dev.close()
    with open(os.path.join(args.dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1)
    print("backed up %d files (%d skipped) -> %s" % (len(manifest["files"]),
                                                    len(manifest["skipped"]), args.dir))
    return 0


def cmd_restore(args):
    base = os.path.join(args.dir, "files")
    todo = []
    for drive in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        top = os.path.join(base, drive)
        for dirpath, _, names in os.walk(top):
            for name in names:
                local = os.path.join(dirpath, name)
                rel = os.path.relpath(local, top).replace(os.sep, "\\")
                todo.append((local, "%s:\\%s" % (drive, rel)))
    dev = _open(args)
    try:
        made = set()
        for i, (local, remote) in enumerate(todo, 1):
            sys.stderr.write("\r[%d/%d] %s" % (i, len(todo), remote[-60:].ljust(60)))
            sys.stderr.flush()
            folder = remote.rsplit("\\", 1)[0]
            parts = folder.split("\\")
            for n in range(2, len(parts) + 1):
                sub = "\\".join(parts[:n])
                if sub not in made:
                    try:
                        dev.mkdir(sub)
                    except Exception:
                        pass
                    made.add(sub)
            try:
                dev.write_file(remote, local_path=local)
            except Exception as exc:
                print("\nfailed %s: %s" % (remote, exc), file=sys.stderr)
        if todo:
            sys.stderr.write("\n")
        vcf = os.path.join(args.dir, "contacts.vcf")
        if not args.no_contacts and os.path.isfile(vcf):
            with open(vcf, "rb") as fh:
                res = import_contacts(dev, fh.read())
            print("contacts: imported %s (duplicates are not merged)" % res.get("imported"))
        if os.path.isfile(os.path.join(args.dir, "sms.json")):
            print("sms: not restored (PyS60 1.4.5 cannot create messages in the inbox)")
    finally:
        dev.close()
    print("restored %d files" % len(todo))
    return 0


# ---------------------------------------------------------------- py shell
PY_TIMEOUT = 120.0


class PyTimeout(Exception):
    pass


def py_exec(dev, code, reset=False, timeout=None):
    args = {"code": code}
    if reset:
        args["reset"] = True
    seconds = PY_TIMEOUT if timeout is None else timeout
    try:
        return dev.request_slow("py.exec", seconds, **args)
    except (socket.timeout, TimeoutError):
        raise PyTimeout(
            "the phone did not answer within %g s. The call is probably still running there "
            "(a blocked socket cannot be interrupted); the link is now out of step, so "
            "reconnect. The phone is busy until the call returns; if it never does, restart "
            "SymbioLink on the phone. Use --timeout to wait longer." % seconds)


def _show(res):
    if res.get("out"):
        sys.stdout.write(res["out"])
    if res.get("result") is not None:
        print(res["result"])
    if res.get("error"):
        sys.stderr.write(res["error"])
        if not res["error"].endswith("\n"):
            sys.stderr.write("\n")
    sys.stdout.flush()


def shell_py(args, dev, rest):
    code = None
    if rest[:1] == ["-c"]:
        code = " ".join(rest[1:])
    elif getattr(args, "code", None):
        code = args.code
    if code is not None:
        try:
            res = py_exec(dev, code, timeout=getattr(args, "py_timeout", None))
        except PyTimeout as err:
            print("symdb: " + str(err), file=sys.stderr)
            return 124
        _show(res)
        return 0 if res.get("ok") else 1
    import codeop
    print("PyS60 shell on the phone (Python 2.2). Ctrl-D quits, :reset clears names.")
    buf = []
    while True:
        try:
            line = input("... " if buf else ">>> ")
        except EOFError:
            print()
            return 0
        if not buf and line.strip() == ":reset":
            py_exec(dev, "None", reset=True)
            continue
        buf.append(line)
        src = "\n".join(buf)
        try:
            complete = codeop.compile_command(src, "<symdb>", "single")
        except SyntaxError:
            complete = True   # let the phone report it (Python 2 syntax differs)
        if complete is None and line.strip():
            continue
        buf = []
        if src.strip():
            try:
                _show(py_exec(dev, src, timeout=getattr(args, "py_timeout", None)))
            except PyTimeout as err:
                print("symdb: " + str(err), file=sys.stderr)
                return 124


# --------------------------------------------------------------- clipboard
def cmd_clip(args):
    dev = _open(args)
    try:
        if args.action == "get":
            res = dev.request("clip.get")
            if args.json:
                print(json.dumps(res, ensure_ascii=False))
                return 0
            sys.stdout.write(res.get("text") or "")
            if res.get("text") and not res["text"].endswith("\n") and sys.stdout.isatty():
                sys.stdout.write("\n")
            sys.stdout.flush()
            if res.get("truncated"):
                print("(truncated: the clipboard holds %d characters)" % res.get("length", 0),
                      file=sys.stderr)
            return 0
        text = clip_text_arg(args.text)
        res = dev.request("clip.set", text=text)
        print("clipboard set (%d characters)" % res.get("length", len(text)), file=sys.stderr)
        return 0
    finally:
        dev.close()


def clip_text_arg(words, stdin=None):
    """`symdb clip set WORDS...`, or `-` to read the text from stdin."""
    if not words:
        raise SystemExit("usage: symdb clip set TEXT  (or - to read stdin)")
    if words == ["-"]:
        data = (stdin or sys.stdin).read()
        return data[:-1] if data.endswith("\n") and data.count("\n") == 1 else data
    return " ".join(words)


# ------------------------------------------------------------ background server
DAEMON_OFF = "C:\\Data\\symbiolinkd_off.txt"
BOOT_APP = "C:\\Data\\symbiolink_boot_app.txt"


def is_daemon(hello):
    """True when the phone side answering is symbiolinkd (the background
    server), not the PyS60 app."""
    hello = hello or {}
    return bool(hello.get("daemon")) or str(hello.get("server", "")).startswith("symbiolinkd")


def _rm_quiet(dev, path):
    try:
        dev.rm(path)
    except Exception:  # RemoteError: not there
        pass


def cmd_daemon(args):
    dev = _open(args)
    try:
        hello = dev.hello_info or {}
        daemon = is_daemon(hello)
        if args.action == "status":
            print("server: %s (%s)" % (hello.get("server", "?"),
                                       "background server symbiolinkd" if daemon
                                       else "SymbioLink app"))
            ops = ((hello.get("caps") or {}).get("daemon") or {}).get("ops")
            if daemon and ops:
                print("ops: %s" % " ".join(ops))
            return 0
        if args.action == "app":
            if not daemon:
                print("the SymbioLink app is already running", file=sys.stderr)
                return 0
            res = dev.request("app.py")
            if not res.get("ok"):
                print("could not start the app: %s" % res.get("result"), file=sys.stderr)
                return 1
            print("starting the SymbioLink app; reconnect in ~%d s"
                  % res.get("reconnect_after", 12), file=sys.stderr)
            return 0
        if args.action == "off":
            dev.write_file(DAEMON_OFF, data=b"delete this file to turn symbiolinkd on again\n")
            print("symbiolinkd off (it exits within 5 s; the app keeps working)", file=sys.stderr)
            return 0
        if args.action == "on":
            _rm_quiet(dev, DAEMON_OFF)
            print("symbiolinkd on (starts with the app or at the next boot)", file=sys.stderr)
            return 0
        if args.action == "boot-app":
            if args.value == "on":
                dev.write_file(BOOT_APP, data=b"symbiolinkd starts the SymbioLink app at boot\n")
            elif args.value == "off":
                _rm_quiet(dev, BOOT_APP)
            else:
                raise SystemExit("usage: symdb daemon boot-app on|off")
            print("start the app at boot: %s" % args.value, file=sys.stderr)
            return 0
        raise SystemExit("unknown action %r" % args.action)
    finally:
        dev.close()


# ------------------------------------------------------------------ parsers
def add_parsers(sub):
    p = sub.add_parser("notify", help="print phone events (new SMS, missed calls) "
                       "and show desktop notifications")
    p.add_argument("--no-desktop", action="store_true", help="do not call notify-send")
    p.add_argument("--json", action="store_true", help="one JSON object per line")
    p.add_argument("--new-only", action="store_true",
                   help="skip events queued on the phone before connecting")
    p.set_defaults(func=cmd_notify)

    p = sub.add_parser("sms", help="list or send SMS")
    p.add_argument("action", choices=["list", "send"])
    p.add_argument("number", nargs="?")
    p.add_argument("text", nargs="*")
    p.add_argument("--folder", choices=["inbox", "sent", "outbox", "draft"], default="inbox")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.add_argument("--yes", action="store_true", help="send: really send the SMS")
    p.set_defaults(func=cmd_sms)

    p = sub.add_parser("contacts", help="list, export (vCard) or import contacts")
    p.add_argument("action", choices=["list", "export", "import"])
    p.add_argument("file", nargs="?", help="export: output .vcf (default contacts.vcf); import: input")
    p.set_defaults(func=cmd_contacts)

    p = sub.add_parser("camera", help="take a photo with the phone camera")
    p.add_argument("action", choices=["snap"])
    p.add_argument("output", nargs="?", default="photo.jpg")
    p.add_argument("--size", help="WxH, one the camera offers (default 640x480)")
    p.add_argument("--quality", type=int, default=75)
    p.add_argument("--front", action="store_true", help="second camera")
    p.set_defaults(func=cmd_camera)

    p = sub.add_parser("audio", help="record from the phone microphone, then pull it")
    p.add_argument("action", choices=["record"])
    p.add_argument("output", nargs="?", default="recording.wav")
    p.add_argument("--seconds", type=float, default=5.0)
    p.set_defaults(func=cmd_audio)

    p = sub.add_parser("backup", help="pull C:\\Data, SMS (JSON) and contacts (.vcf)")
    p.add_argument("dir")
    p.add_argument("--root", default="C:\\Data", help="phone folder to copy (default C:\\Data)")
    p.add_argument("--no-sms", action="store_true")
    p.add_argument("--no-contacts", action="store_true")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("restore", help="push a backup back (files + contacts; not SMS)")
    p.add_argument("dir")
    p.add_argument("--no-contacts", action="store_true")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("clip", help="read or set the phone clipboard (plain text)")
    p.add_argument("action", choices=["get", "set"])
    p.add_argument("text", nargs="*", help="set: the text, or - to read stdin")
    p.add_argument("--json", action="store_true", help="get: print the reply as JSON")
    p.set_defaults(func=cmd_clip)

    p = sub.add_parser("daemon", help="the background server symbiolinkd: status, start "
                       "the full app, turn it off/on, start the app at boot")
    p.add_argument("action", choices=["status", "app", "off", "on", "boot-app"])
    p.add_argument("value", nargs="?", help="boot-app: on or off")
    p.set_defaults(func=cmd_daemon)
