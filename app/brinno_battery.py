import json
import os
import struct
import socket
import select
import time
import binascii
import config

OBSERVE = False
OUT = config.ROOT + "received"
PORTS = config.PORTS

CAMERAS = ()
UDP_IP = config.UDP_IP
UDP_PORT = 2669  # Original status.json field; udpPorts lists all bound ports.
HTTP_IP = config.HTTP_IP
HTTP_PORT = config.HTTP_PORT
# Optional single management peer for this launch. Compare only the socket
# address; never trust a forwarding header or accept a subnet/wildcard.
EXTRA_WEB_IP = config.WEB_PEER or None

PERIODIC_TIME33 = False
TIME_MS = 6000
ACK_MS = 20000
IDLE_MS = 60000
REG_COOLDOWN_MS = 30000
PULL_COOLDOWN_MS = 15000
DIAG_MS = 300000
HTTP_DEBUG = False
MAX_HTTP = 4
MAX_HEADER = 8192
HTTP_TIMEOUT_MS = 3500

# The advertised port is big-endian (9a 57 = 39511).
TIME33_HEADER = binascii.unhexlify("02370f34000000009a570000401f0000")
ACK26_INITIAL_FIELDS = binascii.unhexlify("ffffffff6109000062090000640001000001")

try:
    ticks = time.ticks_ms
    elapsed = time.ticks_diff
except AttributeError:
    def ticks():
        return int(time.monotonic() * 1000)

    def elapsed(a, b):
        return a - b


def endpoint(addr):
    if isinstance(addr, tuple):
        return addr[0], addr[1]
    if len(addr) < 8:
        return "", 0
    ip = "%d.%d.%d.%d" % (addr[4], addr[5], addr[6], addr[7])
    return ip, (addr[2] << 8) | addr[3]


def management_client(remote):
    ip, _ = endpoint(remote)
    return bool(ip) and (ip == EXTRA_WEB_IP or ip.split(".")[:3] == HTTP_IP.split(".")[:3])


def http_log(*args):
    if HTTP_DEBUG:
        print("[HTTP]", *args)


def listener(ip, port, kind):
    addr = socket.getaddrinfo(ip, port, socket.AF_INET, kind)[0][-1]
    s = socket.socket(socket.AF_INET, kind)
    try:
        if kind == socket.SOCK_STREAM:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            except (AttributeError, TypeError, OSError):
                pass
        s.bind(addr)
        if kind == socket.SOCK_STREAM:
            s.listen(MAX_HTTP)
        s.setblocking(False)
        return s
    except Exception:
        s.close()
        raise


def matches(key, sock):
    return key is sock or (isinstance(key, int) and key == sock.fileno())


def transient(exc):
    return exc.args and exc.args[0] in (4, 11, 35, 10035)


def word(d, off):
    return struct.unpack("<I", d[off:off + 4])[0]


def p32(v):
    return struct.pack("<I", v & 0xFFFFFFFF)


def build_time33():
    t = time.gmtime()
    stamp = "%04d%02d%02d%02d%02d%02d000" % (t[0], t[1], t[2], t[3], t[4], t[5])
    return TIME33_HEADER + stamp.encode()


class Receiver:
    def __init__(self, ip):
        self.ip = ip
        self.parts = {}
        self.done = []
        self.reports = []
        self.events = self.saved = self.failed = 0
        self.latest = "-"
        self.last = 0
        self.power = "?"
        self.local = 0
        self.flag = self.cursor = self.reported = self.field108 = None
        self.batch = self.batch_bytes = self.total_bytes = 0
        self.seq = self.image = self.flag_seq = None
        self.batch_errors = 0
        self.session_tok = b"\x00" * 8
        self.cam_id = None
        self.srv_seq = 0x8375
        self.srv_ack = 0x24
        self.win_seq = 0x23f5
        self.queue_desc = None
        self.last_pull_key = None
        self.last_eof_slot = None
        self.registered = False
        self.heartbeats = 0
        self.last_cam_id = None

    def next_seq(self, step=0x36):
        self.srv_seq = (self.srv_seq + step) & 0xFFFFFFFF
        return self.srv_seq

    def next_ack(self, step=1):
        self.srv_ack = (self.srv_ack + step) & 0xFFFFFFFF
        return self.srv_ack

    def build_reg30(self):
        # Registration has a different layout from the 30-byte live command.
        s0 = self.next_seq(1)
        a0 = self.next_ack(1)
        return (
            p32(s0)
            + p32(a0)
            + b"\x00\x00\x00\x00\x4c\x66\x00\x00"
            + b"\xff\xff\xff\xff\x61\x09\x00\x00\x62\x09\x00\x00\x64\x00"
        )

    def build_pull42(self):
        if not self.queue_desc or len(self.queue_desc) != 18:
            return None
        s0 = self.next_seq(0x36)
        w0 = self.win_seq
        a0 = self.next_ack(0x11)
        return (
            p32(s0)
            + self.session_tok
            + p32(0x4A)
            + p32(w0)
            + p32(a0)
            + self.queue_desc
        )

    def build_stream36(self):
        # Legacy event fallback when no type-7 descriptor is available.
        s0 = self.next_seq(1)
        w0 = self.win_seq
        a0 = self.next_ack(1)
        return (
            p32(s0)
            + p32(w0)
            + p32(a0)
            + p32(0xA0)
            + p32(0x9F)
            + b"\x0c\x00\xff\xff\x40\x00"
            + (b"\x00" * 10)
        )

    def build_ack26(self, win_id=None, slot_end=None, mode=0xFFFFFFFF, tail=None):
        if win_id is None:
            self.win_seq = (self.win_seq + 1) & 0xFFFFFFFF
            win_id = self.win_seq
        a0 = self.next_ack(1)
        if slot_end is not None:
            desc = (
                p32((slot_end + 0x7FF) & 0xFFFFFFFF)
                + p32(slot_end)
                + (tail if tail is not None else b"\x64\x00\x02\x00\x00\x01")
            )
        elif self.queue_desc and len(self.queue_desc) == 18:
            desc = self.queue_desc[4:18]
        else:
            return p32(win_id) + p32(a0) + ACK26_INITIAL_FIELDS
        return p32(win_id) + p32(a0) + p32(mode) + desc

    def build_commit124(self, slot_end):
        s0 = self.next_seq(0x23)
        return p32(s0) + p32(1) + p32(slot_end) + (b"\x00" * 112)

    def status(self):
        if self.parts:
            state = "Receiving fragments"
        elif self.batch_errors:
            state = "Incomplete or write error"
        elif self.batch and self.batch_bytes == self.reported:
            state = "Complete (byte count matched)"
        elif self.batch:
            state = "JPEG saved / awaiting byte match"
        elif self.flag == 1:
            state = "Possibly pending"
        elif self.reported:
            state = "Camera reported bytes / no local JPEG"
        elif self.events:
            state = "Possible shake / waiting for images"
        else:
            state = "Monitoring"
        return json.dumps(dict(
            ip=self.ip, state=state, flag=self.flag,
            flagSequence=self.flag_seq, candidateId=self.cursor, sequence=self.seq,
            cameraBytes=self.reported, field108=self.field108, heartbeats=self.heartbeats, power=self.power, savedBytes=self.batch_bytes,
            totalBytes=self.total_bytes, images=self.batch, latestId=self.image,
            active=len(self.parts), fragments=sum(len(a[1]) for a in self.parts.values())
        ))

    def expire(self, now):
        for k in list(self.parts):
            if elapsed(now, self.parts[k][0]) > 15000:
                del self.parts[k]
                self.failed += 1
                self.batch_errors += 1

    def _parse_type7(self, t7):
        self.flag_seq = word(t7, 20)
        self.flag = t7[84]
        self.win_seq = (word(t7, 28) + 0x40) & 0xFFFFFFFF
        self.queue_desc = bytes(t7[36:54])
        qkey = (self.flag_seq, self.queue_desc)
        if qkey != self.last_pull_key:
            self.last_pull_key = qkey
            return "Pull"
        return None

    def feed(self, d, now, stamp, port):
        self.local = port
        n = len(d)
        if n == 217:
            b = d[165]
            self.power = "USB" if b == 255 else ("%d%%" % b if b <= 100 else "?")
            tok = d[24:32]
            if tok != b"\x00" * 8:
                self.session_tok = bytes(tok)
            cam_ack = word(d, 4)
            if cam_ack:
                self.srv_ack = cam_ack
            self.heartbeats += 1
            if all(48 <= c <= 57 or 65 <= c <= 90 for c in d[184:196]):
                self.cam_id = bytes(d[184:196])
            return "Register"
        if n == 58:
            self.cursor = word(d, 12)
            cam_ack = word(d, 4)
            if cam_ack:
                self.srv_ack = cam_ack
            self.registered = True
            return "RegAck"
        if n == 38:
            slot_end = (word(d, 16) + 1) & 0xFFFFFFFF
            if slot_end != self.last_eof_slot:
                self.last_eof_slot = slot_end
                return ("EOF", slot_end)
            return
        if n == 89 and word(d, 0) == 7:
            return self._parse_type7(d)
        if n in (148, 237) and word(d, 0) == 5 and (n == 148 or word(d, 148) == 7):
            tag = (word(d, 20), word(d, 4))
            pull_needed = None
            if n == 237:
                pull_needed = self._parse_type7(d[148:])
            if tag not in self.reports:
                self.reports = (self.reports + [tag])[-12:]
                self.seq = tag[0]
                self.reported = word(d, 100)
                self.field108 = word(d, 108)
                if n != 237 and self.flag_seq != tag[0]:
                    self.flag = self.flag_seq = None
                if self.field108:
                    self.batch = self.batch_bytes = self.batch_errors = 0
                    self.events += 1
                    self.last = stamp
                    print("[Possible shake]", self.ip, tag[0], "UDP", port)
                    return "Pull" if pull_needed == "Pull" else "Event"
            return pull_needed
        if not 28 <= n <= 474 or n in (38, 58, 89, 148, 237, 217):
            return
        seq = d[24] + 256 * d[25]
        key = (d[:4], word(d, 20))
        if seq >= 220 or key in self.done:
            return
        chunk = d[26:]
        if seq == 0 and not chunk.startswith(b"\xff\xd8\xff"):
            return
        if key not in self.parts:
            if self.parts:
                oldest = max(self.parts, key=lambda k: elapsed(now, self.parts[k][0]))
                del self.parts[oldest]
                self.failed += 1
                self.batch_errors += 1
            self.parts[key] = [now, {}, None]
        item = self.parts[key]
        item[0] = now
        blocks = item[1]
        blocks[seq] = chunk
        if chunk.endswith(b"\xff\xd9"):
            item[2] = seq
        end = item[2]
        if end is None or len(blocks) < end + 1 or any(i not in blocks for i in range(end + 1)):
            return
        del self.parts[key]
        slot = self.saved % 12
        path = "%s/%s-%02d.jpg" % (OUT, self.ip, slot)
        try:
            if not config.can_store():
                raise OSError(28)
            with open(path + ".part", "wb") as f:
                for i in range(end + 1):
                    if f.write(blocks[i]) != len(blocks[i]):
                        raise OSError(5)
            os.rename(path + ".part", path)
        except OSError as exc:
            self.failed += 1
            self.batch_errors += 1
            print("[Storage error]", exc)
            return "Disk error"
        size = sum(len(blocks[i]) for i in range(end + 1))
        self.total_bytes += size
        self.batch_bytes += size
        self.batch += 1
        self.image = key[1]
        self.saved += 1
        self.latest = path
        self.done = (self.done + [key])[-16:]
        print("[JPEG]", path, "image", key[1], "bytes", size)
        return "JPEG"

    def summary(self):
        return '["%s",%d,%d,%d,%d,"%s","%s",%d]' % (
            self.ip, self.local, self.events,
            self.saved, self.failed, self.latest, self.power, self.last
        )


class Peer:
    def __init__(self, ip):
        self.ip = ip
        self.addr = None
        self.port = 0
        self.seen = None
        self.timed = None
        self.acked = None
        self.last_reg = None
        self.last_pull = None
        self.last_stream_pull = None
        self.last_cam_id = None
        self.count = 0
        self.time_count = 0
        self.ack_count = 0

    def store(self, addr, port, now):
        # NAT may change the source port: update endpoint only.
        # Resetting timed/acked here fired TIME33+ACK26 on every
        # port change (the main standby drain in the baseline).
        self.port = port
        self.addr = addr if isinstance(addr, tuple) else bytes(addr)
        self.seen = now
        self.count += 1

    def expire(self, now):
        if self.addr is not None and elapsed(now, self.seen) >= IDLE_MS:
            self.addr = None
            self.seen = None
            self.timed = self.acked = self.last_reg = None


class Monitor:
    def __init__(self):
        self.receivers = {ip: Receiver(ip) for ip in CAMERAS}
        self.peers = {}
        for ip in CAMERAS:
            for local in PORTS:
                self.peers[ip, local] = Peer(ip)
        self.events = []
        self.rx = self.nt = self.na = self.errors = self.ignored = 0
        self.last_rx = self.last_time = self.last_ack = 0
        self.last_diag = None
        self.size = 0
        self.peer = ""
        self.sample = None

    def record(self, kind, who, size, stamp):
        self.events.insert(0, '[%d,"%s","%s",%d]' % (stamp, kind, who, size))
        if len(self.events) > 8:
            self.events.pop()

    def reply(self, udp, p, payload, label=None):
        name = "%s:%d" % (p.ip, p.port)
        stamp = int(time.time())
        try:
            if udp.sendto(payload, p.addr) != len(payload):
                raise OSError(5)
        except OSError:
            self.errors += 1
            self.record("Error", name, 0, stamp)
            return
        if label == "TIME33" or len(payload) == 33:
            self.nt += 1
            self.last_time = stamp
            p.time_count += 1
            tag = label or "TIME33"
        else:
            self.na += 1
            self.last_ack = stamp
            p.ack_count += 1
            tag = label or ("PULL42" if len(payload) == 42 else "ACK%d" % len(payload))
        self.record(tag, name, len(payload), stamp)

    def on_packet(self, udp, data, addr, now, local):
        ip, port = endpoint(addr)
        p = self.peers.get((ip, local))
        if p is None or not port or not data:
            self.ignored += 1
            return
        p.expire(now)
        p.store(addr, port, now)
        self.peer = "%s:%d" % (ip, port)
        self.rx += 1
        self.last_rx = int(time.time())
        self.size = len(data)
        rcv = self.receivers[ip]
        event = rcv.feed(data, now, self.last_rx, local)
        ev_label = event[0] if isinstance(event, tuple) else event
        if ev_label:
            self.record(ev_label, self.peer, len(data), self.last_rx)
        if self.rx <= 8 or self.sample is None or elapsed(now, self.sample) >= 1000:
            self.record("RX", self.peer, self.size, self.last_rx)
            self.sample = now
        if OBSERVE:
            return
        if ev_label == "Register":
            cam_changed = rcv.cam_id != p.last_cam_id
            if p.last_reg is None or cam_changed:
                # First registration for this peer/camera: full burst.
                self.reply(udp, p, rcv.build_reg30(), "REG30")
                self.reply(udp, p, build_time33(), "TIME33")
                self.reply(udp, p, rcv.build_ack26(), "ACK26")
                p.timed = now
                p.acked = now
                p.last_reg = now
                p.last_cam_id = bytes(rcv.cam_id)
                print("[Reg handshake]", self.peer, "id", rcv.cam_id.decode(),
                      "cam_changed" if cam_changed else "")
            elif elapsed(now, p.last_reg) >= REG_COOLDOWN_MS:
                # Repeat poll after 30 s: heartbeat only (matches the
                # production cloud's ~30 s cadence). Re-registering here
                # only re-triggered the 200+/s flood in the baseline.
                self.reply(udp, p, build_time33(), "TIME33")
                p.timed = now
                p.last_reg = now
            # Otherwise suppress: update state only (feed already did).
            return
        if ev_label == "RegAck":
            if p.acked is None or elapsed(now, p.acked) >= 2000:
                self.reply(udp, p, rcv.build_ack26(), "ACK26")
                p.acked = now
            return
        if ev_label in ("Pull", "Event"):
            if p.last_pull is not None and elapsed(now, p.last_pull) < PULL_COOLDOWN_MS:
                pass  # duplicate/unsolicited pull suppressed (battery)
            elif rcv.queue_desc and len(rcv.queue_desc) == 18:
                pull_pkt = rcv.build_pull42()
                self.reply(udp, p, pull_pkt, "PULL42")
                self.reply(udp, p, rcv.build_ack26(), "ACK26")
                p.acked = now
                p.last_pull = now
                print("[Pull sent]", self.peer, "slot", word(pull_pkt, 24))
            elif p.last_stream_pull is None or elapsed(now, p.last_stream_pull) >= PULL_COOLDOWN_MS:
                self.reply(udp, p, rcv.build_stream36(), "PULL36")
                p.acked = now
                p.last_stream_pull = now
                print("[Stream pull sent]", self.peer)
        elif isinstance(event, tuple) and event[0] == "EOF":
            slot_end = event[1]
            self.reply(udp, p, rcv.build_ack26(slot_end=slot_end, mode=0x21, tail=b"\x64\x00\x02\x00\x00\x01"), "ACK26")
            self.reply(udp, p, rcv.build_commit124(slot_end), "COMMIT124")
            self.reply(udp, p, rcv.build_ack26(slot_end=slot_end, mode=0x21, tail=b"\x64\x00\x02\x00\x00\x02"), "ACK26")
            p.acked = now
        if p.timed is None or elapsed(now, p.timed) >= TIME_MS:
            p.timed = now
            self.reply(udp, p, build_time33(), "TIME33")
        if p.acked is None or elapsed(now, p.acked) >= ACK_MS:
            p.acked = now
            self.reply(udp, p, rcv.build_ack26(), "ACK26")

    def tick(self, sockets, now):
        if self.last_diag is None or elapsed(now, self.last_diag) >= DIAG_MS:
            self.last_diag = now
            print("[BAT] rx=%d time33=%d ack/control=%d errors=%d peer=%s" %
                  (self.rx, self.nt, self.na, self.errors, self.peer))
        for r in self.receivers.values():
            r.expire(now)
        for (ip, local), p in self.peers.items():
            udp = sockets[local]
            p.expire(now)
            if (not OBSERVE and PERIODIC_TIME33 and p.addr is not None and p.timed is not None
                    and elapsed(now, p.timed) >= TIME_MS):
                p.timed = now
                self.reply(udp, p, build_time33(), "TIME33")
        if self.sample is not None and elapsed(now, self.sample) >= 1000:
            self.sample = None

    def snapshot(self):
        peers = []
        for (ip, local), p in self.peers.items():
            if not p.count:
                continue
            peers.append('["%s",%d,%d,%d,%d,%d]' % (
                p.ip + " UDP " + str(local), p.port, p.count, p.time_count, p.ack_count,
                1 if p.addr is not None else 0))
        return ('{"rx":%d,"time33":%d,"ack26":%d,"errors":%d,"ignored":%d,'
                '"peer":"%s","size":%d,"lastRx":%d,"lastTime":%d,"lastAck":%d,'
                '"periodic":%d,"udpPort":%d,"udpPorts":%s,"events":[%s],"peers":[%s],"reports":[%s],"transfers":[%s]}' %
                (self.rx, self.nt, self.na, self.errors, self.ignored,
                 self.peer, self.size, self.last_rx, self.last_time, self.last_ack,
                 int(PERIODIC_TIME33), UDP_PORT, json.dumps(PORTS), ",".join(self.events),
                 ",".join(peers), ",".join(r.summary() for r in self.receivers.values()),
                 ",".join(r.status() for r in self.receivers.values()))).encode()


PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Brinno · Camera traffic</title>
<style>
*{box-sizing:border-box}body{--ink:#162f31;--fade:#4b6564;--rule:#d8e1dc;margin:0;background:#f4f6f1;color:var(--ink);font-family:system-ui,sans-serif;font-size:15px;font-variant-numeric:tabular-nums}
main{width:min(846px,92%);margin:4vh auto}header,.row,footer{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
header{border-bottom:1px solid var(--rule);padding:0 0 18px}strong{font-size:18px;letter-spacing:-.4px}
small,footer,p{font-size:13px;color:var(--fade);line-height:1.5;margin:0}#link{display:flex;align-items:center;gap:7px}
#link:before{content:"";display:inline-block;width:8px;height:8px;background:#9e7440;border-radius:50%}#link.ok:before{background:#00875e}
h1{font-weight:600;letter-spacing:-1.3px;font-size:clamp(27px,4vw,36px);margin:0}.intro{margin:25px 0 18px}
.panel{background:#123c3b;color:#f5fff7;border-radius:16px;padding:23px 26px}
.panel small{color:#c7e1dc}.peer{display:block;font-family:ui-monospace,monospace;letter-spacing:-.6px;font-size:clamp(18px,4vw,29px);margin:5px 0 7px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);margin-top:20px;border-top:1px solid #ffffff32;padding-top:18px;gap:12px}
.stats b{display:block;font-size:28px;font-weight:550;margin:3px 0;color:#beefcf}.stats span{color:#c7e1dc;font-size:12px;display:block}
section{background:white;border:1px solid var(--rule);border-radius:16px;padding:19px 23px 15px;margin-top:18px}
h2{font-size:17px;font-weight:600;margin:0}table{width:100%;border-collapse:collapse;text-align:left;font-size:14px;white-space:nowrap;margin:10px 0}
th,td{padding:10px 0;border-bottom:1px solid #e4ebe6}tr:last-child td{border-bottom:none}
th{font-size:12px;font-weight:500;color:var(--fade)}td:first-child,td:nth-child(3){font-family:ui-monospace,monospace}td:last-child,th:last-child{text-align:right}
td:nth-child(2){font-weight:600;color:#126954}td.empty{white-space:normal;font-family:inherit;text-align:left;color:var(--fade)}
footer{margin-top:13px}.modes{border-top:1px solid #ffffff32;margin-top:18px;padding-top:13px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}.modes b{font-size:13px;color:#c7e1dc;font-weight:500}#mode{font-size:13px}#cameras{margin-top:12px}#cameras>div{padding:9px 0;border-top:1px solid var(--rule);display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap}#cameras span{font-family:ui-monospace,monospace;font-size:14px}#cameras small{font-size:13px}#warning{color:#8b4416;margin:10px 0}
@media(max-width:570px){main{margin-top:20px}.panel,section{padding:16px}.stats{gap:6px}.stats span{font-size:11px}.stats b{font-size:24px}td,th{font-size:12px}td:nth-child(3),th:nth-child(3){display:none}header{padding-bottom:12px}.intro{margin:18px 0 14px}}
#reports article{padding:14px 0;border-top:1px solid var(--rule);overflow-wrap:anywhere}
#reports strong{color:#12665b}#reports p{margin:6px 0;font-size:14px;line-height:1.5}
</style>
<main><a href="/">Camera overview</a>
<header><strong>Brinno <small> / MicroPython</small></strong><small id="link" role="status">Connecting…</small></header>
<div class="row intro"><h1>Camera traffic</h1><small id="bind">Waiting for listener</small></div>
<section><h2>Shake reports &amp; image transfers</h2><div id="reports"></div>
<small>These counters describe unsolicited JPEGs. There are 12 rotating files per source IP. See the overview for SD and knock photos.</small></section>
<p id="warning" hidden></p>
<div class="panel">
<small>Latest camera address</small><span class="peer" id="peer">Waiting for traffic</span>
<small id="detail">No packets recorded</small>
<div class="stats">
<div><small>Received</small><b id="rx">0</b><span id="rxAt">No packets</span></div>
<div><small>TIME33 sent</small><b id="time33">0</b><span id="timeAt">No sends</span></div>
<div><small>Control / ACK sent</small><b id="ack26">0</b><span id="ackAt">No sends</span></div>
</div><div class="modes"><b>TIME33</b><span id="mode">…</span></div></div>
<section><div class="row"><h2>Cameras</h2><small>Active for 60 seconds after contact</small></div><div id="cameras"></div></section>
<section><div class="row"><h2>Recent activity</h2><small>Local time · latest first</small></div>
<table><thead><tr><th>Time</th><th>Event</th><th>Peer</th><th>Bytes</th></tr></thead><tbody id="events"></tbody></table>
<p>All camera packets count. During bursts the log samples incoming packets once a second. Sends confirm local transmission only.</p></section>
<footer><span id="errors">UDP errors 0</span><span id="poll">Refreshes every 2 seconds</span></footer>
</main>
<script>
const el=id=>document.getElementById(id);
const clock=t=>new Date(t*1000).toLocaleTimeString('en-GB',{hour12:false});
function render(s){
 el('bind').textContent=(s.udpPorts.length?'UDP '+s.udpPorts.join(', '):'Preview · UDP off')+' · MicroPython';
 const box=el('reports');box.replaceChildren();
 const fmt=n=>n==null?'—':n.toLocaleString('en-GB');
 for(const r of s.reports){
  const t=s.transfers.find(v=>v.ip===r[0]);
  const card=document.createElement('article');box.append(card);
  function line(tag,txt){const node=document.createElement(tag);node.textContent=txt;card.append(node)}
  line('strong',r[0]+' · '+t.state);
  if(!r[1]){line('p','Waiting for camera traffic');continue}
  line('p',r[6]+' · UDP '+r[1]+' · Possible shakes '+r[2]+' · Last '+(r[7]?clock(r[7]):'—'));
  line('p','Camera report '+fmt(t.sequence)+' · Flag '+fmt(t.flag)+' · Possible image pointer '+fmt(t.candidateId));
  line('p','Camera '+fmt(t.cameraBytes)+' B · Saved '+fmt(t.savedBytes)+' B in '+t.images+' JPEGs · Buffered fragments '+t.fragments);
  line('p','Since start: '+r[3]+' JPEGs · '+fmt(t.totalBytes)+' B · Incomplete/errors '+r[4]);
  if(r[3])line('small','Last saved #'+fmt(t.latestId)+' · '+r[5]);
 }
 el('peer').textContent=s.peer||'Waiting for traffic';
 el('detail').textContent=s.lastRx?'Last packet · '+s.size+' bytes':'No packets recorded';
 for(const k of ['rx','time33','ack26']) el(k).textContent=(s[k]||0).toLocaleString('en-GB');
 for(const [id,key] of [['rxAt','lastRx'],['timeAt','lastTime'],['ackAt','lastAck']])
  el(id).textContent=s[key]?'Last '+clock(s[key]):id==='rxAt'?'No packets':'No sends';
 el('errors').textContent='UDP errors '+(s.errors||0)+' · Ignored '+(s.ignored||0);
 el('mode').textContent=s.periodic?'Every 6 s while active · live UTC timestamp':'On incoming traffic · live UTC timestamp';
 const devices=el('cameras');devices.replaceChildren();
 for(const [ip,port,rx,tx,ack,active] of s.peers){
  const group=document.createElement('div'),nickname=document.createElement('span'),counts=document.createElement('small');
  nickname.textContent=ip+(port?':'+port:'');
  counts.textContent=(active?'Recent traffic':rx?'Quiet':'Waiting')+' · RX '+rx+' · TIME33 '+tx+' · ACK '+ack;
  group.append(nickname,counts);devices.append(group);
 }
 const log=el('events');log.replaceChildren();
 for(const [t,evt,peer,n] of s.events){
  const row=log.insertRow();
  for(const data of [clock(t),evt,peer||'—',n||'—'])row.insertCell().textContent=data;
 }
 if(!s.events.length){
  const c=log.insertRow().insertCell();c.textContent='Waiting for the first event.';c.className='empty';c.colSpan=4;
 }
 const quiet=Boolean(s.events.length && Date.now()/1000-s.events[0][0]>90);
 el('warning').hidden=!quiet;
 el('warning').textContent=quiet?'No camera events in the last 90 seconds.':'';
}
async function poll(){
 const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),4000);
 try{
  const r=await fetch('status.json',{cache:'no-store',signal:ctl.signal});
  if(!r.ok)throw Error();
  render(await r.json());
  el('link').textContent='Dashboard connected';el('link').className='ok';
  el('poll').textContent='Page refreshed '+clock(Date.now()/1000);
 }catch(e){
  el('link').textContent='Status unavailable';el('link').className='';
  el('warning').hidden=false;el('warning').textContent='Check the network and MicroPython process. Any visible values are from the last update.';
 }finally{clearTimeout(timer);setTimeout(poll,2000)}
}
poll();
</script>
</html>""".encode()


def response(code, mime, body):
    header = ("HTTP/1.0 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
              "Cache-Control: no-store\r\nConnection: close\r\n"
              "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
              "Referrer-Policy: no-referrer\r\n\r\n" %
              (code, mime, len(body))).encode()
    return (header, body)


INDEX = response("200 OK", "text/html; charset=utf-8", PAGE)
BAD = response("400 Bad Request", "text/plain", b"Bad request. Check the HTTP address and port.\n")
MISSING = response("404 Not Found", "text/plain", b"Not found\n")
DENIED = response("403 Forbidden", "text/plain",
                  b"Access denied. Use the management LAN. Check the client IP in the router log.\n")
TIMEOUT = response("408 Request Timeout", "text/plain", b"Request timeout\n")
TOO_BIG = response("431 Request Header Fields Too Large", "text/plain", b"Header too large\n")
FAILURE = response("500 Internal Server Error", "text/plain", b"Dashboard error. See the router console.\n")
HEALTH = response("200 OK", "text/plain", b"Brinno dashboard OK\n")


def route(header, state):
    lines = header.split(b"\n")
    first = lines[0].strip().split()
    if len(first) != 3 or first[0] != b"GET":
        return BAD
    host = None
    for line in lines[1:]:
        if line[:5].decode().lower() == "host:":
            if host is not None:
                return BAD
            host = line[5:].decode().strip()
    if host not in (HTTP_IP, "%s:%d" % (HTTP_IP, HTTP_PORT)):
        return BAD
    path = first[1].split(b"?")[0]
    if path == b"/":
        return INDEX
    if path == b"/health":
        return HEALTH
    if path == b"/status.json":
        return response("200 OK", "application/json", state.snapshot())
    return MISSING


class WebClient:
    def __init__(self, sock, remote):
        self.sock = sock
        self.start = ticks()
        self.request = b""
        self.parts = None
        self.part = 0
        self.pos = 0
        try:
            self.ip, port = endpoint(remote)
            self.allowed = management_client(remote)
        except (ValueError, TypeError, AttributeError, IndexError):
            self.ip = ""
            self.allowed = False
        if not self.allowed:
            print("[HTTP] 403 blocked client", self.ip or "(unknown address)")
        http_log(self.ip, "connected")

    def respond(self, poller, parts):
        self.request = b""
        self.parts = parts
        self.start = ticks()
        http_log(self.ip, parts[0][:12].decode())
        poller.register(self.sock, select.POLLOUT)
        return self.write()

    def write(self):
        for _ in range(2):
            buf = self.parts[self.part]
            sent = self.sock.send(buf[self.pos:self.pos + 1024])
            if sent is None:
                return True
            if sent <= 0:
                return False
            self.pos += sent
            if self.pos == len(buf):
                self.part += 1
                self.pos = 0
                if self.part == len(self.parts):
                    return False
        return True

    def step(self, poller, state):
        if self.parts is not None:
            return self.write()
        data = self.sock.recv(1024)
        if data is None:
            return True
        if not data:
            http_log(self.ip, "client closed before request")
            return False
        if not self.request and data[0] == 22:
            http_log(self.ip, "TLS on HTTP port, use http://")
            return self.respond(poller, BAD)
        self.request += data
        end = self.request.find(b"\r\n\r\n")
        if end < 0:
            end = self.request.find(b"\n\n")
        if len(self.request) > MAX_HEADER:
            return self.respond(poller, TOO_BIG if self.allowed else DENIED)
        if end < 0:
            return True
        if not self.allowed:
            return self.respond(poller, DENIED)
        try:
            reply = route(self.request[:end], state)
        except (ValueError, IndexError, UnicodeError) as exc:
            http_log(self.ip, "bad HTTP header", type(exc).__name__)
            reply = BAD
        except Exception as exc:
            print("[HTTP] handler error", self.ip, exc)
            reply = FAILURE
        return self.respond(poller, reply)


def remove_client(poller, clients, client):
    if hasattr(client, "cleanup"):
        client.cleanup()
    clients.remove(client)
    try:
        poller.unregister(client.sock)
    except (OSError, KeyError):
        pass
    client.sock.close()


def run():
    state = Monitor()
    poller = select.poll()
    sockets = {}
    try:
        os.mkdir(OUT)
    except OSError:
        os.stat(OUT)
    web = None
    clients = []
    try:
        web = listener(HTTP_IP, HTTP_PORT, socket.SOCK_STREAM)
        for local in PORTS:
            sockets[local] = listener(UDP_IP, local, socket.SOCK_DGRAM)
            poller.register(sockets[local], select.POLLIN)
        poller.register(web, select.POLLIN)
        print("Brinno UDP", UDP_IP, PORTS, "Observe only", OBSERVE)
        print("Dashboard http://%s:%d/" % (HTTP_IP, HTTP_PORT))
        print("Transfer monitor v2. Health check http://%s:%d/health" % (HTTP_IP, HTTP_PORT))
        print("Dashboard: management /24; additional client:", EXTRA_WEB_IP or "none")
        print("Plain HTTP, no login.")
        print("Camera addresses:", CAMERAS)
        print("Periodic TIME33:", PERIODIC_TIME33)
        failed = (getattr(select, "POLLHUP", 16) | getattr(select, "POLLERR", 8)
                  | getattr(select, "POLLNVAL", 32))
        accepting = True
        if hasattr(state, "start_bot"):
            state.start_bot()
        while True:
            ready = poller.poll(200)
            for ev in ready:
                key, flags = ev[0], ev[1]
                udp = None
                for local in PORTS:
                    if matches(key, sockets[local]):
                        udp = sockets[local]
                        break
                if udp is not None:
                    try:
                        # A directory or frame arrives in bursts. Drain up to
                        # eight datagrams per HTTP write without starving HTTP.
                        for _ in range(8):
                            packet = udp.recvfrom(1024)
                            if not packet:
                                break
                            data, addr = packet
                            state.on_packet(udp, data, addr, ticks(), local)
                    except OSError as exc:
                        if not transient(exc):
                            state.errors += 1
                elif matches(key, web):
                    if flags & failed:
                        raise OSError("HTTP listener failed: flags=%s fd=%s" % (flags, web.fileno()))
                    try:
                        conn, remote = web.accept()
                    except OSError as exc:
                        if transient(exc):
                            continue
                        raise
                    try:
                        conn.setblocking(False)
                        client = WebClient(conn, remote)
                        poller.register(conn, select.POLLIN)
                        clients.append(client)
                    except Exception as exc:
                        print("[HTTP] accept error", exc)
                        conn.close()
                        continue
                    if len(clients) >= MAX_HTTP:
                        poller.unregister(web)
                        accepting = False
                else:
                    for c in clients:
                        if matches(key, c.sock):
                            try:
                                if flags & (select.POLLIN | select.POLLOUT):
                                    keep = c.step(poller, state)
                                else:
                                    http_log(c.ip, "socket closed, flags", flags)
                                    keep = False
                            except OSError as exc:
                                keep = transient(exc)
                                if not keep:
                                    http_log(c.ip, "socket error", exc)
                            except Exception as exc:
                                print("[HTTP] request error", c.ip, exc)
                                keep = False
                            if not keep:
                                remove_client(poller, clients, c)
                            break
            now = ticks()
            state.tick(sockets, now)
            if getattr(state, "bot", None):
                state.bot.tick(state, now)
            for i in range(len(clients) - 1, -1, -1):
                c = clients[i]
                if getattr(c, "expired", False) or elapsed(now, c.start) >= HTTP_TIMEOUT_MS:
                    http_log(c.ip, "timeout, buffered bytes", len(c.request))
                    if c.parts is None and c.request:
                        try:
                            if c.respond(poller, TIMEOUT):
                                continue
                        except OSError as exc:
                            if transient(exc):
                                continue
                    remove_client(poller, clients, c)
            if not accepting and len(clients) < MAX_HTTP:
                poller.register(web, select.POLLIN)
                accepting = True
    finally:
        if getattr(state, "bot", None):
            state.bot.close()
        if hasattr(state, "finish"):
            state.finish()
        for client in clients:
            client.sock.close()
        if web is not None:
            web.close()
        for udp in sockets.values():
            udp.close()


if __name__ == "__main__":
    print("Use sh run.sh check, preview or serve.")
