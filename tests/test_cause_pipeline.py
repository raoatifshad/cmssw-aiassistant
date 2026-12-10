"""'Which code caused this?' about an investigated error: issue, fix and code in a fixed order, roles kept apart, nothing guessed."""
import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from server import cause_pipeline as cp
from server import investigation as inv
from tests.test_investigation import EC, MTD

ISSUE = {"number": 52002, "title": "Many workflows failing", "state": "closed", "created_at": "2026-09-28T08:00:00Z"}
OLD_ISSUE = {"number": 47882, "title": "RNTUPLE", "state": "closed", "created_at": "2025-04-16T08:00:00Z"}
CODE = "-   264 if \"GEN\" in steps:\n+   267 if foundLocalPU and \"GEN\" in steps:"
OK_CHANGE = {"status": "ok", "files_inspected": 1, "pieces_omitted": 0, "patch_read_completely": True, "note": "",
             "pieces": [{"file": "Configuration/PyReleaseValidation/python/WorkFlowRunner.py", "in": "def closeCmd(i,ID):", "code": CODE, "lines_omitted": 0}]}
PAGE = {"status": "unavailable", "note": 'The code changes of this PR are not available: the GitHub backup saved an error page ("Too many requests") instead of the patch. Never guess them.'}
GOOD = "`WorkFlowRunner.py` skipped the input for every step with `GEN`; now only when `foundLocalPU` is set."


def link(pr, kind="FIXES", merged="2026-09-29T20:00:00Z"):
    return {"issue": 52002, "link": kind, "pr": pr, "title": f"title {pr}", "merged_at": merged, "state": "closed", "source": "issue_comment", "evidence": f"#{pr} should solve it."}


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.sid = self.id()
        self.addCleanup(inv.forget, self.sid)

    def ask(self, question="which code caused this exception?", paste=EC, issues=(ISSUE,), links=(), changes=None, window=None, reply=GOOD, established=True):
        self.client = MagicMock()
        create = self.client.with_options.return_value.chat.completions.create
        create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"explanation": reply, "established": established})))])
        if paste:
            inv.on_question(self.sid, paste + "\nis this reported?")
        inv.on_question(self.sid, question)
        with patch.object(cp, "_run_query", return_value=[dict(i) for i in issues]), patch.object(cp, "issue_fix_links", return_value=list(links)), \
                patch.object(cp, "read_github_item", return_value={"description": "GEN steps get no input", "comments": []}), \
                patch.object(cp, "read_pr_changes", side_effect=lambda n, names: (changes or {}).get(n, OK_CHANGE)), patch.object(cp, "_window_lead", return_value=window):
            result = cp.answer(question, self.sid, self.client, ["m1", "m2"], lambda merged, state: "merged" if merged else "closed, no merge recorded", lambda: "note")
        self.calls = create.call_count
        return result


class AnswerTests(PipelineCase):
    def test_cause_with_fix_and_code_in_one_ai_call(self):
        text, route = self.ask(links=[link(52004)])
        self.assertEqual((route, self.calls), ("llm:investigation_cause", 1))
        for part in (GOOD, "**Reported in:** Issue #52002", "**Fixed by:** PR #52004", "WorkFlowRunner.py", "foundLocalPU and", "```diff",
                     "**Introduced by:** not established", "no IB window found for this occurrence"):
            self.assertIn(part, text)
        roles = {(f["role"], f["number"], f["confirmed"]) for f in inv.facts(self.sid)}
        self.assertLessEqual({("reported_in", 52002, True), ("fixed_by", 52004, True), ("source_code", 52004, True)}, roles)

    def test_diff_not_available_is_said_and_code_from_nowhere_is_dropped(self):
        text, route = self.ask(links=[link(52744)], changes={52744: PAGE}, reply="The input must be `mixData:MergedMtdTruthLC`.")
        self.assertIn("**Code of PR #52744: not available.**", text)
        self.assertIn("Too many requests", text)
        self.assertNotIn("mixData", text)
        self.assertEqual(self.calls, 2)                                        # written again once, then not shown
        self.assertEqual(route, "deterministic:investigation_cause")
        self.assertIn("**Fixed by:** PR #52744", text)

    def test_issue_without_a_fix(self):
        text, _ = self.ask(reply="The text does not say more.", established=False)
        self.assertIn("**Fix:** none named on GitHub", text)
        self.assertIn("doesn't establish the cause", text)
        self.assertNotIn("```diff", text)

    def test_unmerged_fix_is_only_proposed(self):
        text, _ = self.ask("which PR fixed it?", links=[link(52512, merged=None)])
        self.assertIn("**Proposed fix:** PR #52512", text)
        self.assertNotIn("Fixed by", text)

    def test_several_fixes_are_all_named(self):
        text, _ = self.ask("which PR fixed it?", links=[link(52432), link(52539), link(52544)])
        for n in (52432, 52539, 52544):
            self.assertIn(f"**Fixed by:** PR #{n}", text)
        self.assertIn("3 PRs are named as fixes", text)

    def test_exposed_and_introduced_keep_their_roles(self):
        text, _ = self.ask(links=[link(52004), link(51939, "INTRODUCED")], window={"number": 52278, "title": "Enable", "first_bad": "CMSSW_20_1_X_2026-12-03-2300"})
        self.assertIn("**Introduced by:** PR #51939", text)
        self.assertIn("**Possibly exposed by:** PR #52278", text)
        self.assertIn("Timing only, not proof", text)

    def test_fix_questions_need_no_ai(self):
        text, route = self.ask("which PR fixed it?", links=[link(52004)])
        self.assertEqual((route, self.calls), ("deterministic:investigation_fix", 0))
        self.assertNotIn("```diff", text)
        text, route = self.ask("which file did the fix change?", links=[link(52004)])
        self.assertEqual((route, self.calls), ("deterministic:investigation_fix_code", 0))
        self.assertIn("WorkFlowRunner.py", text)

    def test_ai_not_reachable_still_gives_the_facts(self):
        with patch.object(cp, "explain", return_value=None):
            text, route = self.ask(links=[link(52004)])
        self.assertEqual(route, "deterministic:investigation_cause")
        self.assertIn("foundLocalPU", text)


class WhenTests(PipelineCase):
    def test_no_issue_or_no_investigation_leaves_the_question_to_the_other_rules(self):
        self.assertIsNone(self.ask(issues=()))
        inv.forget(self.sid)
        self.assertIsNone(self.ask(paste=None))

    def test_another_subject_in_between_ends_the_investigation(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.on_question(self.sid, "where is 38634.99 failing?")
        self.assertIsNone(self.ask(paste=None))

    def test_a_named_issue_becomes_the_subject(self):
        inv.on_question(self.sid, EC + "\nis this reported?")
        inv.on_question(self.sid, "what is issue #52431 about?")
        text, _ = self.ask("which PR fixed it?", paste=None, issues=[{**ISSUE, "number": 52431}], links=[link(52539)])
        self.assertIn("**The fix: Issue #52431**", text)

    def test_intents(self):
        for q, want in {"which code caused this exception?": "cause", "what is the root cause?": "cause", "what caused it?": "cause",
                        "where is the problematic configuration?": "cause", "which PR fixed it?": "fix", "is it fixed?": "fix", "which file did the fix change?": "fix_code",
                        "which code lines did the fix change?": "fix_code", "which PR caused it?": None, "which PR exposed this failure?": None, "who wrote it?": None}.items():
            self.assertEqual(cp.wants(q), want, q)


class MatchTests(unittest.TestCase):
    def test_the_paste_date_picks_the_issue(self):
        with patch.object(cp, "_run_query", return_value=[dict(ISSUE), dict(OLD_ISSUE)]):
            self.assertEqual(cp.matching_issues(inv.signature(EC), datetime(2025, 4, 15))[0]["number"], 47882)
            self.assertEqual(cp.matching_issues(inv.signature(EC), cp.paste_date(EC))[0]["number"], 52002)

    def test_words_that_identify_an_error(self):
        self.assertEqual(cp.error_words(inv.signature(MTD)), ["ProductNotFound", "MtdSimMergedClusterProducer", "MergedMtdTruthLC"])
        self.assertEqual(cp.error_words({"category": "X", "module_type": "M", "message": "BTLDetId 1659125065 not found in map"}), ["X", "M", "not found in map"])
        self.assertEqual(cp.error_words({"category": "ConfigFileReadError", "message": "unknown python problem occurred."}), [])   # names nothing specific

    def test_a_later_failure_with_the_same_message_is_no_window(self):
        from server import pr_cause
        failure = {"first_bad": "CMSSW_20_1_X_2026-11-23-2300", "last_good": "CMSSW_20_1_X_2026-11-22-2300"}
        with patch.object(pr_cause, "_paste_failure", return_value=failure), patch.object(pr_cause, "_rank", return_value=([{"number": 1, "title": "t", "score": 5}], [])):
            self.assertIsNone(cp._window_lead("s", EC, cp.paste_date(EC)))
            self.assertEqual(cp._window_lead("s", EC, datetime(2026, 11, 24))["number"], 1)


class EvidenceTests(unittest.TestCase):
    def test_only_the_issue_and_its_fixes_keep_their_number(self):
        comments = [{"author": "k", "at": "", "text": "possible that #51939 or https://github.com/cms-sw/cmssw/pull/51944 did it; #52004 should solve it"}]
        text = cp.evidence_text({"error": {}, "issue": ISSUE, "item": {"description": "d", "comments": comments}, "fixes": [link(52004)], "texts": {}, "changes": {52004: OK_CHANGE}})
        self.assertNotIn("51939", text)
        self.assertNotIn("51944", text)
        self.assertIn("#52004 should solve it", text)
        self.assertIn("foundLocalPU", text)


class SuspectedTests(unittest.TestCase):
    def test_a_suspicion_is_quoted_and_a_dismissed_pr_is_not(self):
        comments = [{"author": "makortel", "text": "The #51966 seems quite improbable cause to me."},
                    {"author": "kpedro88", "text": "Yes, it is possible one of the changes in #51939 had an unintended effect on non-upgrade workflows. I will propose a fix."},
                    {"author": "kpedro88", "text": "I think #52004 should solve it."}]
        found = cp.suspected({"fixes": [link(52004)], "origins": [], "item": {"comments": comments}})
        self.assertEqual([(f["pr"], f["author"]) for f in found], [(51939, "kpedro88")])
        self.assertIn("it is possible", found[0]["evidence"])


class GroundingTests(unittest.TestCase):
    EVIDENCE = "ISSUE #52002 text\n\nCODE CHANGED BY PR #52004 in a/b/WorkFlowRunner.py:\n" + CODE

    def test_supported(self):
        self.assertEqual(cp.unsupported(GOOD + ' PR #52004 writes `if foundLocalPU and "GEN" in steps`.', self.EVIDENCE), [])
        self.assertEqual(cp.unsupported("`EventCorruption: No LHERunInfoProduct present`", "category EventCorruption ... message No LHERunInfoProduct present"), [])

    def test_only_the_issue_and_its_fixes_may_be_named(self):
        evidence = self.EVIDENCE + " comment: possible that #51939 had an effect"
        self.assertTrue(cp.unsupported("A change from PR 51939 removed it.", evidence, {52002, 52004}))
        self.assertTrue(cp.unsupported("PR #51939 changed it.", evidence, {52002, 52004}))
        self.assertEqual(cp.unsupported("PR #52004 restricts it, see #52002.", evidence, {52002, 52004}), [])

    def test_unknown_items_code_files_and_blame(self):
        for text in ("see #99999", "`mixData:MergedMtdTruthLC`", "'mixData:MergedMtdTruthLC'", "in Other.py", "It was introduced by PR #52004.", "PR #52004 caused it."):
            self.assertTrue(cp.unsupported(text, self.EVIDENCE), text)


if __name__ == "__main__":
    unittest.main()
