"""A local fake OpenAI-compatible endpoint for the Tier 1 and Tier 2 tests.

No paid API is ever called by a test (I-14). This server binds to loopback on a free port, speaks
just enough of `POST /v1/chat/completions` for the `openai` client, records every request it gets,
and answers with whatever the test's `responder` returns.

    with FakeOpenAI(lambda body, n: '{"scores": ...}') as fake:
        endpoint = ChatEndpoint(fake.base_url)

`responder(body, n)` gets the parsed request body and the 1-based call number, and returns
    a string                      the assistant message content (HTTP 200)
    a dict                        {"content": str, "usage": {...}} to control the reported token usage
    (status, text)                an HTTP error with that status
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

Responder = Callable[[dict[str, Any], int], Any]


class FakeOpenAI:
    def __init__(self, responder: Responder) -> None:
        self.responder = responder
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.paths: list[str] = []
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # keep test output quiet
                return

            def _send(self, status: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._send(200, {"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                with fake._lock:
                    fake.requests.append(body)
                    fake.headers.append({k.lower(): v for k, v in self.headers.items()})
                    fake.paths.append(self.path)
                    n = len(fake.requests)
                answer = fake.responder(body, n)
                if isinstance(answer, tuple):
                    status, text = answer
                    self._send(status, {"error": {"message": str(text), "type": "fake_error", "code": status}})
                    return
                usage = None
                if isinstance(answer, dict):
                    usage, answer = answer.get("usage"), answer["content"]
                prompt_chars = sum(len(str(m.get("content", ""))) for m in body.get("messages", []))
                usage = usage or {"prompt_tokens": prompt_chars // 4, "completion_tokens": max(len(answer) // 4, 1)}
                usage.setdefault("total_tokens", usage["prompt_tokens"] + usage["completion_tokens"])
                self._send(200, {
                    "id": f"chatcmpl-fake-{n}", "object": "chat.completion", "created": 1_800_000_000,
                    "model": body.get("model", "fake-model"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                    "usage": usage,
                })

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def user_text(self, i: int = -1) -> str:
        """The user message of request `i` (what the tier sent as the trace)."""
        return next(m["content"] for m in self.requests[i]["messages"] if m["role"] == "user")

    def __enter__(self) -> FakeOpenAI:
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def closed_port_url() -> str:
    """A loopback URL nothing listens on (the port was bound and released)."""
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"
