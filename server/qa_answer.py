"""The IB dashboard's Q/A row explained: which QA check failed and what it found, from the imported QA logs
(QARun / QAFinding, ingestion/ingest_qa_logs.py). Without the logs only the dashboard status is known, and the answer says so."""
from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

from graph.analytics import _github_data_reach, _rows

QA_QUESTION_RE = re.compile(
    r"(?<![-\w/])q\s*/\s*a(?![-\w/])|(?<![-\w])qa(?![-\w])|\bdup(?:licate)?[\s_-]*dict(?:ionar(?:y|ies))?\b|\bduplicate\s+(?:plugins?|dictionar(?:y|ies))\b|\blost\s*defs?\b",
    re.IGNORECASE)
_TAG_RE = re.compile(r"\bCMSSW_[A-Za-z0-9_]+_\d{4}-\d{2}-\d{2}-\d{4}\b")
_LATEST_RE = re.compile(r"\b(?:latest|newest|last|current|today'?s?)\b", re.IGNORECASE)
DUPDICT_FILES = ("dupDict-dup.log", "dupDict-edmPD.log", "dupDict-lostDefs.log")
# a short follow-up to a QA answer: "are they reported?", "since when?", "which PR caused it?"
_FOLLOW_UP_RE = re.compile(r"\b(?:reported|issues?|since\s+when|when\s+did|which\s+prs?|what\s+prs?|caused?|broke|fix(?:ed)?|who|why|known)\b",
                           re.IGNORECASE)
_OTHER_SUBJECT_RE = re.compile(r"\b(?:relvals?|workflows?|unit[\s-]*tests?|builds?|clang|warnings?|exceptions?|addon|fwlite|hlt|static)\b",
                               re.IGNORECASE)
_REPORTED_RE = re.compile(r"\b(?:reported|issues?|known|github)\b", re.IGNORECASE)
_PASTE_RE = re.compile(r"Begin\s+Fatal\s+Exception|Exception\s+Message|%MSG|Traceback|exception\s+of\s+category", re.IGNORECASE)
_STATUS = {"passed": "✅ passed", "error": "❌ failed", "failed": "❌ failed"}
_NOTE = ("Touched = the package is in the PR's changed files (GitHub backup). This is relevance only: it does not prove "
         "which PR caused the QA error.")


def is_qa_question(question: str) -> bool:
    text = question.strip()
    return bool(QA_QUESTION_RE.search(text)) and "\n" not in text and len(text) <= 250 and not _PASTE_RE.search(text)


_OTHER_OBJECT_RE = re.compile(r"#\d+|\b\d{4,6}\b|\b\d+\.\d+\b|/")
_PRONOUN_RE = re.compile(r"\b(?:they|them|it|this|these|that|those)\b", re.IGNORECASE)


def _github_link(kind: str, number) -> str:
    """'[#52802](https://github.com/cms-sw/cmssw/pull/52802)': a link only, nothing is fetched."""
    return f"[#{number}](https://github.com/cms-sw/cmssw/{'issues' if kind == 'Issue' else 'pull'}/{number})"


def is_follow_up(question: str) -> bool:
    """A follow-up about the QA answer just given: about "it/they" or with no object at all ("since when?"),
    never naming something else (an IB, a PR or issue number, a workflow, a path, "the latest")."""
    text = question.strip()
    if len(text) > 100 or "\n" in text or not _FOLLOW_UP_RE.search(text):
        return False
    if _OTHER_SUBJECT_RE.search(text) or _PASTE_RE.search(text) or _TAG_RE.search(text) or _OTHER_OBJECT_RE.search(text) \
            or _LATEST_RE.search(text):
        return False
    return bool(_PRONOUN_RE.search(text)) or len(re.findall(r"\w+", text)) <= 3


def _utc(tag: str) -> dt.datetime:
    """CMSSW_20_1_X_2026-12-13-2300 -> its time in UTC (IB tags are Geneva time; PR merge times are UTC)"""
    local = dt.datetime.strptime(tag[-15:], "%Y-%m-%d-%H%M").replace(tzinfo=ZoneInfo("Europe/Zurich"))
    return local.astimezone(dt.timezone.utc)


def _complete(files) -> bool:
    """The dupDict result is only known when its three logs were read."""
    return files is not None and all(name in files for name in DUPDICT_FILES)


def _finding_line(f: dict, archs: list[str]) -> str:
    where = ", ".join(f"`{a}`" for a in archs)
    items = f["items"]
    if f["part"] == "duplicate plugins" and len(items) >= 2:
        body = f"the plugin `{f['name']}` is defined in {len(items)} libraries: " + ", ".join(f"`{i}`" for i in items)
    elif f["part"] == "duplicate dictionaries" and items:
        body = f"`{f['name']}` has a dictionary in more than one `classes_def.xml`: " + ", ".join(f"`{i}`" for i in items)
    elif items:
        body = f"`{f['name']}`: " + ", ".join(f"`{i}`" for i in items[:10]) + (f" (+{len(items) - 10} more)" if len(items) > 10 else "")
    else:
        body = f"`{f['name']}`"
    return f"- **{f['part'].capitalize()}** ({f['file']}, on {where}): {body}."


def _history(signature: str, tag: str) -> tuple[str | None, str | None]:
    """(first IB of this queue, up to tag, whose QA logs have the finding on any architecture,
    the newest IB before it whose QA logs do not); None when not known from the imported logs."""
    rows = _rows("MATCH (r:QARun) WHERE split(r.ib_tag, '_X_')[0] = split($tag, '_X_')[0] AND right(r.ib_tag, 15) <= right($tag, 15) "
                 "AND all(name IN $needed WHERE name IN r.files) "
                 "WITH r.ib_tag AS tag, collect(EXISTS { (r)-[:HAS_QA_FINDING]->(:QAFinding {signature:$sig}) }) AS seen "
                 "RETURN tag, any(x IN seen WHERE x) AS has ORDER BY right(tag, 15) DESC", tag=tag, sig=signature, needed=list(DUPDICT_FILES))
    first = clean = None
    for row in rows:
        if not row["has"]:
            clean = row["tag"]
            break
        first = row["tag"]
    return first, clean


def _plugin_package(library: str, packages: list[str]) -> str | None:
    """'pluginRecoLocalTrackerSubCollectionProducersTestPlugins.so' -> 'RecoLocalTracker/SubCollectionProducers';
    'pluginPhase2TrackerRawToDigiTest.so' -> 'EventFilter/Phase2TrackerRawToDigi' (name without the subsystem)."""
    stem = re.sub(r"^(?:plugin|lib)", "", re.sub(r"\.so$", "", library.strip()))
    for key in (lambda p: p.replace("/", ""), lambda p: p.split("/", 1)[1]):
        matches = [p for p in packages if stem.startswith(key(p))]
        if matches:
            return max(matches, key=lambda p: len(key(p)))
    return None


def _related_prs(finding: dict, first: str, clean: str | None) -> list[str]:
    """PRs merged between the last IB without the finding and the first with it that touched the plugin's packages;
    the ones that touched a file named like the plugin first."""
    packages = [r["name"] for r in _rows("MATCH (p:Package) WHERE p.name CONTAINS '/' RETURN p.name AS name")]
    found = sorted({pkg for pkg in (_plugin_package(lib, packages) for lib in finding["items"][:6]) if pkg})
    if not found:
        return []
    until = _utc(first).strftime("%Y-%m-%dT%H:%M")
    since = (_utc(clean) if clean else _utc(first) - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
    rows = _rows("MATCH (p:PR {repo:'cmssw'})-[:TOUCHED_FILE]->(sf:SourceFile) WHERE p.merged_at >= $since AND p.merged_at <= $until "
                 "AND any(pkg IN $pkgs WHERE sf.path STARTS WITH 'src/' + pkg + '/') "
                 "WITH p, collect(sf.path) AS files "
                 "RETURN p.number AS number, p.title AS title, left(p.merged_at, 10) AS merged, size(files) AS touched, "
                 "[f IN files WHERE f CONTAINS '/' + $name + '.'] AS naming ORDER BY size(naming) DESC, p.merged_at DESC LIMIT 6",
                 since=since, until=until, pkgs=found, name=finding["name"])
    window = (f"merged between `{clean}` (no such finding) and `{first}` (first with it)" if clean
              else f"merged in the 30 days before `{first}`")
    lines = ["Packages of these libraries: " + ", ".join(f"`{p}`" for p in found) + f". PRs touching them, {window}:"]
    if not rows:
        lines.append("- none found in our GitHub data.")
    for r in rows:
        what = (", touched " + ", ".join(f"`{f.removeprefix('src/')}`" for f in r["naming"][:3])
                if r["naming"] else f", touched {r['touched']} file(s) there")
        lines.append(f"- {_github_link('PR', r['number'])} {r['title'] or ''} (merged {r['merged']}){what}")
    return lines


def _reported(finding: dict, since_tag: str, days: int = 2) -> list[str]:
    """Issues and PRs opened since a little before the finding appeared that name it (title or description)."""
    since = (_utc(since_tag) - dt.timedelta(days=days)).date().isoformat()
    name = re.sub(r'["\\]', "", finding["name"])
    try:
        rows = _rows("CALL db.index.fulltext.queryNodes('github_artifact_text', $q) YIELD node, score "
                     "WHERE node.repo = 'cmssw' AND coalesce(node.github_created_at, node.created_at) >= $since "
                     "RETURN labels(node)[0] AS kind, node.number AS number, node.title AS title, "
                     "coalesce(node.github_state, node.state) AS state ORDER BY score DESC LIMIT 5",
                     q=f'"{name}"', since=since)
    except Exception as exc:   # no fulltext index: say nothing rather than "not reported"
        print(f"WARNING: QA reported search failed: {exc}")
        return []
    reach = _github_data_reach()
    if not rows:
        return [f"No cmssw issue or PR opened since {since} names `{name}` in our GitHub data"
                + (f" (it reaches {reach})." if reach else ".")]
    return [f"GitHub issues and PRs opened since {since} that name `{name}`:"] + \
        [f"- {r['kind']} {_github_link(r['kind'], r['number'])} {r['title'] or ''} ({r['state'] or 'state unknown'})" for r in rows]


def latest_with_qa() -> str | None:
    rows = _rows("MATCH (q:ReleaseQueue {is_default_release:true}) MATCH (ib:IB) WHERE ib.tag STARTS WITH q.name + '_' AND ib.variant IS NULL "
                 "AND (ib.qa_status IS NOT NULL OR EXISTS { (ib)-[:HAS_QA_RUN]->() }) RETURN ib.tag AS tag ORDER BY right(ib.tag, 15) DESC LIMIT 1")
    if rows:
        return rows[0]["tag"]
    # no default release imported (structure.json): the newest primary IB with a Q/A result, release series first
    tags = [r["tag"] for r in _rows("MATCH (ib:IB) WHERE ib.tag =~ 'CMSSW_[0-9]+_[0-9]+_X_.*' "
                                    "AND (ib.qa_status IS NOT NULL OR EXISTS { (ib)-[:HAS_QA_RUN]->() }) RETURN DISTINCT ib.tag AS tag")]
    key = lambda t: (*(int(x) for x in re.match(r"CMSSW_(\d+)_(\d+)", t).groups()), t[-15:])  # noqa: E731
    return max(tags, key=key) if tags else None


def qa_answer(question: str, session_tag: str | None = None, follow_up_tag: str | None = None) -> tuple[str, str] | None:
    """(answer, its IB; None when that IB is not imported). The IB named in the question; "latest" or none named: the newest IB of the default release with a
    Q/A result (or the session's IB when the question names none and does not say latest). Two IBs named: None (other
    answers). follow_up_tag: the IB of the QA answer just before, for "are they reported?"."""
    if not follow_up_tag and not is_qa_question(question):
        return None
    named = list(dict.fromkeys(_TAG_RE.findall(question)))
    if len(named) > 1:
        return None
    picked = not named and not follow_up_tag and (bool(_LATEST_RE.search(question)) or not session_tag)
    tag = named[0] if named else (follow_up_tag or (latest_with_qa() if picked else session_tag))
    if not tag:
        return None
    archs = _rows("MATCH (ib:IB {tag:$t}) OPTIONAL MATCH (ib)-[:HAS_QA_RUN]->(r:QARun) "
                  "RETURN ib.arch AS arch, ib.qa_status AS status, r.files AS files, coalesce(r.truncated, []) AS truncated, "
                  "[(r)-[:HAS_QA_FINDING]->(f:QAFinding) | properties(f)] AS findings ORDER BY arch", t=tag)
    if not archs:
        return f"`{tag}` is not imported.", None
    lines = [f"**Q/A of `{tag}`**" + (" (the newest IB with a Q/A result)" if picked else "")
             + ". The IB dashboard's Q/A row is the duplicate-dictionary check (dupDict):"]
    for a in archs:
        dup = [f for f in a["findings"] if f["check"] == "dupDict"]
        if a["status"]:
            state = _STATUS.get(a["status"], a["status"])
        elif dup:
            state = "❌ failed (from the QA logs)"
        elif _complete(a["files"]):
            state = "✅ no dupDict finding in the QA logs"
        else:
            state = "no result"
        lines.append(f"- `{a['arch']}`: {state}")
    with_logs = [a for a in archs if a["files"] is not None]
    if not with_logs:
        lines += ["", "The QA logs of this IB are not imported, so only the dashboard status is known. "
                      "The details are on the IB page: the Q/A link of each architecture."]
        if (follow_up_tag or re.search(r"\breported\b", question, re.IGNORECASE)) and _REPORTED_RE.search(question) \
                and any(a["status"] in ("error", "failed") for a in archs):
            lines += ["", *_reported({"name": "dupDict"}, tag, days=14)]
        return "\n".join(lines), tag
    grouped: dict[str, tuple[dict, list[str]]] = {}
    for a in with_logs:
        for f in a["findings"]:
            grouped.setdefault(f["signature"], (f, []))[1].append(a["arch"])
    lines.append("")
    if grouped:
        lines.append("**What the QA logs found:**")
        lines += [_finding_line(f, archs_) + (" (python configuration check: not part of the Q/A row)" if f["check"] != "dupDict" else "")
                  for f, archs_ in grouped.values()]
        for f, _ in [g for g in grouped.values() if g[0]["check"] == "dupDict"][:2]:
            first, clean = _history(f["signature"], tag)
            if first and first != tag:
                lines.append(f"\n`{f['name']}`: seen since `{first}`"
                             + (f" (not in `{clean}`)." if clean else " (the oldest IB whose QA logs are imported)."))
            elif clean:
                lines.append(f"\n`{f['name']}`: new in this IB (not in `{clean}`).")
            related = _related_prs(f, first or tag, clean) if f["part"] == "duplicate plugins" else []
            if related:
                lines += ["", *related]
            lines += ["", *_reported(f, first or tag)]
        if any(f["part"] == "duplicate plugins" for f, _ in grouped.values()):
            lines += ["", _NOTE]
    clean_archs = [a["arch"] for a in with_logs if _complete(a["files"]) and not a["findings"]]
    if clean_archs:
        lines.append("The QA logs of " + ", ".join(f"`{a}`" for a in clean_archs) + " have no finding.")
    partial = [a for a in with_logs if not _complete(a["files"])]
    for a in partial:
        missing = [n for n in DUPDICT_FILES if n not in a["files"]]
        lines.append(f"\n`{a['arch']}`: the QA logs are incomplete (not there: {', '.join(missing)}), so a missing finding means nothing yet.")
    cut = sorted({n for a in with_logs for n in a["truncated"]})
    if cut:
        lines.append("\nCut at 64 KB, so there may be more than shown: " + ", ".join(cut) + ".")
    missing = [a["arch"] for a in archs if a["files"] is None]
    if missing:
        lines.append("\nQA logs not imported for: " + ", ".join(f"`{a}`" for a in missing) + ".")
    return "\n".join(lines), tag
