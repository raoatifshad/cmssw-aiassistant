"""Clearing a chat leaves nothing of it: memory, messages, routing records, and an answer that was still being worked out."""
import re
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from server import api_server, investigation
from server.api_server import ChatRequest, ChatResponse

SERVER = Path(api_server.__file__).parent


class ClearChatTests(unittest.TestCase):
    def setUp(self):
        self.sid = self.id()
        self.driver = MagicMock()
        for target, value in (("get_driver", lambda: self.driver), ("AI_SUPERVISOR_ENABLED", False), ("_recent_sessions", {}), ("_cleared_sessions", {})):
            patcher = patch.object(api_server, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def queries(self):
        return " ".join(c.args[0] for c in self.driver.session.return_value.__enter__.return_value.run.call_args_list)

    def test_every_store_is_emptied_and_other_chats_stay(self):
        for store in api_server._session_stores():
            store[self.sid] = store["other"] = "x"
            self.addCleanup(store.pop, "other", None)
        investigation.on_question(self.sid, "what is issue #52002 about?")
        self.assertEqual(api_server.reset(self.sid), {"ok": True})
        self.assertFalse([s for s in api_server._session_stores() if self.sid in s])
        self.assertTrue(all("other" in s for s in api_server._session_stores()))
        self.assertIsNone(investigation.active(self.sid))

    def test_the_question_text_in_the_database_goes_too(self):
        api_server.reset(self.sid)
        for part in ("HAS_TURN", "HAS_PLAN_DECISION", "ChatPendingPlan", "RouterShadowLog"):
            self.assertIn(part, self.queries())
        self.driver.close.assert_called()

    def test_a_failure_is_not_reported_as_cleared(self):
        with patch.object(api_server, "get_driver", side_effect=RuntimeError("down")), self.assertRaises(HTTPException):
            api_server.reset(self.sid)

    def test_no_store_used_per_session_is_missing_from_the_list(self):
        """A new per-chat store must be added to _session_stores()."""
        for name in ("api_server", "pr_cause", "github_ask"):
            module = __import__(f"server.{name}", fromlist=[name])
            used = set(re.findall(r"(?<![\w.])(_?[A-Za-z]\w*)(?:\[|\.get\(|\.pop\(|\.setdefault\()(?:sid|session_id)\b", (SERVER / f"{name}.py").read_text()))
            used -= {"_recent_sessions", "_cleared_sessions"}          # ids only
            stores = [getattr(module, n) for n in used if isinstance(getattr(module, n, None), dict)]
            self.assertTrue(stores, name)
            listed = {id(s) for s in api_server._session_stores()}
            self.assertEqual([n for n in used if isinstance(getattr(module, n, None), dict) and id(getattr(module, n)) not in listed], [], name)

    def test_an_answer_finishing_after_the_clear_is_erased(self):
        def answer(req):
            api_server.reset(self.sid)                                  # cleared while the answer is worked out
            api_server._session_questions[self.sid] = ["late"]
            return ChatResponse(answer="a", session_id=self.sid, route="x", citations=[])

        with patch.object(api_server, "_chat", answer):
            api_server.chat(ChatRequest(question="q", session_id=self.sid))
        self.assertNotIn(self.sid, api_server._session_questions)
        self.assertEqual(self.queries().count("HAS_TURN"), 2)

    def test_a_chat_that_was_not_cleared_is_kept(self):
        def answer(req):
            api_server._session_questions[self.sid] = ["q"]
            return ChatResponse(answer="a", session_id=self.sid, route="x", citations=[])

        self.addCleanup(api_server._session_questions.pop, self.sid, None)
        with patch.object(api_server, "_chat", answer):
            api_server.chat(ChatRequest(question="q", session_id=self.sid))
        self.assertIn(self.sid, api_server._session_questions)
        self.assertNotIn("DELETE", self.queries())

    def test_chats_not_used_for_long_leave_the_memory_only(self):
        with patch.object(investigation, "MAX_SESSIONS", 2):
            for sid in ("a", "b", "a", "c"):
                api_server._session_questions[sid] = ["q"]
                self.addCleanup(api_server._session_questions.pop, sid, None)
                api_server._used_now(sid)
        self.assertNotIn("b", api_server._session_questions)
        self.assertIn("a", api_server._session_questions)
        self.assertNotIn("DELETE", self.queries())


if __name__ == "__main__":
    unittest.main()
