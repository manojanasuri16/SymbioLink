# Commands (SL/1 control plane)

The byte layout lives in [../protocol/slproto.md](../protocol/slproto.md).
This file describes what the commands mean.

## Conversation

```
PC                                            phone
 |  REQ {"op":"hello", ...}  -----------------> |
 |  <---------------- RES {"ok":true,"device":…} |
 |  REQ {"op":"fs.read", "path": …} ----------> |
 |  <---------------- RES {"ok":true,"size":n}   |
 |  <---------------- DATA ... DATA (n bytes)    |
```

- One request at a time. The client waits for the `RES`/`ERR` before sending
  the next `REQ`, except during file transfer where `DATA` frames follow.
- `ERR` payload: `{"error": "human readable reason"}`.
- Sequence numbers are the sender's counter; a response repeats the sequence of
  its request, data frames repeat the sequence of the command they belong to.

## Operations

### `hello`

```json
{"ok": true, "proto": 1, "server": "symbiolink 0.5.0",
 "device": {...}, "caps": {...}}
```

`device` is the same object `info` returns; `caps` is the same object `caps`
returns. Sent by `symdb connect` and by every `Device.connect()`.

### `caps`

```json
{"caps": {"screen": {"state": "ok", "detail": "CWsScreenDevice via _symbiolink.pyd"},
          "input":  {"state": "blocked", "detail": "process lacks SwEvent (reinstall the SIS on an Open4All phone)"},
          ...}}
```

States: `ok`, `degraded`, `unsupported`, `blocked`, `unverified`.

### `info`

```json
{"model": "Nokia N79", "platform": "S60 3rd Edition",
 "os_version": "…", "screen": {"width": 240, "height": 320, "touch": false},
 "memory": {"ram_free": 61145088, "ram_total": 100663296},
 "native": {"loaded": true, "error": null}, "profile": "n79",
 "uptime_s": 3605, "started_at_boot": false}
```

`uptime_s` (0.5.1) is the time since the phone booted (-1 without the native
module); `started_at_boot` is true when the server started less than 120 s
after boot (recorded when the server starts).

Field values come from the device: HAL and capability data from the native
module when present, otherwise whatever PyS60's `sysinfo`/`appuifw` can report.
Missing values are omitted rather than invented.

### `battery`

```json
{"percent": 77, "charging": false}
```

### `fs.list`

Request `{"path": "C:\\Data"}`. Response:

```json
{"path": "C:\\Data", "entries": [{"name": "x.txt", "dir": false, "size": 12}]}
```

A path that cannot be read returns `entries: []` plus an `error` string, so a
listing failure is distinguishable from an empty directory.

### `fs.read`

Request `{"path": "…"}` → `RES {"ok": true, "size": n, "path": "…"}` followed by
`DATA` frames totalling exactly `n` bytes. The client reads `n` bytes and does
not trust the frame boundaries.

### `fs.write` / `fs.write.end`

```
REQ {"op":"fs.write","args":{"path":"…","size":n}}   -> RES {"ok":true}
DATA … DATA                                           (n bytes total)
REQ {"op":"fs.write.end","args":{"path":"…","size":n}} -> RES {"ok":true,"size":n}
```

The phone opens the file on `fs.write`, appends each `DATA` payload, and on
`fs.write.end` compares the byte count with `size`; a mismatch is an `ERR` and
the partial file stays on the device for inspection. One upload at a time.

### `fs.mkdir`, `fs.rm`

Request `{"path": "…"}` → `{"ok": true, "path": "…"}`. `fs.rm` removes files and
empty directories (recursively for the contents of a directory, one level at a
time in Phase 1).

### `screen.capture`

Response:

```json
{"ok": true, "mime": "image/jpeg", "width": 240, "height": 320,
 "size": 12345, "source": "native"}
```

followed by the JPEG bytes as `DATA` frames. `source` is `native` when
`_symbiolink.pyd` did the capture, `pys60` when the fallback was used.

### `screen.frame` (0.2.0)

Request `{"quality": 50}` (optional, clamped 10-95, default 50). Response:

```json
{"ok": true, "mime": "image/jpeg", "width": 240, "height": 320,
 "size": 15000, "quality": 50, "source": "native"}
```

followed by exactly one `DATA` frame (same seq) holding the whole JPEG. A frame
is always <= 65536 bytes: if the encode is larger the phone re-encodes at
quality - 20 (down to 10) and reports the quality it used.

### `screen.stream` / `screen.stream.stop` (0.2.0)

Request `{"quality": 50, "interval_ms": 0, "max_frames": 0}` (all optional;
`interval_ms` = minimum gap between frames, 0 = as fast as possible;
`max_frames` 0 = unlimited). The phone answers with `RES`
`{"ok": true, "mime": "image/jpeg", "quality": 50, "interval_ms": 0,
"max_frames": 0, "source": "native"}` and then pushes frames: each is one
`DATA` frame with the stream request's seq containing one complete JPEG.
The next frame is captured only after the previous one has been fully
written, so a slow link lowers the frame rate instead of queueing.

The client may send other requests while streaming (e.g. `input.key`); their
`RES` frames interleave with the stream's `DATA` frames and are told apart by
seq. Stop with `screen.stream.stop` (no args): reply `{"ok": true, "frames": n}`
on the stop request's seq; no stream `DATA` follows that reply. With
`max_frames` the phone ends on its own with a `RES` on the stream's seq:
`{"ok": true, "end": true, "frames": n}`. A capture failure ends the stream
with an `ERR` on the stream's seq. Only one stream at a time
(`a stream is already running`). Disconnecting stops the stream.

### `input.key` (0.2.0)

Request `{"key": "select", "action": "press"}`. `action` is `press` (down+up,
default), `down` or `up`. Key names (case-insensitive): `up down left right
select lsk rsk call end menu clear backspace 0-9 star hash`; the list is also in
`caps.input.keys`. Response `{"ok": true, "key": "select", "action": "press",
"scan": 167, "code": 63557}`. Injection is `RWsSession::SimulateRawEvent` with the
scan code (needs SwEvent), so it goes to whichever app is in the foreground.

### `input.text` (0.2.0)

Request `{"text": "hello"}` (max 256 characters) → `{"ok": true, "sent": 5}`.
Each character is sent as a key event with that character code
(`RWsSession::SimulateKeyEvent`), which editors accept directly; it is not
multi-tap.

## Packages, apps, processes, logs (0.5.0)

UIDs and SIDs are strings of 8 lower-case hex digits (`"e7a3d601"`); requests
also accept `"0xE7A3D601"`. Results that come from a Symbian call carry
`code` (the error code, 0 = ok) and `result` (the code as text, including the
SW installer codes `KSWInstErr*` -30471..-30483). These ops need the native
module; `caps` reports each one (`install`, `apps`, `processes`, `kill`,
`reboot`, `logs`, `bootstart`) as `ok`, `blocked` (capability missing, e.g. a
stock phone) or `unsupported`.

### `pkg.install`

Request `{"path": "C:\\Data\\symdb_install.sis", "drive": "C", "overwrite": true,
"uid": "2000abcd"}` (`drive` C or E, default C; `uid` optional, the phone reads
the package UID from the SIS header itself). Silent:
`SwiUI::RSWInstSilentLauncher::SilentInstall` with `TInstallOptions` upgrade,
untrusted, capabilities, overwrite, kill-app allowed, OCSP off, no download.
Needs TrustedUI. The call blocks the server until the installer finishes, so
the client uses a long timeout (`symdb install`: 300 s).

```json
{"ok": true, "path": "…", "drive": "C", "uid": "2000abcd", "code": 0, "result": "ok"}
```

A failed install is still a `RES` with `ok: false` and the code. After any
non-self install or uninstall the server starts `symbiolink_usb.exe` again
(single instance, so a second start is harmless) in case the installer stopped
it. The relay is not killed for non-self installs.

When the package UID is `e7a3d601` (SymbioLink itself) the phone answers first
(0.5.1):

```json
{"ok": true, "self": true, "reconnect_after": 40,
 "detail": "handing over to the updater, reconnect in ~40 s", …}
```

A running PyS60 app cannot have its own package replaced (0.5.0 on the N82:
`KSWInstErrFileInUse`, -30477). So once the reply has left the send queue the
server starts `symbiolink_updater.exe "<sis path> <drive> e7a3d601"` and
exits (0.5.2: `set_exit()` and then it kills its own process). The SIS
sent for a self install must be the app package alone: `symdb install` sends
`SymbioLink-app.sis`, installing `SymbioLink-updater.sis` first with an
ordinary `pkg.install`, and the 0.5.2 updater refuses a SIS that contains its
own package (with kill-app allowed the installer would close the updater
mid-install: the 0.5.1 failure). The ops are unchanged, so this works with
0.5.1 servers. The updater (its own package, UID `0xE7A3D5F9`, embedded in
the full SymbioLink.sis) waits up to 30 s for the app (SID `e7a3d601`) and the relay
(SID `e7a3d5f8`) to exit, kills what is left, installs silently, with kill-app not allowed (0.5.2), then always
starts SymbioLink again (`RApaLsSession::StartApp`, fallback
`RProcess::Create`). Its log is `E:\symbiolink_updater_log.txt` (or
`C:\Data\`). If the updater cannot be started the server falls back to the
old in-process install (stops the relay, installs, logs the error and starts
the relay again). The temp SIS is left on the phone; `symdb install` waits up
to 150 s for a server with a different version, then deletes it.

### `pkg.uninstall`

Request `{"uid": "2000abcd"}` → `{"ok": true, "uid": "…", "code": 0, "result": "ok"}`.
`RSWInstSilentLauncher::SilentUninstall` (kill app, break dependencies
allowed). Uninstalling `e7a3d601` is refused unless `"force": true`.

### `app.list`, `app.start`

`app.list` → `{"ok": true, "apps": [{"uid": "10005a22", "caption": "Calculator",
"exe": "Z:\\sys\\bin\\calcsoft.exe"}, …]}` (`RApaLsSession::GetAllApps` /
`GetNextApp`).

`app.start {"uid": "10005a22"}` or `{"name": "calc"}` (exact caption, else a
unique substring) → `{"ok": true, "uid": "…", "code": 0, "result": "ok"}`.
`RApaLsSession::StartApp` with a `CApaCommandLine` (`EApaCommandRun`); falls
back to `RProcess::Create` on the exe.

### `proc.list`, `proc.kill`

`proc.list` → `{"ok": true, "procs": [{"name": "calcsoft.exe[10005a22]0001",
"sid": "10005a22", "priority": 350, "exit_type": "running", "running": true,
"self": false}, …]}` (`TFindProcess`; `exit_type` is `running`, `kill`,
`terminate` or `panic`).

`proc.kill {"uid": "10005a22"}` or `{"name": "calcsoft"}` (base name without
`[…]` and `.exe`, or the full name; since 0.5.1 also the exe file name from the
app list, e.g. `Calcsoft` or `Calcsoft.exe`, or the app caption, e.g.
`Calculator`, all case-insensitive) → `{"ok": true, "killed": ["…"]}`.
`RProcess::Kill`, needs PowerMgmt. Always refuses the server itself; refuses
core system processes (ekern, efile, estart, starter, sysap, ewsrv, …) unless
`"force": true`.

### `sys.reboot`

Always `ERR "reboot not available: …"`. The public S60 3rd SDKs (3.1 and 3.2)
have no restart call: `RStarterSession` (`starterclient.h`) is not shipped,
`UserHal::SwitchOff` only powers off, `Power::PowerDown` is for the domain
manager.

### `sys.bootstart`

`{}` reads, `{"enable": false}` / `{"enable": true}` sets →
`{"ok": true, "enabled": false, "detail": "…"}`. The SIS installs a startup
list resource (`!:\private\101f875a\import\[e7a3d601].rsc`,
`STARTUP_ITEM_INFO` with `\sys\bin\SymbioLink_0xe7a3d601.exe`); "off" is the
flag file `C:\Data\symbiolink_boot_off.txt`: the app exits at once when it
exists and the phone has been up for less than 120 s.

### `log.read`, `log.list`

`log.read {"path": "E:\\x_log.txt", "offset": 0, "max": 65536}` →
`RES {"ok": true, "path": "…", "start": 0, "offset": 1234, "size": 1234,
"file_size": 1234}` followed by `size` bytes in `DATA` frames. A negative
`offset` counts from the end; an offset past the end (file truncated or
recreated) restarts at 0. `max` is capped at 65536. `symdb logcat -f` polls
this every 0.5 s with the returned `offset`.

`log.list` → `{"ok": true, "logs": [{"path": "E:\\symbiolink_log.txt", "size": n}]}`:
`*_log.txt` in `E:\`, `C:\Data\` and `C:\`.

## Errors the client can expect

| Error text | Cause |
|---|---|
| `unknown op '…'` | command not implemented by this server version |
| `no upload in progress` | `DATA` frame or `fs.write.end` without `fs.write` |
| `size mismatch: got N want M` | truncated or over-long upload |
| `listen failed: …` | the phone could not bind port 47020 |
| `unknown key '…' (known: …)` | `input.key` name not in the device key table |
| `key injection needs _symbiolink.pyd` | the native module did not load |

## Versioning

`proto` is `1`. A breaking change to framing or to a command's meaning bumps it;
the server rejects frames with another version instead of guessing. Adding new
ops is not a version bump - clients discover them with `caps` and fall back to
an error message.

## USB cable transport (0.3.0, verified on N79 in 0.3.5)

SL/1 is unchanged over the cable: the same byte stream as Wi-Fi TCP, with no
extra framing. On the phone, `symbiolink_usb.exe` (UID 0xE7A3D5F8, started automatically
at app launch; menu "Start USB relay" restarts it) opens the first free USB
CDC-ACM port (`ACM::0` is held by the modem, so in practice `ACM::1`) and relays it byte for byte to the server on
`127.0.0.1:47020`. The phone must be in PC Suite mode. The phone's own modem
port (`ACM::0`) is held by the phone, so in practice `ACM::1` is the one that
opens. The TCP session opens on the first serial bytes and closes when the PC
drops DTR/RTS (closing the tty) or the server drops it. Log:
`E:\symbiolink_usb_log.txt` (else `C:\Data\symbiolink_usb_log.txt`).

On the PC, `SerialTransport` opens the `/dev/ttyACM*` whose USB parent has
idVendor 0421 (raw mode, stdlib only), probing each with `hello` when there
are several: `symdb connect --usb [DEV]`, `symdb -s usb ...`,
`symdb -s usb:/dev/ttyACM1 ...`, `symcast --usb [DEV]`.

Linux needs `src/symbiolink/data/70-symbiolink.rules` (`symdb setup-udev`). It makes `cdc_acm` bind the
vendor-protocol port (so it appears as `/dev/ttyACM1`) and grants the logged-in
user access. Without it no serial port is found.
