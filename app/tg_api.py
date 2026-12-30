"""Bounded Telegram Bot API transport for the OpenWrt Unix port."""
import binascii
import json
import os
import time

HOST = "api.telegram.org"
CANCELLED = -90007
OVERSIZE = -90009
FILE_ERROR = -90005
BAD_HTTP = -90011


def check_token(token):
    digits, sep, secret = token.partition(":")
    if (not sep or not 1 <= len(digits) <= 16 or not digits.isdigit()
            or not 24 <= len(secret) <= 100
            or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
                   for c in secret)):
        raise ValueError("Set TG_TOKEN privately in app/settings.py")


def framed(raw):
    # Require complete framing, including on a TLS stream ending at TCP EOF.
    headers, sep, body = raw.encode().partition(b"\r\n\r\n")
    if not sep or len(headers) > 4096:
        raise ValueError()
    lines = headers.split(b"\r\n")
    version, code, _ = lines[0].split(b" ", 2)
    if version not in (b"HTTP/1.1", b"HTTP/1.0") or not code.isdigit() or len(code) != 3:
        raise ValueError()
    length = None
    chunked = False
    for line in lines[1:]:
        key, _, value = line.lower().partition(b":")
        if key == b"content-length":
            if length is not None or not value.strip().isdigit():
                raise ValueError()
            length = int(value.strip())
        if key == b"transfer-encoding":
            if chunked or value.strip() != b"chunked":
                raise ValueError()
            chunked = True
    if chunked and length is None:
        pos = 0
        buf = bytearray()
        for _ in range(256):
            end = body.find(b"\r\n", pos)
            if not pos < end <= pos + 8:
                raise ValueError()
            n = int(body[pos:end], 16)
            pos = end + 2
            if n < 0 or body[pos+n:pos+n+2] != b"\r\n":
                raise ValueError()
            if not n:
                return int(code), bytes(buf)
            buf.extend(body[pos:pos+n])
            pos += n + 2
        raise ValueError()
    if chunked or length != len(body):
        raise ValueError()
    return int(code), body


def update_id(prefix):
    # Recover only the outer update ID to skip an oversized single update.
    # Never run a command from an incomplete response.
    data = prefix.partition("\r\n\r\n")[2][:256]
    data = data.replace(" ", "").replace("\n", "").replace("\r", "")
    start = '{"ok":true,"result":[{"update_id":'
    if data.startswith(start):
        value = data[len(start):].partition(",")[0]
        if value.isdigit() and 0 < len(value) <= 12:
            return int(value)


class API:
    def __init__(self, token):
        import ffi
        if token:
            check_token(token)
        self.token = token
        self.lib = ffi.open("./telegram.so")
        self.start = self.lib.func("i", "tg_start", "sssii")
        self.poll = self.lib.func("i", "tg_poll", "")
        self.response = self.lib.func("s", "tg_response", "")
        self.cancel = self.lib.func("v", "tg_cancel", "")

    def request(self, method, fields, path=""):
        if not method:
            return self.start("GET / HTTP/1.1\r\nHost: " + HOST +
                              "\r\nConnection: close\r\n\r\n", "", "", 0, 15)
        if not self.token or method not in ("getUpdates", "sendMessage", "sendPhoto"):
            raise ValueError("Invalid API request")
        tail = ""
        size = 0
        if path:
            try:
                size = os.stat(path)[6]
            except OSError:
                return FILE_ERROR
            if not 5 <= size <= 8192 * 448:
                return FILE_ERROR
            boundary = "Brinno" + binascii.hexlify(os.urandom(16)).decode()
            mime = "multipart/form-data; boundary=" + boundary
            part = "--" + boundary + '\r\nContent-Disposition: form-data; name="'
            body = (part + 'chat_id"\r\n\r\n%d\r\n' % fields["chat_id"] +
                    part + 'caption"\r\n\r\n' + fields["caption"] + "\r\n" +
                    part + 'photo"; filename="knock.jpg"\r\nContent-Type: image/jpeg\r\n\r\n')
            tail = "\r\n--" + boundary + "--\r\n"
        else:
            mime = "application/json"
            body = json.dumps(fields)
        count = len(body.encode()) + size + len(tail)
        header = ("POST /bot%s/%s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n"
                  "Content-Type: %s\r\nContent-Length: %d\r\n\r\n" %
                  (self.token, method, HOST, mime, count))
        return self.start(header + body, path, tail, size, 65 if method == "getUpdates" else 55)

    def updates(self, offset, timeout=45):
        return self.request("getUpdates", {"offset": offset, "limit": 1,
                            "allowed_updates": ["message"], "timeout": timeout})

    def result(self):
        rc = self.poll()
        if not rc:
            return None
        if rc == OVERSIZE:
            return rc, update_id(self.response()[:4608])
        if rc != 1:
            return rc, None
        try:
            code, body = framed(self.response())
            if code != 200:
                wait = 0
                if code == 429:
                    wait = int(json.loads(body)["parameters"]["retry_after"])
                return code, wait
            reply = json.loads(body)
            if reply.get("ok") is True and "result" in reply:
                return 200, reply["result"]
            return BAD_HTTP, None
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
            return BAD_HTTP, None


def private(msg):
    user, chat = msg.get("from") or {}, msg.get("chat") or {}
    uid = user.get("id")
    if (type(uid) is int and uid > 0 and user.get("is_bot") is False
            and chat.get("type") == "private" and type(chat.get("id")) is int
            and chat["id"] == uid and not msg.get("sender_chat")):
        return uid


def pair(token):
    check_token(token)
    api = API(token)
    code = "/pair " + binascii.hexlify(os.urandom(6)).decode()
    print("In a private message to your dedicated bot, send exactly:", code)
    print("Waiting up to two minutes plus any pending network call. Ctrl+C cancels.")
    offset = 0
    start = time.ticks_ms()
    try:
        while time.ticks_diff(time.ticks_ms(), start) < 120000:
            rc = api.updates(offset, 20)
            if rc:
                raise RuntimeError("Cannot start pairing", rc)
            while True:
                time.sleep_ms(200)
                reply = api.result()
                if reply:
                    break
            status, updates = reply
            if status != 200:
                raise RuntimeError("Pairing request failed", status)
            if updates:
                offset = updates[0]["update_id"] + 1
                msg = updates[0].get("message") or {}
                uid = private(msg)
                if uid and msg.get("text") == code:
                    print("Check this is your account. Set in app/settings.py: TG_USER =", uid)
                    return
        print("Pairing timed out. No settings changed.")
    finally:
        api.cancel()
