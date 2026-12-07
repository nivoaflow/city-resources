# Asking organizations to check and add to the directory

Drafts only. Nothing has been sent. Send these once the site is online at its own address, with the privacy notice and
terms filled in (see "Before you send" in [permission-requests.md](permission-requests.md); the same placeholders apply,
plus `{SITE}`, the directory's address).

## The lists

Run `python -I outreach_list.py --site {SITE}` after each rebuild. It writes two files to `data/outreach/` (kept out of
git, because they hold contact details):

- **agency-contacts.csv**: one row per organization, most useful first: how many listings it has, how many are
  unconfirmed or missing hours or how to get in, and the public email or phone the listings show.
- **agency-links.csv**: every listing with its permanent "Update this listing" link. The link keeps working after
  rebuilds. Paste an organization's links into its email.

On 2026-12-07: 5,019 organizations behind 11,496 Toronto listings. 531 can be reached by email; 2,661 only by phone
(call, or find the email on their website).

## Who to start with

One contact at a large organization fixes many listings at once. From the top of agency-contacts.csv:

| Organization | Listings | Unconfirmed | Contact |
| --- | --- | --- | --- |
| Toronto Community Housing (subsidized housing) | 377 | 0 | email |
| Toronto Public Library | 157 | 35 | email |
| YMCA of Greater Toronto | 145 | 22 | email |
| Toronto District School Board | 143 | 53 | email |
| PLASP Child Care Services | 104 | 93 | phone |
| Kids & Company | 95 | 75 | phone |
| COSTI Immigrant Services | 60 | 41 | email |
| Family Service Toronto | 60 | 33 | email |
| Access Alliance | 49 | 47 | email |
| Anishnawbe Health Toronto | 43 | 32 | email |

For these, use Template G and offer a spreadsheet or a short call instead of the form.

Log every send and reply in a copy of agency-contacts.csv (add `sent_on`, `reply`, `done` columns).

---

## Template F: one organization, check your listing

**Subject:** Is your listing in {PROJECT} right?

Hello {ORGANIZATION},

{PROJECT} ({SITE}) is a free website that helps people in Toronto find services near them. {ORGANIZATION} is listed,
using information from {SOURCE, e.g. the City of Toronto's open data}.

Could you take two minutes to check it? Some details are missing or may be out of date: {WHAT IS MISSING, e.g. your
opening hours, and how people should get in touch first}.

Check or correct your listing here: {UPDATE LINK}

We check every change before it appears, by calling the number we already have for you, so it can take a few days. It
is free, and you can also ask us to remove the listing.

Thank you,

{YOUR_NAME}
{YOUR_ROLE}
{YOUR_EMAIL} · {YOUR_PHONE}

## Template G: a large organization with many locations

**Subject:** Your {N} locations in {PROJECT}: an easier way to keep them current

Hello {ORGANIZATION} team,

{PROJECT} ({SITE}) is a free website that helps people in Toronto find services near them. It lists {N} of your
locations and programs, from {SOURCES}. {M} of them are missing opening hours or how people should get started, and
{U} we haven't been able to confirm recently.

Rather than correcting each one, would one of these work for you?

1. **A spreadsheet:** we send you your listings, you correct them, and we update them all at once.
2. **A feed or page we can read:** if you publish your locations and hours somewhere (a locations page, an export),
   we'll use that and credit you.
3. **A 20-minute call** with whoever looks after your public information.

Each listing links to your website and names you as the source. We correct or remove anything on request.

Thank you,

{YOUR_NAME}
{YOUR_ROLE}
{YOUR_EMAIL} · {YOUR_PHONE}

## Template H: employers and employment services, post your jobs

**Subject:** Post your Toronto job openings free on {PROJECT}

Hello {ORGANIZATION},

{PROJECT} ({SITE}) is a free directory for Toronto residents, including a jobs page that newcomers, young people and
people returning to work use alongside our listings of employment services.

You can post openings free at {SITE}/#/submit?kind=job. We check each posting with the employer before it appears, and
it stays up until the closing date. Postings need to show the pay, as Ontario requires.

For employment services: if you work with employers (job developers, hiring events), you're welcome to post on their
behalf with their agreement, or send us a list and we'll add them.

Thank you,

{YOUR_NAME}
{YOUR_ROLE}
{YOUR_EMAIL} · {YOUR_PHONE}

## Template I: organizations that need volunteers

**Subject:** Find volunteers through {PROJECT}

Hello {ORGANIZATION},

{PROJECT} ({SITE}) is a free directory for Toronto residents. Many visitors are newcomers looking for Canadian
experience, students who need volunteer hours, and older adults looking for ways to help.

You can post volunteer roles free at {SITE}/#/submit?kind=volunteer: what the volunteer will do, the time commitment,
who can apply (including any police check) and how to apply. We confirm each role with you before it appears.

Thank you,

{YOUR_NAME}
{YOUR_ROLE}
{YOUR_EMAIL} · {YOUR_PHONE}

## Template J: once a year, still right?

**Subject:** Once a year: is your {PROJECT} listing still right?

Hello {ORGANIZATION},

Once a year we ask every organization in {PROJECT} ({SITE}) to check its listing. Yours was last confirmed on {DATE}.
If nothing has changed, just reply "still right". Otherwise, update it here: {UPDATE LINK}

Thank you,

{YOUR_NAME}
{YOUR_EMAIL}
