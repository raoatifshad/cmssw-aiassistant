"""Time periods read from questions, in CERN time."""
import datetime as dt
import unittest

from server import period

NOW = dt.datetime(2026, 12, 11, 16, 20, tzinfo=period.CERN)   # a Friday


def label(question):
    reading = period.read(question, NOW)
    return reading.period.label() if reading.period else None


class PeriodTests(unittest.TestCase):
    def test_rolling_periods_end_now(self):
        self.assertEqual(label("errors in clang ib last week?"), "2026-12-04 16:20 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("relval failures in the last 3 days"), "2026-12-08 16:20 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("past 24 hours"), "2026-12-10 16:20 to 2026-12-11 16:20 (CERN time)")

    def test_calendar_periods_start_at_midnight(self):
        self.assertEqual(label("did the clang builds fail yesterday?"), "2026-12-10 (CERN time)")
        self.assertEqual(label("what failed this week?"), "2026-12-07 00:00 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("asan failures since monday"), "2026-12-07 00:00 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("what started failing since friday?"), "2026-12-04 00:00 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("on tuesday"), "2026-12-08 (CERN time)")
        self.assertEqual(label("in november"), "2026-11-01 to 2026-11-30 (CERN time)")
        self.assertEqual(label("two days ago"), "2026-12-09 (CERN time)")

    def test_dates(self):
        self.assertEqual(label("failures on 2026-12-08"), "2026-12-08 (CERN time)")
        self.assertEqual(label("since 5 dec"), "2026-12-05 00:00 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("between 1/12 and 4/12"), "2026-12-01 to 2026-12-04 (CERN time)")
        self.assertEqual(label("from 2026-10-26 to 2026-11-04"), "2026-10-26 to 2026-11-04 (CERN time)")
        self.assertIsNone(label("what failed in CMSSW_20_1_X_2026-12-10-2300?"))  # a build, not a period
        self.assertIsNone(label("is 7.5 still failing in 20_1?"))                  # a workflow
        self.assertIsNone(label("why does 136.731 fail?"))
        self.assertEqual(label("what failed on 5.12.2026?"), "2026-12-05 (CERN time)")
        self.assertEqual(label("what failed on 5/12?"), "2026-12-05 (CERN time)")
        for workflow in ("on 5.1", "what failed on 7.12?", "since 7.5", "between 1.1 and 2.1"):
            self.assertIsNone(label(workflow), workflow)

    def test_words_that_start_like_a_month_are_no_month(self):
        for question in ("errors in separate builds", "failures in decay modules", "the marked ones", "junction"):
            self.assertIsNone(label(question), question)
        self.assertEqual(label("since sept 3"), "2026-09-03 00:00 to 2026-12-11 16:20 (CERN time)")
        self.assertEqual(label("failures in march"), "2026-03-01 to 2026-03-31 (CERN time)")

    def test_time_words_not_read_are_reported(self):
        self.assertEqual(period.read("failures last fortnight", NOW).unread, ["fortnight"])
        self.assertEqual(period.read("relval failures past 7 days, which was the worst day?", NOW).unread, ["day"])
        self.assertEqual(period.read("since when is 539.0 failing?", NOW).unread, ["since"])
        self.assertEqual(period.read("difference between ASAN and UBSAN", NOW).unread, [])
        self.assertEqual(period.read("which PR may have broken it?", NOW).unread, [])


if __name__ == "__main__":
    unittest.main()
