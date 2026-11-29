# SymbioLink

*Symbian, from "symbiosis": the PC and the phone working together.*

> Renamed from SymbianBridge (2026-11-29). Internal names kept for wire and
> ABI compatibility: the native module `symbridge` (`symbridge.pyd`),
> `sbusb.exe`, the phone modules `sbserver.py` / `handlers.py` / `proto.py`,
> the SB/1 frame magic `SB`, and all UIDs (the SIS upgrades 0.3.5 in place).

**ADB and scrcpy for Symbian phones.** A Linux-first device bridge for Nokia
S60 / Symbian handsets: a device-side server, an `adb`-style command line tool
(`sydb`) and a screen mirroring and keypad client (`symcast`, PyQt5).

> **Needs a hacked phone for full functionality.** SymbioLink is built for
> phones with platform security relaxed (**Open4All** via RomPatcher+, or a
> developer certificate). The package asks for `SwEvent` (key control) and
> `CommDD` (USB cable), which a stock phone will not grant: an unhacked phone
> refuses to install it ("Access not granted" / "Certificate error").
> How to hack an N79 or other S60v3 phone:
> [Unlock guide on RetroArchive](https://manojanasuri16.github.io/RetroArchive/guides/unlock-n79/)
> and [symbian-unlock-guide](https://github.com/manojanasuri16/symbian-unlock-guide).
> If the phone is hacked but Open4All is off when you install, you get the
> same refusal: switch it on in RomPatcher+ and install again.

The reference device is a **Nokia N79** (S60 3rd Edition FP2, Symbian OS 9.3),
but nothing in the design is N79-specific: capabilities are reported by the
device, hardware details live in device profiles, and API differences live in
platform adapters.

> **Status: 0.4.0, a rename of 0.3.5 (Wi-Fi and USB cable verified on a real Nokia N79).** On
> firmware 10.045 (RM-348), 2026-11-29, the server, the PC client and the
> `symcast` viewer were run against the phone over both transports: connect,
> device info, file transfer, live mirror and keypad input. The limits that
> remain (about 10 fps, no process or app list, no silent install, one client at
> a time, no authentication) are listed below and in
> [docs/CHECKLIST.md](docs/CHECKLIST.md). Nothing in this repository claims a
> phone result that was not observed.

---

## Why

Android has `adb` and `scrcpy`. Symbian has nothing equivalent: file transfer
tools, remote-control tools and screenshot utilities existed, but they are
closed, dead or tied to one model. SymbioLink aims at the same workflow:

```sh
sydb devices
sydb connect 192.168.1.20
sydb shell info
sydb push photo.jpg C:\Data\
sydb pull C:\Data\notes.txt .
sydb screencap screen.jpg
```

and `symcast` for live mirroring and keypad control.

## What works today

| Area | State | Notes |
|---|---|---|
| SB/1 protocol (PC + phone + tests) | **working** | 37 offline tests pass (14 PC-side, 23 phone-side) |
| Device server (PyS60 1.4.5), 0.4.0 (verified as 0.3.5) | **working on N79** | Wi-Fi and USB; one client at a time |
| `symbridge.pyd` (native screen capture, HAL facts, capability list, key injection), UID `0xE7A3D5F7` | **working on N79** | keys and stream verified on the phone |
| `sbusb.exe` USB relay (phone side), UID `0xE7A3D5F8` | **working on N79** | CDC-ACM port to the server, PC Suite mode |
| USB transport (PC side, `--usb`) | **working on N79** | needs the udev rule; ~0.65 s to auto-detect |
| Wi-Fi TCP transport | **working on N79** | 47020/TCP; the pattern RetroSend uses on this phone |
| Connect, hello, caps, info, battery | **working on N79** | over Wi-Fi and USB |
| File push, pull, ls, mkdir, rm | **working on N79** | 100 KB round trip byte-identical; a SIS pushed over the bridge installed |
| Live screen stream (`screen.stream`) and `symcast` mirror | **working on N79** | ~8.8 fps over USB, ~7.4 fps over Wi-Fi at quality 50 (cap about 10 fps) |
| Key and text input (`input.key`, `input.text`) | **working on N79** | keyboard and clickable keypad in `symcast`; needs Open4All (see Requirements) |
| `symcast` screenshot (Ctrl+S), help overlay, reconnect (Ctrl+R) | **working on N79** | |
| UDP discovery | **implemented** | phone broadcasts, PC reads the source address |
| `symcast --record` (MJPEG AVI via ffmpeg) | **implemented, not yet run on N79** | |
| Touch injection | **blocked** | needs a touchscreen device (S60 5th Edition / Symbian^3) |
| App list, process list, SIS install from the bridge | **blocked** | needs native helpers (`RApaLsSession`, `TFindProcess`); the install UI is the only route |

## Requirements

**Phone**

- Nokia N79 or another S60 3rd Edition FP2 device for the reference path
  (FP1 and 5th Edition need their own platform adapter - see
  [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#platforms)). Verified on firmware
  10.045 (RM-348).
- **Python for S60 1.4.5** installed (`PythonForS60_1_4_5_3rdEd.sis` plus
  `PythonScriptShell_1_4_5_3rdEd.SIS`).
- Wi-Fi, for the Wi-Fi transport. The phone picks the access point when the
  server binds its socket. The USB transport does not need Wi-Fi.
- For USB: the phone's connection mode set to **PC Suite**.
- The SymbioLink `.sis` installed **on the same drive as Python for S60**
  (usually the memory card). A cross-drive install needs the `rscfix` helper,
  which is not built yet.
- **A hacked phone: Open4All (or a developer certificate) active when you
  install.** The package asks for `SwEvent` (key input) and `CommDD` (USB
  relay), system capabilities a stock phone refuses, so on an unhacked phone
  the whole install is refused. See the box at the top for the unlock guide.

| Works on | Hacked S60v3 phone (Open4All) | Stock phone |
|---|---|---|
| Install SymbioLink | yes | no (installer refuses) |
| Wi-Fi: mirror, screenshots, files, info | yes | - |
| Key and text input | yes | - |
| USB cable | yes | - |

**PC**

- Linux with Python 3.8+ (no third-party packages for `sydb`).
- PyQt5 for `symcast`.
- For USB: the udev rule `pc/udev/70-symbiolink.rules` installed (see
  Quick start, step 4). Without it the phone's second serial port does not
  appear and `--usb` finds nothing.
- The Symbian toolchain for building the device side:
  [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain)
  (GnuPoc + CodeSourcery GCCE 3.4.3 + S60 3.2 SDK).
- Python 2.7 for ensymble (packaging), e.g. the copy in the RetroSend checkout.

## Quick start

### 1. Build the phone package

```sh
git clone https://github.com/manojanasuri16/SymbioLink.git
cd SymbioLink
sh scripts/build_native.sh    # -> phone/native/out/symbridge.pyd, sbusb.exe
sh scripts/build_sis.sh       # -> dist/SymbioLink.sis
```

`build_native.sh` expects the toolchain next to this repository; point it
elsewhere with `SYMBIAN_SDK=/path/to/symbian-s60v3-toolchain`.
`build_sis.sh` looks for Python 2 and ensymble in the neighbouring RetroSend
checkout; override with `PY2=... ENSYMBLE=...`. The package carries
`symbridge.pyd` and `sbusb.exe`.

### 2. Install on the phone

1. If an older SymbioLink is installed and the new one is refused or does not
   start cleanly, **uninstall the old one first**. Version 0.2.0 moved the
   `symbridge.pyd` UID to `0xE7A3D5F7`; the app UID is unchanged
   (`0xE7A3D601`), and `sbusb.exe` is `0xE7A3D5F8`.
2. Copy `dist/SymbioLink.sis` to the memory card (USB mass storage mode or a
   card reader) and install it from **Files**. The package is self-signed with a
   certificate valid from 2008 to 2037, so it also installs when the phone clock
   is wrong. Key input needs an Open4All phone (see Requirements).
3. Open **SymbioLink** and leave it running: it shows the port, the client
   state and the last command. `Select` toggles the UDP announcement,
   `Back` exits. The USB relay (`sbusb.exe`) starts with
   the app; **Start USB relay** in the menu restarts it if needed.

### 3. Talk to it from the PC

Over Wi-Fi:

```sh
cd SymbioLink
pc/sydb devices --discover          # phones broadcasting on the LAN
pc/sydb connect 192.168.1.20        # remembered in ~/.config/symbiolink
pc/sydb caps                        # what this phone can and cannot do
pc/sydb shell info
pc/sydb shell battery
pc/sydb shell ls 'C:\Data'
pc/sydb push photo.jpg 'C:\Data\'
pc/sydb pull 'C:\Data\file.txt' .
pc/sydb screencap screen.jpg
```

Over the USB cable (phone in PC Suite mode, relay started):

```sh
pc/sydb connect --usb               # auto-detects /dev/ttyACM1 (remembered)
pc/sydb shell info                  # same commands once connected
pc/sydb -s usb:/dev/ttyACM1 caps    # or name the port explicitly
```

Live mirror and keypad (PyQt5):

```sh
pc/symcast 192.168.1.20             # or --discover; --scale 2 --quality 50
pc/symcast --usb                    # the cable instead of Wi-Fi
pc/symcast 192.168.1.20 --record session.avi   # MJPEG AVI via ffmpeg
pc/symcast --fake                   # demo against the bundled fake phone
```

Keys: arrows = d-pad (held), Enter/Space = select, F1 = left softkey, F2 or Esc =
right softkey, F3 = call (opens dialled numbers), F4 = end (clears the dialer,
closes apps; if the bridge itself is in front it opens Menu first, so the bridge
is not closed), F5 = menu, Backspace/Delete/C = clear, 0-9 * # direct,
Ctrl+T = send text, Ctrl+S = screenshot to ~/Pictures, Ctrl+R = reconnect,
H or ? = help overlay. The keypad on screen is clickable.

`-s host[:port]` selects a device explicitly, `-s usb` or `--usb` the cable;
`SYDB_DEVICE` does the same from the environment. Ports: **47020/TCP** (server,
also the local end of the USB relay), **47021/UDP** (announcements).

### 4. Install the USB rule (Linux, once)

```sh
sudo cp pc/udev/70-symbiolink.rules /etc/udev/rules.d/
sudo udevadm control --reload
```

The rule does two things. The phone's second CDC-ACM port (the one `sbusb.exe`
uses) declares a vendor protocol, so Linux `cdc_acm` skips it; the rule adds the
Nokia id so it appears as an extra `/dev/ttyACMn`, normally `ttyACM1`. The
logged-in user also gets access (`uaccess`), so no `sudo` or `uucp` group is
needed. The phone's own modem port (`ttyACM0`) is held by the phone and reports
`KErrAccessDenied`; it is not used.

### 5. Try it without a phone

The fake phone implements the server side over a local directory, so the CLI and
the protocol can be exercised anywhere:

```sh
python3 tests/fake_phone.py --root /tmp/phone --announce &
pc/sydb -s 127.0.0.1:47020 shell info
pc/sydb -s 127.0.0.1:47020 screencap /tmp/fake.jpg
pc/symcast --fake
```

## Tests

```sh
python3 tests/test_proto.py          # framing, client, CLI (14 tests)
python2 tests/test_phone_server.py   # device modules on Python 2.7 (23 tests)
python3 tests/test_symcast.py      # viewer against the fake phone
sh scripts/check_py22.sh             # rejects syntax newer than Python 2.2
sh scripts/build_native.sh           # native module compiles (arm-none-symbianelf-gcc)
sh scripts/build_sis.sh              # package builds
```

The phone-side checks above run offline. The N79 results in this README were
observed by hand on the phone, not by these tests.

## How it fits together

```
 PC (Python 3)                          Phone (PyS60 1.4.5 + native helpers)
 ┌──────────────┐   TCP 47020 / SB/1   ┌────────────────────────────────┐
 │ sydb       │ ───────────────────► │ sbserver.py  (app + sockets)   │
 │ symcast    │ ◄─────────────────── │ handlers.py  (commands)        │
 │ (PyQt5)      │   UDP 47021 announce │ s60v3.py     (platform)        │
 └──────────────┘                      │ n79.py       (hardware profile)│
        ▲                              │ symbridge.pyd (WS/HAL, native) │
        │ USB CDC-ACM (SB/1 bytes)     └──────────────▲─────────────────┘
        └────────────── cable ─────────── sbusb.exe ───┘ relays ACM::1 <-> 127.0.0.1:47020
```

- **Capability-driven.** Every command the phone cannot do comes back as a
  refusal with a reason, never as a silent failure. `sydb caps` prints the
  whole table.
- **Transport-independent protocol.** The same SB/1 byte stream runs over Wi-Fi
  TCP and over the USB cable (through the phone-side `sbusb.exe` relay). Nothing
  above the transport layer knows which one is in use.
- **Native where Python cannot reach.** PyS60 can screenshot and move files but
  cannot inject keys, list apps or report capabilities. Those go into native
  modules, behind the same protocol.

Detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/FEASIBILITY.md](docs/FEASIBILITY.md),
[protocol/symproto.md](protocol/symproto.md),
[docs/PROTOCOL.md](docs/PROTOCOL.md) (command meanings).

## Verified on hardware (0.3.5)

Nokia N79, firmware 10.045 (RM-348), 2026-11-29, server 0.3.5. Full evidence per
item is in [docs/CHECKLIST.md](docs/CHECKLIST.md).

- Connect, hello, caps, info and battery over Wi-Fi (TCP 47020) and over USB.
- Stream: q50 at 8.8 fps over USB and 7.4 fps over Wi-Fi (q30: 9.0 and 8.9),
  frames of about 14-18 KB. The limit is the phone's JPEG encode, about 80 ms per
  frame.
- Transfer: push about 132 KB/s over USB and 124 KB/s over Wi-Fi; pull about
  257 KB/s and 222 KB/s. Request round trip median 54 ms over USB, 56 ms over
  Wi-Fi.
- Keys seen on the screen: d-pad, select, both softkeys, call, end, menu, 0-9,
  star, hash, clear, `input.text`. The keypad autolock blocks injected keys until
  the phone is unlocked (LSK then `*`).
- Switching between USB and Wi-Fi works: a new client replaces a stale one.

## Roadmap

| Phase | Content | State |
|---|---|---|
| 1 | Protocol, `sydb`, device server, native helper, packaging | done; verified on N79 (Wi-Fi and USB) |
| 2 | Live screen mirroring, `symcast` viewer, frame rate/latency measurement | done; measured on N79 (about 8-9 fps) |
| 3 | Remote control: key injection (`SwEvent`), N79 key map, touch profiles | keys done on N79; touch blocked |
| 4 | App list/launch/stop, processes, logs, SIS install | blocked on native helpers |
| 5 | Polished `sydb` + `symcast`, reconnection | partly: Ctrl+R reconnect; the rest planned |
| 6 | Other Symbian devices and OS generations | planned |

## Limitations (read before filing a bug)

- **PyS60 1.4.5 only.** One Python runtime per S60 3rd Edition generation; S60
  5th Edition and Symbian^3 ship PyS60 2.x with a different socket API.
- **Frame rate is capped at about 10 fps** by the phone's JPEG encode.
- **One client at a time**, and the phone cannot tell who connected (PyS60 has
  no `getpeername`), hence the UDP announcement direction.
- **Keypad autolock** blocks injected keys until the phone is unlocked.
- **No process or app list** yet; `sydb install` does not exist. A SIS pushed
  over the bridge still has to be installed from the phone's own UI, which is
  not silent.
- **Key injection needs `SwEvent`**, a system capability: a stock phone refuses
  a self-signed package that declares it. Use an Open4All phone or a developer
  certificate.
- **No TLS, no authentication.** The server accepts any connection on the local
  network or the cable. Use it on networks you trust, or keep Wi-Fi off when not
  needed.

## Related projects

- [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain) - the toolchain used to build this.
- [RetroSend](https://github.com/manojanasuri16/RetroSend),
  [RetroTele](https://github.com/manojanasuri16/RetroTele) - the N79 apps whose
  socket, packaging and native-helper patterns this project reuses.
- RetroCamKey - the N79 key-injection pattern (`SimulateRawEvent`) this project follows.
- [localsend-py22](https://github.com/manojanasuri16/localsend-py22) - the
  PyS60 network notes that shaped the server.

## Licence

MIT, see [LICENSE](LICENSE). Python for S60, the S60 SDK and the Symbian
toolchain keep their own licences; none of them are redistributed here.
