# DECISIONS.md — Maintenance Desk, Unit-2

**2026-12-16** · with `DESIGN.md`, `ASSUMPTIONS.md`, `PROMPTS.md`

## Summary

**What works**

- All four open questions answered end-to-end: emergency preemption, donor choice, MTTR/MTBF, PR de-duplication.
- The M09 donor choice is proven **lead-time-independent** (dominance over three lead-time regimes), so it survives the missing data.
- Metric numbers are reproducible from the sample: MTTR 3h07m30s (n=2), wrench 2h45m, MTBF M05 84h (n=1), open age shown separately.
- Stock invariants are structural (`CHECK reserved ≤ on_hand`, partial unique indexes), not UI checks.
- One PR per low-stock episode is a database invariant; the concurrency race loses at the index.
- A runnable prototype ships with the documents: standard-library HTTP server + SQLite + vanilla JS UI, PIN roles, append-only ledgers, and 23 acceptance tests (`README.md` has exact steps).

**What partly works**

- Compensation for the donor PM is designed but unprovable: without lead times, AT_RISK can say "at risk" and "decide by", not "recoverable by Friday".
- PR quantity is minimum-restore (`ROP − available + 1`), not economic — no EOQ, order-up-to level or service level exists in the data.
- Notification delivery is in-app only; the outbox and idempotency are ready, the email transport is not built.
- Preemption approval is one manager flag on the issue action; there is no separate approval inbox or multi-step audit queue.

**What I did not do**

- Email/SMS delivery, EOQ/forecasting, multi-site tenancy, charts, supplier management, financial postings, a production identity provider.
- Automated action when `decide_by` passes: the flag escalates visually but does not reschedule a PM by itself.

---

## ADRs

*Append-only. A reversal is a new entry or an explicit "supersedes".*

### D-01 — Preemption transfers a reservation; it never overrides one
**Decision:** close the donor's reservation (`PREEMPTED`), open one for the requester (`EMERGENCY`), then issue against it. `on_hand` and `reserved` both drop by one; `available` never moves.
**Alternatives:** decrement `available` (goes negative); block the issue (the current failure); take stock without recording it.
**Why:** the naive decrement produces `available = −1`, which cannot exist physically and contradicts every screen. The transfer keeps the books true and leaves an audit trail.
**Revisit if:** a part can be consumed without a reservation ever existing (walk-in issue) — then `ISSUE_FREE` must be audited the same way.

### D-02 — Append-only events are the source of truth
**Decision:** every status change writes `wo_events` (`from`, `to`, `at`, `actor`, `reason`); `status` is a cached projection. Imported rows with an unknown transition time carry `data_gap_reason` and are excluded from time metrics.
**Alternatives:** mutable status + `updated_at` only; an external log service.
**Why:** Priya's metrics need transition timestamps, and the brief already requires them. A single status column cannot reconstruct wait time — WO-401 proves it.
**Revisit if:** event volume ever makes projections too slow (not at one site).

### D-03 — Reservations are rows with holders, not a counter
**Decision:** `(wo_id, spare_id, qty, status, priority, created_at, closed_at)`; `spares.reserved` is a denormalised counter reconciled against ACTIVE rows.
**Alternatives:** derive `reserved` on every read; a separate allocation service.
**Why:** "whose stock is this?" must be a query, not a phone call. Donor ranking is impossible without holders.
**Revisit if:** the reconciliation view ever shows drift — that is a bug, not a reason to change the model.

### D-04 — Donor policy: eligibility, then a deterministic ranking
**Decision:** breakdowns may preempt PM reservations only; requester tier ≤ donor tier (else approver); rank by PM that can still recover → same-asset PM → kit stays complete → lower tier → greatest slack → later due date → approver.
**Alternatives:** first-come-first-served by reservation age; approval on every preemption; round-robin.
**Why:** the same state must always produce the same donor, with a displayable reason. FCFS ignores criticality and runway.
**Revisit if:** A-02 fails (partial kits allowed) — rule "kit stays complete" changes the answer.

### D-05 — M09 is the donor at 02:15
**Decision:** preempt M09's bearing, not M01's. M09's PM is 51h45m away; M01's is 29h45m away; both kits break either way.
**Alternatives:** donate M01; refuse the issue; wait for a purchase.
**Why:** over three lead-time regimes (`< 29h45m`, `29h45m–51h45m`, `≥ 51h45m`) M09 weakly dominates. M01 has less runway, so donating M01 can only make the worse outcome worse. ₹40,000/hour of downtime against an ₹8,500 part settles the rest.
**Revisit if:** the due-date gap changes, or A-02 allows M01 to run with 1 of 2 bearings.

### D-06 — Reorder on `available`, not `on_hand`
**Decision:** trigger when `available ≤ reorder_point`, no ACTIVE PR, no PR closed in the last 60 min; quantity `max(ROP − available + 1, 1)`.
**Alternatives:** `on_hand ≤ ROP` (the first draft); `available < ROP`; ordering exactly to ROP.
**Why:** reservations are where demand becomes real. `on_hand 5 / reserved 3 / ROP 4` is two units short but looks healthy by `on_hand`. The `+1` prevents landing exactly on ROP and re-triggering forever.
**Revisit if:** planning supplies an order-up-to level — then quantity becomes `S − available` instead of the `+1` heuristic.

### D-07 — One ACTIVE PR per spare, enforced by a partial unique index
**Decision:** `UNIQUE(spare_id) WHERE status='ACTIVE'`; insert with `ON CONFLICT DO NOTHING`; PR closes only at full receipt.
**Alternatives:** check-then-insert in application code; one PR per issue event.
**Why:** the race is between two transactions, so only the database can settle it. A no-op is the correct loser behaviour — no error, no second alert.
**Revisit if:** partial receipts must close a PR (they must not — that would re-arm the index mid-episode).

### D-08 — Notifications commit with the state change
**Decision:** the transaction writes one `notifications_outbox` row per recipient with a deterministic `dedupe_key`; a relay delivers at least once; consumers de-duplicate on id.
**Alternatives:** SMTP inside the transaction; send after commit; a message broker.
**Why:** "atomic" means state and intent commit together. Inside the transaction holds locks; after commit loses messages on a crash.
**Revisit if:** delivery must be exactly-once — that requires a transactional broker, not a single host.

### D-09 — Metric definitions are explicit and censored
**Decision:** MTTR = `resolved_at − reported_at` over breakdowns (PMs excluded); wrench and parts wait from `wo_events`; open WOs reported as open age, never inside MTTR; every figure carries `n`, `n < 5` provisional.
**Alternatives:** average all WOs (gives 2h40m); treat open WOs as zero (gives 2h05m); closed-only population.
**Why:** the brief's lifecycle defines `RESOLVED` as operational and `CLOSED` as administrative; an unfinished repair is censored, not fast.
**Revisit if:** Priya wants a different interval — the definition ships with the number, so it can change without migrating data.

### D-10 — AT_RISK is a flag with a decision deadline
**Decision:** `at_risk_reason`, `at_risk_since`, `decide_by = pm_due − max(lead_time, 4h)` on the PM WO; clears only on an allocated receipt or an approver-recorded reschedule.
**Alternatives:** an `AT_RISK` status; a free-text note.
**Why:** a flag with no deadline is silent failure with extra steps. Keeping it out of `status` means metric filters never special-case it.
**Revisit if:** the approver role is unavailable at night — then the deadline needs an auto-reschedule policy, which is a management decision.

### D-11 — Build the slice, cut the rest
**Decision:** ship PIN roles, stock board, preemption, WO events, PM protection, ROP requisitions, metrics, alerts, SQLite persistence. Cut email, approval UI, EOQ, multi-site, charts, suppliers, finance.
**Alternatives:** a full CMMS; a read-only dashboard.
**Why:** 90 minutes buys either breadth or trustworthy invariants. A dashboard would reproduce the failure to act.
**Revisit if:** the assessment is extended — the cut list is the backlog, in that order.

### D-12 — No per-technician productivity metrics
**Decision:** metrics are per asset and per WO; `actor` exists for audit only.
**Alternatives:** per-technician MTTR/response leaderboards.
**Why:** a leaderboard incentivises fast closures, under-reported waits and avoided hard jobs — the opposite of what Priya needs.
**Revisit if:** never as a ranking; aggregate training analysis is a different use.

---

## Where the AI was wrong and how I caught it

1. **Reorder basis.** The first `DESIGN.md` draft compared `on_hand` with the reorder point. Wrong: `on_hand` includes units already promised to PMs, so a crib can look healthy while free stock is zero. Caught by the reviewer's correction and by Mohan's wording, "whenever **free stock** drops at or below reorder_point". Fixed to `available`, with a regression test (`on_hand 5 / reserved 3 / ROP 4` must raise a PR).
2. **MTTR end point.** The first answer filtered MTTR to `status = CLOSED`. The brief's lifecycle defines `RESOLVED` as the machine being operational and `CLOSED` as administrative, so a slow close would have inflated repair time. Corrected to `resolved_at IS NOT NULL`.
3. **An impossible regression test.** The ROP test originally asked for `on_hand ≤ ROP` but `available > ROP` — impossible, since `available = on_hand − reserved ≤ on_hand`. Caught while testing the test; rewritten to the case that actually distinguishes the two rules.
4. **The donor proof was incomplete — twice.** The first justification for M09 was "more runway": right direction, but it did not answer "what if lead time is 40h?" The three-regime table shows M09 dominates for *every* lead time, which is a proof rather than an intuition. The first implementation then ranked *already-infeasible* PMs first ("donating adds no new harm"). The lead-time test at 40h caught it choosing M01: M01 cannot recover before its PM anyway, so donating to it loses a PM, while M09 can still recover. Fixed to feasible-first; M09 wins every regime again.
5. **Document length.** The first design draft ran to ~600 lines against a **1–2 page** rule in the brief. Caught by review; cut to about two pages, with the rationale kept here.
