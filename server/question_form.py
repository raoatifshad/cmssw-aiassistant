"""Reads a PR/issue question into a form: the AI says what is asked, the code checks it. The AI never supplies a fact."""
from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass

from server.agent import LLM_SEED, parse_json_reply

MAX_QUESTION_CHARS = 300   # longer ones are pasted logs
MAX_ITEMS = 50
DEFAULTS = {"entity": "other", "operation": "list", "order": "newest", "limit": None, "state": None, "number": None,
            "author": None, "topic": None, "label": None, "period": None, "among": None, "follow_up": False}
_CHOICES = {"entity": {"pr", "issue", "both", "other"}, "operation": {"list", "count", "show", "fixes"}, "order": {"newest", "oldest"},
            "state": {None, "open", "closed", "merged"}}

PROMPT = """You read one message to a chatbot about CMSSW software builds and fill in a form. You never answer the message. People write quickly, with typos and broken grammar.
The chatbot stores GitHub pull requests (PRs) and issues, and the results of integration builds (IBs), RelVal workflows and unit tests.

entity: what the person wants to get back
  "pr", "issue", or "both": GitHub items. "both" when they name both kinds, ask if something (a workflow, a test, an error) was reported, or give a number without saying which kind
  "other": anything else: builds, test results, failures, warnings, why something fails, which PR broke something, PRs that are in a build, greetings
operation:
  "list": items, newest first; also "is there an issue about ..." and "the latest PR"
  "count": how many
  "show": one item named by its number (its status, author, title, files, content)
  "fixes": the PR that fixes an issue named by its number
  "show me the PR" without a number is "show" with number null
order: "oldest" when they ask for the oldest or first ones, else "newest"
amount: "one" when they want only the single newest or oldest item, a number when they name one, else "several"
state: "open", "closed" or "merged" ("went in", "landed") when the message asks for it anywhere, else null
number: the PR or issue number, else null. A workflow number such as 12.5 is a topic, not a number
author: the GitHub name of the person whose items are asked for, else null
topic: what the items must be about, in the person's words without filler such as "problem" or "workflow", else null.
  Words that only say where the chatbot keeps its items are not a topic
period: "today", "yesterday", "this week", "last week", "this month", "last month", "last N days", "YYYY-MM" or "YYYY", when they name a time, else null
other_condition: true when they ask for something the fields above can't say: labels, comments, reviewers, signatures, changed or touched files, a release such as 14_0,
  an exact day, a backport, a ranking such as "who has the most", else false
follow_up: true when the message can't be understood without the messages before it ("it", "that PR", "the second one", "and the closed ones?"), else false

Examples:
"newest issue on the muon chambers" -> {"entity":"issue","operation":"list","order":"newest","amount":"one","state":null,"number":null,"author":null,"topic":"muon chambers","period":null,"other_condition":false,"follow_up":false}
"was the crash in 11.2 ever reported?" -> {"entity":"both","operation":"list","order":"newest","amount":"several","state":null,"number":null,"author":null,"topic":"11.2","period":null,"other_condition":false,"follow_up":false}
"how many PRs did someuser merge in the last 3 days" -> {"entity":"pr","operation":"count","order":"newest","amount":"several","state":"merged","number":null,"author":"someuser","topic":null,"period":"last 3 days","other_condition":false,"follow_up":false}
Reply with exactly one JSON object with these eleven fields."""


FOLLOW_UP_PROMPT = """A chatbot about GitHub pull requests (PRs) and issues answered a question. You get how that question was read, the items it showed, and the person's next message.
You never answer the message. Say how it continues the conversation. People write quickly, with typos and broken grammar.

about:
  "list": the same list or count with something changed, or counted ("only the open ones", "and last week?", "what about issues?", "how many?", "show 3 of them")
  "shown": a selection from the items that were shown ("which of those are open?")
  "item": one item that was shown ("who wrote it?", "the second one", "is it merged?")
  "new": a complete question of its own, about anything
place: for "item" its position in the items, 1 for the first or the only one, -1 for the last; null when it isn't clear which
change: for "list" and "shown" only the fields the message changes, else {}. Fields: entity ("pr", "issue", "both"), operation ("list", "count"), order ("newest", "oldest"),
  amount ("one", "several" or a number), state ("open", "closed", "merged"), author, topic, period ("today", "yesterday", "this week", "last week", "this month", "last month", "last N days", "YYYY-MM", "YYYY")
other_condition: true when it asks for a condition these fields can't say, such as labels, comments, reviewers or files, else false

Example, after a list of closed issues about muons: "and those by someuser?" -> {"about":"list","place":null,"change":{"author":"someuser"},"other_condition":false}
Reply with exactly one JSON object with these four fields."""


@dataclass(frozen=True)
class Reading:
    """kind: 'form' (answer from it), 'ask' (something is missing), 'question' (written out in full), 'other' (not for the form), 'rejected' (failed a check), 'no_reply'."""
    kind: str
    form: dict | None = None
    reason: str = ""
    ask: str = ""
    question: str = ""


_PR_RE = re.compile(r"\b(?:prs?|pull\s*req\w*|mrs?|merge\s+requests?)\b|/pull/", re.IGNORECASE)
_ISSUE_RE = re.compile(r"\b(?:issues?|tickets?|bug\s+reports?)\b|/issues/", re.IGNORECASE)
_NOT_HERE_RE = re.compile(r"\bcmsdist\b|\bCMSSW_\d\w*|\bIBs?\b|\bintegration\s+builds?\b", re.IGNORECASE)
_OTHER_CONDITION_RE = re.compile(
    r"\b(?:labels|comment\w*|discuss\w*|review\w*|approv\w*|sign(?:ed|atures?|off)|backport\w*|touch\w*|files?|branch\w*|updated|waiting|stuck|longest|most(?!\s+recent)|per|than|since|between|weekend|each|average|in\s+(?:the|its|their)\s+(?:title|description|body)|linked|exception\s+of\s+category)\b"
    r"|\b(?:chang|modif|work|edit)\w*\s+(?:\w+\s+){0,3}\w+/\w+|\b\w+\.(?:cc|h|py|xml|cpp|cu)\b|(?<![\d_])\d{1,2}_\d{1,2}(?:_X)?\b|\b20\d\d-\d\d-\d\d\b|\w/\w+/?\w*\.(?:cc|h|py)\b", re.IGNORECASE)
_LABEL_AFTER_RE = re.compile(r"\blabel(?:l?ed)?\s+(?:with\s+|as\s+|called\s+|is\s+)?[\"'`]?([a-z][\w-]+)", re.IGNORECASE)
_LABEL_BEFORE_RE = re.compile(r"\b([a-z][\w-]+)[\"'`]?\s+label\b", re.IGNORECASE)
_NO_LABEL = {"the", "a", "any", "this", "that", "with", "no", "which", "what", "and", "or", "still", "by", "in"}
# asked about one item, but not on its card
_NOT_ON_CARD_RE = re.compile(
    r"\b(?:sa(?:y|id)(?=\s+(?:in|on|about))|ask(?:ed)?|answer\w*|repl\w+|mention\w*|refer\w*|relat\w+|build|tests?|tested|testing|original|modif\w*|summar\w+|explain|anything|any|follow\w*|block\w*|depend\w*|conflict\w*)\b|\w+/\w+(?<!cms-sw/cmssw)", re.IGNORECASE)
_PERSON_RE = re.compile(r"\bby\s+@?([a-z][\w-]{3,})\W*$|\bdid\s+@?([a-z][\w-]{3,})\s+(?:open|merge|create|file|write)\b", re.IGNORECASE)
_NOT_A_TOPIC = frozenset("this that these those it them any anything something everything github cmssw cms pull pr prs issue issues ticket tickets".split())
_PLACE_RE = re.compile(r"\b(?:in|from|of|inside)\s+(?:the|your|our|this)\s+(?:\w+\s+)?$", re.IGNORECASE)
_PLACES = {"database", "db", "data", "graph", "records", "system", "storage"}
_PERIOD_RE = re.compile(r"today|yesterday|(?:this|last)\s(?:week|month|year)|last\s(\d{1,3})\sdays|(20\d\d)(?:-(0[1-9]|1[0-2]))?")
_PLURAL_RE, _SINGULAR_RE = re.compile(r"\b(?:prs|issues|requests|tickets)\b", re.IGNORECASE), re.compile(r"\b(?:pr|issue|request|ticket|one)\b", re.IGNORECASE)
_NUMBER_WORDS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
_REFERS_BACK_RE = re.compile(
    r"^\s*(?:and|(?:what|how)\s+about)\b|\b(?:first|second|third|fourth|fifth|last|other)\s+one\b|\b(?:these|those|this|that)\s+(?:prs?|issues?|requests?|ones?|failures?|errors?|exceptions?|crash|problems?|tests?|workflows?)\b"
    r"|\b(?:for|about|with|of|to|on|is|was|did|does|has|fixed|wrote|like)\s+(?:it|this|that|them|these|those)\b(?!\s+(?:there|week|month|year))|\bit\s*[?.!]*$", re.IGNORECASE)
_POINTS_BACK_RE = re.compile(r"\b(?:these|those|this|that)\s+(?:failures?|errors?|exceptions?|crash(?:es)?|problems?|tests?|workflows?|builds?|one)\b|\bthe\s+(?:newer|older|other)\s+one\b|\bfail\w*\s+when\b", re.IGNORECASE)
_GENERIC = frozenset("failure failures failing error errors problem problems test tests build builds crash crashes bug bugs issue issues".split())
_LOOSE_REFERENCE_RE = re.compile(r"\b(?:it|its|them|these|those|ones|th(?:is|at)(?!\s+(?:week|month|year)))\b", re.IGNORECASE)
_ORDER_RE = re.compile(r"\b(?:newest|latest|last|lates|recent\w*|oldest|first|earliest|new)\b", re.IGNORECASE)
_COUNT_RE = re.compile(r"\b(?:many|how\s+much|number\s+of(?!\s+(?:it|the|that)\b)|count\w*|total|amount\s+of)\b", re.IGNORECASE)
_REPORTED_RE = re.compile(r"\b(?:report\w*|complain\w*|github|merg\w*|fix\w*|filed|raised)\b|#\d", re.IGNORECASE)
# words about test results: a follow-up with them is about the build, not about GitHub items
_TEST_WORDS_RE = re.compile(r"\b(?:das|known|relvals?|workflows?|unit|tests?|builds?|ibs?|failures?|failing|errors?|passed|exit\s*codes?)\b", re.IGNORECASE)
_CAUSE_RE = re.compile(r"\b(?:broke|breaks?|broken|caus\w+|responsible|introduc\w+|expos\w+|triggered\s+by|culprit|blame)\b", re.IGNORECASE)
_ACTION_RE = re.compile(r"^\W*(?:(?:please|pls|can|could|would|will|you|just|now)\W+)*(?:close|reopen|open|merge|approve|delete|remove|create|file|submit|assign|revert|comment|label|fix|update|edit|test|retest|run|start|stop)\s", re.IGNORECASE)
_STATE_WORDS = {"open": r"open|unresolved|pending|active|unmerged|still|left", "closed": r"clos|resolved|solved|done|finished", "merged": r"merg|land|integrated|(?:went|gone|got|go)\s+in"}
_WORD_RE = re.compile(r"[A-Za-z0-9_.:+-]*[A-Za-z0-9_]")


def _stem(word: str) -> str:
    """Only plural endings: 'tracker' and 'tracking' are different things."""
    word = word.lower()
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _refers_back(question: str) -> bool:
    """"which ones?" refers back; "are there open PRs, and which ones?" names what it means itself."""
    if _REFERS_BACK_RE.search(question):
        return True
    loose = _LOOSE_REFERENCE_RE.search(question)
    return bool(loose) and not (_PR_RE.search(question[:loose.start()]) or _ISSUE_RE.search(question[:loose.start()]))


def _in_question(words: str, question: str) -> bool:
    """Every word is in the question, also as singular/plural or with a small typo."""
    asked = {_stem(w) for part in _WORD_RE.findall(question) for w in (part, *re.split(r"[-:+]+", part)) if w}
    wanted = [_stem(w) for w in _WORD_RE.findall(words)]
    return bool(wanted) and all(
        w in asked or (len(w) >= 5 and w.isalpha() and difflib.get_close_matches(w, [a for a in asked if a.isalpha()], 1, 0.85)) for w in wanted)


def _numbers(question: str) -> set[int]:
    return {int(n) for n in re.findall(r"(?<![\d.])\d{1,6}(?![\d]|\.\d)", question)} | {n for w, n in _NUMBER_WORDS.items() if re.search(rf"\b{w}\b", question, re.IGNORECASE)}


def _unused_names(form: dict, question: str) -> list[str]:
    """Names and numbers in the question that the form doesn't use: the AI left out what was asked about."""
    used = " ".join(str(form.get(k) or "") for k in ("topic", "author", "label", "period", "number", "limit")).lower()
    names = re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w]|\.\d)|[A-Za-z]\w*(?:::\w+)+|\b[A-Za-z]+_\w+|\b[A-Za-z]+[a-z][A-Z]\w+|\b[A-Za-z]{2,}\d+[A-Za-z\d]*\b|\"[^\"]+\"", question)
    # the word right after "about": "issues about database ann wrote"
    names += [w for w in re.findall(r"\b(?:about|regarding|mentioning|concerning|on\s+the\s+topic\s+of)\s+(?:the\s+)?([a-z][\w+-]{2,})", question, re.IGNORECASE)
              if w.lower() not in _NOT_A_TOPIC]
    names += [next(filter(None, m.groups())) for m in _PERSON_RE.finditer(question)]
    return [n for n in names if n.strip('"').lower() not in used and n.lower() not in ("github", "anyone", "anybody", "someone", "they")]


def _only_a_place(topic: str, question: str) -> bool:
    """'the latest PR in the database': where the items are kept."""
    return topic.lower() in _PLACES and all(_PLACE_RE.search(question[:m.start()]) for m in re.finditer(re.escape(topic), question, re.IGNORECASE))


def _stated(question: str) -> str | None:
    """The one state the question names plainly ("open" is also what a person does: "did she open an issue")."""
    states = {s for s in ("open", "closed", "merged") if re.search(rf"\b{s}\b", question, re.IGNORECASE)}
    if re.search(r"\b(?:went|gone|got)\s+in\b|\blanded\b", question, re.IGNORECASE):
        states.add("merged")
    if "open" in states and re.search(r"\b(?:did|does|do|who|to|can|will|should)\s+(?:\S+\s+){0,2}open\b", question, re.IGNORECASE):
        states.discard("open")
    return states.pop() if len(states) == 1 else None


def _label(question: str) -> tuple[str | None, bool]:
    """(the label named, whether a label is spoken of at all); read by the code, the AI takes it for a topic."""
    names = [n for n in _LABEL_AFTER_RE.findall(question) + _LABEL_BEFORE_RE.findall(question) if n.lower() not in _NO_LABEL]
    return (names[0] if len(names) == 1 else None), bool(re.search(r"\blabel", question, re.IGNORECASE))


def _first_kind(question: str) -> str | None:
    """The kind named first: "open PRs ... so I can link one in a ticket" asks for PRs."""
    pr, issue = _PR_RE.search(question), _ISSUE_RE.search(question)
    if pr and issue:
        return "pr" if pr.start() < issue.start() else "issue"
    return "pr" if pr else "issue" if issue else None


def _says_state(state: str, question: str) -> bool:
    return bool(re.search(rf"\b(?:{_STATE_WORDS[state]})", question, re.IGNORECASE))


_MONTHS = "january february march april may june july august september october november december".split()


def _says_period(period: str, question: str) -> bool:
    """The period's own words are in the question: "recently" is not "this week"."""
    question = question.lower()
    if "-" in period:
        month = _MONTHS[int(period[5:]) - 1]
        return period in question or bool(re.search(rf"\b(?:{month}|{month[:3]})\b", question))
    if period.isdigit():
        return period in question
    return bool(re.search(r"\b(?:days?|weeks?)\b", question)) if period.endswith("days") else period.split()[-1] in question


def _take_values(form: dict, amount, question: str) -> tuple[str, int | None]:
    """Puts limit, author, topic and period in their final form. Returns (what is wrong, the amount asked for)."""
    numbers = _numbers(question)
    amount = str(amount).lower()
    amount = _NUMBER_WORDS.get(amount) or (int(amount) if amount.isdigit() else None)
    if amount == 1 and not _ORDER_RE.search(question):
        amount = None   # "is there a ticket on ..." asks for all of them
    if amount == 1 and _PLURAL_RE.search(question) and not _SINGULAR_RE.search(question):
        amount = None
    if amount and amount > 1 and amount not in numbers:
        return f"amount: {amount}", amount
    form["limit"] = min(amount, MAX_ITEMS) if amount and form.get("operation") != "count" else None
    if form.get("state") and not _says_state(form["state"], question):
        return f"state: {form['state']!r}", amount
    for name in ("author", "topic", "period"):
        if form.get(name) is not None and not isinstance(form[name], str):
            return f"{name}: {form[name]!r}", amount
    if form.get("author"):
        form["author"] = form["author"].lstrip("@")
        if not re.search(rf"(?<![\w-]){re.escape(form['author'])}(?![\w-])", question, re.IGNORECASE):
            return f"author: {form['author']!r}", amount
    if form.get("topic"):
        form["topic"] = re.sub(r"^(?:workflows?|wfs?|relvals?)\s+(?=\d)|[-\s](?:related|stuff|things?|problems?)$|\s+(?:in|for|of|on)\s+(?:the\s+)?(?:cmssw|github)\b.*$", "", form["topic"], flags=re.IGNORECASE)
        form["topic"] = form["topic"].strip(" \"'`?.").removesuffix("()")
        sender = re.search(r"\bfrom\s+@?([\w-]+)\W*$", question)
        if sender and sender.group(1) == form["topic"] and not form.get("author"):
            form["author"], form["topic"] = form["topic"], None
        if not form["topic"] or _only_a_place(form["topic"], question):
            form["topic"] = None
        elif not _in_question(form["topic"], question):
            return f"topic: {form['topic']!r}", amount
    if form.get("period"):
        form["period"] = " ".join(form["period"].lower().split())
        named = re.fullmatch(r"([a-z]+)\s+(20\d\d)|(20\d\d)\s+([a-z]+)", form["period"])
        month = next((m for m in _MONTHS if named and (named.group(1) or named.group(4) or "")[:3] == m[:3]), None)
        if month:   # "october 2026" is 2026-10
            form["period"] = f"{named.group(2) or named.group(3)}-{_MONTHS.index(month) + 1:02d}"
        match = _PERIOD_RE.fullmatch(form["period"])
        if not match or not _says_period(form["period"], question) or any(int(n) not in numbers for n in (match.group(1), match.group(2)) if n):
            return f"period: {form['period']!r}", amount
    return "", amount


def check(reply: dict | None, question: str) -> Reading:
    """The form if every value is allowed and comes from the question."""
    if not isinstance(reply, dict):
        return Reading("no_reply", reason="no readable reply")
    form = {k: reply.get(k, default) for k, default in DEFAULTS.items() if k != "limit"}
    form = {k: (None if isinstance(v, str) and v.strip().lower() in ("", "null", "none") else v.strip() if isinstance(v, str) else v) for k, v in form.items()}
    form["operation"], form["order"] = form["operation"] or "list", form["order"] or "newest"
    if form["follow_up"] is True:
        return Reading("other", reason="follow-up")
    if form["entity"] == "other" or _NOT_HERE_RE.search(question):
        return Reading("other", reason="not about PRs or issues")
    link = re.search(r"github\.com/cms-sw/cmssw/(?:pull|issues)/(\d+)", question)
    if link and not form["number"]:
        form["number"], form["operation"], form["topic"] = int(link.group(1)), "show", None
    label, says_label = _label(question)
    if reply.get("other_condition") is True and not label or _OTHER_CONDITION_RE.search(question) or says_label and not label:
        return Reading("other", reason="a condition the form doesn't have")
    if label:
        form["label"] = label
        topic = str(form["topic"] or "").lower()
        form["topic"] = None if not topic or label.lower() in topic or "label" in topic else form["topic"]
    for name, allowed in _CHOICES.items():
        if form[name] not in list(allowed):
            return Reading("rejected", reason=f"{name}: {form[name]!r}")

    says_pr, says_issue = bool(_PR_RE.search(question)), bool(_ISSUE_RE.search(question))
    if _CAUSE_RE.search(question):
        return Reading("other", reason="asks for a cause")
    if _ACTION_RE.search(question) and not _PLURAL_RE.search(question):   # "open issues ..." is a list
        return Reading("other", reason="asks to do something")
    if form["operation"] == "show" and form["number"] is None and (form["topic"] or form["author"] or _ORDER_RE.search(question)):
        form["operation"] = "list"
        reply = {**reply, "amount": reply.get("amount") if _ORDER_RE.search(question) else "several"}
    if form["operation"] == "list" and form["number"] is not None and not form["topic"]:
        form["operation"] = "show"
    if form["operation"] == "show" and form["number"] is not None and _NOT_ON_CARD_RE.search(re.sub(r"https?://\S+", " ", question)):
        return Reading("other", reason="more than the card shows")
    asked_item = re.fullmatch(r"(?:issue|pr|pull\s+request)\s*#?\s*(\d{3,6})", str(form["topic"] or "").strip(), re.IGNORECASE)
    if asked_item and form["number"] is None:
        form["number"], form["topic"], form["operation"] = int(asked_item.group(1)), None, "show"
    if form["operation"] == "show" and form["number"] is not None and re.search(r"\b(?:fix(?:e[sd]|ing)?|solve[sd]?|resolve[sd]?)\b", question, re.IGNORECASE):
        form["operation"] = "fixes"
    if form["operation"] in ("list", "count"):
        if not (says_pr or says_issue or _REPORTED_RE.search(question)):
            return Reading("other", reason="doesn't ask for PRs or issues")
        if not says_pr and not says_issue and not form["author"] and (not form["topic"] or re.search(r"\bmerg", question, re.IGNORECASE)):
            return Reading("other", reason="names neither PRs nor issues")   # "was the ... update merged?" can be in another repository
        form["operation"] = "count" if _COUNT_RE.search(question) else "list"
        form["state"] = _stated(question) if form["state"] in (None, "open") and re.search(r"\bopen\b", question, re.IGNORECASE) else form["state"] or _stated(question)
    if form["operation"] == "fixes":
        form["entity"] = "pr"
    elif not says_pr and not says_issue and (form["state"] != "merged" or form["operation"] == "show"):
        form["entity"] = "both"
    elif form["entity"] == "both" and says_pr != says_issue:
        form["entity"] = "pr" if says_pr else "issue"
    elif form["entity"] != "both" and (says_pr or says_issue) and form["entity"] != _first_kind(question):
        return Reading("rejected", reason=f"entity: {form['entity']!r}")
    if form["state"] == "merged" and form["entity"] == "issue":
        return Reading("rejected", reason="merged issue")

    numbers = _numbers(question)
    workflows = re.findall(r"(?<![\w.])\d{1,8}\.\d{1,7}(?![\w]|\.\d)", question)
    if len(workflows) == 1 and not form["topic"] and form["number"] is None and form["operation"] != "fixes":
        form["topic"] = workflows[0]   # the only thing it can be about
        if form["operation"] == "show":
            form["operation"], reply = "list", {**reply, "amount": "several"}
    if form["operation"] in ("show", "fixes"):
        if form["number"] is None and _refers_back(question):
            return Reading("other", reason="follow-up")
        if form["number"] is None and (_unused_names(form, question) or form["topic"] or form["author"]):
            return Reading("rejected", reason="no number, but something else is named")
        if form["number"] is None and (form["operation"] == "show" and not re.search(r"\b(?:the|an?)\s+(?:pr|issue|pull\s+request|ticket)\b", question, re.IGNORECASE) or re.match(r"\W*(?:which|what|who)\b", question, re.IGNORECASE)):
            return Reading("other", reason="doesn't name one item")
        if form["number"] is None:
            if re.search(r"\b(?:that|which|for|about|with)\b", question, re.IGNORECASE):
                return Reading("other", reason="describes the item")
            kind = "issue" if form["operation"] == "fixes" or form["entity"] == "issue" else "PR" if form["entity"] == "pr" else "PR or issue"
            return Reading("ask", form={**DEFAULTS, **form, "limit": None}, reason="number", ask=f"Which {kind} number do you mean?")
        number = str(form["number"]).lstrip("#")
        if not number.isdigit() or int(number) not in numbers:
            return Reading("rejected", reason=f"number: {form['number']!r}")
        return Reading("form", form={**DEFAULTS, "entity": form["entity"], "operation": form["operation"], "number": int(number)})
    if form["number"] is not None:
        return Reading("rejected", reason="number without show or fixes")

    problem, amount = _take_values(form, reply.get("amount"), question)
    if problem:
        return Reading("rejected", reason=problem)
    if not form["topic"] and not form["author"] and _refers_back(question):
        return Reading("other", reason="follow-up")
    topic = form["topic"] or ""
    if topic and all(w in _GENERIC for w in topic.lower().split()) or _POINTS_BACK_RE.search(question):
        return Reading("other", reason="the topic was said before")
    if len(topic.split()) > 8 or re.search(r"\bor\b|[:;`\[\]{}](?!:|(?<=::)\w)(?<!::)|^an\s+exception", topic, re.IGNORECASE) or len(topic.split()) > 1 and re.search(
            r"(?<![\w.])\d{2,8}\.\d{1,4}(?![\w.])", re.sub(r"\b(?:root|python|geant4|gcc|clang|cuda|rocm|pythia|version)\s*[\d.]+", " ", topic, flags=re.IGNORECASE)):
        return Reading("other", reason="an error text, a workflow, or several topics")
    bare = form["operation"] == "list" and not any(form[k] for k in ("topic", "author", "label", "period"))
    if bare and not _ORDER_RE.search(question) and (not _PLURAL_RE.search(question) or re.search(r"\b(?:related|builds?|that|known)\b", question, re.IGNORECASE)):
        return Reading("other", reason="says too little on its own")   # "is there an issue?" is about what was said before
    unused = _unused_names({**form, "limit": amount}, question)
    if unused:
        return Reading("rejected", reason=f"not used: {', '.join(unused)}")
    return Reading("form", form={**DEFAULTS, **form})


_ITEM_WORD_RE = re.compile(
    r"\bthe\s+(?:pr|issue)\b|\b(?:(?:the|this|that)\s+)?(?:first|second|third|fourth|fifth|last|\d+(?:st|nd|rd|th))\s+(?:one|pr|issue)\b|\b(?:this|that)\s+(?:one|pr|issue)\b|\bit\b|\b(?:this|that)\b", re.IGNORECASE)
_PLACES_SAID = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "last": -1}


def _place(message: str) -> int | None:
    match = re.search(r"\b(first|second|third|fourth|fifth|last|(\d{1,2})(?:st|nd|rd|th))\s+(?:one|pr|issue)\b", message, re.IGNORECASE)
    return None if not match else int(match.group(2)) if match.group(2) else _PLACES_SAID[match.group(1).lower()]


def _only_one_shown(message: str, before: dict) -> int | None:
    """"is the issue closed?" when one issue was shown."""
    said = re.search(r"\bthe\s+(pr|issue)\b", message, re.IGNORECASE)
    places = [i for i, (kind, _) in enumerate(before["items"], 1) if said and kind.lower() == said.group(1).lower()]
    return places[0] if len(places) == 1 else None


def check_follow_up(reply: dict | None, message: str, before: dict) -> Reading:
    """The earlier form with the message's changes, or the message with the item's number written in."""
    if not isinstance(reply, dict):
        return Reading("no_reply", reason="no readable reply")
    about, change = reply.get("about"), reply.get("change") or {}
    place = _place(message) or _only_one_shown(message, before)
    if place:
        about, reply = "item", {**reply, "place": place}
    if about == "item":
        place, items = reply.get("place"), before["items"]
        place = 1 if len(items) == 1 else place
        if not isinstance(place, int) or not (1 <= place <= len(items) or place == -1 and items):
            return Reading("other", reason="unclear which item")
        kind, number = items[place - 1 if place > 0 else -1]
        written, n = _ITEM_WORD_RE.subn(f"{kind} {number}", message, count=1)
        if _unused_names({}, message) or not n and len(message.split()) > 3:
            return Reading("other", reason="names something of its own")
        return Reading("question", question=written if n else f"{kind} {number}: {message}")
    if about == "new" and change and _refers_back(message):
        about = "list"
    if about not in ("list", "shown") or not isinstance(change, dict):
        return Reading("other", reason="a new question")
    if reply.get("other_condition") is True or _NOT_HERE_RE.search(message) or _OTHER_CONDITION_RE.search(message) or _label(message)[1] or _TEST_WORDS_RE.search(message):
        return Reading("other", reason="a condition the form doesn't have")
    earlier = before["form"]
    if earlier["operation"] not in ("list", "count"):
        return Reading("other", reason="no list before")
    change = {k: v for k, v in change.items() if k in (*DEFAULTS, "amount") and k not in ("limit", "number", "follow_up") and v not in (None, "", "null") and v != earlier.get(k)}
    if change.get("state") in _STATE_WORDS and not _says_state(change["state"], message):
        del change["state"]   # not said, so not changed
    if earlier["author"] and not earlier["topic"] and "topic" in change and "author" not in change:
        change["author"] = change.pop("topic")   # "what about someuser?" after someone's items
    for name, allowed in _CHOICES.items():
        if name in change and (change[name] not in list(allowed) or change[name] == "other"):
            return Reading("rejected", reason=f"{name}: {change[name]!r}")
    says_pr, says_issue = bool(_PR_RE.search(message)), bool(_ISSUE_RE.search(message))
    if says_pr != says_issue:
        change["entity"] = "pr" if says_pr else "issue"
    elif not says_pr:
        change.pop("entity", None)
    if _COUNT_RE.search(message):
        change["operation"] = "count"
    elif earlier["operation"] == "count" and re.search(r"\b(?:which|list|show|give|see)\b", message, re.IGNORECASE):
        change["operation"] = "list"
    else:
        change.pop("operation", None)
    if about == "shown" and not before["items"]:
        about = "list"
    amount = change.pop("amount", None)
    single = re.search(r"\b(newest|latest|last|oldest|first)\s+one\b", message, re.IGNORECASE)
    if single:   # "show the newest one"
        amount, change["order"] = 1, "oldest" if single.group(1).lower() in ("oldest", "first") else "newest"
    if str(amount).isdigit() and int(amount) not in _numbers(message):
        amount = None
    taken = {"operation": "list", **change}
    problem, amount = _take_values(taken, amount, message)
    if problem:
        return Reading("rejected", reason=problem)
    form = {**earlier, **{k: taken[k] for k in change}}
    if amount or "order" in change:
        form["limit"] = taken["limit"]
    elif about == "list" and change.get("entity") != earlier["entity"] and earlier["limit"] != 1:
        form["limit"] = None
    if form["operation"] == "count":
        form["limit"] = None
    if form["entity"] == "issue" and form["state"] == "merged":
        form["state"] = None
    if about == "shown":
        form["among"], form["limit"] = [int(number) for _, number in before["items"]], taken["limit"] if amount else None
    unused = _unused_names({**form, "limit": amount}, message)
    if unused:
        return Reading("rejected", reason=f"not used: {', '.join(unused)}")
    if form == earlier:
        return Reading("other", reason="nothing changed")
    return Reading("form", form=form)


def _ask(client, model: str, system: str, user: str, timeout: float) -> dict | None:
    """One call, repeated once after a quick server error."""
    started = time.monotonic()
    for last_try in (False, True):
        try:
            response = client.with_options(timeout=timeout).chat.completions.create(
                model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=0, seed=LLM_SEED, reasoning_effort="low")
            return parse_json_reply(response.choices[0].message.content)
        except Exception:
            if last_try or time.monotonic() - started > 1:
                raise
    return None


def may_follow_up(message: str) -> bool:
    return _refers_back(message) or len(message.split()) <= 6


def ruled_out(question: str) -> str:
    """Why the form can't be used, whatever the AI would say; then nobody waits for it."""
    if "\n" in question.strip() or len(question) > MAX_QUESTION_CHARS:
        return "pasted text"
    if not (_PR_RE.search(question) or _ISSUE_RE.search(question) or _REPORTED_RE.search(question) or re.search(r"(?<![\w.-])\d{4,6}(?![\w-]|\.\d)", question)):
        return "not about PRs or issues"
    label, says_label = _label(question)
    if _NOT_HERE_RE.search(question) or _OTHER_CONDITION_RE.search(question) or says_label and not label:
        return "a condition the form doesn't have"
    if _CAUSE_RE.search(question) or _ACTION_RE.search(question) and not _PLURAL_RE.search(question):
        return "asks for a cause or an action"
    if re.search(r"\bmean\w*\b|\bstand\s+for\b|\bexit\s*codes?\b|\bwho\s+(?:merged|approved|reviewed|signed)\b", question, re.IGNORECASE):
        return "a meaning, an exit code or who merged"
    return ""


def read(client, model: str, question: str, timeout: float = 3.0) -> Reading:
    """One short AI call; any failure means the form isn't used."""
    reason = ruled_out(question)
    if reason:
        return Reading("other", reason=reason)
    try:
        return check(_ask(client, model, PROMPT, question, timeout), question)
    except Exception as exc:
        return Reading("no_reply", reason=type(exc).__name__)


def read_follow_up(client, model: str, message: str, before: dict, timeout: float = 3.0) -> Reading:
    items = ", ".join(f"{place}. {kind} #{number}" for place, (kind, number) in enumerate(before["items"], 1)) or "none"
    said = {k: v for k, v in before["form"].items() if v not in (None, False)}
    try:
        return check_follow_up(_ask(client, model, FOLLOW_UP_PROMPT, f"Read as: {json.dumps(said)}\nItems shown: {items}\nNext message: {message}", timeout), message, before)
    except Exception as exc:
        return Reading("no_reply", reason=type(exc).__name__)


def read_continued(client, model: str, message: str, before: dict) -> Reading:
    """A message after an answer of the form: a follow-up, or a question of its own."""
    if _COUNT_RE.search(message) and len(message.split()) <= 5 and before["form"]["operation"] == "list" and not (
            _PR_RE.search(message) or _ISSUE_RE.search(message) or _stated(message) or _unused_names({}, message)) and re.search(r"\b(?:there|them|many|total)\s*[?.!]*$", message, re.IGNORECASE):
        return Reading("form", form={**before["form"], "operation": "count", "limit": None})
    if may_follow_up(message):
        reading = read_follow_up(client, model, message, before)
        if reading.kind in ("form", "question", "no_reply", "rejected"):
            return reading
    reading = read(client, model, message)
    names_kind = bool(_PR_RE.search(message) or _ISSUE_RE.search(message))
    if reading.kind in ("form", "other") and _TEST_WORDS_RE.search(message) and not names_kind:
        return Reading("other", reason="about test results")
    if reading.kind == "form" and (not names_kind or len(message.split()) <= 3) and not any(reading.form[k] for k in ("number", "author", "topic", "label")):
        if before["form"]["operation"] not in ("list", "count"):
            return Reading("other", reason="unclear")
        changed = {k: v for k, v in reading.form.items() if v != DEFAULTS[k] and (k != "entity" or names_kind)}   # "how many are there?" names nothing of its own
        return Reading("form", form={**before["form"], **changed, "limit": reading.form["limit"]})
    if reading.reason == "follow-up" and len(message.split()) <= 4 and bool(_PR_RE.search(message)) != bool(_ISSUE_RE.search(message)):
        return check_follow_up({"about": "list", "change": {}}, message, before)   # "what about PRs?"
    return reading


# what the form answered last: session id -> {"form", "items": [(kind, number), ...]}
last: dict[str, dict] = {}
# what the chat asked back: session id -> the form that misses a number
pending: dict[str, dict] = {}


def ask_back(session_id: str, reading: Reading) -> str:
    pending[session_id] = reading.form
    return reading.ask


def complete(session_id: str, message: str) -> Reading | None:
    """The waiting form with the number from this reply; None when the message is something else, which also ends the waiting."""
    form = pending.pop(session_id, None)
    match = re.fullmatch(r"\s*(?:(?:it'?s|i\s+mean|the)\s+)?(?:(?:pr|issue|number|pull\s+request)\s*)*#?\s*(\d{1,6})\s*[.!]*\s*", message, re.IGNORECASE)
    return Reading("form", form={**DEFAULTS, "entity": form["entity"], "operation": form["operation"], "number": int(match.group(1))}) if form and match else None


def describe(form: dict) -> str:
    """How the question was understood, in a few words."""
    one = form["limit"] == 1
    kind = {"pr": "PR" if one else "PRs", "issue": "issue" if one else "issues", "both": "PR or issue" if one else "PRs and issues"}[form["entity"]]
    if form["operation"] == "show":
        return f"{kind.replace('PRs', 'PR').replace('issues', 'issue').replace(' and ', ' or ')} #{form['number']}"
    if form["operation"] == "fixes":
        return f"PRs that fix issue #{form['number']}"
    words = ["number of" if form["operation"] == "count" else f"{form['limit']} {form['order']}" if (form["limit"] or 1) > 1 else form["order"], form["state"] or "", kind,
             f"about \"{form['topic']}\"" if form["topic"] else "", f"by {form['author']}" if form["author"] else "", f"with the label {form['label']}" if form["label"] else "", f"({form['period']})" if form["period"] else "", "among those shown" if form.get("among") else ""]
    return " ".join(w for w in words if w)
