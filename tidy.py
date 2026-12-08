"""One way of writing names, street addresses, postal codes and phone numbers, whatever the source did.

    name_case("ST. JOHN'S MUSIC SCHOOL")              -> "St. John's Music School"
    street("2425 Eglinton Ave East Ave Toronto Ontario M1K5G8")  -> ("2425 Eglinton Ave E", "M1K 5G8")
    street("Suite 810 45 Sheppard Ave E, North York, ON M2N 5W9") -> ("45 Sheppard Ave E, Suite 810", "M2N 5W9")
    phone("+14166352860")                                 -> "416-635-2860"

Street types and directions follow Canada Post's short forms (Ave, St, Rd, Blvd, E, W). Nothing is guessed: a part
that does not fit the patterns is left as the source wrote it.
"""
from __future__ import annotations

import html
import re

# ---- names ---------------------------------------------------------------------------------------------------------

ACRONYMS = {"ymca", "ywca", "tchc", "cmha", "camh", "odsp", "ttc", "esl", "linc", "psw", "aids", "hiv", "cnib", "costi",
            "acces", "jvs", "lgbtq", "lgbtq+", "2slgbtq+", "tdsb", "tcdsb", "ocad", "tmu", "uhn", "sjhc", "nyghc", "cee",
            "cic", "ircc", "cra", "eo", "ow", "ontario works", "fcs", "cas", "ccas", "cdi", "fcjrefugee", "tpl", "lamp",
            "oasis", "plasp", "aak", "awic", "sabgc", "cmho", "triec", "ctp", "ocasi", "afs", "smh", "chc", "ccac",
            "lhin", "ohip", "ei", "cpp", "oas", "gis", "sin", "id", "ii", "iii", "iv", "ltc", "ecc", "ecec", "cwelcc"}
ALWAYS = {"ymca", "ywca", "tchc", "cmha", "camh", "odsp", "ttc", "cnib", "costi", "lgbtq", "tdsb", "tcdsb", "ii", "iii",
          "ocasi", "triec", "cwelcc", "ohip"}  # written in capitals even when the source wrote "Ymca"
NOT_ACRONYMS = {"st", "dr", "mr", "mrs", "ms", "rd", "jr", "sr", "nd", "th", "hwy", "blvd", "crt", "pl", "sq"}
SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with", "de", "du", "des", "la",
         "le", "les", "et", "en"}
KEEP = {"earlyon": "EarlyON", "woodgreen": "WoodGreen", "mcdonald": "McDonald", "macdonald": "MacDonald",
        "mcmaster": "McMaster", "ontario's": "Ontario's", "canada's": "Canada's", "toronto's": "Toronto's"}


def _word(w, first):
    lw = w.lower()
    core = lw.strip(".,()[]'\"’:;")
    if core in KEEP:
        return lw.replace(core, KEEP[core])
    if core in ACRONYMS or (len(core) >= 2 and core.isalpha() and not re.search(r"[aeiouy]", core)
                            and core not in NOT_ACRONYMS):
        return lw.replace(core, core.upper())
    if not first and lw in SMALL:
        return lw
    if re.fullmatch(r"\d+(st|nd|rd|th)", lw):
        return lw
    if re.fullmatch(r"[a-z]\.(?:[a-z]\.)+", lw):  # "e.g." style initials: "y.m.c.a." -> "Y.M.C.A."
        return lw.upper()
    out = re.sub(r"(^|[(\[\"/&-])([a-z])", lambda m: m.group(1) + m.group(2).upper(), lw)
    out = re.sub(r"^([(\[\"]?O')([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)  # O'Brien, not John'S
    return re.sub(r"^(Mc)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)


def smart_title(s):
    parts = re.split(r"(\s+)", s.strip())
    words = [p for p in parts if p and not p.isspace()]
    out, i = [], 0
    for p in parts:
        if not p or p.isspace():
            out.append(p)
            continue
        out.append(_word(p, i == 0 or (out and out[-2:-1] and out[-2].endswith((":", "-", "–")))))
        i += 1
    return "".join(out) if words else s


def shouting(s):
    letters = re.sub(r"[^A-Za-z]", "", s)
    return len(letters) >= 6 and letters.isupper()


def whispering(s):
    letters = re.sub(r"[^A-Za-z]", "", s)
    return len(letters) >= 4 and letters.islower()


def name_case(s):
    """tidy spacing and quotes; fix the case only of names written all in capitals or all in small letters"""
    if not isinstance(s, str):
        return s
    t = html.unescape(s).replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = re.sub(r"\s+", " ", t).strip(" ,;-")
    t = re.sub(r"\s+([,.;:)])", r"\1", t)
    t = re.sub(r"\(\s+", "(", t)
    if re.fullmatch(r"(?:www\.)?[\w.-]+\.(?:ca|com|org|net)", t, re.I):
        return t.lower()  # a web address used as a name ('Themobilitystore.Ca' -> 'themobilitystore.ca')
    if shouting(t) or whispering(t):
        keep = set()
        if shouting(t):  # short words that are the name's own acronym stay in capitals: "(TNO)", "TNO - THE NEIGHBOURHOOD ORGANIZATION"
            words = re.findall(r"[A-Za-z]+", t)
            for w in words:
                if 2 <= len(w) <= 6 and w.isupper():
                    rest = [x for x in words if x != w]
                    ini = "".join(x[0] for x in rest).upper()
                    ini2 = "".join(x[0] for x in rest if x.lower() not in SMALL).upper()
                    if re.search(rf"\(\s*{w}\s*\)", t) or w == ini or w == ini2:
                        keep.add(w)
        t = smart_title(t)
        for w in keep:
            t = re.sub(rf"\b{w.capitalize()}\b", w, t)
    t = re.sub(r"([a-z])'S\b", r"\1's", t)  # "Stephen'S" -> "Stephen's"
    t = re.sub(r"\b([A-Za-z][a-z]+)\b", lambda m: m.group(1).upper() if m.group(1).lower() in ALWAYS else m.group(1), t)
    t = re.sub(r"\(([a-z]{2,6})\)", lambda m: f"({m.group(1).upper()})" if m.group(1) in ACRONYMS else m.group(0), t)
    return t


# ---- street addresses ----------------------------------------------------------------------------------------------

TYPES = {"street": "St", "st": "St", "avenue": "Ave", "ave": "Ave", "av": "Ave", "road": "Rd", "rd": "Rd",
         "boulevard": "Blvd", "blvd": "Blvd", "drive": "Dr", "dr": "Dr", "crescent": "Cres", "cres": "Cres",
         "court": "Crt", "crt": "Crt", "ct": "Crt", "place": "Pl", "pl": "Pl", "parkway": "Pky", "pkwy": "Pky", "pky": "Pky",
         "square": "Sq", "sq": "Sq", "terrace": "Terr", "terr": "Terr", "circle": "Circ", "circ": "Circ", "lane": "Lane",
         "ln": "Lane", "trail": "Trail", "trl": "Trail", "gardens": "Gdns", "gdns": "Gdns", "heights": "Hts", "hts": "Hts",
         "highway": "Hwy", "hwy": "Hwy", "gate": "Gate", "way": "Way", "grove": "Grove", "grv": "Grove", "mews": "Mews",
         "path": "Path", "park": "Park", "close": "Close", "line": "Line", "walk": "Walk", "row": "Row", "mall": "Mall",
         "crossing": "Cross", "cross": "Cross", "green": "Green", "common": "Common", "circuit": "Circt", "wood": "Wood",
         "hill": "Hill", "square,": "Sq", "expressway": "Expy", "point": "Pt", "concession": "Conc", "esplanade": "Espl",
         "promenade": "Prom", "quay": "Quay", "landing": "Landng", "boardwalk": "Bdwk", "townline": "Tline", "sideroad": "Sdrd"}
DIRS = {"east": "E", "e": "E", "west": "W", "w": "W", "north": "N", "n": "N", "south": "S", "s": "S",
        "northeast": "NE", "ne": "NE", "northwest": "NW", "nw": "NW", "southeast": "SE", "se": "SE", "southwest": "SW",
        "sw": "SW"}
PLACES = ("toronto", "north york", "scarborough", "etobicoke", "east york", "york", "mississauga", "brampton", "vaughan",
          "markham", "richmond hill", "pickering", "ajax", "whitby", "oshawa", "oakville", "burlington", "milton",
          "thornhill", "concord", "woodbridge", "maple", "downsview", "weston", "don mills", "willowdale", "agincourt",
          "rexdale", "islington", "malton", "unionville", "stouffville", "newmarket", "aurora", "caledon", "bolton",
          "king city", "hamilton", "ottawa", "london", "kitchener", "waterloo", "guelph", "barrie", "kingston", "windsor",
          "sudbury", "thunder bay", "st. catharines", "niagara falls", "peterborough", "belleville", "cambridge")
POSTAL = re.compile(r"\b([ABCEGHJ-NPRSTVXY])\s?(\d)\s?([A-Z])\s?-?\s?(\d)\s?([A-Z])\s?(\d)\b", re.I)
UNIT_WORD = {"suite": "Suite", "ste": "Suite", "unit": "Unit", "apt": "Unit", "apartment": "Unit", "room": "Room",
             "rm": "Room", "floor": "Floor", "fl": "Floor", "office": "Office", "bldg": "Building", "building": "Building",
             "box": "Box", "po box": "PO Box", "p.o. box": "PO Box"}
PROV = re.compile(r"(?:on|ont\.?|ontario|canada|on canada|ontario canada)", re.I)
UNIT = r"(?:suite|ste\.?|unit|apt\.?|apartment|room|rm\.?|floor|fl\.?|office|bldg\.?|building|box|po box|p\.o\. box)"


def postal(pc):
    if not isinstance(pc, str):
        return pc
    m = POSTAL.search(pc.upper())
    return f"{m.group(1)}{m.group(2)}{m.group(3)} {m.group(4)}{m.group(5)}{m.group(6)}".upper() if m else pc.strip() or None


def _street_case(s):
    words = s.split(" ")
    out = []
    for i, w in enumerate(words):
        lw = w.lower()
        core = lw.strip(".,")
        if core in DIRS and len(core) <= 2:
            out.append(w.upper())
        elif re.fullmatch(r"\d+[a-z]?", lw) or re.fullmatch(r"\d+(st|nd|rd|th)", lw):
            out.append(lw.upper() if re.fullmatch(r"\d+[a-z]", lw) and not re.fullmatch(r"\d+(st|nd|rd|th)", lw) else lw)
        else:
            out.append(_word(w, i == 0))
    return " ".join(out)


def _tidy_street(main):
    """'2425 Eglinton Ave East Ave' -> '2425 Eglinton Ave E'; 'Bay Street' -> 'Bay St'"""
    words = main.split()
    if len(words) < 2:
        return main
    key = [w.lower().rstrip(".,") for w in words]
    # "Ave East Ave": a type written twice around a direction
    if len(key) >= 3 and key[-1] in TYPES and key[-2] in DIRS and key[-3] in TYPES and TYPES[key[-1]] == TYPES[key[-3]]:
        words, key = words[:-1], key[:-1]
    t = None
    for i in range(len(key) - 1, 0, -1):
        if key[i] in TYPES and all(k in DIRS for k in key[i + 1:]):
            t = i
            break
    if t is None:
        if key[-1] in DIRS and len(key) > 2:  # "Queen East" -> "Queen E"
            words[-1] = DIRS[key[-1]]
        return " ".join(words)
    if t == 1 and re.fullmatch(r"\d+\w?", key[0]):  # "12 Avenue" alone: not a type
        return " ".join(words)
    if key[t] == "st" and words[t].endswith(".") and t < len(key) - 1 and key[t + 1] not in DIRS:
        return " ".join(words)  # "St. Clair": Saint, not Street
    words[t] = TYPES[key[t]]
    for j in range(t + 1, len(words)):
        words[j] = DIRS[key[j]]
    return " ".join(words)


def street(addr, city=None, pc=None):
    """(street line, postal code) with the city, province, country and postal code taken out of the street line"""
    if not isinstance(addr, str) or not addr.strip():
        return addr, postal(pc)
    a = html.unescape(addr).replace("’", "'").replace("\n", ", ")
    a = re.sub(r"\s+", " ", a).strip(" ,;")
    m = POSTAL.search(a.upper())
    found = None
    if m:
        found = postal(m.group(0))
        a = (a[:m.start()] + a[m.end():]).strip(" ,;")
    # a part postal code at the end: "..., Toronto, ON M6M"
    a = re.sub(r"(,?\s*\b(?:ON|Ont\.?|Ontario))\s+[ABCEGHJ-NPRSTVXY]\d[A-Z]$", r"\1", a, flags=re.I).strip(" ,;")
    # "2Nd Floor" / "4TH FLOOR" / "16Th" -> "2nd Floor", "4th Floor", "16th"
    a = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda x: x.group(1) + x.group(2).lower(), a, flags=re.I)
    a = re.sub(r"\b(\d+(?:st|nd|rd|th)\s+)(floor)\b", lambda x: x.group(1) + "Floor", a, flags=re.I)
    places = sorted(set(PLACES) | ({str(city).strip().lower()} if isinstance(city, str) and city.strip() else set()),
                    key=len, reverse=True)
    # comma parts: drop "ON" / "Canada" parts, and the town written just before the province
    segs = [s.strip() for s in a.split(",") if s.strip()]
    keep = []
    for s in segs:
        if PROV.fullmatch(s):
            if len(keep) > 1 and not re.search(r"\d", keep[-1]) and len(keep[-1].split()) <= 4 \
                    and not re.match(UNIT, keep[-1], re.I):
                keep.pop()
            continue
        keep.append(s)
    a = ", ".join(keep)
    tail = re.compile(r"(?:,?\s*\b(?:canada|ontario|ont\.?|on)\.?\s*)$", re.I)
    for _ in range(4):  # "... Toronto Ontario Canada"
        b = tail.sub("", a).strip(" ,;")
        for p in places:
            mm = re.search(r"(,\s*|\s+)" + re.escape(p) + r"\.?$", b, re.I)
            if mm:
                before = b[:mm.start()].strip(" ,")
                last = before.split()[-1].lower().rstrip(".,") if before.split() else ""
                if mm.group(1).strip() == "," or last in TYPES or last in DIRS or re.search(r"\d", last) \
                        or last in ("floor", "level", "suite", "unit"):
                    if re.search(r"\d", before):  # keep it if nothing street-like would be left
                        b = before
                break
        if b == a:
            break
        a = b
    if shouting(a) or whispering(a):
        a = _street_case(a)
    if re.match(r"^(?:p\.?\s?o\.?\s*box|general delivery|r\.?r\.?\s*#?\s*\d)", a, re.I):
        return a, found or postal(pc)
    a = re.sub(r"^(\d+[A-Za-z]?),\s+", r"\1 ", a)  # "2, Carlton Street"
    # a unit written first: "Suite 810 45 Sheppard Ave E" / "Unit 2, 3268 Finch Ave E" / "2nd Floor, 490 Sherbourne St"
    mu = re.match(rf"^({UNIT}\s*#?\s*[\w-]+|#\s*[\w-]+|\d+(?:st|nd|rd|th)\s+floor|[A-Z]?\d+[A-Z]?\s+\d+(?:st|nd|rd|th)\s+floor)"
                  rf"\s*,?\s+(\d+.*)$", a, re.I) \
        or re.match(r"^((?:ground|main|lower|upper|first|second|third|top)\s+(?:floor|level)|basement|lower level)"
                    r"\s*,?\s+(\d+.*)$", a, re.I)
    if mu:
        a = f"{mu.group(2)}, {mu.group(1)}"
    parts = re.split(rf"(,|\s(?=(?:\d+(?:st|nd|rd|th)\s+)?{UNIT}\b)|\s(?=#\s*\w))", a, maxsplit=1, flags=re.I)
    main = parts[0].strip()
    rest = "".join(parts[1:]).strip(" ,")
    main = re.sub(r"\b(ave|st|rd|blvd|dr|cres|crt|pl)\.(?=\s|$)", r"\1", main, flags=re.I) if not re.search(r"\bst\.\s+[a-z]", main, re.I) else main
    main = _tidy_street(main)
    if rest:
        rest = re.sub(r"^#\s*", "Unit ", rest)
        rest = re.sub(rf"^({UNIT})\.?\s*#?\s*", lambda m: UNIT_WORD.get(m.group(1).lower().rstrip(". "), m.group(1)) + " ",
                      rest, flags=re.I)
        a = f"{main}, {rest}"
    else:
        a = main
    a = re.sub(r"\s+,", ",", re.sub(r"\s+", " ", a)).strip(" ,")
    return a or None, postal(pc) if isinstance(pc, str) and POSTAL.search(pc.upper()) else found or postal(pc)


# ---- phone numbers -------------------------------------------------------------------------------------------------

PHONE = re.compile(r"^\s*(?:\+?1[\s.-]*)?\(?(\d{3})\)?[\s.-]*(\d{3})[\s.-]*(\d{4})\s*(?:(?:ext\.?|x|extension|poste)\s*#?\s*(\d{1,6}))?\s*$", re.I)


def phone(p):
    """'+14166352860' / '(416) 740-2888' -> '416-635-2860'; 'ext. 12' is kept; anything else is left alone"""
    if not isinstance(p, str):
        if isinstance(p, (int, float)) and p == p:
            p = str(int(p))
        else:
            return p
    m = PHONE.match(p)
    if not m:
        return re.sub(r"\s+", " ", p).strip() or None
    out = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if m.group(1) in ("800", "833", "844", "855", "866", "877", "888"):
        out = "1-" + out
    return out + (f" ext. {m.group(4)}" if m.group(4) else "")


def city_case(c):
    if not isinstance(c, str):
        return c
    c = re.sub(r"\s+", " ", c).strip(" ,")
    return smart_title(c) if shouting(c) or whispering(c) or c.islower() else c
