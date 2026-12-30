"""HTTP surface: OpenAI-compatible API, per-user keys and limits, memory, admin.

Everything is standard library: ThreadingHTTPServer, http.client for upstreams,
sqlite3 for state. A clean machine needs nothing installed.
"""
import hmac
import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from .backends import BackendError, DemoBackend, HttpBackend, Router, estimate_tokens
from .limits import RateLimiter
from .metrics import Metrics
from .store import Store
from .ui import INDEX_HTML

PASSTHROUGH = (
    "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "presence_penalty",
    "frequency_penalty", "seed", "response_format", "tools", "tool_choice", "n", "user",
)


class ApiError(Exception):
    def __init__(self, status, message, kind="invalid_request_error", headers=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.kind = kind
        self.headers = headers or {}


def day_start_iso():
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def build_backends(config):
    backends = [HttpBackend(spec) for spec in config.backends]
    if config.demo_backend:
        backends.append(DemoBackend())
    return backends


class Gateway:
    def __init__(self, config, store=None, metrics=None, backends=None, clock=time.monotonic):
        self.config = config
        self.store = store or Store(config.db_path)
        self.metrics = metrics or Metrics()
        self.backends = backends if backends is not None else build_backends(config)
        self.router = Router(self.backends, self.metrics)
        self.limiter = RateLimiter(config.limits.requests_per_minute, clock=clock)
        self.semaphore = threading.BoundedSemaphore(config.limits.max_concurrent)
        self.started_at = time.time()

    # --- helpers used by the handler -------------------------------------
    def limits_for(self, user):
        return {
            "requests_per_day": user.get("requests_per_day") or self.config.limits.requests_per_day,
            "tokens_per_day": user.get("tokens_per_day") or self.config.limits.tokens_per_day,
            "requests_per_minute": self.config.limits.requests_per_minute,
        }

    def usage_for(self, user):
        return self.store.usage_today(user["id"], day_start_iso())

    def memory_messages(self, user):
        facts = self.store.list_memory(user["id"])
        if not facts:
            return None
        body = "Known facts about the user, saved by them:\n" + "\n".join("- " + f["text"] for f in facts)
        return {"role": "system", "content": body}


def make_handler(gateway):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "qwen4-standalone/" + __version__

        # --- plumbing ----------------------------------------------------
        def log_message(self, fmt, *args):  # keep the console readable
            return

        def _send(self, status, body, content_type="application/json; charset=utf-8", extra_headers=None):
            payload = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(payload)))
            self.send_header("cache-control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def _error(self, status, message, kind="invalid_request_error", headers=None):
            self._send(status, {"error": {"message": message, "type": kind, "code": status}}, extra_headers=headers)

        def _read_json(self):
            length = int(self.headers.get("content-length") or 0)
            if length <= 0:
                raise ApiError(400, "request body must be JSON")
            if length > 2 * 1024 * 1024:
                raise ApiError(413, "request body too large")
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ApiError(400, "request body must be valid JSON")
            if not isinstance(body, dict):
                raise ApiError(400, "request body must be a JSON object")
            return body

        def _bearer(self):
            header = self.headers.get("authorization", "")
            if not header.lower().startswith("bearer "):
                return None
            return header[7:].strip()

        def _user(self):
            key = self._bearer()
            if not key:
                raise ApiError(401, "missing API key: send Authorization: Bearer sk-...", "authentication_error")
            user = gateway.store.user_by_key(key)
            if not user:
                raise ApiError(401, "unknown API key", "authentication_error")
            if user["disabled"]:
                raise ApiError(403, "this key is disabled", "permission_error")
            return user

        def _admin(self):
            token = self._bearer() or ""
            if not hmac.compare_digest(token, gateway.config.admin_token):
                raise ApiError(401, "admin token required", "authentication_error")
            return True

        # --- routing -----------------------------------------------------
        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("access-control-allow-origin", "*")
            self.send_header("access-control-allow-headers", "authorization, content-type")
            self.send_header("access-control-allow-methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("content-length", "0")
            self.end_headers()

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

        def _route(self, method):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            gateway.metrics.inc("gateway_http_requests_total", {"method": method, "path": path})
            try:
                if method == "GET" and path == "/":
                    return self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                if method == "GET" and path in ("/healthz", "/health"):
                    return self._health()
                if method == "GET" and path == "/metrics":
                    return self._send(200, gateway.metrics.render(), "text/plain; version=0.0.4; charset=utf-8")
                if method == "GET" and path == "/v1/models":
                    return self._models()
                if method == "POST" and path == "/v1/chat/completions":
                    return self._chat()
                if method == "GET" and path == "/v1/me":
                    return self._me()
                if path == "/v1/memory":
                    return self._memory(method)
                if path.startswith("/admin/"):
                    return self._admin_route(method, path, query)
                raise ApiError(404, "no such endpoint", "not_found")
            except ApiError as exc:
                if exc.status >= 500:
                    gateway.metrics.inc("gateway_errors_total", {"status": exc.status})
                self._error(exc.status, exc.message, exc.kind, exc.headers)
            except BrokenPipeError:
                return
            except Exception as exc:  # never leak a traceback to a client
                gateway.metrics.inc("gateway_errors_total", {"status": 500})
                self._error(500, "internal error: %s" % exc, "server_error")

        # --- endpoints ---------------------------------------------------
        def _health(self):
            backends = gateway.router.describe()
            body = {
                "status": "ok",
                "version": __version__,
                "uptime_s": round(time.time() - gateway.started_at, 1),
                "backends": backends,
                "backends_alive": sum(1 for b in backends if b["alive"]),
                "limits": gateway.config.limits.__dict__,
            }
            return self._send(200, body)

        def _models(self):
            self._user()
            data = []
            for backend in gateway.router.backends:
                try:
                    listed = backend.models()
                    for item in listed.get("data", []):
                        if item.get("id") not in [d["id"] for d in data]:
                            data.append({"id": item.get("id"), "object": "model", "owned_by": item.get("owned_by", backend.name)})
                except Exception:
                    continue
            if not data:
                data = [{"id": gateway.config.default_model, "object": "model", "owned_by": "gateway"}]
            return self._send(200, {"object": "list", "data": data})

        def _me(self):
            user = self._user()
            usage = gateway.usage_for(user)
            return self._send(
                200,
                {
                    "name": user["name"],
                    "limits": gateway.limits_for(user),
                    "usage_today": usage,
                    "memory_facts": len(gateway.store.list_memory(user["id"])),
                },
            )

        def _memory(self, method):
            user = self._user()
            if method == "GET":
                return self._send(200, {"facts": gateway.store.list_memory(user["id"])})
            if method == "POST":
                body = self._read_json()
                text = str(body.get("text") or "").strip()
                if not text:
                    raise ApiError(400, "text is required")
                if len(text) > 1000:
                    raise ApiError(400, "a memory fact is limited to 1000 characters")
                facts = gateway.store.list_memory(user["id"])
                if len(facts) >= 200:
                    raise ApiError(400, "memory is full (200 facts); delete some first")
                memory_id = gateway.store.add_memory(user["id"], text)
                return self._send(201, {"id": memory_id, "text": text})
            if method == "DELETE":
                removed = gateway.store.clear_memory(user["id"])
                return self._send(200, {"deleted": removed})
            raise ApiError(405, "method not allowed")

        def _chat(self):
            user = self._user()
            body = self._read_json()
            messages = body.get("messages")
            if not isinstance(messages, list) or not messages:
                raise ApiError(400, "messages must be a non-empty list")
            for message in messages:
                if not isinstance(message, dict) or "role" not in message:
                    raise ApiError(400, "every message needs a role")

            limits = gateway.limits_for(user)
            usage = gateway.usage_for(user)
            if usage["requests"] >= limits["requests_per_day"]:
                raise ApiError(429, "daily request limit reached (%d)" % limits["requests_per_day"], "rate_limit_error")
            if usage["tokens"] >= limits["tokens_per_day"]:
                raise ApiError(429, "daily token limit reached (%d)" % limits["tokens_per_day"], "rate_limit_error")
            wait = gateway.limiter.check(user["id"])
            if wait is not None:
                raise ApiError(
                    429,
                    "too many requests: retry in %d s" % wait,
                    "rate_limit_error",
                    {"retry-after": str(wait)},
                )
            if not gateway.semaphore.acquire(blocking=False):
                raise ApiError(429, "server is at capacity, retry shortly", "rate_limit_error", {"retry-after": "2"})

            started = time.time()
            stream = bool(body.get("stream"))
            model = str(body.get("model") or gateway.config.default_model)
            prompt_tokens = estimate_tokens(json.dumps(messages))
            completion_tokens = 0
            backend_name = None
            status_code = 500
            try:
                outgoing = {"model": model, "messages": list(messages)}
                memory = gateway.memory_messages(user)
                if memory and body.get("use_memory", True):
                    if messages and messages[0].get("role") == "system":
                        merged = dict(messages[0])
                        merged["content"] = str(merged.get("content", "")) + "\n\n" + memory["content"]
                        outgoing["messages"] = [merged] + list(messages[1:])
                    else:
                        outgoing["messages"] = [memory] + list(messages)
                for key in PASSTHROUGH:
                    if key in body:
                        outgoing[key] = body[key]

                try:
                    backend, status, headers, chunks = gateway.router.chat(outgoing, stream)
                except BackendError as exc:
                    gateway.metrics.inc("gateway_upstream_failures_total")
                    raise ApiError(502, "no backend could answer: %s" % exc, "upstream_error")

                backend_name = backend.name
                status_code = status
                gateway.metrics.inc("gateway_backend_requests_total", {"backend": backend.name})

                if stream and status == 200:
                    self._stream(chunks, model, user, backend.name, prompt_tokens, started)
                    return
                raw = b"".join(chunks)
                if status != 200:
                    gateway.store.record_usage(user["id"], model, prompt_tokens, 0, "upstream_%s" % status, backend.name)
                    self.send_response(status)
                    self.send_header("content-type", headers.get("content-type", "application/json"))
                    self.send_header("content-length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    completion_tokens = int((parsed.get("usage") or {}).get("completion_tokens") or 0)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed = None
                gateway.store.record_usage(
                    user["id"], model, prompt_tokens, completion_tokens, "ok", backend.name
                )
                gateway.metrics.inc("gateway_tokens_total", {"direction": "prompt"}, prompt_tokens)
                gateway.metrics.inc("gateway_tokens_total", {"direction": "completion"}, completion_tokens)
                self.send_response(200)
                self.send_header("content-type", headers.get("content-type", "application/json"))
                self.send_header("content-length", str(len(raw)))
                self.send_header("cache-control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
            finally:
                gateway.metrics.set("gateway_last_request_seconds", round(time.time() - started, 3))
                gateway.semaphore.release()
                if status_code >= 400 and backend_name is None:
                    gateway.store.record_usage(user["id"], model, prompt_tokens, 0, "error_%s" % status_code)

        def _stream(self, chunks, model, user, backend_name, prompt_tokens, started):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-store")
            self.send_header("connection", "keep-alive")
            self.send_header("x-accel-buffering", "no")
            self.send_header("transfer-encoding", "chunked")
            self.end_headers()

            text_parts = []
            upstream_usage = None
            try:
                for chunk in chunks:
                    self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                    self.wfile.flush()
                    for line in chunk.split(b"\n"):
                        if not line.startswith(b"data: "):
                            continue
                        payload = line[6:].strip()
                        if payload == b"[DONE]" or not payload:
                            continue
                        try:
                            parsed = json.loads(payload.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            continue
                        if parsed.get("usage"):
                            upstream_usage = parsed["usage"]
                        for choice in parsed.get("choices", []):
                            piece = (choice.get("delta") or {}).get("content")
                            if piece:
                                text_parts.append(piece)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except BrokenPipeError:
                pass
            finally:
                completion = (
                    int(upstream_usage.get("completion_tokens"))
                    if upstream_usage and upstream_usage.get("completion_tokens")
                    else estimate_tokens("".join(text_parts))
                )
                gateway.store.record_usage(user["id"], model, prompt_tokens, completion, "ok_stream", backend_name)
                gateway.metrics.inc("gateway_tokens_total", {"direction": "prompt"}, prompt_tokens)
                gateway.metrics.inc("gateway_tokens_total", {"direction": "completion"}, completion)
                gateway.metrics.set("gateway_last_request_seconds", round(time.time() - started, 3))

        # --- admin -------------------------------------------------------
        def _admin_route(self, method, path, query):
            self._admin()
            parts = [p for p in path.split("/") if p]
            if method == "GET" and parts == ["admin", "users"]:
                return self._send(200, {"users": gateway.store.list_users()})
            if method == "GET" and parts == ["admin", "usage"]:
                return self._send(200, {"since": day_start_iso(), "usage": gateway.store.usage_summary(day_start_iso())})
            if method == "GET" and parts == ["admin", "config"]:
                return self._send(200, gateway.config.public_dict())
            if method == "POST" and parts == ["admin", "users"]:
                body = self._read_json()
                name = str(body.get("name") or "").strip()
                if not name or not name.replace("-", "").replace("_", "").isalnum():
                    raise ApiError(400, "name must be letters, digits, - or _")
                if gateway.store.user_by_name(name):
                    raise ApiError(409, "user %s already exists" % name)
                key = gateway.store.create_user(name, body.get("requests_per_day"), body.get("tokens_per_day"))
                gateway.metrics.inc("gateway_users_created_total")
                return self._send(201, {"name": name, "key": key, "note": "store this key now; it is shown once"})
            if method == "POST" and len(parts) == 4 and parts[0] == "admin" and parts[1] == "users":
                name, action = parts[2], parts[3]
                if not gateway.store.user_by_name(name):
                    raise ApiError(404, "no such user: %s" % name)
                if action == "disable":
                    gateway.store.set_disabled(name, True)
                    gateway.limiter.reset()
                    return self._send(200, {"name": name, "disabled": True})
                if action == "enable":
                    gateway.store.set_disabled(name, False)
                    return self._send(200, {"name": name, "disabled": False})
                if action == "rotate":
                    key = gateway.store.rotate_key(name)
                    gateway.limiter.reset()
                    return self._send(200, {"name": name, "key": key, "note": "shown once"})
                raise ApiError(404, "unknown action: %s" % action)
            raise ApiError(404, "no such admin endpoint", "not_found")

    return Handler


def serve(config, logger=print):
    gateway = Gateway(config)
    handler = make_handler(gateway)
    httpd = ThreadingHTTPServer((config.host, config.port), handler)
    httpd.daemon_threads = True
    logger("qwen4-standalone %s listening on http://%s:%d" % (__version__, config.host, config.port))
    logger("backends: " + ", ".join("%s(%s)" % (b.name, b.kind) for b in gateway.backends))
    logger("UI: http://%s:%d/   admin: Authorization: Bearer $ADMIN_TOKEN" % (config.host, config.port))
    return httpd, gateway
