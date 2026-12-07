"""IB page facts (ingestion/build_graph.py ingest_ib_pages): the dashboard's own rules on the
dashboard's own files. Entries are trimmed copies of CMSSW_20_1_X.json (2026-12-06/07)."""
import unittest
from unittest.mock import MagicMock

from build_graph import _ingest_ib_page_file, build_kind, ib_page_records, release_queue_records

TAG = "CMSSW_20_1_X_2026-12-06-2300"
ENTRY = {
    "release_name": TAG, "release_queue": "CMSSW_20_1_X", "isIB": True, "prod_arch": "el9_amd64_gcc14",
    "tests_archs": ["el8_amd64_gcc14", "el9_aarch64_gcc14", "el9_amd64_gcc14"],
    "cmsdistTags": {
        "el8_amd64_gcc14": "IB/CMSSW_20_1_X_2026-12-06-0000/el8_amd64_gcc14",
        "el9_aarch64_gcc14": f"IB/{TAG}/el9_aarch64_gcc14",
        "el9_amd64_gcc14": "IB/CMSSW_20_1_X_2026-12-06-0000/el9_amd64_gcc14",
    },
    "builds": [{"arch": a, "passed": "passed"} for a in ("el9_amd64_gcc14", "el8_amd64_gcc14", "el9_aarch64_gcc14")],
    "relvals": [
        {"arch": "el9_amd64_gcc14", "details": {"known_failed": 0, "num_failed": 3, "num_passed": 3820}, "done": True},
        {"arch": "el9_aarch64_gcc14", "details": {"known_failed": 0, "num_failed": 53, "num_passed": 2624}, "done": False},
    ],
    "fwlite": [{"arch": "el9_amd64_gcc14", "passed": "passed"}],
    "dupDict": [{"arch": "el8_amd64_gcc14", "passed": "passed"}],
    "hlt_tests": "passed", "crab_tests": "inprogress", "check-headers": "not-found",
    "static_checks_v2": {"arch": "el9_amd64_gcc14", "status": "passed"},
    "clang_analyzer": {"data": "/ib-static-analysis/...", "status": "warning"},
    "cmsdist_merged_prs": {
        "el8_amd64_gcc14": [],
        "el9_aarch64_gcc14": [{"author_login": "cms-sw", "number": "11047", "title": "Update PyTorch to version 2.15.0"}],
    },
    "gpu_data": {"relvals": {"amd_mi300x/ROCM10/el9_amd64_gcc14": {
        "arch": "el9_amd64_gcc14", "details": {"known_failed": 0, "num_failed": 0, "num_passed": 208}, "done": True,
        "gpu": "amd_mi300x", "passed": "passed", "release_name": "CMSSW_20_1_ROCM10_X_2026-12-06-2300"}}},
    "other_data": {"relvals": {"rntuple/ROOT6/el9_aarch64_gcc14": {
        "arch": "el9_aarch64_gcc14", "details": {"known_failed": 6, "num_failed": 1, "num_passed": 12}, "done": False,
        "other": "rntuple", "passed": False, "release_name": "CMSSW_20_1_ROOT6_X_2026-12-06-2300"}}},
}
NOT_AN_IB = {"release_name": "CMSSW_20_1_X", "isIB": False, "next_ib": True, "builds": []}


def _arch(records, arch):
    return next(r["props"] for r in records["archs"] if r["arch"] == arch)


class IbPageFactsTests(unittest.TestCase):
    def setUp(self):
        self.records = ib_page_records({"comparisons": [ENTRY, NOT_AN_IB]}, {"CMSSW_20_1_X": "el8_amd64_gcc14"})

    def test_production_architecture_is_the_ibs_own(self):
        # the IB's prod_arch wins over today's LatestIBsSummary value
        self.assertEqual([a for a in ("el8_amd64_gcc14", "el9_aarch64_gcc14", "el9_amd64_gcc14")
                          if _arch(self.records, a)["is_prod_arch"]], ["el9_amd64_gcc14"])

    def test_without_its_own_prod_arch_the_release_value_is_used_also_for_a_flavour(self):
        entry = {**ENTRY, "release_name": "CMSSW_20_1_ROOT6_X_2026-12-06-2300", "prod_arch": None, "cmsdistTags": {}}
        records = ib_page_records({"comparisons": [entry]}, {"CMSSW_20_1_X": "el9_amd64_gcc14"})
        self.assertTrue(_arch(records, "el9_amd64_gcc14")["is_prod_arch"])
        self.assertFalse(_arch(records, "el8_amd64_gcc14")["is_prod_arch"])

    def test_full_or_patch_as_the_dashboard_decides(self):
        self.assertEqual((_arch(self.records, "el9_aarch64_gcc14")["build_kind"], _arch(self.records, "el9_aarch64_gcc14")["cmsdist_base"]), ("full", None))
        self.assertEqual((_arch(self.records, "el8_amd64_gcc14")["build_kind"], _arch(self.records, "el8_amd64_gcc14")["cmsdist_base"]),
                         ("patch", "CMSSW_20_1_X_2026-12-06-0000"))
        self.assertEqual(build_kind(TAG, "el9_amd64_gcc14", f"ERR/{TAG}/el9_amd64_gcc14"), ("full", None))
        self.assertEqual(build_kind(TAG, "el9_amd64_gcc14", "Not Found"), (None, None))

    def test_still_running_relvals(self):
        self.assertIs(_arch(self.records, "el9_aarch64_gcc14")["relvals_done"], False)
        self.assertIs(_arch(self.records, "el9_amd64_gcc14")["relvals_done"], True)
        self.assertIsNone(_arch(self.records, "el8_amd64_gcc14")["relvals_done"])   # no RelVal entry: unknown, not "running"

    def test_per_architecture_test_rows(self):
        self.assertEqual(_arch(self.records, "el9_amd64_gcc14")["fwlite_status"], "passed")
        self.assertIsNone(_arch(self.records, "el8_amd64_gcc14")["fwlite_status"])
        self.assertEqual(_arch(self.records, "el8_amd64_gcc14")["qa_status"], "passed")

    def test_ib_level_rows_keep_the_architecture_only_when_the_source_gives_it(self):
        summary = self.records["summaries"][0]["props"]
        self.assertEqual((summary["hlt_tests"], summary["hlt_tests_arch"]), ("passed", None))
        self.assertEqual((summary["static_checks"], summary["static_checks_arch"]), ("passed", "el9_amd64_gcc14"))
        self.assertEqual(summary["clang_analyzer"], "warning")
        self.assertEqual(summary["crab_tests"], "inprogress")
        self.assertEqual(summary["prod_arch"], "el9_amd64_gcc14")

    def test_releases_and_the_upcoming_ib_placeholder_are_skipped(self):
        self.assertEqual([s["tag"] for s in self.records["summaries"]], [TAG])

    def test_externals_prs_per_architecture(self):
        self.assertEqual(self.records["cmsdist_prs"], [{"tag": TAG, "arch": "el9_aarch64_gcc14", "number": 11047,
                                                         "title": "Update PyTorch to version 2.15.0", "author": "cms-sw"}])

    def test_gpu_and_rntuple_runs_belong_to_their_flavour(self):
        runs = {r["kind"]: r for r in self.records["extra"]}
        gpu, rntuple = runs["gpu_relvals"], runs["rntuple_relvals"]
        self.assertEqual((gpu["tag"], gpu["device"], gpu["failed"], gpu["passed"], gpu["done"]),
                         ("CMSSW_20_1_ROCM10_X_2026-12-06-2300", "amd_mi300x", 0, 208, True))
        self.assertEqual((rntuple["tag"], rntuple["status"], rntuple["failed"], rntuple["known_failed"], rntuple["done"]),
                         ("CMSSW_20_1_ROOT6_X_2026-12-06-2300", "failed", 1, 6, False))

    def test_release_structure_and_default_release(self):
        rows = release_queue_records({"all_prefixes": ["CMSSW_20_0_X", "CMSSW_20_1_X"], "default_release": "CMSSW_20_1_X",
                                      "CMSSW_20_1_X": ["CMSSW_20_1_X", "CMSSW_20_1_ROOT6_X"]}, {"CMSSW_20_1_X": "el9_amd64_gcc14"})
        self.assertEqual(rows[1], {"name": "CMSSW_20_1_X", "flavours": ["CMSSW_20_1_X", "CMSSW_20_1_ROOT6_X"],
                                   "prod_arch": "el9_amd64_gcc14", "is_default_release": True})
        self.assertFalse(rows[0]["is_default_release"])

    def test_import_never_creates_ibs_and_keeps_cmsdist_prs_off_merged_before(self):
        import json, tempfile
        from pathlib import Path
        from unittest.mock import patch
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "CMSSW_20_1_X.json"
            path.write_text(json.dumps({"comparisons": [ENTRY]}))
            with patch("build_graph.source_needs_import", return_value=True), patch("build_graph.mark_source_imported"):
                self.assertEqual(_ingest_ib_page_file(driver, path, {}, False), 3)
        queries = [c.args[0] for c in session.run.call_args_list]
        self.assertTrue(all("MERGE (ib:IB" not in q for q in queries))
        self.assertTrue(any("CMSDIST_MERGED_BEFORE" in q for q in queries))
        self.assertFalse(any("[rel:MERGED_BEFORE]" in q for q in queries))


class IbPageAnswerTests(unittest.TestCase):
    """What users see from these facts: the '*' note, the production architecture, the one-call IB card."""

    def test_still_running_note_only_for_runs_the_dashboard_marks(self):
        from server.api_server import _relvals_running_lines
        lines = _relvals_running_lines([{"tag": TAG, "arch": "el9_aarch64_gcc14", "relvals_done": False},
                                        {"tag": TAG, "arch": "el9_amd64_gcc14", "relvals_done": True},
                                        {"tag": TAG, "arch": "el8_amd64_gcc14", "relvals_done": None}])
        self.assertEqual(len(lines), 2)
        self.assertIn(f"`{TAG}` on `el9_aarch64_gcc14`", lines[1])
        self.assertNotIn("el9_amd64", lines[1])
        self.assertEqual(_relvals_running_lines([{"tag": TAG, "arch": "x", "relvals_done": None}]), [])

    def test_production_architecture_answer_uses_the_dashboards_value(self):
        from unittest.mock import patch
        from server import api_server
        session = MagicMock()
        session.run.side_effect = [
            [{"arch": "el8_amd64_gcc14", "prod": False}, {"arch": "el9_aarch64_gcc14", "prod": False}, {"arch": "el9_amd64_gcc14", "prod": True}],
            MagicMock(single=lambda: {"prod": "el9_amd64_gcc14"}),
        ]
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        with patch.object(api_server, "_latest_ib_records", return_value=[{"tag": TAG}]), patch.object(api_server, "get_driver", return_value=driver):
            answer = api_server._arch_scope_answer("what is the default architecture?")
        self.assertIn("is `el9_amd64_gcc14`", answer)
        self.assertIn("`el8_amd64_gcc14`, `el9_aarch64_gcc14`", answer)
        self.assertNotIn("flagged default", answer)

    def test_ib_card_counts_as_the_dashboard(self):
        from unittest.mock import patch
        from graph import analytics
        arch_row = {"arch": "el9_amd64_gcc14", "production": True, "build_kind": "patch", "externals_from": "CMSSW_20_1_X_2026-12-06-0000",
                    "build": "passed", "compilation_warnings": 0, "addon": "passed", "fwlite": "passed", "qa": "passed",
                    "invalid_includes": "passed", "relvals_done": False, "workflows": 958, "failed": 49, "known": 0, "das": 1,
                    "packages": 388, "failing_packages": 2, "failing_tests": 3, "externals_changes": [], "gpu_rntuple": []}
        with patch.object(analytics, "_rows", side_effect=[
            [dict(arch_row)], [{"p": {"tag": TAG, "hlt_tests": "passed", "crab_tests": None}}],
            [{"parent": TAG, "variant": None}], [{"flavour": "ROOT6", "tag": "CMSSW_20_1_ROOT6_X_2026-12-06-2300"}], []]):
            card = analytics.ib_overview(TAG)
        row = card["architectures"][0]
        self.assertEqual(row["relvals"]["failed_as_dashboard"], 50)   # 49 failures + 1 DAS error, as the page
        self.assertTrue(row["relvals"]["still_running"])
        self.assertEqual(row["unit_tests"]["failing_tests_as_dashboard"], 3)
        self.assertEqual(card["per_ib_results"], {"hlt_tests": "passed"})
        self.assertEqual(card["flavour"], "DEFAULT (primary)")
        self.assertIn("ROOT6: CMSSW_20_1_ROOT6_X_2026-12-06-2300", card["flavours_of_this_ib"])

    def _dashboard(self, question, sid="dash-test", runs=None):
        from unittest.mock import patch
        from server import api_server
        session = MagicMock()
        summary = {"p": {"tag": TAG, "hlt_tests": "passed", "static_checks": "passed", "static_checks_arch": "el9_amd64_gcc14",
                         "clang_analyzer": "warning", "crab_tests": "inprogress"}}
        archs = [{"arch": "el8_amd64_gcc14", "p": {"build_kind": "patch", "cmsdist_base": "CMSSW_20_1_X_2026-12-06-0000", "qa_status": "passed"}, "externals": []},
                 {"arch": "el9_aarch64_gcc14", "p": {"build_kind": "full"}, "externals": [{"number": 11047, "title": "Update PyTorch to version 2.15.0"}]},
                 {"arch": "el9_amd64_gcc14", "p": {"build_kind": "patch", "cmsdist_base": "CMSSW_20_1_X_2026-12-06-0000", "fwlite_status": "passed"}, "externals": []}]
        session.run.side_effect = [MagicMock(single=lambda: summary), archs, runs or []]
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        with patch.object(api_server, "get_driver", return_value=driver), patch.object(api_server, "default_ib", return_value=TAG):
            return api_server._dashboard_row_answer(question, sid), session

    def test_dashboard_rows_come_from_the_ib_page_facts(self):
        answer, _ = self._dashboard(f"did the HLT tests pass in {TAG}?")
        self.assertIn("**HLT tests:** ✅ passed", answer)
        answer, _ = self._dashboard(f"static analysis of {TAG}")
        self.assertIn("**Static checks:** ✅ passed (on `el9_amd64_gcc14`)", answer)
        self.assertIn("**Clang analyzer:** ⚠️ warning", answer)
        answer, _ = self._dashboard(f"is {TAG} a patch IB?")
        self.assertIn("`el8_amd64_gcc14` **patch** (CMSSW rebuilt on the externals of `CMSSW_20_1_X_2026-12-06-0000`)", answer)
        self.assertIn("`el9_aarch64_gcc14` **full**", answer)
        answer, _ = self._dashboard(f"which externals changed in {TAG}?")
        self.assertIn("cmsdist #11047 Update PyTorch to version 2.15.0", answer)
        self.assertIn("none: a patch build", answer)
        answer, _ = self._dashboard("crab status?")   # no tag: the default IB
        self.assertIn(f"`{TAG}`", answer)
        self.assertIn("⏳ still running", answer)

    def test_gpu_runs_table(self):
        runs = [{"tag": "CMSSW_20_1_ROCM10_X_2026-12-06-2300", "arch": "el9_amd64_gcc14", "kind": "gpu_relvals", "device": "amd_mi300x",
                 "status": "passed", "failed": 0, "known": 0, "done": True},
                {"tag": "CMSSW_20_1_ROOT6_X_2026-12-06-2300", "arch": "el9_aarch64_gcc14", "kind": "rntuple_relvals", "device": "rntuple",
                 "status": "failed", "failed": 1, "known": 6, "done": False}]
        answer, _ = self._dashboard(f"were the GPU tests ok in {TAG}?", runs=runs)
        self.assertIn("| GPU RelVals | `CMSSW_20_1_ROCM10_X_2026-12-06-2300` | `el9_amd64_gcc14` | amd_mi300x | ✅ passed | 0 | yes |", answer)
        self.assertIn("| RNTuple RelVals | `CMSSW_20_1_ROOT6_X_2026-12-06-2300` | `el9_aarch64_gcc14` | rntuple | ❌ failed | 1 (+6 known) | ⏳ still running |", answer)
        self.assertIn("which workflows failed on a GPU is not imported", answer)

    def test_pasted_errors_pr_and_cause_questions_are_left_to_their_own_answers(self):
        from server.api_server import _dashboard_row_answer
        paste = ("----- Begin Fatal Exception 06-Dec-2026 23:51:02 CET-----------------------\n"
                 "An exception of category 'GPUFailure' occurred while\n   [0] Processing  Event run: 1\nException Message:\ncmsdist patch")
        self.assertIsNone(_dashboard_row_answer(paste, "s"))
        self.assertIsNone(_dashboard_row_answer("An exception of category 'StdException' occurred on the GPU in " + TAG, "s"))
        self.assertIsNone(_dashboard_row_answer(f"which PR broke the HLT tests in {TAG}?", "s"))
        self.assertIsNone(_dashboard_row_answer("why do the GPU tests fail?", "s"))
        self.assertIsNone(_dashboard_row_answer("which workflows fail on GPU?", "s"))
        self.assertIsNone(_dashboard_row_answer("which PR updated the ROOT externals?", "s"))   # no IB tag: the externals history answer
        self.assertIsNone(_dashboard_row_answer("which relvals failed in " + TAG, "s"))       # not a dashboard-only row

    def test_hlt_build_is_the_hlt_flavour_not_the_hlt_tests(self):
        from server.api_server import _dashboard_row_answer
        self.assertIsNone(_dashboard_row_answer("did the HLT build pass in CMSSW_13_2_HLT_X_2026-12-06-2300?", "s"))

    def test_the_ib_card_is_a_tool_the_ai_can_call(self):
        from graph.tools import GRAPH_SCHEMA, TOOLS
        self.assertIn("ib_overview", TOOLS)
        for meaning in ("is_prod_arch", "build_kind", "relvals_done", "IBSummary", "CMSDIST_MERGED_BEFORE", "is_default_release"):
            self.assertIn(meaning, GRAPH_SCHEMA)


if __name__ == "__main__":
    unittest.main()
