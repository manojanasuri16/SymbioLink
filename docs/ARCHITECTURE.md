# Architecture

Three rules hold the project together:

1. **The protocol knows nothing about the device.** Screen size, touch, key
   codes and API availability are reported by the phone, never assumed.
2. **The protocol knows nothing about the transport.** Wi-Fi TCP and the USB
   cable carry the same SL/1 bytes; a new transport must be addable without
   touching commands.
3. **Unsupported is a result, not an exception.** Every command answers with
   `ok` or with a reason, and `symdb caps` shows the whole picture.

```
┌──────────────────────── PC ────────────────────────┐
│ symdb (CLI)          symcast (PyQt5 viewer)     │
│      \                    /                        │
│       symbiolink.device  (requests, data frames)    │
│       symbiolink.proto   (SL/1 framing)             │
│       symbiolink.transport (TCP, serial relay)     │
└───────────────────────┬────────────────────────────┘
                        │ SL/1 over TCP 47020 (Wi-Fi)
                        │ or USB CDC-ACM -> symbiolink_usb.exe -> 127.0.0.1:47020
┌───────────────────────┴────────────────────────────┐
│ linkserver.py   app UI, socket callbacks, dispatch   │
│ handlers.py   capabilities + commands              │
│   ├── platform adapter (s60v3.py)                  │
│   │     ├── _symbiolink.pyd   (native, optional)     │
│   │     └── PyS60 modules   (graphics, sysinfo, os)│
│   └── device profile (n79.py)  data only           │
│ symbiolink_usb.exe     USB relay: ACM::1 <-> 127.0.0.1:47020│
└────────────────────────────────────────────────────┘
```

## Layers

**`src/symbiolink/proto.py` / `phone/server/proto.py`** - the SL/1 frame codec,
implemented twice: `struct`/`binascii` on the PC, hand-rolled byte packing with
a pure-Python CRC32 on the phone (PyS60 has no usable `struct`/`zlib`). The
tests for both use the same vectors.

**`src/symbiolink/transport.py`** - the byte transports: TCP to `host:47020`, and
the USB serial transport (`SerialTransport`, stdlib only) that opens the
`/dev/ttyACM*` whose USB parent has idVendor `0421`.

**`src/symbiolink/device.py`** - the request side: one JSON `REQ` out, one JSON
`RES` or `ERR` back, optionally followed by `DATA` frames whose length the
response declared. `push` is `fs.write` → N data frames → `fs.write.end`, and
the phone verifies the byte count. While a stream runs, the same connection
carries `DATA` frames for the stream and the `RES` of other requests; they are
told apart by seq.

**`symdb`** (`src/symbiolink/cli.py`) - the CLI. Target resolution order: `-s host:port`,
`$SYMDB_DEVICE`, the last `connect` (kept in
`~/.config/symbiolink/state.json`), then a single discovered phone.

**`symcast`** (`src/symbiolink/symcast.py`, `mirror.py`) - the PyQt5 viewer (0.2.0). It opens one connection, starts
`screen.stream`, draws the JPEG frames and sends `input.key` / `input.text` from
the keyboard and the on-screen keypad. `--record` writes MJPEG AVI through
ffmpeg. `--fake` runs it against `tests/fake_phone.py`.

**`phone/server/linkserver.py`** - the app. Canvas status screen, a listening
socket, one client at a time, a send queue (PyS60 `send` may be partial), UDP
announcements every ~5 s. All I/O is callback-driveable and re-armed from a
single `Ao_timer` tick, which is what keeps it reliable on PyS60.

**`phone/server/handlers.py`** - commands. No hardware imports: it asks the
platform for `info()`, `battery()` and `screen_image()`, so the whole command
layer runs in `tests/test_phone_server.py` on a PC with a fake platform.

**`phone/native/symbiolink_usb/`** - `symbiolink_usb.exe`, the USB relay (UID `0xE7A3D5F8`). It
starts automatically when the app launches (the menu item **Start USB relay**
starts it again if needed), opens the first free CDC-ACM port (tries `ACM::0`,
which the phone's modem holds in PC Suite mode, then `ACM::1`, which it uses), and copies bytes both
ways to the server on `127.0.0.1:47020`. The TCP session opens on the first
serial bytes and closes when the PC drops DTR/RTS. It logs to
`E:\symbiolink_usb_log.txt` (else `C:\Data\symbiolink_usb_log.txt`). The server does not parse
the bytes; it cannot tell the cable from Wi-Fi.

**`phone/platforms/s60v3.py`** - everything version-specific: which PyS60
modules exist, what a capability's state is, how a screenshot is taken. A
second adapter (S60 5th Edition / Symbian^3) means one more module, not a
branch inside the server.

**`phone/devices/n79.py` + `profiles/n79.json`** - data: screen size, touch,
key map, notes. `profiles/` is the machine-readable mirror used by PC tools and
documentation.

**`phone/native/_symbiolink/`** - the native module: `screen_size()`,
`capture(image)`, `device_facts()` (HAL + real capability list),
`capabilities()`, and from 0.2.0 the key path: `inject_key(scan, action)` (via
`RWsSession::SimulateRawEvent`, scan codes, needs SwEvent) and `send_char(code)`
(via `RWsSession::SimulateKeyEvent`). Built with `abld build gcce urel`,
installed to `\sys\bin` through the SIS.

UIDs: the app is `0xE7A3D601`; the `_symbiolink.pyd` is `0xE7A3D5F7` (moved in
0.2.0); `symbiolink_usb.exe` is `0xE7A3D5F8` (added in 0.3.0). The app and the pyd both
hold SwEvent. Because the pyd UID changed in 0.2.0, an 0.1.x install must be
uninstalled before the new package goes on.

### Developer override folder

For development only. `C:\Data\symbiolink\dev\` is used only if it contains a
file named `ENABLED`; then newer `.py` files in that folder replace the
installed ones. Files pushed while the app runs land in `dev\incoming\` and are
moved in at the next start. A leftover folder without `ENABLED` does nothing, so
the installed code is what runs on a normal phone.

## Capability model

Each feature reports one of:

| State | Meaning |
|---|---|
| `ok` | works |
| `degraded` | works with a documented limitation (e.g. PyS60 screenshot instead of native) |
| `unsupported` | the API is missing or refused |
| `blocked` | needs code that is not written yet (native helper) |
| `unverified` | designed for, not yet proven on hardware |

`hello` carries the full table; `caps` returns it on demand. `symdb caps`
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
3. Run it: `symdb shell info` must report the new profile and screen size. If
   the OS generation differs (S60 5th Edition, Symbian^3), add a platform
   adapter instead and pick it with `phone/platforms/__init__.py`.

## Adding a transport

Implement the same three calls the TCP transport has (`open`, `recv`,
`sendall`) on the PC, and a frame source/sink on the phone. SL/1 is a byte
stream protocol with a 16-byte header, so a serial link needs no protocol change
- only a transport that reads and writes bytes. Nothing above the transport
layer may learn about USB or Wi-Fi.
