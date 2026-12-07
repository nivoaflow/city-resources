"""What people come looking for, in their words: situations -> kinds of help, and groups of people.

Each filter is a set of needs (the listing's main or secondary type of help) and/or a regular expression matched
against the listing's name, program, who it's for, topics and description. A listing matches a topic when it
matches the needs (if any) AND the words (if any). Counts on the home page are places, not rows.
"""
from __future__ import annotations

import re

# id, label, short description, needs, words, subtopics [(id, label, description, needs or None = inherit, words)]
SITUATIONS = [
    ("food", "Food", "Food banks, free meals and groceries", ["food"], None, [
        ("banks", "Food banks", "Groceries to take home. Most serve people who live nearby.", None, r"food bank|pantry|hamper|grocer|food cupboard"),
        ("meals", "Free meals", "Hot meals and drop-in meals. Most don't ask for ID.", ["food", "housing_shelter", "community_hub"], r"\bmeals?\b|lunch|dinner|breakfast|soup kitchen|community kitchen"),
        ("kids", "Food for babies and kids", "Baby food, formula and student nutrition programs.", ["food", "child_family"], r"baby|infant|formula|student nutrition|breakfast club|kids"),
        ("all", "All food help", "Every food program in the directory.", None, None),
    ]),
    ("housing", "A place to stay", "Shelters, drop-ins and help with housing", ["housing_shelter"], None, [
        ("shelters", "Emergency shelters", "A bed tonight. Beds are given out by Central Intake: 416-338-4766.", None, r"shelter|hostel|respite"),
        ("dropins", "Drop-ins and respite", "Warm places to rest, eat and get help during the day or night.", ["housing_shelter", "community_hub", "food"], r"drop-?in|respite|warming"),
        ("help", "Help finding or keeping housing", "Housing workers, rent banks and help if you're facing eviction.", ["housing_shelter", "legal", "income_financial"], r"housing (help|support|worker|search|stabil)|rent bank|evict|tenant|housing access|follow-up support"),
        ("subsidized", "Subsidized housing", "Rent-geared-to-income buildings and co-ops.", None, r"subsidi|social housing|co-?op|rent-geared|community housing|supportive housing"),
        ("hygiene", "Showers, washrooms and laundry", "Public washrooms and places with showers or laundry.", ["housing_shelter", "community_hub"], r"washroom|shower|laundry|hygiene"),
    ]),
    ("health", "Health care", "Doctors, clinics, dental and hospitals", ["health"], None, [
        ("primary", "Doctors and community health centres", "Family doctors, nurse practitioners and community health centres.", None, r"community health|family health|doctor|physician|primary care|nurse practitioner|health centre"),
        ("dental", "Dental care", "Free and low-cost dental clinics.", ["health", "child_family"], r"dental|dentist|teeth"),
        ("sexual", "Sexual health", "Testing, birth control and sexual health clinics.", ["health", "mental_health_addictions"], r"sexual health|\bsti\b|std|contracept|birth control|hiv"),
        ("hospitals", "Hospitals", "Hospital sites in Toronto.", None, r"hospital"),
        ("rehab", "Physiotherapy and rehab", "Publicly funded physiotherapy and rehabilitation.", None, r"physio|rehab"),
    ]),
    ("mental", "Mental health and substance use", "Counselling, crisis support and addiction services", ["mental_health_addictions"], None, [
        ("counselling", "Counselling", "Free or low-cost counselling and therapy.", None, r"counsel|therap|psycho"),
        ("crisis", "Crisis support", "Someone to talk to right now, by phone, text or in person.", None, r"crisis|distress|suicid|helpline|support line"),
        ("substance", "Substance use and addiction", "Addiction treatment, rapid access clinics and harm reduction.", ["mental_health_addictions", "health"], r"addict|substance|alcohol|\bdrugs?\b|opioid|harm reduction|rapid access|withdrawal"),
        ("youth", "For children and youth", "Mental health services for young people and families.", None,
         r"@who:\bchild|\byouth|\bkids?\b|\bteens?\b|young (?:people|adults?)|adolescen|\b(?:under|age[sd]?) ?1[0-9]\b"),
        ("peer", "Peer support and groups", "Groups and peer support with people who've been there.", None, r"\bpeer|support group|group counsel"),
    ]),
    ("money", "Money and benefits", "Income support, tax clinics and ID", ["income_financial", "government_services"], None, [
        ("assistance", "Ontario Works and ODSP", "Social assistance offices and help applying.", ["income_financial", "government_services", "disability"], r"ontario works|odsp|social assistance|disability support program"),
        ("tax", "Free tax clinics", "Volunteer clinics for people with a modest income.", None, r"\btax"),
        ("emergency", "Emergency money help", "Rent banks, utility help and emergency funds.", ["income_financial", "housing_shelter"], r"rent bank|emergency fund|utility|financial (help|assist)|trustee|money management"),
        ("id", "Benefits and ID", "Service Canada, ServiceOntario and getting ID.", ["government_services", "income_financial"], r"service canada|serviceontario|benefit|\bid\b|identification|health card|\bsin\b|birth certificate"),
    ]),
    ("work", "Work and training", "Job search help, training and jobs", ["employment", "education_training"], None, [
        ("jobsearch", "Help finding a job", "Résumés, interview practice and job search coaching.", ["employment"], None),
        ("training", "Training and certificates", "Free courses, licences and certificates for work.", ["education_training", "employment"], r"training|certific|apprentic|skills|trades|licen[cs]e"),
        ("newcomers", "Jobs for newcomers", "Bridging programs, mentoring and workplace English.", ["employment", "settlement_newcomer"], r"newcomer|bridging|internationally|immigra|mentor"),
        ("youth", "Youth employment", "Summer jobs, first jobs and paid training for young people.", ["employment"], r"youth|young|student|summer"),
        ("disability", "Working with a disability", "Job coaching and ODSP employment supports.", ["employment", "disability"], r"disabilit|odsp|accessib|spinal|deaf|blind @not:assistive devices program|long-term care"),
    ]),
    ("legal", "Legal help", "Free legal clinics and advice", ["legal"], None, [
        ("clinics", "Community legal clinics", "Free legal help for people with low incomes.", None, r"legal (clinic|services)|community legal|legal aid"),
        ("housing", "Tenant and housing law", "Eviction, repairs and landlord problems.", ["legal", "housing_shelter"], r"tenant|landlord|evict|housing law"),
        ("immigration", "Immigration and refugee law", "Help with status, claims and sponsorship.", ["legal", "settlement_newcomer"], r"immigra|refugee|status"),
        ("family", "Family law", "Separation, custody and family court support.", None, r"family (law|court)|custody|separation|divorce"),
    ]),
    ("newcomers", "New to Canada", "Settlement help, language classes and newcomer jobs", ["settlement_newcomer"], None, [
        ("settlement", "Settlement services", "Help with forms, housing, school and getting settled.", None, None),
        ("language", "English and French classes", "Free language classes, including LINC.", ["settlement_newcomer", "education_training"], r"\besl\b|linc|english|french|language class|conversation"),
        ("refugees", "Refugee support", "Housing, legal and settlement help for refugee claimants.", ["settlement_newcomer", "legal", "housing_shelter"], r"refugee|asylum"),
        ("work", "Finding work in Canada", "Bridging programs and mentoring for your profession.", ["employment", "settlement_newcomer"], r"newcomer|bridging|internationally|immigra"),
    ]),
    ("family", "Kids and family", "Child care, EarlyON and parenting", ["child_family"], None, [
        ("childcare", "Child care", "Licensed child care centres, including fee-reduced spaces.", None, r"child ?care|daycare|nursery|montessori|before and after|preschool|toddler"),
        ("earlyon", "EarlyON and drop-ins", "Free drop-in play and learning for children up to 6.", None, r"earlyon|early years|drop-?in|playgroup"),
        ("parenting", "Parenting support", "Parenting programs and family support.", ["child_family", "mental_health_addictions"], r"parent|family support|prenatal|postpartum"),
        ("youth", "Youth programs", "After-school, clubs and programs for teens.", ["child_family", "community_hub", "education_training"],
         r"@who:\byouth|\bteens?\b|teenage|boys and girls club|\b1[2-9] ?(?:to|-) ?(?:1[5-9]|2[0-9])\b|young (?:people|adults?)"
         r" @not:child ?care|daycare|day care|before and after|before & after|early learning|nursery|montessori|earlyon|"
         r"kindergarten|preschool|school age program|elementary|public school|catholic school|\bschool\b.*\(|private school"),
        ("camps", "Camps", "Day camps and summer programs.", ["child_family", "community_hub"], r"\bcamps?\b"),
    ]),
    ("safety", "Safety, crisis and abuse", "Crisis lines and help after violence", [], r"crisis|abuse|violen|assault|distress|helpline|harm reduction|supervised consumption|trafficking|survivor", [
        ("crisis", "Crisis lines", "Talk to someone now, by phone, text or chat.", [], r"crisis|distress|helpline|support line|suicid"),
        ("violence", "Abuse and violence", "Support, shelter and legal help after abuse or violence.", [], r"abuse|violen|assault|survivor|trafficking|women's shelter"),
        ("harm", "Harm reduction", "Supervised consumption, naloxone and safer supplies.", [], r"harm reduction|supervised consumption|naloxone|needle"),
    ]),
    ("disability", "Disability support", "Services for people with disabilities", ["disability"], None, [
        ("services", "Disability services", "Programs and support for people with disabilities.", None, None),
        ("work", "Employment supports", "Job coaching and ODSP employment supports.", ["disability", "employment"], r"disabilit|odsp|accessib|deaf|blind|autis|spinal @not:assistive devices program|long-term care"),
        ("housing", "Accessible housing", "Wheelchair-accessible and modified units.", ["housing_shelter"], r"wheelchair|accessible units|modified unit"),
        ("devices", "Mobility, hearing and communication aids", "Where to get wheelchairs, walkers, hearing aids and more through Ontario's Assistive Devices Program.", ["disability"], r"assistive devices program|mobility aid|hearing aid|communication aid|wheelchair"),
    ]),
    ("community", "Community, learning and recreation", "Community centres, libraries and classes", ["community_hub", "education_training"], None, [
        ("centres", "Community and recreation centres", "Programs, drop-ins and spaces for everyone.", ["community_hub"], r"recreation|community cent|neighbourhood|hub"),
        ("libraries", "Libraries", "Free computers, Wi-Fi, programs and help.", None, r"library"),
        ("cooling", "Cool places on hot days", "Air-conditioned libraries, community centres and pools in the City's Heat Relief Network.", None, r"heat relief|cool space"),
        ("wifi", "Free Wi-Fi", "Public places with free internet.", None, r"wi-?fi"),
        ("seniors", "Seniors' centres", "Active living centres and programs for older adults.", None, r"senior|older adult|active living"),
        ("learning", "Adult learning", "Literacy, high school credits and adult education.", ["education_training"], r"literacy|adult (learning|education|high)|credit|tutor|learning centre"),
    ]),
]

PEOPLE = [
    ("youth", "Youth", [], r"youth|teen|young (people|adult)|\b1[2-9] to 2\d|students?\b"),
    ("seniors", "Older adults", [], r"senior|older adult|elder|aged 55|aged 60|aged 65|65\+|active living"),
    ("newcomers", "Newcomers and refugees", ["settlement_newcomer"], r"newcomer|immigra|refugee|settlement"),
    ("indigenous", "Indigenous peoples", ["indigenous"], r"indigenous|aboriginal|first nations|m[eé]tis|inuit|native"),
    ("lgbtq", "2SLGBTQ+", [], r"lgbt|2slgbt|queer|\btrans\b|transgender|two-spirit|gay|lesbian|gender diverse"),
    ("women", "Women", [], r"\bwomen|\bwoman|mothers|girls"),
    ("disability", "People with disabilities", ["disability"], r"disabilit|deaf|blind|autis|wheelchair"),
    ("francophones", "Francophones", [], r"francophone|fran[cç]ais|french language|en fran"),
    ("children", "Children", ["child_family"], r"child|kids|infant|toddler|preschool"),
    ("families", "Families", ["child_family"], r"famil|parent"),
]

_rx = {}


def rx(p):
    if p not in _rx:
        _rx[p] = re.compile(p, re.I)
    return _rx[p]


def find(path):
    """'work' or 'work.newcomers' -> (label, needs, words, parent label)"""
    sit, _, sub = (path or "").partition(".")
    for sid, label, _d, needs, words, subs in SITUATIONS:
        if sid != sit:
            continue
        if not sub:
            return label, needs, words, None
        for xid, xl, _xd, xneeds, xwords in subs:
            if xid == sub:
                return xl, (needs if xneeds is None else xneeds), xwords, label
    return None


def matcher(needs, words):
    """returns f(row) -> bool for one topic.
    words may start with '@who:' to look only at who a place is for (its name, program and eligibility), not at every
    word of its description, and end with ' @not:...' for places to leave out."""
    field, nots = "_text", None
    if words and words.startswith("@who:"):
        field, words = "_who", words[5:]
    if words and " @not:" in words:
        words, nots = words.split(" @not:", 1)
    ns, w, x = set(needs or []), rx(words) if words else None, rx(nots) if nots else None

    def f(r):
        if ns and not (r["_needs"] & ns):
            return False
        if x and x.search(r["_who"]):
            return False
        return bool(w.search(r[field])) if w else True
    return f


def people_matcher(pid):
    for xid, _l, needs, words in PEOPLE:
        if xid == pid:
            ns, w = set(needs), rx(words)
            return lambda r: bool(r["_needs"] & ns) or bool(w.search(r["_who"]))  # who it's for, not every mention
    return None
