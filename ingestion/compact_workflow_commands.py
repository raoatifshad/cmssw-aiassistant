"""Delete repeated WorkflowCommand rows. Dry run unless --apply.

A row goes only when the builds before and after it have the same fingerprint, so every change stays visible.
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "graph"))
from neo4j_conn import get_driver  # noqa: E402

WORKFLOWS = 100   # read together
DELETES = 5000    # per transaction
_TAG_RE = re.compile(r"^(.+)_X_(\d{4}-\d{2}-\d{2}-\d{4})$")


def repeated(rows: list[dict]) -> list[str]:
    """Keys of the rows between two builds with the same fingerprint."""
    tracks: dict[tuple, list[tuple]] = {}
    for row in rows:
        tag = _TAG_RE.match(row["tag"] or "")
        if tag and row["command_hash"] and row["key"]:
            tracks.setdefault((tag.group(1), row["arch"], row["workflow_step"]), []).append((tag.group(2), row["command_hash"], row["key"]))
    keys = []
    for track in tracks.values():
        track.sort()
        keys += [row[2] for before, row, after in zip(track, track[1:], track[2:]) if before[1] == row[1] == after[1]]
    return keys


def compact(driver, apply: bool) -> tuple[int, int]:
    """(rows read, rows repeated); deletes the repeated ones with apply."""
    total = found = 0
    with driver.session() as session:
        workflows = sorted(r["w"] for r in session.run("MATCH (c:WorkflowCommand) WHERE c.workflow_id IS NOT NULL RETURN DISTINCT c.workflow_id AS w"))
        for start in range(0, len(workflows), WORKFLOWS):
            rows = session.run("MATCH (c:WorkflowCommand) WHERE c.workflow_id IN $ids RETURN c.key AS key, c.tag AS tag, c.arch AS arch, "
                               "c.workflow_step AS workflow_step, c.command_hash AS command_hash", ids=workflows[start:start + WORKFLOWS]).data()
            keys = repeated(rows)
            total, found = total + len(rows), found + len(keys)
            for at in range(0, len(keys) if apply else 0, DELETES):
                session.run("UNWIND $keys AS key MATCH (c:WorkflowCommand {key:key}) DETACH DELETE c", keys=keys[at:at + DELETES]).consume()
    return total, found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="really delete; without it, only count")
    args = parser.parse_args()
    driver = get_driver()
    try:
        total, found = compact(driver, args.apply)
    finally:
        driver.close()
    print(f"{found:,} repeated workflow commands {'deleted' if args.apply else 'would be deleted (dry run)'}, {total - found:,} kept")


if __name__ == "__main__":
    main()
