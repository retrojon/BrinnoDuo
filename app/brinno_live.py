"""Single-viewer MJPEG and bounded HTTP downloads for MicroPython Unix."""
import gc
import struct
import time
import brinno_battery as b
import brinno_files as sd
import config
from dashboard import Dashboard, Download

TAIL = b"\x64\x00\x01\x00\x00\x01"
DISCOVERY_SERVICE = b.p32(8485)  # Bytes 12-15 vary even for the same camera.
LIMIT = config.SESSION_SECONDS * 1000
HEADER = (b"HTTP/1.0 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=brinno\r\n"
          b"Cache-Control: no-store\r\nCross-Origin-Resource-Policy: same-origin\r\n"
          b"Connection: close\r\n\r\n")
PAGE = b"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Brinno live view</title><style>
body{background:#102d2c;color:#eefbf7;font:16px system-ui;margin:5vh auto;width:min(94%,740px)}
img{display:block;width:100%;aspect-ratio:4/3;object-fit:contain;background:#081c1b;border-radius:12px}
button,a{display:inline-block;padding:12px 18px;color:#9cffe0;font:inherit}
button{background:#18504b;border:0;border-radius:10px;cursor:pointer}
</style><h2>Brinno live view</h2><img id="cam" alt="Waiting for camera">
<p id="status"></p><button onclick="start()">Start</button>
<button onclick="stop()">Stop</button><a href="/">Dashboard</a>
<script>
let timer,im=document.querySelector('#cam'),msg=document.querySelector('#status');
function stop(){clearInterval(timer);im.removeAttribute('src');msg.textContent='Stopped';}
function start(){stop();let end=Date.now()+60000;
im.src='/live.mjpg?t='+Date.now();msg.textContent='Connecting to camera...';
timer=setInterval(()=>{let n=Math.ceil((end-Date.now())/1000);
if(n<=0)stop();else msg.textContent='Auto-stop in '+n+' seconds';},1000);}
im.onerror=()=>{if(im.hasAttribute('src')){stop();msg.textContent='Stream closed. Press Start to reconnect.'}};
window.addEventListener('pagehide',stop);start()</script>"""
original_route = b.route
original_remove = b.remove_client
STREAM = object()


def route(header, state):
    post = header.startswith(b"POST ")
    # WebClient applies the existing management subnet check. Reuse the
    # original Host and request-line checks for the two bodyless POSTs.
    result = original_route(b"GET " + header[5:] if post else header, state)
    if result is b.BAD:
        return result
    path = header.split(b"\n", 1)[0].split()[1].split(b"?")[0]
    if post or path.startswith(b"/api/") or path.startswith(b"/images/") or path.startswith(b"/live"):
        fields = [line.strip().lower() for line in header.split(b"\n")[1:]]
        origin = ("http://%s:%s" % (b.HTTP_IP, b.HTTP_PORT)).encode()
        for field in fields:
            key, _, value = field.partition(b":")
            if key == b"origin" and value.strip() != origin:
                return b.DENIED
            if key == b"sec-fetch-site" and value.strip() not in (b"same-origin", b"none"):
                return b.DENIED
        if post and b"x-brinno-action: 1" not in fields:
            return b.DENIED
    if post or path == b"/" or result is b.MISSING:
        if not post and path == b"/traffic":
            return b.INDEX
        if not post and path == b"/live":
            return b.response("200 OK", "text/html; charset=utf-8", PAGE)
        if not post and path == b"/live.mjpg":
            if b.OBSERVE:
                return b.DENIED
            if state.dashboard.busy or state.sd_pending:
                return b.response("409 Conflict", "text/plain", b"SD transfer active\n")
            return STREAM
        return state.dashboard.route(path, post, state, LIMIT)
    return result


class Viewer(b.WebClient):
    live = None
    download = None

    def cleanup(self):
        if self.download:
            self.download.close()
            self.download = None

    def step(self, poller, state):
        self.state = state
        if self.live and self.parts is None:
            return False
        return super().step(poller, state)

    def respond(self, poller, parts):
        if isinstance(parts, Download):
            self.download = parts.blocks
            return super().respond(poller, (parts.header,))
        if parts is not STREAM:
            return super().respond(poller, parts)
        if self.state.viewers:
            return super().respond(poller, b.response("503 Busy", "text/plain", b"Viewer limit\n"))
        self.live = self.state
        self.poller = poller
        self.last = None
        self.live.viewers.append(self)
        return super().respond(poller, (HEADER,))

    def write(self):
        keep = super().write()
        if self.download and self.part == len(self.parts):
            try:
                block = next(self.download)
            except StopIteration:
                self.download = None
                return False
            self.start = b.ticks()
            self.parts = (block,)
            self.part = self.pos = 0
            return True
        if keep or not self.live or self.part < len(self.parts):
            return keep
        self.parts = None
        self.poller.register(self.sock, b.select.POLLIN)
        return True

    def update(self, now, frame):
        if self.parts is None:
            self.start = now
            if frame and frame is not self.last:
                self.last = frame
                self.parts = (("--brinno\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                               % len(frame)).encode(), frame, b"\r\n")
                self.part = self.pos = 0
                self.poller.register(self.sock, b.select.POLLOUT)


def remove(poller, clients, client):
    if client.live:
        client.live.viewers.remove(client)
    original_remove(poller, clients, client)


class Live(sd.FileMonitor):
    def __init__(self):
        super().__init__()
        self.viewers = []
        self.since = self.link = self.frame = self.tag = None
        # Alternate two permanent buffers. Never overwrite a JPEG that is
        # still being written to a slow HTTP socket.
        self.packet_id = None
        self.buffers = [] if b.OBSERVE else [bytearray(config.FRAME_BYTES) for _ in range(2)]
        self.back = 0
        self.seen = bytearray((config.FRAME_BYTES + 447) // 448)
        self.empty = bytes(len(self.seen))
        self.frames = 0
        self.dashboard = Dashboard()
        self.bot = None
        self.bot_status = ""

    def start_bot(self):
        import settings
        if not b.OBSERVE and getattr(settings, "TG_ENABLED", False) is True:
            try:
                import bot
                self.bot = bot.Bot(settings)
                print("[TG] enabled")
            except Exception as exc:
                self.bot_status = "Setup error"
                print("[TG] setup failed:", type(exc).__name__, "check settings and queue")

    @property
    def sd_pending(self):
        return bool(self.job or self.pending_photo or self.knock is not None)

    def send(self, packet, label):
        udp, p, addr = self.link
        if p.addr == addr:
            self.reply(udp, p, packet, label)

    def ack(self, slot):
        self.win += 64
        self.send(self.rcv.build_ack26(self.win, slot, mode=0xffffffff, tail=TAIL), "LIVE_ACK")

    def begin(self, udp, p, now):
        self.link = (udp, p, p.addr)
        self.rcv = self.receivers[p.ip]
        self.tag = self.next_transfer_id(now, 21)
        self.win = self.tag + 14
        self.command = b.p32(self.tag) + self.rcv.build_ack26(self.win, self.slot, tail=TAIL)
        self.attempts = 1
        self.first = self.retry = now
        self.frames = 0
        self.packet_id = None
        self.send(self.command, "LIVE30")
        self.send(b.build_time33(), "TIME33")
        print("[LIVE] start", self.tag, self.slot)

    def finish(self):
        if self.link:
            self.stop_id = self.win + 33
            self.last_control = self.stop_id
            self.send(struct.pack("<II", self.stop_id, 0), "STOP8")
            print("[LIVE] stop", self.stop_id, "frames", self.frames)
        self.link = self.frame = self.since = None
        self.packet_id = None
        gc.collect()

    def tick(self, sockets, now):
        super().tick(sockets, now)
        self.dashboard.tick(self, now)
        if not self.viewers:
            if self.since is not None:
                self.finish()
            return
        if self.since is None:
            self.since = now
        if b.elapsed(now, self.since) >= LIMIT or (
                self.link and not self.frames and b.elapsed(now, self.first) > 15000):
            for v in self.viewers:
                v.expired = True
            return
        if (self.link and not self.frames and self.attempts < 9
                and b.elapsed(now, self.retry) >= 210):
            self.attempts += 1
            self.retry = now
            self.send(self.command, "LIVE30")
        for v in self.viewers:
            v.update(now, self.frame)

    def receive(self, data):
        pos, num, idx = struct.unpack_from("<IIH", data, 16)
        if idx == 65535 and len(data) == 38:
            size = b.word(data, 26)
            self.packet_id = None
            if not 5 <= size <= config.FRAME_BYTES:
                self.slot = pos + 1
                self.ack(self.slot)
                return
            self.packet_id = num
            self.frame_size = size
            self.start_slot = pos + 1
            self.seen[:] = self.empty
            self.received = 0
            self.slot = pos+1
            self.ack(self.slot)
            return
        if num != self.packet_id or not 26 < len(data) <= 474:
            return
        size, start = self.frame_size, self.start_slot
        if pos != start+idx or len(data)-26 != min(448, size-448*idx):
            return
        buf = self.buffers[self.back]
        if not self.seen[idx]:
            offset = 448 * idx
            buf[offset:offset + len(data)-26] = data[26:]
            self.seen[idx] = 1
            self.received += len(data) - 26
        self.slot = max(pos+1, self.slot)
        if self.received == size:
            self.packet_id = None
            if (buf[0] == 255 and buf[1] == 216 and buf[size-2] == 255
                    and buf[size-1] == 217 and self.viewers
                    and self.viewers[0].parts is None):
                self.frame = memoryview(buf)[:size]
                self.back ^= 1
                self.frames += 1
                if self.frames == 1:
                    print("[LIVE] frames", self.frames, "bytes", size)
            self.ack(start+(size+447)//448)
        elif idx % 16 == 15:
            self.ack(pos+1)

    def follow(self, ip):
        if self.job:
            self.cancel()
        if self.link:
            self.link[1].addr = None  # Never send STOP8 to the old lease.
            self.finish()
        self.source = None
        self.windows = []
        self.receivers = {ip: b.Receiver(ip)}
        self.peers = {(ip, port): b.Peer(ip) for port in b.PORTS}
        b.CAMERAS = (ip,)
        print("[CAMERA]", sd.CAM, ip)

    def on_packet(self, udp, data, addr, now, local):
        ip, port = b.endpoint(addr)
        if not ip or not port or len(data) < 4:
            self.ignored += 1
            return
        # Discovery precedes registration. TIME33 advertises UDP 39511.
        hello = len(data) == 49 and data[0] & 31 == 1
        if hello and (b.OBSERVE or local != 2660 or data[8:12] != DISCOVERY_SERVICE
                      or data[16:] != sd.CAM + bytes(21)):
            # An unrelated discovery can share an already registered NAT IP.
            self.ignored += 1
            return
        if (len(data) == 58 and data[25:37] != sd.CAM
                and all(c in b"0123456789ABCDEF" for c in data[25:37])):
            self.ignored += 1
            return
        p = self.peers.get((ip, local))
        if not p:
            reg = len(data) == 217 and data[184:196] == sd.CAM
            if not (config.FOLLOW and not b.OBSERVE and (hello or reg)
                    and ip.startswith(config.FOLLOW) and local in b.PORTS
                    and ip not in (b.HTTP_IP, b.UDP_IP)
                    and 0 < int(ip.split(".")[3]) < 255):
                self.ignored += 1
                return
            self.follow(ip)
            p = self.peers[ip, local]
        if hello:
            p.store(addr, port, now)
            self.rx += 1
            self.last_rx = int(time.time())
            self.peer = "%s:%d" % (ip, port)
            self.size = 49
            self.record("Discovery49", self.peer, 49, self.last_rx)
            self.reply(udp, p, b.build_time33(), "TIME33")
            return
        if len(data) == 217 and data[184:196] != sd.CAM:
            # A short final media fragment may also be exactly 217 bytes.
            tag = b.word(data, 0)
            if tag != self.tag and (not self.job or tag != self.job.tag):
                self.ignored += 1
                return
        if self.receivers[ip].cam_id != sd.CAM and len(data) != 217:
            self.ignored += 1
            return
        tag = b.word(data, 0)
        if self.tag and len(data) == 8 and tag == getattr(self, "stop_id", None):
            print("[LIVE] stop echoed", tag)
            return
        if self.tag and tag == self.tag and len(data) >= 26:
            if self.link and self.link[0] == udp and self.link[2] == addr:
                p.store(addr, port, now)
                self.rx += 1
                self.last_rx = int(time.time())
                self.receive(data)
            return
        if self.tag and len(data) == 89 and tag == 7 and any(
                self.tag < b.word(data, off) <= self.win for off in (28,32,58)):
            return
        if self.link and len(data) == 217:
            return
        if self.link and self.link[0] == udp and self.link[2] == addr:
            if len(data) == 58 and self.tag < tag <= self.win:
                p.store(addr, port, now)
                if tag == self.tag+14:
                    self.slot = b.word(data,16)
                    self.ack(self.slot)
                return
            if len(data) in (89,148,237) and tag in (5,7):
                return
        super().on_packet(udp, data, addr, now, local)
        if (not self.link and not self.sd_pending and len(data) == 217
                and data[184:196] == sd.CAM and p.addr == addr):
            if self.viewers:
                self.begin(udp, p, now)
            else:
                self.dashboard.dispatch(self, udp, p, now, local)


def run():
    b.Monitor, b.WebClient = Live, Viewer
    b.route, b.remove_client = route, remove
    b.run()
