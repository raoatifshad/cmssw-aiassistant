"""Counters for what one chat answer cost."""
from __future__ import annotations

import contextvars

_STATS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("answer_stats", default=None)
FIELDS = ("llm_calls", "tool_calls", "github_items", "patch_files")


def start() -> dict:
    """New counters for the answer being worked out in this context."""
    stats = dict.fromkeys(FIELDS, 0)
    _STATS.set(stats)
    return stats


def count(name: str, n: int = 1) -> None:
    stats = _STATS.get()
    if stats is not None:
        stats[name] = stats.get(name, 0) + n


def in_context(fn):
    """fn for a pool thread, run with the caller's counters and answer deadline."""
    context = contextvars.copy_context()
    return lambda *args, **kwargs: context.run(fn, *args, **kwargs)


def summary(stats: dict) -> str:
    return ", ".join(f"{name}={stats.get(name, 0)}" for name in FIELDS)
