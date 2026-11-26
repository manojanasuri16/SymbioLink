# SymbianBridge

**ADB and scrcpy for Symbian phones.** A Linux-first device bridge for Nokia
S60 / Symbian handsets: a device-side server, an `adb`-style command line tool
(`symadb`) and a screen mirroring client (`symscrcpy`, in progress).

The reference device is a **Nokia N79** (S60 3rd Edition FP2, Symbian OS 9.3),
but nothing in the design is N79-specific: capabilities are reported by the
device, hardware details live in device profiles, and API differences live in
platform adapters.

> **Status: Phase 1.** The protocol, the PC client, the device server, the
> native helper and the `.sis` packaging all build and pass their offline tests.
> The package has **not been run on the phone yet** - see
> [docs/CHECKLIST.md](docs/CHECKLIST.md) for what is verified, what is pending
> and what is blocked, item by item. Nothing in this repository claims a phone
> result that was not actually observed.

---

## Why

Android has `adb` and `scrcpy`. Symbian has nothing equivalent: file transfer
tools, remote-control tools and screenshot utilities existed, but they are
closed, dead or tied to one model. SymbianBridge aims at the same workflow:

```sh
symadb devices
symadb connect 192.168.1.20
symadb shell info
symadb push photo.jpg C:\Data\
symadb pull C:\Data\notes.txt .
symadb screencap screen.jpg
```

and, from Phase 2, `symscrcpy` for live mirroring and keyboard control.

## What works today

| Area | State | Notes |
|---|---|---|
| SB/1 protocol (PC + phone + tests) | **working** | 28 offline tests pass |
| `symadb` CLI: devices, connect, caps, shell info/battery/ls, push, pull, screencap | **working offline** | tested against the bundled fake phone |
| Device server (PyS60 1.4.5) | **built** | `.sis` packages; not yet run on hardware |
| `symbridge.pyd` (native screen capture, HAL facts, capability list) | **built** | compiles with GCCE 3.4.3; runtime untested |
| Wi-Fi TCP transport | **working offline** | the pattern RetroSend uses on this phone |
| UDP discovery | **working offline** | phone broadcasts, PC reads the source address |
| USB transport | **unverified** | see [docs/FEASIBILITY.md](docs/FEASIBILITY.md#6-usb) |
| Key/touch injection | **blocked** | needs `SwEvent`: native helper, patched phone or dev cert |
| App list, process list, SIS install | **blocked** | needs native helpers (`RApaLsSession`, `TFindProcess`) |
| `symscrcpy` viewer | **planned** | Phase 2 |

## Requirements

**Phone**

- Nokia N79 or another S60 3rd Edition FP2 device for the reference path
  (FP1 and 5th Edition need their own platform adapter - see
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#platforms)).
- **Python for S60 1.4.5** installed (`PythonForS60_1_4_5_3rdEd.sis` plus
  `PythonScriptShell_1_4_5_3rdEd.SIS`).
- Wi-Fi. The phone picks the access point when the server binds its socket.
- The SymbianBridge `.sis` installed **on the same drive as Python for S60**
  (usually the memory card). A cross-drive install needs the `rscfix` helper,
  which is not built yet.

**PC**

- Linux with Python 3.8+ (no third-party packages for `symadb`).
- The Symbian toolchain for building the device side:
  [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain)
  (GnuPoc + CodeSourcery GCCE 3.4.3 + S60 3.2 SDK).
- Python 2.7 for ensymble (packaging), e.g. the copy in the RetroSend checkout.

## Quick start

### 1. Build the phone package

```sh
git clone https://github.com/manojanasuri16/SymbianBridge.git
cd SymbianBridge
sh scripts/build_native.sh    # -> phone/native/out/symbridge.pyd
sh scripts/build_sis.sh       # -> dist/SymbianBridge.sis
```

`build_native.sh` expects the toolchain next to this repository; point it
elsewhere with `SYMBIAN_SDK=/path/to/symbian-s60v3-toolchain`.
`build_sis.sh` looks for Python 2 and ensymble in the neighbouring RetroSend
checkout; override with `PY2=... ENSYMBLE=...`.

### 2. Install on the phone

1. Copy `dist/SymbianBridge.sis` to the memory card (USB mass storage mode or a
   card reader) and install it from **Files**. The package is self-signed with a
   certificate valid from 2008 to 2037, so it also installs when the phone clock
   is wrong.
2. Open **SymbianBridge** and leave it running: it shows the port, the client
   state and the last command. `Select` toggles the UDP announcement,
   `Back` exits.

### 3. Talk to it from the PC

```sh
cd SymbianBridge
pc/symadb devices --discover          # phones broadcasting on the LAN
pc/symadb connect 192.168.1.20        # remembered in ~/.config/symbianbridge
pc/symadb caps                        # what this phone can and cannot do
pc/symadb shell info
pc/symadb shell battery
pc/symadb shell ls 'C:\Data'
pc/symadb push photo.jpg 'C:\Data\'
pc/symadb pull 'C:\Data\file.txt' .
pc/symadb screencap screen.jpg
```

`-s host[:port]` selects a device explicitly; `SYMADB_DEVICE` does the same from
the environment. Ports: **47020/TCP** (server), **47021/UDP** (announcements).

### 4. Try it without a phone

The fake phone implements the server side over a local directory, so the CLI and
the protocol can be exercised anywhere:

```sh
python3 tests/fake_phone.py --root /tmp/phone --announce &
pc/symadb -s 127.0.0.1:47020 shell info
pc/symadb -s 127.0.0.1:47020 screencap /tmp/fake.jpg
```

## Tests

```sh
python3 tests/test_proto.py          # framing, client, CLI (14 tests)
python2 tests/test_phone_server.py   # device modules on Python 2.7 (14 tests)
sh scripts/check_py22.sh             # rejects syntax newer than Python 2.2
sh scripts/build_native.sh           # native module compiles (arm-none-symbianelf-gcc)
sh scripts/build_sis.sh              # package builds
```

## How it fits together

```
 PC (Python 3)                          Phone (PyS60 1.4.5 + native helper)
 ┌──────────────┐   TCP 47020 / SB/1   ┌────────────────────────────────┐
 │ symadb       │ ───────────────────► │ sbserver.py  (app + sockets)   │
 │ symscrcpy    │ ◄─────────────────── │ handlers.py  (commands)        │
 │ (Phase 2)    │   UDP 47021 announce │ s60v3.py     (platform)        │
 └──────────────┘                      │ n79.py       (hardware profile)│
                                       │ symbridge.pyd (WS/HAL, native) │
                                       └────────────────────────────────┘
```

- **Capability-driven.** Every command the phone cannot do comes back as a
  refusal with a reason, never as a silent failure. `symadb caps` prints the
  whole table.
- **Transport-independent protocol.** TCP today; a serial transport for the
  CDC-ACM interface and a USB-network transport are designed for but not
  written, because neither is proven on the device yet.
- **Native where Python cannot reach.** PyS60 can screenshot and move files but
  cannot inject keys, list apps or report capabilities. Those go into native
  modules, behind the same protocol.

Detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/FEASIBILITY.md](docs/FEASIBILITY.md),
[protocol/symproto.md](protocol/symproto.md).

## Verified on hardware so far

USB, in PC Suite mode, on this N79 (Linux, `lsusb`):

```
Bus 001 Device 025: ID 0421:0187 Nokia Mobile Phones N79
  bDeviceClass 2 Communications, bNumInterfaces 12
    interface 0:  class 255 (vendor specific), 3 endpoints   <- PC Suite channel
    interface 1:  class 2/2 (CDC ACM), data class 10          <- /dev/ttyACM0
    ... further CDC ACM pairs
  network interface usbpn0 (Nokia USB packet network), state down
```

So the phone does expose a serial port and a network interface over USB, but
both belong to Nokia's PC Suite USB stack; a third-party Symbian app has no
documented way to claim them. That is why Wi-Fi TCP is the supported transport
in Phase 1, and why the USB path is an experiment, not a promise.

## Roadmap

| Phase | Content | State |
|---|---|---|
| 1 | Protocol, `symadb`, device server, native helper, packaging | done offline, hardware run pending |
| 2 | Live screen mirroring, `symscrcpy` viewer, frame rate/latency measurement | next |
| 3 | Remote control: key injection (`SwEvent`), N79 key map, touch profiles | blocked on capability |
| 4 | App list/launch/stop, processes, logs, SIS install | blocked on native helpers |
| 5 | Polished `symadb` + `symscrcpy`, reconnection | planned |
| 6 | Other Symbian devices and OS generations | planned |

## Limitations (read before filing a bug)

- **PyS60 1.4.5 only.** One Python runtime per S60 3rd Edition generation; S60
  5th Edition and Symbian^3 ship PyS60 2.x with a different socket API.
- **One client at a time**, and the phone cannot tell who connected (PyS60 has
  no `getpeername`), hence the UDP announcement direction.
- **Screen capture** relies on `CWsScreenDevice::CopyScreenToBitmap`, which the
  Symbian OS 9.3 platform security tables list as requiring **no** capability.
  The native path is the fast one; `graphics.screenshot()` is the fallback and
  is reported as `degraded`.
- **Key injection needs `SwEvent`**, a system capability: a stock phone refuses
  a self-signed package that declares it. A patched phone (Install Server RP+ /
  Open4All RP+) or a developer certificate is required.
- **No TLS, no authentication.** The server accepts any connection on the local
  network. Use it on networks you trust, or keep Wi-Fi off when not needed.

## Related projects

- [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain) - the toolchain used to build this.
- [RetroSend](https://github.com/manojanasuri16/RetroSend),
  [RetroTele](https://github.com/manojanasuri16/RetroTele) - the N79 apps whose
  socket, packaging and native-helper patterns this project reuses.
- [localsend-py22](https://github.com/manojanasuri16/localsend-py22) - the
  PyS60 network notes that shaped the server.

## Licence

MIT, see [LICENSE](LICENSE). Python for S60, the S60 SDK and the Symbian
toolchain keep their own licences; none of them are redistributed here.
