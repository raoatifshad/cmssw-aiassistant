"""Reads plain questions about one RelVal workflow, unit test or package's unit tests into a form, without the AI ("why does 1.0 fail
on aarch64?", "since when does testFoo fail?"). One word it doesn't know, and the current chatbot answers."""
from __future__ import annotations

import re

from server import build_form, period, word_lists
from server.question_form import MAX_QUESTION_CHARS, Reading

DEFAULTS = {"item_kind": None, "item": None, "operation": "status", "newest": False, "tag": None, "release": None, "flavour": None, "arch": [], "period": None}
_VOCABULARY = word_lists.words("item_vocabulary")

_WORKFLOW_RE = re.compile(r"(?<![\w.])(\d{1,6}\.\d{1,4})(?![\w.])")
_UNIT_TEST_RE = re.compile(r"\b(test[A-Z]\w+|\w+_t\b)")
_PACKAGE_RE = re.compile(r"\b(?!CMSSW/)([A-Z]\w+/[A-Z]\w+)\b(?!/)")
# asks for something inside the item, not about the item
_COMPARED_RE = re.compile(r"\b(?:new|newly|regressions?|previous|compared?|than|vs)\b", re.IGNORECASE)
_NEWEST_RE = re.compile(r"\b(?:lat\w*st|lates|last|newest|current\w*|most\s+recent)\b", re.IGNORECASE)
_INSIDE_RE = re.compile(r"\b(?:which|what)\s+(?:tests?|ones?|steps?|modules?|errors?)\b|\bwhat\s+did\b.*\bfail\s+with\b|\ball\s+(?:the\s+)?(?:ibs?|builds?|arch\w*|releases?|flavou?rs?)\b", re.IGNORECASE)
# a question about GitHub items is the PR and issue form's
_REPORTED_RE = re.compile(r"\b(?:report\w*|known|issues?|prs?|pull|github|ticket\w*|caus\w+|broke\w*|mention\w*|related|fix(?:es)?\b)", re.IGNORECASE)
_OPERATIONS = (   # the first that matches
    ("count", r"\bhow\s+(?:many\s+(?:\S+\s+){0,2}?(?:times|ibs?|builds?)|often)\b|\bnumber\s+of\s+times\b"),
    ("since", r"\bsince\s+when\b|\bwhen\b.*\b(?:start|begin|began|first)\b|\bfirst\s+fail\w*|\bfail\w*\s+before\b|\bever\s+(?:fail|pass)|\blast\s+pass"),
    ("exit_code", r"\bexit\s*codes?\b|\bexitcodes?\b"),
    ("where", r"\bwhere\b|\bin\s+which\s+(?:ibs?|builds?|arch\w*|releases?|flavou?rs?)\b"),
    ("why", r"\bwhy\b"),
    ("status", r"\bfa[il]{1,3}\w*|\bpass\w*|\bok\b|\bfixed\b|\bstatus\b|\bstill\b"),
)


def _item(question: str) -> tuple[str, str] | None:
    """(kind, name) of the one item asked about; None when none or several are named."""
    flows = list(dict.fromkeys(_WORKFLOW_RE.findall(build_form.TAG_RE.sub(" ", question))))
    tests = list(dict.fromkeys(_UNIT_TEST_RE.findall(question)))
    packages = list(dict.fromkeys(_PACKAGE_RE.findall(question)))
    if len(flows) + len(tests) + len(packages) != 1:
        return None
    return ("workflow", flows[0]) if flows else ("unit_test", tests[0]) if tests else ("package", packages[0])


def read(question: str) -> Reading:
    """A form only when every word of the question is understood."""
    if "\n" in question.strip() or len(question) > MAX_QUESTION_CHARS:
        return Reading("other", reason="pasted text")
    item = _item(question)
    if not item:
        return Reading("other", reason="not one workflow or unit test")
    if _REPORTED_RE.search(question):
        return Reading("other", reason="about GitHub items")
    if _INSIDE_RE.search(question):
        return Reading("other", reason="asks for something inside it")
    if _COMPARED_RE.search(question):
        return Reading("other", reason="a comparison")
    found = period.read(re.sub(r"\bsince\s+when\b", " ", question, flags=re.IGNORECASE))   # the question, not a period
    if found.unread:
        return Reading("other", reason=f"time words not read: {' '.join(found.unread)}")
    rest = re.sub(re.escape(found.period.words), " ", question, count=1, flags=re.IGNORECASE) if found.period else question
    named = build_form.scope(rest)
    if named is None:
        return Reading("other", reason="several builds")
    if found.period and named["tag"]:
        return Reading("other", reason="a period with a named build")
    rest = re.sub(rf"(?<![\w.]){re.escape(item[1])}(?![\w.])", " ", rest)
    unknown = [w for w in build_form.unknown_words(rest) if w not in _VOCABULARY]
    if unknown:
        return Reading("other", reason=f"unknown words: {' '.join(unknown)}")
    operation = next((op for op, pattern in _OPERATIONS if re.search(pattern, rest, re.IGNORECASE)), None)
    if not operation:
        return Reading("other", reason="nothing asked about it")   # "show workflow 180.1"
    p = found.period
    return Reading("form", form={**DEFAULTS, **named, "item_kind": item[0], "item": item[1], "operation": operation,
                                 "newest": not named["tag"] and not p and operation != "since" and bool(_NEWEST_RE.search(rest)),
                                 "period": p and {"start": p.start.isoformat(), "end": p.end.isoformat(), "label": p.label(), "words": p.words}})


def describe(form: dict) -> str:
    """The form in words, as the "Understood as" line."""
    what = {"status": "did it fail", "where": "where it fails", "since": "since when it fails", "count": "how often it failed",
            "exit_code": "its exit codes", "why": "why it fails"}[form["operation"]]
    item = {"workflow": "workflow", "unit_test": "unit test", "package": "unit tests of"}[form["item_kind"]] + f" {form['item']}"
    scope = ["newest build" if form["newest"] else "", form["tag"] or (f"CMSSW_{form['release']}" if form["release"] else ""), form["flavour"] or "", " ".join(form["arch"]),
             form["period"]["label"] if form["period"] else ""]
    return f"{item}: {what}" + (f" ({', '.join(s for s in scope if s)})" if any(scope) else "")
