# ASSUMPTIONS.md — Maintenance Desk, Unit-2

**2026-12-16** · with `DESIGN.md`, `DECISIONS.md`, `PROMPTS.md`

Only things the brief does **not** state. Each is falsifiable: what breaks if it is wrong, and who can confirm it.

| ID | Assumption | If wrong / validate with |
|---|---|---|
| **A-01** | Review instant = **2026-11-10 02:15 IST** (WO-401 report). All "hours away" figures start here. | Slack shifts; the donor *ordering* does not (due dates are a constant 22h apart). Priya. |
| **A-02** | A PM needs its **full kit**; partial kits cannot start. | Donor rule "kit stays complete" changes; M01 could donate and still run. Priya — biggest policy assumption. |
| **A-03** | Every reservation belongs to a work order; PM WOs are materialised **7 days** before the due date. | The M05 PM reservation (5 days out) would have no holder. A 72h horizon is too short for the sample; the exact horizon is Priya's / Mohan's call. |
| **A-04** | One site, one crib, one LAN host; SQLite (WAL) is sufficient. | Row-lock reasoning changes; a cluster needs explicit `FOR UPDATE`. Prakash. |
| **A-05** | "Available" means `on_hand − reserved`. | Verified on all four rows (3−3=0, 2−1=1, 6−1=5, 1−0=1). Already confirmed. |
| **A-06** | Seed counts and reservations are accurate, including the overdue M07 PM's filter. | Invariants are enforced on fiction. Mohan needs a physical count. |
| **A-07** | ROPs (4/2/3/3) are current and owned by planning. | The desk automates a stale policy. Planning / Mohan. |
| **A-08** | **Lead time, order quantity and service level are unknown.** | AT_RISK cannot prove feasibility; `decide_by` falls back to 4h; PR qty is minimum-restore. Planning — highest-value missing input. |
| **A-09** | "Expedite" can achieve a lead time `L`; supplier capacity is not modelled. | The "first unit back to the donor" promise has no ETA. Procurement. |
| **A-10** | WO-401 is still open and has **no timestamp** for entering `WAITING_FOR_PARTS`. | Wait time is `NULL`, not 0; flag `WAITING_SINCE_UNKNOWN`. Priya. |
| **A-11** | Metrics: MTTR ends at `RESOLVED`; PMs excluded from MTTR/MTBF; open WOs appear only as open age. | Different definitions give different numbers (2h40m vs 3h07m30s). Priya asked for this split. |
| **A-12** | `reported_at` is the operator's call time, not failure onset. | MTTR/MTBF understate the detection delay; no data to correct it. Arun. |
| **A-13** | Calendar hours, no shift/working-time calendar. | Overnight jobs look longer. Prakash / shift policy. |
| **A-14** | Tier-1/2 proxies consequence; ₹40,000/hour applies to Tier-1 (Arun's figure for M05). | Tier-based donor ranking and the pre-authorisation economics change. Plant Manager / finance. |
| **A-15** | Unit prices are purchase costs, not carrying or stockout costs. | The "1 hour = 4.7 bearings" comparison needs restating. Finance. |
| **A-16** | Partial receipts are allowed and keep the PR open. | `received_qty` and allocation logic would simplify away. Mohan. |
| **A-17** | Movements are recorded at handover, not at pick/request time. | Wrench attribution shifts by the pick-to-handover delay. Mohan / Arun. |
| **A-18** | PINs identify roles for a LAN-only tool; they are **not** security. | Real auth is required if exposed beyond the LAN. Prakash. |
| **A-19** | One open breakdown WO per asset; a repeat call is a note on the existing WO. | Duplicate reports need merging and poison MTBF. Priya. |
| **A-20** | Night preemption of a Tier-1 breakdown against a **PM** reservation is pre-authorised, with next-day audit; cross-tier grabs and "no safe donor" need the approver. | If everything needs approval, the 2 AM flow blocks — the failure the brief describes. Plant Manager must sign. |
| **A-21** | Outbox delivery is at-least-once; duplicate alerts are acceptable if the feed de-duplicates. | Exactly-once needs a broker; out of scope for one host. Prakash. |
| **A-22** | The brief gives no separate closure timestamp for historical WOs; the seed uses `resolved_at` as the CLOSED event time for WO-398/399/400. | If closure really happened later, event order is still right but "time to close" is understated. Priya. |

**Deliberately not assumed:** a lead time (would be invented); `on_hand` as the replenishment basis (hides reservations); a finish time for WO-401 (censored, not zero); permission to skip a PM (AT_RISK forces a decision); statistical sufficiency of four work orders (publish `n`, label provisional).

**Most dangerous three**

1. **A-08 — lead times.** Donor choice survives, but the *recovery* half (feasibility, ETA, first-unit promise) does not. Symptom: every preemption stays AT_RISK until manually rescheduled.
2. **A-06 — physical count.** A crib with unrecorded grabs makes the ledger confidently wrong.
3. **A-02 — full kit.** The only assumption that can change the donor itself; if M01 can run with 1 of 2 bearings, revisit the choice.
