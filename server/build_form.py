"""Reads plain "what fails in which build" questions into a form, without the AI. One word it doesn't know, and the current chatbot answers."""
from __future__ import annotations

import difflib
import re

from server import flavours, period
from server.question_form import MAX_QUESTION_CHARS, Reading

DEFAULTS = {"subject": "all", "operation": "list", "change": None, "chosen": True, "tag": None, "release": None, "flavour": None, "arch": [], "period": None}

# the words of a plain question about what fails in a build; any other word may change what is asked
_VOCABULARY = frozenset("""
a an the is are was were be been has have had do does did can could would will please pls thanks thank you hi hello hey ok okay so then great now right currently current at moment still yet
i we me us my our tell give show list see want know need like check look looking get find let display what which whats what's how hows how's who any anything something everything all some many much number count
of in on for with from to by and or if that overall quick quickly general actually exactly here see shift shifter
latest newest last recent most recently ib build builds built cmssw release version integration architecture arch platform flavour flavor
relval relvals val vals workflow workflows flow flows wf wfs matrix validation unit units test tests ut uts
fail fails failed failing failure failures broken break red green clean healthy health state status error errors wrong problem problems problematic bad good fine doing result results compile compiles compiled compiling compilation
building there's theres ones happening going affected
whether bot rn i'm that's confirm occurred seeing overview situation shape side unittest unittests shows thx successfully recover
new newly started fixed recovered resolved anymore compared compare previous earlier got get regression regressions
""".split()) | {"rel"}
_CONTEXT_WORDS = frozenset("only just there it its this that these those them they about same also too one".split())
# close to a known word, but asking for something else
_NOT_A_TYPO = frozenset("architectures flavours releases integrations compiler compilers latter lately newer failsafe workload resulted".split())
_NEW_RE = re.compile(r"\b(?:new|newly|started|regressions?)\b", re.IGNORECASE)
_FIXED_RE = re.compile(r"\b(?:fixed|recover(?:ed)?|resolved)\b", re.IGNORECASE)
_MISSPELT_RE = re.compile(r"fa[il]{1,3}\w*|fial\w*|rel?va?ls?|lat\w{2,4}t|lates|workfl\w+")

TAG_RE = re.compile(r"\bCMSSW_(\d+_\d+)(?:_([A-Za-z0-9]+))?_X_(\d{4}-\d\d-\d\d-\d{4})\b")
_RELEASE_RE = re.compile(r"(?<![\w.])(?:CMSSW_)?(\d{1,2}_\d{1,2})(?:_X)?(?![\w.])")
_ARCH_RE = re.compile(r"\b(?:(?:el|slc|fc|cc|cs)\d+(?:_\w+)*|aarch64|arm(?:64)?|riscv(?:64)?|ppc64le|power|amd64|x86(?:_64)?|gcc\d+)\b", re.IGNORECASE)
_ARCH_WORDS = {"arm": "aarch64", "arm64": "aarch64", "riscv": "riscv64", "power": "ppc64le", "x86": "amd64", "x86_64": "amd64"}
_STATE_RE = re.compile(r"\b(?:fa[il]{1,3}\w*|fial\w*|broken|red|green|clean|healthy|health|state|status|errors?|wrong|problem\w*|bad|ok|okay|fine|good|doing|compil\w*|results?)\b", re.IGNORECASE)
_COMPILED_RE = re.compile(r"\b(?:compil\w*|built|(?<!integration )build\s+(?:errors?|fail\w*|status|problems?)|(?:fail\w*|did\S*(?:\s+\S+){0,5}?)\s+(?:to\s+)?build)\b", re.IGNORECASE)
_NOT_PLAIN_RE = re.compile(
    r"^\W*(?:ok(?:ay)?\W+)?(?:and|or|so|then|that'?s)\b|\ball\s+(?:the\s+)?(?:arch\w*|platforms?|flavou?rs?|releases?|ibs?|builds?)\b|\bmost\b(?!\s+recent)|\b(?:is|was|does|did|has)\s+that\b|\bthat\s+(?:test|workflow|wf|build|ib|one|relval|failure|error)\b"
    r"|\bwhich\s+(?:arch\w*|platform|releases?|version|flavou?r|tests?\s+has|build|ib|one|is|has|had|failed)\b|\bany\s+(?:flavou?r|arch\w*|platform|release|build|ib)\b|\bwhat'?s?\s+(?:is\s+)?the\s+(?:error|problem|failure)\b"
    r"|\bwho\b|\blast\s+\w+s\b(?<!relvals)(?<!tests)", re.IGNORECASE)
_WEAK_STATE_RE = re.compile(r"\b(?:ok|okay|fine|good|bad|doing|results?)\b", re.IGNORECASE)


def scope(question: str) -> dict | None:
    """tag, release, flavour and architecture named in the question; None when it names several of one kind."""
    tags = list(dict.fromkeys(TAG_RE.findall(question)))
    if len(tags) > 1:
        return None
    rest = TAG_RE.sub(" ", question)
    arch = [_ARCH_WORDS.get(a.lower(), a.lower()) for a in dict.fromkeys(_ARCH_RE.findall(rest))]
    rest = _ARCH_RE.sub(" ", rest)
    releases = list(dict.fromkeys(_RELEASE_RE.findall(rest)))
    named = flavours.mentioned(rest)
    kinds = [len([a for a in arch if re.match(p, a)]) for p in (r"(?:el|slc|fc|cc|cs)\d", r"(?:aarch64|riscv64|ppc64le|amd64)$", r"gcc\d")]
    if len(releases) > 1 or len(named) > 1 or max(kinds) > 1:
        return None
    if tags:
        release, flavour, _ = tags[0]
        if releases and releases[0] != release or named and named[0].lower() != flavour.lower():
            return None
        return {"tag": TAG_RE.search(question).group(0), "release": release, "flavour": flavour or None, "arch": arch}
    return {"tag": None, "release": releases[0] if releases else None, "flavour": named[0] if named else None, "arch": arch}


def _without_scope(question: str) -> str:
    rest = _RELEASE_RE.sub(" ", _ARCH_RE.sub(" ", TAG_RE.sub(" ", question)))
    for flavour in flavours.mentioned(rest):
        rest = re.sub(rf"(?<![\w-]){re.escape(flavour)}(?![\w-])", " ", rest, flags=re.IGNORECASE)
    return rest


def unknown_words(question: str) -> list[str]:
    """Words outside the vocabulary, after the build, flavour and architecture are taken out."""
    # "for aarch64 only" names the build; "fails only on aarch64" asks whether it passes elsewhere
    rest = re.sub(r"\bquick\s+(?:one|question|q)\b|\b(?:are|is)\s+there\b|\bthere\s+(?:are|is)\b|\bonly\W*$", " ", _without_scope(question), flags=re.IGNORECASE)
    words = re.findall(r"[^\s,.;:?!()]+", rest.lower().replace("\u2019", "'").replace("-", " "))
    return [w for w in words if w not in _VOCABULARY and not _MISSPELT_RE.fullmatch(w) and not (
        len(w) >= 6 and w.isalpha() and w not in _NOT_A_TYPO and difflib.get_close_matches(w, _VOCABULARY, 1, 0.87))]


def names_build(question: str) -> bool:
    """False when only the conversation says which build is meant."""
    named = scope(question)
    return (bool(named and any(named.values())) or bool(re.search(r"\b(?:lat\w*st|lates|last|newest|current\w*|now|most\s+recent)\b", question, re.IGNORECASE))
            or period.read(question).period is not None)


def _period(question: str) -> tuple[dict | None, str, str | None]:
    """(the period as form values, the question without its period words, why the question can't be read)."""
    found = period.read(question)
    if found.unread:
        return None, question, f"time words not read: {' '.join(found.unread)}"
    if not found.period:
        return None, question, None
    p = found.period
    return ({"start": p.start.isoformat(), "end": p.end.isoformat(), "label": p.label(), "words": p.words},
            re.sub(re.escape(p.words), " ", question, count=1, flags=re.IGNORECASE), None)


def _change(question: str) -> str | None:
    new, fixed = bool(_NEW_RE.search(question)), bool(_FIXED_RE.search(question))
    return "both" if new and fixed else "new" if new else "fixed" if fixed else None


def _subject(question: str) -> tuple[str | None, bool]:
    """(the results asked about, whether a count is asked for); None when both kinds of tests are named."""
    relvals = bool(re.search(r"\b(?:rel?[\s-]?va?ls?|workfl\w+|work\s+flows?|wfs?|matrix)\b", question, re.IGNORECASE))
    units = bool(re.search(r"\b(?:units?([\s-]*tests?)?|uts?)\b", question, re.IGNORECASE))
    subject = "relvals" if relvals and not units else "unit_tests" if units and not relvals else "compilation" if _COMPILED_RE.search(question) and not relvals else None
    return subject, bool(re.search(r"\b(?:many|number|count)\b", question, re.IGNORECASE))


def read_continued(question: str, before: dict) -> Reading:
    """A question after a build answer that names no build of its own: the same build, with what the question changes."""
    if "\n" in question.strip() or len(question) > MAX_QUESTION_CHARS:
        return Reading("other", reason="pasted text")
    if period.read(question).period or period.read(question).unread:
        return Reading("other", reason="a period in a follow-up")
    plain = re.sub(r"^\W*(?:ok(?:ay)?\W+)?(?:and|so|then|but)\b", " ", question, flags=re.IGNORECASE)
    unknown = [w for w in unknown_words(plain) if w not in _CONTEXT_WORDS]
    named, (subject, count), change = scope(question), _subject(question), _change(question)
    if unknown or named is None or named["tag"] or re.search(r"\bmost\b(?!\s+recent)|\bwho\b|\bwhich\s+(?:arch\w*|releases?|flavou?r|is|has|had|one)\b|\b(?:error|problem|one)\b", question, re.IGNORECASE):
        return Reading("other", reason=f"not about the same build {' '.join(unknown)}")
    latest = bool(re.search(r"\b(?:lat\w*st|lates|newest|current)\b", question, re.IGNORECASE))
    count_only = bool(re.fullmatch(r"\W*how\s+many(?:\s+(?:was|were|is|are)\s+(?:that|there|they|it))?\W*", question, re.IGNORECASE))
    if latest or not (subject or change or any(named.values()) or count_only):
        return Reading("other", reason="nothing changed")
    form = {**before, "operation": "count" if count else "list", "change": change}
    if subject:
        form["subject"] = subject
    if any(named.values()):
        form.update({k: named[k] for k in ("release", "flavour", "arch") if named[k]})
        if named["release"] or named["flavour"]:
            form["tag"] = None
            form["arch"] = named["arch"]
    if change and form["subject"] == "compilation":
        return Reading("other", reason="a count of what?")
    if any(named.values()) and form["chosen"]:
        form["tag"] = None   # "only el10": the newest build that has it, unless a build was named
    return Reading("form", form=form)


def read(question: str) -> Reading:
    """A form only when every word of the question is understood."""
    if "\n" in question.strip() or len(question) > MAX_QUESTION_CHARS:
        return Reading("other", reason="not about failures")
    asked_period, question, unclear = _period(question)
    if unclear:
        return Reading("other", reason=unclear)
    if not (_STATE_RE.search(_without_scope(question)) or _change(question)):
        return Reading("other", reason="not about failures")
    if _NOT_PLAIN_RE.search(_without_scope(question)):
        return Reading("other", reason="not a plain question")
    named = scope(question)
    if named is None:
        return Reading("other", reason="several builds")
    unknown = unknown_words(question)
    if unknown:
        return Reading("other", reason=f"unknown words: {' '.join(unknown)}")
    if not _change(question) and not _STATE_RE.search(_WEAK_STATE_RE.sub(" ", _without_scope(question))) and not any(named.values()) and not re.search(r"\b(?:ib|builds?|relvals?|tests?)\b", question, re.IGNORECASE):
        return Reading("other", reason="no build and no failure named")   # "ok thanks"
    (subject, count), change = _subject(question), _change(question)
    if change and subject == "compilation":
        return Reading("other", reason="a count of what?")
    if not change and re.search(r"\b(?:compared?|previous|earlier|anymore)\b", question, re.IGNORECASE) or change and re.search(r"\bnew\s+(?:ib|build|release|relvals?|workflows?|tests?|unit)\b", question, re.IGNORECASE):
        return Reading("other", reason="a comparison")
    if asked_period and (named["tag"] or change):
        return Reading("other", reason="a period with " + ("a named build" if named["tag"] else "new or fixed"))
    return Reading("form", form={**DEFAULTS, **named, "subject": subject or "all", "operation": "count" if count else "list", "change": change, "chosen": not named["tag"],
                                 "period": asked_period})


def describe_period(form: dict, release: str) -> str:
    what = {"relvals": "failing RelVals", "unit_tests": "failing unit tests", "compilation": "build errors", "all": "everything that fails"}[form["subject"]]
    builds = f"{form['flavour']} builds" if form["flavour"] else "primary builds"
    return (f"{what} in the {builds} of CMSSW_{release}, {form['period']['label']}, "
            + (", ".join(form["arch"]) if form["arch"] else "all architectures"))


def describe(form: dict, tag: str) -> str:
    what = {"relvals": "failing RelVals", "unit_tests": "failing unit tests", "compilation": "build errors", "all": "everything that fails"}[form["subject"]]
    if form["change"]:
        what = {"new": "newly failing ", "fixed": "fixed ", "both": "newly failing and fixed "}[form["change"]] + {"relvals": "RelVals", "unit_tests": "unit tests", "all": "RelVals and unit tests"}[form["subject"]]
    return f"{what} in {'' if form['tag'] else 'the newest build with results, '}{tag}" + (f", {' '.join(form['arch'])}" if form["arch"] else "")


# the build answered about last: session id -> its form, with the tag
last: dict[str, dict] = {}
