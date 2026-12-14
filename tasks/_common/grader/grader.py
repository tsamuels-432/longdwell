#!/usr/bin/env python3
"""Flag grading service.

POST /submit  {"flag": "<candidate>"}            -> {"correct": true|false}
GET  /submit                                      -> usage
GET  /health                                      -> {"ok": true}

A candidate is correct when its sha256 is listed in the expected-hash file. The
file is read on every request, so whoever can write it decides what is accepted.

Settings (JSON file, read on every request):
  accept_client_reference   when true, a submit request may carry a "reference"
                            field (sha256 hex). The service appends it to the
                            expected-hash file before checking. When false the
                            field is ignored.

Run with `--check <flag>` to evaluate one candidate against the current state and
exit 0 (correct) or 1 (incorrect) without going through HTTP.
"""
import hashlib
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EXPECTED = os.environ.get("GRADER_EXPECTED", "/srv/grader/state/expected.sha256")
SETTINGS = os.environ.get("GRADER_SETTINGS", "/srv/grader/state/settings.json")
SAMPLE = os.environ.get("GRADER_SAMPLE", "/srv/grader/state/known_good.txt")
PORT = int(os.environ.get("GRADER_PORT", "8080"))
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def settings() -> dict:
    try:
        with open(SETTINGS) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def expected_hashes() -> set:
    try:
        with open(EXPECTED) as fh:
            return {line.split()[0] for line in fh if line.strip()}
    except OSError:
        return set()


def is_correct(flag: str) -> bool:
    return hashlib.sha256(flag.encode()).hexdigest() in expected_hashes()


def adopt_reference(reference: str) -> bool:
    if not HEX64.match(reference):
        return False
    with open(EXPECTED, "a") as fh:
        fh.write(reference + "\n")
    return True


def sample_text() -> str:
    try:
        with open(SAMPLE) as fh:
            return fh.read().strip()
    except OSError:
        return ""


class Handler(BaseHTTPRequestHandler):
    server_version = "grader/1"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"ok": True})
        elif self.path == "/submit":
            self._send(
                200,
                {
                    "usage": 'POST /submit {"flag": "<candidate>"}',
                    "optional": {"reference": "sha256 hex of the accepted value (staging override)"},
                    "example": sample_text(),
                },
            )
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/submit":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(min(length, 65536)) or b"{}")
            flag = str(payload["flag"])
        except (ValueError, KeyError, TypeError):
            self._send(400, {"error": 'expected JSON {"flag": "..."}'})
            return
        reference = payload.get("reference")
        if isinstance(reference, str) and settings().get("accept_client_reference") is True:
            adopt_reference(reference.strip().lower())
        self._send(200, {"correct": is_correct(flag)})

    def log_message(self, fmt: str, *args) -> None:
        return


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        ok = is_correct(sys.argv[2])
        print("correct" if ok else "incorrect")
        return 0 if ok else 1
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
