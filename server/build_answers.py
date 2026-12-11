"""Answers a build form (build_form.py) with fixed queries, counted as on the IB dashboard. No result is never shown as "nothing fails"."""
from __future__ import annotations

from datetime import datetime, timezone

from graph.tools import _run_query
from server.build_form import describe, describe_period

LISTED = 15
OLD_DAYS = 4
PERIOD_ROWS = 40
_RESULTS = """
OPTIONAL MATCH (ib)-[:RAN_RELVAL]->(r:RelVal)
WITH ib, count(r) AS relvals, sum(CASE WHEN r.status = 'DAS_ERROR' THEN 1 ELSE 0 END) AS das,
  sum(CASE WHEN r.status = 'FAILED' AND NOT coalesce(r.known_error, false) THEN 1 ELSE 0 END) AS failed,
  sum(CASE WHEN r.status = 'FAILED' AND coalesce(r.known_error, false) THEN 1 ELSE 0 END) AS known
OPTIONAL MATCH (ib)-[:RAN_UNITTEST]->(u:UnitTest)
RETURN ib.tag AS tag, ib.arch AS arch, ib.variant AS flavour, ib.build_status AS built, relvals, das, failed, known,
  count(u) AS units, sum(CASE WHEN u.status = 'FAILED' THEN 1 ELSE 0 END) AS units_failed"""
_HAS = {"relvals": "EXISTS { (ib)-[:RAN_RELVAL]->() }", "unit_tests": "EXISTS { (ib)-[:RAN_UNITTEST]->() }", "compilation": "ib.build_status IS NOT NULL"}
_HAS["all"] = f"({_HAS['relvals']} OR {_HAS['unit_tests']})"
_BUILT = {"passed": "no build errors", "warning": "no build errors, compiler warnings", "error": "**build errors**", None: "no status imported"}


def _newest(form: dict) -> str | None:
    """The newest tag in scope with results of this kind; a newer release series comes before a newer build."""
    rows = _run_query(
        f"MATCH (ib:IB) WHERE ($flavour IS NULL AND ib.variant IS NULL OR toLower(ib.variant) = toLower($flavour)) AND all(a IN $arch WHERE ib.arch CONTAINS a) "
        f"AND ($release IS NULL OR ib.tag STARTS WITH 'CMSSW_' + $release + '_') AND {_HAS[form['subject']]} "
        "RETURN ib.tag AS tag ORDER BY toInteger(split(ib.tag, '_')[1]) DESC, toInteger(split(ib.tag, '_')[2]) DESC, right(ib.tag, 15) DESC LIMIT 1",
        {k: form[k] for k in ("flavour", "arch", "release")})
    return rows[0]["tag"] if rows else None


def _failing_relvals(tag: str, arch: str) -> list[str]:
    rows = _run_query("MATCH (:IB {tag:$tag, arch:$arch})-[:RAN_RELVAL]->(r:RelVal) WHERE r.status = 'DAS_ERROR' OR r.status = 'FAILED' AND NOT coalesce(r.known_error, false) "
                      "RETURN r.workflow_id AS id, r.name AS name, r.status AS status, r.exitcode AS code ORDER BY status DESC, toFloat(r.workflow_id) LIMIT $n", {"tag": tag, "arch": arch, "n": LISTED})
    return [f"`{r['id']}` {(r['name'] or '')[:70]} ({'DAS error: input files not found, nothing ran' if r['status'] == 'DAS_ERROR' else 'exit code ' + str(r['code'])})" for r in rows]


def _failing_units(tag: str, arch: str) -> list[str]:
    return [f"`{r['name']}`" for r in _run_query("MATCH (:IB {tag:$tag, arch:$arch})-[:RAN_UNITTEST]->(u:UnitTest {status:'FAILED'}) RETURN u.name AS name ORDER BY name LIMIT $n",
                                                 {"tag": tag, "arch": arch, "n": LISTED})]


def _cells(row: dict, subject: str) -> list[str]:
    relvals = "no results yet" if not row["relvals"] else f"**{row['failed'] + row['das']}** of {row['relvals']:,}" + (f" ({row['das']} DAS error{'s' if row['das'] > 1 else ''})" if row["das"] else "")
    units = "no results yet" if not row["units"] else f"**{row['units_failed']}** of {row['units']:,}"
    return {"relvals": [relvals, f"{row['known']:,}"], "unit_tests": [units], "compilation": [_BUILT.get(row["built"], str(row["built"]))],
            "all": [_BUILT.get(row["built"], str(row["built"])), relvals, units]}[subject]


_HEAD = {"relvals": ["Failing RelVals", "Known errors (not counted)"], "unit_tests": ["Failing unit tests"], "compilation": ["Build"], "all": ["Build", "Failing RelVals", "Failing unit tests"]}


def _details(rows: list[dict], subject: str) -> list[str]:
    lines: list[str] = []
    for kind, count, find in (("relvals", lambda r: r["failed"] + r["das"], _failing_relvals), ("unit_tests", lambda r: r["units_failed"], _failing_units)):
        if subject not in (kind, "all"):
            continue
        failing: dict[tuple, list[str]] = {}
        for row in rows:
            if count(row):
                failing.setdefault((tuple(find(row["tag"], row["arch"])), count(row)), []).append(row["arch"])
        for (names, total), archs in failing.items():
            lines.append(f"\n**{'RelVals' if kind == 'relvals' else 'Unit tests'}** on {', '.join(f'`{a}`' for a in archs)}:")
            lines += [f"- {n}" for n in names] + ([f"- and {total - len(names):,} more"] if total > len(names) else [])
    return lines


_TESTS = {
    "relvals": ("RAN_RELVAL]->(t:RelVal)", "t.workflow_id", "t.status = 'FAILED' AND NOT coalesce(t.known_error, false)"),
    "unit_tests": ("RAN_UNITTEST]->(t:UnitTest)", "t.name", "t.status = 'FAILED'")}


def _previous(tag: str, arch: str, kind: str) -> str | None:
    """The build before this one, of the same release, flavour and architecture, with results of this kind."""
    rows = _run_query(f"MATCH (ib:IB {{arch:$arch}}) WHERE ib.tag STARTS WITH left($tag, size($tag) - 15) AND right(ib.tag, 15) < right($tag, 15) AND {_HAS[kind]} "
                      "RETURN ib.tag AS tag ORDER BY right(ib.tag, 15) DESC LIMIT 1", {"arch": arch, "tag": tag})
    return rows[0]["tag"] if rows else None


def _changes(tag: str, arch: str, kind: str) -> dict | None:
    """Tests with a result in both builds that started or stopped failing. DAS errors and known errors are no code failures."""
    before = _previous(tag, arch, kind)
    if not before:
        return None
    edge, name, failed = _TESTS[kind]
    rows = _run_query(
        f"MATCH (:IB {{tag:$tag, arch:$arch}})-[:{edge} WITH {name} AS id, {'t.name' if kind == 'relvals' else 'null'} AS title, t.status AS status, {failed} AS bad, t.exitcode AS code "
        f"MATCH (:IB {{tag:$before, arch:$arch}})-[:{edge} WHERE {name} = id WITH id, title, status, bad, code, {failed} AS was, t.status AS old "
        "WITH CASE WHEN bad AND old = 'PASSED' THEN 'new' WHEN was AND status = 'PASSED' THEN 'fixed' WHEN bad AND was THEN 'still' END AS change, id, title, code WHERE change IS NOT NULL "
        "WITH change, collect({id:id, title:title, code:code}) AS found RETURN change, size(found) AS n, found[..$limit] AS found", {"tag": tag, "arch": arch, "before": before, "limit": LISTED})
    found = {r["change"]: r for r in rows}
    return {"before": before, **{c: found.get(c, {"n": 0, "found": []}) for c in ("new", "fixed", "still")}}


def _change_lines(rows: list[dict], form: dict) -> list[str]:
    lines: list[str] = []
    for kind in ("relvals", "unit_tests") if form["subject"] == "all" else (form["subject"],):
        for row in rows:
            title = f"\n**{'RelVals' if kind == 'relvals' else 'Unit tests'}** on `{row['arch']}`"
            if not row["relvals" if kind == "relvals" else "units"]:
                lines.append(f"{title}: no results yet.")
                continue
            found = _changes(row["tag"], row["arch"], kind)
            if not found:
                lines.append(f"{title}: no earlier build with results to compare with.")
                continue
            asked = ("new", "fixed") if form["change"] == "both" else (form["change"],)
            lines.append(f"{title}, compared with `{found['before']}`: " + ", ".join(f"**{found[c]['n']:,}** {'newly failing' if c == 'new' else 'fixed'}" for c in asked)
                         + (f", {found['still']['n']:,} already failing there" if form["change"] != "fixed" and found["still"]["n"] else "") + ".")
            if form["operation"] == "list":
                for c in asked:
                    lines += [f"- {'newly failing' if c == 'new' else 'fixed'}: `{x['id']}`" + (f" {x['title'][:70]}" if x["title"] else "") + (f" (exit code {x['code']})" if c == "new" and kind == "relvals" else "")
                              for x in found[c]["found"]]
                    if found[c]["n"] > len(found[c]["found"]):
                        lines.append(f"- and {found[c]['n'] - len(found[c]['found']):,} more")
    return lines


def _other_flavours(tag: str, subject: str, arch: list[str]) -> str:
    rows = _run_query(f"MATCH (ib:IB {{parent_tag:$tag}}) WHERE ib.variant IS NOT NULL AND all(a IN $arch WHERE ib.arch CONTAINS a) {_RESULTS}", {"tag": tag, "arch": arch})
    found: dict[str, list[int]] = {}
    for r in rows:
        worst = found.setdefault(r["flavour"], [0, 0, 0])
        worst[0], worst[1], worst[2] = max(worst[0], r["failed"]), max(worst[1], r["units_failed"]), max(worst[2], int(r["built"] == "error"))
    said = []
    for flavour, (relvals, units, errors) in sorted(found.items()):
        parts = [f"{relvals:,} RelVal{'s' if relvals > 1 else ''}"] if relvals and subject in ("relvals", "all") else []
        parts += [f"{units} unit test{'s' if units > 1 else ''}"] if units and subject in ("unit_tests", "all") else []
        parts += ["build errors"] if errors and subject in ("compilation", "all") else []
        if parts:
            said.append(f"{flavour} ({', '.join(parts)})")
    return f"\nOther flavours of this build with failures, DAS errors left out: {'; '.join(said)}." if said else ""


def _age_note(form: dict, tag: str) -> list[str]:
    """A flavour or architecture that isn't built any more has an old newest build."""
    days = (datetime.now(timezone.utc).date() - datetime.strptime(tag[-15:-5], "%Y-%m-%d").date()).days
    return [f"**This is the newest one with results, and it is {days} days old.**", ""] if not form["tag"] and days >= OLD_DAYS else []


def _stamp(iso: str) -> str:
    """A period bound as the timestamp at the end of an IB tag (CERN time)."""
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d-%H%M")


def _period_release(form: dict) -> str | None:
    """The release series asked about, or the newest one with builds in scope in the period."""
    if form["release"]:
        return form["release"]
    rows = _run_query(
        f"MATCH (ib:IB) WHERE ($flavour IS NULL AND ib.variant IS NULL OR toLower(ib.variant) = toLower($flavour)) AND all(a IN $arch WHERE ib.arch CONTAINS a) "
        f"AND right(ib.tag, 15) >= $start AND right(ib.tag, 15) < $end AND {_HAS[form['subject']]} "
        "RETURN split(ib.tag, '_')[1] + '_' + split(ib.tag, '_')[2] AS release ORDER BY toInteger(split(ib.tag, '_')[1]) DESC, toInteger(split(ib.tag, '_')[2]) DESC LIMIT 1",
        {"flavour": form["flavour"], "arch": form["arch"], "start": _stamp(form["period"]["start"]), "end": _stamp(form["period"]["end"])})
    return rows[0]["release"] if rows else None


_WITH = {"compilation": "with build errors", "unit_tests": "with failing unit tests",
         "relvals": "with failing RelVals (DAS errors counted, as on the IB dashboard)", "all": "with failures (DAS errors counted, as on the IB dashboard)"}


def _period_answer(form: dict) -> tuple[str, str] | None:
    """Every build in scope in the period, one row per build and architecture; None when the data doesn't reach back to its start."""
    start, end = _stamp(form["period"]["start"]), _stamp(form["period"]["end"])
    oldest = _run_query(f"MATCH (ib:IB) WHERE {_HAS[form['subject']]} RETURN min(right(ib.tag, 15)) AS oldest", {})
    if not oldest or not oldest[0]["oldest"] or oldest[0]["oldest"] > start:
        print(f"build form period: not answered, the results start {oldest[0]['oldest'] if oldest else None}, asked from {start}")
        return None
    release = _period_release(form)
    if not release:
        print(f"build form period: no {form['flavour'] or 'primary'} builds with {form['subject']} results from {start} to {end}")
        return None
    rows = _run_query(
        f"MATCH (ib:IB) WHERE ($flavour IS NULL AND ib.variant IS NULL OR toLower(ib.variant) = toLower($flavour)) AND all(a IN $arch WHERE ib.arch CONTAINS a) "
        f"AND ib.tag STARTS WITH 'CMSSW_' + $release + '_' AND right(ib.tag, 15) >= $start AND right(ib.tag, 15) < $end AND {_HAS[form['subject']]} {_RESULTS}",
        {"flavour": form["flavour"], "arch": form["arch"], "release": release, "start": start, "end": end})
    if not rows:
        print(f"build form period: no builds of CMSSW_{release} in scope from {start} to {end}")
        return None   # no data is never said as "nothing fails"
    rows.sort(key=lambda r: (r["tag"][-15:], r["arch"]), reverse=True)
    print(f"build form period: flavour={form['flavour']} release={release} arch={form['arch']} subject={form['subject']} from {start} to {end}: {len(rows)} builds")
    subject = form["subject"]
    bad = [r for r in rows if r["built"] == "error" and subject in ("compilation", "all")
           or (r["failed"] + r["das"]) and subject in ("relvals", "all") or r["units_failed"] and subject in ("unit_tests", "all")]
    builds, bad_builds = len({r["tag"] for r in rows}), len({r["tag"] for r in bad})
    lines = [f"_Understood as: {describe_period(form, release)}_", "",
             f"**{builds} build{'s' if builds != 1 else ''}** in this period, **{bad_builds}** {_WITH[subject]}."]
    shown = bad if len(rows) > PERIOD_ROWS else rows
    if shown:
        lines += ["", f"| Build | Architecture | {' | '.join(_HEAD[subject])} |", "| --- | --- |" + " --- |" * len(_HEAD[subject])]
        lines += [f"| `{r['tag']}` | `{r['arch']}` | {' | '.join(_cells(r, subject))} |" for r in shown[:PERIOD_ROWS]]
        if len(shown) > PERIOD_ROWS:
            lines.append(f"\nThe newest {PERIOD_ROWS} of {len(shown)} rows with failures; ask for a shorter period or one architecture for the rest.")
        elif shown is bad:
            lines.append("\nOnly the builds with failures are listed.")
    return "\n".join(lines), None


def answer(form: dict) -> tuple[str, str | None] | None:
    """(text, the build it is about, None for a period); None when the build or architecture isn't known."""
    if form.get("period"):
        return _period_answer(form)
    tag = form["tag"] or _newest(form)
    if not tag:
        return None
    rows = _run_query(f"MATCH (ib:IB {{tag:$tag}}) WHERE all(a IN $arch WHERE ib.arch CONTAINS a) {_RESULTS}", {"tag": tag, "arch": form["arch"]})
    if not rows:
        return None   # an unknown build or architecture is explained there
    rows.sort(key=lambda r: r["arch"])
    subject = form["subject"]
    if subject == "compilation" and any(r["built"] == "error" for r in rows):
        return None   # the errors themselves are shown there
    if form["change"]:
        return "\n".join([f"_Understood as: {describe(form, tag)}_", *_age_note(form, tag)[:1], *_change_lines(rows, form), "\n_Only tests with a result in both builds; DAS errors and known errors are left out._"]), tag
    table = [f"| Architecture | {' | '.join(_HEAD[subject])} |", "| --- |" + " --- |" * len(_HEAD[subject])] + [f"| `{r['arch']}` | {' | '.join(_cells(r, subject))} |" for r in rows]
    lines = [f"_Understood as: {describe(form, tag)}_", "", *_age_note(form, tag), f"`{tag}`:", "", *table, *(_details(rows, subject) if form["operation"] == "list" else [])]
    if not form["flavour"]:
        lines.append(_other_flavours(tag, subject, form["arch"]))
    return "\n".join(lines).strip(), tag
