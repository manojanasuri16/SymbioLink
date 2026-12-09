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
`E:\symbiolink_usb_log.txt` (else `C:\Data\symbiolink_usb_log.txt`). The relay does not parse
the bytes. From 0.6 it is started with a per-install token and sends it as
the first frame of each session (`link.relay`), which is how the server
trusts the cable without pairing (it cannot see a peer address).

**`phone/server/auth.py`** (0.6) - pairing (SPAKE2 with the code shown on the
phone), the per-connection HMAC-MD5 challenge, the key store and the MD5
entropy pool. `linkserver.py` gates every op on it and keeps a second
connection on probation until it authenticates, so an unpaired device cannot
kick a working client.

**`phone/server/tunnel.py`** (0.6) - port forwarding: `CHAN`/`ACK` frames,
channel sockets (callback connect/recv/send on the main thread, never
`close()`d), reverse listeners on 127.0.0.1, per-channel windows. PC side:
`src/symbiolink/tunnel.py` (one reader thread demultiplexes RES/ERR, CHAN
and ACK; the HTTP/HTTPS proxy for `symdb reverse --proxy`).

**Transports (0.6)** - besides TCP and the Linux serial port: `UsbLibTransport`
(pyusb, the same ACM port through libusb, for Windows/macOS) and
`BtTransport` (RFCOMM; the phone advertises a SymbioLink service when
Options > Bluetooth is on). `src/symbiolink/targets.py` lists phones on all
transports and resolves `-s <phone id>`.

**`phone/platforms/s60v3.py`** - everything version-specific: which PyS60
modules exist, what a capability's state is, how a screenshot is taken. A
second adapter (S60 5th Edition / Symbian^3) means one more module, not a
branch inside the server.

**`phone/devices/n79.py` + `profiles/n79.json`** (and `n808.py` + `n808.json`, 0.7.0, untested on hardware) - data: screen size, touch,
key map, notes. `profiles/` is the machine-readable mirror used by PC tools and
documentation.

**`phone/native/_symbiolink/`** - the native module: `screen_size()`,
`capture(image)`, `device_facts()` (HAL + real capability list),
`capabilities()`, and from 0.2.0 the key path: `inject_key(scan, action)` (via
`RWsSession::SimulateRawEvent`, scan codes, needs SwEvent) and `send_char(code)`
(via `RWsSession::SimulateKeyEvent`). Built with `abld build gcce urel`,
installed to `\sys\bin` through the SIS.

UIDs: the app is `0xE7A3D601`; the `_symbiolink.pyd` is `0xE7A3D5F7` (moved in
0.2.0); `symbiolink_usb.exe` is `0xE7A3D5F8` (added in 0.3.0);
`symbiolinkd.exe` is `0xE7A3D5FB` (0.6.x, see below). The app and the pyd both
hold SwEvent. Because the pyd UID changed in 0.2.0, an 0.1.x install must be
uninstalled before the new package goes on.

## Background server: symbiolinkd (0.6.x)

`phone/native/symbiolinkd/` builds `symbiolinkd.exe` (UID/SID `0xE7A3D5FB`,
shipped inside the app package `0xE7A3D601`): a native, windowless SL/1
server so the phone can be controlled when the PyS60 app is not open, the way
adbd works on Android. It is deliberately small: the ops that need no Python
are reimplemented in C++, everything else stays in the app.

```
 boot ──> startup list [e7a3d601].rsc ──> symbiolinkd.exe ──> symbiolink_usb.exe (token)
 app start ──> s60v3.S60v3Platform() ──> e32.start_exe(symbiolinkd.exe)  (single instance)

           app not running                          app running
 PC ─ TCP 47020 / USB relay ─> symbiolinkd   PC ─ TCP 47020 / USB relay ─> linkserver.py
                                             symbiolinkd: idle, watching for the app to exit
```

**Port hand-over (one port, two servers).** The daemon owns the SL/1 port
only while no process with the app's SID (`0xE7A3D601`) runs. It checks every
0.5 s (`TFindProcess "*[e7a3d601]*"`); when the app appears it drops its client
and closes its listener, and the app (which retries `bind` every ~1.6 s)
takes the port; when the app exits the daemon listens again and restarts the
USB relay. Chosen over "app talks to the daemon" and "two ports" because it
needs no change in the app's connection code, no second port in clients and
the PC never has to know which server answers: both speak the same SL/1, the
hello shape is the same, and `caps` says which ops exist (the daemon adds
`caps.daemon` with its op list, `"daemon": true` in hello and
`"server_kind": "daemon"` in info; `server` is `symbiolinkd x.y.z`). A client
that asks the daemon for an app-only op gets `ERR "unknown op ..."` naming
`symdb daemon app`. The relay needs no change: it connects to
`127.0.0.1:<port>` and whoever listens answers. A hand-over drops the current
connection; clients reconnect (`symdb daemon app` and `app.start` of
SymbioLink reply `reconnect_after`). Symbian may keep a closed listening port
busy for a while; the daemon sets `KSoReuseAddr`, the app (PyS60) does not,
so the app can need a few retries before its `bind` succeeds.

**Ops in the daemon:** `hello`, `auth`, `caps`, `info`, `pair.list`,
`fs.list/read/write/write.end/mkdir/rm` (RFs; `fs.read` streams 32 KB DATA
frames as the send queue drains, so big files do not sit in RAM),
`screen.capture`, `screen.frame`, `screen.stream` (+ `.stop`, `.key`; JPEG
through ICL `CImageEncoder` in its own thread, or `rgb565z` with the same
band/zlib code and bytes as `_symbiolink.pyd capture_delta`),
`input.key`/`input.text` (`SimulateRawEvent`/`SimulateKeyEvent`, no End-key
detour: the daemon has no window End could close), `pkg.install`/
`pkg.uninstall` (`common/swisilent.cpp`), `app.list`/`app.start`,
`proc.list`/`proc.kill` (may kill the app; refuses itself and core
processes), `log.read`/`log.list`, `sys.reboot` (always unsupported),
`sys.bootstart`, `clip.get`/`clip.set`, and `app.py`, which starts the
PyS60 app (and with it every other op). Not in the daemon: battery, events,
SMS, contacts, camera, audio, `py.exec`, `net.ap`, port forwarding,
Bluetooth, pairing.

**Authentication.** Same files and the same HMAC-MD5 challenge-response as
`auth.py` (`slauth.cpp`): `symbiolink_id.txt` (phone id + relay token) and
`symbiolink_keys.txt` in `C:\private\e7a3d601\` (read with AllFiles) or
`C:\Data\symbiolink\`, re-read on every `auth`, so a PC paired in the app
works with the daemon at once. `link.relay` with the token trusts USB
sessions as in the app (the daemon starts the relay with that token). If no
id file exists yet (the app never ran) the daemon creates it in the app's
private folder, so both agree on the phone id. Pairing (SPAKE2, 2048-bit
modular exponentiation) is not reimplemented: `pair.begin` to the daemon
starts the app and answers "run symdb pair again in ~12 s".

**Self-update.** `pkg.install` of SymbioLink's own package (`e7a3d601`,
which contains the daemon) is handed to `symbiolink_updater.exe` exactly as
in the app; the daemon exits after the reply. Nothing of the package may
run while the installer replaces it: in 0.6.0 an app that left for the
update started a second server in the same process (the starter called
`main()` again after the import had run it), which started symbiolinkd and
the relay again under the updater; the installer then met running package
exes and the N82 rebooted mid-install. Since 0.6.1 (updater 0.6.1):

1. the updater writes `C:\Data\symbiolink_updating.txt`, and
   `C:\Data\symbiolinkd_off.txt` when it is not there (any daemon, even
   0.6.0, then exits at start); both go when it finishes. A daemon that
   finds the mark with no updater running (reboot mid-update) removes it,
   and the off switch when the mark says the updater set it.
2. while the updater runs and the mark exists, symbiolinkd does not start
   and a running one quits within 1 s; the app exits at start.
3. the updater kills symbiolinkd on every poll, gives the app (all
   instances) and the relay 30 s, kills them, and installs only after all
   three stayed gone for 2 s (else it installs nothing); kill-app is NOT
   allowed in the install, and "file in use" (-30477) gets one retry after
   stopping everything again.
4. it removes the marks, starts the app unless the installer's
   `--runinstall` already did, and starts symbiolinkd.

The app keeps itself to one process with a global mutex
(`_symbiolink.claim_instance`) and leaves for an update with
`_symbiolink.kill_self` (`kill_proc` refuses the own process).

**Wi-Fi.** The daemon starts the saved access point
(`C:\Data\symbiolink_ap.txt`, written by the app) with
`ECommDbDialogPrefDoNotPrompt` and keeps it up; without a saved one it serves
USB only. Failed starts back off 1, 2, 4, 8, 16 minutes. It announces itself
over UDP like the app (`"daemon": 1` added) and logs its IPv4 addresses.

**Switches.** `C:\Data\symbiolinkd_off.txt`: not started / exits within 5 s
(`symdb daemon off|on`). `C:\Data\symbiolink_boot_off.txt` (op
`sys.bootstart`): nothing starts at boot. `C:\Data\symbiolink_boot_app.txt`:
at boot the daemon also starts the full app (`symdb daemon boot-app on`).
With the daemon in the package the startup list names `symbiolinkd.exe`, not
the app. Development: `C:\Data\symbiolinkd_dev.txt` holding a port number
makes the daemon listen there next to a running app (no hand-over, no relay
start, no announcements).

**Capabilities.** The app's set plus AllFiles (pairing keys in the app's
private folder, adb-like file access). Self-signed, so Open4All is required,
as for the app. Log: `E:\symbiolinkd_log.txt` (else `C:\Data\`).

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
