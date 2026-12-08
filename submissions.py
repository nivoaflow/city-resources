"""Jobs, programs and listing updates that employers and agencies send in through the site's form.

Nothing is published automatically. Each submission is checked here (required fields, lengths, formats), given
warnings for a person to look at (signs of a scam job, a contact email that does not match the organization's
website), and kept in data/submissions.jsonl as 'pending'. A person approves or rejects it with
review_submissions.py; approved ones are copied into the database tables submitted_jobs and submitted_programs,
which build_jobs.py and normalize.py read on the next rebuild.

The contact name, email and phone of the person who sent it are kept for the review only and never published.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# the website's data folder, where it saves what people send (in the worker container: /publish)
SITE_DATA = Path(__import__("os").environ.get("SITE_DATA") or ROOT / "data")
FILE = SITE_DATA / "submissions.jsonl"
_lock = threading.RLock()  # also held by the server's 'Suggest an update' writes and the retention clean-up

KINDS = ("job", "program", "update", "volunteer")
FIELDS = {  # field: (max length, required for which kinds)
    "title": (150, ("job", "program", "volunteer")), "organization": (150, ("job", "program", "update", "volunteer")),
    "org_website": (300, ("job", "volunteer")), "location": (200, ()), "city": (80, ("job", "volunteer")), "address": (200, ()),
    "job_type": (40, ()), "work_mode": (40, ()), "pay_min": (12, ("job",)), "pay_max": (12, ()), "pay_period": (20, ("job",)),
    "hours": (120, ()), "description": (3000, ("job", "program", "volunteer")), "how_to_apply": (500, ("job", "volunteer")),
    "commitment": (200, ()), "requirements": (600, ()),
    "closing_date": (10, ()), "who_for": (600, ()), "how_to_get_in": (800, ("program",)), "cost": (200, ()),
    "languages": (200, ()), "phone": (40, ()), "email": (150, ()), "website": (300, ()),
    "charity_bn": (20, ()), "service_id": (12, ("update",)), "listing_name": (200, ()), "listing_address": (200, ()), "need": (40, ("program",)), "changes": (3000, ("update",)),
    "contact_name": (120, ("job", "program", "update", "volunteer")), "contact_email": (150, ("job", "program", "update", "volunteer")),
    "contact_phone": (40, ()), "contact_role": (120, ()),
}
LABELS = {"title": "job, role or program name", "organization": "employer or organization name", "org_website": "employer website",
          "pay_min": "pay from", "pay_period": "pay is per", "description": "description", "how_to_apply": "how to apply",
          "how_to_get_in": "how to get in", "need": "kind of help", "changes": "what is wrong or missing",
          "contact_name": "your name", "contact_email": "your work email", "service_id": "the listing to update"}
FREE_MAIL = re.compile(r"@(gmail|yahoo|hotmail|outlook|live|icloud|aol|protonmail|proton|gmx|mail|yandex|rogers|sympatico|"
                       r"bell|shaw|telus)\.", re.I)
SCAM = [
    (r"\b(fee|deposit|pay(?:ment)? (?:for|to|upfront)|purchase|buy) .{0,30}(training|starter kit|equipment|uniform|"
     r"background check|registration|application|certificat)", "asks applicants to pay"),
    (r"\b(send|provide|share|email) (?:us )?(?:your )?(sin|social insurance|bank(?:ing)?|void cheque|credit card|"
     r"passport|driver'?s licen[cs]e)", "asks for ID or banking details"),
    (r"crypto|bitcoin|usdt|gift ?cards?|wire transfer|western union|moneygram|e-?transfer (?:to|first)",
     "mentions crypto, gift cards or money transfers"),
    (r"\b(telegram|whatsapp|signal)\b", "moves applicants to a chat app"),
    (r"(?:earn|make) \$?\d{3,}.{0,15}(?:a|per|/) ?(?:day|hour)", "promises unusually high pay"),
    (r"reship|package (?:forward|inspector)|mystery shopper|cheque (?:deposit|cashing)|money mule", "common scam job type"),
    (r"no (?:interview|experience) (?:needed|required).{0,40}(?:\$|earn)", "no interview needed, high pay"),
]


def _clean(v, n):
    s = re.sub(r"[ \t]+", " ", str(v if v is not None else "")).replace("\r", "").strip()
    return s[:n]


def _domain(u):
    d = re.sub(r"^https?://", "", str(u or "").lower()).split("/")[0].removeprefix("www.")
    return d if "." in d else ""


def check(body: dict) -> tuple[dict, list[str], list[str]]:
    """(cleaned record, problems that stop it, warnings for the reviewer)"""
    kind = body.get("kind")
    if kind not in KINDS:
        return {}, ["Choose what you are sending."], []
    rec = {k: _clean(body.get(k), n) for k, (n, _) in FIELDS.items() if body.get(k) not in (None, "")}
    errors = []
    for k, (n, need) in FIELDS.items():
        if kind in need and not rec.get(k):
            errors.append(f"Please fill in: {LABELS.get(k, k.replace('_', ' '))}.")
    for k in ("contact_email", "email"):
        if rec.get(k) and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", rec[k], re.I):
            errors.append(f"That {k.replace('_', ' ')} doesn't look like an email address.")
    for k in ("org_website", "website"):
        if rec.get(k) and not re.match(r"(?i)^(https?://)?[\w-]+(\.[\w-]+)+", rec[k]):
            errors.append(f"That {k.replace('_', ' ')} doesn't look like a web address.")
    for k in ("pay_min", "pay_max"):
        if rec.get(k):
            try:
                rec[k] = float(rec[k].replace(",", "").replace("$", ""))
            except ValueError:
                errors.append(f"Please write the {k.replace('_', ' ')} as a number, for example 22.50 or 55000.")
    if kind in ("job", "volunteer") and not (body.get("no_fees") and body.get("authorized")):
        errors.append("Please confirm both statements at the end of the form.")
    if kind in ("program", "update") and not body.get("authorized"):
        errors.append("Please confirm you can speak for this organization.")
    if rec.get("closing_date") and not re.fullmatch(r"20\d\d-\d\d-\d\d", rec["closing_date"]):
        errors.append("Closing date: use the date picker.")
    warn = []
    text = " ".join(str(rec.get(k, "")) for k in ("title", "description", "how_to_apply", "how_to_get_in", "changes")).lower()
    for rx, why in SCAM:
        if re.search(rx, text, re.I):
            warn.append(f"possible scam: {why}")
    site = _domain(rec.get("org_website") or rec.get("website"))
    mail = rec.get("contact_email", "").lower().split("@")[-1]
    if FREE_MAIL.search("@" + mail):
        warn.append("contact uses a free email address, not the organization's own")
    elif site and mail and not (mail == site or mail.endswith("." + site) or site.endswith("." + mail)):
        warn.append(f"contact email domain ({mail}) differs from the website ({site})")
    if kind == "job" and rec.get("pay_min") and rec.get("pay_period") == "hour" and rec["pay_min"] < 17.6:
        warn.append("hourly pay below Ontario's general minimum wage")
    return rec, errors, warn


_recent: dict[str, list[float]] = {}


CONTACT_FIELDS = ("phone", "email", "website")  # a wrong one sends people to the wrong place (or to a scammer)


def _digits(p):
    d = re.sub(r"\D", "", str(p or ""))
    return d[-10:]


def update_checks(rec: dict, listing: dict | None, items: list[dict]) -> tuple[list[str], list[str]]:
    """for a correction to an existing listing: (warnings, fields whose change needs verifying by phone).
    `listing` is what the directory has now, looked up by the server, not what the form sent."""
    warn, risky = [], []
    if not listing:
        return ["the listing could not be found: check the name and address by hand"], ["listing"]
    site = _domain(listing.get("website"))
    mail = rec.get("contact_email", "").lower().split("@")[-1]
    if not site:
        warn.append("the listing has no website, so the sender's email cannot be matched to it")
        risky.append("identity")
    elif not (mail == site or mail.endswith("." + site) or site.endswith("." + mail)):
        warn.append(f"sender's email ({mail}) is not on the organization's website domain ({site})")
        risky.append("identity")
    for k in CONTACT_FIELDS:
        new, old = rec.get(k), listing.get(k)
        if not new:
            continue
        same = _digits(new) == _digits(old) if k == "phone" else _domain(new) == _domain(old) if k == "website" else \
            str(new).lower() == str(old or "").lower()
        if not same:
            warn.append(f"changes the {k}: {old or '(none)'} -> {new}")
            risky.append(k)
    if re.search(r"(?i)\b(closed|no longer|shut down|moved to|new address)\b", rec.get("changes", "")):
        warn.append("says the place closed or moved")
        risky.append("closed or moved")
    pending = [x for x in items if x["kind"] == "update" and x["status"] == "pending"
               and str(x["fields"].get("service_id")) == str(rec.get("service_id"))]
    if pending:
        warn.append(f"another update for this listing is already waiting: {', '.join(x['ref'] for x in pending)}")
    return warn, risky


def submit(body: dict, client: str, lookup=None) -> dict:
    """check and keep a submission; at most 5 an hour from one sender.
    lookup(service_id) returns the listing as the directory has it, for checking a correction against."""
    import time
    now = time.time()
    with _lock:
        hits = [t for t in _recent.get(client, []) if now - t < 3600]
        if len(hits) >= 5:
            return {"ok": False, "errors": ["Too many submissions from here in the last hour. Please try again later."]}
        _recent[client] = hits + [now]
    if body.get("company_fax"):  # a field people never see: only automated form-fillers complete it
        return {"ok": True, "ref": "R-" + secrets.token_hex(3).upper()}
    rec, errors, warn = check(body)
    if errors:
        return {"ok": False, "errors": errors}
    ref = "R-" + secrets.token_hex(3).upper()
    entry = {"ref": ref, "kind": body["kind"], "status": "pending", "received_at": dt.datetime.now().isoformat(timespec="seconds"),
             "warnings": warn, "fields": rec}
    if body["kind"] == "update":
        listing = lookup(rec.get("service_id")) if lookup else None
        w2, risky = update_checks(rec, listing, load())
        entry["warnings"] = warn + w2
        entry["needs_verification"] = sorted(set(risky))
        entry["listing_before"] = listing  # what the directory said, to compare and to put back
        if listing:  # which listing it changes comes from the directory, never from the form
            rec["listing_name"], rec["listing_address"] = listing.get("name"), listing.get("address")
    FILE.parent.mkdir(parents=True, exist_ok=True)
    with _lock, open(FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return {"ok": True, "ref": ref}


def load() -> list[dict]:
    if not FILE.exists():
        return []
    return [json.loads(x) for x in FILE.read_text(encoding="utf-8").splitlines() if x.strip()]


def save_all(items: list[dict]):
    with _lock:
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in items), encoding="utf-8")
        tmp.replace(FILE)
