"""Router dashboard: static files and large JSON responses stream from disk."""
import gc
import json
import os
import time
import brinno_battery as b
import brinno_files as sd
import config

PAGES = {
    b"/": ("text/html; charset=utf-8", "dashboard.html"),
    b"/dashboard.js": ("text/javascript; charset=utf-8", "dashboard.js"),
    b"/dashboard.css": ("text/css; charset=utf-8", "dashboard.css"),
    b"/mark.svg": ("image/svg+xml", "mark.svg"),
}


class Download:
    def __init__(self, mime, blocks, size=None):
        # HTTP/1.0 close delimits generated JSON. Static assets have a length.
        length = "" if size is None else "Content-Length: %d\r\n" % size
        self.header = ("HTTP/1.0 200 OK\r\nContent-Type: %s\r\n%s"
                       "Cache-Control: no-store\r\nConnection: close\r\n"
                       "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
                       "Cross-Origin-Resource-Policy: same-origin\r\n"
                       "Referrer-Policy: no-referrer\r\n\r\n" % (mime, length)).encode()
        self.blocks = blocks


def chunks(path):
    with open(path, "rb") as src:
        while True:
            block = src.read(4096)
            if not block:
                break
            yield block


def json_response(obj, code="200 OK"):
    return b.response(code, "application/json", json.dumps(obj).encode())


def photo_id(name):
    return len(name) == 16 and name[8] == "-" and sd.selectable(name.replace("-", "/"))


def names(folder):
    for entry in os.ilistdir(folder):
        filename, kind = entry[:2]
        if (kind == 0x8000 and filename.endswith(".jpg") and
                photo_id(filename[:-4])):
            yield filename[:-4]


def local(name):
    if not photo_id(name):
        return None
    for folder in (sd.ARCHIVE, sd.CACHE):
        path = folder + name + ".jpg"
        try:
            if 5 <= os.stat(path)[6] <= 8192 * 448:
                return path
        except OSError:
            pass
    return None


def index_names():
    for path in sd.index_records():
        yield path.replace("/", "-")


def cache_names():
    for folder in (sd.ARCHIVE, sd.CACHE):
        for name in names(folder):
            yield name


def array(items):
    # All items are validated ASCII snap IDs; send at most 48 per poll.
    batch = []
    prefix = "["
    for name in items:
        batch.append('"' + name + '"')
        if len(batch) == 48:
            yield (prefix + ",".join(batch)).encode()
            batch = []
            prefix = ","
    if batch:
        yield (prefix + ",".join(batch) + "]").encode()
    else:
        yield b"[]" if prefix == "[" else b"]"


def catalog():
    yield b'{"snaps":'
    for chunk in array(index_names()):
        yield chunk
    yield b',"local":'
    for chunk in array(cache_names()):
        yield chunk
    yield b"}"


class Dashboard:
    def __init__(self):
        self.operation = self.transfer = None
        self.previous = []
        self.generation = 0
        # A new knock can carry an earlier camera time. Restore the overview
        # by local save time on startup and update it directly on each save.
        self.gallery_version = 0
        recent = []
        self.knocks = 0
        for name in names(sd.ARCHIVE):
            try:
                saved = os.stat(sd.ARCHIVE + name + ".jpg")[8]
            except OSError:
                continue
            self.knocks += 1
            recent.append((saved, name))
            recent.sort(reverse=True)
            if len(recent) > 3:
                recent.pop()
        self.recent = [name for _, name in recent]

    def saved_knock(self, name, exists):
        if not exists:
            self.knocks += 1
        self.recent = [name] + [n for n in self.recent if n != name][:2]
        self.gallery_version += 1

    @property
    def busy(self):
        return self.operation is not None and self.operation["phase"] in ("waiting", "reading")

    def queue(self, state, name):
        if b.OBSERVE:
            return b.DENIED
        if self.busy or state.sd_pending or state.viewers or state.link:
            return json_response({"error": "Camera busy. Wait for live view or SD access to finish."},
                                 "409 Conflict")
        if name and (not photo_id(name) or not sd.indexed(name.replace("-", "/"))):
            return json_response({"error": "Unknown frame in this index."}, "404 Not Found")
        cached = name and local(name)
        if not cached:
            if not config.can_store():
                return json_response({"error": "Storage reserve reached."}, "507 Insufficient Storage")
            if name and config.MAX_CACHE and sum(1 for _ in names(sd.CACHE)) >= config.MAX_CACHE:
                return json_response({"error": "SD cache full. Archive or move cached images."},
                                     "507 Insufficient Storage")
        if self.operation:
            self.previous = [self.operation] + self.previous[:3]
        self.queued = b.ticks()
        self.generation += 1
        self.operation = {"id": "%s-%s" % (self.queued, self.generation),
                          "snap": name, "phase": "done" if cached else "waiting"}
        return json_response(self.operation, "202 Accepted")

    def dispatch(self, state, udp, peer, now, local_port):
        if not self.busy or self.transfer or state.sd_pending or state.viewers or b.OBSERVE:
            return
        name = self.operation["snap"]
        path = name.replace("-", "/") if name else None
        dest = sd.CACHE + name + ".jpg" if name else None
        state.start_sd(udp, peer, now, local_port, path, dest)
        self.transfer = state.job
        self.operation["phase"] = "reading" if self.transfer else "failed"

    def tick(self, state, now):
        if self.transfer and state.job is not self.transfer:
            self.operation["phase"] = "done" if self.transfer.saved else "failed"
            self.transfer = None
        elif self.busy and not self.transfer and b.elapsed(now, self.queued) >= 30000:
            self.operation["phase"] = "timeout"

    def summary(self, state, limit):
        remaining = max(0, limit - b.elapsed(b.ticks(), state.since)) if state.since is not None else 0
        power = "?"
        for r in state.receivers.values():
            if r.cam_id == sd.CAM:
                power = r.power
        try:
            indexed = int(os.stat(sd.DEST)[8])
        except OSError:
            indexed = 0
        return {
            "now": int(time.time()), "camera": sd.CAM.decode(), "lastSeen": state.last_rx,
            "power": power, "knocks": self.knocks, "recent": self.recent,
            "telegram": state.bot.summary() if state.bot else state.bot_status,
            "galleryVersion": "%s:%s:%s" % (self.gallery_version, self.knocks,
                                          self.recent[0] if self.recent else ""),
            "photos": state.photos, "days": state.days, "indexed": indexed,
            "indexVersion": "%s:%s" % (indexed, state.index_version),
            "viewers": len(state.viewers), "frame": bool(state.frame),
            "remaining": (remaining + 999) // 1000, "limit": limit // 1000,
            "busy": state.sd_pending or self.busy, "operation": self.operation,
            "fragments": state.job.parts if state.job else 0,
            "previous": self.previous, "preview": b.OBSERVE,
            "heapFree": gc.mem_free(), "storageMB": config.free_mb(),
            "storageLow": not config.can_store(),
            "galleryFull": bool(config.MAX_KNOCKS and self.knocks >= config.MAX_KNOCKS),
        }

    def route(self, target, post, state, limit):
        if post:
            if target == b"/api/refresh":
                return self.queue(state, "")
            if target.startswith(b"/api/fetch/") and len(target) == 27:
                return self.queue(state, target[11:].decode())
            return b.MISSING
        if target in PAGES:
            mime, name = PAGES[target]
            path = "ui/" + name
            return Download(mime, chunks(path), os.stat(path)[6])
        if target.startswith(b"/images/") and target.endswith(b".jpg"):
            path = local(target[8:-4].decode())
            if path:
                return Download("image/jpeg", chunks(path), os.stat(path)[6])
        if target == b"/api/state":
            return json_response(self.summary(state, limit))
        if target == b"/api/knocks":
            return Download("application/json", array(names(sd.ARCHIVE)))
        if target == b"/api/index":
            return Download("application/json", catalog())
        return b.MISSING
