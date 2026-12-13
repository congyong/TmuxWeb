"""Agents here ask a bot that lives elsewhere; it collects the request over HTTP and answers by id."""
import hashlib
import hmac
import json
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from tmuxweb import bot_mailbox


class BotMailboxTests(unittest.TestCase):
    def setUp(self):
        self.tmux = FakeTmux()
        self.tmux.panes[0]["command"] = "claude"
        self.owner = TestClient(federation_app(self.tmux, *memory_stores()))
        self.owner.post("/login", data={"password": "unit-test-admin-password"})
        self.bot = TestClient(self.owner.app)
        self.addCleanup(self.owner.close)
        self.addCleanup(self.bot.close)

    def register(self, name="dot", **extra):
        made = self.owner.post("/api/ext-bots", json={"name": name, **extra})
        self.assertEqual(made.status_code, 201, made.text)
        return made.json()

    def test_registration_is_the_owners_and_the_token_is_shown_once(self):
        self.assertEqual(self.bot.post("/api/ext-bots", json={"name": "dot"}).status_code, 401)
        made = self.register()
        self.assertRegex(made["token"], r"^twbot_[a-f0-9]{48}$")
        self.assertEqual(made["base"], "http://testserver/bot/dot/api")
        self.assertEqual(self.owner.post("/api/ext-bots", json={"name": "dot"}).status_code, 409)
        for bad in ("Dot", "a", "has space", "9lives"):
            self.assertEqual(self.owner.post("/api/ext-bots", json={"name": bad}).status_code, 422, bad)
        self.assertEqual(self.owner.post("/api/ext-bots", json={"name": "hook", "webhook_url": "http://x.example/a"}).status_code, 422)
        listed = self.owner.get("/api/ext-bots").json()["bots"]
        self.assertEqual([(b["name"], b["waiting"]) for b in listed], [("dot", 0)])
        self.assertNotIn(made["token"], json.dumps(listed))
        self.assertNotIn("token_hash", json.dumps(listed))
        # It is a peer with a number, like any agent.
        peer = next(p for p in self.owner.get("/api/relay/peers").json()["peers"] if p["id"] == "ext:dot")
        self.assertEqual((peer["provider"], peer["handle"]), ("bot", "#%d" % listed[0]["number"]))
        # The description needs no token and holds none.
        spec = self.bot.get("/bot/dot/api/openapi.json").json()
        self.assertEqual({op["operationId"] for path in spec["paths"].values() for op in path.values()},
                         {"readInbox", "replyToRequest"})
        self.assertEqual(self.owner.delete("/api/ext-bots/dot").json(), {"removed": True})
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers={"Authorization": "Bearer " + made["token"]}).status_code, 401)

    def test_an_ask_waits_for_the_bot_and_returns_its_reply(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        self.assertEqual(self.bot.get("/bot/dot/api/inbox").status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers={"Authorization": "Bearer twbot_" + "0" * 48}).status_code, 401)
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        number = self.owner.get("/api/ext-bots").json()["bots"][0]["number"]
        result = {}

        def ask():
            result["answer"] = self.owner.post("/api/relay/ask", json={
                "target": "#%d" % number, "question": "明天下雨吗", "timeout": 20, "caller": "%4"})
        thread = threading.Thread(target=ask)
        thread.start()
        # The bot holds the line until the request arrives.
        waiting = self.bot.get("/bot/dot/api/inbox?wait=10", headers=auth).json()["requests"]
        self.assertEqual(len(waiting), 1)
        self.assertEqual((waiting[0]["text"], waiting[0]["needs_reply"]), ("明天下雨吗", True))
        self.assertRegex(waiting[0]["from"], r"^#\d+$")
        ident = waiting[0]["id"]
        # Unanswered, it is still there on the next read.
        self.assertEqual([r["id"] for r in self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"]], [ident])
        self.assertEqual(self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", json={"text": "会"}).status_code, 401)
        self.assertEqual(self.bot.post("/bot/dot/api/inbox/nope/reply", headers=auth, json={"text": "会"}).status_code, 404)
        done = self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "会，带伞"})
        self.assertEqual(done.json(), {"status": "delivered"})
        thread.join(15)
        self.assertEqual(result["answer"].status_code, 200, result["answer"].text)
        self.assertEqual(result["answer"].json()["reply"], "会，带伞")
        # Answered once: a second answer is refused and the inbox is empty. Nothing was typed into a pane.
        self.assertEqual(self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "x"}).status_code, 409)
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        self.assertEqual(self.tmux.sent, [])

    def test_a_late_or_asynchronous_reply_is_handed_to_the_asker(self):
        made = self.register()
        auth = {"Authorization": "Bearer " + made["token"]}
        # A notice needs no reply and is listed once.
        self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "仅通知"}).raise_for_status()
        first = self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"]
        self.assertEqual([(r["text"], r["needs_reply"]) for r in first], [("仅通知", False)])
        self.assertEqual(self.bot.get("/bot/dot/api/inbox", headers=auth).json(), {"requests": []})
        # An ask that runs out of time says the request is still waiting...
        late = self.owner.post("/api/relay/ask", json={"target": "ext:dot", "question": "慢问题", "timeout": 5, "caller": "%4"})
        self.assertEqual(late.status_code, 504)
        self.assertIn("仍在它的信箱里", late.json()["detail"])
        ident = self.bot.get("/bot/dot/api/inbox", headers=auth).json()["requests"][0]["id"]
        # ...and the answer, when it comes, is typed to the agent that asked.
        self.bot.post(f"/bot/dot/api/inbox/{ident}/reply", headers=auth, json={"text": "迟到的答复"}).raise_for_status()
        self.assertEqual(len(self.tmux.sent), 1)
        pane, text, submitted = self.tmux.sent[0]
        self.assertEqual((pane, submitted), ("%4", True))
        self.assertIn("外部机器人 dot", text)
        self.assertIn("迟到的答复", text)
        # A paste without sending makes no sense for a bot.
        refused = self.owner.post("/api/relay/message", json={"target": "ext:dot", "text": "x", "submit": False})
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(self.owner.post("/api/relay/message", json={"target": "ext:gone", "text": "x"}).status_code, 404)

    def test_a_webhook_is_signed_and_may_answer_in_its_response(self):
        made = self.register("hook", webhook_url="https://bot.example/in")
        self.assertEqual(len(made["webhook_secret"]), 48)
        seen = {}

        def post(url, secret, payload, **_):
            body = json.dumps(payload, ensure_ascii=False).encode()
            seen.update(url=url, payload=payload, signature=bot_mailbox.sign(secret, body), body=body, secret=secret)
            return "webhook 直接答复"
        with patch.object(bot_mailbox, "post_webhook", side_effect=post):
            answer = self.owner.post("/api/relay/ask", json={"target": "ext:hook", "question": "在吗", "timeout": 10})
        self.assertEqual(answer.json()["reply"], "webhook 直接答复")
        self.assertEqual(seen["url"], "https://bot.example/in")
        self.assertEqual((seen["payload"]["text"], seen["payload"]["bot"], seen["payload"]["needs_reply"]), ("在吗", "hook", True))
        self.assertEqual(seen["signature"], "sha256=" + hmac.new(made["webhook_secret"].encode(), seen["body"], hashlib.sha256).hexdigest())

    def test_webhooks_only_go_to_public_https_addresses(self):
        for bad in ("http://bot.example/in", "https://user:pw@bot.example/in", "ftp://bot.example", "https:///x"):
            with self.assertRaises(ValueError, msg=bad):
                bot_mailbox.checked_webhook(bad)
        self.assertEqual(bot_mailbox.checked_webhook(""), "")
        with patch.object(bot_mailbox.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.5", 443))]):
            with self.assertRaises(ValueError):
                bot_mailbox.post_webhook("https://inside.example/in", "s", {"id": "1"})


if __name__ == "__main__":
    unittest.main()
