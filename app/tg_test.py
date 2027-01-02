"""Only imported by the self-test. Never use configured bot credentials."""
import gc
import time
import bot
import tg_api
import brinno_files as sd


class Example:
    TG_TOKEN = "1:" + "x" * 32
    TG_NAME = "Test"
    TG_USER = 1234567890123
    TG_COMMANDS = True
    TG_CAMERA_READS = False
    TG_LINK = ""


class Mock:
    def cancel(self):
        self.cancelled = True

    def updates(self, offset):
        return 0

    def request(self, method, fields, path=""):
        self.requested = (method, fields, path)
        return 0


def fake():
    return bot.Bot(Example, Mock())


def cleanup():
    name = sd.ROOT + "telegram-" + sd.CAM.decode() + ".json"
    sd.discard(name)
    sd.discard(name + ".part")


def run(state):
    print("Testing Telegram locally: simulated 429 and delivery; no bot requests.")
    now = time.ticks_ms()
    first = state.bot
    assert len(first.alerts) == 2 and len(first.queue) == 4
    for i in (1, 2):
        first.step(state, now)
        method, fields, path = first.api.requested
        assert method == "sendMessage" and not path and fields["chat_id"] == Example.TG_USER
        assert "Report #%d" % i in fields["text"] and "66%" in fields["text"]
        first.complete(state, now, 200, {})
        now = time.ticks_add(now, 1200)
    assert not fake().alerts
    print("PASS: priority Telegram alerts, deduplication and restart")
    name = first.queue[0][0]
    first.enqueue(state, name)
    assert len(first.queue) == 4
    first.step(state, now)
    method, fields, path = first.api.requested
    assert method == "sendPhoto" and fields["chat_id"] == Example.TG_USER
    assert path == sd.ARCHIVE + name + ".jpg" and "66%" in fields["caption"]
    first.complete(state, now, 429, 9)
    assert time.ticks_diff(first.retry, now) == 9000
    restored = fake()
    assert restored.queue == first.queue
    restored.step(state, now)
    restored.complete(state, now, 200, {})
    restored = fake()
    restored.enqueue(state, name)
    assert len(restored.queue) == 3 and name in restored.sent
    print("PASS: automatic Telegram queue, rate limit, restart, duplicate suppression")
    owner = Example.TG_USER
    for i, (user, chat, kind) in enumerate(((1, owner, "private"), (owner, 1, "private"),
                                            (owner, owner, "group"), (owner, owner, "private"))):
        message = {"from": {"id": user, "is_bot": False}, "chat": {"id": chat, "type": kind},
                   "text": "/latest", "date": int(time.time())}
        restored.update({"message": message, "update_id": i}, state, now)
        assert bool(restored.reply) == (i == 3)
    assert restored.reply[1].endswith("210000E.jpg")
    assert fake().offset == 4
    assert restored.command("/photo ../../etc", state, now)[1] == ""
    assert restored.command("/photo " + name, state, now)[1] == path
    assert "disabled" in restored.command("/refresh", state, now)[0]
    class Enabled(Example):
        TG_CAMERA_READS = True
    allowed = bot.Bot(Enabled, Mock())
    assert "queued" in allowed.command("/refresh", state, now)[0]
    assert "wait" in allowed.command("/refresh", state, now)[0]
    allowed.operation["phase"] = "timeout"
    allowed.background(state)
    assert "timeout" in allowed.reply[0]
    message["date"] -= 600
    allowed.reply = None
    allowed.update({"message": message, "update_id": 5}, state, now)
    assert not allowed.reply
    for cmd in ("/commands", "/help", "/status", "/knocks", "/sd", "/storage", "/live"):
        assert restored.command(cmd, state, now)[0]
    restored.reply = restored.command("/today", state, now)
    restored.background(state)
    assert restored.reply[0]
    restored.queue = [["20250101-%06dH" % n, "?"] for n in range(16)]
    restored.enqueue(state, "20250101-020000H")
    assert len(restored.queue) == 16 and restored.queue[0][0] == "20250101-000000H"
    assert fake().queue[-1][0] == "20250101-020000H"
    assert tg_api.framed("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n") == (200, b"{}")
    print("PASS: exact private sender and chat, commands, HTTP chunk decoding")


def live_begin():
    global transport
    gc.threshold(128 * 1024)
    transport = tg_api.API("")
    start()


def start():
    result = transport.request("", {})
    if result:
        raise RuntimeError("Cannot start HTTPS", result)


def live_next(last):
    while not transport.poll():
        time.sleep_ms(100)
    if transport.poll() != 1:
        raise RuntimeError("Telegram HTTPS", transport.poll())
    status, _ = tg_api.framed(transport.response())
    if not 200 <= status < 400:
        raise RuntimeError("HTTP status", status)
    print("PASS: verified Telegram HTTPS", status)
    if not last:
        start()


def memory():
    with open("/proc/self/status") as src:
        values = [int(s.split()[1]) for s in src
                  if s.startswith("VmHWM:") or s.startswith("VmRSS:")]
    peak = max(values)
    print("R5 test peak RSS: %d KiB; headroom: %+d KiB" % (peak, 2560 - peak))
    if peak > 2560:
        raise RuntimeError("Over the 2560 KiB target")
