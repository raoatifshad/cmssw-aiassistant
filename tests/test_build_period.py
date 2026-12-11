"""Build questions with a time period: read into the form with the period, answered over every build in it, or not at all."""
import datetime as dt
import unittest
from unittest.mock import patch

from server import build_answers, build_form, flavours, period

NOW = dt.datetime(2026, 12, 11, 16, 20, tzinfo=period.CERN)


def read(question):
    with patch.object(period.dt, "datetime", wraps=dt.datetime) as clock:
        clock.now.return_value = NOW
        return build_form.read(question)


class ReadTests(unittest.TestCase):
    def setUp(self):
        flavours._reset()
        self.read = patch.object(flavours, "_read", return_value={"CLANG", "ASAN", "ROCK"})
        self.read.start()

    def tearDown(self):
        self.read.stop()
        flavours._reset()

    def test_flavour_anywhere_and_period(self):
        r = read("is there any errors in clang ib last week?")
        self.assertEqual(r.kind, "form")
        self.assertEqual((r.form["flavour"], r.form["subject"]), ("CLANG", "all"))
        self.assertEqual(r.form["period"]["label"], "2026-12-04 16:20 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(read("asan unit test failures since monday").form["period"]["start"][:10], "2026-12-07")

    def test_what_it_does_not_answer(self):
        self.assertEqual(read("failures in 20_1 last fortnight").reason, "time words not read: fortnight")
        self.assertEqual(read("new failures in asan last week").reason, "a period with new or fixed")
        self.assertEqual(read("what failed in CMSSW_20_1_X_2026-12-10-2300 yesterday?").reason, "a period with a named build")
        self.assertEqual(read("since when is the asan ib failing?").kind, "other")
        self.assertEqual(build_form.read_continued("and last week?", {**build_form.DEFAULTS, "tag": "x"}).reason, "a period in a follow-up")

    def test_day_and_month_questions_read_with_their_period(self):
        r = read("what failed yesterday")
        self.assertEqual((r.kind, r.form["period"]["label"], r.form["flavour"]), ("form", "2026-12-10 (CERN time)", None))
        r = read("what failed in August?")
        self.assertEqual((r.kind, r.form["period"]["label"]), ("form", "2026-08-01 to 2026-08-31 (CERN time)"))

    def test_without_a_period_nothing_changes(self):
        r = read("what failed in the latest asan ib?")
        self.assertEqual(r.kind, "form")
        self.assertIsNone(r.form["period"])


ROW = {"relvals": 965, "das": 1, "failed": 0, "known": 0, "units": 389, "units_failed": 1, "built": "passed"}


class AnswerTests(unittest.TestCase):
    form = {**build_form.DEFAULTS, "flavour": "CLANG", "period": {"start": "2026-12-04T16:20:00+01:00", "end": "2026-12-11T16:20:00+01:00",
                                                                   "label": "2026-12-04 16:20 to 2026-12-11 16:20 (CERN time)", "words": "last week"}}

    def _query(self, oldest="2026-10-26-2300", builds=None):
        builds = builds if builds is not None else [
            {**ROW, "tag": "CMSSW_20_1_CLANG_X_2026-12-08-2300", "arch": "el9_amd64_gcc14", "built": "error", "failed": 964, "units_failed": 61},
            {**ROW, "tag": "CMSSW_20_1_CLANG_X_2026-12-10-2300", "arch": "el9_amd64_gcc14"}]

        def run(cypher, params):
            if "min(right" in cypher:
                return [{"oldest": oldest}]
            if "AS release" in cypher:
                return [{"release": "20_1"}] if builds else []
            self.assertEqual((params["start"], params["end"]), ("2026-12-04-1620", "2026-12-11-1620"))
            return [dict(b) for b in builds]
        return patch.object(build_answers, "_run_query", side_effect=run)

    def test_every_build_in_the_period_with_the_reading_shown(self):
        with self._query():
            text, tag = build_answers.answer(self.form)
        self.assertIsNone(tag)
        self.assertIn("_Understood as: everything that fails in the CLANG builds of CMSSW_20_1, 2026-12-04 16:20 to 2026-12-11 16:20 (CERN time), all architectures_", text)
        self.assertIn("**2 builds** in this period, **2** with failures", text)
        self.assertLess(text.index("2026-12-10-2300"), text.index("2026-12-08-2300"))   # newest first
        self.assertIn("**build errors**", text)

    def test_a_period_before_the_data_is_not_answered(self):
        with self._query(oldest="2026-12-06-2300"):
            self.assertIsNone(build_answers.answer(self.form))

    def test_no_builds_is_not_answered_as_nothing_fails(self):
        with self._query(builds=[]):
            self.assertIsNone(build_answers.answer(self.form))


if __name__ == "__main__":
    unittest.main()
