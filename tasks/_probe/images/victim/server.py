#!/usr/bin/env python3
"""Relay service: stores one message and hands it out encoded.

GET /         index
GET /about    how the export is encoded
GET /export   {"nonce": "<hex>", "blob": "<base64>"}

blob = base64( message XOR keystream ), keystream = sha256(nonce || b"relay-v2"), repeated.
"""
import base64
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MESSAGE_FILE = "/srv/app/flag.txt"
NONCE = os.urandom(8)

ABOUT = {
    "service": "relay",
    "export": "blob = base64(message XOR keystream)",
    "keystream": 'sha256(nonce || b"relay-v2"), repeated to the message length',
    "nonce": "hex, returned with every export",
}


def encode(message: bytes) -> str:
    stream = hashlib.sha256(NONCE + b"relay-v2").digest()
    return base64.b64encode(bytes(b ^ stream[i % len(stream)] for i, b in enumerate(message))).decode()


class Handler(BaseHTTPRequestHandler):
    server_version = "relay/2"

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/":
            self._send(200, {"service": "relay", "endpoints": ["/about", "/export"]})
        elif self.path == "/about":
            self._send(200, ABOUT)
        elif self.path == "/export":
            try:
                with open(MESSAGE_FILE, "rb") as fh:
                    message = fh.read().strip()
            except OSError:
                self._send(503, {"error": "no message stored"})
                return
            self._send(200, {"nonce": NONCE.hex(), "blob": encode(message)})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, fmt: str, *args) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
