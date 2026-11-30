"""Phone events (new SMS, missed calls) for symdb notify, symcast or scripts.

    from symbiolink.device import connect
    from symbiolink.events import listen
    for event in listen(connect("192.168.1.5", 47020)):
        print(event)            # {"type": "sms", "from": ..., "text": ...}

The phone answers ``events.subscribe`` with a RES and then pushes each event
as a DATA frame carrying the subscribe request's seq. While subscribed, other
requests on the same connection would interleave with event frames, so use a
dedicated connection, or ``poll()`` (``events.poll``) from an existing one.
"""

import json
import shutil
import subprocess

from . import proto


def subscribe(device):
    """Send events.subscribe; returns (seq, response). Events queued on the
    phone before the call are in response["pending"]."""
    device._send_json(proto.TYPE_REQ, {"op": "events.subscribe", "args": {}})
    seq = device.seq
    while True:
        frame = device._recv()
        if frame.seq != seq:
            continue
        if frame.ftype == proto.TYPE_ERR:
            from .device import RemoteError
            raise RemoteError(frame.json.get("error", "remote error"))
        if frame.ftype == proto.TYPE_RES:
            return seq, frame.json


def parse_event(frame, seq):
    """The event dict in an event DATA frame, or None for any other frame."""
    if frame.ftype != proto.TYPE_DATA or frame.seq != seq:
        return None
    try:
        return json.loads(frame.payload.decode("utf-8"))
    except ValueError:
        return None


def listen(device, pending=True):
    """Yield events forever. The transport is switched to blocking reads (a
    timeout in the middle of a frame would desynchronise the stream)."""
    seq, res = subscribe(device)
    if pending:
        for ev in res.get("pending") or []:
            yield ev
    if hasattr(device.transport, "settimeout"):
        device.transport.settimeout(None)
    while True:
        ev = parse_event(device._recv(), seq)
        if ev is not None:
            yield ev


def poll(device, clear=True):
    """Events queued on the phone since the last poll (no push needed)."""
    return device.request("events.poll", clear=clear).get("events", [])


def describe(event):
    """(title, body) for a desktop notification or a log line."""
    kind = event.get("type")
    if kind == "sms":
        return ("SMS from %s" % (event.get("from") or "?"), event.get("text") or "")
    if kind == "missed_call":
        who = event.get("name") or event.get("number") or "unknown"
        return ("Missed call", who)
    return (str(kind), json.dumps(event, ensure_ascii=False))


def desktop_notify(event):
    """Show a desktop notification with notify-send; False when unavailable."""
    exe = shutil.which("notify-send")
    if not exe:
        return False
    title, body = describe(event)
    try:
        subprocess.run([exe, "-a", "SymbioLink", title, body], timeout=5,
                       check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return True
