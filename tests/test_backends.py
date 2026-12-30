import json
import unittest

from gateway.backends import BackendError, DemoBackend, HttpBackend, Router, estimate_tokens
from gateway.config import Backend

from .helpers import FakeUpstream


class HttpBackendTests(unittest.TestCase):
    def setUp(self):
        self.upstream = FakeUpstream()
        self.spec = Backend(name="primary", base_url=self.upstream.base_url, api_key="upstream-key", model="fake-model")

    def tearDown(self):
        self.upstream.close()

    def test_non_stream_chat_passes_through(self):
        backend = HttpBackend(self.spec)
        status, headers, chunks = backend.chat({"messages": [{"role": "user", "content": "hi"}]}, False)
        body = json.loads(b"".join(chunks))
        self.assertEqual(status, 200)
        self.assertEqual(body["choices"][0]["message"]["content"], "fake answer")
        self.assertEqual(self.upstream.requests[-1]["auth"], "Bearer upstream-key")

    def test_stream_chat_yields_sse_chunks(self):
        backend = HttpBackend(self.spec)
        status, headers, chunks = backend.chat({"messages": [{"role": "user", "content": "hi"}]}, True)
        payload = b"".join(chunks).decode()
        self.assertEqual(status, 200)
        self.assertIn("data: ", payload)
        self.assertIn("fake ", payload)

    def test_models_are_listed(self):
        self.assertEqual(HttpBackend(self.spec).models()["data"][0]["id"], "fake-model")

    def test_a_500_marks_the_backend_dead_and_raises(self):
        self.upstream.mode = "fail"
        backend = HttpBackend(self.spec)
        with self.assertRaises(BackendError):
            backend.chat({"messages": []}, False)
        self.assertFalse(backend.alive)

    def test_an_unreachable_backend_raises(self):
        spec = Backend(name="gone", base_url="http://127.0.0.1:1/v1", timeout_s=0.5)
        with self.assertRaises(BackendError):
            HttpBackend(spec).chat({"messages": []}, False)


class DemoBackendTests(unittest.TestCase):
    def test_it_answers_without_any_upstream(self):
        backend = DemoBackend()
        status, headers, chunks = backend.chat({"messages": [{"role": "user", "content": "ping"}]}, False)
        body = json.loads(b"".join(chunks))
        self.assertEqual(status, 200)
        self.assertIn("ping", body["choices"][0]["message"]["content"])
        self.assertGreater(body["usage"]["completion_tokens"], 0)

    def test_it_streams_a_complete_sse_sequence(self):
        backend = DemoBackend()
        _, _, chunks = backend.chat({"messages": [{"role": "user", "content": "hello"}]}, True)
        payload = b"".join(chunks).decode()
        self.assertTrue(payload.strip().endswith("data: [DONE]"))
        self.assertIn('"finish_reason": "stop"', payload)

    def test_token_estimate(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("a" * 400), 100)


class RouterTests(unittest.TestCase):
    def test_it_fails_over_to_the_next_backend(self):
        upstream = FakeUpstream(mode="fail")
        bad = HttpBackend(Backend(name="bad", base_url=upstream.base_url, timeout_s=1))
        demo = DemoBackend()
        router = Router([bad, demo])
        backend, status, headers, chunks = router.chat({"messages": [{"role": "user", "content": "hi"}]}, False)
        upstream.close()
        self.assertEqual(backend.name, "demo")
        self.assertEqual(status, 200)

    def test_dead_backends_are_tried_last(self):
        a = DemoBackend("a")
        b = DemoBackend("b")
        b.mark_dead("test")
        router = Router([a, b])
        self.assertEqual([x.name for x in router.order()], ["a", "b"])
        b.dead_until = 0
        b.mark_dead("test")
        self.assertEqual(router.order()[0].name, "a")

    def test_no_backend_at_all_raises(self):
        with self.assertRaises(BackendError):
            Router([]).chat({"messages": []}, False)
