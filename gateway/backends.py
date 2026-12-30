"""Backends: real OpenAI-compatible upstreams, plus a built-in demo model.

A backend is anything that can answer `chat(payload, stream)`. The HTTP backend
speaks the OpenAI wire format, so it works with vLLM, llama.cpp's server, Modal,
Kaggle notebooks behind a tunnel, or any other compatible endpoint.
"""
import http.client
import json
import ssl
import threading
import time
from urllib.parse import urlparse


class BackendError(Exception):
    pass


class HttpBackend:
    kind = "http"

    def __init__(self, spec):
        self.name = spec.name
        self.base_url = spec.base_url.rstrip("/")
        self.api_key = spec.api_key
        self.model = spec.model
        self.timeout_s = spec.timeout_s
        self.dead_seconds = spec.dead_seconds
        self.dead_until = 0.0
        self._lock = threading.Lock()
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise BackendError("backend base_url must be an http(s) URL: %s" % spec.base_url)
        self._parsed = parsed

    # --- health ----------------------------------------------------------
    @property
    def alive(self):
        return time.time() >= self.dead_until

    def mark_dead(self, reason=""):
        with self._lock:
            self.dead_until = time.time() + self.dead_seconds
        return reason

    # --- transport -------------------------------------------------------
    def _connection(self):
        if self._parsed.scheme == "https":
            return http.client.HTTPSConnection(
                self._parsed.hostname, self._parsed.port, timeout=self.timeout_s, context=ssl.create_default_context()
            )
        return http.client.HTTPConnection(self._parsed.hostname, self._parsed.port, timeout=self.timeout_s)

    def _request(self, method, path, body=None, accept="application/json"):
        headers = {"accept": accept, "user-agent": "qwen4-standalone/1.0"}
        if self.api_key:
            headers["authorization"] = "Bearer " + self.api_key
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["content-type"] = "application/json"
        conn = self._connection()
        conn.request(method, path, body=payload, headers=headers)
        return conn, conn.getresponse()

    def models(self):
        conn, resp = self._request("GET", "/models")
        try:
            raw = resp.read()
        finally:
            conn.close()
        if resp.status != 200:
            raise BackendError("models returned %s" % resp.status)
        return json.loads(raw.decode("utf-8") or "{}")

    def chat(self, payload, stream):
        """Return (status, headers, chunks). Raises BackendError on transport failure."""
        path = "/chat/completions"
        body = dict(payload)
        if self.model and not body.get("model"):
            body["model"] = self.model
        body["stream"] = bool(stream)
        try:
            conn, resp = self._request(
                "POST", path, body, accept="text/event-stream" if stream else "application/json"
            )
        except (OSError, http.client.HTTPException) as exc:
            self.mark_dead(str(exc))
            raise BackendError("cannot reach %s: %s" % (self.name, exc))

        headers = {k.lower(): v for k, v in resp.getheaders()}
        if resp.status >= 500:
            try:
                resp.read()
            finally:
                conn.close()
            self.mark_dead("status %s" % resp.status)
            raise BackendError("%s returned %s" % (self.name, resp.status))

        if stream and resp.status == 200:
            def chunks():
                try:
                    while True:
                        piece = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
                        if not piece:
                            break
                        yield piece
                finally:
                    conn.close()

            return resp.status, headers, chunks()

        try:
            raw = resp.read()
        finally:
            conn.close()
        return resp.status, headers, [raw]


class DemoBackend:
    """A model that needs nothing: it answers locally, deterministically.

    This is what makes the gateway runnable on a clean machine with no upstream,
    no key and no GPU, and it is what the test suite exercises.
    """

    kind = "demo"
    alive = True

    def __init__(self, name="demo"):
        self.name = name
        self.model = "qwen-demo"
        self.dead_seconds = 0

    def mark_dead(self, reason=""):
        return reason

    def models(self):
        return {
            "object": "list",
            "data": [
                {"id": "qwen-demo", "object": "model", "owned_by": "local"},
                {"id": "qwen-demo-mini", "object": "model", "owned_by": "local"},
            ],
        }

    def _answer(self, payload):
        messages = payload.get("messages") or []
        last_user = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                last_user = str(message.get("content") or "")
                break
        system = [m for m in messages if m.get("role") == "system"]
        memory_note = ""
        if system and "Known facts" in str(system[0].get("content", "")):
            memory_note = " I used the facts you saved."
        return (
            "This is the built-in demo model, running inside the gateway with no upstream. "
            "You said: \"%s\".%s Reply length is %d characters."
            % (last_user[:200], memory_note, len(last_user))
        )

    def chat(self, payload, stream):
        text = self._answer(payload)
        model = payload.get("model") or self.model
        if not stream:
            body = {
                "id": "chatcmpl-demo",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
                ],
                "usage": {
                    "prompt_tokens": estimate_tokens(str(payload.get("messages"))),
                    "completion_tokens": estimate_tokens(text),
                    "total_tokens": estimate_tokens(str(payload.get("messages"))) + estimate_tokens(text),
                },
            }
            return 200, {"content-type": "application/json"}, [json.dumps(body).encode("utf-8")]

        words = text.split(" ")

        def chunks():
            for index, word in enumerate(words):
                piece = word if index == 0 else " " + word
                delta = {
                    "id": "chatcmpl-demo",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                yield ("data: " + json.dumps(delta) + "\n\n").encode("utf-8")
            final = {
                "id": "chatcmpl-demo",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": estimate_tokens(str(payload.get("messages"))),
                    "completion_tokens": estimate_tokens(text),
                    "total_tokens": estimate_tokens(str(payload.get("messages"))) + estimate_tokens(text),
                },
            }
            yield ("data: " + json.dumps(final) + "\n\n").encode("utf-8")
            yield b"data: [DONE]\n\n"

        return 200, {"content-type": "text/event-stream"}, chunks()


def estimate_tokens(text):
    if not text:
        return 0
    return max(1, len(text) // 4)


class Router:
    """Ordered failover across backends, with a short dead-period after failure."""

    def __init__(self, backends, metrics=None):
        self.backends = backends
        self.metrics = metrics
        self._index = 0

    def describe(self):
        return [
            {"name": b.name, "kind": b.kind, "alive": b.alive, "model": getattr(b, "model", "")}
            for b in self.backends
        ]

    def order(self):
        """Alive backends first, in configured order, then dead ones as a last resort."""
        alive = [b for b in self.backends if b.alive]
        dead = [b for b in self.backends if not b.alive]
        return alive + dead

    def chat(self, payload, stream):
        errors = []
        for backend in self.order():
            try:
                status, headers, chunks = backend.chat(payload, stream)
            except BackendError as exc:
                errors.append(str(exc))
                if self.metrics:
                    self.metrics.inc("gateway_backend_failures_total", {"backend": backend.name})
                continue
            if status >= 400 and self.metrics:
                self.metrics.inc("gateway_backend_errors_total", {"backend": backend.name, "status": status})
            return backend, status, headers, chunks
        raise BackendError("; ".join(errors) or "no backend available")
