import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from gateway.app import Gateway
from gateway.config import Backend, Config, Limits

from .helpers import FakeUpstream, RunningGateway


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SlowBackend:
    """Answers after a short delay, so the concurrency cap can be observed."""

    kind = "slow"
    alive = True

    def __init__(self, delay=0.4):
        self.name = "slow"
        self.model = "slow-model"
        self.delay = delay

    def mark_dead(self, reason=""):
        return reason

    def models(self):
        return {"data": [{"id": "slow-model"}]}

    def chat(self, payload, stream):
        time.sleep(self.delay)
        body = {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "slow answer"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return 200, {"content-type": "application/json"}, [json.dumps(body).encode()]


def request(method, url, body=None, key=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("content-type", "application/json")
    if key:
        req.add_header("authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = resp.read()
            if resp.headers.get("content-type", "").startswith("application/json"):
                return resp.status, json.loads(payload), dict(resp.headers)
            return resp.status, payload, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            return exc.code, json.loads(payload), dict(exc.headers)
        except json.JSONDecodeError:
            return exc.code, payload, dict(exc.headers)


class AppTests(unittest.TestCase):
    limits = Limits(requests_per_day=200, tokens_per_day=400000, requests_per_minute=20, max_concurrent=4)

    def start(self, limits=None, backends=None, clock=None, demo=True):
        self.dir = tempfile.mkdtemp()
        self.config = Config(
            host="127.0.0.1",
            port=0,
            admin_token="admin-token-for-tests",
            db_path=os.path.join(self.dir, "gateway.db"),
            limits=limits or self.limits,
            backends=backends or [],
            demo_backend=demo,
        )
        gateway = Gateway(self.config, clock=clock) if clock else Gateway(self.config)
        self.running = RunningGateway(self.config, gateway)
        self.addCleanup(self.running.close)
        return self.running.base

    def user(self, base, name="amin", **extra):
        status, body, _ = request("POST", base + "/admin/users", {"name": name, **extra}, key=self.config.admin_token)
        self.assertEqual(status, 201, body)
        return body["key"]

    # --- basics ----------------------------------------------------------
    def test_health_is_public_and_lists_backends(self):
        base = self.start()
        status, body, _ = request("GET", base + "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["backends"][0]["name"], "demo")

    def test_the_ui_is_served(self):
        base = self.start()
        status, body, headers = request("GET", base + "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Qwen gateway", body)

    def test_api_without_a_key_is_401(self):
        base = self.start()
        status, body, _ = request("GET", base + "/v1/models")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["type"], "authentication_error")

    def test_unknown_path_is_404(self):
        base = self.start()
        key = self.user(base)
        status, body, _ = request("GET", base + "/v1/nothing", key=key)
        self.assertEqual(status, 404)

    def test_bad_json_and_empty_messages_are_refused(self):
        base = self.start()
        key = self.user(base)
        status, _, _ = request("POST", base + "/v1/chat/completions", raw=b"{not json", key=key)
        self.assertEqual(status, 400)
        status, body, _ = request("POST", base + "/v1/chat/completions", {"messages": []}, key=key)
        self.assertEqual(status, 400)
        self.assertIn("messages", body["error"]["message"])

    # --- chat ------------------------------------------------------------
    def test_chat_answers_and_records_usage(self):
        base = self.start()
        key = self.user(base)
        status, body, _ = request(
            "POST", base + "/v1/chat/completions",
            {"messages": [{"role": "user", "content": "hello there"}]}, key=key,
        )
        self.assertEqual(status, 200)
        self.assertIn("hello there", body["choices"][0]["message"]["content"])
        self.assertGreater(body["usage"]["completion_tokens"], 0)

        status, me, _ = request("GET", base + "/v1/me", key=key)
        self.assertEqual(me["usage_today"]["requests"], 1)
        self.assertGreater(me["usage_today"]["tokens"], 0)

    def test_chat_streams_sse(self):
        base = self.start()
        key = self.user(base)
        req = urllib.request.Request(
            base + "/v1/chat/completions",
            data=json.dumps({"messages": [{"role": "user", "content": "stream me"}], "stream": True}).encode(),
            method="POST",
            headers={"content-type": "application/json", "authorization": "Bearer " + key},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
        self.assertEqual(resp.status, 200)
        self.assertIn("data: ", raw)
        self.assertIn("[DONE]", raw)
        # the stream is recorded as a completed request
        _, me, _ = request("GET", base + "/v1/me", key=key)
        self.assertEqual(me["usage_today"]["requests"], 1)

    def test_models_come_from_the_backends(self):
        upstream = FakeUpstream()
        self.addCleanup(upstream.close)
        base = self.start(backends=[Backend(name="primary", base_url=upstream.base_url)])
        key = self.user(base)
        status, body, _ = request("GET", base + "/v1/models", key=key)
        self.assertEqual(status, 200)
        ids = [m["id"] for m in body["data"]]
        self.assertIn("fake-model", ids)
        self.assertIn("qwen-demo", ids)

    def test_a_dead_upstream_fails_over_to_the_demo_backend(self):
        base = self.start(backends=[Backend(name="gone", base_url="http://127.0.0.1:1/v1", timeout_s=0.5)])
        key = self.user(base)
        status, body, _ = request(
            "POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "still here?"}]}, key=key
        )
        self.assertEqual(status, 200)
        self.assertIn("demo model", body["choices"][0]["message"]["content"])

    def test_an_upstream_that_answers_is_used(self):
        upstream = FakeUpstream()
        self.addCleanup(upstream.close)
        base = self.start(backends=[Backend(name="primary", base_url=upstream.base_url, api_key="k")])
        key = self.user(base)
        status, body, _ = request(
            "POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, key=key
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "fake answer")
        self.assertEqual(upstream.requests[-1]["auth"], "Bearer k")

    # --- memory ----------------------------------------------------------
    def test_memory_is_stored_and_injected(self):
        base = self.start()
        key = self.user(base)
        status, fact, _ = request("POST", base + "/v1/memory", {"text": "His name is Amin"}, key=key)
        self.assertEqual(status, 201)
        status, facts, _ = request("GET", base + "/v1/memory", key=key)
        self.assertEqual(len(facts["facts"]), 1)
        status, body, _ = request(
            "POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "who am i?"}]}, key=key
        )
        self.assertIn("I used the facts you saved", body["choices"][0]["message"]["content"])

        status, deleted, _ = request("DELETE", base + "/v1/memory", key=key)
        self.assertEqual(deleted["deleted"], 1)
        status, body, _ = request(
            "POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "who am i?"}]}, key=key
        )
        self.assertNotIn("I used the facts", body["choices"][0]["message"]["content"])

    def test_empty_memory_text_is_refused(self):
        base = self.start()
        key = self.user(base)
        status, body, _ = request("POST", base + "/v1/memory", {"text": "   "}, key=key)
        self.assertEqual(status, 400)

    # --- limits ----------------------------------------------------------
    def test_the_daily_request_limit_is_enforced(self):
        base = self.start(limits=Limits(requests_per_day=2, tokens_per_day=10**9, requests_per_minute=100))
        key = self.user(base)
        for _ in range(2):
            status, _, _ = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, key=key)
            self.assertEqual(status, 200)
        status, body, _ = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, key=key)
        self.assertEqual(status, 429)
        self.assertIn("daily request limit", body["error"]["message"])

    def test_the_daily_token_limit_is_enforced(self):
        base = self.start(limits=Limits(requests_per_day=100, tokens_per_day=5, requests_per_minute=100))
        key = self.user(base)
        status, body, _ = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "a long message that costs tokens"}]}, key=key)
        self.assertEqual(status, 200)
        status, body, _ = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "again"}]}, key=key)
        self.assertEqual(status, 429)
        self.assertIn("token limit", body["error"]["message"])

    def test_the_per_minute_limit_is_enforced(self):
        base = self.start(limits=Limits(requests_per_day=100, tokens_per_day=10**9, requests_per_minute=1))
        key = self.user(base)
        status, _, _ = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "one"}]}, key=key)
        self.assertEqual(status, 200)
        status, body, headers = request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "two"}]}, key=key)
        self.assertEqual(status, 429)
        self.assertIn("retry-after", {k.lower() for k in headers})

    def test_the_concurrency_cap_is_enforced(self):
        self.dir = tempfile.mkdtemp()
        self.config = Config(
            host="127.0.0.1", port=0, admin_token="admin-token-for-tests",
            db_path=os.path.join(self.dir, "gateway.db"),
            limits=Limits(requests_per_day=100, tokens_per_day=10**9, requests_per_minute=100, max_concurrent=1),
            backends=[], demo_backend=False,
        )
        from gateway.app import Gateway

        gateway = Gateway(self.config, backends=[SlowBackend(0.5)])
        self.running = RunningGateway(self.config, gateway)
        self.addCleanup(self.running.close)
        base = self.running.base
        key = self.user(base)

        results = []

        def hit():
            results.append(request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "x"}]}, key=key)[0])

        threads = [threading.Thread(target=hit) for _ in range(3)]
        for t in threads:
            t.start()
            time.sleep(0.05)
        for t in threads:
            t.join()
        self.assertIn(200, results)
        self.assertIn(429, results)

    # --- admin -----------------------------------------------------------
    def test_admin_requires_the_admin_token(self):
        base = self.start()
        status, _, _ = request("GET", base + "/admin/users", key="wrong-token")
        self.assertEqual(status, 401)

    def test_admin_creates_lists_disables_and_rotates(self):
        base = self.start()
        key = self.user(base, "amin")
        status, body, _ = request("GET", base + "/admin/users", key=self.config.admin_token)
        self.assertEqual([u["name"] for u in body["users"]], ["amin"])

        status, _, _ = request("POST", base + "/admin/users", {"name": "amin"}, key=self.config.admin_token)
        self.assertEqual(status, 409)

        status, _, _ = request("POST", base + "/admin/users/bad!name/disable", key=self.config.admin_token)
        self.assertEqual(status, 404)

        status, body, _ = request("POST", base + "/admin/users/amin/disable", key=self.config.admin_token)
        self.assertEqual(status, 200)
        status, body, _ = request("GET", base + "/v1/me", key=key)
        self.assertEqual(status, 403)

        request("POST", base + "/admin/users/amin/enable", key=self.config.admin_token)
        status, body, _ = request("POST", base + "/admin/users/amin/rotate", key=self.config.admin_token)
        new_key = body["key"]
        self.assertEqual(request("GET", base + "/v1/me", key=key)[0], 401)
        self.assertEqual(request("GET", base + "/v1/me", key=new_key)[0], 200)

        status, _, _ = request("POST", base + "/admin/users/nobody/disable", key=self.config.admin_token)
        self.assertEqual(status, 404)

    def test_admin_usage_and_config(self):
        base = self.start()
        key = self.user(base)
        request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, key=key)
        status, usage, _ = request("GET", base + "/admin/usage", key=self.config.admin_token)
        self.assertEqual(usage["usage"][0]["requests"], 1)
        status, config, _ = request("GET", base + "/admin/config", key=self.config.admin_token)
        self.assertNotIn("admin_token", config)

    def test_metrics_are_exposed(self):
        base = self.start()
        key = self.user(base)
        request("POST", base + "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]}, key=key)
        status, body, _ = request("GET", base + "/metrics")
        self.assertEqual(status, 200)
        self.assertIn(b"gateway_backend_requests_total", body)
