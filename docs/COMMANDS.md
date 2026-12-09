# adb commands and their symdb equivalents

Part of the [SymbioLink README](../README.md).


Connect once (`symdb connect ...`) and the phone is remembered; `-s DEVICE`
picks one per command (`-s 192.168.1.20`, `-s usb`, `-s usb:/dev/ttyACM1`,
`-s usblib`, `-s bt:00:1D:FD:8A:AD:44`, or the phone id `symdb devices` shows).

**0.6: pair first.** A 0.6 phone app only obeys PCs it is paired with (USB
through the relay is trusted). Run `symdb pair` once and type the 6-digit
code the phone shows; see *Pairing and security*.

The 0.5.0 rows (install, uninstall, pm list, start, ps, kill, logcat, reboot,
wait-for-device, bootstart) **need a developer-unlocked (Open4All) phone**: since 0.5.0 the
SIS asks for the system capabilities TrustedUI and PowerMgmt (plus SwEvent), so
it no longer installs on a stock phone. They are implemented and tested
against the fake phone; hardware test pending (docs/CHECKLIST.md).

| adb (Android) | symdb (Symbian) | Notes |
|---|---|---|
| `adb devices` | `symdb devices [--bt]` | every phone on USB, Wi-Fi (UDP 47021 announcements) and with `--bt` Bluetooth, with its id and pairing state; `--discover` = only the Wi-Fi list |
| `adb -s SERIAL ...` | `symdb -s SPEC ...` | `host[:port]`, `usb[:/dev/ttyACMn]`, `usblib[:BUS-ADDR]`, `bt:MAC[/CH]`, or a phone id (16 hex) |
| `adb connect 192.168.1.20` | `symdb connect 192.168.1.20` | Wi-Fi, TCP 47020 |
| *(adb over USB)* | `symdb connect --usb` | PC Suite mode; auto-detects `/dev/ttyACM*` |
| *(adb over USB, no driver)* | `symdb connect --usblib` | the cable through libusb (`pip install 'symbiolink[usb]'`), for Windows/macOS; untested there |
| *(Bluetooth)* | `symdb connect bt:00:1D:FD:8A:AD:44` | RFCOMM, after Options > Bluetooth > On in the app |
| *(adb key authorization)* | `symdb pair`, `symdb unpair [--all]`, `symdb paired` | 6-digit code shown on the phone; keys in `~/.config/symbiolink/keys.json` |
| `adb forward tcp:8000 tcp:80` | `symdb forward tcp:8000 HOST:80` | PC port -> phone -> HOST:80 (`127.0.0.1` = the phone itself); runs until Ctrl+C |
| `adb reverse tcp:8000 tcp:8000` | `symdb reverse tcp:8000 tcp:127.0.0.1:8000` | phone `127.0.0.1:8000` -> PC; runs until Ctrl+C |
| *(phone uses the PC's internet)* | `symdb reverse --proxy [8080]` | HTTP/HTTPS proxy for phone apps at `127.0.0.1:8080`; see *Internet through the PC* |
| `adb disconnect` | `symdb disconnect` | forget the remembered phone |
| `adb push photo.jpg /sdcard/` | `symdb push photo.jpg 'E:\Images\'` | Symbian paths: `C:` phone memory, `E:` memory card |
| `adb pull /sdcard/file.txt .` | `symdb pull 'E:\file.txt' .` | a file a running app keeps open (such as an app's log) is refused by the phone, even for copies; symdb says so. `symdb pull --stop <app> 'E:\app_log.txt'` stops the app first |
| `adb shell ls /sdcard` | `symdb shell ls 'E:\'` | |
| `adb shell mkdir ...` | `symdb shell mkdir 'E:\Others\new'` | |
| `adb shell rm ...` | `symdb shell rm 'E:\Others\old.txt'` | files or empty folders |
| `adb shell getprop` / `dumpsys` | `symdb shell info` | model, firmware, screen, memory, native module |
| `adb shell dumpsys battery` | `symdb shell battery` | |
| `adb shell input keyevent KEYCODE_MENU` | `symdb input key menu` | keys: `up down left right select lsk rsk call end menu clear 0-9 star hash volup voldown focus camera` (`focus` = camera key half press) |
| `adb shell input text "hello"` | `symdb input text hello` | |
| `adb shell input tap 100 200` | `symdb input tap 100 200` | touch-screen phones (Nokia 808 support is untested on hardware); screen pixels in the current orientation (as in `screencap`) |
| `adb shell input swipe 10 500 10 100 300` | `symdb input swipe 10 500 10 100 300` | duration in ms (default 300, max 5000) |
| `adb shell input swipe 50 50 50 50 1000` | `symdb input longpress 50 50 [ms]` | default 1000 ms |
| `adb shell input motionevent DOWN 5 5` | `symdb input touch down 5 5` | `down`, `move`, `up` one event at a time |
| `adb exec-out screencap -p > s.png` | `symdb screencap s.jpg` | JPEG, full screen (follows rotation) |
| `adb install app.apk` | `symdb install app.sis [--drive C\|E]` | silent (`RSWInstSilentLauncher`): pushes to `C:\Data\symdb_install.sis`, installs, deletes the copy. Installing SymbioLink itself hands over to `symbiolink_updater.exe` and waits for the new version (see *Self-update*). **Needs a developer-unlocked phone** (TrustedUI) |
| `adb uninstall pkg` | `symdb uninstall 0x2000ABCD` | silent, by package UID. **Needs a developer-unlocked phone** |
| `adb shell pm list packages` | `symdb shell pm list [FILTER]` | UID, caption, exe path (`RApaLsSession`) |
| `adb shell am start -n ...` | `symdb shell start <uid\|name>` (or `shell am start`) | `RApaLsSession::StartApp` |
| `adb shell ps` | `symdb shell ps` | SID, priority, state, full process name (`*` = SymbioLink) |
| `adb shell kill` / `am force-stop` | `symdb shell kill <uid\|name\|exe\|caption> [--force]` | `RProcess::Kill` (name matches the process, the exe file name such as `Calcsoft.exe` or the app caption); refuses SymbioLink itself and core system processes unless `--force`. **Needs a developer-unlocked phone** (PowerMgmt) |
| `adb logcat` | `symdb logcat [PATH] [-f] [--from-start]`, `symdb logcat --list` | without PATH: every `*_log.txt` on `E:\` and `C:\Data` (including the crash log `E:\symbiolink_crash_log.txt`), lines prefixed with the file name; with PATH tails one file (0.5 s poll) |
| `adb shell` (python) | `symdb shell py`, `symdb shell py -c CODE` | Python 2.2 REPL running on the phone in a persistent namespace (`:reset` clears it). `--timeout SECONDS` (default 120) gives up on a call that never returns, such as a blocked socket; the phone stays busy until that call ends |
| *(notifications)* | `symdb notify [--no-desktop] [--json]` | new SMS and missed calls, printed and shown via `notify-send`; Python: `symbiolink.events.listen()` |
| `adb shell content query sms` | `symdb sms list [--folder inbox\|sent] [--limit N]`, `symdb sms send NUMBER TEXT --yes` | PyS60 `inbox` / `messaging`; send refuses without `--yes` |
| *(contacts)* | `symdb contacts list`, `symdb contacts export out.vcf`, `symdb contacts import in.vcf` | vCard via the PyS60 `contacts` module |
| *(camera)* | `symdb camera snap out.jpg [--size 640x480] [--front]` | `camera.take_photo` (size must be one the camera offers) |
| `scrcpy --audio` (partial) | `symdb audio record out.wav --seconds N` | records on the phone (`audio.Sound.record`), then pulls the file; no live audio stream |
| `adb backup` / `restore` | `symdb backup DIR`, `symdb restore DIR` | C:\Data files + SMS (JSON) + contacts (.vcf); restore pushes files and imports contacts, SMS cannot be restored |
| `adb shell cmd clipboard` | `symdb clip get`, `symdb clip set TEXT`, `echo hi \| symdb clip set -` | the phone clipboard (plain text, what Copy/Paste in S60 editors use) |
| *(adbd status)* | `symdb daemon status\|app\|off\|on`, `symdb daemon boot-app on\|off` | the background server `symbiolinkd` (works with the app closed, core commands only); `app` starts the full app |
| `adb reboot` | `symdb reboot` | reports "not available": the public SDKs have no restart API (see PROTOCOL.md) |
| `adb wait-for-device` | `symdb wait-for-device [--timeout 120]` | retries USB, the last device, remembered Wi-Fi addresses and discovery |
| *(none)* | `symdb bootstart on\|off` | SymbioLink start at boot (also on the phone menu) |
| *(push the installer only)* | `symdb install-app` | pushes the bundled SymbioLink.sis for a manual install |
| `adb version` | `symdb --version` | |
| - | `symdb caps` | what this phone can and cannot do |
| - | `symdb sis-path`, `symdb setup-udev` | setup helpers |

