"""OpenWrt SD reads. Write one transfer to disk, hold only a bitmap in RAM."""
import os
import time
import struct
import brinno_battery as base
import config

CAM = config.CAM
ROOT = config.ROOT
DEST = ROOT + "sd-" + CAM.decode() + ".txt"
PHOTO = ROOT + "latest-" + CAM.decode() + ".jpg"
ARCHIVE = ROOT + "knocks/"
CACHE = ROOT + "sd-cache/"
RAW = ROOT + "transfer.part"
TAIL = b"\x64\x00\x0a\x0a\x0a\x0a"


def selectable(path):
    return (len(path) == 16 and path[8] == "/" and path[:8].isdigit()
            and path[9:15].isdigit() and "A" <= path[15] <= "H")


def index_records():
    # MicroPython Unix may read one byte per syscall when iterating lines.
    # Our normalized index is fixed-width, including the newline.
    try:
        # Some Unix MicroPython builds close fd 0 on GC after failed open().
        # On first boot that fd can subsequently belong to the HTTP listener.
        os.stat(DEST)
        f = open(DEST, "rb")
    except OSError:
        return
    with f:
        while True:
            block = f.read(17 * 64)
            if not block:
                return
            for start in range(0, len(block)-16, 17):
                name = block[start:start+16].decode()
                if block[start+16] == 10 and selectable(name):
                    yield name


def indexed(path):
    """Match entire fixed-length records. Reads are bounded even for a large SD."""
    if not selectable(path):
        return False
    try:
        os.stat(DEST)
        with open(DEST, "rb") as f:
            marker = path.encode() + b"\n"
            while True:
                block = f.read(17 * 128)
                if not block:
                    return False
                if marker in block:
                    return True
    except OSError:
        return False


def request(tag, clock, slot):
    # FILES: 4-byte transaction, mode 1, 129-byte path field, ACK26.
    return (base.p32(tag) + b"\x01/" + bytes(128)
            + struct.pack("<5I", tag + 11, clock, 0xffffffff,
                          slot + 2047, slot) + TAIL)


def photo_request(tag, clock, slot, path):
    date, name = path.split("/")
    index = ord(name[6]) - 65
    if not 0 <= index < 8:
        raise ValueError("unsupported burst index")
    stamp = int(name[:6]) << 5
    packet = struct.pack("<9I", tag, int(date), stamp, 1 << index,
                         tag + 10, clock, 0xffffffff, slot + 2047, slot)
    return packet + b"\x64\x00\x05\x05\x05\x0f", (int(date), stamp + index)


def tokens(src):
    carry = b""
    while True:
        block = src.read(1024)
        if not block:
            if carry:
                raise ValueError("unterminated SD name")
            return
        items = (carry + block).split(b"\0")
        carry = items.pop()
        if len(carry) > 9:
            raise ValueError("long SD name")
        for item in items:
            if item:
                yield item.decode()


def paths(src):
    folder = ""
    for name in tokens(src):
        if len(name) == 9 and name.endswith("/") and name[:8].isdigit():
            folder = name
        elif (folder and len(name) == 7 and name[:6].isdigit()
              and "A" <= name[6] <= "Z"):
            yield folder + name
        else:
            raise ValueError("unexpected SD name")


def previous_records(compare):
    if compare:
        yield from index_records()
    yield None


def store_index(compare=False, burst=None):
    # A clock correction can insert a burst before the highest timestamp.
    # Match the existing records in order, retaining only one old name.
    old = previous_records(compare)
    before = next(old)
    added = ""
    newest = ""
    count = 0
    days = set()
    with open(RAW, "rb") as src, open(DEST + ".part", "w") as out:
        buf = []
        for name in paths(src):
            if selectable(name):
                days.add(name[:8])
                if len(days) > 2048:
                    raise ValueError("too many SD dates")
                newest = max(newest, name)
                if compare:
                    if name == before:
                        before = next(old)
                    else:
                        if burst is not None and name[:15] >= added[:15]:
                            if name[:15] > added[:15]:
                                del burst[:]
                            if name not in burst:
                                burst.append(name)  # at most eight suffixes
                        added = max(added, name)
                buf.append(name + "\n")
                count += 1
                if len(buf) == 64:
                    if out.write("".join(buf)) != 17 * len(buf):
                        raise OSError(28)
                    buf = []
        if buf and out.write("".join(buf)) != 17 * len(buf):
            raise OSError(28)
    # Reordering invalidates the insertion comparison, not the burst itself.
    # The caller will only accept frames strictly above its previous maximum.
    if before is not None:
        added = None
    os.rename(DEST + ".part", DEST)
    os.remove(RAW)
    return newest, count, len(days), added


def discard(path):
    try:
        os.remove(path)
    except OSError:
        pass


class Listing:
    def __init__(self, tag):
        self.tag = tag
        self.bits = bytearray(1024)
        self.parts = 0
        self.size = 0
        self.short = None
        self.fp = open(RAW, "w+b")
        self.next = 0
        self.key = self.end = None
        self.photo = None
        self.identity = None
        self.saved = False

    def close(self):
        if self.fp:
            self.fp.close()
            self.fp = None

    def has(self, i):
        return i < 8192 and self.bits[i >> 3] & (1 << (i & 7))

    def add(self, data):
        tag, _, _, _, slot, stream, idx = struct.unpack("<6IH", data[:26])
        if tag != self.tag:
            raise ValueError("wrong request")
        if idx == 65535:
            if len(data) != 38:
                raise ValueError("invalid trailer")
            self.identity = struct.unpack("<II", data[30:38])
            count = (base.word(data, 26) + 447) // 448
            end = (count, base.word(data, 26))
            if count > 8192 or (self.end and end != self.end):
                raise ValueError("invalid SD size")
            self.end = end
            idx = count
        else:
            body = data[26:]
            if idx >= 8192 or not 0 < len(body) <= 448:
                raise ValueError("invalid fragment")
            self.fp.seek(idx * 448)
            if self.has(idx):
                if ((len(body) < 448) != (idx == self.short)
                        or self.fp.read(448) != body):
                    raise ValueError("conflicting duplicate")
            else:
                if len(body) < 448:
                    if self.short is not None:
                        raise ValueError("multiple short fragments")
                    self.short = idx
                if self.fp.write(body) != len(body):
                    raise OSError(28)
                self.size += len(body)
                self.bits[idx >> 3] |= 1 << (idx & 7)
                self.parts += 1
                while self.has(self.next):
                    self.next += 1
        key = (stream, slot - idx)
        if self.key and key != self.key:
            raise ValueError("inconsistent stream")
        self.key = key
        if self.end and self.next == self.end[0]:
            if (self.size != self.end[1] or self.parts != self.next or
                    (self.short is not None and self.short != self.next - 1)):
                raise ValueError("SD size mismatch")
            if self.photo:
                if self.identity != self.photo or self.size < 5:
                    raise ValueError("wrong snap")
                self.fp.seek(0)
                if self.fp.read(3) != b"\xff\xd8\xff":
                    raise ValueError("invalid JPEG start")
                self.fp.seek(self.size - 2)
                if self.fp.read(2) != b"\xff\xd9":
                    raise ValueError("invalid JPEG end")
            self.close()
            return True
        return False


class FileMonitor(base.Monitor):
    def __init__(self):
        super().__init__()
        self.job = None
        self.slot = 1
        self.last_control = 0
        self.source = None
        self.windows = []
        self.previous_tag = None
        self.knock = None
        self.pending_photo = []
        self.last_auto = None
        self.newest = ""
        self.photos = 0
        self.days = 0
        self.index_version = 0
        days = set()
        for name in index_records():
            days.add(name[:8])
            if len(days) > 2048:
                raise ValueError("too many SD dates")
            self.newest = max(self.newest, name)
            self.photos += 1
        self.days = len(days)

    def cancel(self):
        job = self.job
        self.job = None
        if job:
            job.close()
        discard(RAW)
        discard(DEST + ".part")
        discard(PHOTO + ".part")

    def complete(self, j):
        if j.photo:
            if j.auto:
                name = j.path.replace("/", "-")
                dest = ARCHIVE + name + ".jpg"
                try:
                    os.stat(dest)
                    exists = True
                except OSError:
                    exists = False
                os.rename(RAW, dest)
                self.dashboard.saved_knock(name, exists)
                if getattr(self, "bot", None):
                    try:
                        self.bot.enqueue(self, name)
                    except Exception:
                        print("[TG] notification unavailable; archive saved")
                self.record("Knock JPEG", self.peer, j.size, self.last_rx)
                with open(dest, "rb") as src, open(PHOTO + ".part", "wb") as out:
                    while True:
                        block = src.read(4096)
                        if not block:
                            break
                        if out.write(block) != len(block):
                            raise OSError(28)
                os.rename(PHOTO + ".part", PHOTO)
            else:
                os.rename(RAW, j.dest)
            print("[SD] saved JPEG", j.path, j.size)
        else:
            burst = []
            newest, self.photos, self.days, added = store_index(j.auto, burst)
            self.index_version += 1
            if j.auto:
                if added is None:
                    added = newest if newest > self.newest else ""
                    burst = [n for n in burst if n > self.newest and n[:15] == newest[:15]]
                    print("[AUTO] index order changed; newer frames:", len(burst))
                if added:
                    burst.sort()
                    # Sample early, middle and later shots. Never invent a path.
                    if len(burst) > 3:
                        burst = [burst[i] for i in range(0, min(len(burst), 5), 2)]
                    self.pending_photo = burst or [added]
                    print("[AUTO] selected", self.pending_photo)
            self.newest = newest
            print("[SD] saved index", self.photos, self.days)
        j.saved = True
        self.job = None

    def tick(self, sockets, now):
        super().tick(sockets, now)
        if self.job and base.elapsed(now, self.started) > 90000:
            print("[SD] timeout, contiguous fragments:", self.job.next)
            self.cancel()

    def on_packet(self, udp, data, addr, now, local):
        ip, port = base.endpoint(addr)
        p = self.peers.get((ip, local))
        j = self.job
        if (ip, port, local) == self.source and len(data) >= 26:
            tag = base.word(data, 0)
            # Duplicate trailers and ACK echoes can arrive after the file
            # is saved. Type 7 embeds two window records, including our IDs.
            if (tag == self.previous_tag or (not j and tag == self.last_tag)
                    or (len(data) == 89 and tag == 7
                        and any(base.word(data, off) in self.windows for off in (28, 32, 58)))):
                self.rx += 1
                self.last_rx = int(time.time())
                self.record("SD report", self.peer, len(data), self.last_rx)
                return
            if len(data) == 58 and tag in self.windows:
                self.rx += 1
                self.last_rx = int(time.time())
                cursor = base.word(data, 16)
                # The camera keeps its stream position across host restarts
                # and can advance a few slots after STOP8. Correct our first
                # estimate once, without turning every echo into another ACK.
                if (j and not j.parts and tag == self.initial_window and tag == self.windows[-1]
                        and cursor != self.slot and cursor <= 0xffffffff - 2047):
                    self.slot = cursor
                    self.windows.append(tag + 64)
                    self.last_control = tag + 64
                    p.store(addr, port, now)
                    ack = self.receivers[ip].build_ack26(tag + 64, cursor, tail=TAIL)
                    self.reply(udp, p, ack, "SD_WINDOW")
                    print("[SD] resynced window", cursor)
                return
            if j and tag == j.tag:
                self.rx += 1
                self.last_rx = int(time.time())
                p.store(addr, port, now)
                try:
                    done = j.add(data)
                    if done or j.next >= self.sent + 8 or j.end or not self.sent:
                        self.sent = j.next
                        self.slot = j.key[1] + j.next + int(done)
                        win = self.windows[-1] + 64
                        self.windows = self.windows[-31:] + [win]
                        self.last_control = win
                        ack = self.receivers[ip].build_ack26(win, self.slot, tail=TAIL)
                        self.reply(udp, p, ack, "SD_ACK")
                    if done:
                        self.complete(j)
                except (ValueError, OSError, MemoryError) as exc:
                    print("[SD] failed", exc)
                    self.cancel()
                return
        receiver = self.receivers.get(ip)
        before = receiver.events if receiver else None
        super().on_packet(udp, data, addr, now, local)
        if (p and not base.OBSERVE and receiver and receiver.cam_id == CAM
                and receiver.events != before):
            if self.knock is None and getattr(self, "bot", None):
                try:
                    self.bot.alert(receiver)
                except Exception:
                    print("[TG] early alert unavailable")
            self.knock = now
            print("[AUTO] knock report", receiver.seq, "waiting for burst")
        if not p or base.OBSERVE or len(data) != 217 or data[184:196] != CAM or j:
            return
        if self.pending_photo:
            if config.MAX_KNOCKS and self.dashboard.knocks >= config.MAX_KNOCKS:
                self.pending_photo = []
                return
            path = self.pending_photo.pop(0)
            self.start_sd(udp, p, now, local, path, auto=True)
        elif (self.knock is not None and base.elapsed(now, self.knock) >= 4000
              and (self.last_auto is None or base.elapsed(now, self.last_auto) >= 15000)):
            self.knock = None
            self.last_auto = now
            if config.MAX_KNOCKS and self.dashboard.knocks >= config.MAX_KNOCKS:
                print("[AUTO] gallery limit reached")
                return
            self.start_sd(udp, p, now, local, auto=True)

    def next_transfer_id(self, now, kind):
        # Streaming can advance the window IDs faster than the monotonic
        # clock. Keep command IDs increasing across live and SD operations.
        return max(now & 0x0fffffe0, (self.last_control & ~31) + 32) | kind

    def start_sd(self, udp, p, now, local, path=None, dest=PHOTO, auto=False):
        """Start one read on the socket and peer of a validated camera poll."""
        photo = path is not None
        tag = self.next_transfer_id(now, 25 if photo else 24)
        if not config.can_store():
            print("[SD] disk reserve reached")
            return
        try:
            self.job = Listing(tag)
        except (OSError, MemoryError) as exc:
            print("[SD] cannot start:", exc)
            return
        self.job.auto = auto
        # The previous listing's completion can arrive after JPEG42.
        self.previous_tag = getattr(self, "last_tag", None)
        self.last_tag = tag
        self.initial_window = tag + (10 if photo else 11)
        self.last_control = self.initial_window
        self.windows = self.windows[-32:] + [self.initial_window]
        self.source = (p.ip, p.port, local)
        self.started, self.sent = now, 0
        r = self.receivers[p.ip]
        if photo:
            try:
                packet, self.job.photo = photo_request(tag, r.next_ack(), self.slot, path)
            except (ValueError, IndexError) as exc:
                print("[SD] invalid path", exc)
                self.cancel()
                return
            self.job.path = path
            self.job.dest = dest
            self.reply(udp, p, packet, "SD_JPEG42")
            print("[SD] requested JPEG", path, tag, self.slot)
            return
        self.reply(udp, p, request(tag, r.next_ack(), self.slot), "LIST160")
        print("[SD] requested /", tag, self.slot)
