"""Plain build questions read without the AI, and their answers counted as on the IB dashboard."""
import unittest
from unittest.mock import patch

from server import api_server, build_answers as ba, build_form as bf
from server.api_server import ChatRequest

TAG = "CMSSW_20_1_X_2026-12-08-2300"
ROW = {"tag": TAG, "arch": "el9_amd64_gcc14", "flavour": None, "built": "passed", "relvals": 965, "das": 1, "failed": 2, "known": 7, "units": 389, "units_failed": 1}


class ReadTests(unittest.TestCase):
    def form(self, question):
        reading = bf.read(question)
        self.assertEqual(reading.kind, "form", f"{question}: {reading.reason}")
        return {k: v for k, v in reading.form.items() if v != bf.DEFAULTS[k]}

    def test_plain_questions(self):
        for question, expected in (("what is failing in the latest IB?", {}), ("lates ib relval failurs", {"subject": "relvals"}), ("is the 20_1 ASAN IB ok?", {"release": "20_1", "flavour": "ASAN"}),
                                   ("how many unit tests fail on arm", {"subject": "unit_tests", "operation": "count", "arch": ["aarch64"]}),
                                   ("unit test failures in the latest IB for aarch64 only", {"subject": "unit_tests", "arch": ["aarch64"]}), ("what is new in the latest IB?", {"change": "new"}),
                                   ("did the latest CLANG IB compile", {"subject": "compilation", "flavour": "CLANG"}),
                                   (f"failed relvals in {TAG} on el9_amd64_gcc14", {"subject": "relvals", "tag": TAG, "release": "20_1", "arch": ["el9_amd64_gcc14"], "chosen": False})):
            self.assertEqual(self.form(question), expected, question)

    def test_anything_more_special_is_left_alone(self):
        for question in (f"give me the workflows NOT failing in {TAG}", f"which relvals didn't fail in {TAG}", "is testVolumes failing?", "does it fail in 12_4?", "why is 539.0 failing", "any problems in IOPool?",
                         "which architecture has the most failures in the latest IB?", "delete the failing relvals", "what failed yesterday", "is there a new IB", "new relvals in the latest IB", "ok thanks", "what is the latest IB",
                         "and unit tests?", "is that test failing now?", "failures in 20_1 and 17_0", "compare the last two builds", "build warnings in the latest IB",
                         "failures in the last 3 builds", "is there an issue about failing relvals", "what's the error?", "what is failing only on el10?", "which relvals fail on all architectures in the latest IB?", "tell me a joke about compilers", "what failed in August?", "failed relvals\nin the latest IB"):
            self.assertNotEqual(bf.read(question).kind, "form", question)


class ContinuedTests(unittest.TestCase):
    BEFORE = {**bf.DEFAULTS, "subject": "relvals", "tag": TAG, "release": "20_1", "arch": ["aarch64"], "chosen": False}

    def test_the_same_build_with_a_change(self):
        for question, changed in (("are they new?", {"change": "new"}), ("and unit tests?", {"subject": "unit_tests"}), ("and on el8?", {"arch": ["el8"]}), ("how many relvals are failing there?", {"operation": "count"}),
                                  ("and ASAN?", {"flavour": "ASAN", "tag": None, "arch": []}), ("what got fixed?", {"change": "fixed"})):
            reading = bf.read_continued(question, self.BEFORE)
            self.assertEqual(reading.form, {**self.BEFORE, **changed}, question)
        self.assertEqual(bf.read_continued("how many was that?", self.BEFORE).form["operation"], "count")
        self.assertIsNone(bf.read_continued("only el10", {**self.BEFORE, "chosen": True}).form["tag"])
        self.assertEqual(bf.read("how many failures in the latest IB").form["operation"], "count")
        self.assertEqual(bf.read_continued("only el10", self.BEFORE).form["tag"], TAG)

    def test_other_questions_are_left_alone(self):
        for question in ("why?", "thanks", "why does it fail?", "has it been reported?", "what about 539.0?", "compare it with CMSSW_20_1_X_2026-12-07-2300", "which one is new?", "what's the error?", "is there a newer IB?"):
            self.assertEqual(bf.read_continued(question, self.BEFORE).kind, "other", question)


class AnswerTests(unittest.TestCase):
    def answer(self, rows, newest=TAG, **form):
        def run(query, params):
            if "LIMIT 1" in query and "toInteger(split" in query:
                return [{"tag": newest}] if newest else []
            if "parent_tag" in query:
                return []
            if "RAN_RELVAL]->(r:RelVal) WHERE" in query:
                return [{"id": "1.0", "name": "A", "status": "FAILED", "code": 256}, {"id": "2.0", "name": "B", "status": "FAILED", "code": 1}, {"id": "3.0", "name": "C", "status": "DAS_ERROR", "code": 0}]
            if "status:'FAILED'" in query:
                return [{"name": "Pkg/Sub"}]
            return [dict(r) for r in rows]

        with patch.object(ba, "_run_query", run):
            return (ba.answer({**bf.DEFAULTS, **form}) or (None,))[0]

    def test_das_errors_count_as_failing_and_known_errors_do_not(self):
        text = self.answer([ROW], subject="relvals")
        self.assertIn("| `el9_amd64_gcc14` | **3** of 965 (1 DAS error) | 7 |", text)
        self.assertIn("`3.0` C (DAS error", text)

    def test_no_result_is_not_zero(self):
        text = self.answer([{**ROW, "relvals": 0, "units": 0, "failed": 0, "das": 0, "units_failed": 0}], tag=TAG)
        self.assertEqual(text.count("no results yet"), 2)
        self.assertNotIn("**0**", text)

    def test_an_old_newest_build_is_said(self):
        self.assertIn("days old", self.answer([ROW], newest="CMSSW_20_1_X_2026-01-01-2300"))
        self.assertNotIn("days old", self.answer([ROW], tag="CMSSW_20_1_X_2026-01-01-2300"))

    def test_build_errors_are_shown_by_the_current_chatbot(self):
        self.assertIsNone(self.answer([{**ROW, "built": "error"}], tag=TAG, subject="compilation"))
        self.assertIn("**build errors**", self.answer([{**ROW, "built": "error"}], tag=TAG))

    def test_an_unknown_build_goes_to_the_current_chatbot(self):
        self.assertIsNone(self.answer([], tag="CMSSW_99_9_X_2026-01-01-0000"))
        self.assertIsNone(self.answer([], newest=None, release="99_9"))


class ChatTests(unittest.TestCase):
    def ask(self, question, sid):
        with patch.object(api_server, "QUESTION_FORM", "on"), patch.object(api_server, "AI_SUPERVISOR_ENABLED", False), patch.object(api_server, "_store_chat_turns"), \
                patch.object(api_server, "_form_response", side_effect=lambda req: (None, req)), patch.object(api_server, "_with_partial_build_note", side_effect=lambda text, q: text), \
                patch.object(ba, "answer", return_value=(f"_Understood as: x in {TAG}_\n\ncompared with `CMSSW_20_1_X_2026-12-07-2300`", TAG)), \
                patch.object(api_server, "_chat", side_effect=lambda req: api_server.ChatResponse(answer="current", session_id=sid, route="r", citations=[])):
            return api_server.chat(ChatRequest(question=question, session_id=sid))

    def test_a_question_without_a_build_follows_the_conversation(self):
        sid = self.id()
        self.addCleanup(api_server._forget_in_memory, sid)
        self.assertEqual(self.ask("which relvals are failing?", sid).route, "deterministic:build_form_relvals")
        self.assertEqual(api_server._latest_ib_contexts[sid], TAG)
        self.assertEqual(self.ask("are they new?", sid).route, "deterministic:build_form_relvals")
        self.assertEqual(self.ask("which unit tests are failing?", sid).route, "deterministic:build_form_unit_tests")
        self.assertEqual(bf.last[sid]["tag"], TAG)
        api_server.question_form.last[sid] = {"form": {}, "items": []}
        self.ask("what is failing in the latest IB?", sid)
        self.assertNotIn(sid, api_server.question_form.last)
        self.assertEqual(self.ask("why is 1.0 failing?", sid).answer, "current")
        self.assertEqual(self.ask("which unit tests are failing?", sid).answer, "current")


if __name__ == "__main__":
    unittest.main()
