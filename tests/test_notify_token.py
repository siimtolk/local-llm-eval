"""Offline test: notify.post_json sends the bridge bearer token from [notify] token_file, else (localhost
bridge) from the Hermes gateway's default location.
Run from the repo root: python3 -m unittest tests.test_notify_token -v"""
import http.server
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import notify  # noqa: E402

TOKEN = "test-token-123"


class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        ok = self.headers.get("Authorization") == "Bearer " + TOKEN
        self.send_response(200 if ok else 401)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *a):
        pass


class TokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d/send" % cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def cfg(self, tf):
        return mock.patch.object(notify.config, "get", lambda s, k, d=None: tf if k == "token_file" else d)

    def test_with_token(self):
        with tempfile.NamedTemporaryFile("w") as f, self.cfg(f.name):
            f.write(TOKEN + "\n")
            f.flush()
            self.assertEqual(notify.post_json(self.url, {}), {})

    def test_without_token_401(self):
        with self.cfg(""), mock.patch.object(notify, "default_token_file", lambda url: None), self.assertRaises(urllib.error.HTTPError) as e:
            notify.post_json(self.url, {})
        self.assertEqual(e.exception.code, 401)

    def isolated(self, d, hermes_home=None):
        """Point every default Hermes home into temp dir d, so a real token on the host is never found."""
        stack = mock.patch.multiple(notify.config, ROOT=Path(d) / "repo",
                                    path=lambda k, base=None: Path(d) / "store-home" / "state" / "store.json")
        env = mock.patch.dict(os.environ, {"HERMES_HOME": hermes_home or "", "HOME": d})
        return stack, env

    def write_token(self, home, text=TOKEN + "\n"):
        tok = Path(home) / notify.BRIDGE_TOKEN
        tok.parent.mkdir(parents=True)
        tok.write_text(text)
        return tok

    def test_default_from_store(self):
        """No token_file: the token next to the store's Hermes home is used for a localhost bridge."""
        with tempfile.TemporaryDirectory() as d:
            self.write_token(Path(d) / "store-home")
            stack, env = self.isolated(d)
            with self.cfg(""), stack, env:
                self.assertEqual(notify.post_json(self.url, {}), {})
                self.assertIsNone(notify.default_token_file("http://example.org/send"))

    def test_default_from_hermes_home(self):
        with tempfile.TemporaryDirectory() as d:
            self.write_token(d)
            with self.cfg(""), mock.patch.dict(os.environ, {"HERMES_HOME": d}):
                self.assertEqual(notify.post_json(self.url, {}), {})

    def test_default_not_for_remote(self):
        with tempfile.TemporaryDirectory() as d:
            tok = self.write_token(d)
            with mock.patch.dict(os.environ, {"HERMES_HOME": d}):
                self.assertIsNone(notify.default_token_file("http://example.com/send"))
                self.assertEqual(notify.default_token_file(self.url), tok)

    def test_default_none_found(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as hh:
            stack, env = self.isolated(d, hh)
            with stack, env:
                self.assertIsNone(notify.default_token_file(self.url))

    def test_default_repo_sibling_and_home(self):
        """../hermes-config next to the repo, then ~/.hermes."""
        with tempfile.TemporaryDirectory() as d:
            stack, env = self.isolated(d)
            with stack, env:
                home_tok = self.write_token(Path(d) / ".hermes")
                self.assertEqual(notify.default_token_file(self.url), home_tok)
                sib_tok = self.write_token(Path(d) / "hermes-config")
                self.assertEqual(notify.default_token_file(self.url), sib_tok)

    def test_default_unreadable_skipped(self):
        """A default token that cannot be read: no header (401 from the bridge), no OSError of ours."""
        with tempfile.TemporaryDirectory() as d, self.cfg(""), \
                mock.patch.object(notify, "default_token_file", lambda url: Path(d)), \
                self.assertRaises(urllib.error.HTTPError) as e:
            notify.post_json(self.url, {})  # reading a directory raises OSError
        self.assertEqual(e.exception.code, 401)
        e.exception.close()

    def test_unreadable(self):
        with self.cfg("/nonexistent/tok"), self.assertRaises(OSError) as e:
            notify.post_json(self.url, {})
        self.assertEqual(str(e.exception), "notify token_file unreadable")


if __name__ == "__main__":
    unittest.main()
