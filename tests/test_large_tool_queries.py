"""Tools over large row sets read their rows one at a time."""
import unittest
from unittest.mock import patch

from graph import analytics


def row(tag, summary, message="", count=1, arch="el9_amd64_gcc13"):
    return {"tag": tag, "arch": arch, "suite": "unit", "kind": "sanitizer", "category": "asan", "summary": summary,
            "message": message, "count": count, "owners": ["A/B"], "in_passed": True, "serious": True}


class LogProblemCountsTests(unittest.TestCase):
    def counts(self, rows, **args):
        def stream(cypher, **params):
            yield from rows
        with patch.object(analytics, "_stream", side_effect=stream), patch.object(analytics, "_rows", return_value=[{"w": "2026-12-10-1100"}]):
            return analytics.log_problem_counts(**args)

    def test_groups_streamed_rows(self):
        result = self.counts([row("CMSSW_20_1_X_2026-12-09-2300", "leak in X", count=2), row("CMSSW_20_1_X_2026-12-10-1100", "leak in X", count=3),
                              row("CMSSW_20_1_X_2026-12-10-1100", "other")])
        self.assertEqual((result["problems"], result["distinct"]), (3, 2))
        top = result["rows"][0]
        self.assertEqual((top["summary"], top["occurrences"], top["builds"]), ("leak in X", 5, 2))
        self.assertEqual((top["first"], top["last"]), ("CMSSW_20_1_X_2026-12-09-2300", "CMSSW_20_1_X_2026-12-10-1100"))

    def test_text_matches_whole_words_only(self):
        result = self.counts([row("CMSSW_20_1_X_2026-12-10-1100", "memory leaks found"), row("CMSSW_20_1_X_2026-12-10-1100", "host ucxleak01")], text="leak")
        self.assertEqual(result["problems"], 1)
        self.assertEqual(result["rows"][0]["summary"], "memory leaks found")


class FlakyWorkflowsTests(unittest.TestCase):
    def test_counts_flips_from_streamed_rows(self):
        statuses = ["PASSED", "FAILED", "PASSED", "FAILED"]
        rows = [{"tag": f"CMSSW_20_1_X_2026-12-0{i + 1}-2300", "arch": "el9_amd64_gcc13", "workflow": "1.0", "name": "w", "status": s} for i, s in enumerate(statuses)]

        def stream(cypher, **params):
            yield from rows
        with patch.object(analytics, "_stream", side_effect=stream):
            result = analytics.flaky_workflows()
        self.assertEqual(result["flipped_at_least_twice"], 1)
        self.assertEqual((result["rows"][0]["flips"], result["rows"][0]["newest_status"]), (3, "FAILED"))


if __name__ == "__main__":
    unittest.main()
