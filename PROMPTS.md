# PROMPTS.md — Raw Prompt Log

Chronological record of every prompt sent to the AI assistant during this session,
including duplicates and failed attempts. Prompts are logged **verbatim**, in the
order sent. Assistant responses are summarized only for traceability; the raw prompt
is the artifact of record.

Rules followed:
- One entry per prompt, timestamped (date-level precision; session-relative order).
- No prompt is edited, cleaned up, or omitted.
- Duplicates and re-sends are logged as separate entries.
- A short "Result" line records what came back, so later review can spot where the
  AI was wrong or misleading.

---

## Entry 001 — 2026-12-16

**Raw prompt:**

```text
@image.png list each model capabilities and what are they best used for
```

**Attachment:** `image.png` — OpenCode Go model picker (Beam Contributor, DeepSeek
V4.1 Flash 1214, GLM-5.3-Flash, Iceman Contributor Free, Muse Ember 1.1 Free,
Muse Spark 1.3 Contributor, SubQ Savant 1.4 Free).

**Result:** Listed each model's inputs, context/output limits, reasoning levels,
pricing/Go allowance, data policy, and best-use recommendation, sourced from the
live Go models endpoint and Go docs. Not related to the maintenance-desk brief.

---

## Entry 002 — 2026-12-16

**Raw prompt:**

```text
hi
```

**Result:** Greeting / offer to continue. No task performed.

---

## Entry 003 — 2026-12-16

**Raw prompt:**

```text
completely ignore A , deeply understand the problem find all the necessary pain points and the conflicts of the stake holders
```

**Attachment:** `C:\Users\cpoth\Downloads\Q6 Maintenance Desk Candidate Brief.pdf`

**Result:** First attempt failed — the assistant's PDF reader reported that the
model does not support PDF input. Worked around by extracting text with
`pdftotext`, then re-extracting the tables with PyMuPDF (`fitz`) because the
`pdftotext -layout` output had misaligned the spares table columns. Produced a
stakeholder-by-stakeholder pain-point analysis plus a conflict map and root-tension
summary for section B (section A intentionally ignored per the prompt).

**AI missteps caught in this entry:**
- Attempted to read the PDF directly instead of extracting text first.
- `pdftotext -layout` silently garbled the spares table (columns shifted, rows
  merged). Caught by cross-checking with PyMuPDF table extraction.

---

## Entry 004 — 2026-12-16

**Raw prompt:**

```text
completely ignore A , deeply understand the problem find all the necessary pain points and the conflicts of the stake holders
```

**Attachment:** `C:\Users\cpoth\Downloads\Q6 Maintenance Desk Candidate Brief.pdf`

**Result:** Duplicate of Entry 003 (same text and attachment, re-sent). No new work
performed; same analysis stands.

---

## Entry 005 — 2026-12-16

**Raw prompt:**

```text
create a prompt.md file and log all the prompts from now
```

**Result:** Created this file. Entries 001–004 were backfilled from the current
session; all subsequent prompts will be appended below in the same format.

**Note:** The brief names the required artifact `PROMPTS.md`, so that filename was
used instead of the literal `prompt.md`.

---

## Entry 006 — 2026-12-16

**Raw prompt:**

```text
are priyas metrics necessary are they top prioirty explain the stakes
```

**Result:** Argued that the metrics themselves are not top priority, but the
event/transition data that makes them computable is; separated Priya's asks into
structural requirements (timestamps, WO typing, part linkage) vs deferrable
reporting (MTTR/MTBF averages), and ranked the real-time AT_RISK flag above the
retrospective numbers.

---

## Entry 007 — 2026-12-16

**Raw prompt:**

```text
How do you handle Arun's 2 AM emergency breakdown on M05 needing SP-BRG-6205 when on_hand = 3, reserved = 3, and 
available = 0?
 Which reserved PM should lose its bearing if emergency preemption is allowed (M01's PM tomorrow vs. M09's PM in 2 days),
and how do you notify Priya and Mohan atomically?
 How do you compute MTTR and MTBF accurately when WO-399 is a Planned PM and WO-401 is still OPEN 
(WAITING_FOR_PARTS)?
 How do you prevent duplicate Purchase Requisition alerts when two technicians consume the last two filters concurrently



so how do you suggest we plan on solving the problem and the conflict also research how does the industry prevents /mitigates this problems from happening and report 

my initial views on how we solve this
Allow emergency consumption by overriding one PM reservation
M09 should lose its bearing coz its due it on nov 12
mttr for only wo 398 and 400
maintain only one active PR per spare item, more of a concurrency problem
```

**Result:** Evaluated each of the four initial views, proposed a reservation-transfer
preemption policy (M09 as donor, driven by replenishment runway rather than date
alone), a transaction + outbox design for atomic notifications, explicit
MTTR/MTBF definitions with sample calculations, and a unique-index/atomic-update
approach to PR deduplication. Added an industry-practice report based on direct
reference sources (MTBF/MTTR, AOG, cannibalization, spare-part management,
reorder point/safety stock, ISO 55000, transactional outbox). Web search was
returning HTTP 402, so vendor-specific CMMS/ERP behavior was not verified and was
described only as a general pattern.

---

## Entry 008 — 2026-12-16

**Raw prompt:**

```text
explain me the holistic view of our solution with respect to all the facts found through the research and how are we exactly solving that issue
```

**Result:** Presented one end-to-end narrative tying the researched facts (metric
definitions, censoring, ROP/safety stock, AOG priority, cannibalization, ERP
reservations, outbox/concurrency) to each concrete mechanism in the design: the
stock ledger + reservation transfer, the donor policy, AT_RISK/expedite/backorder
priority, metric views, and PR dedup — traced step-by-step through the 02:15 M05
event and measured against each stakeholder's pain point.

---

## Entry 009 — 2026-12-16

**Raw prompt:**

```text
ok start writing the design ,assumptions and decisions file only one correction for reorder point calculation	use available, not on_hand
```

**Result:** Created `DESIGN.md`, `ASSUMPTIONS.md` and `DECISIONS.md`. Applied the
correction: the replenishment trigger is `available <= reorder_point` (with a
single ACTIVE PR acting as the on-order suppression), not `on_hand <= reorder_point`.
Recorded the correction as decision D-11 with the superseded rule and a regression
test (AC-09). Also re-derived the M09 donor choice as a lead-time-independent
dominance argument (truth table over three lead-time regimes).

---

## Entry 010 — 2026-12-16

**Raw prompt:**

```text
keep the document writes compact and high level as mentioned according to the rules
```

**Result:** Checked §A of the brief: `DESIGN.md` is capped at 1–2 pages and
`DECISIONS.md` has a required structure. Rewrote `DESIGN.md` to ~2 pages,
condensed `ASSUMPTIONS.md` to a short risk table, and restructured `DECISIONS.md`
into the mandated summary ("What works / What partly works / What I did not do"),
compact ADRs ("Decision / Alternatives / Why / Revisit if") and a
"Where the AI was wrong and how I caught it" section. Renumbering: the ROP
decision is now D-06 and the compact design no longer carries AC ids, so the
D-11 / AC-09 references in entry 009 are superseded.

---

## Entry 011 — 2026-12-16

**Raw prompt:**

```text
ok lets start the build thorughly based on the plan generated , remember this is a prototype so keep everything robust , build according to the agreed architecture
```

**Result:** Began the prototype build from the agreed design: Python 3.13
standard library HTTP server + SQLite (WAL, `BEGIN IMMEDIATE`), a domain layer
(stock operations, reservations, preemption, WO events, requisitions), a donor
policy layer, metric views, seed of the brief's data, a vanilla JS UI, and an
acceptance suite. No third-party dependencies; target run command `python app.py`.
Implementation was still in progress when the next prompt arrived.

---

## Entry 012 — 2026-12-16

**Raw prompt:**

```text
whats the progress push current code and continue towards the build also we have to wrap up fast
```

**Result:** Reported that only the design documents were committed; pushed the
pending prompt log. Began the prototype: SQLite schema and seed,
transaction-safe domain operations, donor policy, metrics, JSON API, PIN login,
and the vanilla JS desk UI. The test suite and README were still outstanding at
the next prompt; corrected this entry so it does not overstate what was done.

---

## Entry 013 — 2026-12-16

**Raw prompt:**

```text
push the current code and resume
```

**Result:** Committed the schema, seed and domain layer, then the HTTP server
and web UI, and pushed to `origin/main`. Resumed with the remaining build:
acceptance tests, README run steps, and the document reconciliation.

---

## Entry 014 — 2026-12-16

**Raw prompt:**

```text
commit the latest code and then resume
```

**Result:** Committed the acceptance suites, POST-body draining fix, run steps
and the reconciled design documents, then pushed. Committed the reflection
write-up separately and resumed final verification of the running app.

---

## Entry 014 — 2026-12-16

**Raw prompt:**

```text
give me a short typed document explaining your 
design choices, trade-offs, and where the AI tool helped or misled you. based on the project
```

**Result:** Created `REFLECTION.md` from the project's own records
(`DESIGN.md`, `DECISIONS.md`, `ASSUMPTIONS.md`, `PROMPTS.md`, schema/domain
code and tests): five design choices (reservation-transfer preemption with
the M09 lead-time dominance proof, append-only ledgers, database invariants,
`available`-basis minimum-restore PRs, censored metrics with `n`), a
trade-offs table, and the AI's help vs errors (reorder basis, MTTR endpoint,
impossible regression test, incomplete donor proof, PDF extraction garbling,
overlong first draft and overstated progress reports). No test-suite pass
claim is made in the document: repeated local runs of the (still-evolving,
untracked) test suite gave inconsistent results.

<!-- Append new entries below this line. -->
