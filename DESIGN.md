# DESIGN.md — Maintenance Desk, Unit-2

**2026-12-16** · with `ASSUMPTIONS.md`, `DECISIONS.md`, `PROMPTS.md`

**Thesis.** Stock is stored as a quantity without commitments, work orders as a status without history. Hence "Available = 0" beside three bearings, a PM that silently loses its kit, and metrics nobody can compute. The fix: **reservation rows** for intent, **append-only events** for history, and one rule — an emergency **transfers** a commitment and compensates the donor.

---

## 1. What the data proves

Seed instant **2026-11-10 02:15 IST**; `available = on_hand − reserved` (verified on every row).

| Spare | on_hand | reserved (holders) | available | ROP | Free ≤ ROP? | PR exists? |
|---|---|---|---|---|---|---|
| SP-BRG-6205 | 3 | 3 (M01 2, M09 1) | 0 | 4 | **yes** | none |
| SP-BELT-HTD | 2 | 1 (M05 PM) | 1 | 2 | **yes** | none |
| SP-FILT-10U | 6 | 1 (M07 PM) | 5 | 3 | no | — |
| SP-COOL-20L | 1 | 0 | 1 | 3 | **yes** | none |

- The shortage was **predictable**: three of four spares are at or below ROP on free stock, with no requisition open.
- `available = 0` is correct and useless — it cannot say "one belongs to M09, which has 51h45m of runway".
- WO-401 has **no timestamp** for entering `WAITING_FOR_PARTS`; its wait time is unknown, not zero.

---

## 2. Model

| Operation | Δ on_hand | Δ reserved | Δ available | Precondition |
|---|---|---|---|---|
| `RECEIPT` | +q | 0 | +q | against a PR |
| `RESERVE` | 0 | +q | −q | `available ≥ q` |
| `RELEASE` | 0 | −q | +q | ACTIVE reservation |
| `ISSUE_FREE` | −q | 0 | −q | `available ≥ q` |
| `ISSUE_RESERVED` | −q | −q | **0** | ACTIVE reservation |
| `PREEMPT` | **0** | **0** | **0** | donor ACTIVE; recipient eligible |

`PREEMPT` closes the donor's reservation and opens the recipient's; no total moves. That is why the 2 AM grab is a transfer, not `available -= 1` — the naive version creates `available = −1`, which the next three screens contradict.

**Invariants, enforced by the database:** `on_hand ≥ 0`, `reserved ≥ 0`, `reserved ≤ on_hand`; `reserved` equals the sum of ACTIVE reservations; one ACTIVE reservation per (spare, WO), one ACTIVE PR per spare, one open breakdown WO per asset. Events and movements are append-only; `status` is a projection of the last event, and imported rows with unknown transition times are flagged, not guessed.

**Tables:** `work_orders`, `wo_events`, `reservations`, `stock_movements`, `spares`, `pm_plans`, `purchase_requisitions`, `preemptions`, `notifications_outbox`, `users`, `sessions`, `app_state`.

---

## 3. Q1/Q2 — the 02:15 emergency

**Eligibility:** breakdowns only, against **PM** reservations, requester tier ≤ donor tier (else approver), same-asset PM allowed. **Ranking:** PM that can still recover → same-asset PM → kit stays complete → lower tier → greatest slack (`pm_due − now − lead_time`) → later due date → approver.

**One transaction:** try free stock (`UPDATE ... WHERE on_hand − reserved ≥ qty`); else rank donors and show the reason; `PREEMPT` (donor → `PREEMPTED`, requester → `ACTIVE`, donor PM → `AT_RISK` + `decide_by`); `ISSUE_RESERVED` (`on_hand −1`, `reserved −1`); idempotent expedite with `allocate_first_to = donor`; outbox rows for Priya, Mohan and the manager.

| Step | on_hand | reserved (M01 / M09 / WO-401) | available |
|---|---|---|---|
| seed | 3 | 2 / 1 / 0 | 0 |
| transfer | 3 | 2 / 0 / 1 | 0 |
| issue | 2 | 2 / 0 / 0 | 0 |

**Why M09** — 51h45m of runway against M01's 29h45m, and the choice is **lead-time-independent**:

| Lead time `L` | Donor M09 | Donor M01 |
|---|---|---|
| `< 29h45m` | both PMs recover | both recover → tie, M09 has more buffer |
| `29h45m – 51h45m` | both recover | **M01's PM is lost** |
| `≥ 51h45m` | M09's PM lost, M01 fine | M01's PM lost, M09 fine → tie, M09 can re-plan |

M09 weakly dominates in every regime, so unknown lead times do not change the donor. M05 loses ₹40,000/hour against an ₹8,500 part — one hour is 4.7 bearings — so the transfer is pre-authorised, not approved at 2 AM. The shortage is *moved*, not removed: M09 gets an expedite and first claim on the next receipt; `decide_by` forces a reschedule if recovery is impossible.

**Atomic notification:** state, reservation delta, AT_RISK, PR change and one outbox row per recipient commit together; a relay delivers at least once and consumers de-duplicate on id. Priya sees the AT_RISK and its deadline; Mohan sees the movement and the expedited PR.

---

## 4. Q3 — MTTR and MTBF

| Metric | Population | Interval |
|---|---|---|
| **MTTR** | breakdowns with `resolved_at` | `resolved_at − reported_at` (response + wrench + parts wait) |
| **Wrench** | same | sum of `IN_PROGRESS` intervals from events |
| **Parts wait** | same | sum of `WAITING_FOR_PARTS` intervals; `NULL` if a transition time is missing |
| **MTBF** | breakdowns, not cancelled | `prev.resolved_at → next.reported_at`, same asset |
| **Open age** | breakdowns not yet resolved | `now − reported_at`, reported separately |

- **Site MTTR = (3h00 + 3h15)/2 = 3h07m30s, n = 2.** Wrench 2h45m; parts wait 0; response 22m30s.
- **MTBF M05 = 11-06 14:15 → 11-10 02:15 = 84h, n = 1.** M01: one breakdown, zero intervals → "insufficient", never 0 or ∞.
- **WO-399 (PM) excluded; WO-401 (open) excluded from MTTR and shown as open age** (8h at 10:15), with wait time `NULL`.
- Wrong answers to avoid: including WO-399 gives **2h40m**; counting WO-401 as 0h gives **2h05m**. Every figure carries `n`; `n < 5` is labelled provisional.

---

## 5. Q4 — replenishment

```
trigger  : available <= reorder_point
           AND no ACTIVE requisition AND no requisition closed in the last 60 min
quantity : max(reorder_point - available + 1, 1)   -- lands strictly above ROP, so it cannot re-trigger
```

`available`, not `on_hand`: reservations are where demand becomes real. A part with `on_hand 5`, `reserved 3`, `ROP 4` looks healthy by `on_hand` and is two units short by free stock. The `+1` avoids ordering exactly to ROP and looping forever.

One PR per episode is a database invariant, not an application check:

```sql
CREATE UNIQUE INDEX one_active_pr
  ON purchase_requisitions(spare_id) WHERE status = 'ACTIVE';
-- INSERT ... ON CONFLICT DO NOTHING
```

The PR stays ACTIVE through partial receipts, closes at full quantity, then re-arms. The stock guard is separate: it protects the shelf; the index protects the inbox.

---

## 6. The 90-minute slice

**In:** PIN roles; stock board with holders; preemption; WO events; PM protection; ROP requisitions; metrics with `n`/censoring; alerts; SQLite persistence. **Out:** email, approval screens, EOQ, multi-site, charts, suppliers, finance. Rule: every screen is backed by an invariant or an event.

---

## 7. Open questions

Lead times per spare (AT_RISK cannot prove feasibility), partial-kit policy (if M01 can run with 1 of 2, revisit D-05), and who authorises a PM reschedule. Tracked in `ASSUMPTIONS.md`, with the three most dangerous flagged there.
