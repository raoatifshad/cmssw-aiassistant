#!/usr/bin/env python3
"""Imports cms-bot's config.map (one line per IB queue and architecture) as IBQueue nodes.

The file is configuration, not history: each import replaces all IBQueue nodes with the
lines the file has now. Unchanged files are skipped by their hash.

    PYTHONPATH=ingestion python ingestion/ingest_ib_queues.py --config-map /data/sources/cms-bot/config.map
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_graph import mark_source_imported, sha256_bytes, source_needs_import  # noqa: E402
from neo4j_conn import get_driver  # noqa: E402

SOURCE_ID = "ibqueues:config.map"
_QUEUE_RE = re.compile(r"^(CMSSW_\d+_\d+)_(?:([A-Za-z][A-Za-z0-9]*)_)?X$")
_FLAGS = {"DISABLED": "disabled", "IB_ONLY": "ib_only", "NO_IB": "no_ib"}
_TEXT = {"CMSDIST_TAG": "cmsdist_tag", "RELEASE_BRANCH": "release_branch", "BUILD_OPTS": "build_opts",
         "BUILD_DAY": "build_day", "BUILD_HOUR": "build_hour", "ADDITIONAL_TESTS": "additional_tests"}


def parse_config_map(text: str) -> list[dict]:
    """One row per line that names a release queue and an architecture; other lines are skipped."""
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        spec = dict(part.split("=", 1) for part in line.split(";") if "=" in part)
        queue, arch = spec.get("RELEASE_QUEUE", "").strip(), spec.get("SCRAM_ARCH", "").strip()
        m = _QUEUE_RE.match(queue)
        if not m or not arch:
            continue
        row = {"id": f"{queue}|{arch}", "queue": queue, "series": m.group(1), "flavour": m.group(2), "arch": arch}
        for key, name in _TEXT.items():
            value = spec.get(key, "").strip().rstrip(",")
            row[name] = value or None
        for key, name in _FLAGS.items():
            row[name] = spec.get(key, "").strip() == "1"
        rows.append(row)
    return list({r["id"]: r for r in rows}.values())


def _commit_date(path: Path) -> str | None:
    out = subprocess.run(["git", "-C", str(path.parent), "log", "-1", "--format=%cd", "--date=format:%F %H:%M"],
                         text=True, capture_output=True)
    return out.stdout.strip() or None


def _replace(tx, rows: list[dict], commit: str | None) -> None:
    tx.run("MATCH (q:IBQueue) DETACH DELETE q").consume()
    tx.run("UNWIND $rows AS row CREATE (q:IBQueue) SET q = row, q.source_commit = $commit, q.imported_at = datetime()",
           rows=rows, commit=commit).consume()


def import_queues(driver, rows: list[dict], commit: str | None) -> None:
    with driver.session() as session:
        session.execute_write(_replace, rows, commit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config-map", required=True, type=Path)
    parser.add_argument("--force", action="store_true", help="import even when the file is unchanged")
    args = parser.parse_args(argv)
    data = args.config_map.read_bytes()
    rows = parse_config_map(data.decode("utf-8", "replace"))
    if not rows:
        print(f"no queue lines in {args.config_map}; nothing imported", file=sys.stderr)
        return 1
    digest = sha256_bytes(data)
    driver = get_driver()
    try:
        if not source_needs_import(driver, SOURCE_ID, digest, args.force):
            print(f"config.map unchanged, {len(rows)} queue lines")
            return 0
        import_queues(driver, rows, _commit_date(args.config_map))
        mark_source_imported(driver, SOURCE_ID, digest, "ib_queues", args.config_map)
    finally:
        driver.close()
    print(f"imported {len(rows)} queue lines from {args.config_map}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
