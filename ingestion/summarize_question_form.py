"""Silent mode of the question form: what it would have answered next to what the chat answered.

    python ingestion/summarize_question_form.py [--days 14] [--all]
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "graph"))
from neo4j_conn import get_driver  # noqa: E402


def items(text: str) -> list[str]:
    """PR, issue, workflow and build names in an answer, without its notes."""
    return re.findall(r"#\d{2,6}|`\d+\.\d+`|CMSSW_\w+_\d{4}-\d\d-\d\d-\d{4}", re.sub(r"(?m)^_.*_$", "", text or ""))


def agrees(row: dict) -> bool:
    new, current = items(row["answer"]), set(items(row["current_answer"]))
    return not new or new[0] in current


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=14)
    parser.add_argument("--all", action="store_true", help="also the ones that agree")
    args = parser.parse_args()
    driver = get_driver()
    try:
        with driver.session() as session:
            rows = [dict(r["log"]) for r in session.run(
                "MATCH (log:QuestionFormLog) WHERE log.created_at >= datetime() - duration({days:$days}) RETURN log{.*} AS log ORDER BY log.created_at", days=args.days)]
    finally:
        driver.close()
    answered = [r for r in rows if r["answer"]]
    differ = [r for r in answered if not agrees(r)]
    print(f"{len(rows)} questions read by the form in {args.days} days: {len(answered)} it would have answered, {len(differ)} of them differently")
    for kind in sorted({r["kind"] for r in rows}):
        print(f"  {kind}: {sum(r['kind'] == kind for r in rows)}")
    for r in answered if args.all else differ:
        print(f"\n> {r['question']}\n  form:    {' '.join(r['answer'].split())[:300]}\n  current: [{r['current_route']}] {' '.join(r['current_answer'].split())[:300]}")


if __name__ == "__main__":
    main()
