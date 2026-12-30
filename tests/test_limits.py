import unittest

from gateway.limits import RateLimiter


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class RateLimiterTests(unittest.TestCase):
    def test_allows_up_to_the_limit_then_asks_to_wait(self):
        clock = FakeClock()
        limiter = RateLimiter(3, clock=clock)
        for _ in range(3):
            self.assertIsNone(limiter.check("u"))
        wait = limiter.check("u")
        self.assertIsNotNone(wait)
        self.assertGreaterEqual(wait, 1)

    def test_the_window_slides(self):
        clock = FakeClock()
        limiter = RateLimiter(2, clock=clock)
        limiter.check("u")
        clock.advance(30)
        limiter.check("u")
        self.assertIsNotNone(limiter.check("u"))
        clock.advance(31)  # first hit is now older than 60 s
        self.assertIsNone(limiter.check("u"))

    def test_users_are_independent(self):
        clock = FakeClock()
        limiter = RateLimiter(1, clock=clock)
        self.assertIsNone(limiter.check("a"))
        self.assertIsNotNone(limiter.check("a"))
        self.assertIsNone(limiter.check("b"))

    def test_zero_disables_the_limit(self):
        limiter = RateLimiter(0)
        for _ in range(100):
            self.assertIsNone(limiter.check("u"))

    def test_reset(self):
        clock = FakeClock()
        limiter = RateLimiter(1, clock=clock)
        limiter.check("u")
        self.assertIsNotNone(limiter.check("u"))
        limiter.reset()
        self.assertIsNone(limiter.check("u"))
