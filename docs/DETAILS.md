# Requirements and details

Part of the [SymbioLink README](../README.md).

## Requirements in detail

**Phone**

- An S60 3rd Edition phone (FP1 or FP2; see *Tested on* above) for the reference path
  (FP1 and 5th Edition need their own platform adapter - see
  [ARCHITECTURE.md](ARCHITECTURE.md#platforms)). Verified on firmware
  10.045 (RM-348).
- **Requirements: Python for S60 1.4.5. Install it first:**
  [PythonForS60_1_4_5_3rdEd.sis](https://github.com/manojanasuri16/SymbioLink/raw/main/phone/vendor/PythonForS60_1_4_5_3rdEd.sis) (not bundled since 0.6.3; the installer
  warns if it is missing). The script shell is not needed.
- Wi-Fi, for the Wi-Fi transport. The phone picks the access point when the
  server binds its socket. The USB transport does not need Wi-Fi.
- For USB: the phone's connection mode set to **PC Suite**.
- Install SymbioLink on **the same drive as Python for S60** (phone memory,
  C:, is recommended; start at boot also needs C:). Installing on a different
  drive is experimental: a helper (`symbiolink_rscfix.exe`) runs during the
  install to make it work, but this is not yet confirmed on a phone.
- **A developer-unlocked phone: Open4All (or a developer certificate) active when you
  install.** The package asks for `SwEvent` (key input) and `CommDD` (USB
  relay), system capabilities a stock phone refuses, so on a stock phone
  the whole install is refused. See the box at the top for the unlock guide.

| Works on | Developer-unlocked S60v3 phone (Open4All) | Stock phone |
|---|---|---|
| Install SymbioLink | yes | no (installer refuses) |
| Wi-Fi: mirror, screenshots, files, info | yes | - |
| Key and text input | yes | - |
| USB cable | yes | - |

**PC**

- Linux with Python 3.9+. `pipx install symbiolink` brings PyQt5 (for
  `symcast`) along; `symdb` itself uses only the standard library.
- For USB: the udev rule installed (`symdb setup-udev --install`, see First run).
  Without it the phone's second serial port does not appear and `--usb` finds
  nothing.
- Only to rebuild the phone package yourself: the Symbian toolchain
  [symbian-s60v3-toolchain](https://github.com/manojanasuri16/symbian-s60v3-toolchain)
  (GnuPoc + CodeSourcery GCCE 3.4.3 + S60 3.2 SDK) and Python 2.7 for ensymble.
  The PC package already ships a built `SymbioLink.sis`.

## Details

### Ports and devices

`-s host[:port]` selects a device explicitly, `-s usb` or `--usb` the cable
(`-s usblib`, `-s bt:MAC`, `-s <phone id>`: see below);
`SYMDB_DEVICE` does the same from the environment. Ports: **47020/TCP** (server,
also the local end of the USB relay), **47021/UDP** (announcements).

The TCP port can be changed in the app (**Options → Port**, used after a
restart). The phone announces it, so `symdb devices` still finds the phone;
without discovery use `symdb connect <phone-ip>:<port>`. The USB cable follows
the setting by itself. Most people should keep 47020.

### Pairing and security

From 0.6 the phone app only takes commands from paired PCs:

```sh
symdb pair              # the phone shows a code (screen + pop-up), type it here
symdb shell info        # from now on this PC authenticates by itself
symdb paired            # phones this PC is paired with
symdb unpair            # forget this PC on the phone and the phone here
```

Over the USB cable no code is needed: the relay proves the session came over
the cable (a per-install token), so USB works unpaired and `symdb pair` over
USB pairs without a code. Wi-Fi and Bluetooth always need pairing. On the
phone, **Options → Paired PCs → Forget all** drops every PC. Pairing uses
SPAKE2 with the code (a Wi-Fi sniffer learns nothing; three wrong codes stop
the pairing for 30 s), later connections a mutual HMAC-MD5 challenge. The
session itself is not encrypted: details and limits in PROTOCOL.md.
A 0.5 `symdb`/`symcast` gets "pairing required ... too old" from a 0.6 phone
over Wi-Fi; update it (`pip install -U symbiolink`).

### Port forwarding and internet through the PC

```sh
symdb forward tcp:8022 127.0.0.1:22        # PC :8022 -> a server running on the phone
symdb reverse tcp:8000 tcp:127.0.0.1:8000  # phone 127.0.0.1:8000 -> PC :8000
symdb reverse --proxy                      # phone apps get the PC's internet
symdb reverse --proxy -L tcp:8022=127.0.0.1:22   # several tunnels, one session
```

The tunnels ride inside the normal connection (Wi-Fi, USB or Bluetooth) and
last until Ctrl+C. The phone has one client connection, so put every tunnel
of a session in one command (`-L`, `-R`); running another `symdb` command
takes the connection over and ends them. At most 4 tunnelled connections at a
time on the phone (socket server limit).

**Internet through the PC.** `symdb reverse --proxy` runs an HTTP proxy on the
PC (plain `http://` requests and `CONNECT` for HTTPS and other TCP) and opens
it on the phone at `127.0.0.1:8080`. Phone apps use it when their access point
has that proxy:

1. **Settings → Connectivity → Destinations** (FP1: **Connection → Access
   points**), open the access point the app uses, **Options → Advanced
   settings** (or **Proxy server address**): address `127.0.0.1`, port
   `8080`.
2. Start `symdb reverse --proxy` (keep it running), then open the app.

Limits: the app still needs that access point to come up (the phone starts a
connection before it uses a proxy; a Wi-Fi network without internet access
works, a packet data access point needs a SIM and a non-Offline profile).
HTTPS still runs between the phone app and the server: the proxy only
relays the encrypted bytes, so the app's own TLS (old ciphers, expired
roots) is unchanged; plain HTTP through the proxy works regardless. Apps that
ignore the access point proxy (most Java ME and socket apps) are not proxied.
PyS60 apps can connect to `127.0.0.1:8080` themselves.

### Background server (symbiolinkd)

`symbiolinkd.exe` comes with the app and keeps SymbioLink reachable when the
app is closed, like adbd: it starts at boot (and whenever the app starts),
listens on the same port while the app is not running and gets out of the
way as soon as the app runs. It has the core commands (files, screen and
symcast, keys and text, install/uninstall, apps, processes, logs, clipboard)
and the same pairing keys; SMS, contacts, camera, audio, `shell py`, port
forwarding, Bluetooth and pairing itself need the app: `symdb daemon app`
starts it (reconnect after ~12 s). `symdb daemon off` stops it for good
(file `C:\Data\symbiolinkd_off.txt`), `symdb daemon boot-app on` makes it
start the full app at boot as well. Its log is `E:\symbiolinkd_log.txt`.
Details: ARCHITECTURE.md.

### Bluetooth

On the phone **Options → Bluetooth → On** starts an RFCOMM service named
SymbioLink (off by default). Pair the phone with the PC in the system
Bluetooth settings, then `symdb -s bt:<phone MAC> shell info` (Linux/BlueZ).
`symdb devices --bt` probes the Bluetooth devices BlueZ already knows; there
is no inquiry scan (with several paired devices it can take a minute). Bluetooth needs SymbioLink pairing like Wi-Fi.
It also needs a Python built with Bluetooth sockets: the system Python is fine, but the standalone builds `uv` downloads are not (symdb then says *this Python has no Bluetooth sockets*). Install with `uv tool install symbiolink --python /usr/bin/python3` or use pipx.

### Several phones

`symdb devices` lists every phone with its id; pick one with `-s`, like adb:
`-s 3f2a9c0d11e4b7a8` finds that phone on whatever transport it is on now
(the last address it was seen at, USB, Wi-Fi, then Bluetooth when
`SYMDB_BT_SCAN=1`). `SYMDB_DEVICE` does the same from the environment.

### USB on Windows and macOS (libusb, untested)

Linux uses the serial driver and the udev rule. Elsewhere, and on Linux
without the rule, `pip install 'symbiolink[usb]'` adds a libusb transport that
talks to the phone's USB interfaces directly: `symdb -s usblib shell info`,
`symcast` the same way. **Not tested on Windows or macOS.**

- **Windows:** the phone's SymbioLink port needs the WinUSB driver. With the
  phone in PC Suite mode run [Zadig](https://zadig.akeo.ie/), **Options →
  List All Devices**, and replace the driver of the phone's CDC interface with
  protocol 255 *and* the data interface right after it (N82: interfaces 12
  and 13; N79: 3 and 4) with **WinUSB**. Leave the other interfaces alone,
  so Nokia PC Suite/Ovi keep working. libusb itself comes with the
  `libusb-package` wheel the extra installs.
- **macOS:** no driver change should be needed (the vendor-protocol port has
  no macOS driver); libusb comes from the same wheel.
- **Linux without the rule:** the rule's third line gives access to the USB
  device; libusb detaches `cdc_acm` while it runs and reattaches it.

### Wi-Fi network

SymbioLink asks once which Wi-Fi network to use and remembers it, so later
starts (including after updates and at boot) connect without asking. To switch:
**Options → Wi-Fi network** in the app, or from the PC `symdb wifi` (list),
`symdb wifi "<name>"` or `symdb wifi <id>` (switch), `symdb wifi --clear`
(ask again next start). A new choice is saved and used from the next start of
the app (switching it while the app runs could close it). In the Offline profile the phone still asks whether to
allow Wi-Fi; that question comes from the phone itself, not from SymbioLink.

### The USB rule

`symdb setup-udev --install` copies the bundled `70-symbiolink.rules` to
`/etc/udev/rules.d/` and reloads udev. The rule does two things. The phone's
second CDC-ACM port (the one `symbiolink_usb.exe` uses) declares a vendor protocol, so
Linux `cdc_acm` skips it; the rule adds the Nokia id so it appears as an extra
`/dev/ttyACMn`, normally `ttyACM1`. The logged-in user also gets access
(`uaccess`), so no `sudo` or `uucp` group is needed. The phone's own modem port
(`ttyACM0`) is held by the phone and reports `KErrAccessDenied`; it is not used.

### Try it without a phone (from a clone)

The fake phone implements the server side over a local directory, so the CLI and
the protocol can be exercised anywhere:

```sh
uv run python tests/fake_phone.py --root /tmp/phone --announce &
uv run symdb -s 127.0.0.1:47020 shell info
uv run symdb -s 127.0.0.1:47020 screencap /tmp/fake.jpg
uv run symcast --fake
```

