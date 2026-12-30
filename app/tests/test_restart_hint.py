"""Restart notices follow actual settings changes and assistant launches."""
import json
import os
import subprocess
import time
from unittest.mock import patch

import test_harnesses
from aikb_app import first_steps, memory_store, platform_dirs, restart_hint


class Restart(test_harnesses.Base):
    def waiting(self):
        return self.owner.restart_hints()["waiting"]

    def test_connect_again_dismiss_and_disconnect(self):
        self.assertEqual(self.connect("opencode")["status"], "ok")
        before = self.waiting()
        self.assertEqual([row["name"] for row in before], ["OpenCode"])
        self.assertIn("connected already", self.connect("opencode")["message"])
        self.assertEqual(self.waiting(), before)
        self.assertEqual(self.owner.restart_dismiss(before)["waiting"], [])
        self.connect("opencode")
        self.assertEqual(self.waiting(), [])
        self.owner.harness_disconnect("opencode")
        self.connect("opencode")
        self.assertTrue(self.waiting())
        self.assertEqual(self.owner.harness_disconnect("opencode")["status"], "ok")
        self.assertEqual(self.waiting(), [])

    def test_a_full_disk_does_not_fail_connect(self):
        with patch.object(first_steps, "_write", side_effect=OSError(28, "full")):
            self.assertEqual(self.connect("opencode")["status"], "ok")
        self.assertEqual(self.waiting(), [])

    def request(self, server, method):
        msg = dict(jsonrpc="2.0", id=1, method=method)
        if method == "tools/list":
            msg["params"] = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                                       "io.modelcontextprotocol/clientCapabilities": {}}}
        server.stdin.write(json.dumps(msg) + "\n")
        server.stdin.flush()
        return json.loads(server.stdout.readline())["result"]

    def server(self, assistant, *args):
        server = subprocess.Popen([*platform_dirs.mcp_command(assistant), *args],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env={**os.environ, "PYTHONPATH": str(test_harnesses.APP)}, text=True)
        self.addCleanup(server.__exit__, None, None, None)
        self.addCleanup(server.kill)
        return server

    def test_tools_list_only_clears_for_a_new_server_in_the_right_place(self):
        workspace = self.home / "workspace"
        memory_store.create_workspace(workspace)
        platform_dirs.save_config({"workspace": str(workspace)})
        old = self.server("opencode")
        self.request(old, "ping")
        self.connect("opencode")
        before = self.waiting()
        self.assertTrue(before)
        with patch.dict(os.environ, {"PYTHONPATH": str(test_harnesses.APP)}):
            self.assertEqual(self.owner.harness_check("opencode")["status"], "ok")
        self.assertEqual(self.waiting(), before)
        self.assertIn("tools", self.request(old, "tools/list"))
        old.stdin.close()
        self.assertEqual(old.wait(timeout=15), 0)
        self.assertEqual(self.waiting(), before)

        with patch.object(self.owner.computer, "place", "Ubuntu", create=True):
            restart_hint.changed(self.owner.computer, "opencode")
        self.assertIn("tools", self.request(self.server("opencode", "--wsl-place", "Ubuntu"), "tools/list"))
        self.wait_for_hints(before)
        new = self.server("opencode")
        self.assertIn("tools", self.request(new, "tools/list"))
        new.stdin.close()
        self.assertEqual(new.wait(timeout=15), 0)
        self.wait_for_hints([])

    def wait_for_hints(self, expected):
        deadline = time.monotonic() + 5
        while self.waiting() != expected and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertEqual(self.waiting(), expected)
