"""Two independent fake TmuxWeb nodes, with the share HTTPS hop replaced in-process."""
import json
import socket
import re
import unittest
from unittest.mock import MagicMock, patch
from io import BytesIO
from cryptography.fernet import Fernet

from fastapi.testclient import TestClient
from tests.test_federation import federation_app, memory_stores
from tests.test_tmux_web import FakeTmux
from tmuxweb import shared_chats


class ImportedChatTests(unittest.TestCase):
    def test_a_cloud_bot_asks_and_gets_the_answer_in_one_call(self):
        tmux = FakeTmux()
        tmux.panes[0]["command"] = "claude"
        turns = [{"role":"user","text":"earlier"},{"role":"assistant","text":"earlier answer"}]
        base = tmux.transcript
        def transcript(pane_id, limit=200, refresh=False, pane=None):
            return dict(base(pane_id, limit, refresh, pane), messages=list(turns))
        tmux.transcript = transcript
        send = tmux.send
        def answer(pane_id, text, submit=True, pane=None):
            turns.extend([{"role":"user","text":text},{"role":"assistant","text":"42"}])
            return send(pane_id, text, submit, pane=pane)
        tmux.send = answer
        with patch.dict("os.environ", {"TMUX_WEB_RELAY_ASK_POLL":"0.01"}):
            owner = TestClient(federation_app(tmux, *memory_stores()))
        owner.post("/login", data={"password":"unit-test-admin-password"})
        created = owner.post("/api/shares", json={"pane_id":"%4","slug":"bot-chat","expires_in":3600}).json()
        src = created["url"]
        bot = TestClient(owner.app)
        key = owner.post(src+"/api/relay-key").json()["key"]
        auth = {"Authorization":"Bearer "+key}
        # The description is public, names the three calls and holds neither the key nor any message.
        spec = bot.get(src+"/api/relay/openapi.json")
        self.assertEqual(spec.status_code, 200)
        self.assertEqual(spec.json()["servers"][0]["url"], "http://testserver"+src+"/api")
        self.assertEqual({op["operationId"] for path in spec.json()["paths"].values() for op in path.values()},
                         {"askAgent","readChat","sendMessage"})
        self.assertNotIn(key, spec.text)
        self.assertNotIn("earlier", spec.text)
        self.assertEqual(bot.get("/share/no-such-chat/api/relay/openapi.json").status_code, 404)
        self.assertEqual(bot.post(src+"/api/relay/ask", json={"text":"6*7?"}).status_code, 401)
        done = bot.post(src+"/api/relay/ask", headers=auth, json={"text":"6*7?","wait":5})
        self.assertEqual(done.json(), {"status":"answered","reply":"42"})
        self.assertEqual(tmux.sent, [("%4","6*7?",True)])
        # No answer inside the wait: it says so and asks nothing twice.
        tmux.send = send
        slow = bot.post(src+"/api/relay/ask", headers=auth, json={"text":"慢慢来","wait":5})
        self.assertEqual(slow.json(), {"status":"pending","sent":"submitted","reply":""})
        self.assertEqual(len(tmux.sent), 2)
        # A read-only share can read and cannot ask.
        owner.put("/api/shares/"+created["id"]+"/permissions",
                  json={"allow_input":False,"allow_terminal":False,"allow_model_switch":False}).raise_for_status()
        self.assertEqual(bot.post(src+"/api/relay/ask", headers=auth, json={"text":"x"}).status_code, 403)
        self.assertEqual(len(tmux.sent), 2)
        for client in (owner, bot):
            client.close()

    def test_relay_obeys_share_permissions_and_lifetime(self):
        tmux = FakeTmux()
        tmux.panes[0]["command"] = "claude"
        owner = TestClient(federation_app(tmux, *memory_stores()))
        receiver = TestClient(federation_app(FakeTmux(), *memory_stores()))
        guest = TestClient(owner.app)
        for client in (owner, receiver):
            client.post("/login", data={"password":"unit-test-admin-password"})
        created = owner.post("/api/shares", json={"pane_id":"%4","slug":"sample-chat",
                              "expires_in":3600,"password":"share-password"}).json()
        src = created["url"]
        self.assertEqual(guest.post(src+"/api/relay-key").status_code, 401)
        guest.post(src+"/login", data={"password":"share-password"})
        key = guest.post(src+"/api/relay-key").json()["key"]
        self.assertTrue(key.startswith("w."))
        url = "https://other.example"+src
        importer = "https://local.example"
        source = "https://other.example"
        def begin(link, name=""):
            resp = receiver.post("/api/imported-chats", json={"url":link,"name":name})
            self.assertEqual(resp.status_code, 202)
            return resp.json()

        def finish(draft):
            return receiver.post("/api/imported-chats/finish", json={"draft":draft["draft"]})

        def confirm(draft, origin, slug="sample-chat"):
            return receiver.post("/api/imported-chats/confirm", data={"state":draft["state"],"slug":slug}, headers={"Origin":origin})

        draft = begin(url)
        self.assertEqual(receiver.get("/api/imported-chats").json()["chats"], [])
        self.assertEqual(finish(draft).status_code, 409)
        self.assertEqual(confirm(draft, importer).status_code, 409)
        self.assertEqual(confirm(draft, source, "other-chat").status_code, 409)
        entry = guest.post(src+"/import", data={"state":draft["state"]}, headers={"Origin":importer})
        self.assertIn("输入分享密码", entry.text)
        proof = re.search(r'name="proof" value="([^"]+)"', entry.text)[1]
        login = guest.post(src+"/import/login", data={"proof":proof,"password":"share-password"})
        self.assertIn(importer+"/api/imported-chats/confirm", login.text)
        confirm(draft, source).raise_for_status()
        first = finish(draft).json()["chats"][0]
        self.assertEqual(finish(draft).status_code, 409)
        self.assertEqual(confirm(draft, source).status_code, 409)
        draft = begin(url+"#relay="+key, "Peer")
        self.assertNotIn(key, str(draft))
        relay_form = {"state":draft["state"],"relay_proof":draft["relay_proof"]}
        denied = guest.post(src+"/import", data={**relay_form, "state":"e"*48}, headers={"Origin":importer})
        self.assertEqual(denied.status_code,403)
        relay_check = guest.post(src+"/import", data=relay_form, headers={"Origin":importer})
        self.assertIn(importer+"/api/imported-chats/confirm", relay_check.text)
        confirm(draft, source).raise_for_status()
        saved = finish(draft).json()
        self.assertEqual(len(saved["chats"]), 1)
        chat = saved["chats"][0]
        self.assertEqual(chat["id"], first["id"])
        self.assertEqual(chat["url"], url)
        self.assertNotIn(key, str(saved))

        def call(tool, args):
            reply = receiver.post("/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                                  "params":{"name":tool,"arguments":args}}).json()["result"]
            return reply["isError"], json.loads(reply["content"][0]["text"])

        def hop(row, text, **kwargs):
            headers = {"Authorization":"Bearer "+row["credential"]}
            response = (guest.get(src+"/api/relay", headers=headers) if text is None else
                        guest.post(src+"/api/relay", headers=headers, json={"text":text}))
            if response.status_code != 200:
                raise ValueError(str(response.status_code))
            return response.json()

        with patch.object(shared_chats, "request_chat", side_effect=hop):
            self.assertEqual(call("list_shared_chats", {})[1], saved)
            self.assertIn("messages", call("read_shared_chat", {"id":chat["id"]})[1])
            send = {"id":chat["id"], "text":"hello"}
            self.assertEqual(call("send_shared_chat", send), (False, {"status":"submitted"}))
            self.assertEqual(tmux.sent, [("%4","hello",True)])
            endpoint = "/api/shares/"+created["id"]
            def write_allowed(enabled):
                owner.put(endpoint+"/permissions",json={"allow_input":enabled,"allow_terminal":False,"allow_model_switch":False}).raise_for_status()
            write_allowed(False)
            self.assertTrue(call("send_shared_chat", send)[0])
            readonly = guest.post(src+"/api/relay-key").json()["key"]
            write_allowed(True)
            self.assertEqual(guest.post(src+"/api/relay",headers={"Authorization":"Bearer "+readonly},
                                       json={"text":"hello"}).status_code,403)
            owner.delete(endpoint).raise_for_status()
            self.assertTrue(call("read_shared_chat", {"id":chat["id"]})[0])
            self.assertTrue(call("send_shared_chat", send)[0])
            self.assertEqual(len(tmux.sent),1)
        receiver.delete("/api/imported-chats/"+chat["id"]).raise_for_status()
        self.assertEqual(call("list_shared_chats", {})[1]["chats"], [])
        for client in (owner, receiver, guest):
            client.close()

    def test_storage_and_pinned_https_request(self):
        cipher = Fernet(Fernet.generate_key())
        url = "https://peer.example/share/demo-chat"
        key = "w." + "a"*64
        stored = shared_chats.seal(cipher, url, key)
        self.assertNotIn(key, stored)
        with self.assertRaises(ValueError):
            shared_chats.unseal(cipher, {"url":url+"2", "credential":stored})
        row = shared_chats.unseal(cipher, {"url":url,"credential":stored})
        ip = "93.184.216.34"
        tls = MagicMock()
        data = b'{"status":"submitted"}'
        tls.makefile.return_value = BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: " +
                                            str(len(data)).encode() + b"\r\n\r\n" + data)
        with patch("socket.getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,0,"",(ip,443))]), \
                patch("socket.socket") as connect, patch("ssl.create_default_context") as context:
            context.return_value.wrap_socket.return_value = tls
            self.assertEqual(shared_chats.request_chat(row, "fixture"), {"status":"submitted"})
            raw = connect.return_value.__enter__.return_value
            raw.connect.assert_called_once_with((ip,443))
            context.return_value.wrap_socket.assert_called_once_with(raw,server_hostname="peer.example")
            request = b"".join(c.args[0] for c in tls.sendall.call_args_list)
            self.assertIn(b"POST /share/demo-chat/api/relay HTTP/1.1",request)
            self.assertIn(b"Host: peer.example",request)
            self.assertIn(b"Authorization: Bearer " + key.encode(),request)

    def test_credential_origin_and_transport(self):
        url = "https://share.example/share/abc"
        key = "r." + "a"*64
        self.assertEqual(shared_chats.import_link(url+"#relay="+key), (url,key))
        for bad in (url.replace("https","http")+"#relay="+key, url+"?x=1", "javascript:abc",
                    url.replace("share.example", "a@share.example"),url+"/extra"):
            with self.assertRaises(ValueError):
                shared_chats.import_link(bad)
        row = {"url":url,"credential":key}
        with self.assertRaises(PermissionError):
            shared_chats.request_chat(row,"hi")
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.1.1", "224.0.0.1"):
            with patch("socket.getaddrinfo",return_value=[(socket.AF_INET,socket.SOCK_STREAM,0,"",(ip,443))]), self.assertRaises(PermissionError):
                shared_chats.request_chat(row)
