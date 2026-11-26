# Feature checklist

Three states, and nothing moves up a row without evidence in the right column.

- **Completed** - done here, and the evidence is reproducible from this repo.
- **Pending** - implemented or designed, not yet proven on the phone.
- **Blocked** - cannot be done with the current capabilities or APIs.

Last updated: 2026-11-26.

## Completed (reproducible on a PC)

| Item | Evidence |
|---|---|
| SB/1 framing, PC side | `python3 tests/test_proto.py` - 14 tests pass |
| SB/1 framing, phone side (pure-Python CRC32, no `struct`) | `python2 tests/test_phone_server.py` - 14 tests pass |
| `symadb`: devices, connect, disconnect, caps, shell info/battery/ls, push, pull, screencap | CLI tests above run the real executable against the fake phone |
| Fake phone for development (`tests/fake_phone.py`) | used by every test above |
| Device command handlers with capability reporting | `test_phone_server.py` (`handlers.Handlers` against a fake platform) |
| Python 2.2 syntax compliance | `sh scripts/check_py22.sh` → `Python 2.2 check: OK` |
| Native `symbridge.pyd` compiles | `sh scripts/build_native.sh` → 5,135 bytes, GCCE 3.4.3 |
| `.sis` packaging with the native module inside | `sh scripts/build_sis.sh` → `dist/SymbianBridge.sis`, 23,924 bytes |
| UDP discovery (PC side) | exercised by `Device`/CLI tests, announcement format in `protocol/symproto.md` |
| USB enumeration in PC Suite mode | `lsusb` on this machine: `0421:0187`, 12 interfaces, vendor-specific channel + CDC-ACM pairs, `usbpn0` down |

## Pending (needs the phone)

| Item | Why it is pending | How it will be closed |
|---|---|---|
| Install `SymbianBridge.sis` on the N79 | package built, not installed | copy to card, install from Files |
| Server starts and binds 47020 | needs a running install | app screen shows `listening` |
| First handshake over Wi-Fi | needs the above | `pc/symadb devices --discover`, then `connect` |
| `shell info` / `shell battery` on hardware | needs the above | paste real output into this file |
| `screencap` from the device | needs the above | save a JPEG, check it is 240x320 |
| Native capture path (`source: native`) | `.pyd` never loaded on hardware | `symadb caps` shows `ok` + `source: native` |
| `push` / `pull` of a real file | needs the above | transfer a file both ways |
| Announcement received by the PC | needs phone Wi-Fi + running app | `symadb devices --discover` |
| Measure per-frame cost | Phase 2 | report measured numbers only |

## Blocked

| Item | Blocked on |
|---|---|
| Key injection (`symadb input key …`, `symscrcpy` keyboard) | `SwEvent` system capability: native helper + patched phone (Open4All) or developer certificate |
| Touch injection (S60 5th Edition / Symbian^3) | same as above, plus a device with a touchscreen |
| Process listing (`shell ps`) | native helper using `TFindProcess` |
| App list / launch / kill (`apps`, `shell am`) | native helper using `RApaLsSession` (list/start need no capability; kill needs `PowerMgmt`) |
| `symadb install` / `uninstall` | no public Software Install API; the installer UI is the only documented route |
| USB transport | the CDC-ACM port and `usbpn0` belong to Nokia's PC Suite USB stack; no documented way for an app to claim them |
| Install to a different drive than Python for S60 | needs an `rscfix` helper built for this app id (RetroSend/RetroTorch have one; not ported yet) |

## Not started (later phases)

| Phase | Content |
|---|---|
| 2 | `symscrcpy` viewer (PyQt5 on the PC), live frames, fps/latency measurement, recording through ffmpeg |
| 3 | remote control: `swinput.exe` helper, N79 key map, virtual keypad, touch profiles |
| 4 | app/process management, logs, `reboot`, SIS install |
| 5 | reconnection, connection management, polished CLIs |
| 6 | S60 3rd FP1, S60 5th Edition, Symbian^3 adapters and device profiles |

## Known limitations

- One client at a time; no authentication; no TLS. Local networks only.
- The phone cannot report who connected, so discovery runs phone → PC.
- `symadb caps` states are per device and per build: a phone without
  `symbridge.pyd` reports `degraded` for screen capture.
- No measured performance figures exist yet. None are published.
