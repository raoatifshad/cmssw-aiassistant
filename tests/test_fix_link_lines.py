"""Fix and origin lines under a matched issue: merged = fixed by, not merged = proposed fix, each with its sentence."""
import unittest
from unittest.mock import patch

from server import api_server, investigation


def _link(pr, link="FIXES", merged="2026-09-29T10:00:00Z", state="closed", issue=52002, source="issue_comment", evidence="I think it should solve it."):
    return {"issue": issue, "link": link, "pr": pr, "title": f"title {pr}", "merged_at": merged, "state": state, "source": source, "evidence": evidence}


class FixLinkLinesTests(unittest.TestCase):
    def lines(self, links, issues=(52002,)):
        investigation.start_answer()
        with patch.object(api_server, "issue_fix_links", return_value=links):
            text = "\n".join(api_server._fix_link_lines(list(issues)))
        return text, [(role, number) for role, number, _, _ in investigation._FINDINGS.get()]

    def test_merged_fix(self):
        text, found = self.lines([_link(52004)])
        self.assertIn("Issue #52002, fixed by: **PR #52004**", text)
        self.assertIn('an issue comment says: "I think it should solve it."', text)
        self.assertEqual(found, [("fixed_by", 52004)])

    def test_unmerged_fix_is_only_proposed(self):
        text, found = self.lines([_link(52512, merged=None)])
        self.assertIn("proposed fix: **PR #52512**", text)
        self.assertNotIn("fixed by", text)
        self.assertEqual(found, [("proposed_fix", 52512)])

    def test_several_fixes_and_an_origin_keep_their_roles(self):
        text, found = self.lines([_link(52432), _link(52539), _link(51861, link="INTRODUCED")])
        self.assertEqual(found, [("fixed_by", 52432), ("fixed_by", 52539), ("introduced_by", 51861)])
        self.assertIn("named as the origin: **PR #51861**", text)

    def test_an_issue_only_possibly_about_the_error_gives_no_fact(self):
        investigation.start_answer()
        with patch.object(api_server, "issue_fix_links", return_value=[_link(52004)]):
            text = "\n".join(api_server._fix_link_lines([52002], certain=False))
        self.assertIn("(if it is the same problem)", text)
        self.assertIn("PR #52004", text)
        self.assertEqual(investigation._FINDINGS.get(), [])

    def test_no_link_says_nothing(self):
        self.assertEqual(self.lines([]), ("", []))
        self.assertEqual(api_server._fix_link_lines([]), [])


if __name__ == "__main__":
    unittest.main()
