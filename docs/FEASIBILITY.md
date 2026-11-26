# Feasibility assessment

Everything below was checked before the architecture was chosen. "Verified"
means it was observed on this machine or in the vendor documentation; anything
read off a specification is marked as such. Nothing here is a phone result
unless it says so.

## 1. Toolchain

| Item | Result |
|---|---|
| Compiler | `symbian-s60v3-toolchain/csl-gcc/bin/arm-none-symbianelf-gcc` (CodeSourcery GCCE 3.4.3), present and working |
| SDK | S60 3.2 / Symbian OS 9.3 headers in `s60_32/epoc32/include` |
| Build | `abld build gcce urel` produced `symbridge.pyd` (5,135 bytes) |
| Packaging | ensymble `py2sis` produced `SymbianBridge.sis` (23,924 bytes) with the `.pyd` inside |
| Python 2 | not in `$PATH`; the RetroSend checkout ships 2.7.15 at `retrosend/tools/mamba/py27/bin/python2` |

Only the `gcce` target exists: `winscw` needs the Windows CodeWarrior compiler
and `armv5` needs ARM RVCT.

## 2. What Python for S60 1.4.5 can and cannot do

Read from the PyS60 1.4.5 SDK shipped in the toolchain
(`pys60-sdk-src/files/epoc32/winscw/c/resource/`):

| Capability | Provided by PyS60 | Consequence |
|---|---|---|
| Screen capture | `graphics.screenshot()` → `Image`, `Image.save(path)` | works without native code, format/quality limited |
| Device info | `sysinfo` (battery, RAM, ROM, sw_version, imei, display) | `shell info`, `shell battery` need no native code |
| Files | `os`, `open`, `os.listdir` | push/pull, `ls`, `mkdir`, `rm` |
| Sockets | `socket` (TCP/UDP, callback API) | Wi-Fi transport; **no serial, no COM port** |
| Process control | `e32.start_exe` | can start helper EXEs |
| Key injection | **absent** | needs native `RWsSession::SimulateKeyEvent` |
| App list / app kill | **absent** | needs native `RApaLsSession` / `TApaTask` |
| Process list | **absent** | needs native `TFindProcess` |
| SIS install | **absent** | needs the Software Install API, not public |

## 3. Platform security (the part that decides the project)

From the Symbian OS v9.3 "Component security policies by API" tables:

| API | Required capability |
|---|---|
| `CWsScreenDevice::CopyScreenToBitmap` | **none** (not listed for WSERV) |
| `RWsSession::SimulateKeyEvent`, `SimulateRawEvent` | `SwEvent` |
| `TApaTask::SendKey` | `SwEvent` |
| `RWindowGroup::CaptureKey` | `SwEvent` |
| `TApaTask::KillTask`, `EndTask` | `PowerMgmt` |
| `RApaLsSession` list/`StartApp` | none |

`SwEvent` and `PowerMgmt` are **system capabilities**: a self-signed package
that declares them is refused by a stock S60 3rd Edition installer
("requested application access not granted"). Options are a patched phone
(Install Server RP+ / Open4All RP+, which this N79 has — see
`symbian-unlock-guide`) or a developer certificate. This is the single biggest
constraint on the project and it is why Phase 1 ships with only user-grantable
capabilities.

The `.pyd` rule matters too: a module loaded into the Python process must not
require more capabilities than that process holds. `symbridge.pyd` therefore
declares only `LocalServices NetworkServices ReadUserData WriteUserData
UserEnvironment`, and features that need more will go into helper EXEs (the
pattern RetroTele used for camera and codecs).

## 4. Screen capture

`CWsScreenDevice::CopyScreenToBitmap(const CFbsBitmap*)` is present in
`w32std.h` and needs no capability. PyS60's `graphics.screenshot()` exists in
the 1.4.5 resource files (`graphics.py` exposes it, `_graphics` implements it),
so there are **two independent paths**: the native one for control and speed,
the PyS60 one as a fallback. `symadb caps` reports which one is in use
(`ok` vs `degraded`).

Frame size for this phone: 240x320 RGB16 = 153,600 raw bytes per frame. JPEG at
quality ~60 should be 8-15 KB, but **no frame rate has been measured** - that is
Phase 2 work and will be reported with numbers only when it has been measured on
the phone.

## 5. Connectivity: Wi-Fi

This is the path proven by the neighbouring projects on the same phone
(RetroSend / RetroTele, LocalSend over TCP and UDP). The PyS60 socket rules the
device server is built on:

- sockets only on the main thread, with callbacks (no active scheduler on other
  threads);
- never `close()` while running: it also stops the connection and the shared
  socket server; `shutdown(2)` and drop instead;
- `bind(("0.0.0.0", port))`, never an empty address;
- the peer address from `accept()` is bogus (`0.8.0.0`), so a server can never
  learn who connected;
- ~16 message slots in the socket server: keep one connection at a time.

## 6. USB

Observed on this machine with the N79 attached in **PC Suite** mode:

```
Bus 001 Device 025: ID 0421:0187 Nokia Mobile Phones N79
  bDeviceClass 2 (Communications), bNumInterfaces 12
  interface 0 : class 255 (vendor specific), 3 endpoints
  interface 1 : class 2/2 (CDC ACM, "Abstract modem")
  interface 2 : class 10 (CDC Data)
  interface 3 : class 2/2 (CDC ACM) ...
/dev/ttyACM0          (root:uucp, 0660 - the user is not in uucp here)
usbpn0                (Nokia USB packet network interface), state "down", no address
```

Reading: the cable does give a real serial endpoint and a real network
interface, but they are owned by Nokia's PC Suite USB stack. There is no
documented Symbian API that lets a normal application claim those endpoints, and
PyS60 cannot open a COM port at all. Consequences:

1. **Wi-Fi TCP is the supported transport** in Phase 1.
2. A USB transport needs either an IP interface the phone's own stack puts our
   app on (`usbpn0` would make TCP work unchanged) or a native helper that opens
   the serial port - neither is proven.
3. Mass storage mode remains usable for copying the `.sis` to the card.

### Experiment matrix (to be filled on hardware)

| USB mode | Expect | Result |
|---|---|---|
| PC Suite | `0421:0187`, `ttyACM0`, `usbpn0` down | **observed** (above) |
| PC Suite, `usbpn0` brought up | phone gets 192.168.42.x, TCP reachable | not tested |
| Mass storage | card visible as a block device | not tested |
| Media transfer | MTP only | not tested |

Any transport decision waits for this table.

## 7. What this means for the architecture

| Decision | Reason |
|---|---|
| PyS60 device server, not a pure native one | fastest path to a working, testable protocol; sockets, files and screenshots come free |
| Native `.pyd` alongside it | only way to get capability reporting and a controllable capture path |
| Helper-EXE pattern reserved for `SwEvent` features | a `.pyd` cannot hold more capabilities than the app; an EXE can be signed separately |
| Capability table in every response | unsupported features must be visible, never silent |
| Transport abstraction from day one | USB is unresolved; Wi-Fi must not leak into the protocol |
| Device profiles + platform adapters as data | the N79 is the first device, not the only one |

## 8. Open questions

- Does `CopyScreenToBitmap` succeed on this firmware from a self-signed app?
  (Documented as unconstrained; must be seen to believe.)
- How fast is a JPEG round trip end to end at 240x320? (Phase 2, measured only.)
- Can `usbpn0` be brought up with an address the app can bind to?
- Is there any public path to the Software Install API for `symadb install`?
