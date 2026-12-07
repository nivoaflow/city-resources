"""Pay in job postings: read it from structured fields or from the posting's text, and write it the same way everywhere.

Ontario has required the expected pay (or a range of at most $50,000) in public job postings from employers with
25 or more staff since 1 January 2026, so many postings state it in their text even when the job board's API has no
pay field. Only Canadian-dollar figures are kept: ranges marked USD, or written for US locations, are skipped.
"""
from __future__ import annotations

import html
import re

PERIODS = {"hour": "hour", "hourly": "hour", "hr": "hour", "year": "year", "yearly": "year", "annual": "year",
           "annually": "year", "annum": "year", "yr": "year", "month": "month", "monthly": "month",
           "week": "week", "weekly": "week", "day": "day", "daily": "day", "bi-weekly": "two weeks", "biweekly": "two weeks"}

_CUR = r"CA\$|C\$|CAD\s?\$?|US\$|USD\s?\$?|\$"
_N = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_RANGE = re.compile(
    rf"(?P<cur1>{_CUR})\s?(?P<a>{_N})\s*(?P<ak>[kK]\b)?"
    rf"(?:\s*(?:-|–|—|to|and)\s*(?P<cur2>{_CUR})?\s?(?P<b>{_N})\s*(?P<bk>[kK]\b)?)?"
    r"(?P<tail>[^$\n]{0,40})")
_PAYWORDS = re.compile(r"salary|pay|compensation|wage|rate|range|per hour|hourly|annual|base|\bCAD\b|earn", re.I)
_US = re.compile(r"\bUSD\b|US\$|United States|\bU\.S\.|San Francisco|New York|California|Seattle|Washington|Colorado|"
                 r"Illinois|Texas|Massachusetts|Bay Area|Austin|Boston|Chicago|Denver|Los Angeles|\bNYC\b|\bSF\b", re.I)
_CA = re.compile(r"\bCAD\b|CA\$|C\$|Canada|Canadian|Toronto|Ontario|Vancouver|Montr[eé]al|Ottawa|Calgary", re.I)


def _num(v, k):
    x = float(re.sub(r"[,\s]", "", v))
    return x * 1000 if k else x


def guess_period(lo, hi, hint=""):
    h = (hint or "").lower()
    for w, p in PERIODS.items():
        if re.search(r"\b" + re.escape(w) + r"\b", h) or (w == "hr" and re.search(r"/\s*h(?:ou)?r", h)):
            return p
    top = hi or lo or 0
    return "hour" if top < 250 else "year" if top >= 15000 else None


def plausible(lo, hi, period):
    """drop figures that cannot be pay for that period (bonuses, funding amounts, typos in the source)"""
    top = hi or lo
    if not top or not period:
        return False
    if hi and lo and hi < lo:
        return False
    lim = {"hour": (12, 300), "year": (20000, 600000), "month": (1500, 50000), "week": (400, 12000), "day": (80, 3000),
           "two weeks": (800, 25000)}[period]
    return lim[0] <= top <= lim[1] and (not lo or lo >= lim[0] * 0.6)


def pay_from_text(text):
    """the Canadian pay range a posting states, as (min, max, period), or None"""
    if not text:
        return None
    t = html.unescape(re.sub(r"<[^>]+>", " ", str(text)))
    t = re.sub(r"[ \t\r\xa0]+", " ", t)
    best = None
    for m in _RANGE.finditer(t):
        ctx = t[max(0, m.start() - 160):m.start()]
        cur = (m.group("cur1") or "") + (m.group("cur2") or "") + m.group("tail")
        line_ctx = ctx[ctx.rfind("\n") + 1:] if "\n" in ctx else ctx
        if _US.search(cur) or (_US.search(line_ctx[-120:]) and not _CA.search(line_ctx[-120:] + cur)):
            continue
        if re.match(r"\s*(?:million|billion|mm?(?![a-z])|bn?(?![a-z])|\+|%)", m.group("tail"), re.I):
            continue  # "$50 million", "$5M+", "$100+ in perks"
        if not _PAYWORDS.search(ctx[-120:] + cur):
            continue
        lo = _num(m.group("a"), m.group("ak"))
        hi = _num(m.group("b"), m.group("bk")) if m.group("b") else None
        if hi and lo and hi < lo:
            continue
        hinted = guess_period(lo, hi, m.group("tail") + " " + ctx[-60:])
        period = next((p for p in (hinted, guess_period(lo, hi)) if plausible(lo, hi, p)), None)
        if not period:
            continue
        score = (2 if _CA.search(line_ctx[-120:] + cur) else 0) + (1 if hi else 0) + (2 if _PAYWORDS.search(ctx[-60:]) else 0)
        if best is None or score > best[0]:
            best = (score, lo, hi, period)
    return best[1:] if best else None


def fix_period(lo, hi, period):
    """the period a source gave, unless the figures cannot be for it ('$90,000 an hour' is a yearly salary)"""
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return None
    period = PERIODS.get(str(period or "").lower().strip(), period)
    if plausible(lo, hi, period):
        return period
    g = guess_period(lo, hi)
    return g if plausible(lo, hi, g) else None


def money(v, period):
    if v is None:
        return ""
    if period == "hour" or v < 1000:
        return f"${v:,.2f}".replace(".00", "") if v != int(v) else f"${int(v):,}"
    return f"${round(v):,}"


def pay_text(lo, hi, period):
    """'$28 to $31.50 an hour', '$80,000 a year'"""
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return ""
    if lo != lo:  # NaN
        lo = None
    if hi != hi:
        hi = None
    if not lo and not hi:
        return ""
    if lo and hi and abs(hi - lo) < 0.005:
        hi = None
    if not lo:
        lo, hi = hi, None
    per = {"hour": "an hour", "year": "a year", "month": "a month", "week": "a week", "day": "a day",
           "two weeks": "every two weeks"}.get(period or "", "")
    amount = f"{money(lo, period)} to {money(hi, period)}" if hi else money(lo, period)
    return f"{amount} {per}".strip()


def per_year(lo, hi, period):
    """a rough yearly figure, only for sorting by pay (40 hours a week, 52 weeks)"""
    try:
        v = float(hi or lo or 0)
    except (TypeError, ValueError):
        return None
    if not v or v != v:
        return None
    return round(v * {"hour": 2080, "day": 260, "week": 52, "two weeks": 26, "month": 12, "year": 1}.get(period or "", 0)) or None
