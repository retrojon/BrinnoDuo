# Brinno camera UDP protocol

Field notes for implementing or diagnosing a local relay. These names come
from packet lengths and observed behavior. There is no vendor specification
here. **Observed** describes traffic; **server** describes choices made by
this implementation. Where the meaning of a field is uncertain, keep its
bytes intact. For installation, see the [OpenWrt guide](SETUP.md).

## DNS and startup

The camera asks its own resolver for IPv4 addresses. Give the four service
names the reachable address of the UDP listener. Supply the test name
separately. See the [five DNS records](openwrt/camera.hosts.example).

| Name | Answer used in the working setup | Seen in the measured boot |
| --- | --- | --- |
| `phv.dnstest.rumbledev.com` | `12.133.84.152` | Yes, twice |
| `8485.csp.my.brinno.com` | `UDP_IP` | Yes |
| `8485.cs.my.brinno.com` | `UDP_IP` | Yes |
| `000.wss.my.brinno.com` | `UDP_IP` | No |
| `phv-wss000.brinno.com` | `UDP_IP` | No |

**Observed:** the camera gave an internet warning when the DNS test returned
a private router address. A local reply matching the public A record above
worked. The successful boot and knock trace reported 169 packets and zero
kernel drops. Relative to the first test answer:

| Approx. elapsed | Traffic |
| ---: | --- |
| 0, 110 ms | Two test DNS answers |
| 196, 206 ms | CSP and CS answers, respectively |
| 211 ms | Camera → server: 49 bytes to UDP 2660 |
| 216 ms | Server → camera: 33 bytes advertising UDP 39511 |

That trace showed no camera traffic to the test IP, no external IPv4
destination and no IPv6 traffic. It supports a DNS-answer check. Whether
the firmware compares the exact address, rejects private answers or applies
another rule is unknown. A full cold start with the WAN disconnected remains
untested. Other firmware may query a different set of names.

### State machine

```mermaid
flowchart TD
    DNS[Camera resolves service names] -->|Discovery49| Reply[Reply TIME33 on discovery socket]
    Reply -->|Advertised port| Poll[Matching Status217]
    DNS -->|Known session port| Poll
    Poll --> Init[Send REG30, TIME33, ACK26]
    Init --> Idle[Standby]
    Idle -->|Repeat Status217| Idle
    Idle -->|Possible knock| Wait[Queue optional alert, settle, wait for poll]
    Wait --> List[LIST160]
    List -->|No new frame| Idle
    List -->|New path, next poll| Save[JPEG42, validate and archive]
    Save -->|Another selected frame, next poll| Save
    Save -->|Finished| Idle
    Idle -->|Manual job, next poll| SD[LIST160 or JPEG42]
    SD --> Idle
    Idle -->|Viewer, next poll| Live[LIVE30 and JPEG frames]
    Live -->|Disconnect or limit| Stop[STOP8]
    Stop --> Idle
```

“Poll” means an incoming 217-byte camera datagram. The web UI reads local
state. The server never runs a timer to scan the SD card.

**Endpoint rule:** bind UDP 2049, 2404, 2660, 2669 and 39511 on `UDP_IP`.
Send replies through the socket that received the datagram, to its actual
source IP **and port**. The source port may change between polls. Pin an
active media transfer to the selected endpoint and local port.

In follow mode, a valid Discovery49 or a Status217 with the configured ID
can replace the current peer within the configured private `/24`. Network,
broadcast and the configured local addresses are excluded. An address
change discards peer state and cancels in-flight transfers without sending
STOP8 to the old lease. Ordinary telemetry cannot select a new IP. IDs are
plain text and many fragments carry no ID; isolate the camera network and
avoid combining multiple cameras behind one translated source.

## How to read a packet

All sizes exclude IP and UDP headers. Offsets start at zero. `u32@16` means
four bytes at offset 16, **little-endian**. Ranges below are inclusive.
The advertised port in TIME33 is **big-endian**. Hex byte strings are in
wire order. No universal magic prefix, application length field or
application checksum/CRC was identified. Use direction, session, length,
the transaction word and the payload shape together.

### Command table

`T` is the first little-endian word; `T & 31` selects the low five bits.
These values recur in **captured media exchanges**. They do not classify
every packet: data echoes a transaction and several registration and
fallback builders use independent counters.

| Name | Direction | Bytes | `T & 31` | Recognizable fields |
| --- | --- | ---: | ---: | --- |
| Discovery49 | camera → server | 49 | 1 | `8485` at 8, ASCII ID at 16 |
| TIME33 | server → camera | 33 | 2 | port at 8, timestamp at 16 |
| Status217 | camera → server | 217 | often 2 | initial value or echoed time ID, power at 165, ID at 184 |
| REG30 | server → camera | 30 | varies | registration template, `4c 66 00 00` at 12 |
| ACK26 | server → camera | 26 | 3 in media | window, clock, mode, two slots, tail |
| Window58 | camera → server | 58 | echoes window | cursor at 16, ASCII ID at 25 in captures |
| Report5 / Report7 | camera → server | 148 / 89 | full word 5 / 7 | also seen together as 237 bytes |
| LIST160 | server → camera | 160 | 24 | root path at 5; ACK26 at 134 |
| JPEG42 | server → camera | 42 | 25 | date, packed time, mask; ACK26 at 16 |
| LIVE30 | server → camera | 30 | 21 | ACK26 starts at 4 |
| Data | camera → server | 27–474 | echoes request | fragment index at 24; body at 26 |
| Marker38 | camera → server | 38 | echoes request | index `0xffff`; byte count at 26 |
| COMMIT124 | server → camera | 124 | 6 in captures | `1`, slot, then 112 zeros |
| STOP8 / echo | both | 8 | 4 | stop ID, zero in request, second word varies in echo |

## Discovery, registration and standby

**Discovery49** on UDP 2660: `(u32@0 & 31) == 1`; `u32@4` varies.
The service number `u32@8` is `8485` (`25 21 00 00`). Bytes 12–15 varied
between two captures from the same camera. Their meaning is unknown, so
the server skips these four bytes when matching discovery. Bytes 16–27
must match the configured camera MAC as 12 uppercase ASCII hexadecimal
digits without colons. Bytes 28–48 must all be zero. The source address
rules above still apply before the server selects a peer or replies.

**TIME33:** the 16-byte header used here is:

```text
02 37 0f 34   00 00 00 00   9a 57   00 00   40 1f 00 00
ID            reserved      port    field   8000 (LE)
```

The server appends 17 ASCII digits at offset 16: `YYYYMMDDHHMMSSmmm`
from the router's UTC clock, with `mmm = 000`. The unit or purpose of
`8000` is unconfirmed. `9a 57` means 39511. **The reply's source port can
differ from the advertised port.** In two earlier captures the discovery
destination was 39506; the responses advertised 40784 and 40859. In each
case the next Status217 went to the advertised port and echoed the TIME33
ID. This build handles discovery on 2660 only.

**Status217** registers the camera and recurs while idle:

| Offset | Type | Observation or use |
| ---: | --- | --- |
| 0 | u32 | Often `2` or a TIME33 ID |
| 4 | u32 | Camera counter; a nonzero value seeds the server reply clock |
| 8 | u32 | `8485` in the captures, shared across devices |
| 24–31 | 8 bytes | Retained when nonzero for the legacy event pull; semantics uncertain |
| 165 | u8 | `0..100` battery percentage, `255` USB power, otherwise unknown |
| 167–183 | ASCII | 17 timestamp digits; no time-zone conversion inferred |
| 184–195 | ASCII | Camera ID, checked before registration |
| 196–216 | bytes | Zero padding in the samples |

**Server registration sequence:** on the first accepted poll for a peer
and local port, send REG30, TIME33 and ACK26 in order. REG30 is two u32
counters followed by these 22 bytes:

```text
00 00 00 00  4c 66 00 00  ff ff ff ff  61 09 00 00  62 09 00 00  64 00
```

The server initializes the registration sequence to `0x8375` and increments
before sending. The first ACK26 uses independent counters and, without a
queued descriptor, mode `0xffffffff`, fields `0x961`, `0x962`, then
`64 00 01 00 00 01`. These initial values differ from a media window.

- Repeat polls update state. Send TIME33 on the next poll after 30 seconds;
  avoid replaying the full registration on every poll.
- A 58-byte registration response can trigger ACK26 at most once per two
  seconds. A source-port change preserves these timers. A peer idle for
  60 seconds loses its active endpoint and registration timing.
- The generic receiver may also respond to incoming event or data traffic
  with TIME33 after 6 seconds or ACK26 after 20 seconds. These are elapsed
  time checks on received traffic. Periodic transmission is disabled.

## Media windows and payloads

### ACK26

| Offset | Type | Meaning in a media transfer |
| ---: | --- | --- |
| 0 | u32 | Window ID `W` |
| 4 | u32 | Reply clock/counter |
| 8 | u32 | Mode, normally `0xffffffff` here; other values occur |
| 12 | u32 | Upper slot `S + 2047` |
| 16 | u32 | Next slot `S` |
| 20–25 | bytes | Six-byte tail |

The initial embedded `W` is `T+11` for LIST160, `T+10` for JPEG42 and
`T+14` for LIVE30. Subsequent server media windows advance by 64. The
server chooses new media transaction IDs above prior control and stop IDs,
preserving the low five bits. A Window58 can echo `W` at 0, the prior
clock at 8 and the camera's cursor at 16. For an SD job the first such
echo may correct a stale cursor once before any data arrives. This matters
after restarts and live sessions. Acknowledging every echo can create a loop.

### Data and Marker38

Parse a media header as `<6IH` (26 bytes):

| Offset | Type | Use |
| ---: | --- | --- |
| 0 | u32 | Request transaction `T` |
| 4, 8 | u32 each | Sender values often resembling current and previous counters |
| 12 | u32 | Packet counter; gaps and repeats occur |
| 16 | u32 | Stream slot `P` |
| 20 | u32 | Frame or stream number `F` |
| 24 | u16 | Zero-based fragment index `i`, or `0xffff` for a marker |
| 26 onward | bytes | Data, or three u32 words for a marker |

Group data by endpoint, `T` and `F`. For ordinary fragments, `P - i`
is constant. Each full body is 448 bytes; the final body can be shorter.
Write at `448 * i`, ignoring exact duplicates. A final fragment can share
the length of a status or control packet. Check the active transaction
before interpreting length alone.

Marker38 contains `u32@26 = N` **bytes**, followed by `u32@30` and
`u32@34`. Let `K = ceil(N / 448)`. Look for indexes `0..K-1`.

| Transfer | Marker position | Body slot for index `i` | Last two words |
| --- | --- | --- | --- |
| Live JPEG | Before the frame, slot `M` | `M + 1 + i` | Zero in the samples |
| SD listing | After the data, slot `M` | `M - K + i` | Zero in the samples |
| SD JPEG | After the data, slot `M` | `M - K + i` | Decimal date and packed time plus suffix index |

SD trailers often repeat three times and can arrive before all fragments
have been received. Use the count and indexes to decide completeness.
In one live example `N = 5696`, so the marker precedes 12 full fragments
and one 320-byte fragment. Never concatenate different frame numbers.

### LIST160: read the SD index

```text
0..3      T
4         01
5..133    2f (ASCII slash) + 128 zero bytes
134..159  ACK26, W = T + 11, tail 64 00 0a 0a 0a 0a
```

Only the root request has been tested. The reply is a stream of NUL-terminated
ASCII tokens. A directory token applies until the next directory. For example:

```text
20250102/\0  090305A\0  090305H\0  20250103/\0  121314B\0
```

Spaces above separate tokens for readability. A token can span datagrams.
Keep the partial token across reads. The server stores selectable names as
`YYYYMMDD/HHMMSSx` plus a newline (17 bytes), with `x` in `A..H`.

### JPEG42: select a frame

```text
0..3    T
4..7    decimal integer YYYYMMDD
8..11   decimal integer HHMMSS shifted left 5
12..15  burst selection mask
16..41  ACK26, W = T + 10, tail 64 00 05 05 05 0f
```

`A=0` through `H=7`. For `20250102/090305H`, use date `20250102`,
time `90305 << 5` and mask `1 << 7` (`0x80`). The trailer's last word
is `(90305 << 5) + 7`. Use the decimal `HHMMSS` digits directly.
Observed masks include `0xff` for all eight and `0x4a`
for B, D and G. The dashboard requests one frame at a time. Modes and
six-byte tails vary across captures; examples above are this server's.

**Server integrity checks:** SD reads use one disk scratch file, a 1,024-byte
bitmap (8,192 fragments, 3.5 MiB) and at most 2,048 distinct dates. Advance
the window on initial progress, every eight contiguous fragments and on
the trailer; completion consumes the trailer slot too. Reject conflicting
fragments, inconsistent streams, missing data, size or identity mismatches
and bad JPEG boundaries. Validate before renaming the index or photo.
Incomplete transfers time out after 90 seconds. No JPEG decoding is needed.

## Knock reports and automatic retrieval

Report5 is 148 bytes with `u32@0 = 5`. Report7 is 89 bytes with
`u32@0 = 7`. A 237-byte packet can contain both in that order. All offsets
in the following table are relative to the start of each report.

| Record | Fields used |
| --- | --- |
| 5 | `(u32@20, u32@4)` identifies a report. The receiver remembers 12 pairs. `u32@100` can report transferred bytes. Nonzero `u32@108` is a possible event. |
| 7 | `u32@20` sequence, `u32@28` window-related value, ACK-like structures at 32 and 58, flag byte at 84. The meaning of the flag is uncertain. |

**Evidence:** two knock captures each contained a `0x4a` request and three
reconstructable JPEGs, with suffix indexes 1, 3 and 6. Their respective
byte totals of 86,912 and 88,768 matched later values at offset 100. Each
initial report had a nonzero value at 108. The trigger is a heuristic;
other stimuli and firmware variants may produce the same signal.

**Server policy:**

1. Deduplicate reports. With Telegram enabled, queue a text alert on the
   first possible event while no directory read is pending for a knock.
   Further reports during the settling period reset the timer. Wait at
   least four seconds after the last distinct event.
2. On an eligible Status217, request the directory. Space automatic directory
   requests by at least 15 seconds. Close events can share one read.
3. Walk the previous index in order while streaming the new index. Keep
   at most eight distinct added paths for the greatest added timestamp.
   This finds an inserted `090305` burst even if `100000` already exists
   after a clock correction. An unchanged index queues no photos.
4. If old names disappeared or moved, require a strictly increased maximum
   path. Keep only frames from the newest timestamp whose paths exceed the
   old maximum. A reused path, simultaneous deletion and clock rollback,
   or a card swap can defeat this approach. Without a baseline, an existing
   burst may be selected.
5. Sort the candidate paths by suffix. Take all if there are at most three;
   otherwise take positions 1, 3 and 5 when present. A complete A–H set
   yields A, C and E. Each frame uses its own JPEG42 on a subsequent poll.
   Validate each JPEG, save it in the archive, queue the optional Telegram
   photo and update the replaceable latest copy. The overview tracks save order
   and reconstructs it from file modification times on restart. The gallery
   retains camera-time ordering. A failed fetch can be retried from the SD tab.

### Separate event receiver

The older event path can also receive unsolicited JPEGs. Its internals are
less certain. The server rate-limits descriptor pulls and fallback pulls
to 15 seconds each. Its `PULL42` builder uses a counter, eight bytes retained
from Status217, `0x4a`, two counters and 18 bytes from Report7 offsets 36–53.
Without a descriptor it can send a 36-byte fallback. These are implementation
details; use the dated **JPEG42** layout above for deliberate SD retrieval.

For a separate end marker, the event receiver can send ACK26, COMMIT124
and another ACK26. COMMIT124 contains three u32 words (ID, `1`, slot)
followed by 112 zeros. Captured relays also sent these during media traffic;
the local SD and live readers use window ACKs. The diagnostic `received/`
ring is independent of automatic SD archiving.

## Live view and STOP8

On the next poll after a viewer connects, send LIVE30 (`T` then ACK26
with `W = T + 14` and tail `64 00 01 00 00 01`) and TIME33. The opening
command may repeat at roughly 210 ms intervals, up to nine attempts total.
The server closes a started session after 15 seconds without a first frame.

For each live marker, reset the fragment map and ACK the first data slot.
Advance the window every 16 fragments and on completion. Validate slot,
frame number, length and JPEG boundaries (`ff d8` … `ff d9`). Drop an
incomplete frame when the next marker arrives. Two fixed 96 KiB buffers
let a slow HTTP writer finish its current image; frames that cannot be
delivered in time or exceed the buffer are skipped.

One viewer may hold a session for at most 60 seconds. On disconnect or
expiry, send two little-endian words: `[last_window_id + 33, 0]`. The
camera can echo the stop ID with a different second word. A matching
echo is useful confirmation. An arbitrary eight-byte packet alone is
insufficient evidence of a stop. Live traffic can include reports that
look like events, so automatic event processing is suppressed on that link.

## Local HTTP interface

The browser speaks HTTP to the router, never the camera UDP protocol.
Use the configured numeric `Host`. The client restriction is the management
`/24` plus one optional exact source. Sensitive routes check browser origin
and fetch-site headers when present. There is no login or TLS.

| Request | Result |
| --- | --- |
| `GET /` | Dashboard; `/#knocks` and `/#sd` are browser views |
| `GET /health` | HTTP process health only |
| `GET /traffic`, `GET /status.json` | Diagnostics and packet counters |
| `GET /api/state` | Power, last contact, storage, heap, Telegram status, viewer, active job and up to four previous results |
| `GET /api/index`, `GET /api/knocks` | Streamed local index with cached IDs, or archive IDs |
| `GET /images/YYYYMMDD-HHMMSSx.jpg` | Previously saved image |
| `POST /api/refresh` | Queue LIST160 |
| `POST /api/fetch/YYYYMMDD-HHMMSSx` | Fetch an indexed frame or reuse a saved copy |
| `GET /live`, `GET /live.mjpg` | Standalone viewer, or `multipart/x-mixed-replace; boundary=brinno` |

Both POSTs are bodyless and require `X-Brinno-Action: 1`. Match the returned
`202` job ID to `/api/state`. A cached fetch can already be `done`; otherwise
expect `waiting`, `reading`, then `done` or `failed`. A 30-second wait for
dispatch can end in `timeout`. Busy operations return `409`, an extra live
viewer `503`, and storage limits `507`. Preview disables camera operations.

## Reproducing the checks

`sh run.sh test` uses only synthetic packets. The private capture replay
also recovered a 121,600-byte index in 272 fragments (15,015 photos over
148 dates), selected B and H, and verified 43 complete live JPEGs byte for
byte in each of three sessions. A 44th incomplete frame was discarded.
Tests covered duplicate data, misordered fragments, bad trailer rollback,
abrupt HTTP disconnects and STOP8.

For your own trace, Wireshark's `udp.length` includes the eight-byte UDP
header. Useful starting filters are `udp.port == 2660 && udp.length == 57`
for discovery, `udp.length == 41` for TIME33, and `udp.length == 225` for
status candidates. Confirm the offsets above; unrelated traffic can have
the same lengths. Captures can contain camera IDs and complete photos.
Keep them private.
