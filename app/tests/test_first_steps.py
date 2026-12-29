"""From an empty folder to an assistant that finds a memory, in a real browser and with a real connector process."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import first_steps, harnesses, memory_store as ms, new_workspace, platform_dirs as pd
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
import test_connect_window
import test_upgrade_window
import test_window

SECRET_WORDS = "purple giraffe"


class FirstSteps(test_upgrade_window.Browser, unittest.TestCase):
    until, see = test_connect_window.Connect.until, test_connect_window.Connect.see

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.env = {"AIKB_APP_HOME": str(self.base / "app"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        env = unittest.mock.patch.dict(os.environ, self.env)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(ms._stores.clear)
        self.a = self.base / "a"
        self.a.mkdir()
        self.assertIsNone(new_workspace.prepare(self.a))

    def backend(self):
        back = Aikb2PreviewBackend(self.a, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        return back

    def mcp(self, assistant, *calls):
        """What an app does: start the connector, shake hands, list the tools, then call them."""
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        lines += [{"jsonrpc": "2.0", "id": 3 + i, "method": "tools/call", "params": {"name": name, "arguments": args}} for i, (name, args) in enumerate(calls)]
        done = subprocess.run([sys.executable, "-B", "-W", "ignore", "-m", "aikb_app.m1.mcp_adapter", "--workspace", str(self.a), "--staging", str(pd.staging_dir()), "--assistant", assistant],
                              input="".join(json.dumps(line) + "\n" for line in lines), capture_output=True, text=True, encoding="utf-8", timeout=60,
                              cwd=Path(__file__).resolve().parents[1])
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(len(answers), 2 + len(calls), done.stderr)
        return [one["result"]["content"][0]["text"] for one in answers[2:]]

    def test_only_a_real_search_counts_and_no_words_are_kept(self):
        back = self.backend()
        ms.add(self.a, "personal", SECRET_WORDS + " likes tea")
        back.set_assistant_access("codex", "read-only", ["personal"])
        self.mcp("codex")
        self.mcp("codex", ("aikb_access_status", {}))
        self.assertIn("giraffe", str(back.mcp_test_call("codex", "aikb_search", {"query": "giraffe"})))
        self.assertEqual(first_steps.last_used(self.a), {})
        self.assertIn("giraffe", self.mcp("codex", ("aikb_search", {"query": "giraffe"}))[0])
        self.assertEqual(first_steps.last_used(self.a)["codex"]["found"], True)
        self.mcp("claude-code", ("aikb_search", {"query": "giraffe"}))  # may read nothing
        self.assertNotIn("found", [k for k, v in first_steps.last_used(self.a).get("claude-code", {}).items() if v is True])
        kept = b"".join(p.read_bytes() for p in first_steps._folder(self.a).iterdir())
        for word in (b"giraffe", b"purple", b"tea"):
            self.assertNotIn(word, kept)
        self.assertEqual([p for p in self.a.rglob("*") if "used-" in p.name], [])

    def test_a_full_disk_does_not_fail_a_search(self):
        with unittest.mock.patch.object(first_steps, "_write", side_effect=OSError(28, "full")):
            first_steps.searched(self.a, "codex", "\n[1] x")
        blocked = first_steps._folder(self.a)
        for p in blocked.iterdir():
            p.unlink()
        blocked.rmdir()
        blocked.write_text("in the way")
        ms.add(self.a, "personal", "Tea")
        self.backend().set_assistant_access("codex", "read-only", ["personal"])
        self.assertIn("Tea", self.mcp("codex", ("aikb_search", {"query": "tea"}))[0])

    def test_not_for_an_aikb_that_was_there(self):
        b = self.base / "b"
        ms.create_workspace(b)
        self.assertIsNone(first_steps.look(b))
        self.assertEqual(first_steps.look(self.a), {"local": False})

    @unittest.skipUnless(test_window._find_chrome(), "no browser")
    def test_from_empty_to_a_first_answer(self):
        back = self.backend()
        state = ["not_connected"]
        back.harness_list = lambda place=None: {"status": "ok", "harnesses": [{"id": "codex", "name": "Codex", "state": state[0], "can_connect": True}]}
        self.browse(Aikb2JsBridge(back), "window.html")
        now = lambda text: self.until(f"(document.querySelector('#first-steps li.now') || {{innerText: ''}}).innerText.includes({json.dumps(text)})")
        press = lambda text: self.cdp.eval(f"[...document.querySelectorAll('button')].find(b => b.textContent === {json.dumps(text)}).click()")
        memories = "[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Memories')).click()"
        now("Save something")
        self.picture("steps-1")
        press("Add a memory")
        self.until("Boolean(document.querySelector('textarea'))")
        ms.add(self.a, "personal", "Tea")
        self.cdp.eval(memories)
        now("Connect an app")
        press("Choose an app")
        self.until("Boolean(document.getElementById('harnesses'))")
        state[0] = "connected"
        self.cdp.eval("location.reload()")
        now("Choose what it may read")
        back.set_assistant_access("codex", "read-only", ["work"])
        self.cdp.eval("location.reload()")
        now("Ask it something")
        self.picture("steps-2")
        self.mcp("codex", ("aikb_search", {"query": "tea"}))
        now("searched AIKB but found nothing")
        back.set_assistant_access("codex", "read-only", ["work", "personal"])
        self.mcp("codex", ("aikb_search", {"query": "tea"}))
        now("Keep a second copy")
        self.see("Codex found your memory", "first-steps")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("document.body.innerText.includes('Last search: Today')")
        self.cdp.eval(memories)
        now("Keep a second copy")
        press("Keep it on this computer for now")
        self.see("You are set up", "first-steps")
        self.picture("steps-3")
        press("Done")
        self.until("!document.getElementById('first-steps')")
        self.cdp.eval("location.reload()")
        self.until("Boolean(document.querySelector('#menu button.mi')) && document.body.innerText.includes('Tea')")
        self.assertFalse(self.cdp.eval("Boolean(document.getElementById('first-steps'))"))


if __name__ == "__main__":
    unittest.main()
