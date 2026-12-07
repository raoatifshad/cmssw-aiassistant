import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "ingestion"))
from build_graph import (
    build_status_records,
    command_ib_tag,
    command_records,
    command_source_paths,
    discover_clang_builds,
    exit_code_records,
    file_hash,
    github_issue_from_issue,
    github_pr_from_issue,
    github_reference_numbers,
    ib_key,
    is_unchanged,
    merged_pr_records,
    pr_cache_records,
    relval_default_records,
    relval_exception_records,
)


class IncrementalGraphTests(unittest.TestCase):
    def test_relval_default_records_keep_architectures_with_gpu_or_rntuple_results(self):
        # ":gpu;..." / ":other;..." are extras of that architecture, not another one: the production architecture
        # el9_amd64_gcc14 carries them in every recent IB and was dropped (found 2026-12-07)
        records = relval_default_records({
            "CMSSW_20_1_X_2026-08-10-1100": (
                "el8_amd64_gcc13:gpu;amd_mi300x,"
                "el9_amd64_gcc13:gpu;amd_mi300x:other;rntuple,"
                "el9_amd64_gcc14"
            ),
            "CMSSW_13_0_X_2026-08-02-0000": "el8_amd64_gcc11,slc7_amd64_gcc11",
        })

        self.assertEqual(records, [
            {"tag": "CMSSW_20_1_X_2026-08-10-1100", "arch": "el8_amd64_gcc13"},
            {"tag": "CMSSW_20_1_X_2026-08-10-1100", "arch": "el9_amd64_gcc13"},
            {"tag": "CMSSW_20_1_X_2026-08-10-1100", "arch": "el9_amd64_gcc14"},
            {"tag": "CMSSW_13_0_X_2026-08-02-0000", "arch": "el8_amd64_gcc11"},
            {"tag": "CMSSW_13_0_X_2026-08-02-0000", "arch": "slc7_amd64_gcc11"},
        ])

    def test_command_source_paths_select_latest_snapshot_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            current = root / "el9_amd64_gcc13" / "2026-08-12-1100" / "CMSSW_20_1_X.json"
            older = root / "el9_amd64_gcc13" / "2026-08-11-2300" / "CMSSW_20_1_X.json"
            separate_flavor = root / "el9_amd64_gcc13" / "2026-08-11-2300" / "other" / "rntuple" / "CMSSW_20_1_X.json"
            for path in (current, older, separate_flavor):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")

            self.assertEqual(command_source_paths(root), [separate_flavor, current])
            self.assertEqual(command_source_paths(root, include_history=True), [older, separate_flavor, current])
            self.assertEqual(command_ib_tag(root, current), "CMSSW_20_1_X_2026-08-12-1100")

    def test_domain_command_records_keep_workflow_provenance(self):
        records = command_records(
            {"37634.21-1": "1c345a9ac6bf59e9", "not-a-workflow": "ignored"},
            "CMSSW_20_1_X_2026-08-11-2300",
            "el9_amd64_gcc13",
        )

        self.assertEqual(records, [{
            "key": "CMSSW_20_1_X_2026-08-11-2300:el9_amd64_gcc13:37634.21-1",
            "relval_key": "CMSSW_20_1_X_2026-08-11-2300:el9_amd64_gcc13:37634.21",
            "workflow_id": "37634.21",
            "workflow_step": "37634.21-1",
            "step": 1,
            "command_hash": "1c345a9ac6bf59e9",
            "tag": "CMSSW_20_1_X_2026-08-11-2300",
            "arch": "el9_amd64_gcc13",
        }])

    def test_pr_cache_records_preserve_only_supplied_metadata(self):
        records = pr_cache_records({"51668": {
            "hash": "1234567890abcdef1234567890abcdef12345678",
            "title": "A supplied title",
            "author": "author",
            "branch": "CMSSW_20_1_X",
            "user_ref": "topic",
        }})

        self.assertEqual(records[0]["number"], 51668)
        self.assertEqual(records[0]["sha"], "1234567890abcdef1234567890abcdef12345678")
        self.assertEqual(records[0]["branch"], "CMSSW_20_1_X")

    def test_exit_code_records_parses_codes_as_integers(self):
        records = exit_code_records({"16640": "OtherCMS", "35584": "SIGSEGV"})

        self.assertIn({"code": 16640, "name": "OtherCMS"}, records)
        self.assertIn({"code": 35584, "name": "SIGSEGV"}, records)

    def test_exit_code_records_skips_malformed_entries(self):
        records = exit_code_records({"not-a-number": "Whatever", "16640": "", "35584": "SIGSEGV"})

        self.assertEqual(records, [{"code": 35584, "name": "SIGSEGV"}])

    def test_ib_key_preserves_architecture(self):
        tag = "CMSSW_20_1_X_2026-08-03-2300"
        self.assertEqual(ib_key(tag, "el9_amd64_gcc13"), f"{tag}:el9_amd64_gcc13")
        self.assertNotEqual(
            ib_key(tag, "el9_amd64_gcc13"),
            ib_key(tag, "el9_amd64_gcc14"),
        )

    def test_hash_decision_skips_only_unchanged_source(self):
        self.assertTrue(is_unchanged("same", "same"))
        self.assertFalse(is_unchanged("old", "new"))
        self.assertFalse(is_unchanged("same", "same", force=True))

    def test_file_hash_changes_when_contents_change(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            path.write_text('{"value": 1}')
            first = file_hash(path)
            path.write_text('{"value": 2}')
            self.assertNotEqual(first, file_hash(path))

    def test_discovers_clang_builds_from_separate_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "CMSSW_20_1_X_2026-08-03-2300" / "el9_amd64_gcc13" / "build-logs"
            second = root / "CMSSW_20_1_X_2026-08-04-2300" / "el9_amd64_gcc14" / "build-logs"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            (root / "not-a-build").mkdir()

            builds = discover_clang_builds(root)

        self.assertEqual(
            builds,
            [
                ("CMSSW_20_1_X_2026-08-03-2300", "el9_amd64_gcc13", first),
                ("CMSSW_20_1_X_2026-08-04-2300", "el9_amd64_gcc14", second),
            ],
        )

    def test_github_issue_normalizes_only_pull_requests(self):
        issue = {
            "number": 51633,
            "title": "Move Run 4 default to D127",
            "body": "description",
            "labels": [{"name": "fully-signed"}],
            "user": {"login": "kpedro88"},
            "milestone": {"title": "CMSSW_20_1_X"},
            "pull_request": {"merged_at": "2026-08-10T06:47:43Z"},
            "state": "closed",
        }

        pr = github_pr_from_issue(issue)

        self.assertEqual(pr["number"], 51633)
        self.assertEqual(pr["labels"], ["fully-signed"])
        self.assertEqual(pr["author"], "kpedro88")
        self.assertEqual(pr["merged_at"], "2026-08-10T06:47:43Z")
        self.assertEqual(pr["state"], "closed")
        self.assertIsNone(github_pr_from_issue({"number": 51634}))

    def test_github_issue_normalizes_only_non_pull_requests(self):
        issue = {
            "number": 51634,
            "title": "Regression in geometry workflow",
            "state": "open",
            "labels": [{"name": "bug"}],
            "user": {"login": "reporter"},
        }

        normalized = github_issue_from_issue(issue)

        self.assertEqual(normalized["number"], 51634)
        self.assertEqual(normalized["state"], "open")
        self.assertEqual(normalized["labels"], ["bug"])
        self.assertIsNone(github_issue_from_issue({**issue, "pull_request": {}}))

    def test_github_reference_numbers_are_unique(self):
        self.assertEqual(
            github_reference_numbers(
                "Followup to #51601; also see #51601, #51620, and "
                "https://github.com/cms-sw/cmssw/pull/51562#issuecomment-1."
            ),
            [51562, 51601, 51620],
        )

    def test_relval_exception_records_preserve_exception_workflow_mapping(self):
        records = relval_exception_records({
            "An exception of category 'NoSecondaryFiles' occurred while": ["37834.0", 140.051],
        }, "CMSSW_20_1_X_2026-08-12-1100", "el9_amd64_gcc13")

        self.assertEqual([record["workflow_id"] for record in records], ["37834.0", "140.051"])
        self.assertTrue(all(record["exception_hash"] for record in records))
        self.assertTrue(all(record["exception"].startswith("An exception") for record in records))

    def test_build_status_records_keep_architecture_and_warning_totals(self):
        records = build_status_records([{
            "release_name": "CMSSW_20_1_DBG_X_2026-08-07-2300",
            "builds": [{
                "arch": "el9_amd64_gcc13",
                "passed": "warning",
                "details": {"compWarning": 1, "ignoreWarning": 2117},
            }],
        }])

        self.assertEqual(records, [{
            "tag": "CMSSW_20_1_DBG_X_2026-08-07-2300",
            "arch": "el9_amd64_gcc13",
            "release": "CMSSW_20_1_DBG_X",
            "parent_tag": "CMSSW_20_1_X_2026-08-07-2300",
            "variant": "DBG",
            "status": "warning",
            "comp_warnings": 1,
            "ignored_warnings": 2117,
            "addon_status": None,
        }])

    def test_build_status_records_translate_addon_pass_fail_booleans(self):
        # The 'addons' list is a separate array in the same queue-summary
        # entry, keyed by arch -- 'passed' there is a genuine JSON boolean,
        # unlike builds[].passed which is a status string ('passed'/'warning'/
        # 'error'). No per-test detail exists in this source at all (details
        # is always {}), so this stays a whole-architecture flag.
        records = build_status_records([{
            "release_name": "CMSSW_20_1_X_2026-08-07-2300",
            "builds": [
                {"arch": "el9_amd64_gcc13", "passed": "passed", "details": {}},
                {"arch": "el8_amd64_gcc14", "passed": "passed", "details": {}},
            ],
            "addons": [
                {"arch": "el9_amd64_gcc13", "passed": False, "details": {}},
            ],
        }])

        by_arch = {record["arch"]: record["addon_status"] for record in records}
        self.assertEqual(by_arch, {"el9_amd64_gcc13": "error", "el8_amd64_gcc14": None})

    def test_merged_pr_import_keeps_earlier_builds_links(self):
        # 2026-11-04: each import deleted the previous import's MERGED_BEFORE links, and the
        # source file only lists the last few builds, so older builds lost their PR lists
        import tempfile, json as _json
        from unittest.mock import MagicMock, patch as _patch
        import build_graph
        session = MagicMock()
        driver = MagicMock()
        driver.session.return_value.__enter__.return_value = session
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            _json.dump([{"base_branch": "CMSSW_20_1_X", "comparisons": [{
                "compared_tags": "CMSSW_20_1_X_2026-11-01-2300-->CMSSW_20_1_X_2026-11-02-1100",
                "merged_prs": [{"number": "52223", "author_login": "fwyzard", "hash": "abc"}]}]}], handle)
        with _patch.object(build_graph, "source_needs_import", return_value=True), \
                _patch.object(build_graph, "mark_source_imported"):
            build_graph.ingest_merged_prs(driver, build_graph.Path(handle.name))
        queries = " ".join(str(call.args[0]) for call in session.run.call_args_list)
        self.assertNotIn("DELETE", queries)
        self.assertIn("MERGE (pr)-[rel:MERGED_BEFORE]->(ib)", queries)

    def test_merged_pr_records_attach_to_the_target_tag_of_each_comparison(self):
        # merged_prs_summary.json's compared_tags is "SOURCE-->TARGET"; the
        # PRs in merged_prs are new as of TARGET, not SOURCE -- this is the
        # per-build "recently merged" changelog the CMSSDT dashboard shows
        # under each IB tag's tab (find_prs_before_ib's missing ingestion
        # half, see ingest_merged_prs).
        payload = [{
            "base_branch": "CMSSW_20_1_X",
            "comparisons": [{
                "compared_tags": "CMSSW_20_1_X_2026-08-25-1100-->CMSSW_20_1_X_2026-08-25-2300",
                "merged_prs": [
                    {"number": "51750", "author_login": "makortel", "hash": "431734c"},
                    {"number": "51715", "author_login": "aterigun", "hash": "997d5b7"},
                ],
            }],
        }]

        records = merged_pr_records(payload)

        self.assertEqual(records, [
            {"target_tag": "CMSSW_20_1_X_2026-08-25-2300", "number": 51750,
             "author_login": "makortel", "commit_hash": "431734c"},
            {"target_tag": "CMSSW_20_1_X_2026-08-25-2300", "number": 51715,
             "author_login": "aterigun", "commit_hash": "997d5b7"},
        ])

    def test_merged_pr_records_skip_malformed_entries(self):
        payload = [{
            "base_branch": "CMSSW_20_1_X",
            "comparisons": [
                {"compared_tags": "no-arrow-here", "merged_prs": [{"number": "1"}]},
                {"compared_tags": "A-->", "merged_prs": [{"number": "2"}]},
                {"compared_tags": "A-->B", "merged_prs": [{"number": "not-a-number"}]},
                {"compared_tags": "A-->B", "merged_prs": [{"number": "3"}]},
            ],
        }]

        records = merged_pr_records(payload)

        self.assertEqual(records, [{"target_tag": "B", "number": 3, "author_login": None, "commit_hash": None}])


if __name__ == "__main__":
    unittest.main()
