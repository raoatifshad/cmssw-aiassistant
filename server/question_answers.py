"""Answers a checked form (question_form.py) with fixed queries. None means the current chatbot should answer."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from graph.tools import _run_query, issue_fix_links
from server.question_form import describe

SHOWN = 10
_LABEL = {"pr": "PR", "issue": "Issue"}
_TEXT_ONLY = "These are text matches only; they do not prove a cause or a fix."


def period_range(period: str, today: date) -> tuple[str, str]:
    """First day and the day after the last one, in UTC."""
    monday, first = today - timedelta(days=today.weekday()), today.replace(day=1)
    if period == "today":
        begin, end = today, today + timedelta(days=1)
    elif period == "yesterday":
        begin, end = today - timedelta(days=1), today
    elif period == "this week":
        begin, end = monday, today + timedelta(days=1)
    elif period == "last week":
        begin, end = monday - timedelta(days=7), monday
    elif period == "this month":
        begin, end = first, today + timedelta(days=1)
    elif period == "last month":
        begin, end = (first - timedelta(days=1)).replace(day=1), first
    elif period == "this year":
        begin, end = date(today.year, 1, 1), today + timedelta(days=1)
    elif period == "last year":
        begin, end = date(today.year - 1, 1, 1), date(today.year, 1, 1)
    elif period.startswith("last "):
        begin, end = today - timedelta(days=int(period.split()[1])), today + timedelta(days=1)
    elif "-" in period:
        begin = date.fromisoformat(f"{period}-01")
        end = (begin + timedelta(days=32)).replace(day=1)
    else:
        begin, end = date(int(period), 1, 1), date(int(period) + 1, 1, 1)
    return begin.isoformat(), end.isoformat()


def _date_field(kind: str, state: str | None) -> str | None:
    """The date a period is about; None when it isn't imported."""
    if kind == "pr":
        return {"merged": "merged_at", "closed": None}.get(state, "github_created_at")
    return "closed_at" if state == "closed" else "created_at"


def _where(kind: str, form: dict, today: date, all_words: bool) -> tuple[str, dict] | None:
    parts, params = ["x.repo = 'cmssw'"], {}
    state = "x.github_state" if kind == "pr" else "x.state"
    if form["state"] == "merged":
        parts.append("x.merged_at IS NOT NULL")
    elif form["state"]:
        parts.append(f"{state} = $state")
        params["state"] = form["state"]
    if form.get("among"):
        parts.append("x.number IN $among")
        params["among"] = form["among"]
    if form["author"]:
        parts.append("EXISTS { (x)-[:AUTHORED_BY]->(a:Author) WHERE toLower(a.name) = $author }")
        params["author"] = form["author"].lower()
    if form["label"]:
        parts.append("any(l IN split(replace(replace(toLower(x.labels), '[', ''), ']', ''), ', ') WHERE l STARTS WITH $label)")
        params["label"] = '"' + form["label"].lower()
    if form["topic"]:
        topic = form["topic"].lower()
        if re.fullmatch(r"[\d.]+", topic):   # 1.0 is not in 11.0 or 1.01
            parts.append("(x.title =~ $topic_re OR x.body =~ $topic_re)")
            params["topic_re"] = rf"(?s).*(?<![\d.]){re.escape(topic)}(?!\d|\.\d).*"
        else:
            words = topic.split() if all_words else [topic]
            parts.append("all(w IN $words WHERE toLower(x.title) CONTAINS w OR toLower(x.body) CONTAINS w)")
            params["words"] = words
            if any(len(w) <= 5 for w in words):   # a short one only at the start of a word: "asan" is also inside names
                parts.append("all(w IN $starts WHERE x.title =~ w OR x.body =~ w)")
                params["starts"] = [rf"(?is).*(?<![a-z0-9]){re.escape(w)}.*" for w in words if len(w) <= 5]
    if form["period"]:
        field = _date_field(kind, form["state"])
        if not field:
            return None
        parts.append(f"x.{field} >= $begin AND x.{field} < $end")
        params["begin"], params["end"] = period_range(form["period"], today)
    return " AND ".join(parts), params


def _find(kind: str, form: dict, today: date) -> dict | None:
    """{"total", "rows", "all_words"}; a topic of several words is searched as a phrase first."""
    several_words = bool(form["topic"]) and len(form["topic"].split()) > 1
    for all_words in (False, True) if several_words else (False,):
        where = _where(kind, form, today, all_words)
        if not where:
            return None
        total = _run_query(f"MATCH (x:{_LABEL[kind]}) WHERE {where[0]} RETURN count(x) AS n", where[1])[0]["n"]
        if total or not several_words:
            break
    if form["operation"] == "count" or not total:
        return {"total": total, "rows": [], "all_words": all_words}
    # numbers rise with the creation time; the newest PRs have no creation date
    by = "x.merged_at" if form["state"] == "merged" else "x.number"
    direction = "ASC" if form["order"] == "oldest" else "DESC"
    in_title = "" if "topic_re" in where[1] else "CASE WHEN all(w IN $words WHERE toLower(x.title) CONTAINS w) THEN 0 ELSE 1 END, "
    open_first = f"CASE WHEN {'x.github_state' if kind == 'pr' else 'x.state'} = 'open' THEN 0 ELSE 1 END, {in_title}" if form["topic"] and not form["limit"] and form["order"] == "newest" else ""
    rows = _run_query(
        f"MATCH (x:{_LABEL[kind]}) WHERE {where[0]} WITH x ORDER BY {open_first}{by} {direction} LIMIT $limit "
        "WITH collect(x) AS items UNWIND range(0, size(items) - 1) AS place WITH place, items[place] AS x "
        "RETURN x.number AS number, x.title AS title, x.merged_at AS merged, coalesce(x.github_state, x.state) AS state, "
        "coalesce(x.github_created_at, x.created_at) AS created, x.closed_at AS closed, head([(x)-[:AUTHORED_BY]->(a:Author) | a.name]) AS author ORDER BY place",
        {**where[1], "limit": form["limit"] or SHOWN})
    return {"total": total, "rows": rows, "all_words": all_words}


def _line(kind: str, row: dict) -> str:
    if kind == "pr":
        state = f"merged {row['merged'][:10]}" if row["merged"] else "open" if row["state"] == "open" else "closed, not merged"
    else:
        state = f"closed {row['closed'][:10]}" if row["closed"] else row["state"]
    opened = f", opened {row['created'][:10]}" if row["created"] else ""
    return f"**{_LABEL[kind]} #{row['number']}** - {row['title']} ({state}{opened}, by `{row['author'] or 'unknown'}`)"


def _beyond_the_data(form: dict, today: date) -> str | None:
    """A period that starts after the imported GitHub data ends has no answer, not zero items. Merged PRs also come from the IB pages."""
    if not form["period"] or form["state"] == "merged":
        return None
    reach = _run_query("MATCH (x) WHERE (x:Issue OR x:PR) AND x.repo = 'cmssw' RETURN max(coalesce(x.updated_at, x.github_updated_at)) AS t", {})[0]["t"]
    if reach and period_range(form["period"], today)[0] > reach[:10]:
        return f"I can't tell: the imported GitHub data ends on {reach[:10]}, before that period ({form['period']})."
    return None


def _undated_note(form: dict, today: date) -> str:
    """PRs known from the IB pages only have no creation date."""
    if not form["period"] or form["entity"] == "issue" or _date_field("pr", form["state"]) != "github_created_at":
        return ""
    begin, _ = period_range(form["period"], today)
    n = _run_query("MATCH (d:PR {repo:'cmssw'}) WHERE d.github_created_at >= $begin WITH min(d.number) AS low "
                   "MATCH (x:PR {repo:'cmssw'}) WHERE x.github_created_at IS NULL AND (low IS NULL OR x.number > low) RETURN count(x) AS n", {"begin": begin})[0]["n"]
    return f"{n} recent PRs have no creation date in the imported data and are not included." if n else ""


def _count(form: dict, kinds: list[str], found: dict[str, dict]) -> str:
    said = [f"**{found[k]['total']:,}** {form['state'] or ''} {'PR' if k == 'pr' else 'issue'}{'' if found[k]['total'] == 1 else 's'}".replace("  ", " ") for k in kinds]
    return " and ".join(said) + (f" about \"{form['topic']}\"" if form["topic"] else "") + (f" by `{form['author']}`" if form["author"] else "") + (f" with the label `{form['label']}`" if form["label"] else "") + (
        f" ({form['period']}, UTC)" if form["period"] else "") + " in the imported cmssw data."


def _listing(form: dict, kinds: list[str], found: dict[str, dict], today: date) -> str:
    lines: list[str] = []
    if form["limit"] == 1:
        lines = [_line(k, found[k]["rows"][0]) for k in kinds if found[k]["rows"]]
        if form["entity"] == "pr" and form["order"] == "newest" and not any(form[f] for f in ("state", "topic", "author", "label", "period")):
            merged = _find("pr", {**form, "state": "merged"}, today)
            if merged["rows"] and merged["rows"][0]["number"] != found["pr"]["rows"][0]["number"]:
                lines.append(f"Most recently merged: {_line('pr', merged['rows'][0])}")
        return "\n\n".join(lines)
    for kind in sorted(kinds, key=lambda k: k != "issue"):
        total, rows = found[kind]["total"], found[kind]["rows"]
        if not total:
            lines.append(f"**{_LABEL[kind]}s:** none")
            continue
        lines.append(f"**{_LABEL[kind]}s** ({total:,} in cmssw{f', {len(rows)} shown' if total > len(rows) else ''}):")
        lines += [f"- {_line(kind, r)}" for r in rows] + [""]
    return "\n".join(lines).strip()


def _none_found(form: dict) -> str | None:
    if form["author"] and not _run_query("MATCH (a:Author) WHERE toLower(a.name) = $n RETURN count(a) AS n", {"n": form["author"].lower()})[0]["n"]:
        return f"No PR or issue by `{form['author']}` is in the imported data. Please check the GitHub name."
    return f"None found: {describe(form)}."


def _show(form: dict, question: str, pr_card: Callable, issue_card: Callable) -> str | None:
    """One sentence with the state, the author and the dates, then the card."""
    rows = _run_query("MATCH (x) WHERE (x:Issue OR x:PR) AND x.repo = 'cmssw' AND x.number = $n "
                      "RETURN x:Issue AS is_issue, x.title AS title, x.merged_at AS merged, coalesce(x.github_state, x.state) AS state, "
                      "coalesce(x.github_created_at, x.created_at) AS created, x.closed_at AS closed, head([(x)-[:AUTHORED_BY]->(a:Author) | a.name]) AS author", {"n": form["number"]})
    if len(rows) != 1:
        return None
    row, kind = {**rows[0], "number": form["number"]}, "issue" if rows[0]["is_issue"] else "pr"
    card = issue_card(form["number"]) if kind == "issue" else (pr_card(f"PR {form['number']}") or (None,))[0]
    if not card:
        return None
    other = {"pr": "issue", "issue": "PR"}[kind] if form["entity"] not in (kind, "both") else ""
    state = f"was merged on {row['merged'][:10]}" if row["merged"] else f"was closed on {row['closed'][:10]}" if row["closed"] else "is open" if row["state"] == "open" else "was closed without being merged"
    lead = f"**{_LABEL[kind]} #{form['number']}** {state}; opened by `{row['author'] or 'unknown'}`" + (f" on {row['created'][:10]}." if row["created"] else ".")
    return (f"#{form['number']} is {'an' if kind == 'issue' else 'a'} {_LABEL[kind].lower() if kind == 'issue' else 'PR'}, not {'a' if other == 'PR' else 'an'} {other}. " if other else "") + f"{lead}\n\n{card}"


def _fixes(form: dict, fix_lines: Callable) -> str | None:
    if not any(link["link"] == "FIXES" for link in issue_fix_links([form["number"]])):
        return None
    return "\n".join(fix_lines([form["number"]])).strip()


def answer(form: dict, question: str, *, pr_card: Callable, issue_card: Callable, fix_lines: Callable, data_note: Callable, now: datetime | None = None) -> str | None:
    today = (now or datetime.now(timezone.utc)).date()
    if form["operation"] == "show":
        text, notes = _show(form, question, pr_card, issue_card), []
    elif form["operation"] == "fixes":
        text, notes = _fixes(form, fix_lines), []
    else:
        kinds = ["pr", "issue"] if form["entity"] == "both" else [form["entity"]]
        if form["state"] == "merged":
            kinds = ["pr"]
        beyond = _beyond_the_data(form, today)
        if beyond:
            return f"_Understood as: {describe(form)}_\n\n{beyond}"
        found = {k: _find(k, form, today) for k in kinds}
        if None in found.values():
            return None
        notes = [_undated_note(form, today)]
        if form["operation"] == "count":
            text = _count(form, kinds, found)
        elif any(f["total"] for f in found.values()):
            text = _listing(form, kinds, found, today)
        elif form["topic"]:
            return None   # comments and test logs are searched there
        else:
            text = _none_found(form)
        if form["topic"]:
            if any(f["all_words"] and f["total"] for f in found.values()):
                notes.append("Matched by all the words, not the exact phrase.")
            notes.append(_TEXT_ONLY)
    if not text:
        return None
    notes = " ".join(n for n in [*notes, f"{data_note()}."] if n)
    return f"_Understood as: {describe(form)}_\n\n{text}" + (f"\n\n_{notes}_" if notes else "")
