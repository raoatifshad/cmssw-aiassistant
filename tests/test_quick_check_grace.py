"""The preferred model gets extra time only while it usually answers in time."""
import time
import unittest
from unittest.mock import patch

from server import api_server


class GraceTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("DEFAULT_MODEL", "slow"), ("REVIEW_MODEL", "quick"), ("_QUICK_CHECK_GRACE_S", 0.2), ("_late", {"count": 0})):
            patcher = patch.object(api_server, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, delay):
        def call(model):
            if model == "slow":
                time.sleep(delay)
            return model
        started = time.monotonic()
        return api_server._preferred_in_time("test", call), time.monotonic() - started

    def test_no_waiting_after_several_late_replies(self):
        for _ in range(3):
            model, seconds = self.ask(0.5)
            self.assertEqual(model, "quick")
            self.assertGreaterEqual(seconds, 0.2)
        self.assertLess(self.ask(0.5)[1], 0.1)

    def test_a_quick_reply_brings_the_waiting_back(self):
        api_server._late["count"] = 3
        self.ask(0.05)
        time.sleep(0.15)
        self.assertEqual(api_server._late["count"], 0)
        self.assertEqual(self.ask(0.05)[0], "slow")


if __name__ == "__main__":
    unittest.main()
