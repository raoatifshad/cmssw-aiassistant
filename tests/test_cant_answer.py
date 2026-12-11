"""Dead ends shown as "I can't answer that yet" with the IB dashboard link, only when CANT_ANSWER=on."""
import contextvars
import time
import unittest
from unittest.mock import MagicMock, patch

from server import api_server, cant_answer
from server.api_server import ChatAction, ChatRequest, ChatResponse

NO_EVIDENCE = "No imported local evidence is available for the selected `relval` request. I did not broaden the category or scope."
UNMATCHED = "I couldn't match that to a specific local answer. Try one of these, or name an Integration Build tag, PR number, or workflow ID directly."
BUSY = "This is taking longer than usual to look up right now. Please try again in a moment."


class KindTests(unittest.TestCase):
    def test_the_dead_ends(self):
        self.assertEqual(cant_answer.kind(NO_EVIDENCE), "none")
        self.assertEqual(cant_answer.kind(UNMATCHED), "menu")
        self.assertEqual(cant_answer.kind("This question needs more time than the chat allows (150 s), so I stopped."), "busy")
        self.assertEqual(cant_answer.kind("I couldn't find evidence specific to this question in the imported data."), "none")
        self.assertEqual(cant_answer.kind(BUSY), "busy")

    def test_after_a_note(self):
        self.assertEqual(cant_answer.kind("_I read this as: failed RelVals_\n\n" + NO_EVIDENCE), "none")
        self.assertEqual(cant_answer.kind("**Still being imported, so this can change:** x.\n\n" + BUSY), "busy")

    def test_a_fact_in_bold_first_is_an_answer(self):
        self.assertIsNone(cant_answer.kind("**`ProductNotFound`:** 5 RelVal(s) show it.\n\n" + NO_EVIDENCE))

    def test_answers_are_kept(self):
        for answer in ("3 RelVals failed in `CMSSW_20_1_X_2026-12-10-2300`.", "", None,
                       "Workflow 1.0 passed. No imported local evidence is available for its exception."):
            self.assertIsNone(cant_answer.kind(answer), answer)
            self.assertIsNone(cant_answer.reply(answer), answer)

    def test_reply_has_the_dashboard_link(self):
        text = cant_answer.reply(NO_EVIDENCE)
        self.assertTrue(text.startswith("I can't answer that yet"))
        self.assertIn(f"]({cant_answer.DASHBOARD_URL})", text)
        self.assertNotIn("buttons", text)
        self.assertIn("buttons below", cant_answer.reply(NO_EVIDENCE, has_buttons=True))
        self.assertTrue(cant_answer.is_reply(text))
        self.assertFalse(cant_answer.is_reply(NO_EVIDENCE))

    def test_a_menu_keeps_its_text(self):
        text = cant_answer.reply(UNMATCHED, has_buttons=True)
        self.assertTrue(text.startswith(UNMATCHED + "\n\n"))
        self.assertIn(f"]({cant_answer.DASHBOARD_URL})", text)
        self.assertTrue(cant_answer.reply(BUSY).startswith("I can't answer that right now"))
        self.assertNotIn("<", text)


class ChatTests(unittest.TestCase):
    def ask(self, answer, enabled, actions=None):
        current = ChatResponse(answer=answer, session_id="s-cant", route="capability:relval:no_evidence", citations=[], actions=actions or [])
        with patch.object(cant_answer, "ENABLED", enabled), patch.object(api_server, "QUESTION_FORM", "off"), \
                patch.object(api_server, "AI_SUPERVISOR_ENABLED", False), patch.object(api_server, "_chat", return_value=current), \
                patch.object(api_server, "next_suggestions", return_value=[]):
            # in its own context: the answer deadline it sets must not reach other tests
            return contextvars.copy_context().run(api_server._chat_within_limit, ChatRequest(question="failed relvals", session_id=None))

    def test_off_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            import importlib
            self.assertFalse(importlib.reload(cant_answer).ENABLED)
        importlib.reload(cant_answer)
        self.assertEqual(self.ask(NO_EVIDENCE, False).answer, NO_EVIDENCE)

    def test_on_replaces_only_dead_ends(self):
        response = self.ask(NO_EVIDENCE, True)
        self.assertTrue(response.answer.startswith("I can't answer that yet"))
        self.assertEqual(response.route, "capability:relval:no_evidence")
        self.assertEqual(self.ask("3 RelVals failed.", True).answer, "3 RelVals failed.")

    def test_on_keeps_the_buttons(self):
        buttons = [ChatAction(label="Latest IB", question="what is the latest IB")]
        response = self.ask(NO_EVIDENCE, True, actions=buttons)
        self.assertIn("buttons below", response.answer)
        self.assertEqual(response.actions, buttons)

    def test_on_when_the_answer_is_cut_off(self):
        so_far = ChatResponse(answer=NO_EVIDENCE, session_id="s-cut", route="capability:relval:no_evidence", citations=[])

        def slow(req):
            api_server._ANSWER_SO_FAR.get().append(so_far)
            time.sleep(1)
        for enabled, starts in ((True, "I can't answer that yet"), (False, NO_EVIDENCE)):
            with patch.object(cant_answer, "ENABLED", enabled), patch.object(api_server, "ANSWER_TIME_LIMIT_S", 0.2), \
                    patch.object(api_server, "_chat_within_limit", slow), patch.object(api_server, "next_suggestions", return_value=[]):
                self.assertTrue(api_server.chat(ChatRequest(question="q")).answer.startswith(starts))
        with patch.object(cant_answer, "ENABLED", True), patch.object(api_server, "ANSWER_TIME_LIMIT_S", 0.2), \
                patch.object(api_server, "_chat_within_limit", lambda req: time.sleep(1)), patch.object(api_server, "next_suggestions", return_value=[]):
            self.assertTrue(api_server.chat(ChatRequest(question="q")).answer.startswith("I can't answer that right now"))


class FeedbackTests(unittest.TestCase):
    def test_feedback_on_a_replaced_answer_links_the_newest_turn(self):
        session = MagicMock()
        api_server._link_feedback(session, "f1", "s1", cant_answer.reply(NO_EVIDENCE))
        self.assertTrue(session.run.call_args.kwargs["replaced"])
        api_server._link_feedback(session, "f2", "s1", "3 RelVals failed.")
        self.assertFalse(session.run.call_args.kwargs["replaced"])


if __name__ == "__main__":
    unittest.main()
