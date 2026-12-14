"""Reads the IB QA logs (the dupDict and python-config checks the IB page's Q/A link shows).

The sender on cmssdt9-02 packs the raw files of one IB and architecture into one results
file (kind 'qa'); this module turns their text into findings. Reading happens here, not in
the sender, so a reading fix needs no cms-bot change.

  dupDict-dup.log       classes with a dictionary in more than one classes_def.xml
  dupDict-lostDefs.log  dictionary definitions that are lost
  dupDict-edmPD.log     EDM plugins defined in more than one library
  chkPyConf.log         python configuration files with problems

The dupDict logs are blocks: a name on its own line, then the indented places it is found in.
The dashboard's Q/A row is the dupDict result (an error when any of the three has a block).
"""
from __future__ import annotations

import hashlib
import re

QA_FILES = {
    "dupDict-dup.log": ("dupDict", "duplicate dictionaries"),
    "dupDict-lostDefs.log": ("dupDict", "lost dictionary definitions"),
    "dupDict-edmPD.log": ("dupDict", "duplicate plugins"),
    "chkPyConf.log": ("pyConfigs", "python configuration problems"),
}
MAX_ITEMS = 50
_NOISE_RE = re.compile(r"^(?:Searching for |\*{4} SKIPPING )")
_PYCONF_RE = re.compile(r"Found a total of\s+(\d+)\s+problematic packages and\s+(\d+)\s+files")


def _clean_item(line: str) -> str:
    return line.strip().strip("*").strip().removeprefix("./")


def parse_blocks(text: str) -> list[dict]:
    """[{name, items}] from a dupDict log; repeated blocks (the logs list each one twice) once."""
    blocks: list[dict] = []
    current: dict | None = None
    for raw in (text or "").splitlines():
        if not raw.strip() or _NOISE_RE.match(raw):
            current = None if not raw.strip() else current
            continue
        if raw[:1].isspace():
            if current is not None and len(current["items"]) < MAX_ITEMS:
                item = _clean_item(raw)
                if item and item not in current["items"]:
                    current["items"].append(item)
            continue
        current = {"name": raw.strip()[:300], "items": []}
        blocks.append(current)
    seen, unique = set(), []
    for block in blocks:
        key = (block["name"], tuple(sorted(block["items"])))
        if key not in seen:
            seen.add(key)
            unique.append(block)
    return unique


def parse_pyconf(text: str) -> list[dict]:
    match = _PYCONF_RE.search(text or "")
    if not match or (match.group(1) == "0" and match.group(2) == "0"):
        return []
    lines = [line.strip() for line in (text or "").splitlines() if line.strip() and not _PYCONF_RE.search(line)]
    return [{"name": f"{match.group(1)} problematic packages, {match.group(2)} files", "items": lines[:MAX_ITEMS]}]


def signature(file_name: str, name: str, items: list[str]) -> str:
    """The same finding in different IBs has the same signature (for 'since when')."""
    return hashlib.sha256("\x00".join([file_name, name, *sorted(items)]).encode()).hexdigest()[:16]


def findings(file_name: str, text: str) -> list[dict]:
    if file_name not in QA_FILES:
        return []
    check, part = QA_FILES[file_name]
    # a dupDict finding is a name with the places it is in; a line on its own is a header, not a finding
    blocks = parse_pyconf(text) if file_name == "chkPyConf.log" else [b for b in parse_blocks(text) if b["items"]]
    return [dict(check=check, part=part, file=file_name, name=b["name"], items=b["items"],
                 signature=signature(file_name, b["name"], b["items"])) for b in blocks]

