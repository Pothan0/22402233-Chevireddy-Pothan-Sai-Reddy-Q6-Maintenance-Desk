# Unit-2 Maintenance Desk

A working prototype for the Q6 candidate brief: spares, work orders and
reliability in one ledger. Python standard library only — no pip install, no
external services.

## Run it

Requirements: **Python 3.11+** (built and tested on 3.13.5), SQLite 3.35+.

```powershell
cd C:\Users\cpoth\Desktop\aceaitest
python app.py
```

Open **http://127.0.0.1:8080**. The database `maintenance.db` is created and
seeded on first run. Stop with `Ctrl+C`.

| User | Role | PIN |
|---|---|---|
| Priya (Reliability) | Manager | `1111` |
| Mohan (Stores) | Stores | `2222` |
| Arun (Night Shift) | Technician | `3333` |

Useful flags:

```powershell
python app.py --reset                 # delete and reseed the demo database
python app.py --port 8099             # different port
python app.py --db C:\temp\demo.db    # different database file
```

The scenario clock starts at **2026-11-10 02:15 IST** and only moves when a
manager presses `+1h` / `+8h` (or calls `POST /api/clock/advance`). This keeps
the brief's 2 AM story reproducible.

## Tests

```powershell
python -m unittest discover -s tests -t . -v
```

23 acceptance tests cover the seed invariants, exact MTTR/MTBF arithmetic, the
`available`-based reorder point, one-active-PR concurrency, M09 preemption,
receipt allocation, work-order lifecycle, auth/CSRF and the HTTP API.

## Five-minute demo

1. Sign in as **Priya / 1111**. The desk shows one open breakdown (WO-401), one
   overdue PM (M07), and three spares at/below ROP with no PR.
2. Open **WO-401 → Issue part**. Free BRG stock is 0 because M01 and M09 hold
   reservations. Submitting the issue returns a **preemption proposal**, not a
   negative balance: the donor is **PM-M09** (51h45m of runway versus M01's
   29h45m).
3. Confirm **Preempt PM-M09 and issue**. In one transaction the reservation is
   transferred, the part issued, WO-401 resumed, PM-M09 flagged **AT_RISK** with
   a `decide_by`, and expedited `PR-001` opened with first allocation to M09.
4. Go to **Replenishment → Receive 1** on PR-001. The first unit restores M09's
   kit and clears AT_RISK; the PR stays ACTIVE. Receive the remaining 4 and the
   PR closes at `on_hand 7 / reserved 3 / available 4`.
5. Check **Reliability**: MTTR `3h 07m 30s (n=2)` uses WO-398/WO-400 only; the
   PM is excluded; WO-401 is open age, censored — never zero. MTBF for M05 is
   `84h (n=1)` and is labelled provisional.
6. As **Arun / 3333**, report a breakdown and walk it through
   start → waiting → resume → resolve → close. As **Mohan / 2222**, run the
   replenishment check; the trigger uses free stock, not `on_hand`.

## Architecture

```
app.py                  HTTP server, PIN sessions, JSON API, static files
maintdesk/schema.sql    tables, partial unique indexes, append-only triggers, views
maintdesk/db.py         SQLite/WAL helpers, seed data, scenario clock, PIN hashing
maintdesk/domain.py     stock, reservations, donor policy, PRs, WO events, metrics
web/                    vanilla HTML/CSS/JS desk UI
tests/                  unittest domain and HTTP acceptance suites
```

- **One write, one transaction.** Every mutation runs under `BEGIN IMMEDIATE`
  (`db.write_tx`); state and its ledger/outbox rows commit together.
- **The ledger is the truth.** Work-order status is the projection of the last
  append-only `wo_events` row; stock moves only through `stock_movements`.
  Integrity views (`v_*_mismatch`) are exposed at `/api/integrity`.
- **The database enforces the rules.** One ACTIVE PR per spare and one open
  breakdown per asset are partial unique indexes; `ON CONFLICT DO NOTHING`
  makes concurrent losers no-ops. The prototype does not rely on a UI check.
- **Preemption is a transfer, not a decrement.** `PREEMPT_OUT` / `PREEMPT_IN`
  net to zero; `available` never goes negative.
- **ROP on `available`:** trigger when `available ≤ reorder_point`, no ACTIVE PR,
  and no PR closed in the last 60 minutes. Quantity is
  `max(ROP − available + 1, 1)`.
- **Metrics publish their definition:** MTTR = `resolved_at − reported_at` for
  breakdowns; MTBF = previous `resolved_at → next reported_at`; every figure
  carries `n` and is marked provisional below 5. WO-401 has
  `WAITING_SINCE_UNKNOWN`, so its waiting interval is `NULL`, not 0.
- **Notifications are a transactional outbox.** State, dedupe-keyed outbox row
  and PR/AT_RISK changes commit together; delivery is at-least-once.

## Deliberate limits

- PINs are demo authentication for a single LAN host, not production security.
  Sessions are HttpOnly + SameSite=Lax; state-changing calls require the
  `X-Requested-With: fetch` header.
- No email/SMS relay, supplier integration, EOQ, multi-site tenancy or charts.
  The outbox is the integration point.
- Lead times are unknown (see `ASSUMPTIONS.md`), so AT_RISK proves a deadline,
  not that recovery is possible. No per-technician productivity metrics.
- SQLite/WAL and one process are sufficient for the demo; a cluster would need
  explicit row locks or a server database.

## Documents

- `DESIGN.md` — two-page design: model, preemption, metrics, replenishment.
- `ASSUMPTIONS.md` — falsifiable assumptions and what breaks if each is wrong.
- `DECISIONS.md` — brief-format ADRs, including what works and what was cut.
- `PROMPTS.md` — every raw prompt, in order, with the outcome.
