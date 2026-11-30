# SL/1 wire format

Transport-agnostic byte stream protocol between `symdb`/`symcast` (PC) and
the phone's server. It carries no transport assumptions: anything that moves
bytes can carry it. Command semantics are in [../docs/PROTOCOL.md](../docs/PROTOCOL.md).

## Frame

16-byte header, all integers big-endian:

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 2 | magic | ASCII `SL` |
| 2 | 1 | version | `1` |
| 3 | 1 | type | see below |
| 4 | 4 | sequence | sender's counter, echoed in responses |
| 8 | 4 | payload size | 0 … 65536 |
| 12 | 4 | CRC32 | of the payload (IEEE 802.3 polynomial, same as zlib.crc32) |
| 16 | n | payload | JSON (UTF-8) or raw bytes |

Frames are not self-describing beyond this: the client knows from the command
whether a `DATA` payload follows a response.

## Types

| Value | Name | Payload |
|---|---|---|
| 0 | `REQ` | JSON `{"op": "...", "args": {...}}` |
| 1 | `RES` | JSON result object |
| 2 | `DATA` | raw bytes belonging to the command with that sequence |
| 3 | `ERR` | JSON `{"error": "..."}` |
| 4 | `CHAN` | 0.6 port forwarding: seq = channel id, payload = raw bytes of that channel; empty payload = close |
| 5 | `ACK` | 0.6 port forwarding: seq = channel id, payload = ASCII decimal count of bytes written to the local socket (flow-control credit) |

A server before 0.6 answers `CHAN`/`ACK` with `ERR "unexpected frame type"`;
clients check `caps.forward` first. Neither type is accepted before the
connection is authenticated (docs/PROTOCOL.md, *Pairing and security*).

## Rules

- **Bounded payloads.** Larger than 65,536 bytes is a protocol error, so a
  corrupted length field cannot make either side allocate unbounded memory.
- **CRC is checked before parsing.** A mismatch closes the connection; there is
  no retransmission in Phase 1, the client reconnects.
- **Any framing.** TCP may split or coalesce frames arbitrarily: both
  implementations buffer and return complete frames only.
- **Magic mismatch is fatal.** The first two bytes must be `SL`; a version other
  than 1 is refused rather than parsed.

## Discovery (not part of SL/1)

The phone broadcasts a plain UTF-8 JSON datagram to `255.255.255.255:47021`
every ~5 s:

```json
{"magic": "symbiolink", "proto": 1, "port": 47020,
 "name": "symbiolink", "model": "Nokia N79",
 "id": "3f2a9c0d11e4b7a8", "auth": 1, "bt": 3}
```

`id` (0.6) is the phone id (`symdb -s <id>`, also in `hello.auth.phone_id`),
`auth` says the server requires pairing, `bt` is the RFCOMM channel when the
Bluetooth transport is on. None of them is secret.

The PC takes the phone's address from the datagram source. This direction is
forced by PyS60: `accept()` cannot report a peer address, so the phone cannot
learn who connected and the PC must not wait to be told.

## Examples

A `hello` exchange, bytes on the wire:

```
REQ  [53 4c 01 00 | 00 00 00 01 | 00 00 00 1a | crc32…] {"op":"hello","args":{"client":"symdb","proto":1}}
RES  [53 4c 01 01 | 00 00 00 01 | 00 00 00 d2 | crc32…] {"ok":true,"proto":1,"server":"…","device":{…},"caps":{…}}
```

`53 4c` is `SL`, `01` is the version, `00`/`01` are `REQ`/`RES`, the next four
bytes are the sequence, then the payload size and CRC.

Reproduce one by hand:

```sh
python3 - <<'PY'
import sys; sys.path.insert(0, "pc")
from symbiolink import proto
raw = proto.pack_json(proto.TYPE_REQ, 1, {"op": "hello", "args": {"client": "manual"}})
print(raw.hex())
PY
```
