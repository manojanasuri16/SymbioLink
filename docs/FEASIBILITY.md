# Feasibility assessment

Everything below was checked before the architecture was chosen. "Verified"
means it was observed on this machine, on the N79, or in the vendor
documentation; anything read off a specification is marked as such. A phone
result is only claimed where it says so (N79, firmware 10.045, 0.3.5, 2026-11-29).

## 1. Toolchain

| Item | Result |
|---|---|
| Compiler | `symbian-s60v3-toolchain/csl-gcc/bin/arm-none-symbianelf-gcc` (CodeSourcery GCCE 3.4.3), present and working |
| SDK | S60 3.2 / Symbian OS 9.3 headers in `s60_32/epoc32/include` |
| Build | `abld build gcce urel` produced `_symbiolink.pyd` (5,135 bytes) and `symbiolink_usb.exe` |
| Packaging | ensymble `py2sis` produced `SymbioLink.sis` with the `.pyd` and `symbiolink_usb.exe` inside |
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
| Sockets | `socket` (TCP/UDP, callback API) | Wi-Fi transport; **no serial, no COM port** - the USB cable goes through `symbiolink_usb.exe` |
| Process control | `e32.start_exe` | starts `symbiolink_usb.exe` and other helper EXEs |
| Key injection | **absent** in PyS60 | added in 0.2.0 via `_symbiolink.pyd` (`SimulateRawEvent`, SwEvent); works on the N79 (0.3.5) |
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
(Install Server RP+ / Open4All RP+, which this N79 has - see
`symbian-unlock-guide`) or a developer certificate. This is the single biggest
constraint on the project. With Open4All on the N79, key injection works.

The `.pyd` rule matters too: a module loaded into the Python process must not
require more capabilities than that process holds. `_symbiolink.pyd` therefore
declares only `LocalServices NetworkServices ReadUserData WriteUserData
UserEnvironment`, and features that need more go into helper EXEs. The key path
goes through the app's own SwEvent, which is why the install needs Open4All.

## 4. Screen capture

`CWsScreenDevice::CopyScreenToBitmap(const CFbsBitmap*)` is present in
`w32std.h` and needs no capability. PyS60's `graphics.screenshot()` exists in
the 1.4.5 resource files (`graphics.py` exposes it, `_graphics` implements it),
so there are **two independent paths**: the native one for control and speed,
the PyS60 one as a fallback. `symdb caps` reports which one is in use
(`ok` vs `degraded`).

Frame size for this phone: 240x320 RGB16 = 153,600 raw bytes per frame.

Measured on the N79 (0.3.5, quality 50): about 14-18 KB per JPEG frame, well
under the 65536-byte cap. The stream runs at 8.8 fps over USB and 7.4 fps over
Wi-Fi. The limit is the phone's JPEG encode, about 80 ms per frame, so the
practical ceiling is about 10 fps. Quality 30 gives 9.0 and 8.9 fps.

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

Verified on the N79 (0.3.5): connect, commands and file transfer over Wi-Fi TCP
47020, at 124 KB/s push and 222 KB/s pull.

## 6. USB

Observed on this machine with the N79 attached in **PC Suite** mode:

```
Bus 001 Device 025: ID 0421:0187 Nokia Mobile Phones N79
  bDeviceClass 2 (Communications), bNumInterfaces 12
  interface 0 : class 255 (vendor specific), 3 endpoints
  interface 1 : class 2/2 (CDC ACM, "Abstract modem")   -> ttyACM0, the phone's AT modem
  interface 2 : class 10 (CDC Data)
  interface 3 : class 2/2 (CDC ACM) ...                 -> the second pair, protocol 255 (vendor)
```

What is verified:

1. The phone's own modem port (`ACM::0`, `/dev/ttyACM0`) is held by the phone:
   opening it from the PC gives `KErrAccessDenied` (-21), and it echoes.
   It is not used.
2. The second CDC-ACM pair (interfaces 3/4) has `bInterfaceProtocol 255`
   (vendor). Linux `cdc_acm` skips such interfaces, so
   `src/symbiolink/data/70-symbiolink.rules` (`symdb setup-udev`) adds the Nokia id to `cdc_acm`'s `new_id`;
   the port then appears as `/dev/ttyACM1`. The same rule grants the logged-in
   user access (`uaccess`).
3. On the phone, `symbiolink_usb.exe` (UID `0xE7A3D5F8`) opens `ACM::1` and relays the
   bytes to the server on `127.0.0.1:47020`. It closes the TCP session when the
   PC drops DTR. The stream is plain SL/1, so the protocol does not change.
4. `symdb connect --usb` and `symcast --usb` auto-detect the port (pick
   `ttyACM1` in 0.65 s).

Measured over the cable: push 132 KB/s, pull 257 KB/s, request round trip median
54 ms, stream 8.8 fps at quality 50.

Reading: a Symbian application cannot open a COM port from PyS60, and the
phone's own PC Suite endpoints are not ours. The vendor-protocol pair, however,
is a free serial port that `symbiolink_usb.exe` can open natively. That is the route
taken. The Nokia network interface (`usbpn0`) was not used.

### Experiment matrix

| USB mode | Expect | Result |
|---|---|---|
| PC Suite, `ACM::1` relay (`symbiolink_usb.exe`) | serial link to the server, `/dev/ttyACM1` after the udev rule | **verified on N79 (0.3.5)** |
| PC Suite, `ACM::0` (modem) | held by the phone, `KErrAccessDenied` | **observed** |
| PC Suite, `usbpn0` brought up | phone gets 192.168.42.x, TCP reachable | not tested; not needed by the relay |
| Mass storage | card visible as a block device | not tested in 0.3.5 |
| Media transfer | MTP only | not tested |

## 7. What this means for the architecture

| Decision | Reason |
|---|---|
| PyS60 device server, not a pure native one | fastest path to a working, testable protocol; sockets, files and screenshots come free |
| Native `.pyd` alongside it | only way to get capability reporting and a controllable capture path |
| Helper-EXE pattern for the cable | `symbiolink_usb.exe` opens the vendor serial port and relays SL/1 to the server; it is a separate EXE with its own UID |
| Capability table in every response | unsupported features must be visible, never silent |
| Transport abstraction from day one | Wi-Fi TCP and the USB serial relay carry the same bytes; the protocol does not know which one |
| Device profiles + platform adapters as data | the N79 is the first device, not the only one |

## 8. Open questions

- Can `usbpn0` be brought up with an address the app can bind to? (Not needed
  for the relay; left open.)
- Is there any public path to the Software Install API for `symdb install`?
- Does the USB relay work on other Nokia S60 3rd Edition handsets in PC Suite
  mode? Only the N79 has been tried.
