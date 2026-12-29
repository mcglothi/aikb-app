"""Secure connections use the certificates of this computer, whatever Python the app brings."""
import http.server
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aikb_app import connections


@unittest.skipUnless(shutil.which("openssl"), "no openssl")
class Certificates(unittest.TestCase):
    def test_an_unknown_certificate_is_refused_and_said(self):
        with tempfile.TemporaryDirectory() as temp:
            key, cert = Path(temp) / "k", Path(temp) / "c"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                self.assertEqual(connections.check(f"https://localhost:{server.server_port}/")["status"], "certificate")
                got = subprocess.run([sys.executable, "-B", "-c", "import sys; from aikb_app import connections as c; print(c.use_system_certificates()); "
                                      f"print(c.check('https://localhost:{server.server_port}/')['status'])"],
                                     capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHONPATH": "."})
                self.assertIn(got.stdout.split(), (["True", "certificate"], ["False", "certificate"]), got.stderr)
            finally:
                server.shutdown()
                server.server_close()

    def test_nobody_there(self):
        self.assertEqual(connections.check("https://127.0.0.1:9/")["status"], "offline")


if __name__ == "__main__":
    unittest.main()
