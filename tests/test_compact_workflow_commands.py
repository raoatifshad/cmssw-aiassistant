"""Repeated workflow command rows: only rows between two builds with the same fingerprint go."""
import unittest
from unittest.mock import MagicMock

from compact_workflow_commands import compact, repeated


def rows(hashes, line="CMSSW_20_1", arch="el9", step="512.0-2", first_day=1):
    return [{"key": f"{line}:{arch}:{step}:{day}", "tag": f"{line}_X_2026-12-{day:02d}-2300", "arch": arch, "workflow_step": step, "command_hash": h}
            for day, h in enumerate(hashes, first_day)]


def kept(data):
    gone = set(repeated(data))
    return [(int(r["tag"][-7:-5]), r["command_hash"]) for r in data if r["key"] not in gone]


class RepeatedTests(unittest.TestCase):
    def test_first_and_last_build_of_every_command_stay(self):
        self.assertEqual(kept(rows("aaaabbbb")), [(1, "a"), (4, "a"), (5, "b"), (8, "b")])
        self.assertEqual(kept(rows("aba")), [(1, "a"), (2, "b"), (3, "a")])
        self.assertEqual(kept(rows("a")), [(1, "a")])
        self.assertEqual(kept(rows("aa")), [(1, "a"), (2, "a")])

    def test_repeating_it_deletes_nothing_more_and_the_next_build_replaces_the_last(self):
        left = [r for r in rows("aaaa") if r["key"] not in repeated(rows("aaaa"))]
        self.assertEqual(repeated(left), [])
        self.assertEqual(kept(left + rows("a", first_day=5)), [(1, "a"), (5, "a")])

    def test_a_build_imported_late_shows_its_change(self):
        left = [r for r in rows("aaaaa") if r["key"] not in repeated(rows("aaaaa"))]
        self.assertEqual(sorted(kept(left + rows("b", first_day=3))), [(1, "a"), (3, "b"), (5, "a")])

    def test_release_lines_flavours_architectures_and_steps_are_never_mixed(self):
        data = (rows("a", first_day=1) + rows("a", line="CMSSW_20_1_ASAN", first_day=2) + rows("a", arch="el8", first_day=3)
                + rows("a", step="512.0-3", first_day=4) + rows("a", line="CMSSW_17_0", first_day=5))
        self.assertEqual(repeated(data), [])

    def test_rows_that_cannot_be_placed_in_time_stay(self):
        odd = [{**r, "tag": "CMSSW_20_1_0_pre1"} for r in rows("aaa")]
        self.assertEqual(repeated(odd), [])


class CompactTests(unittest.TestCase):
    def run_compact(self, apply):
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        data = MagicMock()
        data.data.return_value = rows("aaaa")
        session.run.side_effect = lambda query, **k: [{"w": "512.0"}] if "DISTINCT" in query else data
        result = compact(driver, apply)
        return result, [c for c in session.run.call_args_list if "DELETE" in c.args[0]]

    def test_dry_run_deletes_nothing(self):
        self.assertEqual(self.run_compact(False), ((4, 2), []))

    def test_apply_deletes_only_the_repeated_commands(self):
        result, deletes = self.run_compact(True)
        self.assertEqual(result, (4, 2))
        self.assertEqual(deletes[0].kwargs["keys"], ["CMSSW_20_1:el9:512.0-2:2", "CMSSW_20_1:el9:512.0-2:3"])
        self.assertIn("(c:WorkflowCommand {key:key})", deletes[0].args[0])


if __name__ == "__main__":
    unittest.main()
