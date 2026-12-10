"""Investigation state per session: one investigation per pasted error, focus rules, clarification, facts with their source."""
import unittest

from server import investigation as inv

MTD = """----- Begin Fatal Exception 03-Dec-2026 11:03:07 CET-----------------------
An exception of category 'ProductNotFound' occurred while
   [0] Processing  Event run: 1 lumi: 1 event: 4 stream: 1
   [1] Running path 'validation_step11'
   [2] Calling method for module MtdSimMergedClusterProducer/'mtdSimMergedClusterProducer'
Exception Message:
Principal::getByToken: Found zero products matching all criteria
Looking for type: std::vector<io_v1::MtdSimLayerCluster>
Looking for module label: mix
Looking for productInstanceName: MergedMtdTruthLC
----- End Fatal Exception -------------------------------------------------"""
EC = """----- Begin Fatal Exception 26-Sep-2026 07:08:18 CEST-----------------------
An exception of category 'EventCorruption' occurred while
   [0] Processing global begin Run run: 1
   [1] Calling method for module Pythia8HadronizerFilter/'generator'
Exception Message:
No LHERunInfoProduct present
----- End Fatal Exception -------------------------------------------------"""


class SignatureTests(unittest.TestCase):
    def test_product_not_found(self):
        self.assertEqual(inv.signature(MTD), {
            "category": "ProductNotFound", "module_type": "MtdSimMergedClusterProducer", "module_label": "mtdSimMergedClusterProducer",
            "product_type": "std::vector<io_v1::MtdSimLayerCluster>", "product_label": "mix", "product_instance": "MergedMtdTruthLC",
            "message": "Principal::getByToken: Found zero products matching all criteria"})
        self.assertEqual(inv.describe(inv.signature(MTD)),
                         "`ProductNotFound` in `MtdSimMergedClusterProducer`/`mtdSimMergedClusterProducer` missing `mix:MergedMtdTruthLC`")

    def test_plugin_not_found_without_block_markers(self):
        sig = inv.signature("An exception of category 'PluginNotFound' occurred while\n [0] Constructing the EventProcessor\n"
                            "Exception Message:\nUnable to find plugin 'btlrechit::BTLBaseRecHitSoAProducer@alpaka' in category 'X'.")
        self.assertEqual((sig["category"], sig["plugin"]), ("PluginNotFound", "btlrechit::BTLBaseRecHitSoAProducer@alpaka"))

    def test_two_errors_in_one_paste_stay_separate(self):
        errors = inv.split_errors("log start\n" + MTD + "\nmore log\n" + EC + "\nis this reported?")
        self.assertEqual([inv.signature(e)["category"] for e in errors], ["ProductNotFound", "EventCorruption"])
        unmarked = inv.split_errors("An exception of category 'A' occurred\nmsg one\nAn exception of category 'B' occurred\nmsg two")
        self.assertEqual([inv.signature(e)["category"] for e in unmarked], ["A", "B"])


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.sid = self.id()
        self.addCleanup(inv.forget, self.sid)

    def test_new_paste_starts_a_new_investigation(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        first = inv.active(self.sid)["id"]
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        inv.on_question(self.sid, MTD + "\nand this one?")
        self.assertNotEqual(inv.active(self.sid)["id"], first)
        self.assertEqual(inv.facts(self.sid), [])            # nothing from the first error leaks into the second

    def test_follow_up_keeps_the_active_investigation(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        inv.on_question(self.sid, "which code caused this exception?")
        self.assertEqual([f["number"] for f in inv.facts(self.sid, "reported_in")], [52002])

    def test_an_item_the_investigation_knows_keeps_it_a_new_one_switches(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        first = inv.active(self.sid)["id"]
        inv.on_question(self.sid, "what does issue #52002 say about the fix?")
        self.assertEqual(inv.active(self.sid)["id"], first)
        inv.on_question(self.sid, "and PR #52744?")
        self.assertNotEqual(inv.active(self.sid)["id"], first)
        self.assertEqual(inv.active(self.sid)["focus"], 52744)

    def test_another_subject_leaves_the_old_error(self):
        for other in ("what is the latest IB?", "where is 38634.99 failing?"):
            inv.on_question(self.sid, EC + "\nis this reported?")
            inv.on_question(self.sid, other)
            inv.on_question(self.sid, "what caused it?")
            self.assertIsNone(inv.active(self.sid), other)

    def test_this_exception_means_the_pasted_one_unless_another_failure_came_up(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.on_question(self.sid, "what is the latest IB?")
        inv.on_question(self.sid, "which code caused this exception?")
        self.assertEqual(inv.active(self.sid)["error"]["category"], "EventCorruption")
        inv.on_question(self.sid, "where is 38634.99 failing?")
        inv.on_question(self.sid, "which code caused this exception?")
        self.assertIsNone(inv.active(self.sid))

    def test_this_exception_with_two_pasted_errors_is_asked(self):
        for text in (EC + "\nis this reported?", MTD + "\nis this reported?", "what is the latest IB?"):
            inv.on_question(self.sid, text)
        self.assertIn("You pasted 2 errors", inv.on_question(self.sid, "which code caused this exception?")["clarify"])

    def test_the_cause_rule_still_knows_the_error_without_the_session_paste(self):
        from unittest.mock import patch
        from server import api_server, pr_cause
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.on_question(self.sid, "which PR fixed it?")
        api_server._session_pastes.pop(self.sid, None)
        with patch.object(pr_cause, "_paste_failure", return_value={"x": 1}) as failure:
            self.assertEqual(pr_cause._subject("which code caused this exception?", self.sid), {"x": 1})
        self.assertIn("No LHERunInfoProduct present", failure.call_args.args[0])

    def test_ambiguous_follow_up_asks_and_the_choice_answers_the_pending_question(self):
        inv.on_question(self.sid, MTD + "\n" + EC + "\nare these reported?")
        asked = inv.on_question(self.sid, "which code caused this?")
        self.assertIn("You pasted 2 errors", asked["clarify"])
        self.assertIn("1. `ProductNotFound`", asked["clarify"])
        self.assertIn("2. `EventCorruption`", asked["clarify"])
        chosen = inv.on_question(self.sid, "the second one")
        self.assertIsNone(chosen["clarify"])
        self.assertEqual(chosen["question"], "which code caused this?")
        self.assertEqual(inv.active(self.sid)["error"]["category"], "EventCorruption")
        self.assertIn("No LHERunInfoProduct present", chosen["chosen"])

    def test_a_question_with_its_own_subject_is_not_a_follow_up(self):
        for q in ["how many relvals failed in CMSSW_20_1_X_2026-12-08-2300?", "where is 38634.99 failing?", "is FWCore/Framework failing?",
                  "what is the latest IB?", "show me issue #52002"]:
            self.assertFalse(inv.is_follow_up(q), q)
        for q in ["which code caused this exception?", "which PR fixed it?", "why?", "and which file did the fix change?"]:
            self.assertTrue(inv.is_follow_up(q), q)


class MemoryTests(unittest.TestCase):
    """What is kept in memory has a limit, and clearing a chat removes its part."""

    def setUp(self):
        from unittest.mock import patch
        patcher = patch.object(inv, "_sessions", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_longest_unused_sessions_are_dropped(self):
        from unittest.mock import patch
        with patch.object(inv, "MAX_SESSIONS", 3):
            for sid in ("a", "b", "c"):
                inv.on_question(sid, EC + "\nis this reported?")
            inv.on_question("a", "which PR fixed it?")             # used again: "b" is now the oldest
            inv.on_question("d", EC + "\nis this reported?")
        self.assertEqual(list(inv._sessions), ["c", "a", "d"])
        self.assertEqual(inv.active("a")["error"]["category"], "EventCorruption")
        self.assertIsNone(inv.active("b"))

    def test_investigations_of_one_session_are_limited_and_ids_stay_unique(self):
        for number in range(inv.MAX_INVESTIGATIONS + 5):
            inv.on_question("s", f"what is issue #{50000 + number} about?")
        kept = inv._sessions["s"]["investigations"]
        self.assertEqual(len(kept), inv.MAX_INVESTIGATIONS)
        self.assertEqual(inv.active("s")["focus"], 50000 + inv.MAX_INVESTIGATIONS + 4)
        self.assertEqual(inv.active("s")["id"], f"inv{inv.MAX_INVESTIGATIONS + 5}")

    def test_the_same_error_repeated_in_a_log_is_one_error(self):
        again = MTD.replace("event: 4 stream: 1", "event: 7 stream: 3")
        inv.on_question("s", MTD + "\n" + again + "\nis this reported?")
        self.assertIsNone(inv.on_question("s", "which code caused this?")["clarify"])
        self.assertEqual(len(inv._sessions["s"]["investigations"]), 1)

    def test_modules_that_differ_only_in_a_number_stay_separate_and_any_listed_number_can_be_chosen(self):
        errors = [f"An exception of category 'A' occurred while\n [0] Calling method for module Maker/'maker{n}'\nException Message:\nid {n}{n} bad\n" for n in range(1, 7)]
        inv.on_question("s", "".join(errors))
        self.assertIn("You pasted 6 errors", inv.on_question("s", "which code caused this?")["clarify"])
        self.assertEqual(inv.on_question("s", "6")["question"], "which code caused this?")
        self.assertEqual(inv.active("s")["error"]["module_label"], "maker6")

    def test_a_huge_paste_is_kept_short(self):
        inv.on_question("s", "An exception of category 'A' occurred while\n" + "x" * 100_000)
        self.assertEqual(len(inv.active("s")["paste"]), inv.MAX_PASTE_CHARS)

    def test_clearing_the_chat_forgets_it(self):
        from unittest.mock import patch
        from server import api_server
        inv.on_question("s", EC + "\nis this reported?")
        with patch.object(api_server, "get_driver"):
            api_server.reset("s")
        self.assertIsNone(inv.active("s"))


class FactTests(unittest.TestCase):
    def setUp(self):
        self.sid = self.id()
        self.addCleanup(inv.forget, self.sid)
        inv.on_question(self.sid, EC + "\nis this reported?")

    def test_every_fact_has_its_turn_and_source_and_leads_are_not_confirmed(self):
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        inv.on_question(self.sid, "which PR fixed it?")
        inv.record(self.sid, "fixed_by", 52004, "PR", "issue_comment")
        inv.record(self.sid, "possibly_exposed_by", 52278, "PR", "ib_window")
        by_role = {f["role"]: f for f in inv.facts(self.sid)}
        self.assertEqual((by_role["reported_in"]["turn"], by_role["fixed_by"]["turn"]), (1, 2))
        self.assertFalse(by_role["reported_in"]["confirmed"])
        self.assertTrue(by_role["fixed_by"]["confirmed"])
        self.assertFalse(by_role["possibly_exposed_by"]["confirmed"])
        self.assertEqual(by_role["fixed_by"]["source"], "issue_comment")

    def test_same_fact_once(self):
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        self.assertEqual(len(inv.facts(self.sid)), 1)

    def test_findings_of_an_answer_are_kept_for_its_session(self):
        inv.start_answer()
        inv.found("reported_in", 52002, "Issue", "github_matching")
        inv.keep_findings(self.sid)
        inv.keep_findings(self.sid)
        self.assertEqual([f["number"] for f in inv.facts(self.sid)], [52002])

    def test_focus_text(self):
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        inv.record(self.sid, "fixed_by", 52004, "PR", "issue_comment")
        text = inv.focus_text(self.sid)
        self.assertIn("`EventCorruption` in `Pythia8HadronizerFilter`/`generator`", text)
        self.assertIn("reported in: Issue #52002", text)
        self.assertIn("fixed by: PR #52004", text)


if __name__ == "__main__":
    unittest.main()


class ChatFlowTests(unittest.TestCase):
    """Through chat(): clarification for an unclear follow-up, facts from the answer, focus for the rewrite."""

    def setUp(self):
        from unittest.mock import patch
        from server import api_server
        self.api = api_server
        self.sid = self.id()[-60:]
        self.addCleanup(inv.forget, self.sid)
        self.asked = []

        def answer(req):
            self.asked.append(req.question)
            return api_server.ChatResponse(answer="a", session_id=req.session_id, route="deterministic:x", citations=[])

        for target, value in (("AI_SUPERVISOR_ENABLED", False), ("_chat", answer), ("_store_chat_turns", lambda *a, **k: None)):
            patcher = patch.object(api_server, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, question):
        return self.api.chat(self.api.ChatRequest(question=question, session_id=self.sid))

    def test_unclear_follow_up_after_two_errors_is_asked_then_answered(self):
        self.ask(MTD + "\n" + EC + "\nare these reported?")
        clarify = self.ask("which code caused this?")
        self.assertEqual(clarify.route, "clarification:investigation")
        self.assertIn("Which one do you mean?", clarify.answer)
        self.ask("2")
        self.assertEqual(self.asked[-1], "which code caused this?")
        self.assertIn("No LHERunInfoProduct present", self.api._session_pastes[self.sid])

    def test_same_problem_items_of_the_ai_check_are_kept(self):
        def reported(req):
            inv.found("reported_in", 52002, "Issue", "github_matching")
            return self.api.ChatResponse(answer="a", session_id=req.session_id, route="deterministic:github_reported", citations=[])

        from unittest.mock import patch
        with patch.object(self.api, "_chat", reported):
            self.ask(EC + "\nis this reported?")
        self.assertEqual([(f["role"], f["number"], f["turn"]) for f in inv.facts(self.sid)], [("reported_in", 52002, 1)])

    def test_the_rewrite_step_sees_the_investigation_only_for_a_follow_up(self):
        from unittest.mock import patch
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.record(self.sid, "reported_in", 52002, "Issue", "github_matching")
        seen = []

        def routed(question, history):
            seen.append(history)
            return {"standalone": question, "known": ""}

        first = self.api.ChatResponse(answer="", session_id=self.sid, route=self.api._NEEDS_AI_ROUTE, citations=[])
        done = self.api.ChatResponse(answer="x", session_id=self.sid, route="ai:llm_validated", citations=[])
        with patch.object(self.api, "_ai_routed", routed), patch.object(self.api, "_ai_investigated", return_value=done):
            self.api._ai_supervise(self.api.ChatRequest(question="which code caused this exception?", session_id=self.sid), first, self.sid, [])
            self.api._ai_supervise(self.api.ChatRequest(question="how many relvals failed in CMSSW_20_1_X_2026-12-08-2300?", session_id=self.sid),
                                   first, self.sid, [])
        self.assertIn("reported in: Issue #52002", seen[0][-1]["answer"])
        self.assertEqual(seen[1], [])
