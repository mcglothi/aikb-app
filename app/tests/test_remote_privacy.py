"""Who can open the repository: GitHub, GitHub Enterprise in its three forms, Forgejo, and everything that cannot be confirmed."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import remote_privacy as rp, sync_frontend, upgrade

PRIVATE, INTERNAL, PUBLIC = ({"private": True, "visibility": "private"}, {"private": True, "visibility": "internal"},
                             {"private": False, "visibility": "public"})


class Privacy(unittest.TestCase):
    def look(self, url, answers, token="t", gh=""):
        """answers: address -> data. Returns (visibility, [(address, sign-in)])."""
        asked = []

        def open_(opener, ask, timeout=0):
            asked.append((ask.full_url, ask.get_header("Authorization")))
            if ask.full_url not in answers or not ask.get_header("Authorization"):
                raise rp.error.URLError("no")
            from io import BytesIO
            return BytesIO(json.dumps(answers[ask.full_url]).encode())

        def run(*args):
            if "-G" in args:
                return f"hostname {'github.com' if args[-1] == 'github-work' else args[-1]}\n"
            return gh if args[1:3] == ("auth", "token") else ""
        with patch.object(rp.request.OpenerDirector, "open", open_), patch.object(rp, "_run", run), \
                patch.object(rp, "_tool", lambda name: name), patch.dict(os.environ, {}, clear=False):
            for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST"):
                os.environ.pop(name, None)
            return rp.visibility(url, lambda address: token), asked

    def test_every_kind_of_server(self):
        for url, address in (
            ("https://github.com/me/kb.git", "https://api.github.com/repos/me/kb"),
            ("git@github.com:me/kb.git", "https://api.github.com/repos/me/kb"),
            ("git@github-work:me/kb.git", "https://api.github.com/repos/me/kb"),
            ("ssh://git@ssh.github.com:443/me/kb.git", "https://api.github.com/repos/me/kb"),
            ("https://acme.ghe.com/me/kb", "https://api.acme.ghe.com/repos/me/kb"),
            ("https://git.acme.example/me/kb.git", "https://git.acme.example/api/v3/repos/me/kb"),
            ("git@git.acme.example:me/kb.git", "https://git.acme.example/api/v3/repos/me/kb"),
            ("ssh://git@git.acme.example:2222/me/kb", "https://git.acme.example/api/v3/repos/me/kb"),
            ("https://forge.example:3000/git/me/kb.git", "https://forge.example:3000/git/api/v1/repos/me/kb"),
        ):
            for data, answer in ((PRIVATE, "private"), (INTERNAL, "internal"), (PUBLIC, "public"), ({}, "unknown"), ([], "unknown"),
                                 ({"private": "true"}, "unknown"), ({"private": True, "visibility": "new kind"}, "unknown")):
                with self.subTest(url=url, data=data):
                    self.assertEqual(self.look(url, {address: data})[0], answer)
        forgejo = {"https://forge.example/api/v1/repos/me/kb": {"private": True, "internal": False}}
        self.assertEqual(self.look("https://forge.example/me/kb", forgejo)[0], "private")
        forgejo = {"https://forge.example/api/v1/repos/me/kb": {"private": False, "internal": True}}
        self.assertEqual(self.look("https://forge.example/me/kb", forgejo)[0], "internal")

    def test_no_sign_in_leaves_its_host(self):
        for url in ("https://git.acme.example/me/kb", "https://acme.ghe.com/me/kb", "git@github-work:me/kb"):
            for address, _ in self.look(url, {})[1]:
                self.assertIn(address.split("/")[2].removeprefix("api."), ("git.acme.example", "acme.ghe.com", "github.com"))
        with patch.object(rp, "_tool", lambda name: None), patch.dict(os.environ, {"GH_TOKEN": "x", "GH_ENTERPRISE_TOKEN": "y"}):
            for name in [n for n in os.environ if n in ("GH_HOST", "GITHUB_TOKEN", "GITHUB_ENTERPRISE_TOKEN")]:
                os.environ.pop(name)
            self.assertEqual(rp._tokens("git.other.example", "", lambda u: None), [])
            self.assertEqual(rp._tokens("github.com", "", lambda u: None), ["x"])
            self.assertEqual(rp._tokens("someone.ghe.com", "", lambda u: None), [])
            os.environ["GH_HOST"] = "git.mine.example"
            self.assertEqual((rp._tokens("git.mine.example", "", lambda u: None), rp._tokens("git.other.example", "", lambda u: None)), (["y"], []))
            shown = rp._run(sys.executable, "-c", "import os; print([k for k in os.environ if k.startswith(('GH_', 'GITHUB_'))])")
            self.assertEqual(shown.strip(), "[]")

    def test_the_second_sign_in_is_tried(self):
        found, asked = self.look("https://github.com/me/kb", {}, token="b", gh="a")
        self.assertEqual((found, [sign for _, sign in asked]), ("unknown", ["Bearer a", "Bearer b", None]))

    def test_a_redirect_to_another_host_is_refused(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append((self.server.server_port, self.path, self.headers.get("Authorization")))
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{other.server_port}/taken")
                elif self.path == "/renamed":
                    self.send_response(301)
                    self.send_header("Location", "/new")
                else:
                    self.send_response(200)
                self.end_headers()
                if self.path in ("/new", "/taken"):
                    self.wfile.write(json.dumps(PRIVATE).encode())
        servers = [HTTPServer(("127.0.0.1", 0), Handler) for _ in range(2)]
        here, other = servers
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        at = f"http://127.0.0.1:{here.server_port}"
        self.assertEqual(rp._ask(at + "/renamed", {"Authorization": "Bearer t"})[0], "private")
        self.assertEqual(rp._ask(at + "/away", {"Authorization": "Bearer t"})[0], "unknown")
        self.assertNotIn(other.server_port, [port for port, _, _ in seen])

    def test_an_organization_is_named(self):
        mine, team = ({**PRIVATE, "owner": {"login": "acme", "type": kind}} for kind in ("User", "Organization"))
        for data, group in ((mine, None), (team, "acme"), (PRIVATE, None), ({**PRIVATE, "owner": "acme"}, None)):
            with patch.object(rp, "_tokens", lambda *a: ["t"]), patch.object(rp.request.OpenerDirector, "open", lambda *a, **k: BytesIO(json.dumps(data).encode())):
                self.assertEqual(rp.look("https://github.com/acme/kb"), ("private", group))
        with TemporaryDirectory() as folder, patch.object(sync_frontend, "_ready", lambda *a: None), \
                patch.object(sync_frontend.transport, "_detect_cloud_sync_for_repo", return_value=(None, False)), \
                patch.object(sync_frontend.transport, "resolve_effective_push_urls", return_value=["https://github.com/acme/kb"]):
            root, look = Path(folder), lambda group: patch.object(rp, "look", lambda *a: ("private", group))
            with patch.dict(os.environ, {"AIKB_APP_HOME": folder}):
                with look(None):
                    self.assertEqual((sync_frontend.check_safety(root)["allowed"], upgrade._private(lambda: sync_frontend.check_safety(root))), (True, None))
                with look("acme"):
                    found = sync_frontend.check_safety(root)
                    self.assertEqual((found["allowed"], found["organization"]), (False, "acme"))
                    self.assertIn("everyone at acme may be able to read", found["message"])
                    with self.assertRaises(upgrade.Stop) as stop:
                        upgrade._private(lambda: found)
                    self.assertEqual((stop.exception.status, stop.exception.more["organization"]), ("organization", "acme"))
                    self.assertEqual(sync_frontend.agree_to_share(root, "other")["status"], "changed")
                    self.assertFalse(sync_frontend.check_safety(root)["allowed"])
                    self.assertEqual(sync_frontend.agree_to_share(root, "acme")["status"], "ok")
                    found = sync_frontend.check_safety(root)
                    self.assertTrue(found["allowed"])
                    self.assertIn("shared with acme", upgrade._private(lambda: found))
                with look("rivals"):  # the same repository now belongs to someone else
                    self.assertFalse(sync_frontend.check_safety(root)["allowed"])
                with look("acme"), patch.object(sync_frontend.transport, "resolve_effective_push_urls", return_value=["https://github.com/acme/other"]):
                    self.assertFalse(sync_frontend.check_safety(root)["allowed"])
            self.assertEqual(rp.key("https://github.com/Acme/kb.git"), rp.key("https://github.com/acme/kb"))

    def test_an_organization_on_forgejo_is_named(self):
        repository, group = "https://forge.example/api/v1/repos/acme/kb", "https://forge.example/api/v1/orgs/acme"

        def code(status):
            def open_(opener, ask, timeout=0):
                if ask.full_url == repository:
                    return BytesIO(json.dumps({"private": True, "internal": False, "owner": {"login": "acme"}}).encode())
                if ask.full_url == group and status == 200:
                    return BytesIO(b'{"name": "acme"}')
                raise rp.error.HTTPError(ask.full_url, status if ask.full_url == group else 404, "", None, None)
            return open_
        for status, found in ((200, "acme"), (404, None), (403, "acme"), (500, "acme")):
            with patch.object(rp, "_tokens", lambda *a: ["t"]), patch.object(rp.request.OpenerDirector, "open", code(status)):
                self.assertEqual(rp.look("https://forge.example/acme/kb"), ("private", found), status)

    def test_single_sign_on(self):
        from email.message import Message
        wants = Message()
        wants["X-GitHub-SSO"] = "required; url=https://github.com/orgs/acme/sso?authorization_request=x"
        asked = []

        def open_(opener, ask, timeout=0):
            from io import BytesIO
            asked.append(ask.get_header("Authorization"))
            if asked[-1] == "Bearer approved":
                return BytesIO(json.dumps(PRIVATE).encode())
            raise rp.error.HTTPError(ask.full_url, 403 if asked[-1] else 404, "", wants if asked[-1] else Message(), None)
        with patch.object(rp.request.OpenerDirector, "open", open_):
            for tokens, answer in ((["a"], "sso"), (["a", "approved"], "private"), ([], "unknown")):
                with patch.object(rp, "_tokens", lambda *a, t=tokens: t):
                    self.assertEqual(rp.visibility("https://github.com/acme/kb"), answer)
        self.assertIn("gh auth refresh --hostname github.com", rp.explain("https://github.com/acme/kb", "sso"))
        self.assertNotIn("authorization_request", rp.explain("https://github.com/acme/kb", "sso"))

    def test_a_broken_answer_is_never_private(self):
        from http.client import BadStatusLine, IncompleteRead
        for broken in (BadStatusLine("x"), IncompleteRead(b"")):
            with patch.object(rp, "_get", side_effect=broken), patch.object(rp, "_tokens", lambda *a: ["t"]):
                for url in ("https://github.com/o/r.git", "https://git.example.org/o/r.git"):
                    self.assertEqual(rp.look(url)[0], "unknown", (broken, url))

    def test_not_a_server(self):
        for url in ("/srv/kb.git", "file:///srv/kb.git", r"C:\kb.git", "C:/kb.git", "../kb", "http://github.com/me/kb", "https://github.com/me",
                    "ssh://-oProxyCommand=x/me/kb", "-oProxyCommand=x:me/kb", ""):
            self.assertEqual(self.look(url, {})[0], "local", url)

    def test_the_person_is_told_why(self):
        self.assertIn("gh auth login --hostname git.acme.example", rp.explain("git@git.acme.example:me/kb.git", "unknown"))
        self.assertIn("Everyone in your organization", rp.explain("https://github.com/me/kb", "internal"))
        with TemporaryDirectory() as folder, patch.object(sync_frontend, "_ready", lambda *a: None):
            for found, words in (({"visibilities": {"u": "internal"}, "reasons": ["unsafe_visibility_internal:u"]}, "Everyone in your"),
                                 ({"visibilities": {"u": "private"}, "reasons": ["cloud_sync_folder_detected:OneDrive"]}, "OneDrive"),
                                 ({"visibilities": {"u": "private"}, "reasons": ["multiple_push_destinations_require_manual_review"]}, "more than one")):
                with patch.object(sync_frontend.transport, "evaluate_push_safety", return_value={"allowed": False, **found}):
                    answer = sync_frontend.check_safety(Path(folder))
                self.assertIn(words, answer["message"])
                with self.assertRaises(upgrade.Stop) as stop:
                    upgrade._private(lambda: answer)
                self.assertIn(words, upgrade._answer(stop.exception.status, **stop.exception.more)["message"])


if __name__ == "__main__":
    unittest.main()
