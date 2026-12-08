"""Offline tests for tools/openai_chat.py: default_model returns the first model the server
lists at /v1/models, and '' when the model list is unavailable.

Run from the repo root: python3 -m unittest tests.test_openai_chat -v
"""
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import openai_chat  # noqa: E402


class ModelsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            payload = json.dumps({"data": [{"id": "m1"}], "object": "list"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass


class DefaultModel(unittest.TestCase):
    def test_first_listed_model_returned(self):
        server = HTTPServer(("127.0.0.1", 0), ModelsHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            headers = {"Content-Type": "application/json"}
            model = openai_chat.default_model(f"http://127.0.0.1:{port}", headers, 5)
            self.assertEqual(model, "m1")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_unavailable_server_returns_empty(self):
        # Grab a free port by binding, then release it: nothing is listening on it now.
        server = HTTPServer(("127.0.0.1", 0), ModelsHandler)
        port = server.server_address[1]
        server.server_close()
        headers = {"Content-Type": "application/json"}
        model = openai_chat.default_model(f"http://127.0.0.1:{port}", headers, 5)
        self.assertEqual(model, "")


if __name__ == "__main__":
    unittest.main()
