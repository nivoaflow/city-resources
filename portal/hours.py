"""Turn free-text opening hours into a weekly schedule.

parse_hours("Monday - Friday 9:00am - 5:00pm; Sat 10-2") ->
    {"week": {"mon": [["09:00", "17:00"]], ..., "sat": [["10:00", "14:00"]]}, "note": "", "kind": "weekly"}

kind is "weekly" (a schedule we could read), "always" (24/7), or "text" (could not read it; show as written).
Anything unusual in the text ("by appointment", "closed holidays", catchment rules) is kept in note.
"""
from __future__ import annotations

import re
from functools import lru_cache

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_RE = (r"(?:mon(?:day)?s?|tue(?:s(?:day)?)?s?|wed(?:nesday)?s?|thu(?:r(?:s(?:day)?)?)?s?|fri(?:day)?s?|"
          r"sat(?:urday)?s?|sun(?:day)?s?|weekdays|weekends?|daily|everyday|every day|7 days(?: a week)?)")
SEP = r"\s*(?:-|to|through|thru|until|till)\s*"
TIME = r"(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)?|noon|midnight)"
TIMEM = r"(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm))"   # with am/pm: "7:30am 6:00pm" has no dash but is still a range
TOKEN = re.compile(
    rf"(?P<drange>\b{DAY_RE}\b{SEP}\b{DAY_RE}\b)|(?P<day>\b{DAY_RE}\b)|"
    rf"(?P<trange>(?<![\d/]){TIME}{SEP}{TIME}(?![\d/])|(?<![\d/]){TIMEM}\s+{TIMEM}(?![\d/]))|(?P<closed>\bclosed\b)")
NOTE_WORDS = re.compile(r"(?i)appointment|holiday|priority|only|call|register|referral|varies|except|closed|lunch|"
                        r"school|summer|winter|seasonal|first|last|walk-in|drop-in|registered|by phone")


def _norm(text: str) -> str:
    """lower-case and tidy, keeping every character position (notes are cut from the original by position)."""
    t = text.lower()
    t = t.replace("–", "-").replace("—", "-").replace("‒", "-").replace("�", "-")
    t = re.sub(r"\b(a|p)(\.\s?m\.?)", lambda m: " " * (len(m.group(2)) - 1) + m.group(1) + "m", t)
    t = re.sub(r"\bm to th\b", "mon-thu", t)
    return t if len(t) == len(text) else text.lower()


def _day_index(word: str) -> list[int]:
    w = word.strip()
    if w.startswith("weekday"):
        return [0, 1, 2, 3, 4]
    if w.startswith("weekend"):
        return [5, 6]
    if w in ("daily", "everyday", "every day") or w.startswith("7 days"):
        return list(range(7))
    return [DAYS.index(w[:3])]


def _days(m: re.Match) -> list[int]:
    if m.group("drange"):
        a, b = re.split(SEP, m.group("drange"), maxsplit=1)
        i, j = _day_index(a)[0], _day_index(b)[-1]
        return list(range(i, j + 1)) if i <= j else list(range(i, 7)) + list(range(0, j + 1))
    return _day_index(m.group("day"))


def _clock(tok: str):
    tok = tok.strip()
    if tok == "noon":
        return 12, 0, "pm"
    if tok == "midnight":
        return 12, 0, "am"
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?", tok)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 24 or mi > 59:
        return None
    return h, mi, m.group(3)


def _to24(h, mi, mer):
    if mer == "am":
        h = 0 if h == 12 else h
    elif mer == "pm":
        h = h if h == 12 else h + 12
    return h, mi


def _range(text: str):
    parts = re.split(SEP, text, maxsplit=1)
    if len(parts) < 2:
        parts = re.split(r"(?<=m)\s+", text.strip(), maxsplit=1)
    if len(parts) < 2:
        return None
    a, b = parts
    ca, cb = _clock(a), _clock(b)
    if not ca or not cb:
        return None
    (ha, ma, ra), (hb, mb, rb) = ca, cb
    if ra is None and rb is None and (hb > 12 or re.match(r"\s*0\d[:.]\d\d", a)):
        # 24-hour clock ("06:00-22:00", "9:00-17:00"): take the hours as written
        h2 = 24 if (hb, mb) == (0, 0) else hb
        return [f"{ha:02d}:{ma:02d}", f"{h2:02d}:{mb:02d}"] if (h2, mb) > (ha, ma) else None
    if ha > 12 or hb > 12:  # already 24-hour clock
        ra = ra if ha <= 12 else None
        rb = rb if hb <= 12 else None
    if ra is None and ha <= 12:
        if rb == "pm" and ha == 12:
            ra = "pm"                       # "12-2pm" starts at noon
        elif rb == "pm" and ha < hb and hb != 12:
            ra = "pm"                       # "3-6pm"
        elif rb == "am":
            ra = "am" if ha < hb or hb == 12 else "pm"
        else:
            ra = "pm" if (ha <= 6 or ha == 12) and rb is None else "am"
    if rb is None and hb <= 12:
        rb = "pm" if (hb <= 11 and (ra == "pm" or hb <= ha or hb <= 9)) or hb == 12 else "am"
        if ra == "pm" and hb > ha and hb != 12:
            rb = "pm"
    if ra == "am" and rb == "am" and 7 <= ha <= 11 and hb < ha and hb <= 9:
        rb = "pm"                           # "9:00am - 5:00am" is a typo for 5pm, not a 20-hour day
    h1, m1 = _to24(ha, ma, ra) if ha <= 12 else (ha, ma)
    h2, m2 = _to24(hb, mb, rb) if hb <= 12 else (hb, mb)
    if (h2, m2) == (0, 0):
        h2, m2 = 24, 0
    if h1 == 0 and ra == "am" and ha == 12 and 13 <= h2 < 23:
        h1 = 12                             # "12:30 a.m. to 8:30 p.m." is a typo for 12:30 pm, not a 20-hour day
    if (h2, m2) <= (h1, m1) and not (h1 >= 15 and h2 <= 6):  # overnight ranges (e.g. 6pm-2am) are allowed
        return None
    return [f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}"]


OSM_DAY = {"Mo": "Mon", "Tu": "Tue", "We": "Wed", "Th": "Thu", "Fr": "Fri", "Sa": "Sat", "Su": "Sun"}


def from_osm(text: str) -> str:
    """OpenStreetMap / schema.org opening hours ('Mo-Fr 09:00-17:00; Sa 10:00-14:00; PH off') in the words this
    parser reads ('Mon-Fri 09:00-17:00; Sat 10:00-14:00'). Public-holiday and school-holiday rules are dropped."""
    segs = []
    for seg in re.split(r"\s*;\s*", text.strip()):
        if not seg or re.match(r"(?i)^(PH|SH)\b", seg):
            continue
        seg = re.sub(r"\b(Mo|Tu|We|Th|Fr|Sa|Su)\b", lambda m: OSM_DAY[m.group(1)], seg)
        seg = re.sub(r"\b(off|closed)\b", "closed", seg, flags=re.I)
        seg = re.sub(r",\s*PH\b.*$", "", seg)
        segs.append(seg)
    return "; ".join(segs)


def looks_osm(text: str) -> bool:
    return bool(re.search(r"\b(Mo|Tu|We|Th|Fr|Sa|Su)\b", text or "")) and bool(re.search(r"\b\d\d:\d\d-\d\d:\d\d\b", text or ""))


_NTH = r"(?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|last)"
_DAY = r"(?:mon|tue|wed|thu|fri|sat|sun)"
IRREGULAR = re.compile(rf"(?i)\b{_NTH}(?:\s*(?:,|and|&|or)\s*{_NTH})*(?:\s+two)?\s+{_DAY}|\bevery\s+(?:other|second)\s+(?:week|{_DAY})"
                       rf"|\balternat\w*\s+(?:week|{_DAY})|\bbi-?weekly\b|\bonce a month\b|\bmonthly\b|\b(?:each|every) month\b")


@lru_cache(maxsize=20000)
def parse_hours(text: str | None) -> dict:
    if not text or not text.strip():
        return {"kind": "none", "week": {}, "note": ""}
    if looks_osm(text):
        text = from_osm(text)
    segs = []
    for seg in re.split(r"\s*;\s*", " ".join(text.split())):  # the same hours are sometimes listed twice
        if seg and seg not in segs:
            segs.append(seg)
    raw = "; ".join(segs)
    if IRREGULAR.search(raw):  # 'first and third Saturday', 'every other Thursday': a weekly table would be wrong
        return {"kind": "monthly", "week": {}, "note": raw}
    t = _norm(raw)
    if re.search(r"24\s*/\s*7|24 hours|24hrs|open 24|365 days", t) and not re.search(r"\d{1,2}(:\d\d)?\s*(am|pm)", t):
        return {"kind": "always", "week": {d: [["00:00", "24:00"]] for d in DAYS}, "note": _note(raw, [])}
    week: dict[str, list] = {}
    current: list[int] = []
    pending: list = []          # ranges seen before any day ("9am-5pm, Monday to Friday")
    last_was_time = False
    matched = 0
    spans = []
    for m in TOKEN.finditer(t):
        spans.append(m.span())
        if m.group("drange") or m.group("day"):
            days = _days(m)
            if last_was_time or not current:
                current = []
            current = sorted(set(current + days))
            if pending:
                for d in current:
                    week.setdefault(DAYS[d], []).extend(pending)
                pending, current = [], []
                last_was_time = True
                continue
            last_was_time = False
        elif m.group("trange"):
            r = _range(m.group("trange"))
            if not r:
                continue
            matched += 1
            if current:
                for d in current:
                    if r not in week.setdefault(DAYS[d], []):
                        week[DAYS[d]].append(r)
            else:
                pending.append(r)
            last_was_time = True
        elif m.group("closed") and current and not last_was_time:
            for d in current:
                week.setdefault(DAYS[d], [])
            last_was_time = True
    if not week or not matched or not any(week.values()):
        return {"kind": "text", "week": {}, "note": raw}
    for d in week:
        week[d].sort()
    return {"kind": "weekly", "week": week, "note": _note(raw, spans)}


EDGE = re.compile(r"(?i)^(?:[\s,;:/|.()&+*?!-]|\band\b|\bor\b|\bfrom\b|\bat\b|\bhours?\b|\bopen\b|\bour\b|\bare\b|\bnote\b|\bplease\b)+|"
                  r"(?:[\s,;:/|()&+*-]|\band\b|\bor\b|\bfrom\b|\bat\b|\bon\b|\bbetween\b|\bby\b)+$")


def _note(raw: str, spans) -> str:
    """what the text says beyond the schedule (appointments, catchment, holidays), cut from the original wording."""
    rest, last = [], 0
    for a, b in spans:
        rest.append(raw[last:a])
        last = b
    rest.append(raw[last:])
    left = " ".join(" ".join(rest).split())
    left = re.sub(r"\s*([,;:/|.])(?:\s*[,;:/|.])+", r"\1", left)
    prev = None
    while prev != left:
        prev, left = left, EDGE.sub("", left).strip()
    if len(left.split()) < 2 or not NOTE_WORDS.search(left):
        return ""
    # the leftover only decides whether there is something more to say; show it in the organization's own words
    return raw


if __name__ == "__main__":
    for s in ["Monday - Friday 10:00 - 4:00 p.m.", "Wed 3-6pm Priority to residents in M3M",
              "Open for calls or walk-ins: Monday through Friday 9:00 a.m. – 12:00 p.m. and 1:00 p.m. to 5:00 p.m.",
              "Please note our hours are 9:00 AM-12:00 PM and 1:00 PM-5:00 PM, Monday to Friday.",
              "Mon 9:00am - 8:00pm; Tue 9:00am - 8:00pm; Wed 1:00pm - 5:00pm; Sat 10:00am - 5:00pm;",
              "Mon-Fri: 6pm -12AM, Weekends and holidays: 12PM-12AM", "Monday to Friday 8AM to 5PM", "Overnight",
              "Tuesday 10:00am - 10:20am", "Open 24/7", "Mon — Thu / 9:00 am – 9:30 pm"]:
        print(s, "->", parse_hours(s))
