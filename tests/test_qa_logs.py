"""IB QA logs: reading them (ingestion/qa_logs.py), receiving them (server/test_log_ingest.py), the sender's QA step
(deploy/cmssdt/send_test_log_scans.py) and the chat answer (server/qa_answer.py)."""
import gzip
import importlib.util
import json
import os
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import patch

import qa_logs
from server import qa_answer as qa
from server import test_log_ingest as tli

_spec = importlib.util.spec_from_file_location(
    "send_test_log_scans", Path(__file__).resolve().parent.parent / "deploy" / "cmssdt" / "send_test_log_scans.py")
sender = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sender)

EDMPD = """ClusterAnalyzer
   **pluginPhase2TrackerRawToDigiTest.so**
   **pluginRecoLocalTrackerSubCollectionProducersTestPlugins.so**

ClusterAnalyzer
   **pluginPhase2TrackerRawToDigiTest.so**
   **pluginRecoLocalTrackerSubCollectionProducersTestPlugins.so**
"""
CLEAN_DUP = """Searching for 'classes_def.xml' in '/data/cmsbld/jenkins/workspace/ib-run-qa/CMSSW_20_1_X_2026-12-13-2300/src'.
**** SKIPPING './CondCore/Utilities/src/classes_def.xml' - Doesn't seem to have proper information.
"""
TAG = "CMSSW_20_1_X_2026-12-13-2300"


class ReadingTests(unittest.TestCase):
    def test_duplicate_plugin_listed_once_with_both_libraries(self):
        found = qa_logs.findings("dupDict-edmPD.log", EDMPD)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "ClusterAnalyzer")
        self.assertEqual(found[0]["items"], ["pluginPhase2TrackerRawToDigiTest.so",
                                             "pluginRecoLocalTrackerSubCollectionProducersTestPlugins.so"])
        self.assertEqual((found[0]["check"], found[0]["part"]), ("dupDict", "duplicate plugins"))

    def test_search_and_skip_lines_are_no_finding(self):
        self.assertEqual(qa_logs.findings("dupDict-dup.log", CLEAN_DUP), [])
        self.assertEqual(qa_logs.findings("chkPyConf.log", "\nFound a total of  0 problematic packages and  0 files.\n"), [])

    def test_duplicate_dictionary_block_keeps_xml_paths(self):
        text = CLEAN_DUP + "edm::Wrapper<Foo>\n   ./DataFormats/A/src/classes_def.xml\n   ./DataFormats/B/src/classes_def.xml\n"
        found = qa_logs.findings("dupDict-dup.log", text)
        self.assertEqual(found[0]["items"], ["DataFormats/A/src/classes_def.xml", "DataFormats/B/src/classes_def.xml"])

    def test_python_config_problems_counted(self):
        found = qa_logs.findings("chkPyConf.log", "Pkg/A/python/x_cfi.py\nFound a total of  1 problematic packages and  2 files.\n")
        self.assertEqual(found[0]["name"], "1 problematic packages, 2 files")
        self.assertEqual(found[0]["items"], ["Pkg/A/python/x_cfi.py"])

    def test_same_finding_same_signature_in_another_ib(self):
        a = qa_logs.findings("dupDict-edmPD.log", EDMPD)[0]["signature"]
        b = qa_logs.findings("dupDict-edmPD.log", EDMPD.replace("\n\nClusterAnalyzer", "\n\nOther\n   **libX.so**\n\nClusterAnalyzer"))
        self.assertIn(a, [f["signature"] for f in b])

    def test_a_line_on_its_own_is_no_dupdict_finding(self):
        self.assertEqual(qa_logs.findings("dupDict-dup.log", CLEAN_DUP + "Summary of the check\n"), [])

    def test_unknown_file_ignored(self):
        self.assertEqual(qa_logs.findings("chkLibDeps.log", "anything"), [])


def qa_file(tag=TAG, arch="el9_amd64_gcc14", text=EDMPD) -> dict:
    source = dict(kind="qa", arch=arch, tag=tag, variant="", path="/x", scanned_at="2026-12-14T00:46:00Z", scanner_version=1)
    return dict(kind="qa", source=source, files=[dict(name="dupDict-edmPD.log", text=text, truncated=False, mtime=1)], problems=[])


class ReceiveTests(unittest.TestCase):
    def test_qa_file_accepted_and_saved_where_the_importer_reads(self):
        payload = gzip.compress(json.dumps(qa_file()).encode())
        self.assertGreater(tli.check_member("qa/qa__el9_amd64_gcc14__" + TAG + ".json.gz", payload), 0)
        with tempfile.TemporaryDirectory() as root:
            got = tli.receive(payload, Path(root))
            self.assertEqual(got.path, f"qa/el9_amd64_gcc14/{TAG}/_/qaLogs.json.gz")
            self.assertEqual(tli.receive(payload, Path(root)).status, "unchanged")

    def test_qa_file_without_files_list_rejected(self):
        bad = qa_file()
        del bad["files"]
        with self.assertRaises(tli.Rejected):
            tli.check_member("qa/x.json.gz", gzip.compress(json.dumps(bad).encode()))


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.folder = os.path.join(self.root, "el9_amd64_gcc14", "www", "sun", "20.1-sun-23", TAG)
        os.makedirs(self.folder)
        for name, text in (("dupDict-edmPD.log", EDMPD), ("chkPyConf.log", "ok"), ("chkLibDeps.log", "big")):
            with open(os.path.join(self.folder, name), "w") as fh:
                fh.write(text)

    def test_one_file_per_ib_with_the_qa_logs_only_and_same_bytes_each_time(self):
        found = sender.qa_results(self.root)
        self.assertEqual(list(found), [f"qa/qa__el9_amd64_gcc14__{TAG}.json.gz"])
        doc = json.loads(gzip.decompress(next(iter(found.values()))))
        self.assertEqual(sorted(f["name"] for f in doc["files"]), ["chkPyConf.log", "dupDict-edmPD.log"])
        self.assertEqual(found, sender.qa_results(self.root))
        tli.check_member(next(iter(found)), next(iter(found.values())))   # the VM takes it

    def test_old_builds_not_sent(self):
        old = time.time() - (sender.QA_DAYS + 1) * 86400
        for name in os.listdir(self.folder):
            os.utime(os.path.join(self.folder, name), (old, old))
        self.assertEqual(sender.qa_results(self.root), {})

    def test_confirmed_files_not_sent_again(self):
        outbox = tempfile.mkdtemp()
        sent = []

        def deliver(url, token, body, sleep):
            import io
            import tarfile
            import hashlib
            with tarfile.open(fileobj=io.BytesIO(body)) as tar:
                names = {m.name: tar.extractfile(m).read() for m in tar}
            sent.append(sorted(names))
            return {"saved": {n: hashlib.sha256(d).hexdigest() for n, d in names.items()}}

        counts = {"qa": 0}
        with patch.object(sender, "deliver", deliver):
            sender.send_qa(self.root, outbox, "u", "t", counts, None, print)
            sender.send_qa(self.root, outbox, "u", "t", counts, None, print)
        self.assertEqual(len(sent), 1)
        self.assertEqual(counts["qa"], 1)


    def _deliver_refusing(self, sent):
        def deliver(url, token, body, sleep):
            import io
            import tarfile
            with tarfile.open(fileobj=io.BytesIO(body)) as tar:
                names = [m.name for m in tar]
            sent.append(names)
            return {"saved": {}, "rejected": {n: "bad file name" for n in names}, "kept": {n: "x" for n in names}}
        return deliver

    def test_refused_by_an_old_vm_is_tried_again_later_not_marked_sent(self):
        outbox, sent = tempfile.mkdtemp(), []
        counts = {"qa": 0}
        with patch.object(sender, "deliver", self._deliver_refusing(sent)):
            sender.send_qa(self.root, outbox, "u", "t", counts, None, lambda line: None)
            sender.send_qa(self.root, outbox, "u", "t", counts, None, lambda line: None)   # within the retry time: not again
            self.assertEqual(len(sent), 1)
            with open(os.path.join(outbox, sender.QA_STATE)) as fh:
                state = json.load(fh)
            self.assertEqual(state["sent"], {})
            later = time.time() + sender.QA_RETRY_HOURS * 3600 + 60
            with patch.object(sender.time, "time", return_value=later):
                os.utime(self.folder)   # keep the logs inside the QA window at the later time
                for name in os.listdir(self.folder):
                    os.utime(os.path.join(self.folder, name), (later, later))
                sender.send_qa(self.root, outbox, "u", "t", counts, None, lambda line: None)
        self.assertEqual(len(sent), 2)
        self.assertEqual(counts["qa"], 0)

    def test_a_refused_request_does_not_stop_the_run(self):
        def deliver(url, token, body, sleep):
            raise sender.BadBatch("413 too big")
        lines = []
        with patch.object(sender, "deliver", deliver):
            sender.send_qa(self.root, tempfile.mkdtemp(), "u", "t", {"qa": 0}, None, lines.append)
        self.assertIn("REFUSED", lines[0])


class ImportTests(unittest.TestCase):
    def test_a_bad_file_does_not_stop_the_others(self):
        import ingest_qa_logs
        root = Path(tempfile.mkdtemp())
        for arch in ("a_b_c", "d_e_f"):
            path = root / "qa" / arch / TAG / "_" / "qaLogs.json.gz"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"not gzip" if arch == "a_b_c" else gzip.compress(json.dumps(qa_file(arch=arch)).encode()))
        done = []
        with patch.object(ingest_qa_logs, "source_needs_import", return_value=True), \
                patch.object(ingest_qa_logs, "mark_source_imported", side_effect=lambda *a: done.append(a[1])), \
                patch.object(ingest_qa_logs, "link_runs_to_ibs", return_value=0):
            driver = unittest.mock.MagicMock()
            self.assertEqual(ingest_qa_logs.ingest_qa_logs(driver, root), 1)
        self.assertEqual(done, [f"qalogs:qa/d_e_f/{TAG}/_/qaLogs.json.gz"])


class AnswerTests(unittest.TestCase):
    def test_which_questions(self):
        for q in ("Why we have QA failures", "is QA failure reported?", "dupDict error in CMSSW_20_1_X_2026-12-13-2300",
                  "q/a status of the latest IB", "duplicate plugins?"):
            self.assertTrue(qa.is_qa_question(q), q)
        for q in ("which unit tests fail?", "quality of the build", "Begin Fatal Exception QA", "what does ib-run-qa do?",
                  "the qa-tests job"):
            self.assertFalse(qa.is_qa_question(q), q)

    def test_plugin_library_to_package(self):
        packages = ["EventFilter/Phase2TrackerRawToDigi", "RecoLocalTracker/SubCollectionProducers", "RecoLocalTracker/SiPixel"]
        self.assertEqual(qa._plugin_package("pluginRecoLocalTrackerSubCollectionProducersTestPlugins.so", packages),
                         "RecoLocalTracker/SubCollectionProducers")
        self.assertEqual(qa._plugin_package("pluginPhase2TrackerRawToDigiTest.so", packages), "EventFilter/Phase2TrackerRawToDigi")
        self.assertIsNone(qa._plugin_package("pluginNothing.so", packages))

    def test_follow_up_questions(self):
        for q in ("are they reported?", "since when?", "which PR caused it?", "is it fixed?"):
            self.assertTrue(qa.is_follow_up(q), q)
        for q in ("are the unit tests reported?", "which relvals fail?", "since when does the build fail?",
                  "who touched DataFormats/Foo?", "is #52761 fixed?", "issue 47000?", "since when does 140.051 fail?",
                  "known issues in the latest IB?", "why did CMSSW_20_1_X_2026-12-12-2300 fail?", "why is the sky blue today?"):
            self.assertFalse(qa.is_follow_up(q), q)

    def test_follow_up_stays_on_the_ib_of_the_qa_answer(self):
        archs = [dict(arch="el9_amd64_gcc14", status="error", files=None, truncated=[], findings=[])]
        with patch.object(qa, "_rows", return_value=archs), \
                patch.object(qa, "_reported", return_value=["No cmssw issue or PR opened since 2026-11-29 names `dupDict`."]) as rep:
            text, tag = qa.qa_answer("are they reported?", "CMSSW_20_1_X_2026-12-14-1100", follow_up_tag=TAG)
        self.assertEqual(tag, TAG)
        self.assertIn(TAG, text)
        rep.assert_called_once()   # no logs, but "reported?" still searches GitHub for dupDict

    def test_an_ib_not_imported_is_not_kept_as_the_session_ib(self):
        with patch.object(qa, "_rows", return_value=[]):
            self.assertEqual(qa.qa_answer("QA of CMSSW_20_1_X_2026-12-31-2300?"), ("`CMSSW_20_1_X_2026-12-31-2300` is not imported.", None))

    def test_a_first_qa_question_does_not_search_github(self):
        archs = [dict(arch="el9_amd64_gcc14", status="error", files=None, truncated=[], findings=[])]
        with patch.object(qa, "_rows", return_value=archs), patch.object(qa, "_reported") as rep:
            qa.qa_answer("QA issues of CMSSW_20_1_X_2026-12-13-2300?")
        rep.assert_not_called()

    def test_two_ibs_named_left_to_the_comparison_answers(self):
        self.assertIsNone(qa.qa_answer(f"compare QA of {TAG} and CMSSW_20_1_X_2026-12-12-2300"))

    def test_latest_is_the_latest_even_after_another_ib_in_the_session(self):
        with patch.object(qa, "latest_with_qa", return_value="CMSSW_20_1_X_2026-12-14-1100") as latest, \
                patch.object(qa, "_rows", return_value=[]):
            text = qa.qa_answer("QA of the latest IB?", TAG)[0]
        latest.assert_called_once()
        self.assertIn("CMSSW_20_1_X_2026-12-14-1100", text)

    def test_incomplete_logs_never_say_no_finding(self):
        archs = [dict(arch="el9_amd64_gcc14", status=None, files=["chkPyConf.log"], truncated=[], findings=[])]
        with patch.object(qa, "_rows", return_value=archs):
            text = qa.qa_answer("QA status?", TAG)[0]
        self.assertNotIn("no finding", text.replace("a missing finding", ""))
        self.assertIn("incomplete", text)

    def test_python_config_problem_is_not_a_qa_row_failure(self):
        pyconf = dict(qa_logs.findings("chkPyConf.log", "x\nFound a total of  1 problematic packages and  1 files.\n")[0],
                      ib_tag=TAG, arch="el9_amd64_gcc14")
        archs = [dict(arch="el9_amd64_gcc14", status=None, files=list(qa.DUPDICT_FILES) + ["chkPyConf.log"], truncated=[], findings=[pyconf])]
        with patch.object(qa, "_rows", return_value=archs):
            text = qa.qa_answer("QA status?", TAG)[0]
        self.assertIn("✅ no dupDict finding", text)
        self.assertIn("not part of the Q/A row", text)

    def test_pr_and_issue_numbers_link_to_github(self):
        self.assertEqual(qa._github_link("PR", 52802), "[#52802](https://github.com/cms-sw/cmssw/pull/52802)")
        self.assertEqual(qa._github_link("Issue", 52082), "[#52082](https://github.com/cms-sw/cmssw/issues/52082)")
        with patch.object(qa, "_rows", return_value=[dict(kind="PR", number=52802, title="BES Offline", state="open")]), \
                patch.object(qa, "_github_data_reach", return_value=None):
            text = "\n".join(qa._reported({"name": "ClusterAnalyzer"}, TAG))
        self.assertIn("PR [#52802](https://github.com/cms-sw/cmssw/pull/52802) BES Offline (open)", text)

    def test_ib_time_is_geneva_time(self):
        self.assertEqual(qa._utc("CMSSW_20_1_X_2026-12-10-1100").strftime("%Y-%m-%dT%H:%M"), "2026-12-10T10:00")
        self.assertEqual(qa._utc("CMSSW_20_1_X_2026-07-10-1100").strftime("%Y-%m-%dT%H:%M"), "2026-07-10T09:00")

    def test_without_qa_logs_only_the_status_and_where_to_look(self):
        with patch.object(qa, "_rows", return_value=[dict(arch="el9_amd64_gcc14", status="error", files=None, truncated=[], findings=[])]):
            text = qa.qa_answer("why did QA fail?", TAG)[0]
        self.assertIn("❌ failed", text)
        self.assertIn("not imported", text)

    def test_finding_named_with_libraries(self):
        finding = dict(qa_logs.findings("dupDict-edmPD.log", EDMPD)[0], ib_tag=TAG, arch="el9_amd64_gcc14")
        archs = [dict(arch="el9_amd64_gcc14", status="error", files=list(qa.DUPDICT_FILES), truncated=[], findings=[finding])]
        with patch.object(qa, "_rows", side_effect=[archs, []]), \
                patch.object(qa, "_related_prs", return_value=[]), patch.object(qa, "_reported", return_value=[]):
            text = qa.qa_answer("why did QA fail?", TAG)[0]
        self.assertIn("`ClusterAnalyzer` is defined in 2 libraries", text)
        self.assertIn("pluginPhase2TrackerRawToDigiTest.so", text)
        self.assertNotIn("<", text.replace("<-", ""))

    def test_clean_logs_say_no_finding(self):
        archs = [dict(arch="el9_amd64_gcc14", status="passed", files=list(qa.DUPDICT_FILES), truncated=[], findings=[])]
        with patch.object(qa, "_rows", return_value=archs):
            text = qa.qa_answer("QA status?", TAG)[0]
        self.assertIn("✅ passed", text)
        self.assertIn("have no finding", text)


if __name__ == "__main__":
    unittest.main()
