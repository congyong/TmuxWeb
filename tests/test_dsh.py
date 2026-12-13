import asyncio
from contextlib import ExitStack, asynccontextmanager, redirect_stdout
import io
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import json
from unittest import IsolatedAsyncioTestCase, TestCase, mock
from uuid import uuid4

from fastapi import HTTPException

from plugins.dsh import bridge
from plugins.dsh.plugin import Dsh, Feed
from tests.test_plugins import make_app, PASSWORD


class DshProtocolTests(TestCase):
    def test_send_requires_catalog_match_and_native_acceptance(self):
        request = {"op":"prompt", "session":"one", "text":"hello", "id":str(uuid4())}
        with mock.patch.object(bridge, "authentication", return_value="test"), \
                mock.patch.object(bridge, "catalog", return_value=[{"id":"one"}]), \
                mock.patch.object(bridge, "rpc", return_value={"accepted": True}) as call, \
                redirect_stdout(io.StringIO()) as output:
            bridge.run(request)
            self.assertTrue(json.loads(output.getvalue())["accepted"])
            call.assert_called_once_with("test", "session/prompt", {"request":{
                "requestId":request["id"], "sessionId":"one", "mode":"queue",
                "content":[{"type":"text","text":"hello"}]}})
            bridge.run(dict(request, session="other"))
            self.assertEqual(call.call_count, 1)
            call.return_value = {}
            with self.assertRaises(ValueError):
                bridge.run(request)

    def test_catalog_keeps_workspace_identity_separate_from_title_and_blank(self):
        base = dict(updatedAt=1, running=False, cwd="/one/jailbreak")
        raw = [dict(base, sessionId="named", blank=False, projections={"values":{"title":"对话 A"}}),
               dict(base, sessionId="blank", blank=True, projections={"values":{"title":"有标题的空会话"}}),
               dict(base, sessionId="untitled", cwd="/two/jailbreak"),
               dict(base, sessionId="draft", projections={"values":{"sessionListMetadata":{"blank":True}}})]
        with mock.patch.object(bridge, "rpc", return_value={"items":raw}) as read:
            items = {r["id"]:r for r in bridge.catalog("test")}
        read.assert_called_once()
        self.assertEqual(items["named"]["title"],"对话 A")
        self.assertEqual(items["named"]["workspace"],"jailbreak")
        self.assertNotEqual(items["named"]["workspace_id"],items["untitled"]["workspace_id"])
        self.assertTrue(items["blank"]["blank"] and items["draft"]["blank"])
        self.assertFalse(items["untitled"]["blank"])
        self.assertIn("未命名",items["untitled"]["title"])

    def test_projects_only_visible_text_and_native_approval_history(self):
        def project(kind, data):
            return bridge.message({"event":{"type":kind,"seq":5,"time":9,"data":data}})
        self.assertEqual(project("assistant/message", {"message":{"content":[
            {"type":"reasoning","text":"private"},{"type":"text","text":"visible"}]}})
            , {"role":"assistant","seq":5,"time":9,"text":"visible"})
        self.assertIsNone(project("tool/result", {}))
        self.assertEqual(project("approval/asked", {})["role"], "audit")

    def test_delivery_uses_exact_native_event_and_original_file_index(self):
        data = {"files":[{}, {"path":"/work/报告.md","description":"说明"}]}
        row = {"event":{"type":"deliverables/presented","data":data,"seq":33,"time":9}}
        message = bridge.message(row)
        self.assertEqual(message["files"], [{"index":1,"name":"报告.md","description":"说明"}])
        args = {"op":"preview","session":"one","seq":33,"index":1}
        raw = "## 报告".encode()
        info = {"version":"v2","bytes":len(raw),"absolutePath":"/work/报告.md"}
        with mock.patch.object(bridge,"rpc",side_effect=[{"records":[row]},info,
                dict(info, data=raw, offset=0)]) as read, redirect_stdout(io.StringIO()) as output:
            bridge.serve_delivery("auth",args)
            self.assertEqual(json.loads(output.getvalue())["text"],raw.decode())
            self.assertEqual(read.call_args.args[2]["path"],"/work/报告.md")
        for seq, index in [(32,1),(33,0),(33,-1)]:
            with mock.patch.object(bridge,"rpc",return_value={"records":[row]}) as read:
                self.assertIsNone(bridge.delivered_file("auth","one",seq,index))
                self.assertEqual(read.call_count,1)
        with make_app() as client:
            for suffix in ("","?download=true"):
                self.assertEqual(client.get("/api/dsh/sessions/one/deliveries/33/1"+suffix).status_code,401)

    def test_native_attachment_envelope_and_owner_download(self):
        from email.message import EmailMessage
        from email.policy import HTTP
        parts = EmailMessage(policy=HTTP)
        parts.set_type("multipart/form-data")
        metadata = {"rpcId":"fixture","result":{"ok":True,"value":{"data":None}},
                    "attachments":[{"codec":"bytes","part":"bytes-0","path":["data"]}]}
        for name, content in (("metadata",json.dumps(metadata).encode()),("bytes-0",b"\x00\xffabc")):
            part=EmailMessage()
            part.set_content(content,maintype="application",subtype="octet-stream")
            part.add_header("Content-Disposition","form-data",name=name)
            parts.attach(part)
        payload=parts.as_bytes().split(b"\r\n\r\n",1)[1]
        self.assertEqual(bridge.unpack_response(payload, str(parts["Content-Type"]))["result"]["value"]["data"], b"\x00\xffabc")

        closed = []
        @asynccontextmanager
        async def download(directory, data):
            self.assertEqual(data,{"op":"download","session":"one","seq":3,"index":0})
            reader=asyncio.StreamReader()
            reader.feed_data(b'{"name":"file.bin","size":3}\n{"chunk":"YQ=="}\n{"chunk":"YmM="}\n')
            reader.feed_eof()
            try:
                yield reader
            finally:
                closed.append(True)
        with make_app() as client:
            client.post("/login",data={"password":PASSWORD})
            plugin = client.app.state.plugins.loaded["dsh"]
            with mock.patch.dict(plugin.setup.__globals__, worker=download):
                result=client.get("/api/dsh/sessions/one/deliveries/3/0?download=true")
            self.assertEqual(result.content,b"abc")
            self.assertTrue(result.headers["content-disposition"].startswith("attachment"))
            self.assertTrue(closed)

    def test_routes_require_owner_and_explicit_same_origin_send(self):
        with make_app() as client:
            self.assertEqual(client.get("/dsh").status_code, 401)
            self.assertEqual(client.get("/api/dsh/sessions").status_code, 401)
            client.post("/login", data={"password":PASSWORD})
            link = client.get("/dsh?session=one", follow_redirects=False)
            self.assertEqual(link.headers["location"], "/?pane=dsh%3Aone&mode=chat")
            self.assertEqual(client.get("/term?pane=dsh:one", follow_redirects=False).headers["location"],
                             link.headers["location"])
            self.assertFalse(any(b["plugin"] == "dsh" for b in client.get("/api/plugins").json()["buttons"]))
            path = "/api/dsh/sessions/demo/messages"
            body = {"id":str(uuid4()), "text":"hello"}
            self.assertEqual(client.post(path, json=body).status_code, 403)
            self.assertEqual(client.post(path, headers={"origin":"https://another.test",
                "x-tmuxweb-dsh":"chat"}, json=body).status_code, 403)
            client.post("/api/plugins/dsh/disable")
            self.assertEqual(client.get("/dsh").status_code, 404)
            self.assertEqual(client.post(path, headers={"x-tmuxweb-dsh":"chat"}, json=body).status_code, 404)

    def test_chat_post_reaches_isolated_native_http_gateway(self):
        received = []
        staged = []
        receipt = str(uuid4())
        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path.startswith("/api/session/uploadFileBinary?"):
                    staged.append(raw)
                    payload = json.dumps({"ok":True,"value":{"receiptId":receipt,"file":{"bytes":len(raw)}}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                frame = json.loads(raw)
                received.append((self.path, self.headers["Authorization"], frame))
                value = {"items":[{"sessionId":"one", "running":False, "updatedAt":1}]} if (
                    self.path == "/api/session/list") else {"accepted":True}
                payload = json.dumps({"rpcId":frame["rpcId"], "result":{"ok":True,"value":value}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with HTTPServer(("127.0.0.1", 0), Gateway) as server, tempfile.TemporaryDirectory() as tmp, make_app() as client:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                fixture = Path(tmp) / "fixture.py"
                fixture.write_text(
                    "import runpy, json, sys, http.client\n"
                    f"adapter=runpy.run_path({bridge.__file__!r})['run']\n"
                    "adapter.__globals__['authentication']=lambda: 'Basic fixture'\n"
                    "original=http.client.HTTPConnection\n"
                    f"http.client.HTTPConnection=lambda host,port,timeout: original('127.0.0.1',{server.server_port},timeout=timeout)\n"
                    "adapter(json.loads(sys.stdin.buffer.readline()))\n")
                plugin = client.app.state.plugins.loaded["dsh"]
                client.post("/login", data={"password": PASSWORD})
                request = {"id":str(uuid4()), "text":"isolated fixture"}
                with mock.patch.dict(plugin.call.__globals__, command=lambda directory:[sys.executable, "-I", str(fixture)]):
                    resp = client.post("/api/dsh/sessions/one/messages", headers={"x-tmuxweb-dsh":"chat"}, json=request)
                self.assertEqual(resp.json(), {"accepted":True})
                self.assertEqual([r[0] for r in received], ["/api/session/list", "/api/session/prompt"])
                path, auth, frame = received[-1]
                self.assertEqual(auth, "Basic fixture")
                self.assertEqual(frame["payload"]["args"]["request"], {"requestId":request["id"],"mode":"queue",
                    "sessionId":"one","content":[{"type":"text","text":request["text"]}]})
                path = f"/api/dsh/sessions/one/uploads/{uuid4()}"
                params = {"name":"测试.bin","total":5,"offset":0}
                headers = {"x-tmuxweb-dsh":"chat"}
                with mock.patch.dict(plugin.call.__globals__, command=lambda directory:[sys.executable, "-I", str(fixture)]):
                    self.assertEqual(client.put(path,params=params,content=b"xx").status_code,403)
                    self.assertEqual(client.put(path,params=params,headers=headers,content=b"ab").json(),{"offset":2})
                    duplicate = client.put(path,params=params,headers=headers,content=b"ab")
                    self.assertEqual((duplicate.status_code,duplicate.headers["X-Upload-Offset"]),(409,"2"))
                    params["offset"] = 2
                    for _ in range(2):
                        self.assertEqual(client.put(path,params=params,headers=headers,content=b"c\x00d").json(),{"receipt":receipt})
                    self.assertEqual(staged,[b"abc\x00d"])
                    reply = client.post("/api/dsh/sessions/one/messages",headers=headers,
                                        json={"id":str(uuid4()),"text":"","receipts":[receipt]})
                    self.assertTrue(reply.json()["accepted"])
                    self.assertEqual(received[-1][2]["payload"]["args"]["request"]["content"],
                                     [{"type":"file","receiptId":receipt}])
            finally:
                server.shutdown()
                thread.join()

    def test_directory_preserves_real_tmux_inventory_and_gateway_ownership(self):
        with make_app() as client, tempfile.TemporaryDirectory() as tmp:
            client.post("/login", data={"password": PASSWORD})
            root = Path(tmp)
            (root/".config/tmuxweb").mkdir(parents=True)
            plugin = client.app.state.plugins.loaded["dsh"]
            plugin.call = mock.AsyncMock(return_value={"host":"Robo","items":[
                {"id":"one","title":"Native Chat","updated":1,"running":False,"workspace":"jailbreak","workspace_id":"work1"},
                {"id":"draft","title":"New","blank":True,"updated":1,"running":False}]})
            with mock.patch("pathlib.Path.home", return_value=root):
                self.assertNotIn("chat_sessions",client.get("/api/hosts").json()["hosts"][0])
                (root/".config/dsh-auth.env").touch(mode=0o600)
                local = client.get("/api/hosts").json()["hosts"][0]
                self.assertEqual([r["id"] for r in local["chat_sessions"]], ["dsh:one"])
                self.assertEqual(local["chat_sessions"][0]["workspace"], "jailbreak")
                self.assertEqual(local["dsh_drafts"], ["dsh:draft"])
                self.assertNotIn("dsh:one", [p["id"] for p in local["panes"]])
                cfg = root/".config/tmuxweb/dsh.json"
                cfg.write_text('{"ssh":"user@remote","root":"/repo"}')
                cfg.chmod(0o600)
                gateway = client.get("/api/hosts").json()
                self.assertNotIn("chat_sessions", gateway["hosts"][0])
                self.assertEqual(gateway["chat_hosts"][0]["name"], "Robo")
                self.assertFalse(gateway["chat_hosts"][0]["chat_sessions"][0]["capabilities"]["terminal"])

    def test_feed_slow_subscriber_gets_bounded_history(self):
        feed = Feed()
        queue = asyncio.Queue(maxsize=1)
        feed.listeners.add(queue)
        feed.publish(dict(type="snapshot", messages=[]))
        for seq in range(501):
            feed.publish(dict(type="message", message={"seq":seq}))
        self.assertEqual([m["seq"] for m in queue.get_nowait()["messages"]], list(range(1, 501)))


class DshSubscriptions(IsolatedAsyncioTestCase):
    async def test_two_clients_share_follow_and_release_last_connection(self):
        instance = Dsh()
        instance.active = {}
        instance.enabled = lambda: True
        closed = asyncio.Event()
        async def pump(sid, feed):
            try:
                feed.publish({"type":"snapshot","messages":[]})
                await asyncio.Event().wait()
            finally:
                closed.set()
        instance.pump = mock.AsyncMock(side_effect=pump)
        a, b = instance.stream("abc"), instance.stream("abc")
        await anext(a)
        await anext(b)
        self.assertIn("snapshot", await anext(a))
        self.assertIn("snapshot", await anext(b))
        instance.pump.assert_awaited_once()
        await a.aclose()
        self.assertFalse(closed.is_set())
        await b.aclose()
        self.assertTrue(closed.is_set())
        self.assertEqual(instance.active, {})


class DshManagement(TestCase):
    """Workspaces and chats are changed only through the harness's own registry."""

    BASELINE = {"type": "baseline", "value": {
        "items": [{"workspaceId": "w1", "path": "/srv/alpha", "title": "Alpha", "sessionIds": ["two", "one"]},
                  {"workspaceId": "w2", "path": "/srv/empty", "title": "", "sessionIds": []},
                  {"workspaceId": "../bad", "path": "/srv/x", "title": "x", "sessionIds": []}],
        "archivedSessionIds": ["gone"], "pinnedSessionIds": []}}
    ROWS = [dict(sessionId=sid, updatedAt=1, running=sid == "two", cwd=cwd, blank=sid == "fresh")
            for sid, cwd in (("one", "/srv/alpha"), ("two", "/srv/alpha"), ("gone", "/srv/alpha"),
                             ("loose", "/elsewhere/project"), ("fresh", "/srv/alpha"))]

    def run_op(self, request, answers=None, baseline=BASELINE):
        """Run one bridge request; returns (frame, the gateway calls it made)."""
        calls = []

        def rpc(auth, method, args):
            if method == "session/list":
                return {"items": self.ROWS}
            calls.append((method, args))
            answer = (answers or {}).get(method)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def first(auth, endpoint, args):
            if baseline is None:
                raise ValueError("no registry")
            return baseline

        with mock.patch.object(bridge, "authentication", return_value="test"), \
                mock.patch.object(bridge, "rpc", side_effect=rpc), \
                mock.patch.object(bridge, "stream_first", side_effect=first), \
                redirect_stdout(io.StringIO()) as output:
            bridge.run(request)
        return json.loads(output.getvalue()), calls

    def test_list_follows_the_registry_order_and_hides_archived_chats(self):
        frame, calls = self.run_op({"op": "list"})
        self.assertEqual(calls, [])
        self.assertEqual([row["id"] for row in frame["items"]], ["two", "one", "loose", "fresh"])
        by_id = {row["id"]: row for row in frame["items"]}
        self.assertEqual((by_id["one"]["workspace"], by_id["one"]["workspace_id"], by_id["one"]["managed"]),
                         ("Alpha", "w1", True))
        # A chat outside every workspace keeps its folder grouping and is not offered for change.
        self.assertEqual(by_id["loose"]["workspace"], "project")
        self.assertNotIn("managed", by_id["loose"])
        self.assertNotIn("managed", by_id["fresh"])
        # An empty workspace is listed, an untitled one is named after its folder, a malformed id is dropped.
        self.assertEqual(frame["workspaces"], [dict(id="w1", title="Alpha", path="/srv/alpha"),
                                               dict(id="w2", title="empty", path="/srv/empty")])

    def test_a_harness_without_a_registry_lists_as_before_and_refuses_changes(self):
        frame, _ = self.run_op({"op": "list"}, baseline=None)
        self.assertNotIn("workspaces", frame)
        self.assertEqual(len(frame["items"]), 5)
        frame, calls = self.run_op({"op": "session_create", "workspace": "w1"}, baseline=None)
        self.assertEqual((frame, calls), ({"error": "unmanaged"}, []))

    def test_each_change_names_a_listed_target_and_is_confirmed_by_the_gateway(self):
        frame, calls = self.run_op({"op": "session_create", "workspace": "w1"}, {"session/create": {"sessionId": "made"}})
        self.assertEqual(frame, {"session": "made"})
        self.assertEqual(calls, [("session/create", {"request": {"workspaceId": "w1"}})])
        frame, calls = self.run_op({"op": "workspace_rename", "workspace": "w2", "title": "  New   name "},
                                   {"workspace/rename": {"workspace": {"title": "New name"}}})
        self.assertEqual(calls, [("workspace/rename", {"request": {"workspaceId": "w2", "title": "New name"}})])
        frame, calls = self.run_op({"op": "workspace_delete", "workspace": "w2"}, {"workspace/delete": {"deleted": True}})
        self.assertEqual((frame, calls), ({"deleted": True}, [("workspace/delete", {"request": {"workspaceId": "w2"}})]))
        frame, calls = self.run_op({"op": "session_rename", "session": "one", "title": "改名"},
                                   {"session/rename": {"title": "改名", "seq": 4}})
        self.assertEqual((frame, calls), ({"title": "改名"}, [("session/rename", {"request": {"sessionId": "one", "title": "改名"}})]))
        frame, calls = self.run_op({"op": "session_archive", "session": "one"},
                                   {"workspace/archiveSession": {"archivedSessionIds": ["gone", "one"]}})
        self.assertEqual((frame, calls), ({"archived": True}, [("workspace/archiveSession", {"request": {"sessionId": "one"}})]))
        _, calls = self.run_op({"op": "session_archive", "session": "two", "stop": True},
                               {"workspace/archiveSession": {"archivedSessionIds": ["two"]}})
        self.assertEqual(calls[0][1], {"request": {"sessionId": "two", "stopActivity": True}})
        # Unknown targets never reach the gateway.
        for request, error in (({"op": "workspace_delete", "workspace": "w9"}, "unknown_workspace"),
                               ({"op": "session_create", "workspace": "../bad"}, "unknown_workspace"),
                               ({"op": "session_archive", "session": "nobody"}, "unknown_session"),
                               ({"op": "session_rename", "session": "nobody", "title": "x"}, "unknown_session")):
            self.assertEqual(self.run_op(request), ({"error": error}, []))
        # An answer that does not confirm the change is a failure, not a success.
        for request, answers in (({"op": "workspace_delete", "workspace": "w2"}, {"workspace/delete": {}}),
                                 ({"op": "session_archive", "session": "one"}, {"workspace/archiveSession": {"archivedSessionIds": []}}),
                                 ({"op": "session_create", "workspace": "w1"}, {"session/create": {"sessionId": "../x"}}),
                                 ({"op": "workspace_rename", "workspace": "w1", "title": "a\nb" * 80}, {})):
            with self.assertRaises(ValueError):
                self.run_op(request, answers)

    def test_workspace_folder_is_an_absolute_path_created_on_request_only(self):
        made = {"workspace": {"workspaceId": "w3"}, "created": True}
        with tempfile.TemporaryDirectory() as tmp:
            target = str(Path(tmp) / "new" / "project")
            frame, calls = self.run_op({"op": "workspace_create", "path": target + "/"}, {"workspace/create": made})
            self.assertEqual(frame, {"workspace": "w3", "created": True})
            self.assertEqual(calls, [("workspace/create", {"request": {"path": target}})])
            self.assertFalse(Path(target).exists())
            self.run_op({"op": "workspace_create", "path": target, "create": True}, {"workspace/create": made})
            self.assertTrue(Path(target).is_dir())
            blocked = str(Path(tmp) / "file")
            Path(blocked).write_text("x")
            self.assertEqual(self.run_op({"op": "workspace_create", "path": blocked + "/under", "create": True}),
                             ({"error": "invalid_path"}, []))
        for path in ("relative/dir", "/", "/a/../b", "/a//b", "/a/./b", "/a\x00b", "/" + "x" * 1100, 7, None):
            self.assertEqual(self.run_op({"op": "workspace_create", "path": path, "create": True}),
                             ({"error": "invalid_path"}, []), path)

    def test_gateway_refusals_keep_their_reason_and_nothing_else_leaks(self):
        ok = lambda error: mock.Mock(status=200, read=lambda n: json.dumps(
            {"rpcId": "fixed", "result": {"ok": False, "error": error}}).encode(), getheader=lambda *a: "application/json")
        with mock.patch.object(bridge.uuid, "uuid4", return_value="fixed"), \
                mock.patch.object(bridge.http.client, "HTTPConnection") as conn:
            conn.return_value.getresponse.return_value = ok({"code": "workspace/session-active", "details": {"sessionId": "s"}})
            with self.assertRaises(bridge.Refused) as caught:
                bridge.rpc("auth", "workspace/archiveSession", {})
            self.assertEqual(bridge.REFUSALS[caught.exception.code], "session_active")
            conn.return_value.getresponse.return_value = ok({"code": "internal/secret-path", "message": "/home/u/.key"})
            with self.assertRaises(ValueError) as caught:
                bridge.rpc("auth", "workspace/delete", {})
            self.assertNotIsInstance(caught.exception, bridge.Refused)
            self.assertNotIn(".key", str(caught.exception))

    def test_routes_need_the_owner_the_chat_header_and_well_formed_ids(self):
        with make_app() as client:
            chat = {"x-tmuxweb-dsh": "chat"}
            calls = [("post", "/api/dsh/workspaces", {"path": "/srv/new"}),
                     ("patch", "/api/dsh/workspaces/w1", {"title": "t"}), ("delete", "/api/dsh/workspaces/w1", None),
                     ("post", "/api/dsh/workspaces/w1/sessions", None),
                     ("patch", "/api/dsh/sessions/one", {"title": "t"}), ("delete", "/api/dsh/sessions/one", None)]
            send = lambda method, path, body, headers: client.request(method.upper(), path, headers=headers,
                                                                      **({"json": body} if body is not None else {}))
            for method, path, body in calls:
                self.assertEqual(send(method, path, body, chat).status_code, 401, path)
            client.post("/login", data={"password": PASSWORD})
            plugin = client.app.state.plugins.loaded["dsh"]
            seen = []

            async def call(data):
                seen.append(data)
                if data["op"] == "list":
                    return {"host": "Robo", "items": [], "workspaces": []}
                if data.get("session") == "busy":
                    raise __import__("fastapi").HTTPException(423, "这个对话还在运行")
                return {"workspace_create": {"workspace": "w3", "created": True}, "session_create": {"session": "made"},
                        "workspace_delete": {"deleted": True}, "session_archive": {"archived": True}}.get(data["op"], {"title": "t"})
            plugin.call = call
            for method, path, body in calls:
                self.assertEqual(send(method, path, body, {}).status_code, 403, path)
                self.assertEqual(send(method, path, body, dict(chat, origin="https://another.test")).status_code, 403, path)
            self.assertEqual(seen, [])
            made = send("post", "/api/dsh/workspaces/w1/sessions", None, chat)
            self.assertEqual((made.status_code, made.json()), (201, {"session": "made", "pane": "dsh:made"}))
            # The directory is read again right after a change, so the sidebar's next read is current.
            self.assertEqual([c["op"] for c in seen], ["session_create", "list"])
            self.assertEqual(send("post", "/api/dsh/workspaces", {"path": " /srv/new "}, chat).json()["workspace"], "w3")
            self.assertEqual(seen[-2], {"op": "workspace_create", "path": "/srv/new", "create": True})
            self.assertEqual(send("delete", "/api/dsh/sessions/one?stop=1", None, chat).json(), {"archived": True})
            self.assertTrue(seen[-2]["stop"])
            self.assertEqual(send("delete", "/api/dsh/sessions/busy", None, chat).status_code, 423)
            before = len(seen)
            for method, path, body in (("delete", "/api/dsh/workspaces/..%2Fx", None), ("patch", "/api/dsh/workspaces/w1", {"title": ""}),
                                       ("patch", "/api/dsh/sessions/one", {"title": "x" * 121}), ("post", "/api/dsh/workspaces", {"path": "/"}),
                                       ("post", "/api/dsh/workspaces/-bad/sessions", None), ("patch", "/api/dsh/sessions/one", {"title": "   "})):
                self.assertIn(send(method, path, body, chat).status_code, (404, 422), path)
            self.assertEqual(len(seen), before)
            client.post("/api/plugins/dsh/disable")
            self.assertEqual(send("delete", "/api/dsh/workspaces/w1", None, chat).status_code, 404)

    def test_directory_lists_empty_workspaces_and_places_new_chats(self):
        with make_app() as client, tempfile.TemporaryDirectory() as tmp:
            client.post("/login", data={"password": PASSWORD})
            root = Path(tmp)
            (root / ".config").mkdir()
            (root / ".config/dsh-auth.env").touch(mode=0o600)
            plugin = client.app.state.plugins.loaded["dsh"]
            plugin.call = mock.AsyncMock(return_value={"host": "Robo", "workspaces": [
                {"id": "w1", "title": "Alpha", "path": "/srv/alpha"}, {"id": "../x", "title": "bad", "path": "/"}],
                "items": [{"id": "fresh", "title": "New", "blank": True, "updated": 1, "running": False,
                           "workspace": "Alpha", "workspace_id": "w1", "managed": True},
                          {"id": "loosedraft", "title": "New", "blank": True, "updated": 1, "running": False}]})
            with mock.patch("pathlib.Path.home", return_value=root):
                local = client.get("/api/hosts").json()["hosts"][0]
            # No chat has a message yet, but the workspace is there to add to.
            self.assertEqual(local["chat_sessions"], [])
            self.assertEqual(local["dsh_workspaces"], [{"id": "w1", "title": "Alpha", "path": "/srv/alpha"}])
            self.assertEqual(local["dsh_new"], [{"id": "dsh:fresh", "workspace_id": "w1"}])
            self.assertEqual(local["dsh_drafts"], ["dsh:fresh", "dsh:loosedraft"])


class DshProgressAndModels(TestCase):
    """What a chat is doing comes from its own events; a model is chosen through its catalog."""

    @staticmethod
    def event(seq, kind, **data):
        return {"type": "event", "event": {"seq": seq, "type": kind, "time": 1000 + seq, "data": data}}

    def test_steps_are_named_after_the_tool_and_its_stated_purpose(self):
        call = lambda name, **args: bridge.activity(self.event(7, "tool/call", name=name, arguments=json.dumps(args)))
        self.assertEqual(call("bash", command="make -j8", description="再次运行动态参数名 JNI")["text"], "运行命令 再次运行动态参数名 JNI")
        self.assertEqual(call("bash", command="ls\n  -la")["text"], "运行命令 ls -la")
        self.assertEqual(call("write", file_path="/a/b.c", content="x" * 9000)["text"], "写入文件 /a/b.c")
        self.assertEqual(call("mystery_tool", secret="x")["text"], "调用工具 mystery_tool")
        self.assertLessEqual(len(call("bash", description="长" * 900)["text"]), 170)
        self.assertEqual(bridge.activity(self.event(8, "tool/call", name="bash", arguments="{broken"))["text"], "运行命令")
        failed = bridge.activity(self.event(9, "tool/result", message={"isError": True, "content": [{"text": "secret output"}]}))
        self.assertEqual((failed["failed"], failed["role"]), (True, "activity"))
        self.assertNotIn("secret", json.dumps(failed))
        self.assertIsNone(bridge.activity(self.event(9, "tool/result", message={"isError": False})))
        self.assertIsNone(bridge.activity(self.event(9, "step/start")))

    def test_running_state_follows_turn_events(self):
        progress = bridge.Progress()
        self.assertEqual(progress.frame(), {"type": "state", "running": False, "since": None, "label": ""})
        progress.feed(self.event(1, "turn/start", turn=1))
        self.assertEqual(progress.frame(), {"type": "state", "running": True, "since": 1001, "label": ""})
        progress.feed(self.event(2, "tool/call", name="bash", arguments='{"description":"打印 NEON 失败上下文"}'))
        self.assertEqual(progress.frame()["label"], "运行命令 打印 NEON 失败上下文")
        progress.feed(self.event(3, "tool/result", message={"isError": False}))
        self.assertEqual((progress.frame()["running"], progress.frame()["label"]), (True, ""))
        progress.feed(self.event(4, "turn/end", turn=1, reason={"kind": "completed"}))
        self.assertEqual(progress.frame(), {"type": "state", "running": False, "since": None, "label": ""})
        # A window that starts mid-turn takes the directory's word until an event says otherwise.
        self.assertTrue(bridge.Progress(True).frame()["running"])

    def test_late_subscriber_gets_the_current_state_after_the_history(self):
        feed = Feed()
        feed.publish({"type": "snapshot", "messages": [{"seq": 1, "role": "user", "text": "hi"}]})
        feed.publish({"type": "state", "running": True, "since": 5, "label": "运行命令 x"})
        self.assertEqual(feed.state["label"], "运行命令 x")
        queue = asyncio.Queue(maxsize=2)
        feed.listeners.add(queue)
        for seq in range(2, 6):
            feed.publish({"type": "message", "message": {"seq": seq, "role": "activity", "text": "step"}})
        frames = [queue.get_nowait() for _ in range(queue.qsize())]
        self.assertEqual([frame["type"] for frame in frames][-2:], ["snapshot", "state"])

    def test_model_choice_must_be_in_the_catalog_and_be_confirmed(self):
        catalog = {"default": {"provider": "a", "model": "m1"}, "groups": [
            {"id": "a", "name": "A", "models": [{"id": "m1", "name": "M1"}, {"id": "m2", "name": "M2"}]},
            {"id": "empty", "name": "E", "models": []}]}
        row = dict(id="one", running=False, model={"lastUsed": {"provider": "a", "model": "m1"}, "next": {"provider": "a", "model": "m2"}})

        def run(request, selected=None):
            calls = []

            def rpc(auth, method, args):
                calls.append((method, args))
                return catalog if method == "session/modelCatalog" else {"selected": selected}
            with mock.patch.object(bridge, "authentication", return_value="test"), \
                    mock.patch.object(bridge, "catalog", return_value=[row, dict(id="new", running=False, model={"lastUsed": None, "next": None})]), \
                    mock.patch.object(bridge, "rpc", side_effect=rpc), redirect_stdout(io.StringIO()) as output:
                bridge.run(request)
            return json.loads(output.getvalue()), calls

        frame, _ = run({"op": "models", "session": "one"})
        self.assertEqual(frame, {"groups": [{"provider": "a", "models": ["m1", "m2"]}], "current": "m2", "current_provider": "a"})
        self.assertEqual(run({"op": "models", "session": "new"})[0]["current"], "m1")
        frame, calls = run({"op": "model", "session": "one", "provider": "a", "model": "m1"}, {"provider": "a", "model": "m1"})
        self.assertEqual(frame["current"], "m1")
        self.assertEqual(calls[-1], ("session/selectModel", {"request": {"sessionId": "one", "provider": "a", "model": "m1"}}))
        frame, calls = run({"op": "model", "session": "one", "provider": "a", "model": "m9"})
        self.assertEqual(frame, {"error": "unknown_model"})
        self.assertEqual([c[0] for c in calls], ["session/modelCatalog"])
        with self.assertRaises(ValueError):
            run({"op": "model", "session": "one", "provider": "a", "model": "m1"}, {"provider": "a", "model": "m2"})

    def test_slash_lists_the_harness_commands_and_runs_them_natively(self):
        from plugins.dsh import bridge
        listed = [{"name": "compact", "description": "x"}, {"name": "goal", "input": {"hint": "<o>"}}, {"name": "Bad Name"}, "junk"]

        def run(request, executed={"commandId": "c1", "result": {"kind": "success", "text": "done"}}, skills={"skills": [{"name": "pdf-tools"}, {"name": "../x"}]}):
            calls = []

            def rpc(auth, method, args, timeout=8, optional=False):
                calls.append((method, args))
                if method == "skills/list" and skills is None:
                    raise ValueError("gateway rejected request")
                return {"commands/list": listed, "skills/list": skills, "commands/execute": executed,
                        "session/prompt": {"accepted": True}}[method]
            with mock.patch.object(bridge, "authentication", return_value="test"), \
                    mock.patch.object(bridge, "catalog", return_value=[dict(id="one", running=False)]), \
                    mock.patch.object(bridge, "rpc", side_effect=rpc), redirect_stdout(io.StringIO()) as output:
                bridge.run(dict(request, session="one"))
            return json.loads(output.getvalue()), calls

        self.assertEqual(run({"op": "commands"})[0], {"commands": ["compact", "goal"], "skills": ["pdf-tools"]})
        self.assertEqual(run({"op": "commands"}, skills=None)[0], {"commands": ["compact", "goal"], "skills": []})
        prompt = {"op": "prompt", "id": str(uuid4())}
        frame, calls = run(dict(prompt, text="/goal ship it \n"))
        self.assertEqual(frame, {"accepted": True, "command": "goal", "ok": True, "note": "done"})
        self.assertEqual(calls[-1], ("commands/execute", {"agentId": "one", "line": "/goal ship it", "submittedAttachments": []}))
        self.assertFalse(run(dict(prompt, text="/goal"), {"commandId": "c", "result": {"kind": "error", "text": "no"}})[0]["ok"])
        # Not one of its commands (a skill, a path): the text goes to the model as an ordinary message.
        for text in ("/pdf-tools 合并", "/tmp/a.log 是什么", "/goalie", " /goal"):
            frame, calls = run(dict(prompt, text=text))
            self.assertEqual(frame, {"accepted": True})
            self.assertEqual(calls[-1][0], "session/prompt")
            self.assertNotIn("commands/execute", [c[0] for c in calls])
        # The harness dropped the command between listing and running: still an ordinary message.
        self.assertEqual(run(dict(prompt, text="/goal"), None)[1][-1][0], "session/prompt")
        with self.assertRaises(ValueError):
            run(dict(prompt, text="/goal"), {"commandId": "c", "result": {"kind": "odd"}})

    def test_command_route_is_for_the_owner(self):
        with make_app() as client:
            self.assertEqual(client.get("/api/dsh/sessions/one/commands").status_code, 401)
            client.post("/login", data={"password": PASSWORD})
            plugin = client.app.state.plugins.loaded["dsh"]
            plugin.call = mock.AsyncMock(return_value={"commands": ["goal"], "skills": ["pdf"]})
            self.assertEqual(client.get("/api/dsh/sessions/one/commands").json(), {"provider": "dsh", "commands": ["goal"], "skills": ["pdf"]})
            plugin.call.assert_called_with({"op": "commands", "session": "one"})

    def test_model_routes(self):
        with make_app() as client:
            self.assertEqual(client.get("/api/dsh/sessions/one/models").status_code, 401)
            client.post("/login", data={"password": PASSWORD})
            plugin = client.app.state.plugins.loaded["dsh"]
            plugin.call = mock.AsyncMock(return_value={"groups": [{"provider": "a", "models": ["m1"]}], "current": "m1", "current_provider": "a"})
            listed = client.get("/api/dsh/sessions/one/models").json()
            self.assertEqual((listed["current"], listed["provider"], listed["presets"]), ("m1", "dsh", []))
            body = {"provider": "a", "model": "m1"}
            self.assertEqual(client.post("/api/dsh/sessions/one/model", json=body).status_code, 403)
            done = client.post("/api/dsh/sessions/one/model", json=body, headers={"x-tmuxweb-dsh": "chat"})
            self.assertEqual(done.json()["current"], "m1")
            plugin.call.assert_called_with({"op": "model", "session": "one", "provider": "a", "model": "m1"})
            self.assertEqual(client.post("/api/dsh/sessions/one/model", json={"provider": "", "model": "m1"},
                                         headers={"x-tmuxweb-dsh": "chat"}).status_code, 422)


class DshAsPeer(TestCase):
    """A chat is numbered, listed, remembered and addressed like any other agent."""

    ITEMS = {"host": "Robo", "items": [
        {"id": "one", "title": "Native Chat", "updated": 1, "running": False},
        {"id": "busy", "title": "Busy Chat", "updated": 1, "running": True},
        {"id": "draft", "title": "New", "blank": True, "updated": 1, "running": False}]}

    def app(self, stack):
        client = stack.enter_context(make_app())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (root / ".config").mkdir()
        (root / ".config/dsh-auth.env").touch(mode=0o600)
        stack.enter_context(mock.patch("pathlib.Path.home", return_value=root))
        client.post("/login", data={"password": PASSWORD})
        plugin = client.app.state.plugins.loaded["dsh"]
        sent = []

        async def call(data):
            if data["op"] == "list":
                return self.ITEMS
            sent.append(data)
            return {"accepted": True}
        plugin.call = call
        return client, plugin, sent

    def test_chats_get_numbers_and_can_be_remembered(self):
        with ExitStack() as stack:
            client, plugin, _ = self.app(stack)
            chats = client.get("/api/hosts").json()["hosts"][0]["chat_sessions"]
            numbers = {chat["id"]: chat["number"] for chat in chats}
            self.assertEqual(set(numbers), {"dsh:one", "dsh:busy"})
            self.assertEqual(len(set(numbers.values())), 2)
            # the number is stable across reads
            again = client.get("/api/hosts").json()["hosts"][0]["chat_sessions"]
            self.assertEqual({chat["id"]: chat["number"] for chat in again}, numbers)
            self.assertEqual(client.post("/api/home/recent", json={"pane": "dsh:one"}).status_code, 202)
            recent = client.get("/api/home/recent").json()["recent"]
            self.assertEqual([(row["pane"], row["number"]) for row in recent], [("dsh:one", numbers["dsh:one"])])
            self.assertEqual(client.post("/api/home/recent", json={"pane": "dsh:../x y"}).status_code, 422)
            peers = {peer["id"]: peer for peer in client.get("/api/relay/peers").json()["peers"]}
            self.assertEqual(peers["dsh:one"]["handle"], "#%d" % numbers["dsh:one"])
            self.assertEqual((peers["dsh:one"]["provider"], peers["dsh:busy"]["status"]), ("dsh", "working"))
            self.assertNotIn("dsh:draft", peers)

    def test_a_message_to_its_number_is_sent_through_the_harness(self):
        with ExitStack() as stack:
            client, plugin, sent = self.app(stack)
            number = client.get("/api/hosts").json()["hosts"][0]["chat_sessions"][0]["number"]
            done = client.post("/api/relay/message", json={"target": "#%d" % number, "text": "请看一下 NEON"})
            self.assertEqual(done.status_code, 200, done.text)
            self.assertEqual((done.json()["pane"], done.json()["submitted"], done.json()["host"]), ("dsh:one", True, "Robo"))
            self.assertEqual([(m["op"], m["session"], m["text"]) for m in sent], [("prompt", "one", "请看一下 NEON")])
            self.assertEqual(len(sent[0]["id"]), 36)
            # No draft box and no screen to watch: paste-only and delegated returns are refused, nothing is sent.
            for extra in ({"submit": False}, {"delegate": True, "caller": "dsh:busy"}):
                refused = client.post("/api/relay/message", json={"target": "dsh:one", "text": "x", **extra})
                self.assertEqual(refused.status_code, 422, refused.text)
            self.assertEqual(client.post("/api/relay/message", json={"target": "dsh:gone", "text": "x"}).status_code, 404)
            self.assertEqual(len(sent), 1)

            async def refuse(data):
                if data["op"] == "list":
                    return self.ITEMS
                raise HTTPException(502, "dsh 未确认响应，请检查连接和对话记录")
            plugin.call = refuse
            failed = client.post("/api/relay/message", json={"target": "dsh:one", "text": "x"})
            self.assertEqual((failed.status_code, failed.json()["detail"]), (503, "dsh 未确认响应，请检查连接和对话记录"))

    def ask(self, frames, timeout=5):
        """Run plugin.ask against a scripted event stream; returns (reply or exception, prompts sent)."""
        plugin, sent = Dsh.__new__(Dsh), []
        plugin.directory = "x"
        plugin.items = self.ITEMS["items"]

        async def catalog():
            return plugin.items

        async def call(data):
            sent.append(data)
        plugin.catalog, plugin.call = catalog, call
        queue = list(frames)

        @asynccontextmanager
        async def worker(directory, data, file=None):
            self.assertEqual(data, {"op": "follow", "session": "one"})
            yield object()

        async def receive(reader, timeout):
            if not queue:
                raise asyncio.TimeoutError
            return queue.pop(0)

        async def run():
            with mock.patch("plugins.dsh.plugin.worker", worker), mock.patch("plugins.dsh.plugin.receive", receive):
                try:
                    return await plugin.ask("one", "问题", timeout)
                except (TimeoutError, HTTPException) as exc:
                    return exc
        return asyncio.run(run()), sent

    def test_ask_returns_the_reply_of_the_turn_it_started(self):
        message = lambda seq, role, text: {"type": "message", "message": {"seq": seq, "role": role, "text": text}}
        state = lambda running: {"type": "state", "running": running, "since": None, "label": ""}
        reply, sent = self.ask([
            {"type": "ping"}, {"type": "snapshot", "messages": [{"seq": 4, "role": "assistant", "text": "旧回答"}]},
            state(False),                                   # the state of the turn before ours: not an answer
            message(5, "user", "问题"), state(True), message(6, "activity", "运行命令 x"),
            message(7, "assistant", "中间说明"), message(8, "assistant", "最终回答"), state(False)])
        self.assertEqual(reply, "最终回答")
        self.assertEqual([(m["op"], m["session"], m["text"]) for m in sent], [("prompt", "one", "问题")])
        # a turn that ends without text answers with nothing rather than an older message
        self.assertEqual(self.ask([{"type": "snapshot", "messages": [{"seq": 4, "role": "assistant", "text": "旧"}]},
                                   state(True), state(False)])[0], "")
        timed_out, _ = self.ask([{"type": "snapshot", "messages": []}, state(True)])
        self.assertIsInstance(timed_out, TimeoutError)
        offline, _ = self.ask([{"type": "snapshot", "messages": []}, {"type": "offline"}])
        self.assertEqual(offline.status_code, 502)
        plugin_items = self.ITEMS["items"]
        with mock.patch.object(self, "ITEMS", {"items": [dict(plugin_items[0], running=True)]}):
            busy, sent = self.ask([])
        self.assertEqual((busy.status_code, sent), (409, []))

    def test_ask_route_answers_with_the_reply(self):
        with ExitStack() as stack:
            client, plugin, _ = self.app(stack)
            asked = []

            async def ask(sid, text, timeout):
                asked.append((sid, text, timeout))
                if "慢" in text:
                    raise TimeoutError("dsh 对话没有在限定时间内答完")
                return "答案"
            plugin.ask = ask
            done = client.post("/api/relay/ask", json={"target": "dsh:one", "question": "几点了", "timeout": 30, "source": "mcp"})
            self.assertEqual(done.status_code, 200, done.text)
            self.assertEqual((done.json()["reply"], done.json()["pane"], done.json()["provider"]), ("答案", "dsh:one", "dsh"))
            self.assertEqual(asked, [("one", "[TMUXWEB_RELAY · mcp]\n几点了", 30)])
            slow = client.post("/api/relay/ask", json={"target": "dsh:one", "question": "慢慢来", "timeout": 30})
            self.assertEqual(slow.status_code, 504)
