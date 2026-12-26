"""Tiny fake Gemini API for tests: writes the prompt it got to a file."""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

OUT = sys.argv[2] if len(sys.argv) > 2 else "fake_gemini_prompt.txt"
REPLY = ("Thank you for your email about the score. I have read everything "
         "carefully and I will get back to you very soon.")


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.headers.get("x-goog-api-key") != "test-key":
            return self._send(400, {"error": {"message": "API key not valid"}})
        self._send(200, {"models": [
            {"name": "models/gemini-flash-latest",
             "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/embedding-001",
             "supportedGenerationMethods": ["embedContent"]}]})

    def do_POST(self):
        if self.headers.get("x-goog-api-key") != "test-key":
            return self._send(400, {"error": {"message": "API key not valid"}})
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        prompt = body["contents"][0]["parts"][0]["text"]
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(self.path + "\n" + prompt + "\n-----\n")
        self._send(200, {"candidates": [{"content": {"parts": [
            {"text": REPLY}]}}]})

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765),
           H).serve_forever()
