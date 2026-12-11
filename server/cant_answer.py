"""Instead of a dead end ("No imported local evidence ...", "taking longer than usual"), says plainly that the chat can't
answer that yet and links the IB dashboard. Off unless CANT_ANSWER=on; the dead ends are listed in server/words/dead_ends.txt."""
from __future__ import annotations

import os
import re

from server import word_lists

ENABLED = os.environ.get("CANT_ANSWER", "off").strip().lower() == "on"
DASHBOARD_URL = os.environ.get("IB_DASHBOARD_URL", "").strip() or "https://cmssdt.cern.ch/SDT/html/cmssdt-ib/"
_DEAD_ENDS = word_lists.pairs("dead_ends")
# notes put in front of an answer; any other first paragraph is part of the answer
_NOTE_RE = re.compile(r"(?:(?:_I read this as:[^\n]*_|\*\*Still being imported[^\n]*)\n\n)*")

_TEXT = {
    "none": "I can't answer that yet: nothing in the data I have matches it.",
    "busy": "I can't answer that right now: looking it up took too long. Please try again in a moment.",
}


def kind(answer: str) -> str | None:
    """'none', 'busy' or 'menu' when the answer is a dead end, else None."""
    text = (answer or "")[_NOTE_RE.match(answer or "").end():]
    return next((k for start, k in _DEAD_ENDS.items() if text.startswith(start)), None)


def reply(answer: str, has_buttons: bool = False) -> str | None:
    """The reply that replaces a dead-end answer, or None to keep the answer."""
    k = kind(answer)
    if k is None:
        return None
    link = f"The IB dashboard shows the results of every build: [IB dashboard]({DASHBOARD_URL})"
    if k == "menu":
        return f"{answer}\n\n{link}"
    buttons = " Or try one of the buttons below." if has_buttons else ""
    return f"{_TEXT[k]}{buttons}\n\n{link}"


def is_reply(answer: str) -> bool:
    """Whether the text was made by reply(): the stored turn has the dead end it replaced."""
    return (answer or "").rstrip().endswith(f"[IB dashboard]({DASHBOARD_URL})")
