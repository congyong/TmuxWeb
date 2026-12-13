import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.test_federation import FakeTmux, federation_app, memory_stores
from tmuxweb import bot_home


class WorkspaceTmux(FakeTmux):
    def transcript(self, pane_id, limit=200, refresh=False, pane=None):
        self.validate_pane(pane_id)
        return {"provider":"codex","session_id":"fixture-chat","mtime":1,
                "messages":[{"role":"assistant","text":"欢迎"}]}

    def create_session(self, name, path, command, create_dir, keep_open, *, in_session, bot, chat_title):
        pid = "%" + str(20 + len(self.created))
        self.created.append(pid)
        self.panes.append(dict(self.panes[0], id=pid, session=in_session or name, path=path,
                               bot_chat=bot["id"] + "/" + Path(path).name))
        return {"session": in_session or name, "pane_id": pid, "path": path}


class BotShareTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, {"TMUXWEB_BOTS_DIR": tmp.name}))
        self.enterContext(patch("tmuxweb.agent_catalog.probe_local", return_value=[{"name":"codex","path":"/fixture/codex"}]))
        self.bot = bot_home.create("Demo", "codex")
        self.backend = WorkspaceTmux()
        app = federation_app(self.backend, *memory_stores())
        self.owner, self.guest = TestClient(app), TestClient(app)
        self.owner.post("/login", data={"password":"unit-test-admin-password"})
        self.invite = "/api/hosts/localhost/bots/" + self.bot["id"] + "/share-link"

    def test_scoped_grants_and_documents(self):
        self.assertEqual(self.guest.post(self.invite, json={}).status_code, 401)
        page = self.owner.post(self.invite, json={"password":"guest"}).json()["url"]
        endpoint = page + "/api/bot"
        def call(action, **args):
            return self.guest.post(endpoint, json=dict(action=action, **args))
        self.assertEqual(call("list").status_code,401)
        self.guest.post(page+"/login",data={"password":"guest"})
        self.assertEqual(call("list").json()["chats"],[])
        for kind in ("soul","user","memory"):
            draft = call("document", kind=kind).json()
            self.assertEqual(call("save",kind=kind,revision=draft["revision"],content="changed").status_code,200)
            self.assertEqual(call("save",kind=kind,revision=draft["revision"],content="stale").status_code,409)
            self.assertEqual(bot_home.document(self.bot["id"],kind)["content"],"changed")
        chat = "1"*24
        self.assertEqual(call("create",chat=chat).status_code,200)
        self.assertEqual(call("create",chat=chat).status_code,200)
        self.assertEqual(len(self.backend.created),1)
        self.assertEqual(call("list").json()["chats"][0]["chat"],chat)
        self.assertEqual(call("history",chat=chat).status_code,200)
        self.assertEqual(call("send",chat=chat,content="hello").status_code,200)
        self.assertEqual(self.backend.sent,[("%20","hello",True)])
        self.assertEqual(call("send",chat="2"*24,content="hello").status_code,404)
        self.assertEqual(call("create",chat=chat,host="localhost").status_code,422)
        self.assertEqual(self.guest.post(page+"/api/input",json={"text":"hello","submit":True}).status_code,404)
        item, = self.owner.get("/api/shares").json()["shares"]
        manage = "/api/shares/"+item["id"]
        self.owner.put(manage+"/permissions",json={"allow_input":False,"allow_model_switch":False,"allow_terminal":False})
        for action in ("save","create","send","remove","rename","interrupt","model"):
            self.assertEqual(call(action).status_code,403)
        self.assertEqual(call("document",kind="user").status_code,200)
        self.owner.put(manage+"/password",json={"password":"different"})
        self.assertEqual(call("list").status_code,401)
        self.owner.post(manage+"/stop")
        self.assertEqual(call("history",chat=chat).status_code,410)

    def test_collaborator_manages_own_chats_and_cannot_remove_bot(self):
        page = self.owner.post(self.invite, json={}).json()["url"]
        def call(action, **args):
            return self.guest.post(page+"/api/bot", json=dict(action=action, **args))
        first, second = "1"*24, "2"*24
        for chat in [first, second]:
            self.assertEqual(call("create",chat=chat).status_code,200)
        self.assertEqual(call("rename",chat=first,content="周报").status_code,200)
        self.assertEqual(call("list").json()["chats"][0]["name"],"周报")
        self.assertEqual(call("interrupt",chat=first).status_code,200)
        self.assertEqual(call("remove",chat=first,confirm_chat=second).status_code,422)
        self.assertEqual(call("remove",chat=first,confirm_chat=first).status_code,200)
        self.assertEqual([r["chat"] for r in call("list").json()["chats"]],[second])
        self.assertEqual(call("history",chat=first).status_code,404)
        self.assertEqual(call("delete_bot").status_code,422)
        self.assertEqual(self.guest.delete(self.invite.rsplit("/",1)[0]).status_code,401)
        self.assertEqual(bot_home.get(self.bot["id"]),self.bot)

    def test_recreated_and_foreign_bots(self):
        page = self.owner.post(self.invite,json={}).json()["url"]
        other = bot_home.create("Other","codex")
        self.backend.panes[0]["bot_chat"] = other["id"] + "/" + "c"*24
        for action in ("send","history","remove","rename","models","model","interrupt"):
            self.assertEqual(self.guest.post(page+"/api/bot",json={"action":action,"chat":"c"*24}).status_code,404)
        bot_home.archive(self.backend,self.bot["id"])
        bot_home.create("Demo","codex")
        self.assertEqual(self.guest.post(page+"/api/bot",json={"action":"list"}).status_code,410)
