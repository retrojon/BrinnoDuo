"""Synthetic camera test. Only telegram-test opens outbound HTTPS sockets."""
import gc
import os
import struct
import sys
import time
import config

# Establish a private empty directory before importing the server modules.
config.ROOT = "probe-%d/" % time.ticks_ms()
os.mkdir(config.ROOT.rstrip("/"))
import brinno_live as live
import brinno_files as sd
import brinno_battery as b
import tg_test

online = len(sys.argv) > 1 and sys.argv[1] == "telegram-test"


class Sink:
    last = None
    parts = None

    def sendto(self, data, addr):
        self.last = data
        return len(data)


def run():
    if not config.can_store():
        raise RuntimeError("SD tests need 76 MiB free on the installation volume")
    previous = b.EXTRA_WEB_IP
    try:
        b.EXTRA_WEB_IP = None
        peer = bytes((2, 0, 34, 44, 192, 0, 2, 1))
        assert b.management_client((b.HTTP_IP, 12345))
        assert not b.management_client(peer)
        b.EXTRA_WEB_IP = "192.0.2.1"
        assert b.management_client(peer)
        assert not b.management_client(("192.0.2.2", 12345))
        assert not b.management_client(("192.0.2.10", 12345))
        assert not b.management_client(b"")
        b.EXTRA_WEB_IP = "*"
        assert not b.management_client(peer)
    finally:
        b.EXTRA_WEB_IP = previous
    print("PASS: management LAN and exact additional client")
    for folder in (sd.ARCHIVE, sd.CACHE):
        config.mkdir(folder)
    ip = "192.0.2.1"  # documentation-only address, never passed to a socket
    addr = (ip, 50100)
    b.CAMERAS = (ip,)
    probe = live.Live()
    target = Sink()
    msg = struct.pack("<II", 33, 1) + b.binascii.unhexlify("2521000055b40d08") + sd.CAM + bytes(21)
    probe.on_packet(target, msg[:16] + b"XXXXXXXXXXXX" + bytes(21), addr, b.ticks(), 2660)
    assert target.last is None
    probe.on_packet(target, msg, addr, b.ticks(), 2660)
    assert len(target.last) == 33 and target.last[8:10] == bytes((154, 87))
    # A camera can change the word after the service number between check-ins.
    changed = msg[:12] + b"\x12\x34\x56\x78" + msg[16:]
    target.last = None
    ignored = probe.ignored
    for bad in (changed[:8] + b.p32(8486) + changed[12:],
                changed[:10] + b"\x01\x00" + changed[12:],
                changed[:16] + b"XXXXXXXXXXXX" + changed[28:],
                changed[:-1] + b"\x01"):
        probe.on_packet(target, bad, addr, b.ticks(), 2660)
    probe.on_packet(target, changed, addr, b.ticks(), 39511)
    assert target.last is None and probe.rx == 1 and probe.ignored == ignored + 5
    print("PASS: discovery service, camera ID, padding and port filters")
    old_prefix = config.FOLLOW
    # Documentation networks only. Bypass the private-subnet setting check
    # here so none of the test peers collide with real router addresses.
    config.FOLLOW = "198.51.100."
    try:
        def move(ip, data):
            probe.on_packet(target, data, (ip, 50000), b.ticks(), 2660)
        move("203.0.113.21", msg)
        move("198.51.100.0", msg)
        move("198.51.100.255", msg)
        move("198.51.100.21", msg[:16] + b"XXXXXXXXXXXX" + bytes(21))
        assert probe.nt == 1
        move("198.51.100.21", changed)
        assert probe.nt == 2 and list(probe.receivers) == ["198.51.100.21"]
        assert len(target.last) == 33 and target.last[8:10] == bytes((154, 87))
        move("198.51.100.77", bytes(184) + sd.CAM + bytes(21))
        assert probe.nt == 3 and probe.na == 2
        assert list(probe.receivers) == ["198.51.100.77"]
        assert len(probe.peers) == len(b.PORTS)
        ignored = probe.ignored
        other = b"020000000002" if sd.CAM != b"020000000002" else b"020000000003"
        move("198.51.100.77", msg[:16] + other + bytes(21))
        move("198.51.100.77", bytes(184) + other + bytes(21))
        move("198.51.100.77", bytes(25) + other + bytes(21))
        move("198.51.100.21", bytes(148))
        assert probe.ignored == ignored + 4 and probe.nt == 3 and probe.na == 2
        peer = probe.peers["198.51.100.77", 2660]
        probe.start_sd(target, peer, b.ticks(), 2660)
        assert probe.job
        move("198.51.100.22", msg)
        assert not probe.job and not probe.source and not probe.windows
        assert list(probe.receivers) == ["198.51.100.22"]
    finally:
        config.FOLLOW = old_prefix
        b.CAMERAS = (ip,)
    print("PASS: discovery and registration across address changes")
    del probe
    gc.collect()
    state = live.Live()
    sink = Sink()
    now = b.ticks()
    port = b.PORTS[-1]

    def feed(packet):
        state.on_packet(sink, packet, addr, now, port)
        state.dashboard.tick(state, now)

    def request(path):
        header = ("POST " + path + " HTTP/1.1\r\nHost: %s:%s\r\nX-Brinno-Action: 1"
                  % (b.HTTP_IP, b.HTTP_PORT)).encode()
        assert b"202 Accepted" in live.route(header, state)[0]

    def packet(tag, pos, frame, index, data):
        return struct.pack("<6IH", tag, 1, 0, 1, pos, frame, index) + data

    poll = bytes(165) + b"\x42" + bytes(18) + sd.CAM + bytes(21)
    feed(poll)
    assert state.receivers[ip].power == "66%" and state.na == 2 and state.nt == 1
    feed(poll)
    assert state.na == 2 and state.nt == 1
    state.on_packet(sink, poll, (ip, 51000), time.ticks_add(now, 29999), port)
    assert state.na == 2 and state.nt == 1
    now = time.ticks_add(now, 30000)
    feed(poll)
    assert state.na == 2 and state.nt == 2 and len(sink.last) == 33
    request("/api/refresh")
    feed(poll)
    assert len(sink.last) == 160
    tag = state.job.tag
    names = b"20250102/\0" + b"090305A\0" * 54 + b"090305H\0"
    # Out of order with one duplicate and a name across the fragment boundary.
    feed(packet(tag, 2, 1, 1, names[448:]))
    feed(packet(tag, 2, 1, 1, names[448:]))
    feed(packet(tag, 1, 1, 0, names[:448]))
    feed(packet(tag, 3, 1, 65535, struct.pack("<3I",len(names),0,0)))
    assert state.photos == 55 and state.newest == "20250102/090305H"
    request("/api/fetch/20250102-090305H")
    feed(poll)
    assert len(sink.last) == 42 and b.word(sink.last,12) == 128
    tag = state.job.tag
    # Marker-wrapped test bytes, no personal image data required.
    body = b"\xff\xd8\xff" + bytes(507) + b"\xff\xd9"
    feed(packet(tag,4,2,0,body[:448]))
    feed(packet(tag,5,2,1,body[448:]))
    feed(packet(tag,6,2,65535,struct.pack("<3I",512,20250102,(90305 << 5) + 7)))
    with open(sd.CACHE + "20250102-090305H.jpg","rb") as src:
        assert src.read() == body
    state.viewers.append(sink)
    feed(poll)
    tag = state.tag
    assert tag & 31 == 21
    if online:
        tg_test.live_begin()
    for i in range(64):
        size = config.FRAME_BYTES if online else len(body)
        parts = (size + 447) // 448
        pos = 7 + i * (parts + 1)
        feed(packet(tag,pos,i,65535,struct.pack("<3I",size,0,0)))
        for part in range(parts):
            count = min(448, size - 448 * part)
            block = body[:count] if not part else body[-count:] if part == parts-1 else bytes(count)
            feed(packet(tag,pos+part+1,i,part,block))
        assert state.frames == i + 1 and len(state.frame) == size
        if not online:
            assert bytes(state.frame) == body
        elif i in (20, 41, 63):
            tg_test.live_next(i == 63)
    state.finish()
    state.viewers.pop()
    assert len(sink.last) == 8 and b.word(sink.last,0) & 31 == 4
    assert state.errors == 0 and state.frames == 64
    print("PASS: standby, disk index, JPEG42, 64 synthetic frames, STOP8")
    def refresh(raw):
        with open(sd.RAW, "wb") as f:
            f.write(raw)
        return sd.store_index(True)[3]

    old = b"20250101/\x00235959H\x0020250102/\x00010000H\x00"
    updated = old[:18] + b"210000A\x00210000H\x00" + old[18:]
    refresh(old)
    assert refresh(updated) == "20250101/210000H"
    assert refresh(updated) == ""
    assert refresh(old) is None
    print("PASS: clock rollback, unchanged index and deletion fallback")
    # Simulate two successive automatic saves. The second one has an earlier
    # camera timestamp, but must be the new overview image.
    sd.discard(sd.DEST)
    del state
    gc.collect()
    state = live.Live()
    state.bot = tg_test.fake()
    feed(poll)
    state.bot.step(state, now)
    assert state.bot.active == "poll"
    for n, clock in enumerate((235959, 210000)):
        now = time.ticks_add(now, 16000)
        shake = bytearray(148)
        shake[0], shake[20], shake[108] = 5, n+1, 1
        feed(shake)
        feed(shake)
        assert state.receivers[ip].events == n+1
        assert len(state.bot.alerts) == n+1 and not state.job
        if not n:
            assert state.bot.api.cancelled
            state.bot.complete(state, now, tg_test.tg_api.CANCELLED, None)
            state.bot.step(state, now)
            assert state.bot.active == "alert"
            assert "Report #1" in state.bot.api.requested[1]["text"]
            state.bot.complete(state, now, 429, 9)
            state.bot = tg_test.fake()
        now = time.ticks_add(now, 3999)
        feed(poll)
        assert not state.job
        now = time.ticks_add(now, 1)
        feed(poll)
        assert len(sink.last) == 160
        tag = state.job.tag
        listing = b"20250101/\x00235959H\x00"
        if n:
            for suffix in "ABCDEFGH":
                listing += ("210000" + suffix + "\x00").encode()
        feed(packet(tag, 1, 1, 0, listing))
        feed(packet(tag, 2, 1, 65535, struct.pack("<3I", len(listing), 0, 0)))
        for suffix in ("ACE" if n else "H"):
            index = ord(suffix) - 65
            feed(poll)
            assert len(sink.last) == 42 and b.word(sink.last, 8) == clock << 5
            assert b.word(sink.last, 12) == 1 << index
            tag = state.job.tag
            feed(packet(tag, 3, 2, 0, body[:448]))
            feed(packet(tag, 4, 2, 1, body[448:]))
            feed(packet(tag, 5, 2, 65535, struct.pack("<3I", 512, 20250101, (clock << 5) + index)))
            assert state.dashboard.recent[0] == "20250101-%d%s" % (clock, suffix)
        assert not state.sd_pending
    assert state.dashboard.knocks == 4
    assert state.dashboard.recent == ["20250101-210000" + x for x in "ECA"]
    with open(sd.PHOTO, "rb") as src:
        assert src.read() == body
    print("PASS: automatic knock, four-second wait and latest save after clock rollback")
    tg_test.run(state)
    # Rollover or changes in directory order invalidate a simple insertion
    # diff. Preserve the newest burst even if its letters arrive out of order.
    class Listing:
        auto = True
        photo = None
    raw = b"20250102/\x00"
    for suffix in "HGFEDCBA":
        raw += ("010101" + suffix + "\x00").encode()
    with open(sd.RAW, "wb") as f:
        f.write(raw)
    state.complete(Listing())
    assert state.pending_photo == ["20250102/010101" + x for x in "ACE"]
    state.pending_photo = []
    with open(sd.RAW, "wb") as f:
        f.write(b"20250102/\x00010101H\x00")
    state.complete(Listing())
    assert not state.pending_photo
    print("PASS: rollover keeps A/C/E and ignores stale frames")
    gc.collect()
    print("Heap remaining after GC:", gc.mem_free())
    if online:
        tg_test.memory()


try:
    run()
finally:
    tg_test.cleanup()
    for path in (sd.RAW, sd.DEST, sd.DEST + ".part", sd.CACHE + "20250102-090305H.jpg",
                 sd.PHOTO, sd.PHOTO + ".part", sd.ARCHIVE + "20250101-210000A.jpg",
                 sd.ARCHIVE + "20250101-210000C.jpg", sd.ARCHIVE + "20250101-210000E.jpg",
                 sd.ARCHIVE + "20250101-235959H.jpg"):
        sd.discard(path)
    for folder in (sd.CACHE, sd.ARCHIVE, config.ROOT):
        try:
            os.rmdir(folder.rstrip("/"))
        except OSError:
            pass
