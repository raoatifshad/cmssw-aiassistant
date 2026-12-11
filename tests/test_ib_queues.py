"""cms-bot's config.map as IBQueue nodes, and the flavour answers built from them."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import ingest_ib_queues
from deploy.vm import worker
from server import api_server, flavours

CONFIG = """\
SCRAM_ARCH=el9_amd64_gcc14;PKGTOOLS_TAG=V00-34-XX;CMSDIST_TAG=IB/CMSSW_20_1_X/master;RELEASE_BRANCH=master;RELEASE_QUEUE=CMSSW_20_1_X;BUILD_OPTS=estats;
SCRAM_ARCH=el9_amd64_gcc14;CMSDIST_TAG=IB/CMSSW_20_1_X/master;RELEASE_QUEUE=CMSSW_20_1_ASAN_X;BUILD_HOUR=0,23;BUILD_DAY=1,3,5;BUILD_OPTS=no-lto,estats;
SCRAM_ARCH=el9_amd64_gcc15;CMSDIST_TAG=IB/CMSSW_20_1_X/g15;RELEASE_QUEUE=CMSSW_20_1_ASAN_X;BUILD_HOUR=0,23;BUILD_DAY=1,3,5;BUILD_OPTS=no-lto,estats;
SCRAM_ARCH=el9_amd64_gcc14;CMSDIST_TAG=IB/CMSSW_20_1_X/master;RELEASE_QUEUE=CMSSW_20_1_MULTIARCHS_X;BUILD_OPTS=microarchs:x86-64-v2,estats;DISABLED=1;
SCRAM_ARCH=el8_amd64_gcc12;CMSDIST_TAG=IB/CMSSW_14_1_X/master;RELEASE_QUEUE=CMSSW_14_1_ASAN_X;
# a comment
junk line
SCRAM_ARCH=el9_amd64_gcc14;RELEASE_QUEUE=CMSSW_20_1_ASAN_X;CMSDIST_TAG=IB/CMSSW_20_1_X/master;BUILD_HOUR=0,23;BUILD_DAY=1,3,5;BUILD_OPTS=no-lto,estats;
"""


class ParseTests(unittest.TestCase):
    def test_lines_become_rows(self):
        rows = {r["id"]: r for r in ingest_ib_queues.parse_config_map(CONFIG)}
        self.assertEqual(len(rows), 5)  # comment, junk and the repeated line are left out
        asan = rows["CMSSW_20_1_ASAN_X|el9_amd64_gcc15"]
        self.assertEqual((asan["series"], asan["flavour"], asan["cmsdist_tag"]), ("CMSSW_20_1", "ASAN", "IB/CMSSW_20_1_X/g15"))
        self.assertEqual((asan["build_day"], asan["build_hour"], asan["build_opts"]), ("1,3,5", "0,23", "no-lto,estats"))
        self.assertIsNone(rows["CMSSW_20_1_X|el9_amd64_gcc14"]["flavour"])
        self.assertTrue(rows["CMSSW_20_1_MULTIARCHS_X|el9_amd64_gcc14"]["disabled"])
        self.assertFalse(asan["disabled"])

    def test_unchanged_file_is_not_imported_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.map"
            path.write_text(CONFIG)
            with patch.object(ingest_ib_queues, "get_driver", return_value=MagicMock()), \
                    patch.object(ingest_ib_queues, "source_needs_import", return_value=False), \
                    patch.object(ingest_ib_queues, "import_queues") as imported:
                self.assertEqual(ingest_ib_queues.main(["--config-map", str(path)]), 0)
            imported.assert_not_called()

    def test_a_file_without_queues_is_never_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.map"
            path.write_text("junk\n")
            with patch.object(ingest_ib_queues, "get_driver") as driver:
                self.assertEqual(ingest_ib_queues.main(["--config-map", str(path)]), 1)
            driver.assert_not_called()


class WorkerTests(unittest.TestCase):
    def test_a_failed_config_map_import_does_not_stop_the_exceptions(self):
        calls = []

        def fake_run(cmd, timeout_s, cwd=None, stdout=None):
            calls.append(" ".join(map(str, cmd)))
            if "ingest_ib_queues.py" in calls[-1]:
                raise worker.StepFailed("exit 1")
            if "es-cmssw-exceptions.py" in calls[-1]:
                stdout.write('{"hits": {"hits": [{"_id": 1}]}}')
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "cmsrepo").mkdir()
            with patch.object(worker, "SOURCES", Path(tmp)), patch.object(worker, "git_update"), \
                    patch.object(worker, "run", side_effect=fake_run):
                result = worker.job_exceptions()
        self.assertIn("config.map not imported", result)
        self.assertTrue(any("build_graph.py" in c for c in calls))


ROWS = [r for r in ingest_ib_queues.parse_config_map(CONFIG + "SCRAM_ARCH=el9_amd64_gcc14;CMSDIST_TAG=IB/CMSSW_20_1_X/root644;"
                                                     "RELEASE_QUEUE=CMSSW_20_1_ROOT644_X;BUILD_HOUR=23;BUILD_OPTS=estats;\n")]
for _row in ROWS:
    _row["source_commit"] = "2026-12-10 17:48"


def _queues(names):
    return [r for r in ROWS if r["flavour"] in names]


class AnswerTests(unittest.TestCase):
    def setUp(self):
        flavours._reset()
        self.read = patch.object(flavours, "_read", return_value={"ROOT644"})
        self.read.start()

    def tearDown(self):
        self.read.stop()
        flavours._reset()

    def test_meaning_and_build_settings_from_config_map(self):
        with patch.object(flavours, "queues", side_effect=_queues):
            answer = api_server._ib_variant_glossary_answer("what does ASAN mean?")
        self.assertIn("AddressSanitizer", answer)
        self.assertIn("CMSSW_20_1: `el9_amd64_gcc14` (CMSDIST `IB/CMSSW_20_1_X/master`, options `no-lto,estats`)", answer)
        self.assertIn("`el9_amd64_gcc15` (CMSDIST `IB/CMSSW_20_1_X/g15`", answer)
        self.assertIn("built Monday, Wednesday, Friday at 00:00 and 23:00", answer)
        self.assertNotIn("CMSSW_14_1", answer)  # the newest series only
        self.assertIn("commit 2026-12-10 17:48", answer)

    def test_a_new_flavour_gets_its_settings_without_a_meaning(self):
        with patch.object(flavours, "queues", side_effect=_queues):
            answer = api_server._ib_variant_glossary_answer("what does ROOT644 mean?")
        self.assertIn("**ROOT644**: CMSSW_20_1: `el9_amd64_gcc14` (CMSDIST `IB/CMSSW_20_1_X/root644`", answer)
        self.assertIn("every day at 23:00", answer)

    def test_disabled_and_missing_queues_are_said(self):
        with patch.object(flavours, "queues", side_effect=_queues):
            self.assertIn("disabled in config.map", api_server._ib_variant_glossary_answer("what does MULTIARCHS mean?"))
            self.assertIn("not in cms-bot's `config.map` now", api_server._ib_variant_glossary_answer("what does TF mean?"))

    def test_unreadable_config_map_still_gives_the_meaning(self):
        with patch.object(flavours, "queues", return_value=None):
            answer = api_server._ib_variant_glossary_answer("what does ASAN mean?")
        self.assertIn("AddressSanitizer", answer)
        self.assertIn("could not be read", answer)

    def test_the_list_shows_the_enabled_flavours_of_the_newest_series(self):
        with patch.object(flavours, "queues", side_effect=_queues):
            answer = api_server._ib_variant_glossary_answer("what is a sub-IB?")
        self.assertIn("**ASAN**", answer)
        self.assertIn("**ROOT644**", answer)
        self.assertNotIn("**MULTIARCHS**", answer)


if __name__ == "__main__":
    unittest.main()
