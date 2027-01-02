"""Optional single-owner Telegram notifications and private commands."""
import json
import os
import time
import config
import dashboard
import brinno_files as sd
import tg_api as tg

HELP = ("/status  Camera and battery\n/latest  Last archived knock\n"
        "/knocks  Recent knock IDs\n/today  Today's knocks (UTC date)\n"
        "/photo ID  Saved knock or cached SD photo\n/sd  Cached index\n"
        "/storage  Free disk space\n/live  Dashboard link\n"
        "/refresh  Request an SD index read if enabled\n/help  Commands")


def validate(s):
    tg.check_token(s.TG_TOKEN)
    if type(s.TG_USER) is not int or not 0 < s.TG_USER < 2**53:
        raise ValueError("Set TG_USER to your numeric private Telegram ID")
    if not s.TG_NAME or len(s.TG_NAME.encode()) > 80 or "\x00" in s.TG_NAME:
        raise ValueError("Invalid TG_NAME")
    if s.TG_LINK and (not (s.TG_LINK.startswith("http://") or s.TG_LINK.startswith("https://"))
                      or len(s.TG_LINK) > 200 or "@" in s.TG_LINK or "\x00" in s.TG_LINK):
        raise ValueError("Invalid TG_LINK")
    if any(type(x) is not bool for x in (s.TG_COMMANDS, s.TG_CAMERA_READS)):
        raise ValueError("Telegram switches must be True or False")


def power(state):
    for r in state.receivers.values():
        if r.cam_id == sd.CAM:
            return r.power
    return "?"


def stamp(name):
    return "%s-%s-%s %s:%s:%s %s" % (name[:4], name[4:6], name[6:8],
                                      name[9:11], name[11:13], name[13:15], name[15:])


class Bot:
    def __init__(self, s, api=None, console=False):
        validate(s)
        self.s = s
        self.api = api or tg.API(s.TG_TOKEN)
        self.owner = s.TG_USER
        self.file = config.ROOT + ("console-" if console else "telegram-") + sd.CAM.decode() + ".json"
        self.bot_id = s.TG_TOKEN.split(":")[0]
        self.queue, self.sent, self.offset = [], [], 0
        self.alerts = []
        self.active = self.reply = self.operation = self.scan = None
        self.retry = self.pause = self.last_read = None
        self.failures = 0
        self.status = "Starting" if s.TG_COMMANDS else "Ready"
        self.dirty = False
        self.load()

    def load(self):
        try:
            os.stat(self.file)
        except OSError as exc:
            if exc.args[0] == 2:
                return
            raise
        with open(self.file, "rb") as f:
            d = json.loads(f.read(4096))
        if d["owner"] != self.owner or d["bot"] != self.bot_id:
            raise ValueError("Telegram owner changed; review the old queue first")
        if (len(d["queue"]) > 16 or len(d["sent"]) > 32 or type(d["offset"]) is not int
                or any(not dashboard.photo_id(n) for n in d["sent"])
                or any(not dashboard.photo_id(n) or not isinstance(p, str) or len(p) > 8
                       for n, p in d["queue"])):
            raise ValueError("Invalid Telegram queue")
        alerts = d.get("alerts", [])
        if (not isinstance(alerts, list) or len(alerts) > 8 or
                any(len(a) != 4 or any(type(v) is not int for v in a[:3])
                    or not isinstance(a[3], str) or len(a[3]) > 8 for a in alerts)):
            raise ValueError("Invalid Telegram alerts")
        self.alerts = alerts
        self.queue, self.sent, self.offset = d["queue"], d["sent"], d["offset"]

    def save(self):
        self.dirty = True
        data = json.dumps({"owner": self.owner, "bot": self.bot_id, "offset": self.offset,
                           "queue": self.queue, "sent": self.sent, "alerts": self.alerts}).encode()
        with open(self.file + ".part", "wb") as f:
            if f.write(data) != len(data):
                raise OSError(28)
        os.rename(self.file + ".part", self.file)
        self.dirty = False

    def alert(self, receiver):
        if len(self.alerts) >= 8:
            self.alerts.pop(1)
            print("[TG] skipped oldest waiting alert")
        self.alerts.append([int(time.time()), receiver.seq, receiver.reported, receiver.power])
        self.wake()

    def alert_text(self):
        when, seq, size, battery = self.alerts[0]
        stamp = "%04d-%02d-%02d %02d:%02d:%02d UTC" % time.gmtime(when)[:6]
        text = ("KNOCK · %s\n%s\nReport #%d · %d bytes reported\nBattery: %s" %
                (self.s.TG_NAME, stamp, seq, size, battery))
        if self.s.TG_LINK:
            text += "\n" + self.s.TG_LINK
        return text

    def enqueue(self, state, name):
        if name in self.sent or any(n == name for n, _ in self.queue):
            return
        if len(self.queue) >= 16:
            # Preserve the in-flight head. Only discard a notification reference.
            self.queue.pop(1)
            print("[TG] queue full; skipped oldest waiting notification")
        self.queue.append([name, power(state)])
        self.wake()

    def wake(self):
        if self.active == "poll":
            self.api.cancel()
        try:
            self.save()
        except Exception:
            self.status = "Queue write failed"
            print("[TG] queue write failed; will retry")

    def summary(self):
        count = len(self.alerts) + len(self.queue)
        return self.status + (" (%d queued)" % count if count else "")

    def photo(self, name, battery=None):
        if not name or not dashboard.photo_id(name):
            return ("No saved photo with that ID.", "")
        path = sd.ARCHIVE + name + ".jpg" if battery is not None else dashboard.local(name)
        if not path:
            return ("Photo unavailable. Download it on the SD page first.", "")
        text = self.s.TG_NAME + (" · Knock" if battery is not None else " · Photo")
        text += "\nCamera time: " + stamp(name)
        if battery is not None:
            text += "\nBattery: " + battery
        if self.s.TG_LINK:
            text += "\n" + self.s.TG_LINK
        return text, path

    def command(self, text, state, now):
        args = text.strip().split()
        cmd = args[0].lower()
        d = state.dashboard
        if cmd in ("/start", "/commands", "/help"):
            return HELP, ""
        if cmd == "/status":
            age = max(0, int(time.time()) - state.last_rx) if state.last_rx else None
            return ("%s\nBattery: %s\nLast contact: %s\n%d knock photos · %d queued" %
                    (self.s.TG_NAME, power(state), "unknown" if age is None else "%ds ago" % age,
                     d.knocks, len(self.queue) + len(self.alerts))), ""
        if cmd in ("/latest", "/photo"):
            if cmd == "/photo" and len(args) == 2:
                return self.photo(args[1])
            if len(args) != 1:
                return "Usage: /photo YYYYMMDD-HHMMSSH", ""
            return self.photo(d.recent[0]) if d.recent else ("No knocks saved yet.", "")
        if cmd == "/knocks":
            return ("%d archived knock photos\n" % d.knocks + "\n".join(d.recent)), ""
        if cmd == "/today":
            self.date = "%04d%02d%02d" % time.gmtime()[:3]
            self.scan = dashboard.names(sd.ARCHIVE)
            self.count, self.recent = 0, []
            return None
        if cmd == "/sd":
            return ("Cached SD: %d photos, %d dates\nNewest by camera time: %s" %
                    (state.photos, state.days, state.newest.replace("/", "-") or "unknown")), ""
        if cmd == "/storage":
            return "%d MiB free on router storage" % config.free_mb(), ""
        if cmd == "/live":
            return (("Open the dashboard and tap Start live view:\n" + self.s.TG_LINK)
                    if self.s.TG_LINK else "Dashboard link disabled."), ""
        if cmd == "/refresh":
            if not self.s.TG_CAMERA_READS:
                return "Remote SD reads disabled.", ""
            if self.last_read is not None and time.ticks_diff(now, self.last_read) < 60000:
                return "Please wait a minute between refresh requests.", ""
            result = d.queue(state, "")
            if b"202 Accepted" not in result[0]:
                return "SD read unavailable. Check camera activity and storage.", ""
            self.operation, self.last_read = d.operation, now
            return "SD refresh queued. Waiting for the camera.", ""
        return "Unknown command. Send /help.", ""

    def update(self, item, state, now):
        uid = item["update_id"]
        if type(uid) is not int or uid < self.offset:
            return
        self.offset = uid + 1
        msg = item.get("message") or {}
        text = msg.get("text")
        if (tg.private(msg) != self.owner or not isinstance(text, str)
                or not text.startswith("/") or len(text) > 80 or msg.get("forward_origin")
                or not -30 <= int(time.time()) - msg.get("date", 0) <= 180):
            return
        # Persist before executing a camera action so a restart cannot repeat it.
        self.save()
        if not text.startswith("/pair "):
            self.reply = self.command(text, state, now)

    def background(self, state):
        if self.reply:
            return
        if self.operation and self.operation["phase"] not in ("waiting", "reading"):
            phase = self.operation["phase"]
            self.operation = None
            self.reply = ("SD refresh: %s. %d indexed photos." % (phase, state.photos), "")
        elif self.scan is not None:
            for _ in range(48):
                try:
                    name = next(self.scan)
                except StopIteration:
                    self.scan = None
                    self.reply = ("%s UTC (camera filenames): %d knock photos\n%s" %
                                  (self.date, self.count, "\n".join(self.recent)), "")
                    break
                if name.startswith(self.date):
                    self.count += 1
                    self.recent.append(name)
                    self.recent.sort(reverse=True)
                    del self.recent[5:]
        if self.reply and self.active == "poll":
            self.api.cancel()

    def failed(self, code, wait, now):
        self.failures = min(8, self.failures + 1)
        delay = max(5 << (self.failures - 1), min(wait or 0, 86400))
        self.retry = time.ticks_add(now, delay * 1000)
        self.status = "Retry (%s)" % code
        print("[TG] error", code, "retry in", delay, "s")

    def complete(self, state, now, code, data):
        kind = self.active
        self.active = None
        if code == tg.CANCELLED:
            return
        if kind == "poll" and code == tg.OVERSIZE and data is not None:
            self.offset = max(self.offset, data + 1)
            print("[TG] skipping oversized update")
            return
        if code == 200:
            self.status = "Connected" if self.s.TG_COMMANDS else "Ready"
            self.failures = 0
            if kind == "poll":
                if data:
                    self.update(data[0], state, now)
            elif kind == "alert":
                self.alerts.pop(0)
                self.save()
                print("[TG] knock alert delivered")
            elif kind == "knock":
                name = self.queue.pop(0)[0]
                self.sent = [name] + self.sent[:31]
                self.save()
                print("[TG] knock delivered")
            else:
                self.reply = None
        elif kind != "poll" and code in (400, 413, tg.FILE_ERROR):
            self.status = "Delivery failed (%s)" % code
            print("[TG]", self.status)
            if kind == "alert":
                self.alerts.pop(0)
                self.save()
            elif kind == "knock":
                self.queue.pop(0)
                self.save()
            else:
                self.reply = ("Cannot send that photo.", "") if self.reply[1] else None
        else:
            self.failed(code, data if code == 429 else 0, now)
        if kind != "poll":
            self.pause = time.ticks_add(now, 1100)

    def step(self, state, now):
        if self.retry is not None and time.ticks_diff(now, self.retry) < 0:
            return
        self.retry = None
        if self.dirty:
            self.save()
        if self.active:
            result = self.api.result()
            if result:
                self.complete(state, now, *result)
            elif self.active == "poll":
                self.background(state)
            return
        self.background(state)
        if self.pause is not None and time.ticks_diff(now, self.pause) < 0:
            return
        self.pause = None
        if self.alerts or self.queue or self.reply:
            if self.alerts:
                kind, text, path = "alert", self.alert_text(), ""
            elif self.queue:
                kind = "knock"
                text, path = self.photo(*self.queue[0])
            else:
                kind = "reply"
                text, path = self.reply
            if path:
                rc = self.api.request("sendPhoto", {"chat_id": self.owner, "caption": text}, path)
            else:
                rc = self.api.request("sendMessage", {"chat_id": self.owner, "text": text,
                                      "link_preview_options": {"is_disabled": True}})
        elif self.s.TG_COMMANDS and self.scan is None:
            kind = "poll"
            rc = self.api.updates(self.offset)
        else:
            return
        self.active = kind
        if rc:
            self.complete(state, now, rc, None)

    def tick(self, state, now):
        try:
            self.step(state, now)
        except Exception as exc:
            # Never print a request, response, token or private message.
            self.scan = None
            self.failed(type(exc).__name__, 0, now)

    def close(self):
        self.api.cancel()
