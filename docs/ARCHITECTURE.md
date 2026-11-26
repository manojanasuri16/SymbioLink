# Architecture

Three rules hold the project together:

1. **The protocol knows nothing about the device.** Screen size, touch, key
   codes and API availability are reported by the phone, never assumed.
2. **The protocol knows nothing about the transport.** TCP today; a serial or
   USB-network transport must be addable without touching commands.
3. **Unsupported is a result, not an exception.** Every command answers with
   `ok` or with a reason, and `symadb caps` shows the whole picture.

```
┌──────────────────────── PC ────────────────────────┐
│ symadb (CLI)          symscrcpy (Phase 2)          │
│      \                    /                        │
│       symbridge.device  (requests, data frames)    │
│       symbridge.proto   (SB/1 framing)             │
│       symbridge.transport (TCP now, others later)  │
└───────────────────────┬────────────────────────────┘
                        │ SB/1 over TCP 47020
┌───────────────────────┴────────────────────────────┐
│ sbserver.py   app UI, socket callbacks, dispatch   │
│ handlers.py   capabilities + commands              │
│   ├── platform adapter (s60v3.py)                  │
│   │     ├── symbridge.pyd   (native, optional)     │
│   │     └── PyS60 modules   (graphics, sysinfo, os)│
│   └── device profile (n79.py)  data only           │
└────────────────────────────────────────────────────┘
```

## Layers

**`pc/symbridge/proto.py` / `phone/server/proto.py`** - the SB/1 frame codec,
implemented twice: `struct`/`binascii` on the PC, hand-rolled byte packing with
a pure-Python CRC32 on the phone (PyS60 has no usable `struct`/`zlib`). The
tests for both use the same vectors.

**`pc/symbridge/device.py`** - the request side: one JSON `REQ` out, one JSON
`RES` or `ERR` back, optionally followed by `DATA` frames whose length the
response declared. `push` is `fs.write` → N data frames → `fs.write.end`, and
the phone verifies the byte count.

**`pc/symadb`** - the CLI. Target resolution order: `-s host:port`,
`$SYMADB_DEVICE`, the last `connect` (kept in
`~/.config/symbianbridge/state.json`), then a single discovered phone.

**`phone/server/sbserver.py`** - the app. Canvas status screen, a listening
socket, one client at a time, a send queue (PyS60 `send` may be partial), UDP
announcements every ~5 s. All I/O is callback-driveable and re-armed from a
single `Ao_timer` tick, which is what keeps it reliable on PyS60.

**`phone/server/handlers.py`** - commands. No hardware imports: it asks the
platform for `info()`, `battery()` and `screen_image()`, so the whole command
layer runs in `tests/test_phone_server.py` on a PC with a fake platform.

**`phone/platforms/s60v3.py`** - everything version-specific: which PyS60
modules exist, what a capability's state is, how a screenshot is taken. A
second adapter (S60 5th Edition / Symbian^3) means one more module, not a
branch inside the server.

**`phone/devices/n79.py` + `profiles/n79.json`** - data: screen size, touch,
key map, notes. `profiles/` is the machine-readable mirror used by PC tools and
documentation.

**`phone/native/symbridge/`** - the native module: `screen_size()`,
`capture(image)`, `device_facts()` (HAL + real capability list),
`capabilities()`. Built with `abld build gcce urel`, installed to `\sys\bin`
through the SIS.

## Capability model

Each feature reports one of:

| State | Meaning |
|---|---|
| `ok` | works |
| `degraded` | works with a documented limitation (e.g. PyS60 screenshot instead of native) |
| `unsupported` | the API is missing or refused |
| `blocked` | needs code that is not written yet (native helper) |
| `unverified` | designed for, not proven on hardware (USB) |

`hello` carries the full table; `caps` returns it on demand. `symadb caps`
prints it as JSON, so scripts can gate on it.

## PyS60 rules the server follows

These come from `localsend-py22/docs/PYS60-NOTES.md` and were found on this
phone, not in a manual:

- one thread only: the main thread has the active scheduler, others deadlock on
  `socket()`;
- `socket.close()` also stops the access point and the shared socket server:
  `shutdown(2)` and drop the reference instead, close only on exit;
- `bind(("0.0.0.0", port))`; an empty address is rejected;
- `accept()` reports a bogus peer address, so discovery runs phone → PC over
  UDP and the PC takes the address from the datagram;
- partial reads and partial sends are normal: the parser buffers, the send queue
  tracks how much was written;
- ~16 message slots: one connection at a time, no port scanning from the phone.

## Adding a device

1. Add `phone/devices/<name>.py` with the screen size, touch flag and key map
   (py2.2 syntax), and the same data to `profiles/<name>.json`.
2. Register it in `phone/devices/__init__.py` if it needs a non-default profile.
3. Run it: `symadb shell info` must report the new profile and screen size. If
   the OS generation differs (S60 5th Edition, Symbian^3), add a platform
   adapter instead and pick it with `phone/platforms/__init__.py`.

## Adding a transport

Implement the same three calls the TCP transport has (`open`, `recv`,
`sendall`) on the PC, and a frame source/sink on the phone. SB/1 is a byte
stream protocol with a 16-byte header, so a serial link needs no protocol change
- only a transport that reads and writes bytes. Nothing above the transport
layer may learn about USB or Wi-Fi.
