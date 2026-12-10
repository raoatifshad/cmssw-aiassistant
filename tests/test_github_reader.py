"""Reading one issue/PR and a PR's code changes: line numbers, ranking, size limits, error pages, and no file outside the backup."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from graph import github_reader as reader

FOLDER = "3e/d18b754d33f14638414706027037db"
PATCH = """From abc Mon Sep 17 00:00:00 2001
Subject: [PATCH] restrict workflow filein settings to local PU case

---
 1 file changed, 2 insertions(+), 1 deletion(-)

diff --git a/Configuration/PyReleaseValidation/python/WorkFlowRunner.py b/Configuration/PyReleaseValidation/python/WorkFlowRunner.py
index aec80b1..c3f394c 100644
--- a/Configuration/PyReleaseValidation/python/WorkFlowRunner.py
+++ b/Configuration/PyReleaseValidation/python/WorkFlowRunner.py
@@ -149,3 +149,4 @@ def closeCmd(i,ID):
         aborted=False
         istepmone = -1
+        foundLocalPU = False
         for com in self.wf.cmds:
@@ -261,3 +262,3 @@ def closeCmd(i,ID):
                         steps = cmd
-                        if "GEN" in steps:
+                        if foundLocalPU and "GEN" in steps:
                             pass
-- 
2.43.0
"""


def section(path, added, at=10):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -{at},1 +{at},{1 + len(added)} @@ ctx\n context\n"
            + "".join(f"+{line}\n" for line in added))


class ReaderCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "issues"
        (self.root / FOLDER).mkdir(parents=True)
        env = patch.dict(os.environ, {"GITHUB_BACKUP_DIR": str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def read(self, text=None, names="", stored=f"/another/machine/issues/{FOLDER}/patch.txt"):
        if text is not None:
            (self.root / FOLDER / "patch.txt").write_text(text)
        row = {"title": "t", "merged_at": "2026-09-29", "state": "closed", "path": stored}
        with patch.object(reader, "_run_query", return_value=[row]):
            return reader.read_pr_changes(52004, names)


class ChangesTests(ReaderCase):
    def test_added_and_removed_lines_with_their_numbers(self):
        result = self.read(PATCH)
        self.assertEqual((result["status"], result["files_inspected"], result["files_omitted"], result["pieces_omitted"]), ("ok", 1, 0, 0))
        self.assertEqual(result["files"], ["Configuration/PyReleaseValidation/python/WorkFlowRunner.py (+2/-1)"])
        code = "\n".join(p["code"] for p in result["pieces"])
        self.assertIn("+   151         foundLocalPU = False", code)
        self.assertIn('-   262                         if "GEN" in steps:', code)
        self.assertIn('+   263                         if foundLocalPU and "GEN" in steps:', code)
        self.assertIn("    150         istepmone = -1", code)                 # context is kept
        self.assertNotIn("2.43.0", code)                                       # the mail signature is not code

    def test_a_python_config_with_the_product_name_beats_unrelated_cpp(self):
        text = "From abc\n" + section("RecoA/B/src/Other.cc", ["int x;"]) + section("SimGeneral/C/python/mtd_cff.py", ["x = 'mixData:MergedMtdTruthLC'"])
        result = self.read(text, names="MtdSimMergedClusterProducer MergedMtdTruthLC")
        self.assertEqual(result["pieces"][0]["file"], "SimGeneral/C/python/mtd_cff.py")
        self.assertEqual([p["matches_names"] for p in result["pieces"]], [True, False])

    def test_size_limits_are_reported(self):
        big = [f"line {i} " + "y" * 200 for i in range(200)]
        result = self.read("From abc\n" + "".join(section(f"Pkg/Sub/src/F{i}.cc", big) for i in range(8)))
        self.assertLessEqual(sum(len(p["code"]) for p in result["pieces"]), reader.TOTAL_CHARS)
        self.assertEqual(result["files_inspected"], 8)
        self.assertEqual(result["files_shown"] + result["files_omitted"], 8)
        self.assertIn("[code not shown]", " ".join(result["files"]))

    def test_a_long_piece_is_cut_around_the_named_line(self):
        result = self.read("From abc\n" + section("A/B/src/F.cc", [f"l{i}" for i in range(60)] + ["use(MergedMtdTruthLC)"] + [f"m{i}" for i in range(60)]),
                           names="MergedMtdTruthLC")
        self.assertIn("MergedMtdTruthLC", result["pieces"][0]["code"])
        self.assertEqual(result["pieces"][0]["lines_omitted"], 122 - reader.HUNK_LINES)

    def test_a_very_large_patch_says_it_was_not_read_completely(self):
        with patch.object(reader, "MAX_READ_BYTES", 400):
            result = self.read("From abc\n" + section("A/B/src/F.cc", ["z" * 50] * 40))
        self.assertFalse(result["patch_read_completely"])

    def test_names_that_match_nothing_are_said(self):
        self.assertIn("None of the shown code contains the given names", self.read(PATCH, names="Pythia8HadronizerFilter")["note"])


class UnavailableTests(ReaderCase):
    def test_a_saved_error_page_is_not_a_patch(self):
        result = self.read("<!DOCTYPE html><html><title>Too many requests &middot; GitHub</title>")
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("Too many requests", result["note"])
        self.assertNotIn("pieces", result)

    def test_missing_patch_and_missing_backup(self):
        self.assertEqual(self.read()["status"], "missing")
        self.assertEqual(self.read(stored=None)["status"], "missing")
        with patch.dict(os.environ, {"GITHUB_BACKUP_DIR": "/nonexistent"}):
            self.assertIn("not available to the chat server", self.read()["note"])

    def test_nothing_outside_the_backup_is_opened(self):
        outside = self.root.parent / "secret"
        outside.mkdir()
        (outside / "patch.txt").write_text(PATCH)
        for stored in ("../secret/patch.txt", "/etc/passwd", f"{self.root}/../secret/patch.txt", "3e/../../secret/patch.txt"):
            self.assertIsNone(reader.patch_file(stored, self.root), stored)
        (self.root / FOLDER).rmdir()
        (self.root / FOLDER).symlink_to(outside)                                # a link inside the backup that leads out of it
        self.assertIsNone(reader.patch_file(f"{FOLDER}/patch.txt", self.root))


class ItemTests(unittest.TestCase):
    def test_bots_left_out_and_telling_comments_kept_when_space_is_short(self):
        item = [{"kind": "Issue", "title": "t", "body": "b" * 5000, "state": "closed", "merged_at": None}]
        comments = ([{"author": "cmsbuild", "at": "2026-09-28", "body": "cms-bot internal usage text"},
                     {"author": "kpedro88", "at": "2026-09-28", "body": "I think #52004 should solve it."}]
                    + [{"author": "a", "at": "2026-09-29", "body": "w" * 1500} for _ in range(12)])
        with patch.object(reader, "_run_query", side_effect=[item, comments]):
            result = reader.read_github_item(52002)
        self.assertIn("I think #52004 should solve it.", [c["text"] for c in result["comments"]])
        self.assertEqual(result["bot_comments_left_out"], 1)
        self.assertEqual(result["comments_shown"] + result["comments_omitted"], 13)
        self.assertGreater(result["comments_omitted"], 0)
        self.assertTrue(result["description_truncated"])

    def test_the_conclusion_after_a_long_log_is_kept(self):
        item = [{"kind": "Issue", "title": "t", "body": "", "state": "closed", "merged_at": None}]
        body = "in 1100\n```\n" + "a" * 900 + "\n```\nwhile in 2300\n```\n" + "b" * 900 + "\n```\nThe latter is missing `--filein`"
        with patch.object(reader, "_run_query", side_effect=[item, [{"author": "makortel", "at": "2026-09-28", "body": body}]]):
            text = reader.read_github_item(52002)["comments"][0]["text"]
        self.assertTrue(text.endswith("The latter is missing `--filein`"))
        self.assertIn("[...]", text)

    def test_unknown_number(self):
        with patch.object(reader, "_run_query", return_value=[]):
            self.assertFalse(reader.read_github_item(99999)["found"])


class ToolTests(unittest.TestCase):
    def test_the_investigation_has_both_tools_and_counts_what_was_read(self):
        from server import answer_stats
        from server.agent import KGChatSession
        from server.api_server import TOOLS
        self.assertIs(TOOLS["read_pr_changes"], reader.read_pr_changes)
        self.assertIs(TOOLS["read_github_item"], reader.read_github_item)
        stats = answer_stats.start()
        tools = {"read_github_item": lambda number: {"found": True}, "read_pr_changes": lambda number: {"status": "ok" if number == 52004 else "unavailable"}}
        session = KGChatSession(openai_client=None, model="m", tools_registry=tools, system_prompt="s")
        session._execute_tool("read_github_item", {"number": 52002})
        session._execute_tool("read_pr_changes", {"number": 52004})
        session._execute_tool("read_pr_changes", {"number": 52744})            # an error page is no patch read
        self.assertEqual((stats["tool_calls"], stats["github_items"], stats["patch_files"]), (3, 1, 1))


if __name__ == "__main__":
    unittest.main()
