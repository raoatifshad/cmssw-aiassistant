"""Feedback from the chat window is linked to the stored answer and its route when the window sends its session id."""
import unittest
from unittest.mock import MagicMock, patch

from server import api_server as a


class FeedbackLinkTests(unittest.TestCase):
    def _record(self, **extra):
        session = MagicMock()
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        req = a.FeedbackRequest(question="why is 38551.85 failing?", answer="DAS error ...", verdict="incorrect", **extra)
        with patch.object(a, "get_driver", return_value=driver), \
                patch.object(a, "_verify_feedback", return_value=("pending", "x", "none", None, [])), \
                patch.object(a, "_maybe_create_concept", return_value=None):
            result = a.record_feedback(req)
        return result, [c.args[0] for c in session.run.call_args_list], session

    def test_with_a_session_the_answer_turn_and_route_are_linked(self):
        result, queries, session = self._record(session_id="s-1")
        self.assertEqual(result["status"], "pending")
        link = next(q for q in queries if "ON_TURN" in q)
        self.assertIn("SET feedback.route = turn.route", link)
        self.assertEqual(session.run.call_args_list[1].kwargs["sid"], "s-1")

    def test_a_failed_link_keeps_the_stored_feedback(self):
        session = MagicMock()
        session.run.side_effect = [None, RuntimeError("db hiccup")]
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        req = a.FeedbackRequest(question="q", answer="x", verdict="correct", session_id="s-2")
        with patch.object(a, "get_driver", return_value=driver), \
                patch.object(a, "_verify_feedback", return_value=("pending", "x", "none", None, [])), \
                patch.object(a, "_maybe_create_concept", return_value="c-1"):
            self.assertEqual(a.record_feedback(req)["concept_id"], "c-1")

    def test_without_a_session_it_is_stored_as_before(self):
        result, queries, _ = self._record()
        self.assertEqual(len(queries), 1)
        self.assertIn("CREATE (feedback:UserFeedback", queries[0])


if __name__ == "__main__":
    unittest.main()
