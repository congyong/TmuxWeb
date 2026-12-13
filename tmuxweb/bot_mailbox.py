"""A mailbox for bots that live outside TmuxWeb (a cloud assistant, a hosted agent).

Agents here address such a bot like any other peer. The request waits in the bot's
inbox; the bot collects it over HTTP (long poll) or is told by a signed webhook, and
answers by request id. Nothing here lets the bot reach an agent on its own.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from urllib.parse import urlsplit

NAME = re.compile(r"[a-z][a-z0-9-]{1,23}")
REF = re.compile(r"ext:([a-z][a-z0-9-]{1,23})")
TOKEN = re.compile(r"twbot_[a-f0-9]{48}")
KEEP = 7 * 86400
MAX_REPLY = 100_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS ext_bots (
    name TEXT PRIMARY KEY, token_hash TEXT NOT NULL, webhook_url TEXT NOT NULL DEFAULT '',
    webhook_secret TEXT NOT NULL DEFAULT '', created REAL NOT NULL, seen REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ext_requests (
    id TEXT PRIMARY KEY, bot TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', sender TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL, needs_reply INTEGER NOT NULL, created REAL NOT NULL,
    delivered REAL NOT NULL DEFAULT 0, answered REAL NOT NULL DEFAULT 0, reply TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ext_requests_bot ON ext_requests (bot, created);
"""


def ref(name):
    return "ext:" + name


def name_of(value):
    match = REF.fullmatch(str(value or "").strip())
    return match[1] if match else None


def checked_webhook(url):
    """An empty string, or an https URL with a plain host and no credentials."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if (len(url) > 500 or parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.fragment or any(ord(c) < 33 or ord(c) > 126 for c in url)):
        raise ValueError("Webhook 地址须为 https://主机/路径")
    return url


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post_webhook(url, secret, payload, *, timeout=10):
    """POST one signed JSON event. Returns the reply the bot gave in its response, if any.

    Only public addresses are called unless TMUX_WEB_BOT_WEBHOOK_PRIVATE=1; redirects are not followed.
    """
    parts = urlsplit(url)
    port = parts.port or 443
    if os.environ.get("TMUX_WEB_BOT_WEBHOOK_PRIVATE") != "1":
        for *_, address in socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM):
            if not ipaddress.ip_address(address[0]).is_global:
                raise ValueError("Webhook 地址不是公网地址")
    body = json.dumps(payload, ensure_ascii=False).encode()
    connection = http.client.HTTPSConnection(parts.hostname, port, timeout=timeout)
    try:
        connection.request("POST", (parts.path or "/") + ("?" + parts.query if parts.query else ""), body, {
            "Content-Type": "application/json", "User-Agent": "TmuxWeb-bot-mailbox",
            "X-TmuxWeb-Event": "request", "X-TmuxWeb-Signature": sign(secret, body)})
        response = connection.getresponse()
        data = response.read(MAX_REPLY * 4 + 1024)
        if not 200 <= response.status < 300:
            raise ValueError("Webhook 返回 %d" % response.status)
    finally:
        connection.close()
    try:
        answer = json.loads(data).get("reply")
    except (ValueError, AttributeError):
        return None
    return answer.strip()[:MAX_REPLY] if isinstance(answer, str) and answer.strip() else None


class Mailbox:
    def __init__(self, connection, lock):
        self.db, self.lock = connection, lock
        with lock:
            connection.executescript(SCHEMA)
            connection.commit()

    # ---- bots
    def create(self, name, webhook_url=""):
        if not NAME.fullmatch(name or ""):
            raise ValueError("名字用小写字母开头，只含小写字母、数字和连字符，2–24 个字符")
        webhook_url = checked_webhook(webhook_url)
        token = "twbot_" + secrets.token_hex(24)
        secret = secrets.token_hex(24) if webhook_url else ""
        with self.lock:
            if self.db.execute("SELECT 1 FROM ext_bots WHERE name=?", (name,)).fetchone():
                raise KeyError(name)
            self.db.execute("INSERT INTO ext_bots (name, token_hash, webhook_url, webhook_secret, created) VALUES (?,?,?,?,?)",
                            (name, hashlib.sha256(token.encode()).hexdigest(), webhook_url, secret, time.time()))
            self.db.commit()
        return {"name": name, "token": token, "webhook_url": webhook_url, "webhook_secret": secret}

    def remove(self, name):
        with self.lock:
            done = self.db.execute("DELETE FROM ext_bots WHERE name=?", (name,)).rowcount
            self.db.execute("DELETE FROM ext_requests WHERE bot=?", (name,))
            self.db.commit()
        return bool(done)

    def get(self, name):
        with self.lock:
            row = self.db.execute("SELECT * FROM ext_bots WHERE name=?", (name,)).fetchone()
        return dict(row) if row else None

    def listing(self):
        with self.lock:
            rows = self.db.execute("""
                SELECT b.name, b.webhook_url, b.created, b.seen,
                       (SELECT COUNT(*) FROM ext_requests r WHERE r.bot=b.name AND r.answered=0
                            AND (r.needs_reply=1 OR r.delivered=0)) AS waiting
                FROM ext_bots b ORDER BY b.name""").fetchall()
        return [dict(row) for row in rows]

    def verify(self, name, token):
        bot = self.get(name) if TOKEN.fullmatch(token or "") else None
        if not bot or not hmac.compare_digest(bot["token_hash"], hashlib.sha256(token.encode()).hexdigest()):
            return None
        with self.lock:
            self.db.execute("UPDATE ext_bots SET seen=? WHERE name=?", (time.time(), name))
            self.db.commit()
        return bot

    # ---- requests
    def add(self, bot, text, *, caller="", sender="", needs_reply=True):
        ident = secrets.token_hex(8)
        now = time.time()
        with self.lock:
            self.db.execute("DELETE FROM ext_requests WHERE created<?", (now - KEEP,))
            self.db.execute("INSERT INTO ext_requests (id, bot, caller, sender, text, needs_reply, created) VALUES (?,?,?,?,?,?,?)",
                            (ident, bot, caller, sender, text, int(needs_reply), now))
            self.db.commit()
        return ident

    def take(self, bot):
        """What the bot has to see now: unanswered requests, and notices it has not been given yet."""
        now = time.time()
        with self.lock:
            rows = self.db.execute("""SELECT id, sender, text, needs_reply, created FROM ext_requests
                WHERE bot=? AND answered=0 AND (needs_reply=1 OR delivered=0) ORDER BY created LIMIT 20""", (bot,)).fetchall()
            self.db.executemany("UPDATE ext_requests SET delivered=? WHERE id=? AND delivered=0",
                                [(now, row["id"]) for row in rows])
            self.db.commit()
        return [{"id": row["id"], "from": row["sender"], "text": row["text"],
                 "needs_reply": bool(row["needs_reply"]), "created": row["created"]} for row in rows]

    def answer(self, bot, ident, text):
        """Record the bot's reply once. Returns the request row, or raises KeyError / ValueError."""
        with self.lock:
            row = self.db.execute("SELECT * FROM ext_requests WHERE id=? AND bot=?", (ident, bot)).fetchone()
            if row is None:
                raise KeyError(ident)
            if row["answered"]:
                raise ValueError("这条请求已经答复过")
            self.db.execute("UPDATE ext_requests SET answered=?, reply=? WHERE id=?", (time.time(), text, ident))
            self.db.commit()
        return dict(row)
