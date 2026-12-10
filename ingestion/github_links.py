"""Links between CMSSW issues and PRs stated in their text: fixes, introduced, backport_of. A plain mention is not a link."""
from __future__ import annotations

import re

_REF = r"(?:#|https://github\.com/cms-sw/cmssw/(?:issues|pull)/)(\d{3,6})\b"
_CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:issue\s+)?" + _REF, re.IGNORECASE)
_SOLVED_BY = re.compile(r"\b(?:solved|fixed|resolved|addressed|cured|repaired)\s+(?:by|in|with|via)\s+(?:pr\s+)?" + _REF, re.IGNORECASE)
_WILL_FIX = re.compile(_REF + r"[^.\n]{0,40}?\b(?:should|will|would|does|did|is\s+going\s+to|is\s+supposed\s+to)\s+(?:effectively\s+|probably\s+|hopefully\s+)?"
                       r"(?:fix|solve|resolve|address|cure)\w*", re.IGNORECASE)
_REF_FIXES = re.compile(_REF + r"\s+(?:fixes|solves|resolves|addresses|is\s+addressing|is\s+the\s+fix|contains\s+the\s+fix)\b", re.IGNORECASE)
_FIX_LABEL = re.compile(r"\bfix(?:ed)?\s*(?:is|in|:)\s*(?:pr\s+)?" + _REF, re.IGNORECASE)
_PR_TO_FIX = re.compile(r"\bpr\s+" + _REF + r"\s+(?:to|that|which)\s+(?:should\s+|will\s+)?(?:fix|solve|resolve|address)\w*", re.IGNORECASE)
_INTRODUCED = re.compile(r"\b(?:caused|broken)\s+by\s+(?:pr\s+)?" + _REF
                         + r"|\b(?:issue|problem|failure|crash|bug|error|regression|exception)s?\s+(?:(?:was|were|is|has\s+been)\s+)?introduced\s+(?:by|in|with)\s+(?:pr\s+)?" + _REF
                         + r"|\bunintended\s+(?:side\s+)?effect\s+(?:of|from)\b[^.\n]{0,40}?" + _REF, re.IGNORECASE)
_BACKPORT = re.compile(r"\bback-?port(?:ed|s|ing)?\s+of\s+(?:pr\s+)?" + _REF, re.IGNORECASE)
# guesses, questions and denials don't name an origin
_UNSURE = re.compile(r"\?|\b(?:potential(?:ly)?|possibl[ey]|probabl[ey]|likely|perhaps|maybe|may|might|could|can|seems?|guess|think|suspect|suppose|apparently|presumabl[ey]|appears?"
                     r"|looks?\s+like|not|never|whether|if)\b|n't\b", re.IGNORECASE)
_PARTIAL = re.compile(r"\b(?:partial(?:ly)?|partly|some\s+of)\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:not|n't|never|no\s+longer)\b[^.\n]{0,25}$", re.IGNORECASE)


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence around a match."""
    left = max((m.end() for m in re.finditer(r"[.!?]\s|\n", text[:start])), default=0)
    stop = re.compile(r"[.!?](?=\s|$)|\n").search(text, end)
    return " ".join(text[left:stop.end() if stop else len(text)].split())


def _numbers(match: re.Match) -> list[int]:
    return [int(g) for g in match.groups() if g]


def links(text: str, where: str) -> list[tuple[str, int, str]]:
    """(kind, number, sentence) stated in one text. where: 'pr_body' (a PR's title + body) or 'issue_comment'."""
    text = re.sub(r"```.*?```", " ", text or "", flags=re.DOTALL)   # quoted logs and code are not statements
    found: list[tuple[str, int, str]] = []
    patterns = [("fixes", _CLOSING)] if where == "pr_body" else [("fixes", _SOLVED_BY), ("fixes", _WILL_FIX), ("fixes", _REF_FIXES),
                                                                   ("fixes", _FIX_LABEL), ("fixes", _PR_TO_FIX), ("introduced", _INTRODUCED)]
    if where == "pr_body":
        patterns.append(("backport_of", _BACKPORT))
    for kind, pattern in patterns:
        for match in pattern.finditer(text):
            if _NEGATED.search(text[max(0, match.start() - 30):match.start()]) or _NEGATED.search(match.group(0)):
                continue   # "this is not fixed by #N", "#N did not solve it"
            sentence = _sentence(text, match.start(), match.end())
            if (_UNSURE if kind == "introduced" else _PARTIAL).search(sentence):
                continue
            for number in _numbers(match):
                found.append((kind, number, sentence[:240]))
    return list({(k, n): (k, n, s) for k, n, s in found}.values())
