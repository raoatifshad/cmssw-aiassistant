"""Does the chatbot say what the IB dashboard says? Compares, for every IB architecture in the
dashboard's own files (cms-sw.github.io data/CMSSW_<queue>.json), the dashboard's numbers with the
ones we compute from our data with the dashboard's rules:

  RelVal failed = FAILED, not known  + DAS_ERROR      (dashboard: relvals[].details.num_failed)
  Unit failed   = failing tests (sum of errors)        (dashboard: utests[].details.num_fails)
  Build         = IB.build_status                      (dashboard: builds[].passed)
and the facts we import (production architecture, full/patch, still running).
The dashboard files are only the check here, never the source of our numbers.

  PYTHONPATH=ingestion NEO4J_URI=bolt://localhost:7688 venv/bin/python scripts/check_ib_parity.py --cmsrepo cmsrepo [--days 3]
Exit 1 when something differs. A difference is a bug on our side or a change on theirs: look at it.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "graph"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ingestion"))
from neo4j_conn import get_driver  # noqa: E402
from build_graph import IB_TAG_PATTERN, build_kind  # noqa: E402

OURS = """
MATCH (ib:IB {ib_key:$key})
OPTIONAL MATCH (ib)-[:RAN_RELVAL]->(r:RelVal)
WITH ib, count(r) AS workflows,
     sum(CASE WHEN (r.status = 'FAILED' AND NOT coalesce(r.known_error, false)) OR r.status = 'DAS_ERROR' THEN 1 ELSE 0 END) AS relval_failed
OPTIONAL MATCH (ib)-[:RAN_UNITTEST]->(u:UnitTest)
RETURN workflows, relval_failed, count(u) AS packages,
       sum(CASE WHEN u.status = 'FAILED' THEN coalesce(u.errors, 1) ELSE 0 END) AS unit_failed,
       ib.build_status AS build, ib.is_prod_arch AS prod, ib.build_kind AS kind, ib.relvals_done AS done
"""


def _int(value):
    return int(value) if str(value).lstrip("-").isdigit() else None


def page_rows(cmsrepo: Path, since: str):
    """(tag, arch, what the dashboard shows) for every IB architecture since `since`."""
    for path in sorted((cmsrepo / "data").glob("CMSSW_*.json")):
        for entry in json.loads(path.read_text()).get("comparisons", []):
            tag = entry.get("release_name") or ""
            if not entry.get("isIB") or not IB_TAG_PATTERN.fullmatch(tag) or tag[-15:] < since:
                continue
            per_arch: dict = {}
            for item in entry.get("relvals") or []:
                per_arch.setdefault(item.get("arch"), {})["relval_failed"] = _int((item.get("details") or {}).get("num_failed"))
                per_arch[item.get("arch")]["done"] = item.get("done")
            for item in entry.get("utests") or []:
                per_arch.setdefault(item.get("arch"), {})["unit_failed"] = _int((item.get("details") or {}).get("num_fails"))
            for item in entry.get("builds") or []:
                per_arch.setdefault(item.get("arch"), {})["build"] = item.get("passed")
            prod = entry.get("prod_arch")
            for arch, page in per_arch.items():
                if not arch:
                    continue
                page["prod"] = (arch == prod) if prod else None
                page["kind"] = build_kind(tag, arch, (entry.get("cmsdistTags") or {}).get(arch))[0]
                yield tag, arch, page


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cmsrepo", required=True)
    parser.add_argument("--days", type=int, default=3, help="IBs of the last N days (default 3)")
    args = parser.parse_args()
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%d-0000")
    checked, differences, missing = 0, [], []
    driver = get_driver()
    try:
        with driver.session() as session:
            for tag, arch, page in page_rows(Path(args.cmsrepo), since):
                ours = session.run(OURS, key=f"{tag}:{arch}").single()
                if ours is None:
                    missing.append(f"{tag} {arch}")
                    continue
                checked += 1
                for field, label in (("relval_failed", "RelVal failed"), ("unit_failed", "Unit failed"), ("build", "Build"),
                                     ("prod", "production arch"), ("kind", "full/patch"), ("done", "RelVals finished")):
                    want, have = page.get(field), ours[field]
                    if want is None or (field in ("relval_failed",) and not ours["workflows"]) or (field == "unit_failed" and not ours["packages"]):
                        continue   # the dashboard has no value, or our results are not imported yet (not a difference)
                    if want != have:
                        differences.append(f"{tag} {arch}: {label} dashboard {want} / ours {have}"
                                           + (" (RelVals still running)" if page.get("done") is False else ""))
    finally:
        driver.close()
    print(f"IB architectures checked: {checked} (since {since}); not imported: {len(missing)}")
    for line in missing[:10]:
        print(f"  not imported: {line}")
    print(f"Differences: {len(differences)}")
    for line in differences:
        print(f"  {line}")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
