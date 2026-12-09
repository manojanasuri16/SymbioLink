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

Request (0.6): `{"client": "symdb", "proto": 1, "hello": 2, "pc_id": "<16 hex>"}`
(`pc_id` only once this PC has one, see *Pairing*).

```json
{"ok": true, "proto": 1, "hello": 2, "server": "symbiolink 0.7.2",
 "device": {...}, "caps": {...},
 "auth": {"state": "ok", "phone_id": "3f2a9c0d11e4b7a8",
          "challenge": "<32 hex>", "paired": 1, "trusted": 0, "via": "tcp",
          "methods": ["hmac-md5"], "pairing": "spake2-modp2048-md5"}}
```

`device` is the same object `info` returns; `caps` is the same object `caps`
returns. Sent by `symdb connect` and by every `Device.connect()`.

`hello` version 2 (0.6): until the connection is authenticated
(`auth.state` `"required"`) the reply carries only `device.model`, no caps.
A client that does not send `"hello": 2` on a connection that needs
pairing gets `ERR "pairing required: this symdb/symcast is too old for
SymbioLink 0.6 (pip install -U symbiolink), then run 'symdb pair'"`, so a
0.5 client stops with that message instead of failing later. A 0.5 server
has no `auth` object; 0.6 clients then work as before.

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
 "os_version": "…", "screen": {"width": 240, "height": 320, "rotation": 0, "touch": false},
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

#### Stream formats: `jpeg` and `rgb565z` (0.6.0)

`screen.stream` takes an optional `"format"`: `"jpeg"` (default, the frames
above) or `"rgb565z"`. The phone lists what it can do in
`caps.screen.formats` (`["rgb565z", "jpeg"]` when `_symbiolink.pyd` has
`capture_delta`); the stream reply says which one it picked in `"format"`
(`mime` `application/x-symbiolink-rgb565z` for rgb565z). A server older than
0.6.0 ignores the argument and sends no `"format"`: that means JPEG, so a
client asks for rgb565z and decodes whatever the reply (or the first byte of
each payload: `0xFF` JPEG, `0x5A` rgb565z) says.

rgb565z sends only what changed. The phone copies the screen into an RGB565
bitmap, compares it with the previous frame in 16-row bands, and sends each
run of changed bands as one rectangle: the union of the changed column spans,
raw RGB565 compressed with zlib. While the screen does not change it sends
nothing (and polls it every 30-120 ms). One screen update is one or more
`DATA` frames on the stream's seq, each payload at most 65536 bytes, all
integers little-endian:

```
payload  offset 0  u8   0x5A ('Z')
                1  u8   flags: 1 = keyframe, 2 = last piece of this update
                2  u16  update number (wraps; the same in every piece)
                4  u16  screen width
                6  u16  screen height
                8  u16  rect count in this piece
               10  u16  piece index (0, 1, ...)
               12       rect count x rect
rect            0  u16  x
                2  u16  y
                4  u16  w
                6  u16  h
                8  u32  zlen
               12       zlen bytes: a zlib stream (RFC 1950) of w*h*2 bytes,
                        rows top to bottom, pixels RGB565 little-endian
                        (r5 g6 b5, red in the high bits)
```

A keyframe covers the whole screen (every band, full width). The first update
of a stream is a keyframe, and so is the first one after the screen size
changes (rotation). Apply the rects of each piece to a framebuffer of the
given size; show the framebuffer when a piece has flag 2. A client that loses
sync (a delta before any keyframe, a bad rect) sends
`screen.stream.key` (no args, reply `{"ok": true, "streaming": true}`) and
drops deltas until the next keyframe arrives; the reply may arrive before or
after that keyframe. Flow control is the same as JPEG: the phone captures the
next update only after the previous one has been fully written.

### `input.key` (0.2.0)

Request `{"key": "select", "action": "press"}`. `action` is `press` (down+up,
default), `down` or `up`. Key names (case-insensitive): `up down left right
select lsk rsk call end menu clear backspace 0-9 star hash volup voldown focus
camera` (0.7.0 added the side keys; `focus` = camera key half press).
`caps.input.keys` lists the keys the phone physically has (its device
profile); every name above is accepted. Response `{"ok": true, "key": "select", "action": "press",
"scan": 167, "code": 63557}`. Injection is `RWsSession::SimulateRawEvent` with the
scan code (needs SwEvent), so it goes to whichever app is in the foreground.

### `input.text` (0.2.0)

Request `{"text": "hello"}` (max 256 characters) → `{"ok": true, "sent": 5}`.
Each character is sent as a key event with that character code
(`RWsSession::SimulateKeyEvent`), which editors accept directly; it is not
multi-tap.

### `input.touch`, `input.tap`, `input.swipe` (0.7.0)

Touch-screen phones only: `caps.input.touch` is `true` when the phone has a
digitiser (HAL `EPen`) and the process holds SwEvent; `caps.input.touch_detail`
gives the state and reason. Coordinates are screen pixels in the **current**
orientation, the same space as `screen.capture` and the stream frames; the
phone maps them back through the screen rotation (the window server rotates
raw pointer events from digitiser space). Points outside the screen are
refused (`rc=-6`).

- `input.touch` `{"action": "down"|"move"|"up", "x": 10, "y": 20}`: one
  pointer event (`EButton1Down`, `EPointerMove`, `EButton1Up`).
- `input.tap` `{"x": 10, "y": 20}`: down + up.
- `input.swipe` `{"x1", "y1", "x2", "y2", "duration_ms": 300}`: down, a move
  every 20 ms, up; `duration_ms` 0-5000. The same start and end point is a
  long press. The phone answers when the gesture is done.

`info.screen` carries `width`, `height` (current rotation), `rotation`
(0/90/180/270) and `touch`.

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

## Pairing and security (0.6)

Without pairing anyone on the same Wi-Fi could control the phone. From 0.6
every connection must authenticate before any op except `hello`, `auth`,
`pair.begin`, `pair.exchange`, `pair.confirm` and `link.relay`; others get
`ERR "not paired: this PC is not paired with the phone (run 'symdb pair' ...)"`,
and `DATA`/`CHAN`/`ACK` frames are refused or dropped.

**USB is trusted.** `symbiolink_usb.exe` is started with a per-install random
token (128 bit, kept in the app's private folder) on its command line and
sends `REQ {"op":"link.relay","args":{"token":"…"}}` (seq 0, no reply) as
the first frame of each TCP session, before any byte from the PC. A session
whose first frame carries the right token is trusted: no pairing, and
`symdb pair` over USB needs no code. The phone cannot tell a loopback client
from a Wi-Fi one any other way (PyS60's `accept()` reports no usable peer
address). A 0.5.x relay sends no token, so with it USB needs pairing like
Wi-Fi. Bluetooth is not trusted.

**Pairing** (once per PC and phone), SPAKE2 over the RFC 3526 2048-bit MODP
group (generator 2), password `w` = the 6-digit code as an integer (0 over
USB), blinding elements `M`/`N` (squares of hash-derived numbers, constants
in `auth.py` on both sides):

```
REQ pair.begin {"pc_id": "<16 hex>", "name": "laptop"}
RES {"ok": true, "phone_id": "…", "code_required": true, "expires_s": 120, "tries": 3}
        the phone shows the code (canvas + global note); the user types it
REQ pair.exchange {"x": hex(X)}            X = g^x * M^w mod p, x 256-bit random
RES {"ok": true, "y": hex(Y), "confirm": hex16}   Y = g^y * N^w mod p
        Z = (X / M^w)^y on the phone, (Y / N^w)^x on the PC
        K = MD5("symbiolink-pair-1|pc_id|phone_id|w|hex X|hex Y|hex Z")
        confirm = HMAC-MD5(K, "phone-confirm"); the PC checks it
REQ pair.confirm {"confirm": HMAC-MD5(K, "pc-confirm")}
RES {"ok": true, "phone_id": "…"}
        both store key = HMAC-MD5(K, "long-term-key") (16 bytes, hex)
```

Hex numbers are lower case without leading zeros. A wrong code shows up on
the PC as a wrong phone `confirm`; the PC then sends a wrong `pair.confirm`
and may retry `pair.exchange` (3 tries per code). After 3 wrong codes the
pairing stops and `pair.begin` is refused for 30 s. A code expires after
120 s; one pairing at a time. Someone who sniffs the exchange learns nothing
(Diffie-Hellman); an active attacker gets one guess at the code per try.

**Every later connection** (mutual challenge-response):

```
RES hello …"auth": {"state": "required", "challenge": C, "phone_id": P}
REQ auth {"pc_id": I, "nonce": n, "mac": HMAC-MD5(key, "auth1|C|n|I|P")}
RES {"ok": true, "mac": HMAC-MD5(key, "auth2|n|C|P|I")}
```

The PC checks the phone's `mac` too, so a fake phone on the LAN is detected.
Every attempt gets a new challenge; 5 failures close the connection's
chances (`too many failed attempts`). `hello` is then sent again to get the
full reply.

`pair.list` → `{"pcs": [{"pc_id", "name", "self"}]}` and
`pair.forget {"pc_id": …}` / `{"all": true}` → `{"forgotten": n}` need an
authenticated session. On the phone **Options → Paired PCs → Forget all**
does the same. Keys live in `C:\private\e7a3d601\symbiolink_keys.txt`
(phone; `C:\Data\symbiolink\` if the private folder is not writable) and
`~/.config/symbiolink/keys.json` (PC, mode 0600).

**Second connection while a client is authenticated.** It is kept on
probation instead of replacing the working client: only the open ops above
are answered, and the working client is replaced only once the newcomer
authenticates (a reconnecting PC, the USB relay with its token). A probe
that has not authenticated after 20 s is dropped. An unauthenticated client
still replaces an unauthenticated one, as before.

**Limits.** HMAC-MD5 is used because PyS60 1.4.5 has `md5` but no `sha`; HMAC
does not depend on MD5's broken collision resistance. Randomness on the phone
comes from an MD5 pool (seed file kept across runs, clock jitter, free RAM,
arrival times of every received chunk) because Python 2.2 has no
`os.urandom`. Authentication protects the start of a session: frames are not
encrypted or individually MACed, so an attacker who can take over a TCP
connection on the LAN (ARP spoofing) can still read or inject traffic. Pair
over USB if the Wi-Fi is not trusted at all.

## Port forwarding (0.6)

`symdb forward` / `symdb reverse` carry TCP connections inside the existing
SL/1 connection (Wi-Fi, USB or Bluetooth), as `adb forward` / `adb reverse`.
Two frame types (see protocol/slproto.md): `CHAN` (4) carries bytes, seq =
channel id, empty payload = close; `ACK` (5) returns flow-control credit,
payload = ASCII decimal number of bytes written to the local socket.

**Flow control.** Per channel and direction at most `WINDOW` = 65536 bytes may
be sent and not yet acknowledged. The phone acknowledges after each write to
the local socket (every 16 KB or when its queue is empty); the PC after each
write. The phone also stops reading its channel sockets while more than 8
blocks wait for the PC link, so a slow link (Bluetooth, USB under load)
throttles the phone apps instead of filling the phone's memory.

**Channel ids.** 1..0x7fff are chosen by the PC (`chan.open`), 0x8000..0xffff
by the phone (accepted reverse connections).

### `chan.open` (forward)

`{"id": 1, "host": "example.com", "port": 80}`. The phone resolves the host,
connects (callback socket) and then answers `RES {"ok": true, "id": 1,
"target": "example.com:80"}`, or `ERR "connect … failed: …"`. Bytes flow as
`CHAN` frames with seq 1 in both directions from then on.

### `chan.listen` / `chan.unlisten` (reverse)

`{"port": 8080}` (1024-65535) → `RES {"ok": true, "port": 8080,
"max_channels": 4, "window": 65536}`. The phone listens on **127.0.0.1**
only (phone apps can connect, the Wi-Fi cannot). Every accepted connection
is reported as another `RES` on the listen request's seq:
`{"ok": true, "event": "accept", "id": 32768, "port": 8080}`; the PC then
connects to its target and joins the two. When the PC disconnects all
channels close and listening ports stop accepting (the socket stays bound
for the next client, because closing a PyS60 socket stops the phone's
socket server); `chan.listen` on the same port reuses it.

### `chan.close`, `chan.list`

`chan.close {"id": n}` (same as an empty `CHAN`). `chan.list` →
`{"channels": [{"id", "state", "rx", "tx", "target"}], "listening": [8080],
"max_channels": 4, "window": 65536}`.

**Limits.** At most 4 channels and 2 listening ports at a time on the phone:
the PyS60 socket server session has 16 message slots and every channel holds
a pending receive and send. More connections are refused (`chan.open` ERR,
reverse connections closed at once). No half-close: PyS60 sockets only
support `shutdown(2)`, so a channel closes in both directions at once. Only
one client connection exists on the phone, so all tunnels of a session run
in one `symdb forward/reverse` process (`-L` / `-R` combine them); another
symdb command takes the connection over and ends them.

## Bluetooth transport (0.6)

With **Options → Bluetooth → On** (flag file `C:\Data\symbiolink_bt_on.txt`)
the server opens an RFCOMM listener on the first free channel
(`bt_rfcomm_get_available_server_channel`) and advertises it as an SDP
service named `SymbioLink` (`bt_advertise_service`). The channel is in the
Wi-Fi announcement (`"bt": n`) and in `caps.bluetooth`. Same SL/1 bytes and the
same pairing as Wi-Fi. On the PC (Linux/BlueZ, `socket.AF_BLUETOOTH`):
`symdb -s bt:00:1D:FD:8A:AD:44[/CH] …`; without a channel the last one that
worked is used, else channels 1-12 are probed with a `hello`. The phone and
the PC must be paired in the system Bluetooth settings first.

### `clip.get`, `clip.set` (0.6.x)

`clip.get` → `{"ok": true, "text": "…", "length": n}` (plus `"truncated": true`
when the clipboard holds more than 16384 characters; `length` is the full
size). `clip.set {"text": "…"}` (max 16384 characters) → `{"ok": true,
"length": n}`. Plain text through `CClipboard` + `CPlainText`
(`KClipboardUidTypePlainText`), the store S60 editors' Copy/Paste use; `"\n"`
is the paragraph separator (U+2029 on the phone). An empty clipboard reads as
`""`. `caps.clipboard` reports it. In the app it needs `_symbiolink.pyd` with
`clip_get`; the background server has it built in.

### Background server (`symbiolinkd`, 0.6.x)

When the app is closed, `symbiolinkd.exe` answers on the same port (design in
ARCHITECTURE.md). Its `hello` has the same shape plus `"daemon": true`;
`server` is `"symbiolinkd x.y.z"`, `info.server_kind` is `"daemon"` and
`caps.daemon.ops` lists the ops it implements (a subset of the above: no
battery, events, SMS, contacts, camera, audio, py.exec, net.ap, forwarding,
pairing). Other ops answer `ERR "unknown op '…' (the background server
symbiolinkd has the core ops only; 'symdb daemon app' starts the full
SymbioLink app)"`; `pair.begin` / `pair.exchange` / `pair.confirm` start the
app and answer an `ERR` asking to run `symdb pair` again.

`app.py` (no args) → `{"ok": true, "uid": "e7a3d601", "code": 0, "result":
"ok", "reconnect_after": 12, "detail": "…"}`: starts the PyS60 app. As soon
as it runs the daemon drops the connection and the app takes the port;
reconnect after `reconnect_after` seconds. `app.start` of `e7a3d601` replies
the same `reconnect_after`.

## Errors the client can expect

| Error text | Cause |
|---|---|
| `unknown op '…'` | command not implemented by this server version |
| `no upload in progress` | `DATA` frame or `fs.write.end` without `fs.write` |
| `size mismatch: got N want M` | truncated or over-long upload |
| `listen failed: …` | the phone could not bind port 47020 |
| `unknown key '…' (known: …)` | `input.key` name not in the device key table |
| `key injection needs _symbiolink.pyd` | the native module did not load |
| `not paired: …` | the op needs an authenticated connection (0.6) |
| `pairing required: … too old …` | a 0.5 client on a connection that needs pairing |
| `authentication failed: …` | the PC's key does not match the phone's (pair again) |
| `wrong code (n of 3 tries left)` | `pair.confirm` with a wrong code |
| `too many channels (4 at a time on the phone)` | `chan.open` beyond the slot budget |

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

`UsbLibTransport` (0.6, `pip install 'symbiolink[usb]'`, `-s usblib[:BUS-ADDR[:IF]]`)
talks to the same port through libusb instead of a serial driver: it picks
the CDC-ACM interface with protocol 255 (N79: interfaces 3/4 per the 0.3
notes; N82 in PC Suite mode: 12/13) and its data interface, claims both
(detaching `cdc_acm` on Linux), sends `SET_LINE_CODING` and
`SET_CONTROL_LINE_STATE` DTR|RTS, and moves bytes over the bulk endpoints.
Closing drops DTR/RTS, which ends the relay's TCP session like closing the
tty does. Windows needs the WinUSB driver bound to both interfaces (Zadig),
macOS nothing; neither is tested.

Linux needs `src/symbiolink/data/70-symbiolink.rules` (`symdb setup-udev`). It makes `cdc_acm` bind the
vendor-protocol port (so it appears as `/dev/ttyACM1`) and grants the logged-in
user access. Without it no serial port is found.

## Feature ops (0.6, `phone/server/features.py`)

Each has a capability entry in `caps`: `events`, `sms`, `sms_send`,
`contacts`, `calllog`, `camera`, `audio`, `py`, `crashlog` (state `ok`,
`degraded`, `unverified` or `unsupported` with a `detail` reason, e.g. a
missing PyS60 module).

### Events: `events.subscribe`, `events.poll`, `events.unsubscribe`

```
REQ  seq=7 {"op":"events.subscribe"}  -> RES seq=7 {"ok":true,"push":true,"pending":[...],"errors":[]}
                                         DATA seq=7 {"type":"sms","id":..,"from":"+31..","text":"..","time":..,"ts":..}
                                         DATA seq=7 {"type":"missed_call","number":"..","name":"..","time":..,"ts":..}
```

The first `events.subscribe` (or `events.poll`) starts the watchers: new SMS
via `inbox.Inbox().bind` (instant), missed calls by polling
`logs.calls(mode='missed')` every 10 s. Events are pushed as unsolicited
`DATA` frames carrying the subscribe request's seq until the client
disconnects or sends `events.unsubscribe`. The last 50 events are also queued;
`events.poll` (`{"clear": true}` default) returns and clears them, for clients
that cannot take unsolicited frames. A subscribed connection should not be
used for other requests (event frames interleave); open a second one.

### SMS: `sms.list`, `sms.send`

`sms.list {"folder":"inbox|sent|outbox|draft","limit":50}` ->
`{"ok":true,"folder":"inbox","total":N,"messages":[{"id","time","address","text","unread"}]}`,
newest first. `sms.send {"number":"+..","text":"..","confirm":true}` calls
`messaging.sms_send`; without `confirm` it is refused. Restoring SMS is not
possible: PyS60 1.4.5 has no API to create messages in a folder.

### Contacts: `contacts.list`, `contacts.export`, `contacts.import`

`contacts.list` -> `{"contacts":[{"id","name","numbers":[..]}]}`.
`contacts.export` -> RES `{"count","size","mime":"text/vcard"}` then `DATA`
(all contacts as vCards, `export_vcards`). `contacts.import {"path","remove"}`
imports a .vcf already pushed to the phone (default
`C:\Data\symbiolink_import.vcf`); duplicates are not merged.

### Python: `py.exec`

`{"code":"...","reset":false}` -> `{"ok","mode":"eval|exec","out","result","error"}`.
Code that compiles as an expression is evaluated and `result` is its repr;
otherwise it is executed. stdout/stderr are captured into `out`; an exception
gives `ok:false` and the traceback in `error`. The namespace persists for the
server's lifetime (`reset` starts a new one). It runs inside the server: a
blocking call blocks the server.

### Camera: `camera.snap`

`{"size":[640,480],"quality":75,"position":0}` -> RES
`{"mime":"image/jpeg","width","height","size"}` + `DATA`. `size` must be one of
`camera.image_sizes()`; the camera is released afterwards.

### Audio: `audio.record`, `audio.status`, `audio.stop`

`audio.record {"path":"C:\\Data\\symbiolink_rec.wav","seconds":5}` starts
`audio.Sound.record()` and a timer stops it; the format follows the file
extension (.wav, .amr). `audio.status` -> `{"recording":bool,"path","size"}`.
The PC then pulls the file with `fs.read`/`log.read`. There is no live audio
stream: PyS60 1.4.5 records only to a file and cannot read it while recording.

### Crash capture

Not an op. The SIS installs `\resource\symbiolink_crash.py`; a PyS60 app that
runs `import symbiolink_crash; symbiolink_crash.install(u'MyApp')` gets
uncaught exceptions (including those in appuifw callbacks, which go through
`sys.excepthook`) appended to `E:\symbiolink_crash_log.txt` (or
`C:\Data\...`). `symdb logcat` with no path shows it with every other
`*_log.txt`. Not captured: apps that do not import the module, native panics
(KERN-EXEC, USER), and exceptions an app catches itself (use
`symbiolink_crash.guard(func)` / `log_exc()` there).
