# Commands (SB/1 control plane)

The byte layout lives in [../protocol/symproto.md](../protocol/symproto.md).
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
{"ok": true, "proto": 1, "server": "symbianbridge 0.1.0",
 "device": {...}, "caps": {...}}
```

`device` is the same object `info` returns; `caps` is the same object `caps`
returns. Sent by `symadb connect` and by every `Device.connect()`.

### `caps`

```json
{"caps": {"screen": {"state": "ok", "detail": "CWsScreenDevice via symbridge.pyd"},
          "input":  {"state": "blocked", "detail": "needs SwEvent: native helper, Phase 3"},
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
`symbridge.pyd` did the capture, `pys60` when the fallback was used.

## Errors the client can expect

| Error text | Cause |
|---|---|
| `unknown op '…'` | command not implemented by this server version |
| `no upload in progress` | `DATA` frame or `fs.write.end` without `fs.write` |
| `size mismatch: got N want M` | truncated or over-long upload |
| `listen failed: …` | the phone could not bind port 47020 |
| `needs SwEvent: native helper, Phase 3` | capability is blocked, by design |

## Versioning

`proto` is `1`. A breaking change to framing or to a command's meaning bumps it;
the server rejects frames with another version instead of guessing. Adding new
ops is not a version bump - clients discover them with `caps` and fall back to
an error message.
