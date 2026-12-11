"""How well questions are read into forms: every case in question_form_cases.json, with the real AI model.

    CERN_API_BASE=... CERN_API_KEY=... python scripts/check_question_form.py [--runs 3]

A wrongly understood question becomes a new case there ("form": null = left to the current chatbot). Exit code 1 below 95 % or with a wrong form above 2 %.
"""
import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from server import build_form, question_form as qf  # noqa: E402
from server.llm_client import REVIEW_MODEL, get_client  # noqa: E402


def same(want: dict, got: dict) -> bool:
    def plain(value):
        return " ".join(value.lower().split()) if isinstance(value, str) else value
    return all(plain(want[k]) == plain(got.get(k)) for k in want)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "question_form_cases.json").read_text())
    client, failed = get_client(), False

    def question(case):
        reading = qf.read(client, REVIEW_MODEL, case["question"])
        return case["question"], reading, reading.kind not in ("form", "ask") if case["form"] is None else reading.kind == "form" and same({**qf.DEFAULTS, **case["form"]}, reading.form)

    def follow_up(case):
        before = {"form": {**qf.DEFAULTS, **case["before"]}, "items": [tuple(i) for i in case["items"]]}
        reading, want = qf.read_continued(client, REVIEW_MODEL, case["message"], before), case["expected"]
        ok = reading.kind not in ("form", "question", "ask") if want is None else want in reading.question if isinstance(want, str) else reading.kind == "form" and same({**before["form"], **want}, reading.form)
        return case["message"], reading, ok

    def build(case):
        reading = build_form.read(case["question"])
        return case["question"], reading, reading.kind != "form" if case["form"] is None else reading.kind == "form" and same({**build_form.DEFAULTS, **case["form"]}, reading.form)

    for _ in range(args.runs):
        for name, check in (("questions", question), ("follow_ups", follow_up), ("builds", build)):
            started = time.monotonic()
            with ThreadPoolExecutor(3) as pool:
                results = list(pool.map(check, cases[name]))
            right, wrong = sum(ok for *_, ok in results), sum(not ok and r.kind in ("form", "question") for _, r, ok in results)
            print(f"{name}: {right}/{len(results)} right, {wrong} wrongly understood, the rest left to the current chatbot ({time.monotonic() - started:.0f} s)")
            for text, reading, ok in results:
                if not ok:
                    print(f"   {text}\n      {reading.kind} {reading.reason} {reading.question} { {k: v for k, v in (reading.form or {}).items() if v != qf.DEFAULTS.get(k)} }")
            failed |= right < 0.95 * len(results) or wrong > max(1, 0.02 * len(results))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
