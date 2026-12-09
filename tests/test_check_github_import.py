"""check_github_import: what the backup should have left in the graph, and the summary line. No database."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from build_graph import json_hash
from check_github_import import compare, expected_states, summary

PR = {"number": 52746, "pull_request": {"merged_at": None}, "title": "fix", "updated_at": "2026-12-09T09:58:00Z"}
ISSUE = {"number": 41662, "title": "crash", "updated_at": "2026-11-30T10:00:00Z"}
COMMENTS = [{"id": 1, "body": "ok", "user": {"login": "someone"}}]


class CheckGithubImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self._item("00/aa", PR, comments=COMMENTS, patch=b"diff --git a/A.cc b/A.cc\n")
        self._item("01/bb", ISSUE)
        self._item("02/cc", {"title": "no number"})          # neither PR nor issue: not expected

    def _item(self, folder, issue, comments=None, patch=None):
        path = self.root / folder
        path.mkdir(parents=True)
        (path / "issue.json").write_text(json.dumps(issue))
        if comments is not None:
            (path / "comments.json").write_text(json.dumps(comments))
        if patch is not None:
            (path / "patch.txt").write_bytes(patch)
            os.utime(path / "patch.txt", (1_796_000_000, 1_796_000_000))

    def test_expected_states_match_what_the_importers_write(self):
        expected, newest = expected_states(self.root)
        self.assertEqual(expected, {
            "github-pr:cmssw:52746": json_hash(PR),
            "github-comments:cmssw:PR:52746": json_hash(COMMENTS),
            "github-patch:cmssw:52746": f"{len(b'diff --git a/A.cc b/A.cc' + bytes([10]))}:1796000000",
            "github-issue:cmssw:41662": json_hash(ISSUE),
        })
        self.assertEqual(newest, "2026-12-09T09:58:00Z")

    def test_all_imported(self):
        expected, newest = expected_states(self.root)
        missing, outdated = compare(expected, dict(expected))
        self.assertEqual((missing, outdated), ([], []))
        self.assertEqual(summary(expected, missing, outdated, newest),
                         "2 PRs/issues and 2 comment files/patches in the graph, newest update 2026-12-09T09:58:00Z")

    def test_missing_and_outdated_are_named(self):
        expected, newest = expected_states(self.root)
        imported = dict(expected)
        del imported["github-patch:cmssw:52746"]
        imported["github-issue:cmssw:41662"] = "an older hash"
        missing, outdated = compare(expected, imported)
        self.assertEqual(summary(expected, missing, outdated, newest),
                         "not all imported: 1 missing (patch 52746); 1 outdated (issue 41662) of 4")


if __name__ == "__main__":
    unittest.main()
