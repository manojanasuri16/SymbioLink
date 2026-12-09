# Feature checklist

Three states, and nothing moves up a row without evidence in the right column.

- **Completed** - done here, and the evidence is reproducible from this repo on a PC, or was observed on the N79 and is recorded below.
- **Pending** - implemented or designed, not yet proven on the phone.
- **Blocked** - cannot be done with the current capabilities or APIs.

Version 0.3.5. Last updated: 2026-11-29. Phone results were observed on a Nokia
N79, firmware 10.045 (RM-348), server 0.3.5, on 2026-11-29.

## Completed

### Reproducible on a PC

| Item | Evidence |
|---|---|
| SL/1 framing, PC side | `python3 tests/test_proto.py` - 14 tests pass |
| SL/1 framing, phone side (pure-Python CRC32, no `struct`) | `python2 tests/test_phone_server.py` - 23 tests pass |
| `symdb`: devices, connect, disconnect, caps, shell info/battery/ls, push, pull, screencap | CLI tests above run the real executable against the fake phone |
| Fake phone for development (`tests/fake_phone.py`) | used by every test above |
| Device command handlers with capability reporting | `test_phone_server.py` (`handlers.Handlers` against a fake platform) |
| `symcast` viewer, offline (PyQt5) | `tests/test_symcast.py` OK; `symcast --fake` receives frames, and the keys it sends are logged by the fake phone |
| Python 2.2 syntax compliance | `sh scripts/check_py22.sh` → `Python 2.2 check: OK` |
| Native `_symbiolink.pyd` and `symbiolink_usb.exe` compile | `sh scripts/build_native.sh` (`.pyd` measured at 5,135 bytes for the Phase 1 build, GCCE 3.4.3) |
| `.sis` packaging with the native module inside | `sh scripts/build_sis.sh` → `dist/SymbioLink.sis` (23,924 bytes for the Phase 1 build) |
| UDP discovery (PC side) | exercised by `Device`/CLI tests, announcement format in `protocol/slproto.md` |
| USB enumeration in PC Suite mode | `lsusb`: `0421:0187`, 12 interfaces, vendor-specific channel + CDC-ACM pairs |

### Observed on the N79 (2026-11-29, server 0.3.5)

| Item | Evidence |
|---|---|
| Connect, hello, caps, info, battery over Wi-Fi (192.168.x, TCP 47020) | `symdb connect` / `caps` / `shell info` / `shell battery` on the phone |
| Connect, hello, caps, info, battery over USB | same commands with `connect --usb` (`/dev/ttyACM1`, found in 0.65 s) |
| Install `SymbioLink.sis` on the N79 | installed from Files; the app starts and shows its status screen |
| Server starts and binds 47020 | app screen shows listening; the PC connects |
| USB relay (`symbiolink_usb.exe`, UID `0xE7A3D5F8`) | opens `ACM::1` and relays to `127.0.0.1:47020`; the TCP session closes when the PC drops DTR |
| USB in PC Suite mode, PC side | `src/symbiolink/data/70-symbiolink.rules` (`symdb setup-udev`) gives `/dev/ttyACM1` with user access; `symdb`/`symcast --usb` pick it |
| Switching USB and Wi-Fi | a new client replaces a stale one, both ways |
| Push and pull, `ls`, `mkdir`, `rm` | 100 KB round trip byte-identical |
| SIS pushed over the bridge and installed | install confirmed on the phone UI (the install itself is not silent) |
| Live stream (`screen.stream`) frame rate, quality 50 | 8.8 fps USB, 7.4 fps Wi-Fi (quality 30: 9.0 and 8.9) |
| JPEG size per frame | about 14-18 KB at quality 50, well under the 65536-byte cap |
| Per-frame cost | JPEG encode about 80 ms per frame on the phone; this is the limit (about 10 fps) |
| Transfer speed | push 132 KB/s USB, 124 KB/s Wi-Fi; pull 257 KB/s USB, 222 KB/s Wi-Fi |
| Request round trip | median 54 ms USB, 56 ms Wi-Fi |
| Keys on screen, `symcast` keyboard and clickable keypad | arrows/d-pad, select (Enter/Space/OK), LSK (F1), RSK (F2/Esc), Call (F3, opens dialled numbers), End (F4), Menu (F5), 0-9, star, hash, clear (Backspace/C), `input.text` (Ctrl+T), Ctrl+S screenshot, H help, Ctrl+R reconnect |
| End key does not close the bridge | if the bridge is in front, End opens Menu first |
| `star` (0x2A) and `menu` (0xB4) scan codes | pressed on the phone; the expected effect is seen |
| Keys while the display is off | the server keeps the display on while a client is connected (`e32.reset_inactivity`) |

Bugs found on the phone and fixed in this release:

- unicode payload crash in `proto.pack` (0.1.7 hello hang);
- pure-Python CRC32 was the throughput limit; native `_symbiolink.crc32` is 8x faster;
- recv was only re-armed on the 0.4 s tick;
- End key closed the bridge;
- stream died with "Image object busy"; the capture now retries and the viewer restarts the stream;
- keys were lost while the display was off.

### Second phone: S60 3rd Edition FP1 (Nokia N82, firmware 35.0.002 RM-313), 2026-11-29, 0.4.2-0.4.3

| Item | Evidence |
|---|---|
| Install and native module on FP1 | `_symbiolink.pyd` loads (`native.loaded: true`); model detected from the firmware product code |
| Wi-Fi: stream, files, all keys | 7.6 fps; push 130 KB/s, pull 303 KB/s; every key and the keypad checked on screen through `symcast` |
| USB cable (PC Suite mode) | relay owns `ACM::1` (`/dev/ttyACM1`); 7.2-7.6 fps, push 112 KB/s, pull 255 KB/s, 65 ms round trip; keys verified |
| Fixes from this phone | relay no longer takes the modem port (the N82 allows a shared open of `ACM::0`); no stream frame after the stop reply |

## Pending (needs the phone)

Everything in this table is implemented or designed. None of it has been run on
the N79 yet, or the 0.3.5 run did not record it.

| Item | Why it is pending | How it will be closed |
|---|---|---|
| `screencap` from the device (`symdb screencap`) | not recorded in the 0.3.5 run | save a JPEG, check it is 240x320 |
| `screen.frame` (single frame) | the stream path is proven; the single-frame request is not recorded | frame received, 240x320 JPEG |
| Native capture path (`source: native`) | the stream runs on the phone; the `source` reported by `caps` was not recorded | `symdb caps` shows `ok` + `source: native` |
| Announcement received by the PC (`devices --discover`) | not recorded in the 0.3.5 run | `symdb devices --discover` lists the phone |
| `symcast --discover` | not recorded | discovery finds the phone |
| `symcast --record` | needs ffmpeg and a run | MJPEG AVI plays back |
| `D:\` writable from the server | not recorded | write a test file to the card |
| `Image.save` quality argument | quality 30 and 50 give different fps, sizes not recorded | confirm the quality value changes the output size |
| Input poll lag | measured at about 0.4 s in an earlier run | re-measure with the stream running |

## Hardware results for 0.5.0 on the N82 (FP1, Open4All), 2026-11-30

| Item | Result |
|---|---|
| `caps` | all ok (install/TrustedUI, kill/PowerMgmt, keys/SwEvent) |
| `shell pm list` | 140 apps |
| `shell ps` | 127 processes |
| `shell start` Calculator | ok |
| `shell kill` by UID and by name | ok; SysAp (core) and SymbioLink itself refused |
| Silent install (RetroKeyTest) | ok, about 7 s, then started |
| Silent uninstall | ok |
| `logcat --list` / `logcat -f` | ok |
| USB | one `symdb` client at a time |
| Self-update (`symdb install SymbioLink.sis`) | **failed**: `deferred job returned -30477` (KSWInstErrFileInUse), and the killed `symbiolink_usb.exe` was never restarted, so USB stayed dead. Fixed in 0.5.1 by `symbiolink_updater.exe` (own package) and a relay restart after every install; **pending test** |
| `sys.reboot` | unsupported (no public restart API) |

## 0.5.1 self-update on the N82, 2026-11-30: failed

Updater log: `symbiolink_updater 0.5.1 starting` ... `still running after 30 s,
killing` (app and relay) ... `installing to C: (642344 bytes)`, then nothing;
the app never restarted and the phone stayed on 0.5.1. Cause: the SIS handed
over was the full bundle, which embeds the updater package `0xE7A3D5F9`; with
kill-app allowed the installer closed the running updater (the install's own
client) and the install aborted. The app also did not exit by itself within
30 s of the handover.

## Implemented in 0.5.2, pending hardware test

| Item | Hardware check |
|---|---|
| `build_sis.sh` builds `SymbioLink.sis` (bundle), `SymbioLink-app.sis`, `SymbioLink-updater.sis` | sisinfo: bundle = app + 0x2000b1a0 + 0xe7a3d5f9; app-only and updater-only have no embedded packages |
| `symdb install SymbioLink.sis` installs `SymbioLink-updater.sis` first (ordinary install), then hands the app-only SIS over; refuses a bundle without an app-only sibling | prints `updater package: ok`, `... using SymbioLink-app.sis`, `updated: symbiolink 0.5.1 -> symbiolink 0.5.2` |
| Updater 0.5.2: kill-app not allowed, refuses a SIS embedding `0xE7A3D5F9` | `E:\symbiolink_updater_log.txt`: `symbiolink_updater 0.5.2 starting`, `app and relay gone after N ms` (not `still running after 30 s`), `install result 0`, `StartApp` |
| App exit after handover (`set_exit` + self kill) | `symbiolink_log.txt`: `exiting for update: ... s after handover` within a few seconds |
| Against a phone on server 0.5.1 + updater 0.5.1 | the first run is handled by the 0.5.1 updater (it gets the app-only SIS); expect its 30 s wait, then `install result 0` |

## Implemented in 0.5.1, pending hardware test

| Item | Hardware check |
|---|---|
| Self-update through `symbiolink_updater.exe` (UID 0xE7A3D5F9, own embedded SIS) | **failed 2026-11-30, see above; fixed in 0.5.2.** `symdb install SymbioLink.sis` prints `updated: symbiolink 0.5.1 -> …` (needs a newer build to see a version change); `E:\symbiolink_updater_log.txt` shows wait / install result 0 / StartApp |
| Relay restarted after every install/uninstall | USB still works after `symdb install` of another SIS |
| `shell kill Calcsoft` / `Calcsoft.exe` / `Calculator` | kills `calcsoft` |
| Quieter log (per-frame lines only with `C:\Data\symbiolink_debug.txt`) | `logcat` shows connects, installs, no `pump:` lines |
| `shell info` `uptime_s`, `started_at_boot` | true after a phone restart with boot start on |

## Implemented in 0.5.0, pending hardware test (developer-unlocked phone)

| Item | API | Hardware check |
|---|---|---|
| `symdb install` / `pkg.install` (C: and E:) | `SwiUI::RSWInstSilentLauncher::SilentInstall`, loaded by ordinal from `swinstcli.dll` | install a small test SIS to C: then E:, no prompt on the phone |
| Self-update (`symdb install SymbioLink.sis`) | 0.5.0: in-process, failed with -30477 on the N82; 0.5.1: `symbiolink_updater.exe` | see the 0.5.1 table |
| `symdb uninstall` / `pkg.uninstall` | `RSWInstSilentLauncher::SilentUninstall` | test SIS gone from `pm list` |
| `symdb shell pm list` / `app.list` | `RApaLsSession::GetAllApps/GetNextApp` | list shows UIDs, captions, exe paths |
| `symdb shell start` / `app.start` | `RApaLsSession::StartApp` + `CApaCommandLine` | app comes to the foreground (`screencap`) |
| `symdb shell ps` / `proc.list` | `TFindProcess` + `RProcess` | SymbioLink row marked `*` |
| `symdb shell kill` / `proc.kill` | `RProcess::Kill` (PowerMgmt) | started app disappears from `ps` |
| `symdb logcat` (`-f`, `--list`) | pure Python `log.read` / `log.list` | follows `E:\symbiolink_log.txt` live |
| Start at boot | startup list resource `[e7a3d601].rsc` (`STARTUP_ITEM_INFO`) | phone restart, `wait-for-device` without touching the phone; `bootstart off` keeps it from starting |
| `symdb wait-for-device` | client retry loop | after self-update and after a manual restart |
| FP1 (N82) | swinstcli ordinals 8/11/13/31/32 checked against the FP1 SDK stub (shared ones match) | the same list on the N82 |

## Supported devices

| Phone | Verified | Untested |
|---|---|---|
| Nokia N79 (S60 3rd FP2) | all | - |
| Nokia N82 (S60 3rd FP1) | all | - |
| Nokia 808 (Belle) | - | 0.7.0-0.7.2: touch input, symcast mouse as finger, 808 key profile, rotation-aware capture, tabbed phone UI, `SymbioLink-pys60-2.0.sis` |

## Blocked

| Item | Blocked on |
|---|---|
| Touch injection (S60 5th Edition / Symbian^3), 0.7.0 code | on a touch phone: `symdb input tap` on a home-screen icon in portrait and landscape (rotation mapping), `swipe`, `longpress`, symcast mouse drag; native `screen_geometry()` rotation value |
| Symbian Belle (808) basics, 0.7.0 | Python for S60 1.4.5 installs and runs; the SIS (S60 3rd platform id) installs; capture size follows rotation (360x640 / 640x360) and is not black; side keys `volup voldown focus camera call menu end`; USB PC Suite mode id and which `ACM::n` the relay opens; silent install (swinstcli ordinals) |
| `symdb reboot` | no restart API in the public S60 3rd SDKs (`RStarterSession` not shipped); reported as unsupported |

## Not started (later phases)

| Phase | Content |
|---|---|
| 4 | done in 0.5.0 except `reboot` (no API); hardware test pending |
| 5 | connection management and polished CLIs (Ctrl+R reconnect is done) |
| 6 | S60 3rd FP1, S60 5th Edition, Symbian^3 adapters and device profiles |

Phases 2 and 3 are done for the N79 (keys and stream); touch is blocked.

## 0.6 link layer (pairing, forwarding, Bluetooth, several phones, libusb)

| Item | How it was checked | State |
|---|---|---|
| SPAKE2 pairing + HMAC-MD5 auth, phone code (Python 2.2) vs PC code | fixed vectors in `tests/test_phone_link.py` (py2.7) and `tests/test_link.py` (py3) give the same keys and MACs; RFC 2104 HMAC-MD5 vectors | offline ok |
| Auth gate, old-client refusal, probation, relay token, forget all | `tests/test_phone_link.py` drives the real `linkserver.py` with fake PyS60 sockets | offline ok |
| `symdb pair` / `unpair` / `paired`, wrong code, wrong key, fake phone | `tests/test_link.py` against `tests/fake_link.py` | offline ok |
| `chan.*` + CHAN/ACK on the phone: open, data, ACK, window pause/resume, reverse accept, refuse after disconnect | `tests/test_phone_link.py` | offline ok |
| `symdb forward` / `reverse` / `--proxy` (HTTP + CONNECT), 300 KB through the window | `tests/test_link.py` against the fake phone | offline ok |
| `symbiolink_usb.exe` sends `link.relay` with the token | builds (GCCE, FP2 SDK); CRC32 routine checked against zlib | **not run on a phone** (needs a SIS rebuild) |
| Pairing on the phone: code on screen + global note, pow() speed of 2048-bit SPAKE2 on PyS60 | - | **pending hardware** |
| Forward/reverse/proxy on the phone (callback connect, 127.0.0.1 bind, 4-channel limit) | - | **pending hardware** |
| Bluetooth RFCOMM server + `symdb -s bt:MAC` | - | **pending hardware** (N79 and N82 are known to BlueZ on the dev PC) |
| `symdb devices` / `-s <phone id>` | fake phone | offline ok |
| `UsbLibTransport` (pyusb): interface choice, DTR/RTS, bulk I/O | `tests/test_link.py` with a fake pyusb (N82 interface layout 10-13) | offline ok; **untested on hardware, Windows and macOS** |

## Known limitations

- One client at a time. From 0.6 only paired PCs (and the USB relay) are obeyed; the session is not encrypted. Local networks and the USB cable only.
- The phone cannot report who connected, so discovery runs phone → PC.
- Stream capped at about 10 fps by the phone's JPEG encode.
- Keypad autolock blocks injected keys until the phone is unlocked (LSK then `*`).
- No reboot API. Start at boot is reliable only when SymbioLink is on C:.
- `symdb caps` states are per device and per build: a phone without
  `_symbiolink.pyd` reports `degraded` for screen capture.
- `input` reports `ok` only when the running process holds `SwEvent`; a
  self-signed install on a stock phone reports `blocked`.

## 0.6.x open issues (status 2026-11-30, 0.6.2 work in progress)

Root causes found:
- App death (Options > Wi-Fi network): `socket.select_access_point()` kills the
  PyS60 app natively on the N82 when an AP is chosen (reproduced over USB, no
  traceback). 0.6.2 uses its own list (`handlers.pick_access_point`, popup_menu).
- Stale/garbled USB sessions: the relay forwarded bytes queued while no PC had
  the port (DTR low), the replies sat in 10 s serial writes nobody read (-33),
  and the next PC session received them. Seen since 0.5.1; not caused by the
  0.6.0 token change (that only added the link.relay preamble).
- Relay watchdog only counted the app, so the cable died whenever the app was
  closed even though symbiolinkd serves the port (0.6.2: daemon counts too).
- N82 reboot at ~14:37:55: followed three -33 write timeouts, the PC opened the
  port while a write was pending. Not reproduced; 0.6.2 relay never writes with
  DTR low, writes async (5 s timeout), cancels on DTR drop.

Done in source (0.6.2, NOT built or tested on hardware yet):
- relay: DTR-gated input (held ~1.2 s then dropped), ResetBuffers at open and
  on DTR drop, no TCP connect/serial write with DTR low, async CSerialWriter.
- PC: random start seq on USB, reply resync (skip non-SL bytes and replies to
  other seqs), probe retried once per port, longer drain.
- Wi-Fi picker without select_access_point.

Still to do: build natives + SIS (relay compile untested), install on the N82,
run 30 short USB commands, Options > Wi-Fi network > pick AP, check uptime.
