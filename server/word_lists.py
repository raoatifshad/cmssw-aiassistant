"""Word lists the question readers use, kept as data files in server/words/: one entry per line, '#' starts a comment.
Change a list there, not in the code."""
from __future__ import annotations

from pathlib import Path

_DIR = Path(__file__).with_name("words")


def _lines(name: str) -> list[str]:
    lines = (line.split("#", 1)[0].strip() for line in (_DIR / f"{name}.txt").read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def words(name: str) -> frozenset[str]:
    """Every word of the list; several per line are fine."""
    return frozenset(word for line in _lines(name) for word in line.split())


def pair_list(name: str) -> list[tuple[str, str]]:
    """'key: value' lines, in file order; a key may repeat."""
    out = []
    for line in _lines(name):
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError(f"server/words/{name}.txt: no ':' in {line!r}")
        out.append((key.strip(), value.strip()))
    return out


def pairs(name: str) -> dict[str, str]:
    """'key: value' lines, in file order."""
    return dict(pair_list(name))
