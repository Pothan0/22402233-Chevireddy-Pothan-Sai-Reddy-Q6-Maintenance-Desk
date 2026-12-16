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

<!-- Append new entries below this line. -->
