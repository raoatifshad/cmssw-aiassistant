"""Typed issue/PR links from the words around a reference."""
import unittest

from github_links import links


def kinds(text, where="issue_comment"):
    return sorted((k, n) for k, n, _ in links(text, where))


class IssueCommentTests(unittest.TestCase):
    def test_real_fix_statements(self):
        self.assertEqual(kinds("@makortel the problem is solved by #52744"), [("fixes", 52744)])
        self.assertEqual(kinds("I think #52004 should solve it."), [("fixes", 52004)])
        self.assertEqual(kinds("As far as I can see #52432 should fix effectively the second problem."), [("fixes", 52432)])
        self.assertEqual(kinds("#52539 is addressing this latest issue"), [("fixes", 52539)])
        self.assertEqual(kinds("I have made a PR #52512 to fix this issue."), [("fixes", 52512)])
        self.assertEqual(kinds("Discussed here: https://github.com/cms-sw/cmssw/pull/51761#issuecomment-5623454249 "
                               "Fix: https://github.com/cms-sw/cmssw/pull/51865"), [("fixes", 51865)])

    def test_origin_statements(self):
        self.assertEqual(kinds("Yes, it is possible one of the changes in #51939 had an unintended effect on non-upgrade workflows."), [])
        self.assertEqual(kinds("This is an unintended effect of #51939 on non-upgrade workflows."), [("introduced", 51939)])
        self.assertEqual(kinds("The crash was introduced by #52123."), [("introduced", 52123)])
        self.assertEqual(kinds("After some study, we find this issue is caused by PR #24920"), [("introduced", 24920)])

    def test_guesses_questions_and_denials_are_no_origin(self):
        for text in ["can this be caused by https://github.com/cms-sw/cmssw/pull/35566 ?", "Likely caused by #33526", "Presumably caused by #36459", "Appears to be caused by #29767", "I guess this was caused by #36793",
                     "I don't see any inconsistency introduced by #22218", "the header was introduced by #23776 as a general feature",
                     "Looks like potentially caused by #49725"]:
            self.assertEqual(kinds(text), [], text)

    def test_partial_fixes_are_not_the_fix(self):
        self.assertEqual(kinds("possibly partially fixed by #33705"), [])
        self.assertEqual(kinds("#18293 fixes some of these."), [])

    def test_a_dot_in_a_url_does_not_cut_the_sentence(self):
        (_, _, sentence), = links("this should be fixed in https://github.com/cms-sw/cmssw/pull/36004 for a.cc too. Thanks", "issue_comment")
        self.assertEqual(sentence, "this should be fixed in https://github.com/cms-sw/cmssw/pull/36004 for a.cc too.")

    def test_timing_is_no_origin(self):
        self.assertEqual(kinds("It fails since #52278 was merged."), [])      # timing, not an origin

    def test_mentions_and_denials_are_not_links(self):
        for text in ["Let me just note here that the premixing workflows being enabled in https://github.com/cms-sw/cmssw/pull/52278 show failure",
                     "This is not fixed by #52004.", "#52004 did not solve it", "see #52004", "related to #52123 maybe",
                     "```\nfixed by #52004\n```"]:
            self.assertEqual(kinds(text), [], text)

    def test_the_sentence_is_kept(self):
        (_, _, sentence), = links("Thanks for the report.\nI think #52004 should solve it. Will check tomorrow.", "issue_comment")
        self.assertEqual(sentence, "I think #52004 should solve it.")


class PrBodyTests(unittest.TestCase):
    def test_github_closing_keywords(self):
        self.assertEqual(kinds("Fixes #52002", "pr_body"), [("fixes", 52002)])
        self.assertEqual(kinds("This PR closes https://github.com/cms-sw/cmssw/issues/51638 and resolves #51700.", "pr_body"),
                         [("fixes", 51638), ("fixes", 51700)])
        self.assertEqual(kinds("Backport of #52539 to 16_0_X", "pr_body"), [("backport_of", 52539)])
        self.assertEqual(kinds("Follow-up to #52123, see also #52278", "pr_body"), [])

    def test_comment_style_words_dont_count_in_pr_bodies(self):
        self.assertEqual(kinds("I think #52004 should solve it.", "pr_body"), [])


if __name__ == "__main__":
    unittest.main()
