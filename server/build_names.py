"""Flavour names written the everyday way. "c++23", "rocm 10", "ROOT 6.42" and "non-LTO" are the flavours CPP23, ROCM10,
ROOT642 and NONLTO: the same letters and digits, with "+" read as "p". This is worked out from the flavour names themselves
(server/flavours.py), so a new flavour needs no change here.

A name the rules can't place ("the address sanitizer IB") is given to the AI with the list of flavours, what each means and
its build options from config.map. When the AI can't place it either, the answer says so instead of quietly answering
about another build."""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

from server import flavours

# a word with its inner punctuation: "c++23", "6.42", "non-LTO", "x86-64-v4"
_TOKEN_RE = re.compile(r"[A-Za-z0-9](?:[\w.+-]*[A-Za-z0-9+])?")
# a name of two or three words is only taken when one of them has a digit ("rocm 10"): "heavy ion" is no build
_MAX_WORDS = 3
# also trigger and heavy-ion words, never read loosely
_NOT_LOOSE = frozenset({"HI", "HLT", "HeavyIon"})

_BUILD_WORDS = r"(?:sub[\s-]?)?(?:IBs?|builds?|flavou?rs?|variants?)"
# "the <name> IB", "latest <name> build", "in the <name> sub-IB": up to four words before the build word
_NAMED_BUILD_RE = re.compile(
    r"\b(?:the|latest|newest|last|in|for|of|on|from|a|an)\s+(?P<name>(?:[\w.+'-]+\s+){0,3}?[\w.+'-]+)\s+" + _BUILD_WORDS + r"\b",
    re.IGNORECASE)
# words that say which build of a series, not which kind of build
_ORDINARY = frozenset("""
the a an latest newest last most recent current today's todays today yesterday's yesterday this that these those which what
every all any each other same next previous prior first second third new old older newer nightly daily complete completed full
partial primary default main normal regular plain standard usual whole failed failing broken good bad green red clean finished
running cmssw ib ibs release releases sub my our your its their one two three morning evening night noon midnight
week week's weeks month month's months day day's days hour hours tonight's tonight
in on of for from at to by between than and or vs versus with patch pre prerelease integration
""".split())
_RELEASE_RE = re.compile(r"^(?:cmssw_)?\d+_\d+(?:_\w+)?$|^\d{4}-\d\d-\d\d(?:-\d{4})?$|^\d{1,4}$|^\d{1,2}:\d\d$", re.IGNORECASE)
_ARCH_RE = re.compile(r"^(?:el|fc|slc|cc|cs)\d|amd64|aarch64|ppc64le|riscv64|^gcc\d|^clang\d|^arm$", re.IGNORECASE)
_WEEKDAYS = frozenset("monday tuesday wednesday thursday friday saturday sunday mon tue wed thu fri sat sun".split())


def loose(text: str) -> str:
    """Letters and digits only, lower case, "+" read as "p": "C++ 23" and "cpp23" are the same."""
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("+", "p"))


@dataclass
class Reading:
    question: str
    read_as: list[tuple[str, str]] = field(default_factory=list)   # (as written, flavour)
    unknown: str | None = None                                       # a build name nobody could place


def spelled(question: str) -> Reading:
    """The question with every flavour written another way replaced by its name."""
    keys = {loose(name): name for name in flavours.names() if name not in _NOT_LOOSE}
    tokens = list(_TOKEN_RE.finditer(question))
    out, last, read_as, i = [], 0, [], 0
    while i < len(tokens):
        for width in range(min(_MAX_WORDS, len(tokens) - i), 0, -1):
            group = tokens[i:i + width]
            if width > 1 and (not any(re.search(r"\d", t.group(0)) for t in group)
                              or any(question[a.end():b.start()].strip() for a, b in zip(group, group[1:]))):
                continue
            start, end = group[0].start(), group[-1].end()
            written = question[start:end]
            name = keys.get(loose(written))
            if not name:
                continue
            if written.lower() != name.lower():
                if flavours.is_word_like(name) and not flavours._flavour_context(question, start, end):
                    continue
                out.append(question[last:start] + name)
                last = end
                read_as.append((written, name))
            i += width
            break
        else:
            i += 1
    return Reading("".join(out) + question[last:], read_as)


def unknown_build_name(question: str) -> str | None:
    """The words naming a build ("the address sanitizer IB") that are not a flavour, a release, a date or an architecture."""
    known = {loose(name) for name in flavours.names()}
    for match in _NAMED_BUILD_RE.finditer(question):
        # only the words right before "IB": "status of 512.0 in the latest IB" names no build
        words = []
        for word in reversed(match.group("name").split()):
            if word.lower().strip("'") in _ORDINARY or word.lower() in _WEEKDAYS:
                break
            words.insert(0, word)
        rest = [w for w in words if not _RELEASE_RE.match(w) and not _ARCH_RE.search(w)]
        # a flavour the rules know is among them, or no name at all
        if not rest or loose(" ".join(rest)) in known or any(loose(w) in known for w in rest):
            continue
        if not any(re.search(r"[A-Za-z]", w) for w in rest):
            continue
        return " ".join(words)
    return None


def catalog() -> str:
    """One line per flavour for the AI: its name, what it means, and its build options."""
    rows = {}
    for row in flavours.queues(list(flavours.names())) or []:
        if row.get("build_opts"):
            rows.setdefault(row["flavour"], row["build_opts"])
    lines = []
    for name in flavours.names():
        if name in _NOT_LOOSE:
            continue
        day = flavours.newest_build_day(name)
        parts = [p for p in (flavours.MEANINGS.get(name), f"build options {rows[name]}" if name in rows else "",
                             f"newest build {day}" if day else "no build imported") if p]
        lines.append(f"{name}: {'; '.join(parts)}" if parts else name)
    return "\n".join(lines)


_SYSTEM = ("A question about CMSSW integration builds (IBs) names a build flavour in its own words. The flavours, each with what it "
           "means and its build options:\n{catalog}\n\nReply with JSON only: {{\"flavour\": \"<one name from the list>\", \"kind_of_build\": true}} "
           "when the words clearly mean that flavour. Otherwise {{\"flavour\": null, \"kind_of_build\": <true or false>}}: true when the words "
           "name a kind of build (compiler, library version, sanitizer, option) that is not in the list or could be more than one, false when "
           "they say something else (a time, a state, a release, an architecture). When two flavours fit and only one has a build in the "
           "last month, that one is meant.")
_CACHE_S = 24 * 3600
_cache: dict[str, tuple[float, str | None, bool]] = {}
_lock = threading.Lock()


def ai_flavour(words: str, ask) -> tuple[str | None, bool]:
    """(the flavour the AI reads these words as or None, whether they name a kind of build); `ask(system, user)` returns the parsed JSON reply."""
    key = loose(words)
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < _CACHE_S:
            return hit[1], hit[2]
    reply = ask(_SYSTEM.format(catalog=catalog()), f"The words: {words!r}")
    reply = reply if isinstance(reply, dict) else {}
    named = {n.lower(): n for n in flavours.names() if n not in _NOT_LOOSE}
    flavour = named.get(str(reply.get("flavour")).lower()) if reply.get("flavour") else None
    kind = bool(flavour) or reply.get("kind_of_build") is True
    with _lock:
        _cache[key] = (time.monotonic(), flavour, kind)
    return flavour, kind


def read(question: str, ask=None) -> Reading:
    """The question with its flavours written as names; a build name only the AI could place replaced too, and one the AI says
    is a kind of build it can't place kept in `unknown`. Without the AI (`ask` None, or it fails) nothing more is said."""
    reading = spelled(question)
    words = unknown_build_name(reading.question)
    if not words or ask is None:
        return reading
    try:
        flavour, kind = ai_flavour(words, ask)
    except Exception as exc:
        print(f"WARNING: build name not read by the AI: {exc}")
        return reading
    if not flavour:
        reading.unknown = words if kind else None
        return reading
    reading.question = reading.question.replace(words, flavour, 1)
    reading.read_as.append((words, flavour))
    return reading


def note(reading: Reading) -> str:
    """What the answer says about it, above the answer; empty when the question needed no reading."""
    if reading.unknown:
        return (f"_I don't know an IB flavour called \"{reading.unknown}\", so this answer is not about it. "
                f"The flavours I know: {', '.join(n for n in flavours.names() if n not in _NOT_LOOSE)}._")
    if reading.read_as:
        return "_I read " + ", ".join(f"\"{written}\" as the {name} build" for written, name in reading.read_as) + "._"
    return ""
