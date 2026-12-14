"""Import the IB QA logs (results/qa/<arch>/<IB tag>/_/qaLogs.json.gz, sent from cmssdt9-02) into Neo4j.

  (:IB)-[:HAS_QA_RUN]->(:QARun {ib_key, ib_tag, arch, files, truncated, findings})
  (:QARun)-[:HAS_QA_FINDING]->(:QAFinding {check, part, file, name, items, signature})

QARun lists which QA files were there, so "no finding" is only said when the logs were read.
Same incremental model as the test logs: ImportState "qalogs:<path>", skipped when unchanged;
an IB not imported yet is never created (linked later, like TestLogRun).

    PYTHONPATH=ingestion NEO4J_URI=bolt://localhost:7688 venv/bin/python \\
        ingestion/ingest_qa_logs.py --results /path/to/results
"""
import argparse
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_graph import file_hash, ib_key, mark_source_imported, source_needs_import  # noqa: E402
import qa_logs  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent.parent / "graph"))
from neo4j_conn import get_driver, setup_schema  # noqa: E402

FILE_NAME = "qaLogs.json.gz"


def run_record(data: dict, source_id: str) -> tuple[dict, list[dict]]:
    source = data["source"]
    key = ib_key(source["tag"], source["arch"])
    found, files, cut = [], [], []
    for entry in data.get("files") or []:
        name, text = entry.get("name"), entry.get("text")
        if not isinstance(name, str) or not isinstance(text, str):
            continue
        files.append(name)
        if entry.get("truncated"):
            cut.append(name)
        found += qa_logs.findings(name, text)
    run = dict(key=key, ib_key=key, ib_tag=source["tag"], arch=source["arch"], files=sorted(files), truncated=sorted(cut),
               findings=len(found), scanned_at=str(source.get("scanned_at") or ""), path=str(source.get("path") or ""),
               source_id=source_id)
    rows = [dict(f, key=f"{key}:{n}", ib_tag=source["tag"], arch=source["arch"]) for n, f in enumerate(found)]
    return run, rows


def import_file(driver, path: Path, root: Path, force: bool = False) -> int | None:
    source_id = f"qalogs:{path.relative_to(root)}"
    digest = file_hash(path)
    if not source_needs_import(driver, source_id, digest, force):
        return None
    with gzip.open(path) as fh:
        run, rows = run_record(json.load(fh), source_id)
    with driver.session() as session:
        session.run("MATCH (r:QARun {key:$k}) OPTIONAL MATCH (r)-[:HAS_QA_FINDING]->(f:QAFinding) DETACH DELETE f, r", k=run["key"])
        session.run(
            "CREATE (r:QARun) SET r = $run WITH r OPTIONAL MATCH (ib:IB {ib_key:$run.ib_key}) "
            "FOREACH (_ IN CASE WHEN ib IS NULL THEN [] ELSE [1] END | MERGE (ib)-[:HAS_QA_RUN]->(r)) "
            "WITH r UNWIND $rows AS row CREATE (r)-[:HAS_QA_FINDING]->(f:QAFinding) SET f = row",
            run=run, rows=rows)
    mark_source_imported(driver, source_id, digest, "qalogs", path)
    return len(rows)


def link_runs_to_ibs(driver) -> int:
    with driver.session() as session:
        return session.run("MATCH (r:QARun) WHERE NOT ()-[:HAS_QA_RUN]->(r) MATCH (ib:IB {ib_key:r.ib_key}) "
                           "MERGE (ib)-[:HAS_QA_RUN]->(r) RETURN count(r) AS n").single()["n"]


def ingest_qa_logs(driver, root: Path, force: bool = False) -> int:
    files = sorted((root / "qa").rglob(FILE_NAME)) if (root / "qa").is_dir() else []
    imported = skipped = found = failed = 0
    for path in files:
        try:
            result = import_file(driver, path, root, force)
        except Exception as exc:   # one unreadable file must not stop the others (it is tried again next run)
            failed += 1
            print(f"  WARNING: QA logs {path.relative_to(root)}: {type(exc).__name__}: {exc}")
            continue
        if result is None:
            skipped += 1
        else:
            imported += 1
            found += result
    linked = link_runs_to_ibs(driver)
    print(f"  QA logs: {imported} imported ({found} findings), {skipped} unchanged, {failed} failed, {linked} linked to their IB")
    return imported


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--results", required=True, help="the results/ folder (on the VM: /data/results)")
    parser.add_argument("--force", action="store_true", help="reimport unchanged results files")
    args = parser.parse_args()
    driver = get_driver()
    setup_schema(driver)
    ingest_qa_logs(driver, Path(args.results), args.force)
    driver.close()


if __name__ == "__main__":
    main()
