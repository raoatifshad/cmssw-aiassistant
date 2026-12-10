"""What a chat is investigating: each pasted error and the facts found about it, with their role and source."""
from __future__ import annotations

import contextvars
import re
import threading

ROLES = ("reported_in", "fixed_by", "proposed_fix", "possibly_exposed_by", "introduced_by", "source_code", "same_problem_pr")
_CONFIRMED_BY_SOURCE = {"issue_comment", "pr_body", "patch"}   # written evidence

_BLOCK_RE = re.compile(r"-{3,}\s*Begin Fatal Exception.*?-{3,}\s*End Fatal Exception\s*-*", re.DOTALL)
_CATEGORY_RE = re.compile(r"An exception of category '([^']+)'")
_MODULE_RE = re.compile(r"(?:Calling method for module|for module)\s+([\w:]+)/'([^']+)'|Constructing module: class=([\w:]+) label='([^']+)'")
_PLUGIN_RE = re.compile(r"Unable to find plugin '([^']+)'")
_TYPE_RE = re.compile(r"Looking for type:\s*(\S.*)")
_LABEL_RE = re.compile(r"Looking for module label:\s*(\w+)")
_INSTANCE_RE = re.compile(r"Looking for productInstanceName:\s*(\w+)")
_ITEM_RE = re.compile(r"(?:\b(?:pr|pull\s+request|issue)\s*#?\s*|#)(\d{4,6})\b", re.IGNORECASE)
_REFERENCE_RE = re.compile(r"\b(?:this|that|it|its|these|those|them|the\s+(?:error|exception|failure|crash|problem|issue|fix|pr|patch|change))\b"
                           r"|^\s*(?:and\s+)?(?:why|since\s+when|who|how\s+come|where|which\s+one)\b[^?]{0,15}\??\s*$", re.IGNORECASE)
_OWN_SUBJECT_RE = re.compile(r"CMSSW_\d+_\d+|\b\d{1,8}\.\d{1,7}\b|\b[A-Z][A-Za-z0-9]+/[A-Z][A-Za-z0-9]+\b|\b(?:el|fc|slc)\d+_[a-z0-9]+_gcc\d+\b")
_THE_ERROR_RE = re.compile(r"\b(?:this|that|the|these|those)\s+(?:pasted\s+)?(?:error|exception|crash)s?\b", re.IGNORECASE)
_CHOICE_RE = re.compile(r"^\s*(?:the\s+)?(?:(first|1st|1)|(second|2nd|2)|(third|3rd|3)|(fourth|4th|4))\b(?:\s+one)?\s*\.?\s*$", re.IGNORECASE)

MAX_SESSIONS, MAX_INVESTIGATIONS, MAX_ERRORS, MAX_PASTE_CHARS = 2000, 20, 8, 8000

_lock = threading.Lock()
_sessions: dict[str, dict] = {}
_FINDINGS: contextvars.ContextVar[list | None] = contextvars.ContextVar("investigation_findings", default=None)


def split_errors(text: str) -> list[str]:
    """Each error in a paste: framework exception blocks, else the parts that start with 'An exception of category'."""
    blocks = _BLOCK_RE.findall(text or "")
    if blocks:
        return blocks
    starts = [m.start() for m in _CATEGORY_RE.finditer(text or "")]
    return [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])]


def signature(error: str) -> dict:
    """The names that identify one error: category, module type and label, plugin, missing product."""
    module = _MODULE_RE.search(error)
    message = re.search(r"Exception Message:\s*\n\s*(.+)", error)
    sig = {
        "category": (_CATEGORY_RE.search(error) or [None, None])[1],
        "module_type": module and (module.group(1) or module.group(3)),
        "module_label": module and (module.group(2) or module.group(4)),
        "plugin": (_PLUGIN_RE.search(error) or [None, None])[1],
        "product_type": (_TYPE_RE.search(error) or [None, None])[1],
        "product_label": (_LABEL_RE.search(error) or [None, None])[1],
        "product_instance": (_INSTANCE_RE.search(error) or [None, None])[1],
        "message": message.group(1).strip()[:300] if message else None,
    }
    return {key: value.strip() if isinstance(value, str) else value for key, value in sig.items() if value}


def describe(sig: dict) -> str:
    parts = [f"`{sig['category']}`" if sig.get("category") else "error"]
    if sig.get("module_type"):
        parts.append(f"in `{sig['module_type']}`" + (f"/`{sig['module_label']}`" if sig.get("module_label") else ""))
    if sig.get("product_instance") or sig.get("product_label"):
        parts.append("missing `" + ":".join(p for p in (sig.get("product_label"), sig.get("product_instance")) if p) + "`")
    elif sig.get("plugin"):
        parts.append(f"plugin `{sig['plugin']}`")
    elif sig.get("message"):
        parts.append(f"\"{sig['message'][:80]}\"")
    return " ".join(parts)


def _session(sid: str) -> dict:
    """The session's state; the longest unused sessions are dropped."""
    state = _sessions.pop(sid, None) or {"turn": 0, "made": 0, "active": None, "investigations": {}, "ambiguous": [], "pending": None, "other_failure": False}
    _sessions[sid] = state
    while len(_sessions) > MAX_SESSIONS:
        _sessions.pop(next(iter(_sessions)))
    return state


def _different_errors(text: str) -> list[str]:
    """The errors in a paste, each once."""
    errors: dict[tuple, str] = {}
    for error in split_errors(text):
        key = tuple((name, re.sub(r"\d+", "0", value) if name == "message" else value) for name, value in signature(error).items())
        errors.setdefault(key, error[:MAX_PASTE_CHARS])
    return list(errors.values())[:MAX_ERRORS]


def _new(state: dict, turn: int, **fields) -> str:
    state["made"] += 1
    inv_id = f"inv{state['made']}"
    state["investigations"][inv_id] = {"id": inv_id, "turn": turn, "facts": [], **fields}
    while len(state["investigations"]) > MAX_INVESTIGATIONS:
        state["investigations"].pop(next(iter(state["investigations"])))
    return inv_id


def is_follow_up(question: str) -> bool:
    """A question that refers back and names no subject of its own."""
    text = (question or "").strip()
    if "\n" in text or _OWN_SUBJECT_RE.search(text) or _ITEM_RE.search(text):
        return False
    return bool(_REFERENCE_RE.search(text))


def on_question(sid: str, question: str) -> dict:
    """Updates the session for a new question. Returns {"turn", "clarify": text or None, "question": the question to answer}."""
    with _lock:
        state = _session(sid)
        state["turn"] += 1
        turn = state["turn"]
        errors = _different_errors(question)
        if errors:
            ids = [_new(state, turn, error=signature(e), paste=e) for e in errors]
            state["active"], state["ambiguous"] = (ids[0], []) if len(ids) == 1 else (None, ids)
            state["pending"], state["other_failure"] = None, False
            return {"turn": turn, "clarify": None, "question": question}
        if not state["active"] and not state["ambiguous"] and not state["other_failure"] and is_follow_up(question) and _THE_ERROR_RE.search(question):
            # "this exception" still means the pasted one
            pasted = [i for i, found in state["investigations"].items() if found.get("paste")]
            state["active"], state["ambiguous"] = (pasted[0], []) if len(pasted) == 1 else (None, pasted)
        if state["ambiguous"]:
            choice = _chosen(state, question)
            if choice:
                state["active"], state["ambiguous"] = choice, []
                pending, state["pending"] = state["pending"], None
                return {"turn": turn, "clarify": None, "question": pending or question, "chosen": state["investigations"][choice]["paste"]}
            if is_follow_up(question):
                state["pending"] = question
                options = "\n".join(f"{n}. {describe(state['investigations'][i]['error'])}" for n, i in enumerate(state["ambiguous"], 1))
                return {"turn": turn, "question": question,
                        "clarify": f"You pasted {len(state['ambiguous'])} errors. Which one do you mean?\n{options}\n\nReply with its number."}
        numbers = [int(n) for n in _ITEM_RE.findall(question)]
        active = state["investigations"].get(state["active"]) if state["active"] else None
        known = {f["number"] for f in active["facts"]} | {active.get("focus")} if active else set()
        new = [n for n in numbers if n not in known]
        if new:
            state["active"], state["ambiguous"] = _new(state, turn, focus=new[0], error={}), []
        elif not numbers and not is_follow_up(question):
            state["active"], state["ambiguous"], state["pending"] = None, [], None   # another subject
            state["other_failure"] = state["other_failure"] or bool(_OWN_SUBJECT_RE.search(question))
        return {"turn": turn, "clarify": None, "question": question}


def _chosen(state: dict, question: str) -> str | None:
    number = re.fullmatch(r"\s*(\d)\s*\.?\s*", question or "")
    if number:
        index = int(number.group(1)) - 1
        return state["ambiguous"][index] if 0 <= index < len(state["ambiguous"]) else None
    choice = _CHOICE_RE.match(question or "")
    if choice:
        index = next(i for i, g in enumerate(choice.groups()) if g)
        return state["ambiguous"][index] if index < len(state["ambiguous"]) else None
    named = [i for i in state["ambiguous"] if (state["investigations"][i]["error"].get("category") or "").lower() in (question or "").lower()]
    return named[0] if len(named) == 1 else None


def active(sid: str) -> dict | None:
    state = _sessions.get(sid)
    return state["investigations"].get(state["active"]) if state and state["active"] else None


def record(sid: str, role: str, number: int | None, kind: str, source: str, confirmed: bool | None = None, detail: str | None = None) -> None:
    """Stores a fact about the active investigation once."""
    assert role in ROLES, role
    with _lock:
        inv = active(sid)
        if inv is None:
            return
        if any(f["role"] == role and f["number"] == number and f.get("detail") == detail for f in inv["facts"]):
            return
        inv["facts"].append({"role": role, "number": number, "kind": kind, "source": source, "detail": detail,
                             "turn": _sessions[sid]["turn"],
                             "confirmed": source in _CONFIRMED_BY_SOURCE if confirmed is None else confirmed})


def facts(sid: str, role: str | None = None) -> list[dict]:
    inv = active(sid)
    return [f for f in (inv or {}).get("facts", []) if role is None or f["role"] == role]


def focus_text(sid: str) -> str | None:
    """The active investigation in a few lines, for the step that writes a follow-up out in full."""
    inv = active(sid)
    if not inv:
        return None
    lines = [f"The error under investigation: {describe(inv['error'])}." if inv.get("error") else
             f"The item under investigation: #{inv['focus']}."]
    words = {"reported_in": "reported in", "fixed_by": "fixed by", "proposed_fix": "proposed fix (not merged)",
             "possibly_exposed_by": "possibly exposed by (timing only)", "introduced_by": "introduced by", "same_problem_pr": "matched PR"}
    for role, word in words.items():
        items = [f"{f['kind']} #{f['number']}" for f in inv["facts"] if f["role"] == role and f["number"]]
        if items:
            lines.append(f"{word}: {', '.join(items)}")
    return " ".join(lines)


# ---- facts found during one answer

def start_answer() -> None:
    _FINDINGS.set([])


def found(role: str, number: int, kind: str, source: str) -> None:
    findings = _FINDINGS.get()
    if findings is not None:
        findings.append((role, number, kind, source))


def keep_findings(sid: str) -> None:
    for role, number, kind, source in _FINDINGS.get() or []:
        record(sid, role, number, kind, source)
    if _FINDINGS.get() is not None:
        _FINDINGS.set([])


def forget(sid: str) -> None:
    with _lock:
        _sessions.pop(sid, None)
