"""Reads one CMSSW issue or PR from the graph, and a PR's code changes from the GitHub backup on disk."""
from __future__ import annotations

import os
import re
from pathlib import Path

from graph.tools import _run_query

DEFAULT_ROOT = "/data/github/cms-sw/cmssw/issues"
MAX_READ_BYTES = 30_000_000
TOTAL_CHARS, FILE_CHARS = 20_000, 6_000   # about 5,000 and 1,500 tokens
HUNK_LINES, LINE_CHARS = 40, 240
_FOLDER_RE = re.compile(r"(?:^|/)([0-9a-f]{2}/[0-9a-f]{30})/patch\.txt$")
_DIFF_RE = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?\s*$')
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)")
_BOTS = {"cmsbuild", "cmsbot"}
_TELLING_RE = re.compile(r"\b(?:fix|solv|resolv|caus|introduc|culprit|reason|because|revert|bug|problem)\w*", re.IGNORECASE)


def _root() -> Path:
    return Path(os.environ.get("GITHUB_BACKUP_DIR") or DEFAULT_ROOT)


def patch_file(stored_path: str | None, root: Path) -> Path | None:
    """The patch file under root; nothing outside root is opened."""
    folder = _FOLDER_RE.search(stored_path or "")
    if not folder:
        return None
    path = (root / folder.group(1) / "patch.txt").resolve()
    return path if path.is_relative_to(root.resolve()) and path.is_file() else None


def parse_patch(path: Path) -> dict:
    """{"status", "files": {path: [added, removed]}, "hunks": [...], "complete"}; status 'unavailable' for a saved error page."""
    with open(path, "rb") as stream:
        raw = stream.read(MAX_READ_BYTES + 1)
    if not raw.startswith(b"From "):
        title = re.search(rb"<title>([^<&]*)", raw[:20_000])
        return {"status": "unavailable", "reason": title.group(1).decode("utf-8", "replace").strip() if title else "not a patch"}
    files: dict[str, list[int]] = {}
    hunks: list[dict] = []
    current, hunk, old_left, new_left, old_no, new_no = None, None, 0, 0, 0, 0
    for line in raw[:MAX_READ_BYTES].decode("utf-8", "replace").split("\n"):
        if hunk is not None and (old_left > 0 or new_left > 0):
            mark, text = line[:1] or " ", line[1:]
            if mark == "\\":
                continue
            if mark == "+":
                hunk["lines"].append(("+", new_no, text)); files[current][0] += 1
                new_no += 1; new_left -= 1
            elif mark == "-":
                hunk["lines"].append(("-", old_no, text)); files[current][1] += 1
                old_no += 1; old_left -= 1
            else:
                hunk["lines"].append((" ", new_no, text))
                old_no += 1; new_no += 1; old_left -= 1; new_left -= 1
            continue
        diff = _DIFF_RE.match(line)
        if diff:
            current, hunk = diff.group(2), None
            files.setdefault(current, [0, 0])
            continue
        start = _HUNK_RE.match(line) if current else None
        if start:
            old_no, new_no = int(start.group(1)), int(start.group(3))
            old_left = int(start.group(2)) if start.group(2) is not None else 1
            new_left = int(start.group(4)) if start.group(4) is not None else 1
            hunk = {"path": current, "section": start.group(5).strip(), "lines": []}
            hunks.append(hunk)
    return {"status": "ok", "files": files, "hunks": hunks, "complete": len(raw) <= MAX_READ_BYTES}


def _score(hunk: dict, names: list[str]) -> int:
    changed = "\n".join(t for m, _, t in hunk["lines"] if m != " ").lower()
    around = (hunk["section"] + "\n" + "\n".join(t for m, _, t in hunk["lines"] if m == " ")).lower()
    path = hunk["path"].lower()
    return sum(10 * (n in changed) + 6 * (n in path) + 3 * (n in around) for n in names)


def _piece(hunk: dict, names: list[str]) -> dict:
    """One code piece with line numbers: new numbers for added and unchanged lines, old ones for removed lines."""
    lines = hunk["lines"]
    start = 0
    if len(lines) > HUNK_LINES:
        changed = [i for i, (m, _, _) in enumerate(lines) if m != " "]
        named = [i for i in changed if any(n in lines[i][2].lower() for n in names)]
        start = min(max(0, (named or changed or [0])[0] - 5), len(lines) - HUNK_LINES)
    shown = lines[start:start + HUNK_LINES]
    return {"file": hunk["path"], "in": hunk["section"][:120],
            "code": "\n".join(f"{m}{n:>6} {t[:LINE_CHARS]}" for m, n, t in shown), "lines_omitted": len(lines) - len(shown)}


def select_pieces(patch: dict, names: list[str]) -> dict:
    """The pieces that fit the size limits, those carrying the given names first, and what was left out."""
    names = list(dict.fromkeys(n.lower() for n in names if len(n) >= 4))
    unique: dict[tuple, dict] = {}
    for hunk in patch["hunks"]:   # the same change in two commits once
        unique.setdefault((hunk["path"], tuple((m, t) for m, _, t in hunk["lines"] if m != " ")), hunk)
    ranked = sorted(((_score(h, names), -i, h) for i, h in enumerate(unique.values())), key=lambda r: (r[0], r[1]), reverse=True)
    pieces, total, per_file = [], 0, {}
    for score, _, hunk in ranked:
        piece = _piece(hunk, names)
        size = len(piece["code"])
        if total + size > TOTAL_CHARS or per_file.get(hunk["path"], 0) + size > FILE_CHARS:
            continue
        total += size
        per_file[hunk["path"]] = per_file.get(hunk["path"], 0) + size
        pieces.append({**piece, "matches_names": score > 0})
    return {"pieces": pieces, "pieces_total": len(ranked), "shown_files": set(per_file)}


def read_pr_changes(number: int, names: str = "") -> dict:
    """The changed code lines of one cmssw PR ('+' added, '-' removed, with line numbers), most relevant first. names: words from the error to look for (module, class, product, label), separated by spaces."""
    number = int(number)
    rows = _run_query("MATCH (p:PR {repo:'cmssw', number:$number}) OPTIONAL MATCH (s:ImportState {source_id:$source}) "
                      "RETURN p.title AS title, p.merged_at AS merged_at, p.github_state AS state, s.source_path AS path",
                      {"number": number, "source": f"github-patch:cmssw:{number}"})
    if not rows:
        return {"found": False, "number": number, "note": f"PR {number} is not imported (or the number is an Issue)."}
    pr = rows[0]
    base = {"found": True, "number": number, "title": pr["title"], "merged_at": pr["merged_at"], "state": pr["state"]}
    root = _root()
    if not root.is_dir():
        return {**base, "status": "unavailable", "note": "The code changes can't be read here: the GitHub backup is not available to the chat server."}
    path = patch_file(pr["path"], root)
    if path is None:
        return {**base, "status": "missing", "note": "The code changes of this PR are not in the GitHub backup. Never guess them."}
    patch = parse_patch(path)
    if patch["status"] != "ok":
        return {**base, "status": "unavailable", "note": "The code changes of this PR are not available: the GitHub backup saved an error page "
                                                        f"(\"{patch['reason']}\") instead of the patch. Never guess them."}
    wanted = [w for w in re.split(r"[\s,;]+", names or "") if w]
    chosen = select_pieces(patch, wanted)
    listed = sorted(patch["files"].items(), key=lambda f: (f[0] not in chosen["shown_files"], f[0]))
    return {**base, "status": "ok", "files_inspected": len(patch["files"]), "files_shown": len(chosen["shown_files"]),
            "files_omitted": len(patch["files"]) - len(chosen["shown_files"]),
            "files": [f"{p} (+{a}/-{r}){'' if p in chosen['shown_files'] else ' [code not shown]'}" for p, (a, r) in listed[:60]],
            "files_listed": min(len(listed), 60), "pieces": chosen["pieces"],
            "pieces_omitted": chosen["pieces_total"] - len(chosen["pieces"]), "patch_read_completely": patch["complete"],
            "note": "From every commit of the PR, not its net difference. '+' lines carry new line numbers, '-' lines old ones."
                    + ("" if patch["complete"] else f" The patch is very large: only its first {MAX_READ_BYTES // 1_000_000} MB were read.")
                    + ("" if not wanted or any(p["matches_names"] for p in chosen["pieces"]) else " None of the shown code contains the given names.")}


def shorten_blocks(text: str, keep: int = 300) -> str:
    """Cuts long quoted logs in their middle."""
    def cut(match: re.Match) -> str:
        block = match.group(1)
        return "```" + (block if len(block) <= keep else block[:keep * 2 // 3] + " [...] " + block[-keep // 3:]) + "```"
    return re.sub(r"```(.*?)```", cut, text or "", flags=re.DOTALL)


def read_github_item(number: int) -> dict:
    """One cmssw Issue or PR by number: title, description, state and what people wrote in its comments (bot comments left out)."""
    number = int(number)
    rows = _run_query("MATCH (i {repo:'cmssw', number:$number}) WHERE i:Issue OR i:PR "
                      "RETURN CASE WHEN i:PR THEN 'PR' ELSE 'Issue' END AS kind, i.title AS title, i.body AS body, "
                      "coalesce(i.github_state, i.state) AS state, i.merged_at AS merged_at", {"number": number})
    if not rows:
        return {"found": False, "number": number, "note": f"#{number} is not imported."}
    item = rows[0]
    comments = _run_query("MATCH (i {repo:'cmssw', number:$number})-[:HAS_COMMENT]->(c:GitHubComment) WHERE i:Issue OR i:PR "
                          "RETURN c.author AS author, c.created_at AS at, c.body AS body ORDER BY c.created_at", {"number": number})
    people = [{**c, "body": shorten_blocks(c["body"])} for c in comments if c["author"] not in _BOTS and len((c["body"] or "").strip()) > 15]
    # comments about a cause or fix first, then the newest
    order = sorted(range(len(people)), key=lambda i: (not _TELLING_RE.search(people[i]["body"]), -i))
    keep, size = set(), 0
    for i in order:
        length = min(len(people[i]["body"]), 1200)
        if size + length <= 9000:
            keep.add(i)
            size += length
    body = item["body"] or ""
    return {"found": True, "number": number, "kind": item["kind"], "title": item["title"], "state": item["state"], "merged_at": item["merged_at"],
            "description": body[:4000], "description_truncated": len(body) > 4000,
            "comments": [{"author": people[i]["author"], "at": str(people[i]["at"] or "")[:10], "text": people[i]["body"][:1200],
                          "truncated": len(people[i]["body"]) > 1200} for i in sorted(keep)],
            "comments_shown": len(keep), "comments_omitted": len(people) - len(keep), "bot_comments_left_out": len(comments) - len(people)}
