import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

from tmuxweb import agent_catalog, launch_trust


class LaunchTrustTests(unittest.TestCase):
    def test_both_transports_exec_in_the_selected_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "chat.1 '中文;"
            work.mkdir()
            code = "import json,os,sys; print(json.dumps([os.getenv('KIMI_CODE_TRUST_WORKSPACE'),sys.argv[1:]]))"
            env = dict(os.environ, HOME=tmp)
            for remote in (False, True):
                for selected, expected in ((work, "1"), (root, None)):
                    shell = agent_catalog.session_shell([sys.executable, "-c", code, "a;echo x"], False,
                                                        "kimi", str(selected), remote=remote)
                    result = subprocess.run(shell, shell=True, cwd=work, env=env, capture_output=True, check=True)
                    self.assertEqual(json.loads(result.stdout), [expected, ["a;echo x"]])

    def test_node_wide_admin_required_by_federated_launch(self):
        from tests.test_federation import make_client
        client, _, grants = make_client()
        client.post("/login", data={"password":"unit-test-admin-password"})
        client.post("/api/fed/policy", json={"admin":True})
        installed = [{"name":"codex", "label":"Codex", "path":"/fixture/codex"}]
        with tempfile.TemporaryDirectory() as project, mock.patch.object(agent_catalog, "probe_local", return_value=installed):
            for scopes, panes, status in ((["view"], "all", 403), (["view","admin"], ["%4"], 403),
                                         (["view","admin"], "all", 201)):
                token = grants.issue("launch-test", scopes, panes, 600)["token"]
                resp = client.post("/api/fed/harness-sessions", headers={"Authorization":"Bearer "+token},
                                   json={"agent":"codex","name":"fixture","path":project,
                                         "full_access":True,"trust_workspace":True})
                self.assertEqual(resp.status_code, status, resp.text)

    def test_codex_directory_table_roundtrips(self):
        with tempfile.TemporaryDirectory(prefix='tw.a "中') as tmp:
            with mock.patch.object(Path, "cwd", return_value=Path(tmp)):
                cmd = launch_trust.prepare("codex", tmp, ["codex", "--model", "fixture"])
            self.assertEqual(tomllib.loads(cmd[2]), {"projects": {tmp: {"trust_level": "trusted"}}})
            self.assertEqual(cmd[3:], ["--model", "fixture"])

    def test_claude_concurrent_bot_chats_preserve_profile(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=tmp):
            config = Path(tmp) / ".claude.json"
            config.write_text('{"model":"fixture","projects":{"/old":{"other":true}}}')
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(launch_trust.trust_claude, (Path(tmp) / str(n) for n in range(8))))
            data = json.loads(config.read_text())
            self.assertEqual(data["model"], "fixture")
            self.assertEqual(data["projects"].pop("/old"), {"other": True})
            self.assertEqual(set(data["projects"]), {str(Path(tmp)/str(n)) for n in range(8)})
            self.assertTrue(all(v == {"hasTrustDialogAccepted": True} for v in data["projects"].values()))
            config.write_text("broken")
            with self.assertRaises(ValueError):
                launch_trust.trust_claude(Path(tmp)/"other")
            self.assertEqual(config.read_text(), "broken")
