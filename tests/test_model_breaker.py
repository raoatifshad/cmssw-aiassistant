"""A model that keeps failing is skipped for a while, then tried once more."""
import unittest
import unittest.mock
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



class QuickCallsCountTests(unittest.TestCase):
    """Quick GLM calls count for the investigation as it would see them: slow past its first-reply limit or failed."""

    def run_calls(self, glm_seconds, glm_reply="reply", first_reply_s=10):
        import time
        from server import api_server as a
        a._investigation_breaker.reset()
        self.addCleanup(a._investigation_breaker.reset)

        def call(model):
            if model == a.DEFAULT_MODEL:
                time.sleep(glm_seconds)
                return glm_reply
            return "reply"
        with patch.object(a, "_QUICK_CHECK_GRACE_S", 0.05), patch.object(a, "REVIEW_MODEL", "oss"), patch.object(a, "DEFAULT_MODEL", "glm"), \
                patch.object(a, "INVESTIGATION_FIRST_REPLY_S", first_reply_s):
            for _ in range(model_breaker.MAX_FAILURES):
                self.assertEqual(a._preferred_in_time("test", call), "reply")
            time.sleep(glm_seconds + 0.2)   # the late GLM calls finish and are counted
            return a._investigation_breaker.choose("glm", "oss")

    def test_late_for_the_check_but_in_time_for_an_investigation_does_not_pause(self):
        self.assertEqual(self.run_calls(0.3), "glm")

    def test_too_slow_for_an_investigation_pauses(self):
        self.assertEqual(self.run_calls(0.3, first_reply_s=0.1), "oss")

    def test_failed_calls_pause(self):
        self.assertEqual(self.run_calls(0.0, glm_reply=None), "oss")


class FirstReplyTests(unittest.TestCase):
    """A first investigation reply that is too slow: the backup model goes on in the same answer, and the slow model is counted."""

    def _session(self, create, told):
        from server.agent import KGChatSession
        client = unittest.mock.MagicMock()
        client.chat.completions.create.side_effect = create
        return KGChatSession(client, "glm-x", {}, "system", backup_model="oss", first_reply_s=10,
                             on_first_reply=lambda model, ok: told.append((model, ok))), client

    def test_slow_first_reply_switches_to_the_backup(self):
        from types import SimpleNamespace
        told, calls = [], []

        def create(**request):
            calls.append((request["model"], request.get("timeout")))
            if request["model"] == "glm-x":
                raise TimeoutError("Request timed out.")
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=None, content="the answer"))])
        session, _ = self._session(create, told)
        self.assertEqual(session.ask("why?"), "the answer")
        self.assertEqual(calls[0], ("glm-x", 10))
        self.assertEqual(calls[1][0], "oss")
        self.assertEqual((told, session.model), ([("glm-x", False)], "oss"))

    def test_quick_first_reply_stays(self):
        from types import SimpleNamespace
        told = []
        session, _ = self._session(lambda **r: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=None, content="ok"))]), told)
        self.assertEqual(session.ask("why?"), "ok")
        self.assertEqual((told, session.model), ([("glm-x", True)], "glm-x"))


if __name__ == "__main__":
    unittest.main()
