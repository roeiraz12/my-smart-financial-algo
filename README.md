<div dir="rtl">

## תקציב אישי — ערב כלכלי אוטומטי

אשתי ואני רצינו לעקוב באופן מסודר אחרי ההתנהלות הכלכלית שלנו. במקום להשתמש באפליקציית מדף, בניתי מערכת משלי שמותאמת בדיוק לאופן שבו אנחנו מנהלים את התקציב: היא קוראת את דפי הבנק והאשראי, מסווגת כל הוצאה בעצמה ולומדת מכל החלטה שלנו, כך שבכל חודש נשאר פחות לסווג ידנית. פעם בחודש אנחנו יושבים ל"ערב כלכלי", סוגרים את החודש ורואים לאן הלך הכסף.

אפליקציית PWA בעברית, מותאמת לנייד, שרצה כולה על המחשב הביתי: קוראת את קובץ העובר ושב, את פירוט עסקאות האשראי ואת קובץ המילון באקסל, מחשבת מחזור תקציב מה-15 עד ה-15, מסווגת כל בית עסק (התאמה מדויקת, החלטות שנלמדו והתאמה חכמה לשמות דומים), מטפלת בחיובי אשראי כפולים, בזיכויים ובעסקאות בקליטה — ומציגה בדיקת התאמה שחייבת להתאזן עד האגורה.

📘 **רוצים להתקין אצלכם?** [מדריך התקנה בעברית, צעד אחר צעד](docs/INSTALL-HE.md): התקנה, ניסיון על נתוני דמו, ומעבר לקבצים שלכם.

</div>

# My Smart Financial Algo

**A local-first, Hebrew/RTL budgeting PWA that reads raw bank and credit-card exports, classifies every expense with smart, self-learning matching, and proves its totals with a reconciliation that balances to the agora.**

[![CI](https://github.com/roeiraz12/my-smart-financial-algo/actions/workflows/ci.yml/badge.svg)](https://github.com/roeiraz12/my-smart-financial-algo/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)

<p align="center">
  <img src="docs/demo.gif" width="380" alt="Demo: loaded files, classifying an unknown merchant, the monthly summary and a balanced reconciliation">
  <br>
  <em>Loaded files → classify an unknown merchant in the queue → month closing → summary by category → reconciliation "מאוזן ✓" (balanced). All data shown is synthetic.</em>
</p>

> **No hosted demo — on purpose.** The app handles real bank statements, so it is built to run
> only on your own machine (and your phone over your home Wi-Fi). Everything in this repository
> runs out of the box on a fully synthetic data set: see [Run it locally](#run-it-locally)
> (or the [step-by-step Hebrew install guide](docs/INSTALL-HE.md)).

---

## Contents

- [Case study](#case-study)
- [Screenshots](#screenshots)
- [Features](#features)
- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [How the tricky bits are handled](#how-the-tricky-bits-are-handled)
- [Project layout](#project-layout)
- [Run it locally](#run-it-locally)
- [Tests](#tests)
- [Security notes](#security-notes)
- [License](#license)

---

## Case study

### Background

My wife and I wanted to keep a clear, ongoing view of our finances. Instead of using an off-the-shelf budgeting app, I built a system of my own, tailored to the way we actually manage our budget: it reads our bank and credit-card exports, classifies every expense on its own and learns from each decision we make, so every month there is less left to classify by hand. Once a month we sit down for our "economic evening", close the month and see exactly where the money went.

### Users

Two people, one household, one phone each. The monthly session happens on a phone at the
kitchen table, so the UI is mobile-first, right-to-left and built around big tap targets and
one decision per screen. The server runs on the home PC and is only up while the session is.

### My role

I designed and built it end to end: the data model and parsing of messy real-world exports,
the classification engine, the SQLite persistence and audit trail, the FastAPI backend, the
vanilla-JS PWA, the Excel write-back, and the test suite.

### Key decisions

- **Local-only, privacy by design.** Statements never leave the machine: no cloud, no third-party
  APIs, no telemetry. The server binds to the LAN only while the app window is open, the API docs
  are disabled, and every write must come from the app's own origin.
- **Smart, self-learning classification.** A fixed precedence, from strongest evidence to weakest:
  **your decision on that exact transaction > a learned merchant mapping > an exact dictionary
  match > a fuzzy match (≥ 90) behind four guards**. A decision saved with *שמור וזכור להבא* is
  remembered and applied to the same merchant in every other month, so the review queue shrinks to
  merchants you have genuinely never seen; a plain *סווג רק הפעם* is a one-off for that
  transaction, for purchases whose category comes from the occasion rather than the shop. The
  fuzzy layer uses `rapidfuzz` token-set scoring, but the guards matter more than the threshold:
  branch suffixes are trimmed, short keys are excluded, a match must share a *discriminative*
  token (tokens the dictionary itself shows are generic do not count), and two near-tied keys that
  disagree are treated as a coin flip, not a match. Scores of 80–89 become a suggestion, never an
  automatic assignment.
- **Per-issuer double-count handling.** The bank statement carries each card's monthly bill, whose
  line items are already in the itemized card export. A bill is excluded **only when an itemized file
  covers that issuer**; a card with no itemized export keeps its bill as a normal expense, because
  blanket keyword exclusion would silently under-count. Issuer patterns are configuration, not code.
- **Refunds are negative expenses, not income.** A card refund keeps the expense direction with a
  negative magnitude, so every sum subtracts it from the right category with no special case anywhere.
- **A reconciliation that must balance to the agora.** What came in from the files (per source,
  inside the chosen window) must equal what is left of it: income, excluded card bills, rows removed
  by hand, parts deferred to next month, unclassified and classified. The header shows `מאוזן ✓` only
  when the two sides agree exactly, so the headline number can be checked rather than trusted.
- **Excel write-back by zip surgery.** The dictionary workbook contains an Excel table and an Office
  task-pane add-in; a normal `openpyxl` save silently deletes the add-in. The app edits the sheet and
  table XML inside the zip instead, copies every other part byte for byte, verifies the result and
  restores a backup if anything is off.
- **Content-hash transaction ids.** Each transaction id is a hash of its content (source, date,
  normalized description, amount, card, and an ordinal for identical same-day charges). Decisions
  therefore survive a re-upload, a renamed file and next month's superset export, and two identical
  charges on the same day stay distinct.

### Challenges

- **Exports that drift.** The bank alternates between CSV and XLSX, changes the year from four digits
  to two, and adds a trailing comma that makes pandas shift every column one place left, so the
  amount column silently reads the always-positive running balance. Column resolution is tolerant
  (normalized, multi-pass, ambiguity is an error, not a guess), encodings are verified rather than
  assumed, and a high drop rate is fatal instead of producing a confident wrong total.
- **Fuzzy matching that is confidently wrong.** On real statements the single highest fuzzy score
  was a *different branch* of the same supermarket chain. The fix was not a higher threshold but the
  discriminative-token guard derived from the dictionary itself.
- **Splits, deferrals and overrides without special cases.** A split parent stays in the frame but
  stops counting; its parts become real rows. A part deferred to next month is carried as an ignored
  row with its own source, so the parts still sum to the parent and the audit keeps balancing.
- **Never losing a decision.** A classification is stored before the dictionary write is attempted,
  so a workbook left open in Excel costs the dictionary row, never the decision. Every destructive
  action takes a uniquely named backup first.

### Outcome

The monthly review went from an evening of spreadsheet work to a short, guided session on the
phone. Most transactions are classified before we open the app, the queue only asks about
merchants it has never seen, and the reconciliation means we trust the final number instead of
re-adding it by hand.

### Roadmap

- Optional LLM-based category **suggestion** for never-seen merchants (opt-in, suggestion only,
  with the same "a human confirms" rule as fuzzy suggestions).
- Authentication (HTTP Basic or passkeys) so the app can be reached safely over an HTTPS tunnel.
- Multi-month trends and per-category budgets with alerts.
- Import adapters for more banks and card issuers, configured rather than coded.
- Packaged desktop installer instead of a Python virtualenv.

---

## Screenshots

All screenshots use the synthetic sample data (390×844 viewport, 2×).

| Load | Review queue | Month closing | Summary | Reconciliation |
|:---:|:---:|:---:|:---:|:---:|
| <img src="docs/screenshots/01-load.png" width="170" alt="Load screen"> | <img src="docs/screenshots/02-review-queue.png" width="170" alt="Review queue"> | <img src="docs/screenshots/03-month-closing.png" width="170" alt="Month closing"> | <img src="docs/screenshots/04-summary.png" width="170" alt="Summary"> | <img src="docs/screenshots/05-reconciliation.png" width="170" alt="Reconciliation"> |
| Three exports loaded; the dictionary grows inside the app | An unknown branch of a known chain: the guard rejected the auto-match, so it is only a weak guess | Reserved fuel charge needs its final amount; a refund comes off a category | Per-category totals for the 15th-to-15th window | Every shekel from the files accounted for: `מאוזן ✓` |

---

## Features

- **The monthly flow** — load files → the month (window **and** the row each file starts on, one
  screen) → review queue → month closing → cash → **income → expenses → summary**. A straight
  line: the last three are steps, not drill-downs off the summary.
- **Where the month starts and ends** — on the same screen as the window, because it is the same
  question. A date cannot settle the boundary on its own: around the 14th-16th
  the statement carries the tail of one month and the head of the next on the same days, and only
  the person who spent the money knows which transaction opens the new one. The app offers that
  band per file and the row you pick becomes the month's first transaction — everything before it
  in reading order drops out even though its date is inside the window. The end still comes from
  the window. The answer is kept as a **transaction id, a content hash rather than a row number**,
  because row numbers move with every re-export; the app also remembers where the month stopped,
  so next month it proposes the row that follows and asks you to confirm instead of asking blind.
  If the new export no longer holds that row it says so and offers the band again rather than
  guessing.

  **Both edges work the same way**, and each is independent: a bound is the anchor's position
  when one is pinned and the window's date when it is not. That symmetry is what lets an end
  anchor **extend** the month past the window's last date — a transaction on the 16th can be the
  last of a month whose dates stop on the 15th — rather than only shorten it. Filtering by date
  first would have thrown that row away before the anchor ever ran. A month that would end before
  it begins is refused. The end's proposal is the status quo (the last row the dates already
  include), because last month's end says nothing about this month's: confirming it changes
  nothing, and the only reason to touch it is to move the boundary. There is no "use the dates
  instead" option: the picker already opens on the dates' own answer, so leaving it alone and
  leaving it to the dates are the same thing. Rows the dates exclude are marked `מחוץ לטווח`, so
  it is visible when a pick will move the month's total.
- **Review queue** — one merchant per card, grouped across the month. Classify this transaction
  only (*סווג רק הפעם*), classify and remember the merchant for every month while also writing it
  into the Excel dictionary (*שמור וזכור להבא*), split across
  categories (*חלק הוצאה*, including "this part belongs to next month"), or ignore. Keyboard
  shortcuts and a global undo.
- **Month closing** — asks only the two questions the files cannot answer: the final amount of a
  *reserved* card charge (`עסקה בקליטה`, e.g. a fuel pump's round hold) in the categories where it
  matters, and which category each refund comes off.
- **Cash** — add cash spending or income that never reached a statement.
- **Income, then expenses** — the two halves of the month in order. Income is listed on its own
  (it takes no category) and any row can be removed. Expenses is the audit surface: every
  classified row, grouped by category, each with move-category / split / remove, the weakest
  automatic guesses hoisted to the top, and a filter for **who decided** — the app or you.
- **Summary** — a readout of both (gated until nothing is unclassified): per-category totals, the
  Excel copy, what was removed and what was pushed to next month, and the reconciliation.
- **Did every row get looked at** — a strip under the headline leads with the number that is
  actionable (how many rows the app decided, which opens that exact list) rather than the
  reassuring one, and states what came in: rows read, income, expense, and the split identity
  when a row was divided. Its verdict has three honest states — green only when the money
  balances *and* every file was read whole and agrees with its own footer, grey when something
  could not be verified, red for a real gap. A per-row "reviewed" tick is deliberately absent: a
  tick set in October would survive a dictionary change in November and quietly become a lie.
- **Reconciliation (בדיקת התאמה)** — the audit trail behind the headline, plus `GET /api/reconcile`
  with per-issuer card-bill detail.
- **Copy to Excel** — one number per line in a fixed category order, so it pastes into a budget
  sheet column without breaking alignment; full labelled CSV export too.
- **Dictionary editor** — every mapping grouped by category, searchable, editable inline; each change
  is written straight into the workbook (backed up first).
- **Delete a month** — wipes exactly the stored work for one window (with a database backup), so the
  month can be redone.
- **Installable PWA** — offline shell, "server not running" screen when the PC sleeps.

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn |
| Data | pandas, openpyxl, rapidfuzz |
| Storage | SQLite (stdlib), keyed by content hash |
| Frontend | Vanilla HTML/CSS/ES modules, service worker — no Node, no npm, no build step |
| Tests / CI | pytest, FastAPI `TestClient`, GitHub Actions |

## Architecture

```mermaid
flowchart LR
    subgraph Inputs["Exports (data/)"]
        B["Bank statement<br/>CSV or XLSX"]
        C["Card itemized export<br/>XLSX"]
        D["Dictionary workbook<br/>מילון.xlsx (table + add-in)"]
    end

    subgraph Backend["FastAPI backend (app/)"]
        R["readers.py<br/>discovery.py<br/>tolerant parsing + diagnostics"]
        N["normalize.py<br/>canonical frame,<br/>content-hash ids"]
        S["settlement.py<br/>per-issuer double counting"]
        M["categorize.py<br/>exact → fuzzy + guards"]
        P["pipeline.py<br/>apply decisions, learning,<br/>splits, overrides, cash"]
        DB[("SQLite<br/>decisions, splits,<br/>overrides, cash")]
        W["dictionary_write.py<br/>zip surgery + verify + backup"]
        API["api/routes.py<br/>JSON API"]
    end

    UI["PWA (web/)<br/>Hebrew RTL, mobile-first"]

    B --> R
    C --> R
    D --> R
    R --> N --> S --> M --> P
    DB <--> P
    P --> API
    API <--> UI
    API --> W --> D
    API --> DB
```

Every request works on the pristine parsed frame plus the stored decisions, re-applied in a fixed
order (settlements → dictionary matching → learned mappings → decisions → amount overrides →
splits → cash), so a recalculation is
idempotent and nothing is ever stacked twice.

## How the tricky bits are handled

**Credit-card double counting.** The bank statement contains each card's aggregate bill. The app
excludes a bill only when the loaded card export itemizes that issuer; the bill of a card with no
itemized export stays in as an expense and appears in the review queue. The excluded amount is
still shown on the reconciliation, and `GET /api/reconcile` compares each bill with the sum of the
itemized rows billed that day. Issuer patterns live in `app/config.py` (generic `card_a`/`card_b`/
`card_c` placeholders that match the sample data) and can be overridden with a private
`<data dir>/issuers.json`.

> **Without this file nothing is recognised as a card bill and every itemized month is counted
> twice.** `config.py` ships generic placeholders that only match `sample-data/`. It is git-ignored
> by design, so it does not travel with the repository: a fresh clone, or a project moved to a new
> folder, needs it recreated before the first real parse. On this data the difference was
> ₪10,483 against ₪20,847.

The shape:

```json
{"issuers": [
  {"key": "card_a", "settlement": ["<text on the bank line>"], "card": ["<text in the card column>"]}
]}
```

**Income.** Bank credits never enter the review queue and never count as expenses; they get their own
block and a net cash-flow figure. Credits that look like transfers between your own accounts are
flagged. Bank income is matched exact-only: a salary has no business fuzzy-matching a grocery key.

**What a transaction is worth to this month.** One amount per transaction is stored and applied
*before* splits, so correcting a figure and then splitting it divides the real money. Clearing it
brings the file's own amount back. Two quite different needs share the mechanism: a card hold the
issuer has not settled (the round 300 a fuel pump reserves — only `FINAL_AMOUNT_CATEGORIES` are
asked about on the closing screen), and a charge that was partly paid back, such as a shared
grocery run someone reimbursed. **That reimbursement is not recorded as cash income**, which would
inflate both sides of the month; the honest record is that the expense was smaller, so the amount
itself is edited from the expenses screen and the original is kept only in the audit log. Refused
on a split part, whose amount is defined by the split.

**Fuzzy matching.** Exact dictionary match first, then `rapidfuzz.token_set_ratio` with
`processor=None` (so the score is for exactly the string that is reported). Auto-apply needs 90;
80–89 becomes a suggestion; below 60 no guess is shown at all, because a confident-looking wrong
answer invites a wrong tap.

**Writing to the dictionary.** Deleting a row renumbers every row below it and moves the table and
`<dimension>` refs to the sheet's real extent; appends take their row number from the largest
`<row r>` actually in the XML. After each write the file is reopened and the add-in, the table ref
and the new row are verified; on failure the timestamped backup is restored. With the workbook open
in Excel the write is refused up front (Excel's `~$` lock file), and the decision is already saved.

**Splits.** A split parent stays in the frame but stops counting; its parts become real rows carrying
the categories. A split is counted once on each side of the reconciliation (parent on the way in,
parts on the way out), and undoing a split gives back the category the transaction had before.

**Exports that drift.** CSV or XLSX by extension; 2- or 4-digit years; trailing delimiters
(reported as a warning, absorbed with `index_col=False`); `cp1255` vs UTF-8 verified by looking
for a real header token, because a wrong legacy encoding decodes "successfully" into mojibake;
headers found by a normalized, multi-pass resolver; the card export's own footer total used as a
free checksum.

**Theme.** The app is always light (`data-theme="light"`); the dark tokens remain in `tokens.css`.

## Project layout

```
app/                    backend
  config.py               every tunable: cycle day, thresholds, categories, issuer patterns
  textnorm.py             normalize_text -- ids, matching and column resolution depend on it
  discovery.py            file + column resolution, tolerant of monthly drift
  readers.py              the three file readers, with per-source diagnostics
  normalize.py            canonical frame, content-hash ids, cycle-basis toggle
  cycles.py               the 15th-to-15th engine
  categorize.py           exact + fuzzy matching and the guards
  settlement.py           per-issuer double-count handling
  store.py                SQLite decisions, splits, overrides, cash, backups
  dictionary_write.py     zip-surgery write-back with backup and verification
  pipeline.py             orchestrator + fingerprint cache
  api/routes.py           every endpoint
web/                    the PWA (no build step)
scripts/
  make_sample_data.py     generates the synthetic sample-data/ (deterministic)
  gate_read.py            diagnostic: what was discovered and parsed
  make_icons.py           PWA icons, stdlib only
  make_shortcut.ps1       Windows desktop shortcut
  demo_fill.py / demo_clear.py
sample-data/            synthetic bank (CSV + XLSX variant), card export and dictionary
tests/                  pytest suite (runs on generated data + a temp database)
docs/                   screenshots and demo GIF
run.ps1 / start.ps1     Windows launchers (-Demo runs on the sample data)
```

## Run it locally

Requirements: Python 3.12.

```bash
python -m venv .venv
# Windows
.venv\Scripts\python -m pip install -r requirements.txt
# macOS / Linux
.venv/bin/python -m pip install -r requirements.txt
```

### On the synthetic sample data

**Windows** — runs on a private copy in `demo-data/`, so the committed samples stay pristine:

```powershell
.\start.ps1 -Demo      # starts the server and opens the browser
.\run.ps1 -Demo        # bare server, no browser
```

**Any OS:**

```bash
cp -r sample-data demo-data            # or: python scripts/make_sample_data.py --out demo-data
BUDGET_DATA_DIR=demo-data .venv/bin/python -m uvicorn app.main:app --port 8000
```

Then open <http://127.0.0.1:8000>. Delete `demo-data/` to start the demo over.

The sample set covers three budget cycles (Aug–Nov 2026) and every case the pipeline handles:
bills for two itemized cards and one card with no itemized export, a refund, a reserved fuel
charge, installments, salaries and an internal transfer, identical same-day charges, unknown
merchants for the queue, and fuzzy matches on both sides of every guard. Regenerate it with
`python scripts/make_sample_data.py`.

### On your own files

Put your bank export (`עובר ושב*.csv|xlsx`), card export (`פירוט עסקאות וזיכויים.xlsx`) and
dictionary (`מילון.xlsx`, columns `קטגוריה` / `הוצאה`) in `data/` (git-ignored), add your
`issuers.json` there, and run `.\start.ps1` (or uvicorn without `BUDGET_DATA_DIR`). Files can
also be uploaded from the app; tapping a file square lists the CSV/XLSX files in your Downloads folder.

| Variable | Default | Purpose |
|---|---|---|
| `BUDGET_DATA_DIR` | `data/` | input files, database, backups and logs |
| `BUDGET_DB` | `<data dir>/budget.sqlite3` | the decisions database |

Categories and their report order come from `<data dir>/categories.json` (a JSON list, or
`{"categories": [...]}`), which is git-ignored because a household's category names are personal;
`app/config.py` ships generic placeholders that match `sample-data/` only. Any extra category
found in the dictionary is appended.

> **One list drives two things**: the category dropdowns *and* the fixed row order of the Excel
> copy, which walks that list and sums only what it finds. A category that holds money but is
> missing from the list therefore drops out of the pasted column while the summary above still
> shows it — ₪240 of one real month vanished exactly that way. A test now asserts that every
> category with money is in the order, and that the pasted total equals the classified total.

### Using it on your phone

`run.ps1` / `start.ps1` bind to `0.0.0.0` and print the LAN address (e.g. `http://192.168.1.50:8000`).
If the phone cannot connect: allow the port in Windows Firewall for the **Private** profile only, make
sure the network profile is not *Public*, and check the phone is not on a guest network / AP isolation.
`http://<ip>:8000/api/health` returning JSON means the network is fine. The server stops when Windows
sleeps; the app detects that and shows a "server not running" screen.

> `start.ps1` is saved as **UTF-8 with a BOM** — Windows PowerShell 5.1 misreads Hebrew in a `.ps1`
> without one. Keep the BOM if you edit it.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The suite generates fresh synthetic data into a temp folder and uses a throwaway SQLite file, so it
can never touch real data (the harness asserts both paths before any test runs). It covers the
readers (CSV/XLSX equivalence, legacy encodings, header drift, footer checksums), the cycle engine and
stable ids, every matching guard, settlement handling and per-issuer reconciliation, the zip-surgery
dictionary writes (including middle-row deletes and a locked workbook), and the API end to end:
learning, splits and group splits, deferrals, reserved amounts, refunds, deleting a month, idempotent
recalculation, the audit balancing, and the same-origin/content-type guards. CI runs the same suite on
every push, then smoke-tests the server on the generated data.

## Security notes

- **There is no login.** Anyone on your LAN who finds the port can read everything. Two cheap checks
  narrow the exposure: `/api/docs` is disabled, and every write must come from the app's own origin
  and declare `application/json`, so a page on another site cannot drive the server through your
  browser and a hostname that resolves to your machine cannot either. Treat the LAN as trusted, or put
  auth in front.
- **Read this before using a tunnel.** Installing the PWA on a phone needs HTTPS, and
  `cloudflared tunnel --url http://localhost:8000` provides it — but a quick tunnel publishes your bank
  and card data on the public internet behind an **unauthenticated** URL. A random hostname is not a
  password: a link pasted into a chat app that prefetches, browser sync or a DNS log is enough to leak
  it. Add authentication on every route before running a tunnel over real data, and take the tunnel
  down when you are finished. Basic auth is safe over the tunnel (TLS) but sends the password in
  cleartext over plain LAN HTTP.
- **Data stays out of git.** `data/`, `demo-data/`, `issuers.json`, databases and logs are ignored.
  Everything committed under `sample-data/`, `docs/` and `tests/` is synthetic.
- Every destructive action (dictionary write, month delete) takes a uniquely named backup first.

## License

[MIT](LICENSE) © 2026 roeiraz12
