"""What could the chatbot know but doesn't? Two lists, so a new fact can't stay invisible:

  1. fields of the IB dashboard's files (data/CMSSW_<queue>.json) that carry data but nobody imports
  2. properties in the database that the AI's map (GRAPH_SCHEMA) doesn't explain

  NEO4J_URI=bolt://localhost:7688 venv/bin/python scripts/check_schema_coverage.py --cmsrepo cmsrepo
Exit 1 when either list is not empty. Then import the field, or explain the property in GRAPH_SCHEMA,
or add it to a skip list below with the reason.
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "graph"))
sys.path.insert(0, str(ROOT / "ingestion"))
from neo4j_conn import get_driver  # noqa: E402
from build_graph import IB_ARCH_STATUS_FIELDS, IB_SUMMARY_STATUS_FIELDS  # noqa: E402

# dashboard fields read elsewhere, or that only identify the entry
SOURCE_HANDLED = {"release_name", "release_queue", "base_branch", "isIB", "compared_tags", "ib_date", "prod_arch", "tests_archs",
                  "builds", "addons", "relvals", "utests", "merged_prs", "cmsdistTags", "cmsdist_merged_prs", "gpu_data", "other_data",
                  *IB_SUMMARY_STATUS_FIELDS, *IB_ARCH_STATUS_FIELDS}
SOURCE_SKIPPED = {
    "static_checks": "the old form of static_checks_v2 (status + architecture), which is imported",
    "cmsdist_compared_tags": "the cmsdist tag range behind cmsdist_merged_prs",
    "next_ib": "a flag of the dashboard's own layout",
    "inProgress": "always false in the source",
    "comp_baseline_state": "always 'errors' while comp_baseline is always not-found",
}
EMPTY = (None, "", [], {}, "not-found", False)

# internal bookkeeping, never asked about
DB_SKIPPED_LABELS = {"ImportState", "ChatSession", "ChatTurn", "ChatPlanDecision", "ChatPendingPlan", "RouterShadowLog",
                     "UserFeedback", "Commit", "PRComment", "Build", "Service", "Host", "EventOccurrence"}
DB_SKIPPED_PROPS = {"source_id", "content_hash", "raw_content_hash", "raw_source_id", "build_status_source_id", "cache_source_id",
                    "cache_branch", "cache_user_ref", "fetched_via", "pr_key", "key", "ib_key", "github_url",
                    "names_text", "context_keys_text"}   # the last two: copies for the full-text index, searched by tools


def documented(schema: str) -> dict:
    """{label: {property, ...}} from GRAPH_SCHEMA's (:Label {a, b, ...}) lines."""
    out: dict = {}
    for label, props in re.findall(r"\(:(\w+)\s*\{([^}]*)\}", schema, re.S):
        out.setdefault(label, set()).update(p.strip() for p in props.replace("\n", " ").split(",") if p.strip())
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cmsrepo", required=True)
    args = parser.parse_args()

    with_data: dict = {}
    for path in sorted((Path(args.cmsrepo) / "data").glob("CMSSW_*.json")):
        for entry in json.loads(path.read_text()).get("comparisons", []):
            for field, value in entry.items():
                if value not in EMPTY:
                    with_data[field] = with_data.get(field, 0) + 1
    unimported = sorted(f for f in with_data if f not in SOURCE_HANDLED and f not in SOURCE_SKIPPED)

    from graph.tools import GRAPH_SCHEMA
    docs = documented(GRAPH_SCHEMA)
    unexplained = []
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = session.run("CALL db.schema.nodeTypeProperties() YIELD nodeLabels, propertyName "
                               "WHERE propertyName IS NOT NULL RETURN nodeLabels, propertyName").data()
    finally:
        driver.close()
    for row in rows:
        for label in row["nodeLabels"]:
            prop = row["propertyName"]
            if label in DB_SKIPPED_LABELS or prop in DB_SKIPPED_PROPS:
                continue
            if label not in docs:
                unexplained.append(f"{label} (whole label)")
            elif prop not in docs[label] and not (prop.endswith("_arch") and prop[:-5] in docs[label]):
                unexplained.append(f"{label}.{prop}")   # <name>_arch: explained with <name> (IBSummary)
    unexplained = sorted(set(unexplained))

    print(f"1. Dashboard fields with data that are not imported: {len(unimported)}")
    for field in unimported:
        print(f"   {field} ({with_data[field]} entries)")
    print(f"2. Database properties the AI's map does not explain: {len(unexplained)}")
    for item in unexplained:
        print(f"   {item}")
    return 1 if unimported or unexplained else 0


if __name__ == "__main__":
    sys.exit(main())
