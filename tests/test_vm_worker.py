"""deploy/vm/worker.py: when each job is due, what it skips, and that a failing job
is recorded without stopping the worker."""
import datetime as dt
import gzip
import importlib.util
import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_spec = importlib.util.spec_from_file_location(
    "vm_worker", Path(__file__).resolve().parent.parent / "deploy" / "vm" / "worker.py")
worker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(worker)

AT = lambda s: dt.datetime.fromisoformat(s)
DEFAULT_CMSREPO_AT = list(worker.CMSREPO_AT)   # as loaded, before any test patches it


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        # cmsrepo on the same two slots here: these tests are about the slot logic itself
        patcher = patch.multiple(worker, REFRESH_AT=[(0, 30), (12, 30)], CMSREPO_AT=[(0, 30), (12, 30)],
                                 REFRESH_STEPS=["cmsrepo", "exceptions", "docs"], TESTLOGS_EVERY=dt.timedelta(minutes=30))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_last_slot(self):
        self.assertEqual(worker.last_refresh_slot(AT("2026-11-16T12:29:00")), AT("2026-11-16T00:30:00"))
        self.assertEqual(worker.last_refresh_slot(AT("2026-11-16T12:30:00")), AT("2026-11-16T12:30:00"))
        self.assertEqual(worker.last_refresh_slot(AT("2026-11-16T00:10:00")), AT("2026-11-15T12:30:00"))

    def test_a_fresh_worker_runs_everything_once(self):
        self.assertEqual(worker.due_jobs({}, AT("2026-11-16T15:00:00")), ["cmsrepo", "exceptions", "docs", "testlogs"])

    def test_refresh_runs_once_per_slot_even_after_a_failure(self):
        state = {n: {"tried_at": "2026-11-16T12:30:05", "ok": n != "exceptions"} for n in ("cmsrepo", "exceptions", "docs")}
        state["testlogs"] = {"tried_at": "2026-11-16T14:50:00"}
        self.assertEqual(worker.due_jobs(state, AT("2026-11-16T15:00:00")), [])           # a failure waits for 00:30
        self.assertEqual(worker.due_jobs(state, AT("2026-11-17T00:30:00")), ["cmsrepo", "exceptions", "docs", "testlogs"])

    def test_a_slot_missed_while_down_runs_at_start(self):
        state = {n: {"tried_at": "2026-11-15T12:30:01"} for n in ("cmsrepo", "exceptions", "docs")}
        state["testlogs"] = {"tried_at": "2026-11-16T09:00:00"}
        self.assertEqual(worker.due_jobs(state, AT("2026-11-16T09:10:00")), ["cmsrepo", "exceptions", "docs"])

    def test_testlogs_every_30_minutes(self):
        state = {n: {"tried_at": "2026-11-16T12:30:01"} for n in ("cmsrepo", "exceptions", "docs")}
        state["testlogs"] = {"tried_at": "2026-11-16T14:40:00"}
        self.assertEqual(worker.due_jobs(state, AT("2026-11-16T15:09:00")), [])
        self.assertEqual(worker.due_jobs(state, AT("2026-11-16T15:10:00")), ["testlogs"])


class WarmupTests(unittest.TestCase):
    """The page cache is warmed once when the worker starts, before the imports."""

    def test_warmup_runs_the_read_only_script(self):
        with patch.object(worker, "run") as run:
            self.assertEqual(worker.job_warmup(), "page cache warmed")
        self.assertEqual(run.call_args.args[0][1:], ["ingestion/warm_page_cache.py"])

    def test_warmup_is_never_a_scheduled_job(self):
        self.assertNotIn("warmup", worker.due_jobs({}, AT("2026-11-16T15:00:00")))

    def test_start_warms_in_the_background_and_runs_the_due_jobs_at_once(self):
        ran, started = [], []
        with patch.object(worker, "run_job", side_effect=lambda name, state: ran.append(name)), \
             patch.object(worker, "start_in_background", side_effect=lambda name: started.append(name) or {}), \
             patch.object(worker, "load_state", return_value={}), patch.object(worker, "log"), \
             patch.object(worker.signal, "signal"), patch.object(worker.time, "sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                worker.main(["worker.py"])
        self.assertEqual(started, ["warmup"])
        self.assertIn("testlogs", ran)
        self.assertNotIn("warmup", ran)

    def test_the_main_loop_records_the_background_warmup_result(self):
        saved = []
        outcome = {"tried_at": "2026-11-16T03:13:08", "seconds": 2400, "result": "page cache warmed", "ok": True}
        sleeps = iter([None, StopIteration])

        def sleep(_):
            step = next(sleeps)
            if step is StopIteration:
                raise StopIteration
        with patch.object(worker, "start_in_background", return_value=outcome), \
             patch.object(worker, "due_jobs", return_value=[]), patch.object(worker, "load_state", side_effect=lambda: {}), \
             patch.object(worker, "save_state", side_effect=lambda state: saved.append(dict(state))), \
             patch.object(worker, "log"), patch.object(worker.signal, "signal"), \
             patch.object(worker.time, "sleep", side_effect=sleep):
            with self.assertRaises(StopIteration):
                worker.main(["worker.py"])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["warmup"]["ok_at"], "2026-11-16T03:13:08")
        self.assertEqual(saved[0]["warmup"]["seconds"], 2400)

    def test_background_job_reports_its_outcome(self):
        with patch.object(worker, "job_warmup", side_effect=worker.StepFailed("timed out after 90 min: x")), \
             patch.dict(worker.REFRESH_JOBS, {"warmup": lambda: worker.job_warmup()}), patch.object(worker, "log"):
            outcome = worker.start_in_background("warmup")
            for _ in range(100):
                if "ok" in outcome:
                    break
                time.sleep(0.01)
        self.assertFalse(outcome["ok"])
        self.assertIn("timed out after 90 min", outcome["result"])


class HourlyCmsrepoTests(unittest.TestCase):
    """cmsrepo every hour at :30 (the IB page's data is pushed about hourly); exceptions and docs
    stay at 00:30 and 12:30."""

    def setUp(self):
        patcher = patch.multiple(worker, REFRESH_AT=[(0, 30), (12, 30)], CMSREPO_AT=[(h, 30) for h in range(24)],
                                 REFRESH_STEPS=["cmsrepo", "exceptions", "docs"], TESTLOGS_EVERY=dt.timedelta(minutes=30))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _state(self, cmsrepo, others="2026-11-16T12:30:05"):
        state = {"cmsrepo": {"tried_at": cmsrepo}, "exceptions": {"tried_at": others}, "docs": {"tried_at": others}}
        state["testlogs"] = {"tried_at": "2026-11-16T14:50:00"}
        return state

    def test_default_is_every_hour_at_half_past(self):
        self.assertEqual(DEFAULT_CMSREPO_AT, [(h, 30) for h in range(24)])

    def test_cmsrepo_is_due_every_hour_the_others_are_not(self):
        self.assertEqual(worker.due_jobs(self._state("2026-11-16T13:30:04"), AT("2026-11-16T14:31:00")), ["cmsrepo"])
        self.assertEqual(worker.due_jobs(self._state("2026-11-16T14:30:40"), AT("2026-11-16T15:00:00")), [])

    def test_at_half_past_twelve_cmsrepo_runs_first(self):
        # exceptions attach to RelVals already in the graph: the fresh cmsrepo import comes first
        due = worker.due_jobs(self._state("2026-11-17T11:30:03", others="2026-11-17T00:30:05"), AT("2026-11-17T12:31:00"))
        self.assertEqual(due, ["cmsrepo", "exceptions", "docs", "testlogs"])   # testlogs: last run 11-16

    def test_own_times_can_be_set(self):
        self.assertEqual(worker._times("06:15,18:15"), [(6, 15), (18, 15)])
        with patch.object(worker, "CMSREPO_AT", worker._times("06:15,18:15")):
            self.assertEqual(worker.due_jobs(self._state("2026-11-16T06:15:02"), AT("2026-11-16T15:00:00")), [])
            self.assertEqual(worker.due_jobs(self._state("2026-11-16T06:15:02"), AT("2026-11-16T18:15:00")), ["cmsrepo", "testlogs"])


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        patcher = patch.multiple(worker, RESULTS=root / "results", RECEIVED=root / "received", STATE_DIR=root / "worker",
                                 STATE=root / "worker" / "state.json", SOURCES=root / "sources")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = root

    def _result(self, name, mtime):
        path = self.root / "results" / "relval" / "el9_amd64_gcc14" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt") as fh:
            json.dump({}, fh)
        os.utime(path, (mtime, mtime))

    def test_testlogs_imports_only_when_a_file_changed(self):
        state = {}
        with patch.object(worker, "run") as run:
            self.assertEqual(worker.job_testlogs(state), "no results files yet")
            self._result("a.json.gz", 1_000_000)
            self.assertIn("imported", worker.job_testlogs(state))
            self.assertEqual(worker.job_testlogs(state), "nothing new")
            self._result("b.json.gz", 2_000_000)                       # a new or rewritten (merged) file
            self.assertIn("imported", worker.job_testlogs(state))
        self.assertEqual(run.call_count, 2)
        self.assertIn("ingest_test_logs.py", run.call_args.args[0][1])

    def _batch(self, name, folder="received", age_days=0.0):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        t = worker.time.time() - age_days * 86400
        os.utime(path, (t, t))
        return path

    def test_waiting_batches_are_merged_before_the_import(self):
        self._result("a.json.gz", 1_000_000)
        self._batch("1.tar")
        with patch.object(worker, "run") as run:
            worker.job_testlogs({})
        self.assertEqual([c.args[0][1] for c in run.call_args_list],
                         ["ingestion/merge_test_log_batches.py", "ingestion/ingest_test_logs.py"])

    def test_imported_batches_are_deleted_after_the_kept_days(self):
        self._result("a.json.gz", 1_000_000)
        old, new = self._batch("old.tar", "received/merged", 8), self._batch("new.tar", "received/merged", 1)
        waiting = self._batch("wait.tar", age_days=30)
        with patch.object(worker, "run"):
            self.assertIn("1 imported batches deleted", worker.job_testlogs({}))
        self.assertEqual([p.exists() for p in (old, new, waiting)], [False, True, True])
        with patch.object(worker, "run"), patch.object(worker, "RECEIVED_KEEP_DAYS", 0):
            worker.job_testlogs({})
        self.assertEqual([p.exists() for p in (new, waiting)], [False, True])

    def test_refused_files_are_counted_and_deleted_after_30_days(self):
        self._result("a.json.gz", 1_000_000)
        old, new = self._batch("a__x", "received/rejected", 31), self._batch("b__y", "received/rejected", 2)
        self._batch("b__y.reason.txt", "received/rejected", 2)
        state = {}
        with patch.object(worker, "run"):
            self.assertIn("1 refused files", worker.job_testlogs(state))
        self.assertEqual((state["testlogs"]["refused_files"], old.exists(), new.exists()), (1, False, True))

    def test_nothing_is_deleted_when_the_merge_or_the_import_failed(self):
        self._result("a.json.gz", 1_000_000)
        old = self._batch("old.tar", "received/merged", 8)
        self._batch("1.tar")
        for script in ("merge_test_log_batches", "ingest_test_logs"):
            calls = []

            def run(cmd, *a, script=script, calls=calls):
                calls.append(cmd[1])
                if script in cmd[1]:
                    raise worker.StepFailed("exit 1")
            with patch.object(worker, "run", run), self.assertRaises(worker.StepFailed):
                worker.job_testlogs({})
            self.assertTrue(old.exists())
            self.assertIn("ingestion/ingest_test_logs.py", calls)          # what did merge is still imported

    def test_an_unreadable_results_folder_fails_instead_of_saying_no_files(self):
        self._result("a.json.gz", 1_000_000)
        with patch.object(worker.os, "access", return_value=False):
            with self.assertRaises(worker.StepFailed):
                worker.job_testlogs({})
        sub = self.root / "results" / "relval" / "el9_amd64_gcc14"
        sub.chmod(0)                                    # a folder below it: os.walk would skip it silently
        self.addCleanup(sub.chmod, 0o755)
        if os.access(sub, os.R_OK):                     # running as root: permissions not enforced
            self.skipTest("root ignores folder permissions")
        with self.assertRaises(worker.StepFailed):
            worker.job_testlogs({})

    def test_a_failed_import_is_tried_again_next_time(self):
        self._result("a.json.gz", 1_000_000)
        state = {}
        with patch.object(worker, "run", side_effect=worker.StepFailed("exit 1")):
            self.assertFalse(worker.run_job("testlogs", state))
        self.assertNotIn("imported_up_to", state["testlogs"])
        with patch.object(worker, "run"):
            self.assertIn("imported", worker.job_testlogs(state))

    def test_a_failing_job_is_recorded_and_does_not_stop_the_worker(self):
        state = {}
        with patch.dict(worker.REFRESH_JOBS, {"cmsrepo": lambda: 1 / 0}):
            self.assertFalse(worker.run_job("cmsrepo", state))
        saved = json.loads(worker.STATE.read_text())
        self.assertFalse(saved["cmsrepo"]["ok"])
        self.assertIn("ZeroDivisionError", saved["cmsrepo"]["result"])
        self.assertNotIn("ok_at", saved["cmsrepo"])

    def test_an_empty_exceptions_export_is_never_imported(self):
        good, empty, broken = (self.root / n for n in ("good.json", "empty.json", "broken.json"))
        good.write_text(json.dumps({"hits": {"hits": [{"_id": 1}]}}))
        empty.write_text(json.dumps({"hits": {"hits": []}}))
        broken.write_text('{"hits": ')
        self.assertEqual([worker.export_is_usable(p) for p in (good, empty, broken)], [True, False, False])

        def fake_run(cmd, timeout_s, cwd=None, stdout=None):
            if "es-cmssw-exceptions.py" in cmd:
                stdout.write(json.dumps({"hits": {"hits": []}}))
            elif "build_graph.py" in " ".join(map(str, cmd)):
                raise AssertionError("an empty export reached the graph")
        with patch.object(worker, "git_update"), patch.object(worker, "run", side_effect=fake_run):
            with self.assertRaises(worker.StepFailed):
                worker.job_exceptions()


class GithubTests(unittest.TestCase):
    """The GitHub backup pushed to /data/github: imported at 04:00, only when latest.txt moved."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.github = root / "github"
        patcher = patch.multiple(worker, GITHUB=self.github, SOURCES=root / "sources",
                                 REFRESH_AT=[(0, 30), (12, 30)], CMSREPO_AT=[(0, 30), (12, 30)], GITHUB_AT=[(4, 0)],
                                 REFRESH_STEPS=["cmsrepo", "github"], TESTLOGS_EVERY=dt.timedelta(minutes=30))
        patcher.start()
        self.addCleanup(patcher.stop)
        (root / "sources" / "cmsrepo").mkdir(parents=True)

    def _latest(self, value):
        self.github.mkdir(parents=True, exist_ok=True)
        (self.github / "latest.txt").write_text(value)

    def test_due_once_a_day_at_four(self):
        state = {"cmsrepo": {"tried_at": "2026-12-09T00:30:05"}, "github": {"tried_at": "2026-12-09T04:00:03"},
                 "testlogs": {"tried_at": "2026-12-09T11:50:00"}}
        self.assertEqual(worker.due_jobs(state, AT("2026-12-09T12:00:00")), [])
        self.assertEqual(worker.due_jobs(state, AT("2026-12-10T04:00:00")), ["cmsrepo", "github", "testlogs"])

    def test_no_backup_or_no_latest_txt_imports_nothing(self):
        with patch.object(worker, "run") as run:
            self.assertEqual(worker.job_github({}), "no GitHub backup yet")
            self.github.mkdir(parents=True)
            self.assertEqual(worker.job_github({}), "GitHub backup not complete yet (no latest.txt)")
        run.assert_not_called()

    def test_imports_issues_then_patches_only_when_latest_moved(self):
        state = {}
        self._latest("1796803528")
        with patch.object(worker, "run") as run:
            run.return_value = "52683 PRs/issues and 99000 comment files/patches in the graph, newest update x\n"
            result = worker.job_github(state)
            self.assertTrue(result.startswith("imported backup of 2026-12-09 "), result)
            self.assertTrue(result.endswith(": 52683 PRs/issues and 99000 comment files/patches in the graph, newest update x"))
            scripts = [c.args[0][1] for c in run.call_args_list]
            self.assertEqual(scripts, ["ingestion/build_graph.py", "ingestion/ingest_github_patches.py",
                                       "ingestion/check_github_import.py"])
            self.assertNotIn("--reconcile", run.call_args_list[0].args[0])
            run.reset_mock()
            self.assertTrue(worker.job_github(state).startswith("backup unchanged"))
            run.assert_not_called()
            self._latest("1796889928")
            worker.job_github(state)
            self.assertEqual(run.call_count, 3)

    def test_a_failed_import_is_tried_again_next_time(self):
        state = {}
        self._latest("1796803528")
        with patch.object(worker, "run", side_effect=worker.StepFailed("exit 1")):
            with self.assertRaises(worker.StepFailed):
                worker.job_github(state)
        self.assertNotIn("imported_latest", state.get("github", {}))

    def test_a_failed_check_is_tried_again_and_says_what_is_missing(self):
        state = {}
        self._latest("1796803528")
        missing = worker.StepFailed("exit 1: check_github_import.py -- not all imported: 2 missing (pr:52746, pr:52761) of 9")
        with patch.object(worker, "run", side_effect=["", "", missing]):
            with self.assertRaisesRegex(worker.StepFailed, "2 missing"):
                worker.job_github(state)
        self.assertNotIn("imported_latest", state["github"])


class CommandsTests(unittest.TestCase):
    def test_the_count_goes_into_the_status_and_it_only_runs_when_listed(self):
        with patch.object(worker, "run", return_value="note\n120 repeated workflow commands deleted, 30 kept\n") as run:
            self.assertEqual(worker.REFRESH_JOBS["commands"](), "120 repeated workflow commands deleted, 30 kept")
        self.assertEqual(run.call_args.args[0][1:], ["ingestion/compact_workflow_commands.py", "--apply"])
        self.assertNotIn("commands", worker.REFRESH_STEPS)


class PruneTests(unittest.TestCase):
    OUT = "Would delete ...:\n  chat turns     194,812\n  total          332,931\n"

    def test_a_dry_run_unless_apply_is_set(self):
        with patch.dict(os.environ, {"WORKER_PRUNE_APPLY": ""}), patch.object(worker, "run", return_value=self.OUT) as run:
            self.assertEqual(worker.REFRESH_JOBS["prune"](), "dry run: would delete 332,931 nodes")
        cmd = run.call_args.args[0][1:]
        self.assertNotIn("--apply", cmd)
        self.assertEqual(cmd, ["ingestion/prune_old_data.py", "--keep-warnings", "--days", "90", "--chat-days", "15",
                               "--chat-max-mb", "2000"])

    def test_apply_deletes(self):
        with patch.dict(os.environ, {"WORKER_PRUNE_APPLY": "1", "WORKER_PRUNE_CHAT_DAYS": "30"}), \
                patch.object(worker, "run", return_value=self.OUT) as run:
            self.assertEqual(worker.REFRESH_JOBS["prune"](), "deleted 332,931 nodes")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[-1], "--apply")
        self.assertEqual(cmd[cmd.index("--chat-days") + 1], "30")

    def test_due_once_a_day_at_two_when_listed(self):
        with patch.multiple(worker, REFRESH_STEPS=["prune"], PRUNE_AT=[(2, 0)], TESTLOGS_EVERY=dt.timedelta(days=9)):
            state = {"prune": {"tried_at": "2026-12-09T02:00:04"}, "testlogs": {"tried_at": "2026-12-09T11:50:00"}}
            self.assertEqual(worker.due_jobs(state, AT("2026-12-10T01:59:00")), [])
            self.assertEqual(worker.due_jobs(state, AT("2026-12-10T02:00:00")), ["prune"])


class RunTests(unittest.TestCase):
    def test_a_failure_says_the_last_output_line(self):
        with self.assertRaisesRegex(worker.StepFailed, "exit 1: .* -- the reason"):
            worker.run([sys.executable, "-c", "print('detail'); print('the reason'); raise SystemExit(1)"], 60, cwd=Path("."))

    def test_the_output_is_returned(self):
        self.assertEqual(worker.run([sys.executable, "-c", "print('done')"], 60, cwd=Path(".")).strip(), "done")


class StaleGitLockTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        (self.repo / ".git").mkdir()
        self.lock = self.repo / ".git" / "index.lock"
        patcher = patch.object(worker, "log")
        self.log = patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_old_lock_is_removed_and_logged(self):
        self.lock.touch()
        old = worker.time.time() - 2 * 3600
        os.utime(self.lock, (old, old))
        worker.remove_stale_git_lock(self.repo)
        self.assertFalse(self.lock.exists())
        self.assertIn("stale", self.log.call_args.args[0])

    def test_a_fresh_lock_is_kept(self):
        self.lock.touch()
        worker.remove_stale_git_lock(self.repo)
        self.assertTrue(self.lock.exists())
        self.log.assert_not_called()

    def test_no_lock_nothing_happens(self):
        worker.remove_stale_git_lock(self.repo)
        self.log.assert_not_called()

    def test_git_update_checks_the_lock_before_fetch(self):
        calls = []
        with patch.object(worker, "remove_stale_git_lock", side_effect=lambda p: calls.append("lock")), \
             patch.object(worker, "run", side_effect=lambda cmd, *a, **k: calls.append(cmd[3])), \
             patch.object(worker.subprocess, "run"):
            worker.git_update(self.repo, "url")
        self.assertEqual(calls[:2], ["lock", "fetch"])


class StopTests(unittest.TestCase):
    def test_sigterm_stops_the_worker_cleanly(self):
        # podman stop: the worker must exit at once with code 0, not wait to be killed
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        with patch.object(worker, "due_jobs", return_value=[]), patch.object(worker, "load_state", return_value={}), \
                patch.object(worker, "log"), patch.object(worker, "run_job"), \
                patch.object(worker.time, "sleep", side_effect=lambda _: os.kill(os.getpid(), signal.SIGTERM)):
            with self.assertRaises(SystemExit) as stop:
                worker.main(["worker.py"])
        self.assertEqual(stop.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
