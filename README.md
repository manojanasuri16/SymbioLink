# SymbioLink

[![PyPI](https://img.shields.io/pypi/v/symbiolink)](https://pypi.org/project/symbiolink/)
[![Python](https://img.shields.io/pypi/pyversions/symbiolink)](https://pypi.org/project/symbiolink/)
[![Tests](https://github.com/manojanasuri16/SymbioLink/actions/workflows/tests.yml/badge.svg)](https://github.com/manojanasuri16/SymbioLink/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**adb and scrcpy, for Symbian.** Android has `adb` (Android Debug Bridge) and
`scrcpy`. SymbioLink brings the same workflow to S60v3 and Symbian^3 phones:

| Android | Symbian (this package) | What it is |
|---|---|---|
| `adb` - Android Debug Bridge | **`symdb` - Symbian Debug Bridge** | command line: connect, files, screenshots, keys, text, device info |
| `scrcpy` | **`symcast`** | live screen mirror with full keypad control |

Both come from one Python package, and talk to the small **SymbioLink** app on
the phone over **Wi-Fi or a USB cable**. The name: *Symbian* comes from
*symbiosis*, the PC and the phone working together.

```sh
pip install symbiolink
symdb connect --usb          # or: symdb connect 192.168.1.20
symdb shell info
symcast --usb                # mirror and control the phone
```

> **Full functionality needs a developer-unlocked phone.** The phone app asks for
> `SwEvent` (key control) and `CommDD` (USB cable), which a stock phone will
> not grant, so a stock phone refuses the install. Turn on **Open4All**
> (RomPatcher+) or use a developer certificate first:
> [symbian-unlock-guide](https://github.com/manojanasuri16/symbian-unlock-guide).

Built for S60 3rd Edition (Symbian OS 9.1-9.3, FP1 and FP2), with touch-screen
Symbian^3 / Belle support added in 0.7.x. See [Supported devices](#supported-devices).

<p align="center">
  <a href="https://manojanasuri16.github.io/SymbioLink/demo.html">
    <img src="https://github.com/manojanasuri16/SymbioLink/raw/main/docs/media/demo-play.jpg" width="720" alt="Watch the 50-second demo video">
  </a>
</p>

---

## Supported devices

| Phone | Family | Verified | Untested |
|---|---|---|---|
| Nokia N79 | S60 3rd Edition FP2 | everything, over Wi-Fi and USB | - |
| Nokia N82 | S60 3rd Edition FP1 | everything, over Wi-Fi and USB | - |
| Nokia 808 PureView | Symbian Belle | nothing yet | support added in 0.7.0-0.7.2, **not yet run on hardware** (below) |

Added for touch-screen phones (Nokia 808 is the target), all untested on
hardware: touch input (`symdb input tap/swipe/longpress/touch`), mouse as a
finger in symcast (click = tap, drag = swipe, hold = long press), a 808 key
profile, rotation-aware screen capture, the new tabbed phone UI, and a PyS60 2.0
build (`SymbioLink-pys60-2.0.sis`, shipped inside the package) for finger touch.
Other S60 3rd Edition phones should work like the N79 and N82 but have not been
tried. Note: this section is new since the last release, so the PyPI page keeps
the older README until the next release.

## Quick start

Five steps, in this order.

1. **Unlock the phone for development** (Open4All on), see the box above.
2. **Install Python for S60 1.4.5 on the phone:**
   [PythonForS60_1_4_5_3rdEd.sis](https://github.com/manojanasuri16/SymbioLink/raw/main/phone/vendor/PythonForS60_1_4_5_3rdEd.sis).
   Copy it to the phone (memory card, or Bluetooth) and open it in **Files**.
3. **Install the SymbioLink app on the phone:**
   [**SymbioLink.sis** (latest release)](https://github.com/manojanasuri16/SymbioLink/releases/latest/download/SymbioLink.sis).
   Copy and open it the same way, and pick the **same drive** as Python for S60.
4. **Install the PC tools on the laptop** (Python 3.9+, Linux):
   ```sh
   pipx install symbiolink      # or: pip install symbiolink
   symdb --version
   ```
   USB cable only, once per PC: `symdb setup-udev --install` (shows the rule, asks, then installs it).
5. **Open SymbioLink on the phone** and leave it running (press End to go to the
   home screen; it keeps running). Then connect:
   ```sh
   symcast --usb              # phone in PC Suite mode, over the cable
   symcast 192.168.1.20       # or over Wi-Fi (the IP is on the app screen)
   symcast --discover         # or let it find the phone on the LAN
   symdb pair                 # Wi-Fi only, once: type the 6-digit code the phone shows
   ```

Later updates go over the link: `symdb install-app`, then open
**Files > Phone memory > SymbioLink.sis** on the phone. If an install fails with
-30478 after upgrading from 0.6.2 or older, uninstall SymbioLink once (keep
Python for S60) and install the new one.

### Other ways to install the PC package

`symdb` and `symcast` land in `~/.local/bin`; add that folder to `PATH` if the shell
says *command not found*. Upgrade with `pipx upgrade symbiolink`. `SymbioLink.sis`
also ships inside the package (`symdb sis-path` prints where).

| How | Command | Use it when |
|---|---|---|
| pip | `pip install symbiolink` | you have a virtual environment or `--user` install |
| pipx (recommended for the commands) | `pipx install symbiolink` | you want `symdb` / `symcast` on your PATH in their own environment |
| uv tool | `uv tool install symbiolink` | same, with uv |
| uv project | `uv add symbiolink` | you use SymbioLink from your own Python code (see *Python API*) |
| Latest from GitHub | `pipx install git+https://github.com/manojanasuri16/SymbioLink.git` | you want `master` before the next release |

`symdb` and `symcast` land in `~/.local/bin` (pipx, uv tool or `pip install --user`); add that folder to `PATH` if the shell says *command not found*. From a clone: `uv tool install --editable .`.

Upgrade with `pipx upgrade symbiolink` (or `pip install -U symbiolink`,
`uv tool upgrade symbiolink`). Check with `symdb --version`.

<details>
<summary>Run from a clone (development)</summary>

```sh
git clone https://github.com/manojanasuri16/SymbioLink.git
cd SymbioLink
uv sync
uv run symdb --version
uv run symcast --fake        # a simulated phone, no hardware needed
```
</details>

## symdb commands

`symdb` mirrors the adb commands you know: `symdb devices`, `push`, `pull`, `install`, `shell`, `logcat`, `input`, `sms`, `contacts`, `camera`, `clip`, `backup`, `forward`, `reverse`, `pair`. The full adb-to-symdb table is in [docs/COMMANDS.md](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/COMMANDS.md).

## scrcpy and symcast

| scrcpy | symcast | Notes |
|---|---|---|
| `scrcpy` | `symcast` | finds the phone itself: USB cable first, then the last Wi-Fi phone, then discovery; about 8-10 fps (the phone's JPEG encoding is the limit) |
| `scrcpy -s <serial>` | `symcast --usb` / `symcast 192.168.1.20` | pick the link explicitly |
| `scrcpy --record file.mp4` | `symcast ... --record file.avi` | MJPEG AVI via ffmpeg |
| mouse and keyboard | keyboard + clickable keypad; mouse = finger on touch-screen phones (0.7.0) | click = tap, drag = swipe, hold = long press |
| `scrcpy --max-size` | `symcast --scale 2` | window scale |

Keys in the symcast window: arrows = d-pad, Enter/Space = select, F1 / F2 =
left / right softkey (Esc = right softkey), F3 = call, F4 = end, F5 = menu,
Backspace/Delete = clear, 0-9 * # direct, PgUp/PgDn = volume, F6 = camera
key, Ctrl+T = type text, Ctrl+S =
screenshot to ~/Pictures, Ctrl+R = reconnect, H or ? = help overlay.

## Python API

`uv add symbiolink` (or `pip install symbiolink`) and script the phone:

```python
from symbiolink import connect

phone = connect("usb", 47020)            # or connect("192.168.1.20", 47020)
print(phone.info()["model"], phone.battery())

phone.write_file("E:\\Others\\notes.txt", data=b"hello from the PC")
print(phone.read_file("E:\\Others\\notes.txt"))
for entry in phone.ls("E:\\Others\\")["entries"]:
    print(entry["name"], entry["size"])

meta, jpeg = phone.screencap()
open("screen.jpg", "wb").write(jpeg)

phone.request("input.key", key="menu")   # press a key
phone.request("input.text", text="hi")   # type text
phone.close()
```

The wire protocol (SL/1) is documented in
[protocol/slproto.md](https://github.com/manojanasuri16/SymbioLink/blob/main/protocol/slproto.md) and [docs/PROTOCOL.md](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/PROTOCOL.md).

> **Status: 0.5.1.** Wi-Fi and USB verified on real phones (connect, device
> info, file transfer, live mirror, every key). 0.5.0 adds silent install /
> uninstall, app list / start, process list / kill, logcat, start at boot and
> wait-for-device (verified on the N82 except self-update; 0.5.1 adds
> `symbiolink_updater.exe` for self-update, which failed on the N82; fixed in
> 0.5.2, hardware test pending). Remaining limits (about
> 10 fps, no reboot API, one client at a time, no authentication) are listed below and in [docs/CHECKLIST.md](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/CHECKLIST.md).

## What works today

State as of 0.6.6. "Verified" means run on a real phone: Nokia N79 (FP2) and
Nokia N82 (FP1), both over Wi-Fi and over the USB cable; "implemented" means
written and covered by the offline tests only.

| Area | State | Notes |
|---|---|---|
| SL/1 protocol, device server, `symdb`, Wi-Fi and USB | **verified** (N79, N82) | one client at a time; 107 PC tests + phone-side tests |
| Screen mirror, `rgb565z` delta format (default) | **verified** | phone 22-34 ms per frame vs ~110 ms for JPEG; sends nothing while the screen is still; JPEG kept as fallback |
| Key and text input, files, apps, processes, SIS install, self-update | **verified** | needs Open4All (see Requirements) |
| Clipboard (`symdb clip`), `symdb shell py`, SMS and contacts list, camera snapshot | **verified** (0.6.0) | |
| Pairing (`symdb pair`) | **verified** | trusted automatically over USB; 6-digit code pairing over Wi-Fi |
| Background server `symbiolinkd.exe` | **partly verified** | most ops verified; hand-over after the app exits not yet |
| USB relay with stale-data protection | **verified** (N79, N82) | reopens the port after every PC session; replaces a stale relay on start |
| Own Wi-Fi network picker | **verified** (N79, N82) | the system picker crashed the app in 0.6.0/0.6.1; repeated picks no longer do |
| Start at boot | **verified** (N82) | app, background server and USB relay come up after a restart |
| Port forwarding, reverse, HTTP proxy through the PC | **verified** (N79, N82) | `symdb forward`, `reverse`, `reverse --proxy` (HTTP and HTTPS); the PC's firewall must allow the phone to reach a forwarded PC port |
| Backup and restore (`symdb backup`, `symdb restore`), audio record | **verified** (N79, N82) | SMS restore is not possible on PyS60 |
| Notifications (`symdb notify`), SMS send, crash log | **implemented** | |
| `symcast --record out.mp4` | **verified** (N82) | writes H.264; a still screen records one frame (the delta format sends nothing then) |
| Drag and drop | **implemented** | |
| Bluetooth (`-s bt:MAC`), several phones (`-s`), libusb (`-s usblib`) | **implemented** | Windows/macOS untested |
| Touch injection (`symdb input tap/swipe/longpress/touch`, mouse in symcast) | **implemented** (0.7.0), not yet tried on hardware | Symbian^3 / Belle touch screens; follows screen rotation |
| Reboot | **unsupported** | no public API on S60 3rd Edition |

Open issues are tracked in [docs/CHECKLIST.md](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/CHECKLIST.md) ("0.6.x open issues").

## More documentation

- [All symdb commands, side by side with adb](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/COMMANDS.md)
- [Requirements and details](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/DETAILS.md): ports, pairing and security, forwarding and the PC's internet, background server, Bluetooth, several phones, USB on Windows/macOS, Wi-Fi, the USB rule, trying it without a phone
- [How it fits together, hardware verification, roadmap](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/HOW-IT-WORKS.md)
- [Protocol](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/PROTOCOL.md), [architecture](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/ARCHITECTURE.md), [development](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/DEVELOPMENT.md)

## Limitations (read before filing a bug)

- **PyS60 1.4.5 only.** One Python runtime per S60 3rd Edition generation. S60
  5th Edition and Symbian^3 normally use PyS60 2.x (Python 2.5, `btsocket`,
  `kf_` pyd names); the Symbian Belle support in 0.7.0 assumes the 1.4.5
  runtime installs and runs there, which is not verified yet.
- **Frame rate is capped at about 10 fps** by the phone's JPEG encode.
- **One client at a time**, and the phone cannot tell who connected (PyS60 has
  no `getpeername`), hence the UDP announcement direction.
- **Keypad autolock** blocks injected keys until the phone is unlocked.
- **0.5.0 needs a developer-unlocked phone**: silent install (TrustedUI) and process kill
  (PowerMgmt) are system capabilities; a stock phone refuses the SIS.
- **No reboot**: the public S60 3rd SDKs have no restart API (`symdb reboot`
  says so). `symdb shell kill SysAp --force` may force a restart (untested:
  a dying system-critical process reboots the phone), but that is a crash, not an API.
- **Start at boot** works when SymbioLink is installed to `C:`.
- **Key injection needs `SwEvent`**, a system capability: a stock phone refuses
  a self-signed package that declares it. Use an Open4All phone or a developer
  certificate.
- **Authenticated, not encrypted (0.6).** Only paired PCs (and the USB cable)
  can send commands, but the session is not encrypted or integrity-protected
  after the handshake: someone who can take over TCP connections on the LAN
  can still read or inject traffic. Pair over USB on untrusted Wi-Fi.
- **Bluetooth and the libusb transport are new in 0.6** and only partly
  tested (see docs/CHECKLIST.md); Windows/macOS USB is untested.

## Scope

SymbioLink is verified on **S60 3rd Edition** phones (Symbian OS 9.1-9.3, FP1 and FP2): the Nokia N79 and N82. Symbian Belle (Nokia 808) support exists since 0.7.0 but is untested on hardware. Other Symbian families use different UI layers, SDKs and security rules, so the phone app and the native module (`_symbiolink.pyd`, the USB relay, the capture and key-injection code) will not simply install or run on them.

| Family | Symbian OS | Example phones | Status here |
|---|---|---|---|
| S60 3rd Edition (+ FP1, FP2) | 9.1-9.3 | N79, N82, N95, E71 | **supported** (tested on N79, N82) |
| S60 5th Edition (Symbian^1) | 9.4 | 5800, N97 | not tried; touch screen, so key-only mirroring needs touch input |
| Symbian^3, Anna, Belle | 9.5 / 10.x | N8, E7, 808 PureView | **experimental** (0.7.0-0.7.2): any screen size and rotation, touch input, 808 key profile, PyS60 2.0 build; untested on hardware |
| S60 1st and 2nd Edition | 6.1-8.1 | 6600, 7650, N-Gage | not tried; no secure platform, different native ABI |
| UIQ 3 | 9.1-9.2 | P990, G900 | not tried; different UI and key model |
| Series 80, Series 90 | 6.x-7.x | 9500, 7710 | not tried |

(Phones listed are examples of each family, not a test list.)

**Want to help?** If you have another Symbian device and want to port SymbioLink, you are welcome to build on this: the wire protocol ([protocol/slproto.md](https://github.com/manojanasuri16/SymbioLink/blob/main/protocol/slproto.md)) is separate from the phone side, so a new phone app only has to speak SL/1 and the PC tools keep working. I may also extend it to other devices myself later. Open an issue or a pull request.

## Related projects

- [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain) - the toolchain used to build this.

## Development

Building the phone package, tests and releasing: see
[docs/DEVELOPMENT.md](https://github.com/manojanasuri16/SymbioLink/blob/main/docs/DEVELOPMENT.md).

## Licence

MIT, see [LICENSE](LICENSE). The Python for S60 1.4.5 runtime SymbioLink needs
is Nokia's, released as open source under the Apache License 2.0; it is not
included in `SymbioLink.sis` and is installed separately. The S60 SDK and the Symbian toolchain keep their own licences and
are not redistributed here.
