"""Reads a time period from a question, in code only and in CERN local time ("last week", "since Monday", ...).

Rolling periods end now: "last week" is the last 7 days, "last 3 days" the last 72 hours. Calendar
periods start at midnight: "this week" from Monday, "since Monday", "yesterday", a date. Any other
time word left in the question is reported as unread, so a caller can refuse to answer only part of it.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo

CERN = ZoneInfo("Europe/Zurich")
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10, "a": 1, "an": 1}
_N = r"(\d{1,3}|one|two|three|four|five|six|seven|ten|a|an)"
_DAY_RE = r"(mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"
_MONTH_RE = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?"
             r"|dec(?:ember)?)\b")
# "5.12" alone is a workflow number: a day.month date needs its year, or a slash
_DATE_RE = r"(20\d\d-\d\d-\d\d|\d{1,2}\.\d{1,2}\.20\d\d|\d{1,2}/\d{1,2}(?:/20\d\d)?|\d{1,2}\s+" + _MONTH_RE + r"|" + _MONTH_RE + r"\s+\d{1,2})"
# words that say something about time; whatever of them is not read leaves the period unread
_TIME_WORD_RE = re.compile(
    r"\b(?:yesterday|today|tonight|tomorrow|week|weeks|weekend|month|months|fortnight|year|days?|hours?|ago|since|until|till|"
    r"mon|tues?|wed|thu|thurs|fri|sat|sun|" + "|".join(_DAYS) + "|" + "|".join(m for m in _MONTHS if m != "may")
    + r"|jan|feb|apr|jun|jul|aug|sept?|oct|nov|dec)\b|\bmay\s+\d{1,2}\b|\b\d{1,2}\s+may\b"
    r"|\bbetween\s+(?=\d|" + _MONTH_RE + r")|\b20\d\d-\d\d-\d\d\b(?!-\d{4})", re.IGNORECASE)


@dataclass
class Period:
    start: dt.datetime
    end: dt.datetime
    words: str          # the words read, e.g. "last week"

    def label(self) -> str:
        fmt = "%Y-%m-%d" if self.start.time() == dt.time() and self.end.time() == dt.time() else "%Y-%m-%d %H:%M"
        end = self.end - dt.timedelta(days=1) if fmt == "%Y-%m-%d" else self.end
        if fmt == "%Y-%m-%d" and end.date() == self.start.date():
            return f"{self.start:%Y-%m-%d} (CERN time)"
        return f"{self.start:{fmt}} to {end:{fmt}} (CERN time)"


@dataclass
class Reading:
    period: Period | None
    unread: list[str]   # time words in the question the reader did not understand


def _number(word: str) -> int:
    return int(word) if word.isdigit() else _NUMBERS[word.lower()]


def _midnight(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(), CERN)


def _weekday(word: str) -> int:
    return next(i for i, d in enumerate(_DAYS) if d.startswith(word.lower()[:3]))


def _month(word: str) -> int:
    return next(i for i, m in enumerate(_MONTHS) if m.startswith(word.lower()[:3])) + 1


def _date(text: str, today: dt.date) -> dt.date | None:
    text = text.strip().lower()
    try:
        if re.fullmatch(r"20\d\d-\d\d-\d\d", text):
            return dt.date.fromisoformat(text)
        m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})(?:[./](20\d\d))?", text)
        if m:   # day.month, as written at CERN
            day, year_given = dt.date(int(m.group(3) or today.year), int(m.group(2)), int(m.group(1))), bool(m.group(3))
        else:
            m = re.fullmatch(r"(\d{1,2})\s+([a-z]+)|([a-z]+)\s+(\d{1,2})", text)
            if not m:
                return None
            d, mon = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
            day, year_given = dt.date(today.year, _month(mon), int(d)), False
        return day.replace(year=day.year - 1) if day > today and not year_given else day
    except (ValueError, StopIteration):
        return None


def _rules(now: dt.datetime):
    today = now.date()
    monday = today - dt.timedelta(days=today.weekday())
    tomorrow = _midnight(today + dt.timedelta(days=1))

    def since_weekday(m):
        day = today - dt.timedelta(days=(today.weekday() - _weekday(m.group(1))) % 7 or 7)   # on a Friday, "since Friday" is a week ago
        return _midnight(day), now

    def on_weekday(m):
        day = today - dt.timedelta(days=(today.weekday() - _weekday(m.group(1))) % 7 or 7)
        return _midnight(day), _midnight(day + dt.timedelta(days=1))

    def in_month(m):
        month = _month(m.group(1))
        year = int(m.group(2)) if m.group(2) else today.year - (month > today.month)
        start = dt.date(year, month, 1)
        nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
        return _midnight(start), min(_midnight(nxt), now)

    def one_date(m):
        day = _date(m.group(1), today)
        return (_midnight(day), _midnight(day + dt.timedelta(days=1))) if day else None

    def since_date(m):
        day = _date(m.group(1), today)
        return (_midnight(day), now) if day else None

    def between(m):
        a, b = _date(m.group(1), today), _date(m.group(4), today)
        return (_midnight(min(a, b)), _midnight(max(a, b) + dt.timedelta(days=1))) if a and b else None

    def ago(m):
        n, unit = _number(m.group(1)), m.group(2).lower()
        if unit == "day":
            day = today - dt.timedelta(days=n)
            return _midnight(day), _midnight(day + dt.timedelta(days=1))
        return now - dt.timedelta(days=7 * (n + 1)), now - dt.timedelta(days=7 * n)

    rolling = {"hour": dt.timedelta(hours=1), "day": dt.timedelta(days=1), "week": dt.timedelta(days=7), "month": dt.timedelta(days=30)}
    return [
        (r"\b(?:between|from)\s+" + _DATE_RE + r"\s+(?:and|to|until|till)\s+" + _DATE_RE, between),
        (r"\bsince\s+(?:last\s+)?" + _DAY_RE + r"\b", since_weekday),
        (r"\bsince\s+yesterday\b", lambda m: (_midnight(today - dt.timedelta(days=1)), now)),
        (r"\bsince\s+(?:on\s+)?" + _DATE_RE, since_date),
        (r"\b(?:in\s+)?(?:the\s+)?(?:last|past)\s+" + _N + r"\s+(hour|day|week|month)s?\b",
         lambda m: (now - _number(m.group(1)) * rolling[m.group(2).lower()], now)),
        (r"\b(?:in\s+)?(?:the\s+)?(?:last|past)\s+(hour|day|week|month)\b", lambda m: (now - rolling[m.group(1).lower()], now)),
        (r"\b" + _N + r"\s+(day|week)s?\s+ago\b", ago),
        (r"\bthis\s+week\b", lambda m: (_midnight(monday), now)),
        (r"\bthis\s+month\b", lambda m: (_midnight(today.replace(day=1)), now)),
        (r"\b(?:this\s+)?weekend\b", lambda m: (_midnight(monday + dt.timedelta(days=5 if today.weekday() >= 5 else -2)),
                                                min(_midnight(monday + dt.timedelta(days=7 if today.weekday() >= 5 else 0)), now))),
        (r"\byesterday\b", lambda m: (_midnight(today - dt.timedelta(days=1)), _midnight(today))),
        (r"\btoday\b", lambda m: (_midnight(today), tomorrow)),
        (r"\b(?:on\s+|last\s+)" + _DAY_RE + r"\b", on_weekday),
        (r"\b(?:in|during)\s+" + _MONTH_RE + r"(?:\s+(20\d\d))?\b", in_month),
        (r"\b(20\d\d-\d\d-\d\d)(?![\d-])", one_date),
        (r"\bon\s+" + _DATE_RE + r"(?![\d.-])", one_date),   # "7.5" alone is a workflow, not a date
    ]


def read(question: str, now: dt.datetime | None = None) -> Reading:
    """The period a question asks about, if any, and the time words it could not read."""
    now = (now or dt.datetime.now(CERN)).astimezone(CERN)
    for pattern, make in _rules(now):
        m = re.search(pattern, question, re.IGNORECASE)
        if not m:
            continue
        span = make(m)
        if not span:
            continue
        rest = question[:m.start()] + " " + question[m.end():]
        unread = [w.group(0) for w in _TIME_WORD_RE.finditer(rest)]
        return Reading(Period(span[0], span[1], m.group(0).strip()), unread)
    return Reading(None, [w.group(0) for w in _TIME_WORD_RE.finditer(question)])
