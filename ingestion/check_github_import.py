"""Checks that the GitHub backup is in the graph: every PR, issue, comments file and patch.

    PYTHONPATH=ingestion venv/bin/python ingestion/check_github_import.py --github-issues /path/to/issues

For each item of the backup it works out the ImportState the importers write (same source_id, same
hash) and compares it with the graph. Missing = never imported; outdated = an older version is in the
graph. Prints one summary line last; exit 1 when anything is missing or outdated. Read-only.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "graph"))

from build_graph import github_issue_from_issue, github_pr_from_issue, json_hash  # noqa: E402
from ingest_github_patches import scan  # noqa: E402

SOURCE_TYPES = ["github-pr", "github-issue", "github-comments", "github-patch"]
SHOW = 10


def expected_states(root: Path) -> tuple[dict[str, str], str]:
    """source_id -> hash the importers store for this backup, and the newest updated_at in it."""
    expected: dict[str, str] = {}
    newest = ""
    for issue_path in sorted(root.rglob("issue.json")):
        payload = json.loads(issue_path.read_text())
        item = github_pr_from_issue(payload)
        kind = "PR" if item else "Issue"
        item = item or github_issue_from_issue(payload)
        if item is None:
            continue                                  # not a PR or issue: the importer skips it too
        expected[f"github-{kind.lower()}:cmssw:{item['number']}"] = json_hash(payload)
        newest = max(newest, item.get("updated_at") or "")
        comments_path = issue_path.with_name("comments.json")
        if comments_path.is_file():
            comments = json.loads(comments_path.read_text())
            if isinstance(comments, list):
                expected[f"github-comments:cmssw:{kind}:{item['number']}"] = json_hash(comments)
    for number, _, state in scan(root):
        if number is not None:
            expected[f"github-patch:cmssw:{number}"] = state
    return expected, newest


def compare(expected: dict[str, str], imported: dict[str, str]) -> tuple[list[str], list[str]]:
    missing = sorted(sid for sid in expected if sid not in imported)
    outdated = sorted(sid for sid, value in expected.items() if sid in imported and imported[sid] != value)
    return missing, outdated


def summary(expected: dict[str, str], missing: list[str], outdated: list[str], newest: str) -> str:
    def shown(ids: list[str]) -> str:
        names = ", ".join(f"{sid.split(':')[0].removeprefix('github-')} {sid.split(':')[-1]}" for sid in ids[:SHOW])
        return names + (f", +{len(ids) - SHOW} more" if len(ids) > SHOW else "")

    items = sum(1 for sid in expected if sid.startswith(("github-pr:", "github-issue:")))
    if not missing and not outdated:
        return f"{items} PRs/issues and {len(expected) - items} comment files/patches in the graph, newest update {newest}"
    parts = [f"{len(missing)} missing ({shown(missing)})"] if missing else []
    parts += [f"{len(outdated)} outdated ({shown(outdated)})"] if outdated else []
    return f"not all imported: {'; '.join(parts)} of {len(expected)}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--github-issues", required=True, help="the backup's issues directory")
    args = parser.parse_args()
    expected, newest = expected_states(Path(args.github_issues))

    from neo4j_conn import get_driver
    driver = get_driver()
    with driver.session() as session:
        imported = {row["id"]: row["hash"] for row in session.run(
            "MATCH (s:ImportState) WHERE s.source_type IN $types RETURN s.source_id AS id, s.content_hash AS hash",
            types=SOURCE_TYPES)}
    driver.close()
    missing, outdated = compare(expected, imported)
    print(summary(expected, missing, outdated, newest))
    return 1 if missing or outdated else 0


if __name__ == "__main__":
    sys.exit(main())
