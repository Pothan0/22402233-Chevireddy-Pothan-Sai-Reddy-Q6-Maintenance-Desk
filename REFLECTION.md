# Reflection — design choices, trade-offs, and the AI's help and errors

**Maintenance Desk (Unit-2)** · 22402233-Chevireddy-Pothan-Sai-Reddy-Q6
Companion to `DESIGN.md`, `DECISIONS.md`, `ASSUMPTIONS.md`, `PROMPTS.md`.

## 1. What I built, in one sentence

A single-host prototype (`python app.py`, Python stdlib + SQLite) that keeps the
spare-parts ledger honest at 02:15: who holds what, what an emergency transfer
did to a donor PM, and what the reliability numbers may legitimately claim.

## 2. Design choices and why

1. **Preemption transfers a reservation; it never overrides one.** The 02:15
   bearing issue closes M09's PM reservation (`PREEMPTED`), opens an
   `EMERGENCY` reservation for WO-401, then issues against it (`on_hand` 3→2,
   `reserved` 3→2, `available` stays 0). Decrementing `available` directly
   would produce `available = −1` — a number no screen, count, or audit can
   believe. M09 is the donor, not M01, by a deterministic ranking
   (already-infeasible → same-asset → kit complete → tier → greatest slack),
   and by a three-regime proof: for lead times `<29h45m`, `29h45m–51h45m`, and
   `≥51h45m`, M09 (51h45m runway) weakly dominates M01 (29h45m). The choice
   therefore survives the missing lead-time data.
2. **Append-only history, mutable status is only a projection.** Every WO
   transition writes a `wo_events` row and every stock change a
   `stock_movements` row, with SQLite triggers forbidding UPDATE/DELETE on
   both ledgers and integrity views reconciling counters against them.
   WO-401's missing `WAITING_FOR_PARTS` timestamp is stored as a flagged gap
   (`WAITING_SINCE_UNKNOWN`) and its wait time is `NULL`, never zero.
3. **Invariants live in the database, not in UI checks.** `reserved ≤ on_hand`,
   guarded `UPDATE … WHERE on_hand − reserved ≥ qty`, `BEGIN IMMEDIATE`
   transactions, and partial unique indexes (one ACTIVE reservation per
   spare×WO, one ACTIVE PR per spare, one open breakdown per asset). The
   concurrency race is settled by the index, with `ON CONFLICT DO NOTHING` as
   the correct loser behaviour — no second PR, no second alert.
4. **Reorder on `available`, order the minimum restore.** Trigger:
   `available ≤ reorder_point`, no ACTIVE PR, no PR closed in the last
   60 minutes; quantity `ROP − available + 1` so the receipt lands strictly
   above ROP and cannot re-trigger. An expedited PR raised by a preemption
   allocates its first unit back to the donor PM, who stays `AT_RISK` with a
   `decide_by` deadline until restored or formally rescheduled.
5. **Metrics are defined, censored, and carry their `n`.** MTTR ends at
   `RESOLVED`, covers breakdowns only: **3h07m30s (n=2)**; wrench time and
   parts-wait come from event intervals; MTBF M05 is **84h (n=1)** and M01 is
   "insufficient", never 0 or ∞. `n < 5` is labelled provisional, open WOs
   show as open age, and there are deliberately no per-technician rankings.

## 3. Trade-offs I accepted

| Choice | Gained | Paid |
|---|---|---|
| Reservation rows + two append-only ledgers | "Whose stock is this?" is a query; full audit trail | More tables, code and reconciliation views than a counter + status column |
| Pre-authorised night preemption | M05 (₹40,000/hr down) never waits for a 2 AM approval | Donor PM certainty is spent; compensated by expedite, first allocation and `decide_by` — but recovery is *unprovable* without lead times |
| Minimum-restore PR quantity (`+1`) | Cannot loop on ROP; one PR per episode guaranteed | Not economic: no EOQ, order-up-to level or service level (no data to derive them) |
| SQLite (WAL) + stdlib HTTP, vanilla JS | Zero dependencies, `python app.py`, one-host LAN fit | Single writer, PIN "auth" is not security, no scale-out |
| Transactional outbox, at-least-once, in-app delivery | State and notification intent commit atomically; consumers de-duplicate on id | No email/SMS transport built; delayed or duplicated alerts possible by design |
| Full-kit PMs, one open breakdown per asset | Clean donor ranking and unpoisoned MTBF | Two policy assumptions (A-02, A-19) that Priya must confirm; either can change the donor or need WO merging |

The most dangerous unknowns are the ones I refused to invent: per-spare lead
times (A-08 — without them `AT_RISK` can say "at risk by *decide_by*", not
"recoverable"), an unverified physical stock count (A-06), and whether a PM
may run on a partial kit (A-02 — the only assumption that can change the
donor itself).

## 4. Where the AI tool helped

- **Turned my rough intuitions into mechanisms.** My starting views
  ("override a PM reservation; M09 loses its bearing; MTTR on WO-398/400
  only; one active PR per spare") became, respectively: a reservation
  *transfer* instead of a decrement, a lead-time-independent dominance proof,
  censored metric definitions, and a partial unique index instead of a
  check-then-insert race. The donor ranking, outbox, and `AT_RISK` deadline
  are all stronger than any of my first formulations.
- **Mapped the stakeholders and the industry patterns** (cannibalisation/AOG
  priority, transactional outbox, reorder-point vs safety stock) and traced
  one end-to-end 02:15 narrative through every role's pain point.
- **Built fast and structurally**: schema with enforced invariants, seeded
  brief data, domain operations in single transactions, JSON API, UI, and
  tests encoding the hard cases (available-basis ROP, donor at 10/40/60 h
  lead times, concurrent PR creation, censored metrics).

## 5. Where the AI misled me — and how I caught it

1. **Reorder basis.** Its first draft triggered on `on_hand ≤ ROP`. Wrong:
   `on_hand` includes units already promised to PMs, so the crib looks
   healthy with zero free stock. Caught against Mohan's "whenever **free
   stock** drops…" wording; fixed to `available`, with a regression case
   (`on_hand 5, reserved 3, ROP 4` must raise a PR).
2. **MTTR endpoint.** It first filtered to `status = CLOSED`. The lifecycle
   defines `RESOLVED` as "machine operational" and `CLOSED` as
   administrative; slow paperwork would have inflated repair time. Corrected
   to `resolved_at IS NOT NULL` (including the PM WO gives 2h40m; counting
   the open WO-401 as zero gives 2h05m — both wrong answers are now shown
   explicitly in the metrics output).
3. **An impossible regression test.** It proposed asserting `on_hand ≤ ROP`
   while `available > ROP` — impossible, since `available ≤ on_hand`. Caught
   while testing the test; rewritten to the case that actually separates the
   two rules.
4. **An incomplete proof.** "M09 has more runway" did not answer "what if
   lead time is 40 hours?" The three-regime table (choice 1 above) is the
   proof; the intuition alone was not.
5. **Tooling failures presented confidently.** It tried reading the brief PDF
   directly (unsupported), then `pdftotext -layout` silently garbled the
   spares table; only cross-checking with a second extractor (PyMuPDF)
   caught the shifted columns. Web search also returned HTTP 402, so
   vendor-specific CMMS claims were *not* verified and are described only as
   general patterns.
6. **Process narration outran reality.** A ~600-line first design draft
   violated the brief's 1–2 page rule (cut after review), and two progress
   reports overstated the build state before tests/README existed; the
   prompt log was corrected rather than left flattering.

**Lesson:** the AI was strong at mechanisms, structures and first drafts,
and weak exactly where the brief was subtle — definitions (RESOLVED vs
CLOSED, free vs on-hand), proofs under missing data, and its own status
claims. Every load-bearing number in this project was re-derived from the
seed data or encoded as a test before I trusted it.
