"""Domain operations for the Unit-2 Maintenance Desk.

Every write runs inside one SQLite transaction opened by the caller via
``db.write_tx``. Stock totals and their ledger are updated together; the
database constraints are the last line of defence.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import db


# --------------------------------------------------------------------------- errors


class DomainError(Exception):
    status = 400
    code = "BAD_REQUEST"

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class Unauthorized(DomainError):
    status = 401
    code = "UNAUTHORIZED"


class NotFound(DomainError):
    status = 404
    code = "NOT_FOUND"


class Conflict(DomainError):
    status = 409
    code = "CONFLICT"


class Forbidden(DomainError):
    status = 403
    code = "FORBIDDEN"


class PreemptionRequired(Conflict):
    code = "PREEMPTION_REQUIRED"


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "OPEN": {"IN_PROGRESS", "CANCELLED"},
    "IN_PROGRESS": {"WAITING_FOR_PARTS", "RESOLVED", "CANCELLED"},
    "WAITING_FOR_PARTS": {"IN_PROGRESS", "RESOLVED", "CANCELLED"},
    "RESOLVED": {"CLOSED"},
    "CLOSED": set(),
    "CANCELLED": set(),
}
OPEN_STATUSES = ("OPEN", "IN_PROGRESS", "WAITING_FOR_PARTS")


# --------------------------------------------------------------------------- lookups


def get_user(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute(
        "SELECT id, username, display_name, role FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row:
        raise NotFound("User not found")
    return dict(row)


def get_spare(conn: sqlite3.Connection, spare_id: str) -> dict:
    row = conn.execute("SELECT * FROM spares WHERE id = ?", (spare_id,)).fetchone()
    if not row:
        raise NotFound(f"Spare {spare_id} not found")
    return dict(row)


def get_wo(conn: sqlite3.Connection, code: str) -> dict:
    row = conn.execute(
        "SELECT w.*, a.name AS asset_name, a.tier AS asset_tier, a.cell AS asset_cell, "
        "p.due_at AS pm_due, p.kit_json AS pm_kit_json "
        "FROM work_orders w JOIN assets a ON a.id = w.asset_id "
        "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id "
        "WHERE w.code = ?",
        (code,),
    ).fetchone()
    if not row:
        raise NotFound(f"Work order {code} not found")
    return dict(row)


def _active_reservation(
    conn: sqlite3.Connection, spare_id: str, wo_id: int
) -> dict | None:
    row = conn.execute(
        "SELECT * FROM reservations WHERE spare_id = ? AND wo_id = ? AND status = 'ACTIVE'",
        (spare_id, wo_id),
    ).fetchone()
    return dict(row) if row else None


def _kit_items(wo: dict) -> list[dict]:
    if not wo.get("pm_kit_json"):
        return []
    return json.loads(wo["pm_kit_json"])


def _kit_required(wo: dict, spare_id: str) -> int:
    return sum(int(item["qty"]) for item in _kit_items(wo) if item["spare_id"] == spare_id)


def _donor_kit_complete(conn: sqlite3.Connection, wo: dict) -> bool:
    for item in _kit_items(wo):
        row = conn.execute(
            "SELECT COALESCE(SUM(qty), 0) AS qty FROM reservations "
            "WHERE spare_id = ? AND wo_id = ? AND status = 'ACTIVE'",
            (item["spare_id"], wo["id"]),
        ).fetchone()
        if int(row["qty"]) < int(item["qty"]):
            return False
    return True


def _set_asset_status(conn: sqlite3.Connection, asset_id: str, status: str) -> None:
    conn.execute("UPDATE assets SET status = ? WHERE id = ?", (status, asset_id))


def _refresh_asset_from_work(conn: sqlite3.Connection, asset_id: str) -> None:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM work_orders WHERE asset_id = ? AND type = 'BREAKDOWN' "
        "AND status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS')",
        (asset_id,),
    ).fetchone()
    _set_asset_status(conn, asset_id, "BREAKDOWN" if int(row["n"]) else "RUNNING")


# --------------------------------------------------------------------------- notifications


def notify(
    conn: sqlite3.Connection,
    dedupe_key: str,
    *,
    severity: str,
    title: str,
    body: str,
    now: datetime,
    user_ids: list[int] | None = None,
    role: str | None = None,
    wo_id: int | None = None,
    spare_id: str | None = None,
    pr_id: int | None = None,
) -> list[int]:
    targets: list[tuple[int, str | None]] = []
    if user_ids:
        targets.extend((int(uid), None) for uid in user_ids)
    if role:
        rows = conn.execute(
            "SELECT id FROM users WHERE role = ? AND active = 1 ORDER BY id", (role,)
        ).fetchall()
        targets.extend((int(row["id"]), role) for row in rows)
    # De-duplicate recipients while preserving order.
    seen: set[int] = set()
    created: list[int] = []
    for uid, role_name in targets:
        if uid in seen:
            continue
        seen.add(uid)
        key = f"{dedupe_key}:{uid}"
        cur = conn.execute(
            "INSERT INTO notifications_outbox(dedupe_key, recipient_user_id, recipient_role, "
            "severity, title, body, wo_id, spare_id, pr_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(dedupe_key) DO NOTHING",
            (key, uid, role_name, severity, title, body, wo_id, spare_id, pr_id, db.iso(now)),
        )
        if cur.rowcount:
            created.append(int(cur.lastrowid))
    return created


def _notify_roles(conn: sqlite3.Connection, key: str, **kwargs: Any) -> None:
    now = kwargs.pop("now")
    notify(conn, key + ":manager", now=now, role="MANAGER", **kwargs)
    notify(conn, key + ":store", now=now, role="STORE", **kwargs)


# --------------------------------------------------------------------------- stock


def _movement(
    conn: sqlite3.Connection,
    spare_id: str,
    kind: str,
    qty: int,
    *,
    now: datetime,
    wo_id: int | None = None,
    reservation_id: int | None = None,
    pr_id: int | None = None,
    actor_id: int | None = None,
    note: str | None = None,
) -> None:
    spare = get_spare(conn, spare_id)
    conn.execute(
        "INSERT INTO stock_movements(spare_id, kind, qty, on_hand_after, reserved_after, "
        "wo_id, reservation_id, pr_id, actor_id, note, at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (spare_id, kind, qty, spare["on_hand"], spare["reserved"], wo_id, reservation_id,
         pr_id, actor_id, note, db.iso(now)),
    )


def _reserve_for_wo(
    conn: sqlite3.Connection,
    spare_id: str,
    wo: dict,
    qty: int,
    *,
    priority: str,
    actor_id: int,
    now: datetime,
    note: str,
) -> int:
    spare = get_spare(conn, spare_id)
    cur = conn.execute(
        "UPDATE spares SET reserved = reserved + ? WHERE id = ? AND on_hand - reserved >= ?",
        (qty, spare_id, qty),
    )
    if cur.rowcount != 1:
        raise Conflict(
            f"Not enough free stock for {spare_id}: available {spare['available']}, requested {qty}"
        )
    existing = _active_reservation(conn, spare_id, wo["id"])
    if existing:
        conn.execute(
            "UPDATE reservations SET qty = qty + ? WHERE id = ?", (qty, existing["id"])
        )
        reservation_id = int(existing["id"])
    else:
        cur = conn.execute(
            "INSERT INTO reservations(spare_id, wo_id, qty, status, priority, created_at) "
            "VALUES (?, ?, ?, 'ACTIVE', ?, ?)",
            (spare_id, wo["id"], qty, priority, db.iso(now)),
        )
        reservation_id = int(cur.lastrowid)
    _movement(
        conn, spare_id, "RESERVE", qty, now=now, wo_id=wo["id"],
        reservation_id=reservation_id, actor_id=actor_id, note=note,
    )
    return reservation_id


def _release_reservation(
    conn: sqlite3.Connection, reservation: dict, *, actor_id: int, now: datetime, note: str
) -> None:
    qty = int(reservation["qty"])
    cur = conn.execute(
        "UPDATE spares SET reserved = reserved - ? WHERE id = ? AND reserved >= ?",
        (qty, reservation["spare_id"], qty),
    )
    if cur.rowcount != 1:
        raise Conflict("Reservation counter is inconsistent")
    conn.execute(
        "UPDATE reservations SET status = 'RELEASED', closed_at = ? WHERE id = ?",
        (db.iso(now), reservation["id"]),
    )
    _movement(
        conn, reservation["spare_id"], "RELEASE", qty, now=now,
        wo_id=reservation["wo_id"], reservation_id=reservation["id"],
        actor_id=actor_id, note=note,
    )


def _issue_reserved(
    conn: sqlite3.Connection, reservation: dict, qty: int, *, actor_id: int, now: datetime
) -> None:
    if qty <= 0 or qty > int(reservation["qty"]):
        raise Conflict("Issue quantity exceeds the active reservation")
    cur = conn.execute(
        "UPDATE spares SET on_hand = on_hand - ?, reserved = reserved - ? "
        "WHERE id = ? AND on_hand >= ? AND reserved >= ?",
        (qty, qty, reservation["spare_id"], qty, qty),
    )
    if cur.rowcount != 1:
        raise Conflict("Stock changed while issuing; retry")
    if qty == int(reservation["qty"]):
        conn.execute(
            "UPDATE reservations SET status = 'ISSUED', closed_at = ? WHERE id = ?",
            (db.iso(now), reservation["id"]),
        )
    else:
        conn.execute(
            "UPDATE reservations SET qty = qty - ? WHERE id = ?", (qty, reservation["id"])
        )
    _movement(
        conn, reservation["spare_id"], "ISSUE_RESERVED", qty, now=now,
        wo_id=reservation["wo_id"], reservation_id=reservation["id"],
        actor_id=actor_id, note="Issued against reservation",
    )


def _issue_free(
    conn: sqlite3.Connection, spare_id: str, qty: int, *, wo_id: int, actor_id: int, now: datetime
) -> None:
    cur = conn.execute(
        "UPDATE spares SET on_hand = on_hand - ? WHERE id = ? AND on_hand - reserved >= ?",
        (qty, spare_id, qty),
    )
    if cur.rowcount != 1:
        raise Conflict(f"Free stock for {spare_id} is no longer sufficient")
    _movement(
        conn, spare_id, "ISSUE_FREE", qty, now=now, wo_id=wo_id, actor_id=actor_id,
        note="Issued from free stock",
    )


def _receipt(
    conn: sqlite3.Connection, spare_id: str, qty: int, *, pr_id: int, actor_id: int,
    now: datetime, note: str,
) -> None:
    conn.execute("UPDATE spares SET on_hand = on_hand + ? WHERE id = ?", (qty, spare_id))
    _movement(
        conn, spare_id, "RECEIPT", qty, now=now, pr_id=pr_id, actor_id=actor_id, note=note
    )


def release_all_for_wo(
    conn: sqlite3.Connection, wo: dict, *, actor_id: int, now: datetime, note: str
) -> list[int]:
    rows = conn.execute(
        "SELECT * FROM reservations WHERE wo_id = ? AND status = 'ACTIVE'", (wo["id"],)
    ).fetchall()
    ids = []
    for row in rows:
        _release_reservation(conn, dict(row), actor_id=actor_id, now=now, note=note)
        ids.append(int(row["id"]))
    return ids


# --------------------------------------------------------------------------- work orders


def append_event(
    conn: sqlite3.Connection,
    wo: dict,
    to_status: str,
    *,
    actor_id: int,
    now: datetime,
    reason: str | None = None,
    at: datetime | None = None,
    data_gap_reason: str | None = None,
) -> dict:
    from_status = wo["status"]
    if to_status != from_status:
        if to_status not in ALLOWED_TRANSITIONS.get(from_status, set()):
            raise Conflict(f"Illegal work-order transition: {from_status} -> {to_status}")
    effective_at = at or now
    at_text = db.iso(effective_at) if effective_at is not None else None
    conn.execute(
        "INSERT INTO wo_events(wo_id, at, from_status, to_status, actor_id, reason, "
        "data_gap_reason, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (wo["id"], at_text, from_status, to_status, actor_id, reason, data_gap_reason,
         db.iso(now)),
    )
    fields = ["status = ?"]
    params: list[Any] = [to_status]
    if to_status == "IN_PROGRESS":
        fields.append("started_at = COALESCE(started_at, ?)")
        params.append(at_text)
    if to_status == "RESOLVED":
        fields.append("resolved_at = ?")
        params.append(at_text)
    if to_status == "CLOSED":
        fields.append("closed_at = ?")
        params.append(at_text)
    if data_gap_reason:
        fields.append("data_gap_reason = ?")
        params.append(data_gap_reason)
    params.append(wo["id"])
    conn.execute(f"UPDATE work_orders SET {', '.join(fields)} WHERE id = ?", params)
    if to_status in OPEN_STATUSES and wo["type"] == "BREAKDOWN":
        _set_asset_status(conn, wo["asset_id"], "BREAKDOWN")
    elif to_status in ("RESOLVED", "CLOSED", "CANCELLED") and wo["type"] == "BREAKDOWN":
        _refresh_asset_from_work(conn, wo["asset_id"])
    if to_status == "RESOLVED" and wo["type"] == "PM" and wo["pm_plan_id"]:
        conn.execute("UPDATE pm_plans SET status = 'DONE' WHERE id = ?", (wo["pm_plan_id"],))
    return get_wo(conn, wo["code"])


def create_breakdown(
    conn: sqlite3.Connection, asset_id: str, description: str, *, actor_id: int, now: datetime
) -> dict:
    asset = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
    if not asset:
        raise NotFound(f"Asset {asset_id} not found")
    description = (description or "").strip()
    if not description:
        raise DomainError("A short description is required")
    existing = conn.execute(
        "SELECT code FROM work_orders WHERE asset_id = ? AND type = 'BREAKDOWN' "
        "AND status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS')",
        (asset_id,),
    ).fetchone()
    if existing:
        raise Conflict(
            f"{asset_id} already has an open breakdown",
            details={"existing_wo": existing["code"]},
        )
    seq = db.next_seq(conn, "seq_wo", 401)
    code = f"WO-{seq}"
    cur = conn.execute(
        "INSERT INTO work_orders(code, asset_id, type, status, description, reported_at, created_by) "
        "VALUES (?, ?, 'BREAKDOWN', 'OPEN', ?, ?, ?)",
        (code, asset_id, description, db.iso(now), actor_id),
    )
    wo_id = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO wo_events(wo_id, at, from_status, to_status, actor_id, reason, recorded_at) "
        "VALUES (?, ?, NULL, 'OPEN', ?, 'Reported', ?)",
        (wo_id, db.iso(now), actor_id, db.iso(now)),
    )
    _set_asset_status(conn, asset_id, "BREAKDOWN")
    wo = get_wo(conn, code)
    _notify_roles(
        conn, f"wo:{wo_id}:opened", now=now, severity="WARNING",
        title=f"Breakdown reported on {asset_id}",
        body=f"{code}: {description}", wo_id=wo_id,
    )
    return wo


def transition_wo(
    conn: sqlite3.Connection, code: str, to_status: str, *, actor_id: int, now: datetime,
    reason: str | None = None,
) -> dict:
    wo = get_wo(conn, code)
    if to_status == "CLOSED" and wo["status"] == "RESOLVED":
        released = release_all_for_wo(
            conn, wo, actor_id=actor_id, now=now, note="Unused kit released on close"
        )
        if released:
            reason = (reason or "") + f" (released {len(released)} reservation(s))"
    return append_event(conn, wo, to_status, actor_id=actor_id, now=now, reason=reason)


# --------------------------------------------------------------------------- donor policy


def _candidate_row(conn: sqlite3.Connection, row: sqlite3.Row, requester: dict,
                   need_qty: int, now: datetime) -> dict:
    due = db.parse_dt(row["pm_due"])
    lead = row["lead_time_hours"]
    lead_hours = float(lead) if lead is not None else None
    slack_hours = (due - now).total_seconds() / 3600.0
    if lead_hours is not None:
        slack_hours -= lead_hours
    kit_required = 0
    if row["kit_json"]:
        kit_required = sum(
            int(item["qty"]) for item in json.loads(row["kit_json"])
            if item["spare_id"] == row["spare_id"]
        )
    needs = min(int(need_qty), int(row["reserved_qty"]))
    surplus = int(row["reserved_qty"]) - kit_required
    return {
        "reservation_id": int(row["reservation_id"]),
        "wo_id": int(row["wo_id"]),
        "wo_code": row["code"],
        "asset_id": row["asset_id"],
        "asset_name": row["asset_name"],
        "asset_tier": int(row["asset_tier"]),
        "pm_due": row["pm_due"],
        "lead_time_hours": lead_hours,
        "slack_hours": round(slack_hours, 4),
        "reserved_qty": int(row["reserved_qty"]),
        "need_qty": needs,
        "kit_required": kit_required,
        "keeps_kit": surplus >= needs,
        "same_asset": row["asset_id"] == requester["asset_id"],
        "infeasible": lead_hours is not None and slack_hours < 0,
        "requires_approval": int(requester["asset_tier"]) > int(row["asset_tier"]),
    }


def find_donor(
    conn: sqlite3.Connection, spare_id: str, requester: dict, need_qty: int, *,
    now: datetime, approver: bool = False,
) -> dict:
    rows = conn.execute(
        "SELECT r.id AS reservation_id, r.qty AS reserved_qty, r.spare_id, "
        "w.id AS wo_id, w.code, w.asset_id, a.name AS asset_name, a.tier AS asset_tier, "
        "p.due_at AS pm_due, p.kit_json, s.lead_time_hours "
        "FROM reservations r "
        "JOIN work_orders w ON w.id = r.wo_id "
        "JOIN assets a ON a.id = w.asset_id "
        "JOIN spares s ON s.id = r.spare_id "
        "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id "
        "WHERE r.spare_id = ? AND r.status = 'ACTIVE' AND w.type = 'PM' "
        "AND w.status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS') "
        "AND w.id != ? AND p.id IS NOT NULL",
        (spare_id, requester["id"]),
    ).fetchall()
    candidates = [_candidate_row(conn, row, requester, need_qty, now) for row in rows]
    eligible = [c for c in candidates if not c["requires_approval"] or approver]
    blocked = [c for c in candidates if c["requires_approval"] and not approver]
    eligible.sort(
        key=lambda c: (
            0 if not c["infeasible"] else 1,   # a PM that can still recover absorbs the hit
            0 if c["same_asset"] else 1,
            0 if c["keeps_kit"] else 1,
            -c["asset_tier"],          # Tier-2 is the less critical donor
            -c["slack_hours"],         # greatest remaining runway first
            -db.parse_dt(c["pm_due"]).timestamp(),  # later date first
            c["wo_id"],                # deterministic tie-break
        )
    )
    donor = eligible[0] if eligible else None
    for candidate in candidates:
        if candidate is donor:
            candidate["reason"] = _donor_reason(candidate, candidates)
    return {
        "spare_id": spare_id,
        "need_qty": int(need_qty),
        "donor": donor,
        "candidates": candidates,
        "blocked": blocked,
        "requires_approval": bool(blocked) and donor is None,
    }


def _donor_reason(donor: dict, candidates: list[dict]) -> str:
    if donor["infeasible"]:
        return (
            f"{donor['wo_code']} is already infeasible at its lead time; donating adds no new "
            f"harm, and it is the highest-priority PM to re-plan."
        )
    if donor["same_asset"]:
        return (
            f"{donor['wo_code']} protects the same asset that is already down, so the PM cannot "
            f"run before the repair in any case."
        )
    if donor["keeps_kit"]:
        return (
            f"{donor['wo_code']} has surplus beyond its PM kit; taking {donor['need_qty']} leaves "
            f"the kit complete."
        )
    others = [c for c in candidates if c["wo_id"] != donor["wo_id"]]
    if others:
        next_best = max(others, key=lambda c: c["slack_hours"])
        return (
            f"{donor['wo_code']} has the greatest replenishment runway: "
            f"{db.fmt_duration(donor['slack_hours'])} versus "
            f"{db.fmt_duration(next_best['slack_hours'])} for {next_best['wo_code']}. "
            f"Both kits need a replacement; the later PM has more time to recover it."
        )
    return f"{donor['wo_code']} is the only eligible PM reservation."


def _preempt(
    conn: sqlite3.Connection, donor: dict, requester: dict, qty: int, *,
    actor_id: int, now: datetime, reason: str,
) -> dict:
    res = conn.execute(
        "SELECT * FROM reservations WHERE id = ? AND status = 'ACTIVE'",
        (donor["reservation_id"],),
    ).fetchone()
    if not res:
        raise Conflict("Donor reservation is no longer active")
    res = dict(res)
    take = min(int(qty), int(res["qty"]))
    remaining = int(res["qty"]) - take
    if remaining == 0:
        conn.execute(
            "UPDATE reservations SET status = 'PREEMPTED', closed_at = ? WHERE id = ?",
            (db.iso(now), res["id"]),
        )
    else:
        conn.execute("UPDATE reservations SET qty = ? WHERE id = ?", (remaining, res["id"]))
    existing = _active_reservation(conn, res["spare_id"], requester["id"])
    if existing:
        conn.execute(
            "UPDATE reservations SET qty = qty + ?, priority = 'EMERGENCY' WHERE id = ?",
            (take, existing["id"]),
        )
        requester_res_id = int(existing["id"])
    else:
        cur = conn.execute(
            "INSERT INTO reservations(spare_id, wo_id, qty, status, priority, created_at) "
            "VALUES (?, ?, ?, 'ACTIVE', 'EMERGENCY', ?)",
            (res["spare_id"], requester["id"], take, db.iso(now)),
        )
        requester_res_id = int(cur.lastrowid)
    # Totals do not move. PREEMPT_OUT + PREEMPT_IN net to zero.
    _movement(
        conn, res["spare_id"], "PREEMPT_OUT", take, now=now, wo_id=donor["wo_id"],
        reservation_id=res["id"], actor_id=actor_id,
        note=f"Preempted for {requester['code']}",
    )
    _movement(
        conn, res["spare_id"], "PREEMPT_IN", take, now=now, wo_id=requester["id"],
        reservation_id=requester_res_id, actor_id=actor_id,
        note=f"Transferred from {donor['wo_code']}",
    )
    cur = conn.execute(
        "INSERT INTO preemptions(spare_id, donor_reservation_id, donor_wo_id, requester_wo_id, "
        "qty, reason, actor_id, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (res["spare_id"], res["id"], donor["wo_id"], requester["id"], take, reason,
         actor_id, db.iso(now)),
    )
    preemption_id = int(cur.lastrowid)
    return {
        "id": preemption_id,
        "spare_id": res["spare_id"],
        "qty": take,
        "donor_wo_id": donor["wo_id"],
        "donor_wo_code": donor["wo_code"],
        "donor_asset_id": donor["asset_id"],
        "requester_wo_id": requester["id"],
        "requester_wo_code": requester["code"],
        "requester_reservation_id": requester_res_id,
        "donor_reservation_id": int(res["id"]),
        "donor_remaining_qty": remaining,
        "at": db.iso(now),
    }


def _mark_donor_at_risk(
    conn: sqlite3.Connection, donor: dict, spare_id: str, qty: int, *,
    now: datetime, actor_id: int, requester_code: str,
) -> dict:
    wo = get_wo(conn, donor["wo_code"])
    complete = _donor_kit_complete(conn, wo)
    if complete:
        conn.execute(
            "UPDATE work_orders SET at_risk_reason = NULL, at_risk_since = NULL, "
            "decide_by = NULL WHERE id = ?",
            (wo["id"],),
        )
        return get_wo(conn, wo["code"])
    due = db.parse_dt(wo["pm_due"])
    lead = get_spare(conn, spare_id)["lead_time_hours"]
    buffer_hours = max(float(lead) if lead is not None else 4.0, 4.0)
    decide_by = max(now, due - timedelta(hours=buffer_hours))
    reason = f"KIT_PREEMPTED: {qty}x {spare_id} moved to {requester_code}"
    conn.execute(
        "UPDATE work_orders SET at_risk_reason = ?, at_risk_since = COALESCE(at_risk_since, ?), "
        "decide_by = ? WHERE id = ?",
        (reason, db.iso(now), db.iso(decide_by), wo["id"]),
    )
    return get_wo(conn, wo["code"])


# --------------------------------------------------------------------------- issue / replenish


def issue_part(
    conn: sqlite3.Connection,
    wo_code: str,
    spare_id: str,
    qty: int,
    *,
    actor_id: int,
    now: datetime,
    accept_preempt: bool = False,
    approver: bool = False,
    note: str | None = None,
) -> dict:
    qty = int(qty)
    if qty <= 0:
        raise DomainError("Quantity must be positive")
    wo = get_wo(conn, wo_code)
    if wo["status"] in ("RESOLVED", "CLOSED", "CANCELLED"):
        raise Conflict(f"{wo_code} is {wo['status']}; parts cannot be issued")
    get_spare(conn, spare_id)

    remaining = qty
    issued_reserved = 0
    issued_free = 0
    preempted = None
    pr = None

    reservation = _active_reservation(conn, spare_id, wo["id"])
    if reservation:
        take = min(int(reservation["qty"]), remaining)
        _issue_reserved(conn, reservation, take, actor_id=actor_id, now=now)
        issued_reserved += take
        remaining -= take

    if remaining:
        spare = get_spare(conn, spare_id)
        take = min(int(spare["available"]), remaining)
        if take:
            _issue_free(conn, spare_id, take, wo_id=wo["id"], actor_id=actor_id, now=now)
            issued_free += take
            remaining -= take

    if remaining:
        if wo["type"] != "BREAKDOWN":
            raise Conflict(
                "Free stock is insufficient and a PM work order cannot preempt another PM."
            )
        proposal = find_donor(
            conn, spare_id, wo, remaining, now=now, approver=approver
        )
        if not proposal["donor"]:
            raise Conflict(
                f"Insufficient free stock for {spare_id} and no eligible PM donor.",
                details={"proposal": proposal, "remaining": remaining},
            )
        if not accept_preempt:
            raise PreemptionRequired(
                "Emergency preemption of a PM reservation is required",
                details={
                    "proposal": proposal,
                    "remaining": remaining,
                    "free_qty": get_spare(conn, spare_id)["available"],
                },
            )
        donor = proposal["donor"]
        if donor["requires_approval"] and not approver:
            raise Forbidden(
                "Cross-tier preemption needs manager approval",
                details={"proposal": proposal},
            )
        reason = (
            f"Emergency issue for {wo_code}; {donor['wo_code']} loses its reservation"
        )
        preempted = _preempt(
            conn, donor, wo, remaining, actor_id=actor_id, now=now, reason=reason
        )
        reservation = _active_reservation(conn, spare_id, wo["id"])
        if not reservation:
            raise Conflict("Preemption did not create an emergency reservation")
        _issue_reserved(conn, reservation, remaining, actor_id=actor_id, now=now)
        issued_reserved += remaining
        _mark_donor_at_risk(
            conn, donor, spare_id, remaining, now=now, actor_id=actor_id,
            requester_code=wo["code"],
        )
        pr_result = ensure_pr(
            conn, spare_id, reason=f"EXPEDITE for {donor['wo_code']}", actor_id=actor_id,
            now=now, allocate_first_to_wo_id=donor["wo_id"], min_qty=remaining, expedite=True,
        )
        pr = pr_result["pr"] if pr_result else None
        _notify_roles(
            conn, f"preempt:{preempted['id']}", now=now, severity="CRITICAL",
            title=f"PM kit preempted: {donor['wo_code']}",
            body=(
                f"{wo_code} consumed {remaining}x {spare_id}. {donor['wo_code']} is AT_RISK; "
                f"an expedited PR is open and allocated first to the donor."
            ),
            wo_id=donor["wo_id"], spare_id=spare_id,
            pr_id=int(pr["id"]) if pr else None,
        )
        remaining = 0

    wo = get_wo(conn, wo_code)
    if wo["status"] in ("OPEN", "WAITING_FOR_PARTS"):
        wo = append_event(
            conn, wo, "IN_PROGRESS", actor_id=actor_id, now=now,
            reason="Parts issued; work started" if wo["status"] == "OPEN"
            else "Parts issued; work resumed",
        )

    low = ensure_pr(
        conn, spare_id, reason="LOW_STOCK", actor_id=actor_id, now=now
    )
    if not pr and low and low.get("created"):
        pr = low["pr"]

    return {
        "wo": get_wo(conn, wo_code),
        "spare": get_spare(conn, spare_id),
        "issued_reserved": issued_reserved,
        "issued_free": issued_free,
        "preemption": preempted,
        "pr": pr,
        "notifications": [],
    }


def ensure_pr(
    conn: sqlite3.Connection,
    spare_id: str,
    *,
    reason: str,
    actor_id: int,
    now: datetime,
    allocate_first_to_wo_id: int | None = None,
    min_qty: int = 0,
    expedite: bool = False,
) -> dict | None:
    spare = get_spare(conn, spare_id)
    active = conn.execute(
        "SELECT * FROM purchase_requisitions WHERE spare_id = ? AND status = 'ACTIVE' "
        "ORDER BY id LIMIT 1",
        (spare_id,),
    ).fetchone()
    if active:
        active = dict(active)
        if allocate_first_to_wo_id:
            conn.execute(
                "UPDATE purchase_requisitions SET allocate_first_to_wo_id = ?, "
                "donor_restore_qty = MAX(donor_restore_qty, ?), expedite = 1, reason = ? "
                "WHERE id = ?",
                (allocate_first_to_wo_id, min_qty, reason, active["id"]),
            )
            active = dict(conn.execute(
                "SELECT * FROM purchase_requisitions WHERE id = ?", (active["id"],)
            ).fetchone())
        return {"created": False, "existing": True, "pr": active}

    cutoff = db.iso(now - timedelta(minutes=60))
    recent = conn.execute(
        "SELECT * FROM purchase_requisitions WHERE spare_id = ? AND status = 'CLOSED' "
        "AND closed_at >= ? ORDER BY closed_at DESC LIMIT 1",
        (spare_id, cutoff),
    ).fetchone()
    if recent:
        return {"created": False, "cooldown": True, "pr": dict(recent)}

    if not expedite and int(spare["available"]) > int(spare["reorder_point"]):
        return {"created": False, "not_needed": True, "pr": None}

    qty = max(
        int(spare["reorder_point"]) - int(spare["available"]) + 1,
        int(min_qty),
        1,
    )
    seq = db.next_seq(conn, "seq_pr")
    code = f"PR-{seq:03d}"
    cur = conn.execute(
        "INSERT INTO purchase_requisitions(code, spare_id, qty, status, reason, expedite, "
        "allocate_first_to_wo_id, donor_restore_qty, created_at, created_by) "
        "VALUES (?, ?, ?, 'ACTIVE', ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (code, spare_id, qty, reason, 1 if expedite else 0, allocate_first_to_wo_id,
         int(min_qty), db.iso(now), actor_id),
    )
    if cur.rowcount == 0:
        row = conn.execute(
            "SELECT * FROM purchase_requisitions WHERE spare_id = ? AND status = 'ACTIVE'",
            (spare_id,),
        ).fetchone()
        return {"created": False, "existing": True, "pr": dict(row) if row else None}
    pr_id = int(cur.lastrowid)
    pr = dict(conn.execute(
        "SELECT * FROM purchase_requisitions WHERE id = ?", (pr_id,)
    ).fetchone())
    _notify_roles(
        conn, f"pr:{pr_id}:created", now=now,
        severity="CRITICAL" if expedite else "WARNING",
        title=f"Requisition {code} raised for {spare_id}",
        body=(
            f"Free stock {spare['available']} is at/below ROP {spare['reorder_point']}. "
            f"Order {qty} {spare['unit']} ({reason})."
        ),
        spare_id=spare_id, pr_id=pr_id,
        wo_id=allocate_first_to_wo_id,
    )
    return {"created": True, "existing": False, "pr": pr}


def run_replenishment_check(
    conn: sqlite3.Connection, *, actor_id: int, now: datetime
) -> dict:
    created = []
    existing = []
    not_needed = []
    cooldown = []
    for row in conn.execute("SELECT id FROM spares ORDER BY id").fetchall():
        result = ensure_pr(
            conn, row["id"], reason="LOW_STOCK", actor_id=actor_id, now=now
        )
        if not result:
            continue
        if result.get("created"):
            created.append(result["pr"])
        elif result.get("existing"):
            existing.append(result["pr"])
        elif result.get("cooldown"):
            cooldown.append(result["pr"])
        else:
            not_needed.append(row["id"])
    return {
        "created": created,
        "existing": existing,
        "cooldown": cooldown,
        "not_needed": not_needed,
    }


def receive_pr(
    conn: sqlite3.Connection, pr_code: str, qty: int, *, actor_id: int, now: datetime
) -> dict:
    qty = int(qty)
    if qty <= 0:
        raise DomainError("Receipt quantity must be positive")
    row = conn.execute(
        "SELECT * FROM purchase_requisitions WHERE code = ?", (pr_code,)
    ).fetchone()
    if not row:
        raise NotFound(f"Requisition {pr_code} not found")
    pr = dict(row)
    if pr["status"] != "ACTIVE":
        raise Conflict(f"{pr_code} is {pr['status']}")
    remaining = int(pr["qty"]) - int(pr["received_qty"])
    if qty > remaining:
        raise Conflict(f"Receipt exceeds remaining quantity ({remaining})")
    _receipt(
        conn, pr["spare_id"], qty, pr_id=pr["id"], actor_id=actor_id, now=now,
        note=f"Receipt against {pr_code}",
    )
    new_received = int(pr["received_qty"]) + qty
    closes = new_received == int(pr["qty"])
    conn.execute(
        "UPDATE purchase_requisitions SET received_qty = ?, status = ?, closed_at = ? WHERE id = ?",
        (new_received, "CLOSED" if closes else "ACTIVE", db.iso(now) if closes else None,
         pr["id"]),
    )

    restored = 0
    at_risk_cleared = False
    donor_wo = None
    if pr["allocate_first_to_wo_id"] and int(pr["donor_restored_qty"]) < int(pr["donor_restore_qty"]):
        donor_wo = conn.execute(
            "SELECT * FROM work_orders WHERE id = ?", (pr["allocate_first_to_wo_id"],)
        ).fetchone()
        if donor_wo and donor_wo["status"] in OPEN_STATUSES:
            donor_wo = dict(donor_wo)
            restore = min(qty, int(pr["donor_restore_qty"]) - int(pr["donor_restored_qty"]))
            if restore:
                _reserve_for_wo(
                    conn, pr["spare_id"], get_wo(conn, donor_wo["code"]), restore,
                    priority="PM", actor_id=actor_id, now=now,
                    note=f"First allocation from {pr_code} restores preempted PM kit",
                )
                restored = restore
                conn.execute(
                    "UPDATE purchase_requisitions SET donor_restored_qty = donor_restored_qty + ? "
                    "WHERE id = ?",
                    (restore, pr["id"]),
                )
                donor = get_wo(conn, donor_wo["code"])
                if _donor_kit_complete(conn, donor):
                    conn.execute(
                        "UPDATE work_orders SET at_risk_reason = NULL, at_risk_since = NULL, "
                        "decide_by = NULL WHERE id = ?",
                        (donor["id"],),
                    )
                    at_risk_cleared = True
                    _notify_roles(
                        conn, f"pr:{pr['id']}:donor-restored", now=now, severity="INFO",
                        title=f"{donor['code']} kit restored",
                        body=f"{pr_code} returned {restored}x {pr['spare_id']} to the donor PM.",
                        wo_id=donor["id"], spare_id=pr["spare_id"], pr_id=pr["id"],
                    )

    pr = dict(conn.execute(
        "SELECT * FROM purchase_requisitions WHERE id = ?", (pr["id"],)
    ).fetchone())
    reorder = None
    if closes:
        reorder = ensure_pr(
            conn, pr["spare_id"], reason="LOW_STOCK", actor_id=actor_id, now=now
        )
    return {
        "pr": pr,
        "spare": get_spare(conn, pr["spare_id"]),
        "received": qty,
        "restored_to_donor": restored,
        "at_risk_cleared": at_risk_cleared,
        "donor_wo": donor_wo["code"] if donor_wo else None,
        "reorder": reorder,
    }


def reschedule_pm(
    conn: sqlite3.Connection, code: str, new_due_text: str, *, actor_id: int, now: datetime
) -> dict:
    wo = get_wo(conn, code)
    if wo["type"] != "PM" or not wo["pm_plan_id"]:
        raise Conflict("Only materialised PM work orders can be rescheduled")
    if wo["status"] in ("RESOLVED", "CLOSED", "CANCELLED"):
        raise Conflict(f"{code} is {wo['status']}")
    try:
        new_due = db.parse_dt(new_due_text)
    except ValueError as exc:
        raise DomainError("Invalid due date") from exc
    if new_due is not None and new_due.tzinfo is None:
        new_due = new_due.replace(tzinfo=db.IST)
    if new_due is None or new_due <= now:
        raise DomainError("New PM due date must be in the future")
    conn.execute(
        "UPDATE pm_plans SET due_at = ? WHERE id = ?", (db.iso(new_due), wo["pm_plan_id"])
    )
    conn.execute(
        "UPDATE work_orders SET reported_at = ?, at_risk_reason = NULL, at_risk_since = NULL, "
        "decide_by = NULL WHERE id = ?",
        (db.iso(new_due), wo["id"]),
    )
    conn.execute(
        "INSERT INTO wo_events(wo_id, at, from_status, to_status, actor_id, reason, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (wo["id"], db.iso(now), wo["status"], wo["status"], actor_id,
         f"PM rescheduled to {db.iso(new_due)}", db.iso(now)),
    )
    _notify_roles(
        conn, f"pm:{wo['id']}:rescheduled:{db.iso(now)}", now=now, severity="INFO",
        title=f"{code} rescheduled",
        body=f"PM moved to {db.iso(new_due)}. AT_RISK cleared by an authorised reschedule.",
        wo_id=wo["id"],
    )
    return get_wo(conn, code)


# --------------------------------------------------------------------------- metrics


def _event_series(conn: sqlite3.Connection, wo_id: int) -> list[dict]:
    return [
        dict(row) for row in conn.execute(
            "SELECT * FROM wo_events WHERE wo_id = ? ORDER BY id", (wo_id,)
        )
    ]


def _wrench_hours(events: list[dict], now: datetime) -> float | None:
    total = 0.0
    started: datetime | None = None
    for event in events:
        at = db.parse_dt(event["at"])
        if event["to_status"] == "IN_PROGRESS":
            if at is None:
                return None
            started = at
        elif event["from_status"] == "IN_PROGRESS" and event["to_status"] != "IN_PROGRESS":
            if started is None:
                return None
            if at is None:
                return None
            total += (at - started).total_seconds() / 3600.0
            started = None
    if started is not None:
        total += (now - started).total_seconds() / 3600.0
    return total


def _parts_wait_hours(events: list[dict], now: datetime) -> float | None:
    total = 0.0
    started: datetime | None = None
    for event in events:
        at = db.parse_dt(event["at"])
        if event["to_status"] == "WAITING_FOR_PARTS":
            if at is None:
                return None
            started = at
        elif event["from_status"] == "WAITING_FOR_PARTS" and event["to_status"] != "WAITING_FOR_PARTS":
            if started is None:
                return None
            if at is None:
                return None
            total += (at - started).total_seconds() / 3600.0
            started = None
    if started is not None:
        total += (now - started).total_seconds() / 3600.0
    return total


def _response_hours(wo: dict, events: list[dict]) -> float | None:
    for event in events:
        if event["to_status"] == "IN_PROGRESS" and event["at"]:
            return db.hours_between(wo["reported_at"], event["at"])
    return None


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def metrics(conn: sqlite3.Connection, now: datetime) -> dict:
    rows = [
        dict(row) for row in conn.execute(
            "SELECT * FROM work_orders WHERE type = 'BREAKDOWN' ORDER BY reported_at, id"
        )
    ]
    resolved = [wo for wo in rows if wo["resolved_at"]]
    open_wos = [wo for wo in rows if not wo["resolved_at"] and wo["status"] != "CANCELLED"]

    mttr_values, wrench_values, wait_values, response_values = [], [], [], []
    per_wo = []
    for wo in rows:
        events = _event_series(conn, wo["id"])
        duration = None
        if wo["resolved_at"]:
            duration = db.hours_between(wo["reported_at"], wo["resolved_at"])
            mttr_values.append(duration)
        wrench = _wrench_hours(events, now)
        wait = _parts_wait_hours(events, now)
        response = _response_hours(wo, events)
        if wo["resolved_at"]:
            if wrench is not None:
                wrench_values.append(wrench)
            if wait is not None:
                wait_values.append(wait)
            if response is not None:
                response_values.append(response)
        per_wo.append({
            "wo": wo["code"],
            "asset": wo["asset_id"],
            "status": wo["status"],
            "reported_at": wo["reported_at"],
            "resolved_at": wo["resolved_at"],
            "mttr_hours": round(duration, 6) if duration is not None else None,
            "wrench_hours": round(wrench, 6) if wrench is not None else None,
            "parts_wait_hours": round(wait, 6) if wait is not None else None,
            "response_hours": round(response, 6) if response is not None else None,
            "open_age_hours": (
                round(db.hours_between(wo["reported_at"], now), 6)
                if not wo["resolved_at"] and wo["status"] != "CANCELLED" else None
            ),
            "censored": wait is None or wrench is None,
        })

    mtbf = {}
    assets = [row["id"] for row in conn.execute("SELECT id FROM assets ORDER BY id")]
    for asset_id in assets:
        asset_breakdowns = [
            wo for wo in rows if wo["asset_id"] == asset_id and wo["status"] != "CANCELLED"
        ]
        intervals = []
        skipped = []
        for prev, nxt in zip(asset_breakdowns, asset_breakdowns[1:]):
            if not prev["resolved_at"]:
                skipped.append({"from": prev["code"], "to": nxt["code"], "reason": "prev unresolved"})
                continue
            gap = db.hours_between(prev["resolved_at"], nxt["reported_at"])
            if gap < 0:
                skipped.append({"from": prev["code"], "to": nxt["code"], "reason": "overlapping"})
                continue
            intervals.append({"from": prev["code"], "to": nxt["code"], "hours": round(gap, 6)})
        mtbf[asset_id] = {
            "hours": _avg([i["hours"] for i in intervals]),
            "display": db.fmt_duration(_avg([i["hours"] for i in intervals]))
            if intervals else "insufficient",
            "n": len(intervals),
            "provisional": len(intervals) < 5,
            "intervals": intervals,
            "skipped": skipped,
        }

    mttr_avg = _avg(mttr_values)
    wrench_avg = _avg(wrench_values)
    wait_avg = _avg(wait_values)
    response_avg = _avg(response_values)
    return {
        "as_of": db.iso(now),
        "mttr": {
            "hours": mttr_avg,
            "display": db.fmt_duration(mttr_avg),
            "n": len(mttr_values),
            "provisional": len(mttr_values) < 5,
            "wo_ids": [wo["code"] for wo in resolved],
            "note": "Breakdowns with resolved_at. Ends at RESOLVED (operational), not CLOSED.",
        },
        "wrench": {
            "hours": wrench_avg,
            "display": db.fmt_duration(wrench_avg),
            "n": len(wrench_values),
            "provisional": len(wrench_values) < 5,
            "note": "Average IN_PROGRESS interval from append-only events.",
        },
        "parts_wait": {
            "hours": wait_avg,
            "display": db.fmt_duration(wait_avg),
            "n": len(wait_values),
            "provisional": len(wait_values) < 5,
            "note": "Average WAITING_FOR_PARTS interval. Missing transition time stays NULL.",
        },
        "response": {
            "hours": response_avg,
            "display": db.fmt_duration(response_avg),
            "n": len(response_values),
            "provisional": len(response_values) < 5,
            "note": "Reported -> first IN_PROGRESS.",
        },
        "mtbf": mtbf,
        "open": [
            {
                "wo": wo["code"],
                "asset": wo["asset_id"],
                "reported_at": wo["reported_at"],
                "age_hours": round(db.hours_between(wo["reported_at"], now), 6),
                "display": db.fmt_duration(db.hours_between(wo["reported_at"], now)),
                "censored": bool(wo["data_gap_reason"]),
                "data_gap_reason": wo["data_gap_reason"],
            }
            for wo in open_wos
        ],
        "excluded": [
            {"wo": wo["code"], "reason": "planned PM — not in MTTR/MTBF"}
            for wo in conn.execute(
                "SELECT code FROM work_orders WHERE type = 'PM' ORDER BY reported_at"
            )
        ],
        "per_wo": per_wo,
        "wrong_answers": {
            # WO-399 is a 1h45m planned PM. Including it dilutes MTTR to 2h40m.
            "include_pm_mttr_hours": round((sum(mttr_values) + 1.75) / (len(mttr_values) + 1), 6),
            # Counting the still-open WO-401 as a zero-duration repair gives 2h05m.
            "open_as_zero_mttr_hours": round(sum(mttr_values) / (len(mttr_values) + 1), 6),
        },
    }


# --------------------------------------------------------------------------- read models


def spares_list(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    return [
        _spare_payload(conn, row, now)
        for row in conn.execute("SELECT * FROM spares ORDER BY id")
    ]


def work_orders_list(
    conn: sqlite3.Connection, now: datetime, *, status: str | None = None,
    wo_type: str | None = None, asset_id: str | None = None,
) -> list[dict]:
    clauses = []
    params: list[Any] = []
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        if statuses:
            clauses.append("w.status IN (%s)" % ",".join("?" for _ in statuses))
            params.extend(statuses)
    if wo_type:
        clauses.append("w.type = ?")
        params.append(wo_type)
    if asset_id:
        clauses.append("w.asset_id = ?")
        params.append(asset_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "SELECT w.*, a.name AS asset_name, a.tier AS asset_tier, p.due_at AS pm_due "
        "FROM work_orders w JOIN assets a ON a.id = w.asset_id "
        "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id" + where +
        " ORDER BY CASE w.status WHEN 'WAITING_FOR_PARTS' THEN 0 WHEN 'IN_PROGRESS' THEN 1 "
        "WHEN 'OPEN' THEN 2 WHEN 'RESOLVED' THEN 3 ELSE 4 END, w.reported_at DESC"
    )
    return [
        _wo_payload(conn, row, now) for row in conn.execute(sql, params)
    ]


def work_order_detail(conn: sqlite3.Connection, code: str, now: datetime) -> dict:
    row = conn.execute(
        "SELECT w.*, a.name AS asset_name, a.tier AS asset_tier, p.due_at AS pm_due "
        "FROM work_orders w JOIN assets a ON a.id = w.asset_id "
        "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id WHERE w.code = ?",
        (code,),
    ).fetchone()
    if not row:
        raise NotFound(f"Work order {code} not found")
    wo = _wo_payload(conn, row, now)
    events = [
        dict(row) for row in conn.execute(
            "SELECT e.*, u.display_name AS actor FROM wo_events e "
            "LEFT JOIN users u ON u.id = e.actor_id WHERE e.wo_id = ? ORDER BY e.id",
            (wo["id"],),
        )
    ]
    reservations = [
        dict(row) for row in conn.execute(
            "SELECT r.*, s.description AS spare_description FROM reservations r "
            "JOIN spares s ON s.id = r.spare_id WHERE r.wo_id = ? ORDER BY r.id",
            (wo["id"],),
        )
    ]
    preemptions = [
        dict(row) for row in conn.execute(
            "SELECT p.*, dw.code AS donor_wo_code, rw.code AS requester_wo_code "
            "FROM preemptions p JOIN work_orders dw ON dw.id = p.donor_wo_id "
            "JOIN work_orders rw ON rw.id = p.requester_wo_id "
            "WHERE p.donor_wo_id = ? OR p.requester_wo_id = ? ORDER BY p.id",
            (wo["id"], wo["id"]),
        )
    ]
    prs = [
        dict(row) for row in conn.execute(
            "SELECT pr.*, s.description AS spare_description FROM purchase_requisitions pr "
            "JOIN spares s ON s.id = pr.spare_id "
            "WHERE pr.allocate_first_to_wo_id = ? OR pr.spare_id IN "
            "(SELECT spare_id FROM reservations WHERE wo_id = ?) ORDER BY pr.id DESC",
            (wo["id"], wo["id"]),
        )
    ]
    return {
        "wo": wo,
        "events": events,
        "reservations": reservations,
        "preemptions": preemptions,
        "requisitions": prs,
    }


def requisitions_list(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT pr.*, s.description AS spare_description, s.unit, w.code AS donor_wo_code "
        "FROM purchase_requisitions pr JOIN spares s ON s.id = pr.spare_id "
        "LEFT JOIN work_orders w ON w.id = pr.allocate_first_to_wo_id "
        "ORDER BY CASE pr.status WHEN 'ACTIVE' THEN 0 ELSE 1 END, pr.id DESC"
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["remaining_qty"] = int(item["qty"]) - int(item["received_qty"])
        result.append(item)
    return result


def movements_for(conn: sqlite3.Connection, spare_id: str) -> list[dict]:
    get_spare(conn, spare_id)
    return [
        dict(row) for row in conn.execute(
            "SELECT m.*, w.code AS wo_code, pr.code AS pr_code, u.display_name AS actor "
            "FROM stock_movements m LEFT JOIN work_orders w ON w.id = m.wo_id "
            "LEFT JOIN purchase_requisitions pr ON pr.id = m.pr_id "
            "LEFT JOIN users u ON u.id = m.actor_id "
            "WHERE m.spare_id = ? ORDER BY m.id DESC LIMIT 100",
            (spare_id,),
        )
    ]


def assets_list(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    rows = conn.execute(
        "SELECT a.*, p.due_at AS pm_due, p.kit_json AS pm_kit_json "
        "FROM assets a LEFT JOIN pm_plans p ON p.asset_id = a.id "
        "AND p.status IN ('PLANNED','MATERIALISED') ORDER BY a.id"
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        kit_raw = item.pop("pm_kit_json")
        item["pm_kit"] = json.loads(kit_raw) if kit_raw else []
        item["pm_overdue"] = bool(
            item["pm_due"] and db.parse_dt(item["pm_due"]) < now
            and item["status"] != "BREAKDOWN"
        )
        result.append(item)
    return result


# --------------------------------------------------------------------------- dashboard


def _spare_payload(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> dict:
    spare = dict(row)
    holders = [
        {
            "reservation_id": int(r["reservation_id"]),
            "qty": int(r["qty"]),
            "wo_id": int(r["wo_id"]),
            "wo_code": r["code"],
            "asset_id": r["asset_id"],
            "priority": r["priority"],
            "pm_due": r["pm_due"],
            "at_risk": bool(r["at_risk_reason"]),
        }
        for r in conn.execute(
            "SELECT r.id AS reservation_id, r.qty, r.wo_id, w.code, w.asset_id, r.priority, "
            "w.at_risk_reason, p.due_at AS pm_due "
            "FROM reservations r JOIN work_orders w ON w.id = r.wo_id "
            "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id "
            "WHERE r.spare_id = ? AND r.status = 'ACTIVE' ORDER BY w.code",
            (spare["id"],),
        )
    ]
    active_pr = conn.execute(
        "SELECT * FROM purchase_requisitions WHERE spare_id = ? AND status = 'ACTIVE' "
        "ORDER BY id LIMIT 1",
        (spare["id"],),
    ).fetchone()
    spare["holders"] = holders
    spare["below_rop"] = int(spare["available"]) <= int(spare["reorder_point"])
    spare["active_pr"] = dict(active_pr) if active_pr else None
    spare["unit_price_rupees"] = round(int(spare["unit_price_paise"]) / 100.0, 2)
    return spare


def _wo_payload(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> dict:
    wo = dict(row)
    wo["age_hours"] = (
        round(db.hours_between(wo["reported_at"], now), 6)
        if wo["type"] == "BREAKDOWN"
        and wo["status"] not in ("RESOLVED", "CLOSED", "CANCELLED") else None
    )
    wo["pm_overdue"] = bool(
        wo["type"] == "PM" and wo["pm_due"]
        and db.parse_dt(wo["pm_due"]) < now
        and wo["status"] not in ("RESOLVED", "CLOSED", "CANCELLED")
    )
    return wo


def dashboard(conn: sqlite3.Connection, user: dict, now: datetime) -> dict:
    assets = [
        dict(row) for row in conn.execute(
            "SELECT a.*, p.due_at AS pm_due, p.kit_json AS pm_kit_json "
            "FROM assets a LEFT JOIN pm_plans p ON p.asset_id = a.id "
            "AND p.status IN ('PLANNED','MATERIALISED') ORDER BY a.id"
        )
    ]
    for asset in assets:
        asset["pm_overdue"] = bool(
            asset["pm_due"] and db.parse_dt(asset["pm_due"]) < now
            and asset["status"] != "BREAKDOWN"
        )
        asset["pm_kit"] = json.loads(asset["pm_kit_json"]) if asset["pm_kit_json"] else []
        asset.pop("pm_kit_json", None)
        asset["open_breakdown"] = None
        row = conn.execute(
            "SELECT code, status FROM work_orders WHERE asset_id = ? AND type = 'BREAKDOWN' "
            "AND status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS') LIMIT 1",
            (asset["id"],),
        ).fetchone()
        if row:
            asset["open_breakdown"] = dict(row)

    spares = [
        _spare_payload(conn, row, now)
        for row in conn.execute("SELECT * FROM spares ORDER BY id")
    ]
    work_orders = [
        _wo_payload(conn, row, now)
        for row in conn.execute(
            "SELECT w.*, a.name AS asset_name, a.tier AS asset_tier, p.due_at AS pm_due "
            "FROM work_orders w JOIN assets a ON a.id = w.asset_id "
            "LEFT JOIN pm_plans p ON p.id = w.pm_plan_id "
            "ORDER BY CASE w.status WHEN 'WAITING_FOR_PARTS' THEN 0 WHEN 'IN_PROGRESS' THEN 1 "
            "WHEN 'OPEN' THEN 2 WHEN 'RESOLVED' THEN 3 ELSE 4 END, w.reported_at DESC"
        )
    ]
    at_risk = [wo for wo in work_orders if wo["at_risk_reason"]]
    overdue_pms = [wo for wo in work_orders if wo["pm_overdue"]]
    activity = [
        dict(row) for row in conn.execute(
            "SELECT e.id, e.at, e.from_status, e.to_status, e.reason, e.data_gap_reason, "
            "w.code, w.asset_id, u.display_name AS actor "
            "FROM wo_events e JOIN work_orders w ON w.id = e.wo_id "
            "LEFT JOIN users u ON u.id = e.actor_id "
            "ORDER BY (e.at IS NULL) ASC, e.at DESC, e.id DESC LIMIT 20"
        )
    ]
    unread = conn.execute(
        "SELECT COUNT(*) AS n FROM notifications_outbox "
        "WHERE read_at IS NULL AND (recipient_user_id = ? OR recipient_role = ?)",
        (user["id"], user["role"]),
    ).fetchone()["n"]
    below_no_pr = [
        spare["id"] for spare in spares
        if spare["below_rop"] and not spare["active_pr"]
    ]
    return {
        "clock": db.iso(now),
        "user": user,
        "assets": assets,
        "spares": spares,
        "work_orders": work_orders,
        "at_risk": at_risk,
        "overdue_pms": overdue_pms,
        "activity": activity,
        "notifications_unread": int(unread),
        "replenishment": {
            "below_rop": [s["id"] for s in spares if s["below_rop"]],
            "below_rop_without_pr": below_no_pr,
        },
    }


def notifications_for(conn: sqlite3.Connection, user: dict, *, unread_only: bool = False) -> list[dict]:
    sql = (
        "SELECT * FROM notifications_outbox WHERE (recipient_user_id = ? OR recipient_role = ?)"
    )
    params: list[Any] = [user["id"], user["role"]]
    if unread_only:
        sql += " AND read_at IS NULL"
    sql += " ORDER BY id DESC LIMIT 100"
    return [dict(row) for row in conn.execute(sql, params)]


def mark_notification_read(
    conn: sqlite3.Connection, notification_id: int, user: dict, *, now: datetime
) -> dict:
    row = conn.execute(
        "SELECT * FROM notifications_outbox WHERE id = ? "
        "AND (recipient_user_id = ? OR recipient_role = ?)",
        (notification_id, user["id"], user["role"]),
    ).fetchone()
    if not row:
        raise NotFound("Notification not found for this user")
    conn.execute(
        "UPDATE notifications_outbox SET read_at = COALESCE(read_at, ?) WHERE id = ?",
        (db.iso(now), notification_id),
    )
    return dict(conn.execute(
        "SELECT * FROM notifications_outbox WHERE id = ?", (notification_id,)
    ).fetchone())


def mark_all_notifications_read(
    conn: sqlite3.Connection, user: dict, *, now: datetime
) -> int:
    cur = conn.execute(
        "UPDATE notifications_outbox SET read_at = ? WHERE read_at IS NULL "
        "AND (recipient_user_id = ? OR recipient_role = ?)",
        (db.iso(now), user["id"], user["role"]),
    )
    return int(cur.rowcount)
