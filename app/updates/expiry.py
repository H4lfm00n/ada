"""When a staff update stops being shown (SLACK-UPDATES-SPEC section 3).

    nothing                                   -> 30 days after posting (default)
    "today only" / "tonight"                  -> end of that day
    "until Friday" / "until Dec 15" / "through 12/15" -> end of that day
    an event with a date ("workshop Thu 12/11 4pm")  -> end of the day after the event
    "permanent" / "pin"                       -> never

Everything is in the lab's time zone. An update is live through its `last_day` and gone from
midnight after it (`expires_at`), so "Expires Fri, Dec 12" always means "last shown on Dec 12".
A date that has already passed never expires an update instantly: it falls back to the default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

RULE_DEFAULT = "default"
RULE_TODAY = "today"
RULE_UNTIL = "until"
RULE_EVENT = "event"
RULE_PERMANENT = "permanent"
RULE_RENEWED = "renewed"

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}  # fmt: skip
_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}

PERMANENT_RE = re.compile(r"\b(?:permanent(?:ly)?|pin|pinned)\b", re.IGNORECASE)
TODAY_ONLY_RE = re.compile(r"\b(?:today only|only today|just today|tonight)\b", re.IGNORECASE)
UNTIL_BEFORE_RE = re.compile(
    r"\b(?:until|till|til|thru|through|ends?|ending)\b[\s,]*(?:the\s+)?(?:end\s+of\s+)?$",
    re.IGNORECASE,
)
NUMERIC_DATE_RE = re.compile(
    r"(?<![\d/])(1[0-2]|0?[1-9])/(3[01]|[12]\d|0?[1-9])(?:/(\d{4}|\d{2}))?(?![\d/])"
)
MONTH_DATE_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b"
    r"(?:,?\s+(\d{4}))?",
    re.IGNORECASE,
)
# Full weekday names, plus unambiguous short forms ("sat"/"sun" are ordinary words).
WEEKDAY_RE = re.compile(
    r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tues?|wed|thu(?:rs?)?|fri)\b\.?",
    re.IGNORECASE,
)
RELATIVE_RE = re.compile(r"\b(today|tomorrow)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Expiry:
    rule: str
    last_day: date | None  # None = never expires
    expires_at: datetime | None  # midnight after last_day, lab time zone; None = never

    @property
    def permanent(self) -> bool:
        return self.last_day is None


@dataclass(frozen=True, slots=True)
class DateMention:
    start: int
    end: int
    day: date
    explicit: bool  # a calendar date ("12/11", "Dec 11"), not a weekday or "today"


def end_of(day: date, tz: object) -> datetime:
    """Midnight after `day` in the lab's time zone: the moment the update disappears."""
    return datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)  # type: ignore[arg-type]


def _year_for(month: int, dom: int, posted: date) -> date | None:
    """A month/day without a year: this year, or next year if that's long past (Dec -> Jan)."""
    for year in (posted.year, posted.year + 1):
        try:
            d = date(year, month, dom)
        except ValueError:
            return None
        if d >= posted - timedelta(days=60):
            return d
    return None


def find_dates(text: str, posted: date) -> list[DateMention]:
    """Every date the text mentions, resolved against the posting day."""
    found: list[DateMention] = []
    for m in NUMERIC_DATE_RE.finditer(text):
        month, dom, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if year:
            y = int(year) + (2000 if len(year) == 2 else 0)
            try:
                d: date | None = date(y, month, dom)
            except ValueError:
                d = None
        else:
            d = _year_for(month, dom, posted)
        if d:
            found.append(DateMention(m.start(), m.end(), d, True))
    for m in MONTH_DATE_RE.finditer(text):
        month = _MONTHS[m.group(1).lower()[:3]]
        dom = int(m.group(2))
        if m.group(3):
            try:
                d = date(int(m.group(3)), month, dom)
            except ValueError:
                d = None
        else:
            d = _year_for(month, dom, posted)
        if d:
            found.append(DateMention(m.start(), m.end(), d, True))
    explicit = list(found)
    for m in WEEKDAY_RE.finditer(text):
        # "Thu 12/11" / "Thursday, Dec 11": the calendar date already says it.
        if any(abs(m.end() - e.start) <= 3 or abs(e.end - m.start()) <= 3 for e in explicit):
            continue
        wd = _WEEKDAYS[m.group(2).lower()[:3]]
        d = posted + timedelta(days=(wd - posted.weekday()) % 7)
        if m.group(1) and d.isocalendar()[:2] == posted.isocalendar()[:2]:
            d += timedelta(days=7)  # "next Thursday" = the one in the following week
        found.append(DateMention(m.start(), m.end(), d, False))
    for m in RELATIVE_RE.finditer(text):
        word = m.group(1).lower()
        found.append(
            DateMention(m.start(), m.end(), posted + timedelta(days=word == "tomorrow"), False)
        )
    return sorted(found, key=lambda x: x.start)


def parse_expiry(text: str, posted_at: datetime, default_days: int) -> Expiry:
    """The expiry an update's own words ask for (spec 3). `posted_at` must be tz-aware."""
    tz = posted_at.tzinfo
    posted = posted_at.date()

    def until(day: date, rule: str) -> Expiry:
        return Expiry(rule, day, end_of(day, tz))

    default = until(posted + timedelta(days=default_days), RULE_DEFAULT)
    if PERMANENT_RE.search(text):
        return Expiry(RULE_PERMANENT, None, None)
    if TODAY_ONLY_RE.search(text):
        return until(posted, RULE_TODAY)
    mentions = find_dates(text, posted)
    until_days = [
        m.day for m in mentions if UNTIL_BEFORE_RE.search(text[max(0, m.start - 20) : m.start])
    ]
    if until_days:
        day = max(until_days)
        return until(day, RULE_UNTIL) if day >= posted else default
    if mentions:
        day = max(m.day for m in mentions) + timedelta(days=1)
        return until(day, RULE_EVENT) if day > posted else default
    return default


def describe(last_day: date | None, today: date, never: str) -> str:
    """'Fri, Dec 12' (year added when it isn't this year), or the `never` text."""
    if last_day is None:
        return never
    s = f"{last_day:%a}, {last_day:%b} {last_day.day}"
    return s if last_day.year == today.year else f"{s}, {last_day.year}"
