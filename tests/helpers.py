"""Test helpers: a fake OpenAI-compatible upstream and a running gateway."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gateway.app import Gateway, make_handler


class FakeUpstream:
    """A tiny OpenAI-compatible server that can be told how to behave."""

    def __init__(self, mode="ok"):
        self.mode = mode
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path.endswith("/models"):
                    body = json.dumps({"object": "list", "data": [{"id": "fake-model", "object": "model"}]}).encode()
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append({"path": self.path, "payload": payload, "auth": self.headers.get("authorization")})
                if outer.mode == "fail":
                    self.send_response(503)
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                if payload.get("stream"):
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.send_header("transfer-encoding", "chunked")
                    self.end_headers()
                    for piece in ["fake ", "stream ", "answer"]:
                        chunk = ("data: " + json.dumps({
                            "choices": [{"index": 0, "delta": {"content": piece}}]
                        }) + "\n\n").encode()
                        self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                    final = ("data: " + json.dumps({
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                    }) + "\n\n").encode()
                    self.wfile.write(b"%x\r\n" % len(final) + final + b"\r\n")
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return
                body = json.dumps({
                    "id": "chatcmpl-fake",
                    "object": "chat.completion",
                    "model": payload.get("model", "fake-model"),
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "fake answer"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9},
                }).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        host, port = self.server.server_address
        return "http://%s:%d/v1" % (host, port)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RunningGateway:
    def __init__(self, config, gateway=None):
        self.config = config
        self.gateway = gateway or Gateway(config)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.gateway))
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        host, port = self.httpd.server_address
        return "http://%s:%d" % (host, port)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.gateway.store.close()
