"""A workflow answer starts with what was asked: its purpose, the failure kind named, or since when it fails."""
import unittest
from unittest.mock import patch

from server import api_server

TABLE = "\n".join(["| Release | Build type | Architectures | Status | Since |", "| --- | --- | --- | --- | --- |",
                    "| `CMSSW_14_1` | primary | `el8_amd64_gcc12` | failing | `CMSSW_14_1_X_2026-11-01-0000` |",
                    "| `CMSSW_20_1` | DEVEL | `el9_amd64_gcc14` | failing | `CMSSW_20_1_DEVEL_X_2026-12-09-2300` |"])


class LeadTests(unittest.TestCase):
    def test_the_failure_kind_named(self):
        rows = [{"tag": "CMSSW_20_1_X_2026-11-02-2300", "arch": "el9_amd64_gcc14"}, {"tag": "CMSSW_20_1_X_2026-11-07-1100", "arch": "el8_amd64_gcc14"}]
        with patch.object(api_server, "_run_query", return_value=rows) as query:
            text = api_server._with_workflow_leads("table", "why is 539.0 timing out?")
        self.assertEqual(query.call_args[0][1]["codes"], [31744])
        self.assertTrue(text.startswith("**`539.0` timed out (exit code 31744) in 2 imported result(s), from builds of 2026-11-02-2300 to 2026-11-07-1100; "
                                        "the newest is `CMSSW_20_1_X_2026-11-07-1100` on `el8_amd64_gcc14`.**"), text)
        with patch.object(api_server, "_run_query", return_value=[]):
            self.assertIn("has not crashed with a segmentation fault", api_server._with_workflow_leads("table", "does 1.0 segfault?"))

    def test_since_when(self):
        text = api_server._with_workflow_leads(TABLE, "has workflow 10804.31 been failing for long?")
        self.assertTrue(text.startswith("**The longest current failure started in `CMSSW_14_1_X_2026-11-01-0000`**"), text)

    def test_other_questions_are_unchanged(self):
        with patch.object(api_server, "_run_query") as query:
            self.assertEqual(api_server._with_workflow_leads(TABLE, "why is 10804.31 failing?"), TABLE)
        query.assert_not_called()

    def test_what_a_workflow_does(self):
        rows = [{"name": "TTbar+Digi+Reco", "tag": "CMSSW_20_1_X_2026-12-09-2300"}]
        driver = api_server.get_driver
        with patch.object(api_server, "get_driver") as get:
            get.return_value.session.return_value.__enter__.return_value.run.return_value = rows
            text = api_server._workflow_identity_answer("what does workflow 25.0 do?")
        self.assertIn("is **TTbar", text)
        self.assertIn("no description", text)
        self.assertIsNone(api_server._workflow_identity_answer("why does workflow 25.0 fail?"))


if __name__ == "__main__":
    unittest.main()
