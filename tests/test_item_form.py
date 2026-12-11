import datetime as dt
import time
import unittest
from unittest.mock import MagicMock, patch

from server import flavours, item_form, period


class ItemFormTests(unittest.TestCase):
    def setUp(self):
        flavours._cache.update(names=flavours._START, at=time.monotonic() + 1e9)

    def tearDown(self):
        flavours._cache.update(names=flavours._START, at=None)

    def form(self, question):
        reading = item_form.read(question)
        self.assertEqual(reading.kind, "form", f"{question}: {reading.reason}")
        return reading.form

    def test_operations(self):
        for question, operation in (("why is workflow 512.0 failing on aarch64", "why"), ("where is 1.0 failing?", "where"),
                                    ("since when is workflow 537.0 failing", "since"), ("when did 10804.31 start failing in 14_2?", "since"),
                                    ("how many times has 539.0 failed this week?", "count"), ("what exit code did 4.17 have", "exit_code"),
                                    ("is workflow 1.0 ok?", "status"),
                                    ("has 539.0 ever passed in ASAN?", "since"), ("when did 10805.31 last pass on el9_amd64_gcc14?", "since"),
                                    ("how many builds had 537.0 failing", "count"), ("did 537.0 fail on 2026-11-02?", "status")):
            self.assertEqual(self.form(question)["operation"], operation, question)

    def test_item_and_scope(self):
        form = self.form("why is workflow 136.731 failing in CMSSW_20_1_CLANG_X_2026-11-02-2300 on el9_amd64_gcc14")
        self.assertEqual((form["item_kind"], form["item"], form["tag"], form["flavour"], form["arch"]),
                         ("workflow", "136.731", "CMSSW_20_1_CLANG_X_2026-11-02-2300", "CLANG", ["el9_amd64_gcc14"]))
        form = self.form("is SimG4Core/Geometry failing in the newest aarch64 build?")
        self.assertEqual((form["item_kind"], form["item"], form["newest"], form["arch"]), ("package", "SimG4Core/Geometry", True, ["aarch64"]))
        self.assertEqual(self.form("is testAlpakaModel failing in ASAN")["item_kind"], "unit_test")

    def test_period(self):
        now = dt.datetime(2026, 12, 11, 15, 0, tzinfo=period.CERN)
        with patch.object(period.dt, "datetime", wraps=dt.datetime) as clock:
            clock.now.return_value = now
            form = self.form("how often did 539.0 fail last week?")
        self.assertEqual(form["period"]["words"], "last week")
        self.assertFalse(form["newest"])

    def test_not_for_the_form(self):
        for question in ("is there an issue for workflow 1048.0 failing in 20_1?", "which PR could have caused the 10805.31 failure?",
                         "136.905 failed in CMSSW_20_1_X_2026-11-10-1100, is that new?", "FWCore/Integration failing on aarch64, which test?",
                         "show workflow 180.1", "what step does 141.008 fail at on ASAN?", "what did 7.5 fail with in 20_1?",
                         "is 537.0 failing in all IBs", "is CMSSW/Something failing", "why do 1.0 and 2.0 fail?", "why are the clang warnings in 1.0?", "what failed in the latest IB?",
                         "did 1.0 fail in CMSSW_20_1_X_2026-11-02-1100 last week?", "1.0 fails\nTraceback"):
            self.assertEqual(item_form.read(question).kind, "other", question)

    def test_describe(self):
        self.assertEqual(item_form.describe(self.form("where is workflow 1.0 failing in 20_1 ASAN?")), "workflow 1.0: where it fails (CMSSW_20_1, ASAN)")


class SilentItemFormLogTests(unittest.TestCase):
    def test_the_reading_is_logged_without_asking_the_ai(self):
        from server import api_server
        session = MagicMock()
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        req = api_server.ChatRequest(question="where is workflow 1.0 failing?", session_id="s-item")
        response = MagicMock(session_id="s-item", route="deterministic:workflow_where", answer="1.0 fails in ...")
        with patch.object(api_server, "get_driver", return_value=driver), patch.object(api_server, "_read_form") as ai:
            api_server._log_silent_form(req, response)
        ai.assert_not_called()
        kwargs = session.run.call_args.kwargs
        self.assertEqual(kwargs["kind"], "form")
        self.assertIn('"form": "item"', kwargs["form"])
        self.assertEqual(kwargs["answer"], "Understood as: workflow 1.0: where it fails")


if __name__ == "__main__":
    unittest.main()
