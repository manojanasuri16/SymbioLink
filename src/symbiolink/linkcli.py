"""symdb subcommands for the link itself: pair, unpair, forward, reverse."""

import sys
import time

from . import auth as A
from .device import RemoteError, connect


def _open_unauthenticated(args):
    from .cli import target_from_args
    host, port = target_from_args(args)
    dev = connect(host, port, timeout=args.timeout, hello=False)
    store = A.KeyStore()
    dev.hello(pc_id=store.pc_id)
    return dev, store


def _ask_code(info):
    if not sys.stdin.isatty():
        line = sys.stdin.readline()
        return line.strip() or None
    try:
        return input("Type the 6-digit code shown on the phone (%d s): "
                     % int(info.get("expires_s", 120)))
    except EOFError:
        return None


def cmd_pair(args):
    dev, store = _open_unauthenticated(args)
    try:
        auth = dev.auth_info
        if not auth:
            print("this SymbioLink server (%s) has no pairing: it accepts every PC; "
                  "update the phone app" % (dev.hello_info or {}).get("server", "?"))
            return 1
        if auth.get("state") == "ok" and store.key_for(auth.get("phone_id")) and not args.force:
            print("already paired with %s (id %s); --force pairs again"
                  % ((dev.hello_info.get("device") or {}).get("model", "phone"), auth["phone_id"]))
            return 0
        if auth.get("trusted"):
            print("USB session: pairing without a code")
        else:
            print("asking the phone to pair; it now shows a 6-digit code")
        if args.code:
            codes = iter([args.code])
            ask = lambda info: next(codes, None)  # noqa: E731
        else:
            ask = _ask_code
        phone_id = A.pair(dev, store, ask, name=args.name)
        print("paired: phone id %s, key saved in %s" % (phone_id, store.path))
        return 0
    finally:
        dev.close()


def cmd_unpair(args):
    store = A.KeyStore()
    if args.all_local:
        n = len(store.phones())
        for pid in list(store.phones()):
            store.forget(pid)
        print("forgot %d phones on this PC (the phones still list this PC until "
              "you forget it there: Options > Paired PCs > Forget all)" % n)
        return 0
    from .cli import open_device
    dev = open_device(args)
    try:
        phone_id = dev.phone_id
        if not phone_id:
            print("this server has no pairing")
            return 1
        try:
            res = dev.request("pair.forget", all=bool(args.all))
            print("phone forgot %d PC(s)" % int(res.get("forgotten", 0)))
        except RemoteError as exc:
            print("symdb: the phone refused: %s" % exc, file=sys.stderr)
    finally:
        dev.close()
    if store.forget(phone_id):
        print("forgot phone %s on this PC" % phone_id)
    return 0


def cmd_paired(args):
    store = A.KeyStore()
    phones = store.phones()
    if not phones:
        print("no paired phones (symdb pair)")
    for pid, entry in sorted(phones.items()):
        print("%s  %-14s last %s" % (pid, entry.get("model", "?"), entry.get("last", "?")))
    return 0


# ------------------------------------------------------------- tunnels
def _run_tunnels(args, forwards, reverses, proxy):
    from . import tunnel
    from .cli import open_device
    dev = open_device(args)
    caps = ((dev.hello_info or {}).get("caps") or {})
    if "forward" not in caps:
        dev.close()
        print("symdb: this SymbioLink server (%s) has no port forwarding (0.6.0+)"
              % (dev.hello_info or {}).get("server", "?"), file=sys.stderr)
        return 2
    quiet = getattr(args, "quiet", False)
    log = (lambda m: None) if quiet else (lambda m: print(m, file=sys.stderr))
    mux = tunnel.Mux(dev, log=log)
    opened = []
    try:
        for local, remote in forwards:
            lh, lp = tunnel.parse_tcp(local)
            rh, rp = tunnel.parse_tcp(remote, need_host=True)
            f = tunnel.Forward(mux, (lh, lp), rh, rp)
            opened.append(f)
            print("forward  PC %s:%d -> phone -> %s:%d" % (f.local + (rh, rp)))
        if proxy:
            px = tunnel.Proxy(log=log if args.verbose else (lambda m: None))
            reverses = list(reverses) + [("tcp:%d" % proxy, "tcp:127.0.0.1:%d" % px.server_address[1])]
            print("proxy    phone 127.0.0.1:%d -> PC HTTP/HTTPS proxy -> internet" % proxy)
            print("         set the phone's access point proxy to 127.0.0.1 port %d "
                  "(README: 'Internet through the PC')" % proxy)
        for phone, target in reverses:
            _h, pp = tunnel.parse_tcp(phone)
            th, tp = tunnel.parse_tcp(target, need_host=True)
            tunnel.Reverse(mux, pp, (th, tp))
            if not (proxy and pp == proxy):
                print("reverse  phone 127.0.0.1:%d -> PC -> %s:%d" % (pp, th, tp))
        print("running; Ctrl+C stops (other symdb commands take over the phone's "
              "single connection and end these tunnels)")
        sys.stdout.flush()
        while not mux.closed.wait(1.0):
            if args.duration and time.time() - START[0] > args.duration:
                break
        if mux.closed.is_set():
            print("symdb: link to the phone closed (%s)" % (mux.error or "?"), file=sys.stderr)
            return 2
        return 0
    finally:
        for f in opened:
            f.close()
        mux.close()


START = [time.time()]


def cmd_forward(args):
    pairs = list(zip(args.specs[0::2], args.specs[1::2]))
    if not pairs or len(args.specs) % 2:
        raise SystemExit("usage: symdb forward tcp:LOCAL HOST:PORT [tcp:LOCAL2 HOST2:PORT2 ...]")
    START[0] = time.time()
    return _run_tunnels(args, pairs, _pairs(args.reverse), args.proxy)


def cmd_reverse(args):
    pairs = list(zip(args.specs[0::2], args.specs[1::2]))
    if len(args.specs) % 2 or (not pairs and not args.proxy):
        raise SystemExit("usage: symdb reverse tcp:PHONEPORT tcp:PCHOST:PCPORT ... | --proxy [PORT]")
    START[0] = time.time()
    return _run_tunnels(args, _pairs(args.forward), pairs, args.proxy)


def _pairs(items):
    out = []
    for item in items or []:
        a, sep, b = item.partition("=")
        if not sep:
            raise SystemExit("expected A=B (e.g. tcp:8000=example.com:80), got %r" % item)
        out.append((a, b))
    return out


def add_parsers(sub):
    p = sub.add_parser("pair", help="pair this PC with the phone (type the code it shows)")
    p.add_argument("--code", help="the 6-digit code (else asked on the terminal)")
    p.add_argument("--name", help="name the phone lists this PC under (default: hostname)")
    p.add_argument("--force", action="store_true", help="pair again even if already paired")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("unpair", help="forget the pairing on the phone and on this PC")
    p.add_argument("--all", action="store_true", help="make the phone forget every PC")
    p.add_argument("--all-local", action="store_true",
                   help="only forget every phone on this PC (no connection)")
    p.set_defaults(func=cmd_unpair)

    p = sub.add_parser("paired", help="list the phones this PC is paired with")
    p.set_defaults(func=cmd_paired)

    p = sub.add_parser("forward", help="PC port -> phone -> host:port (adb forward)",
                       description="PC listens on LOCAL; each connection is opened by the "
                                   "phone to HOST:PORT (the phone's own services on "
                                   "127.0.0.1, or its network). Runs until Ctrl+C.")
    p.add_argument("specs", nargs="*", metavar="tcp:LOCAL HOST:PORT")
    p.add_argument("-R", "--reverse", action="append", metavar="tcp:PHONE=tcp:HOST:PORT",
                   help="also a reverse tunnel in the same session")
    p.add_argument("--proxy", type=int, nargs="?", const=8080, default=0, metavar="PORT",
                   help="also the internet proxy on the phone's 127.0.0.1:PORT (8080)")
    p.add_argument("--duration", type=float, default=0, help=argparse_suppress())
    p.add_argument("-v", "--verbose", action="store_true", help="log every proxied request")
    p.add_argument("-q", "--quiet", action="store_true")
    p.set_defaults(func=cmd_forward)

    p = sub.add_parser("reverse", help="phone 127.0.0.1:PORT -> PC host:port; --proxy "
                       "gives phone apps the PC's internet (adb reverse)",
                       description="The phone listens on 127.0.0.1:PHONEPORT (loopback "
                                   "only); each connection is joined to PCHOST:PCPORT as "
                                   "seen from this PC. --proxy [PORT] runs an HTTP/HTTPS "
                                   "proxy on the PC and exposes it on the phone at "
                                   "127.0.0.1:PORT (default 8080). Runs until Ctrl+C.")
    p.add_argument("specs", nargs="*", metavar="tcp:PHONEPORT tcp:PCHOST:PCPORT")
    p.add_argument("--proxy", type=int, nargs="?", const=8080, default=0, metavar="PORT",
                   help="HTTP/HTTPS proxy for phone apps on 127.0.0.1:PORT (default 8080)")
    p.add_argument("-L", "--forward", action="append", metavar="tcp:LOCAL=HOST:PORT",
                   help="also a forward tunnel in the same session")
    p.add_argument("--duration", type=float, default=0, help=argparse_suppress())
    p.add_argument("-v", "--verbose", action="store_true", help="log every proxied request")
    p.add_argument("-q", "--quiet", action="store_true")
    p.set_defaults(func=cmd_reverse)


def argparse_suppress():
    import argparse
    return argparse.SUPPRESS
