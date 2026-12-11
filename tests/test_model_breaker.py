"""A model that keeps failing is skipped for a while, then tried once more."""
import unittest
from unittest.mock import patch

from server import model_breaker


class BreakerTests(unittest.TestCase):
    def test_paused_after_failures_in_a_row_then_tried_once(self):
        b = model_breaker.Breaker("test")
        with patch.object(model_breaker.time, "monotonic", return_value=1000.0):
            for _ in range(2):
                b.record("glm", b.choose("glm", "oss"), ok=False)
            self.assertEqual(b.choose("glm", "oss"), "glm")
            b.record("glm", "glm", ok=False)
            self.assertEqual(b.choose("glm", "oss"), "oss")
            b.record("glm", "oss", ok=False)        # the backup's failures don't count
        with patch.object(model_breaker.time, "monotonic", return_value=1000.0 + model_breaker.PAUSE_S):
            self.assertEqual(b.choose("glm", "oss"), "glm")
            b.record("glm", "glm", ok=False)        # one more failure pauses it again
            self.assertEqual(b.choose("glm", "oss"), "oss")

    def test_a_success_starts_the_count_again(self):
        b = model_breaker.Breaker("test")
        for ok in (False, False, True, False, False):
            b.record("glm", "glm", ok=ok)
        self.assertEqual(b.choose("glm", "oss"), "glm")


if __name__ == "__main__":
    unittest.main()
