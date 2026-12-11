"""Time limits of a chat answer: the AI investigation stops at its deadline and the answer found so far
stands; the endpoint never waits longer than its own limit."""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from server import agent
from server import api_server
from server.agent import ANSWER_DEADLINE, TIME_LIMIT_ERROR, KGChatSession, seconds_left
from server.api_server import ChatRequest, ChatResponse


def _response(text: str) -> ChatResponse:
    return ChatResponse(answer=text, session_id="s", route="deterministic:x", citations=[])


class EndpointLimitTests(unittest.TestCase):
    def test_a_slow_answer_gets_a_short_message_in_time(self):
        def slow(req):
            time.sleep(1.0)
            return _response("late")

        with patch.object(api_server, "ANSWER_TIME_LIMIT_S", 0.2), patch.object(api_server, "_chat_within_limit", slow):
            started = time.monotonic()
            result = api_server.chat(ChatRequest(question="which code caused this exception?", session_id="t1"))
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(result.route, "timeout")
        self.assertIn("narrower question", result.answer)
        self.assertEqual(result.session_id, "t1")

    def test_the_rules_answer_is_shown_when_only_the_ai_check_is_late(self):
        def late_check(req, first, sid, history):
            time.sleep(1.0)
            return first, ""

        for route, shown in (("deterministic:x", "deterministic:x"), (api_server._NEEDS_AI_ROUTE, "timeout")):   # nothing found yet: the message
            first = ChatResponse(answer="found by the rules", session_id="t4", route=route, citations=[])
            with patch.object(api_server, "ANSWER_TIME_LIMIT_S", 0.3), patch.object(api_server, "AI_SUPERVISOR_ENABLED", True), \
                    patch.object(api_server, "_llm_client", MagicMock()), patch.object(api_server, "_chat", return_value=first), \
                    patch.object(api_server, "_ai_supervise", late_check), patch.object(api_server, "_store_chat_turns"):
                self.assertEqual(api_server.chat(ChatRequest(question="give me the morning report", session_id="t4")).route, shown)
                time.sleep(0.9)                        # the late check ends before the patches do

    def test_a_better_answer_than_the_rules_gets_less_time(self):
        seen = {}

        def investigated(sid, question, standalone, fallback):
            seen["left"] = seconds_left()
            return _response("new")

        for route, low, high in (("capability:x", 20, 30), (api_server._NEEDS_AI_ROUTE, 80, 90)):
            first = ChatResponse(answer="found by the rules", session_id="t5", route=route, citations=[])
            with patch.object(api_server, "AI_SUPERVISOR_ENABLED", True), patch.object(api_server, "_llm_client", MagicMock()), patch.object(api_server, "_chat", return_value=first), \
                    patch.object(api_server, "_store_chat_turns"), patch.object(api_server, "_ai_judged", return_value={"fits": False, "problem": "another topic", "standalone_question": ""}), \
                    patch.object(api_server, "_ai_routed", return_value={"standalone": "give me the morning report", "known": ""}), patch.object(api_server, "_ai_investigated", investigated):
                api_server.chat(ChatRequest(question="give me the morning report", session_id="t5"))
            self.assertTrue(low < seen["left"] <= high, (route, seen))

    def test_an_answer_in_time_is_returned_unchanged(self):
        with patch.object(api_server, "_chat_within_limit", return_value=_response("fine")):
            self.assertEqual(api_server.chat(ChatRequest(question="q", session_id="t2")).answer, "fine")

    def test_the_answer_runs_with_the_ai_deadline_set(self):
        seen = {}

        def answer(req):
            seen["left"] = seconds_left()
            return _response("ok")

        with patch.object(api_server, "AI_SUPERVISOR_ENABLED", False), patch.object(api_server, "_chat", answer), \
                patch.object(api_server, "AI_TIME_LIMIT_S", 90):
            api_server.chat(ChatRequest(question="q", session_id="t3"))
        self.assertTrue(80 < seen["left"] <= 90, seen)
        self.assertIsNone(seconds_left())          # the caller's own context is untouched


def _reply(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])


class AgentDeadlineTests(unittest.TestCase):
    def _session(self, client):
        return KGChatSession(openai_client=client, model="glm-5.3-flash-int4", tools_registry={}, system_prompt="s")

    def _with_deadline(self, seconds):
        token = ANSWER_DEADLINE.set(time.monotonic() + seconds)
        self.addCleanup(ANSWER_DEADLINE.reset, token)

    def test_no_new_round_after_the_deadline(self):
        client = MagicMock()
        self._with_deadline(-1)
        self.assertEqual(self._session(client).ask("q"), TIME_LIMIT_ERROR)
        client.chat.completions.create.assert_not_called()

    def test_a_call_never_waits_past_the_deadline(self):
        client = MagicMock()
        client.chat.completions.create.return_value = _reply("answer")
        self._with_deadline(30)
        self.assertEqual(self._session(client).ask("q"), "answer")
        self.assertLessEqual(client.chat.completions.create.call_args.kwargs["timeout"], 30)

    def test_without_a_deadline_the_usual_timeout(self):
        client = MagicMock()
        client.chat.completions.create.return_value = _reply("answer")
        self._session(client).ask("q")
        self.assertEqual(client.chat.completions.create.call_args.kwargs["timeout"], 45)

    def test_no_retry_when_the_failed_call_used_up_the_time(self):
        client = MagicMock()

        def timed_out(**request):
            ANSWER_DEADLINE.set(time.monotonic() - 1)     # the call took the rest of the time
            raise TimeoutError("Request timed out.")

        client.chat.completions.create.side_effect = timed_out
        self._with_deadline(30)
        self.assertEqual(self._session(client).ask("q"), TIME_LIMIT_ERROR)
        self.assertEqual(client.chat.completions.create.call_count, 1)


if __name__ == "__main__":
    unittest.main()
