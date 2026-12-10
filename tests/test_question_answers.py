"""Answers from a checked form: fixed queries with parameters, honest about what the data can't say."""
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from server import api_server, question_answers as qa, question_form as qf
from server.api_server import ChatRequest

NOW = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
ROW = {"number": 7, "title": "a title", "merged": "2026-12-09T10:00:00Z", "state": "closed", "created": None, "closed": None, "author": "ann"}


class PeriodTests(unittest.TestCase):
    def test_periods(self):
        for period, expected in (("today", ("2026-12-10", "2026-12-11")), ("yesterday", ("2026-12-09", "2026-12-10")), ("this week", ("2026-12-07", "2026-12-11")),
                                 ("last week", ("2026-11-30", "2026-12-07")), ("last month", ("2026-11-01", "2026-12-01")), ("last 7 days", ("2026-12-03", "2026-12-11")),
                                 ("2026-12", ("2026-12-01", "2027-01-01")), ("2025", ("2025-01-01", "2026-01-01")), ("last year", ("2025-01-01", "2026-01-01"))):
            self.assertEqual(qa.period_range(period, date(2026, 12, 10)), expected, period)


class AnswerTests(unittest.TestCase):
    def answer(self, total=1, rows=(ROW,), reach="2026-12-09T00:00:00Z", **form):
        self.queries = []

        def run(query, params):
            self.queries.append((query, params))
            if "max(coalesce" in query:
                return [{"t": reach}]
            return [{"n": total}] if "count(" in query else [dict(r) for r in rows]

        with patch.object(qa, "_run_query", run), patch.object(qa, "issue_fix_links", return_value=[]):
            return qa.answer({**qf.DEFAULTS, **form}, "q", pr_card=lambda q: ("card", []), issue_card=lambda n: "issue card", fix_lines=lambda n: ["fix"], data_note=lambda: "note", now=NOW)

    def test_newest_goes_by_number_and_newest_merged_by_merge_date(self):
        self.assertIn("**PR #7** - a title (merged 2026-12-09, by `ann`)", self.answer(entity="pr", limit=1))
        self.assertIn("x.number DESC", self.queries[1][0])
        self.answer(entity="pr", limit=1, state="merged")
        self.assertIn("x.merged_at DESC", self.queries[1][0])

    def test_values_are_parameters(self):
        text = "x') DETACH DELETE x //"
        self.answer(entity="issue", topic=text, author="o'neil")
        for query, _ in self.queries:
            self.assertNotIn("DELETE", query)
            self.assertNotIn("o'neil", query)

    def test_a_workflow_number_is_matched_whole(self):
        self.answer(entity="issue", topic="1.0")
        import re
        pattern = re.compile(self.queries[0][1]["topic_re"])
        self.assertTrue(pattern.fullmatch("fails in 1.0."))
        self.assertFalse(pattern.fullmatch("11.0 and 1.01 and v3.1.0"))

    def test_a_short_topic_is_matched_at_the_start_of_a_word(self):
        self.answer(entity="issue", topic="ASAN")
        import re
        pattern = re.compile(self.queries[0][1]["starts"][0])
        self.assertTrue(pattern.fullmatch("the ASAN build"))
        self.assertFalse(pattern.fullmatch("by Hasan"))

    def test_nothing_about_a_topic_goes_to_the_current_chatbot(self):
        self.assertIsNone(self.answer(total=0, rows=(), entity="issue", topic="muon"))
        self.assertIn("None found", self.answer(total=0, rows=(), entity="issue", state="open"))

    def test_a_period_after_the_data_is_not_zero(self):
        self.assertIn("I can't tell", self.answer(total=0, rows=(), entity="issue", period="today"))
        self.assertIn("None found", self.answer(total=0, rows=(), entity="pr", state="merged", period="today"))

    def test_one_item_starts_with_its_state(self):
        row = {**ROW, "is_issue": False}
        self.assertIn("**PR #5** was merged on 2026-12-09; opened by `ann`.\n\ncard", self.answer(rows=(row,), entity="both", operation="show", number=5))
        self.assertIn("#5 is a PR, not an issue.", self.answer(rows=(row,), entity="issue", operation="show", number=5))
        self.assertIsNone(self.answer(rows=(), entity="pr", operation="show", number=5))

    def test_no_fix_link_goes_to_the_current_chatbot(self):
        self.assertIsNone(self.answer(entity="pr", operation="fixes", number=5))


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.sid = self.id()
        for target, value in (("_store_chat_turns", lambda *a, **k: None), ("_llm_client", object()), ("_form_failures", {"count": 0, "until": 0.0})):
            patcher = patch.object(api_server, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(api_server._forget_in_memory, self.sid)

    def ask(self, question, reading, text="text", mode="on"):
        with patch.object(api_server, "QUESTION_FORM", mode), patch.object(api_server, "AI_SUPERVISOR_ENABLED", False), patch.object(qf, "read", return_value=reading) as read, \
                patch.object(api_server, "_form_text", return_value=text), patch.object(api_server, "_log_silent_form") as silent, \
                patch.object(api_server, "_chat", side_effect=lambda req: api_server.ChatResponse(answer="current", session_id=self.sid, route="r", citations=[])):
            response = api_server.chat(ChatRequest(question=question, session_id=self.sid))
        self.read, self.silent = read, silent
        return response

    def test_off_by_default_and_silent_never_answers(self):
        form = qf.Reading("form", form={**qf.DEFAULTS, "entity": "pr"})
        self.assertEqual(self.ask("latest PRs", form, mode="off").answer, "current")
        self.read.assert_not_called()
        self.assertEqual(self.ask("latest PRs", form, mode="silent").answer, "current")
        self.silent.assert_called_once()

    def test_the_form_answers_or_hands_over(self):
        self.assertEqual(self.ask("latest PRs", qf.Reading("form", form={**qf.DEFAULTS, "entity": "pr"})).route, "deterministic:form_list")
        for reading in (qf.Reading("other"), qf.Reading("rejected"), qf.Reading("no_reply")):
            self.assertEqual(self.ask("latest PRs", reading).answer, "current")
        self.assertEqual(self.ask("latest PRs", qf.Reading("form", form={**qf.DEFAULTS, "entity": "pr"}), text=None).answer, "current")

    def test_a_workflow_is_left_to_the_current_chatbot(self):
        self.assertEqual(self.ask("is 12.5 reported?", qf.Reading("form", form={**qf.DEFAULTS, "entity": "both", "topic": "12.5"})).answer, "current")

    def test_a_reply_to_the_chatbots_own_question_is_left_alone(self):
        with patch.dict(api_server._pending_relval_scopes, {self.sid: {"stage": "ib"}}):
            self.assertEqual(self.ask("all", qf.Reading("form", form={**qf.DEFAULTS, "entity": "pr"})).answer, "current")
        self.read.assert_not_called()

    def test_asking_back(self):
        asked = self.ask("show me the issue", qf.check({"entity": "issue", "operation": "show", "amount": "several"}, "show me the issue"))
        self.assertEqual(asked.answer, "Which issue number do you mean?")
        self.assertEqual(self.ask("52002", qf.Reading("other")).route, "deterministic:form_show")

    def test_failures_pause_the_form(self):
        for _ in range(3):
            self.ask("latest PRs", qf.Reading("no_reply", reason="APITimeoutError"))
        self.assertEqual(self.ask("latest PRs", qf.Reading("form", form={**qf.DEFAULTS, "entity": "pr"})).answer, "current")
        self.read.assert_not_called()



if __name__ == "__main__":
    unittest.main()
