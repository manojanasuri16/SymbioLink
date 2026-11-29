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
{"ok": true, "proto": 1, "server": "symbiolink 0.3.5",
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
 "native": {"loaded": true, "error": null}, "profile": "n79"}
```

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
