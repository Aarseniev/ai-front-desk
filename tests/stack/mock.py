"""Pretends to be the Telegram API. Set /fail to make it answer with errors."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

sent, state = [], {"fail": False}


class Handler(BaseHTTPRequestHandler):
    def _answer(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path in ("/fail", "/work"):
            state["fail"] = self.path == "/fail"
        self._answer(200, sent)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if state["fail"]:
            return self._answer(500, {"ok": False, "description": "down"})
        sent.append(body)
        self._answer(200, {"ok": True, "result": {"message_id": len(sent)}})


HTTPServer(("0.0.0.0", 80), Handler).serve_forever()
