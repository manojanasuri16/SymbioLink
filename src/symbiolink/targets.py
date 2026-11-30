"""Finding phones: `symdb devices` and `-s <serial>` selection (like adb).

A target spec is one of::

    192.168.1.8[:47020]       Wi-Fi
    usb, usb:/dev/ttyACM1     USB through the Linux serial driver
    usblib[:BUS-ADDR[:IF]]    USB through libusb (Windows, macOS, no udev rule)
    bt:00:1D:FD:8A:AD:44[/CH] Bluetooth RFCOMM
    id:3f2a9c0d11e4b7a8       the phone with that id (from symdb devices)

`-s` also accepts a bare phone id (16 hex digits) or a bare Bluetooth
address and turns them into id:/bt: specs.
"""

import os
import re

from . import transport
from .auth import KeyStore

_HEX16 = re.compile(r"^[0-9a-fA-F]{16}$")
_MAC = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(/\d+)?$")


def normalize_spec(spec):
    """Bare phone id -> id:<id>, bare MAC -> bt:<MAC>; others unchanged."""
    spec = (spec or "").strip()
    if _HEX16.match(spec):
        return "id:" + spec.lower()
    if _MAC.match(spec):
        return "bt:" + spec.upper()
    return spec


class Found:
    def __init__(self, spec, transport, model="?", phone_id=None, state="", server=""):
        self.spec = spec
        self.transport = transport
        self.model = model
        self.phone_id = phone_id
        self.state = state
        self.server = server

    def __repr__(self):
        return "<Found %s %s %s>" % (self.spec, self.model, self.phone_id)


def _probe(spec, timeout):
    """hello without authentication: (model, phone id, state, server)."""
    from .device import connect
    store = KeyStore()
    dev = connect(spec, 0, timeout=timeout, hello=False)
    try:
        info = dev.hello(pc_id=store.data.get("pc_id"))
    finally:
        dev.close()
    auth = info.get("auth") or {}
    model = (info.get("device") or {}).get("model") or "?"
    phone_id = auth.get("phone_id")
    if not auth:
        state = "open (server without pairing)"
    elif auth.get("state") == "ok":
        state = "trusted (USB)" if auth.get("trusted") else "ok"
    elif phone_id and store.key_for(phone_id):
        state = "paired"
    else:
        state = "unpaired (symdb pair)"
    return model, phone_id, state, info.get("server", "")


def list_devices(wait=2.0, bt=False, probe=True, timeout=2.5):
    """Every phone reachable now: USB (serial and libusb), Wi-Fi
    announcements, and with bt=True the Bluetooth devices BlueZ knows."""
    found = []
    serial = transport.find_usb_ports()
    for dev in serial:
        spec = "usb:" + dev
        if not probe:
            found.append(Found(spec, "usb"))
            continue
        try:
            model, pid, state, server = _probe(spec, timeout)
        except Exception:  # noqa: BLE001 - the modem port, or no app
            continue
        found.append(Found(spec, "usb", model, pid, state, server))
    if not serial:
        for loc in transport.find_usblib_devices():
            spec = "usblib:" + loc
            if not probe:
                found.append(Found(spec, "usblib"))
                continue
            try:
                model, pid, state, server = _probe(spec, timeout)
            except Exception as exc:  # noqa: BLE001
                found.append(Found(spec, "usblib", state="error: %s" % exc))
                continue
            found.append(Found(spec, "usblib", model, pid, state, server))
    store = KeyStore()
    for ann in transport.discover(wait):
        spec = "%s:%d" % (ann.host, ann.port)
        pid = ann.info.get("id")
        state = ""
        if ann.info.get("auth"):
            state = "paired" if store.key_for(pid) else "unpaired (symdb pair)"
        found.append(Found(spec, "wifi", ann.info.get("model") or "?", pid, state))
    if bt:
        for mac, name in transport.bt_known_devices():
            spec = "bt:" + mac
            if not probe:
                found.append(Found(spec, "bt", name))
                continue
            try:
                model, pid, state, server = _probe(spec, timeout + 4)
            except Exception as exc:  # noqa: BLE001
                found.append(Found(spec, "bt", name, state="no SymbioLink (%s)"
                                   % (str(exc)[:60])))
                continue
            found.append(Found(spec, "bt", model, pid, state, server))
    return found


def resolve_id(phone_id, timeout=8.0):
    """(spec, 0) for the phone with this id: the address it was last seen at
    (keys.json), else USB, then Wi-Fi discovery, then Bluetooth."""
    phone_id = phone_id.lower()
    store = KeyStore()
    entry = store.phones().get(phone_id) or {}
    tried = []
    last = entry.get("last")
    if last:
        tried.append(last)
        try:
            _model, pid, _s, _v = _probe(last, min(timeout, 4.0))
            if pid == phone_id:
                return last, 0
        except Exception:  # noqa: BLE001
            pass
    for item in list_devices(wait=2.0, bt=bool(os.environ.get("SYMDB_BT_SCAN")),
                             probe=True, timeout=min(timeout, 3.0)):
        if item.phone_id == phone_id:
            return item.spec, 0
        tried.append(item.spec)
    raise OSError("no phone with id %s (looked at: %s)" % (phone_id, ", ".join(tried) or "nothing"))
