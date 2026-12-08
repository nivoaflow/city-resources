# Toronto Help: interface system

Source of truth for the website (`portal/index.html`) and the phone app design (`design/app.html`, Figma Page 1 from
y=10000). Change it here first, then in both.

## Intent

A Toronto resident who needs help today, on a phone, often stressed, sometimes on a shared or watched device.
The question on every screen: can I go there now, how do I get in, how do I get there. It should feel like a
calm, competent front desk: plain words, nothing to decode, the next step always obvious. Not 211-like, not a
generic directory, not an "AI" look.

## Colour (meaning first; every colour has one job)

| Token | Value | Job |
|---|---|---|
| `--brand` plum | #4A1D57 | identity, primary actions (Call, Find help), active tab |
| `--brand-wash` | #F3ECF6 | icon tiles, step numbers |
| `--mari` marigold | #F2B33D | "now": the strip's now-marker, active-tab pip, the sentence's slot underline, Central Intake card at night |
| `--mari-wash` | #FDF3DC | |
| `--ok` green | #1E7A4C | only "open now" (strip span, state text) |
| `--amber` | #94570F | closing within the hour; "call to check" notes (on `--amber-wash` #FCF1E0) |
| `--red` | #A12A1E | only safety and emergencies: Leave quickly, 911, crisis band (on `--red-wash` #FBEAE7) |
| ink | #221A26, #352C39, #574E5B, #776F7D, #A49CA9 | text: primary, secondary, body-muted, meta, faint |
| surfaces | #FFFFFF paper, #F6F3F7 sand, #EDE8EF sand-2 (strip track) | plum-tinted greys, never neutral grey |
| lines | #E6E0E8 line, #F0ECF1 line-soft, #D2CAD6 line-strong | |
| night | #1E0F25 bg, #2B1734 card, #3D2747 line, #F4EEF6 ink, #C7B9CD ink-3 | "Tonight" screen only |

Never: decorative gradients, a second accent colour, green or red for anything but their one meaning.

## Type

Atkinson Hyperlegible Next (self-hosted, `portal/static/vendor/fonts/`): designed for low-vision readers.
Screen title 28/800, -0.4 tracking. Place name 18/800. Section 17/700. Body 16/400, 1.45 line height.
Meta 13. Eyebrow 12/700, uppercase, 0.8 tracking, plum. Numbers that matter (waits, phone numbers) 22 to 26/800.

## Depth and shape

Borders only, quiet (`--line`), no drop shadows. Surfaces shift by tint (paper, then sand). Radius: 12 controls,
14 to 18 cards, 999 pills and chips, 24 sheet top. Spacing on a 4 px base: 4, 8, 12, 16, 20 (screen gutter), 24.

## Signature: the today strip

A 10 px bar from 6 am to midnight (track `--sand-2`, radius 5). Open spans in plum-wash `#CDB8D5`; the span that
contains now in `--ok`, or `--amber` in its last hour; a closed day is an empty track. A marigold now-marker
(4 x 20, white 1 px edge) crosses it. Under it, one state line: "Open now · until 3 pm" (green), "Closes soon ·
until 2 pm" (amber), "Closed today · opens Thursday at 12:30 pm" (ink-4). Optional ticks: 6 am, noon, 6 pm,
midnight. Used on result cards, the place page, the night screen, saved places. On night: track #3D2747, spans
#6B4A78, now-span #3FAE74.

## Components

- **Sentence search**: "I need help with [need] near [postal code]"; slots plum 800 with a 3 px marigold underline.
- **Result card**: eyebrow (kind), name, today strip + state, meta row (TTC stop · walk time, distance right),
  actions: Call (primary, fills) + Directions + Save (44 px squares).
- **Place page**: back + save; eyebrow, title, address · distance · stop; strip; three equal buttons
  Call / Directions / Website (56 px); amber note when the site says to check; sections divided by line-soft:
  How to get in (numbered steps), Who it's for; "Checked against their website on <date>".
- **Emergency wait card**: name + address · waiting; wait as a large plum number "1 h 6 min" + "to see a
  doctor"; 20 hourly bars of the usual wait, the current hour marigold; "Usually about ... at this hour";
  "Updated <time> · from the hospital" (or the source).
- **Tab bar**: four tabs (Find help, Getting care, Eat, Saved), 24 px icons, marigold pip over the active one.
  Eat is its own tab because places to eat are a list of places, not help (the website keeps them apart too).
- **Place-to-eat card**: name, kind · cuisine, today strip + state (or "Hours not listed · call to check" in ink-4 with
  no strip: an empty track would wrongly say "closed"), address and distance, inspection badge, Call + Directions + Save.
- **Inspection badge**: pill with a shield icon. Pass on `--ok-wash`/`--ok`, Conditional pass on amber, Closed on red
  (food safety is a safety matter). Text: "Passed inspection · Nov 26". Source line: "From DineSafe, City of Toronto".
- **Hours this week**: two-column list Monday to Sunday, divided by line-soft; today in plum 800. Source under it.
- **Busy times**: hourly bars 6 am to midnight in plum-wash, the current hour marigold, hours closed as a 3 px
  track; ticks as on the strip; one line above ("A little busy now · busiest around 7 pm"). Not on the site until a
  real source exists; the design marks it "Sample: needs a data source".
- **Leave quickly**: red pill top right on every screen; its sheet explains it and holds the privacy switches.
- **Crisis band**: one line, red on red-wash: Danger 911 · Suicide crisis 988 · Shelter beds 416-338-4766.

## Rules

Lists first, map one tap away (List / Map segment). Long lists use numbered pages, not "Show more". Call is always the primary action. Plain words, no jargon ("How to get in",
not "Intake process"). Say where a fact comes from and when it was checked. Phones first: 390 px design width;
the website also designs for 1920 x 1080 first and stays fluid down to phones.
