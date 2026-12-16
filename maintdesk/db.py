"""SQLite persistence, deterministic seed data and shared helpers."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

IST = timezone(timedelta(hours=5, minutes=30), "IST")
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
DEFAULT_CLOCK = "2026-11-10T02:15:00+05:30"
OPENING_BALANCE_AT = "2026-11-01T00:00:00+05:30"
SESSION_HOURS = 12
PBKDF2_ROUNDS = 120_000


# --------------------------------------------------------------------------- time


def parse_dt(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value)


def iso(dt: datetime) -> str:
    return dt.astimezone(IST).isoformat(timespec="seconds")


def real_now() -> datetime:
    return datetime.now(IST)


def hours_between(start: str | datetime, end: str | datetime) -> float:
    a = parse_dt(start) if isinstance(start, str) else start
    b = parse_dt(end) if isinstance(end, str) else end
    if a is None or b is None:
        raise ValueError("hours_between requires two timestamps")
    return (b - a).total_seconds() / 3600.0


def fmt_duration(hours: float | None) -> str:
    """Human duration. Deliberately never turns a missing value into 0."""
    if hours is None:
        return "unknown"
    total = int(round(hours * 3600))
    if total < 0:
        return "-" + fmt_duration(-hours)
    hh, rem = divmod(total, 3600)
    mm, ss = divmod(rem, 60)
    if hh:
        return f"{hh}h {mm:02d}m {ss:02d}s"
    if mm:
        return f"{mm}m {ss:02d}s"
    return f"{ss}s"


# --------------------------------------------------------------------------- db


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[None]:
    """One writer at a time. BEGIN IMMEDIATE takes the write lock up front."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def state_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def state_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO app_state(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def next_seq(conn: sqlite3.Connection, key: str, start: int = 0) -> int:
    value = int(state_get(conn, key, str(start)) or start) + 1
    state_set(conn, key, str(value))
    return value


def clock(conn: sqlite3.Connection) -> datetime:
    return parse_dt(state_get(conn, "clock_now", DEFAULT_CLOCK))  # type: ignore[return-value]


def set_clock(conn: sqlite3.Connection, value: datetime) -> None:
    state_set(conn, "clock_now", iso(value))


def advance_clock(conn: sqlite3.Connection, minutes: int) -> datetime:
    value = clock(conn) + timedelta(minutes=minutes)
    set_clock(conn, value)
    return value


# --------------------------------------------------------------------------- auth


def make_pin(pin: str) -> tuple[str, str]:
    salt = secrets.token_hex(16)
    return salt, hash_pin(pin, salt)


def hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS
    ).hex()


def check_pin(pin: str, salt: str, expected: str) -> bool:
    return hmac.compare_digest(hash_pin(pin, salt), expected)


# --------------------------------------------------------------------------- seed


def init_db(conn: sqlite3.Connection, *, seed: bool = True) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    if seed and state_get(conn, "seeded") != "1":
        with write_tx(conn):
            _seed(conn)


def _seed(conn: sqlite3.Connection) -> None:
    """The brief's snapshot, exactly as written, plus the PM WOs that hold its reservations."""
    clock_value = DEFAULT_CLOCK

    users = [
        ("priya", "Priya (Reliability)", "MANAGER", "1111"),
        ("mohan", "Mohan (Stores)", "STORE", "2222"),
        ("arun", "Arun (Night Shift)", "TECH", "3333"),
    ]
    user_ids: dict[str, int] = {}
    for username, display_name, role, pin in users:
        salt, digest = make_pin(pin)
        cur = conn.execute(
            "INSERT INTO users(username, display_name, role, pin_salt, pin_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (username, display_name, role, salt, digest),
        )
        user_ids[username] = int(cur.lastrowid)

    assets = [
        ("M01", "VMC-850", "Cell 1", 1, "RUNNING"),
        ("M05", "5-Axis Mill", "Cell 2", 1, "BREAKDOWN"),
        ("M07", "Surface Grinder", "Cell 2", 2, "RUNNING"),
        ("M09", "Boring Mill", "Cell 3", 1, "RUNNING"),
    ]
    conn.executemany(
        "INSERT INTO assets(id, name, cell, tier, status) VALUES (?, ?, ?, ?, ?)", assets
    )

    spares = [
        # id, description, unit, on_hand, reserved, ROP, unit price (paise), lead time
        ("SP-BRG-6205", "Spindle Angular Bearing", "pcs", 3, 3, 4, 850_000, None),
        ("SP-BELT-HTD", "Timing Drive Belt", "pcs", 2, 1, 2, 320_000, None),
        ("SP-FILT-10U", "Hydraulic Filter 10-Micron", "pcs", 6, 1, 3, 145_000, None),
        ("SP-COOL-20L", "Synthetic Coolant Drum", "drum", 1, 0, 3, 480_000, None),
    ]
    conn.executemany(
        "INSERT INTO spares(id, description, unit, on_hand, reserved, reorder_point, "
        "unit_price_paise, lead_time_hours) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        spares,
    )

    # Opening balances: enough to make every later movement reconcilable.
    for spare in spares:
        conn.execute(
            "INSERT INTO stock_movements(spare_id, kind, qty, on_hand_after, reserved_after, "
            "note, at) VALUES (?, 'RECEIPT', ?, ?, 0, 'Opening balance', ?)",
            (spare[0], spare[3], spare[3], OPENING_BALANCE_AT),
        )

    # ---- historical work orders -------------------------------------------------
    history = [
        # code, asset, type, reported, started, resolved, closed, status
        ("WO-398", "M01", "BREAKDOWN", "2026-11-02T03:10:00+05:30",
         "2026-11-02T03:40:00+05:30", "2026-11-02T06:10:00+05:30",
         "2026-11-02T06:10:00+05:30", "CLOSED"),
        ("WO-399", "M01", "PM", "2026-11-05T08:00:00+05:30",
         "2026-11-05T08:15:00+05:30", "2026-11-05T09:45:00+05:30",
         "2026-11-05T09:45:00+05:30", "CLOSED"),
        ("WO-400", "M05", "BREAKDOWN", "2026-11-06T11:00:00+05:30",
         "2026-11-06T11:15:00+05:30", "2026-11-06T14:15:00+05:30",
         "2026-11-06T14:15:00+05:30", "CLOSED"),
    ]
    descriptions = {
        "WO-398": "M01 spindle vibration — bearing replaced",
        "WO-399": "M01 planned PM — two spindle bearings",
        "WO-400": "M05 axis drive fault — belt/encoder",
    }
    for code, asset_id, wo_type, reported, started, resolved, closed, status in history:
        cur = conn.execute(
            "INSERT INTO work_orders(code, asset_id, type, status, description, reported_at, "
            "materialised_at, started_at, resolved_at, closed_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)",
            (code, asset_id, wo_type, status, descriptions[code], reported, started,
             resolved, closed, user_ids["priya"]),
        )
        wo_id = int(cur.lastrowid)
        _seed_event(conn, wo_id, reported, None, "OPEN", "Reported", clock_value, user_ids["priya"])
        _seed_event(conn, wo_id, started, "OPEN", "IN_PROGRESS", "Work started", clock_value,
                    user_ids["arun"])
        _seed_event(conn, wo_id, resolved, "IN_PROGRESS", "RESOLVED", "Repair complete",
                    clock_value, user_ids["arun"])
        _seed_event(conn, wo_id, closed, "RESOLVED", "CLOSED", "Administratively closed",
                    clock_value, user_ids["priya"])

    # WO-401 is imported. Its transition into WAITING_FOR_PARTS has no timestamp.
    cur = conn.execute(
        "INSERT INTO work_orders(code, asset_id, type, status, description, reported_at, "
        "started_at, data_gap_reason, created_by) "
        "VALUES ('WO-401', 'M05', 'BREAKDOWN', 'WAITING_FOR_PARTS', "
        "'M05 spindle seized — bearing required', '2026-11-10T02:15:00+05:30', "
        "'2026-11-10T02:30:00+05:30', 'WAITING_SINCE_UNKNOWN', ?)",
        (user_ids["arun"],),
    )
    wo401 = int(cur.lastrowid)
    _seed_event(conn, wo401, "2026-11-10T02:15:00+05:30", None, "OPEN", "Reported",
                clock_value, user_ids["arun"])
    _seed_event(conn, wo401, "2026-11-10T02:30:00+05:30", "OPEN", "IN_PROGRESS",
                "Acknowledged", clock_value, user_ids["arun"])
    _seed_event(conn, wo401, None, "IN_PROGRESS", "WAITING_FOR_PARTS",
                "Waiting for bearing", clock_value, user_ids["arun"],
                data_gap_reason="WAITING_SINCE_UNKNOWN")

    # ---- PM plans and the work orders that hold their reservations ---------------
    pm_rows = [
        # asset, due, kit, materialised_at
        ("M01", "2026-11-11T08:00:00+05:30", [("SP-BRG-6205", 2)], "2026-11-04T08:00:00+05:30"),
        ("M05", "2026-11-15T08:00:00+05:30", [("SP-BELT-HTD", 1)], "2026-11-08T08:00:00+05:30"),
        ("M07", "2026-11-09T08:00:00+05:30", [("SP-FILT-10U", 1)], "2026-11-02T08:00:00+05:30"),
        ("M09", "2026-11-12T06:00:00+05:30", [("SP-BRG-6205", 1)], "2026-11-05T06:00:00+05:30"),
    ]
    reserved_so_far = {spare[0]: 0 for spare in spares}
    for asset_id, due_at, kit, materialised_at in pm_rows:
        kit_json = json.dumps(
            [{"spare_id": spare_id, "qty": qty} for spare_id, qty in kit], separators=(",", ":")
        )
        cur = conn.execute(
            "INSERT INTO pm_plans(asset_id, due_at, kit_json, status, created_at) "
            "VALUES (?, ?, ?, 'MATERIALISED', ?)",
            (asset_id, due_at, kit_json, materialised_at),
        )
        plan_id = int(cur.lastrowid)
        code = f"PM-{asset_id}"
        cur = conn.execute(
            "INSERT INTO work_orders(code, asset_id, type, status, description, reported_at, "
            "materialised_at, pm_plan_id, created_by) "
            "VALUES (?, ?, 'PM', 'OPEN', ?, ?, ?, ?, ?)",
            (code, asset_id, f"PM kit for {asset_id}", due_at, materialised_at, plan_id,
             user_ids["priya"]),
        )
        pm_wo_id = int(cur.lastrowid)
        _seed_event(conn, pm_wo_id, materialised_at, None, "OPEN", "PM materialised",
                    clock_value, user_ids["priya"])
        for spare_id, qty in kit:
            cur = conn.execute(
                "INSERT INTO reservations(spare_id, wo_id, qty, status, priority, created_at) "
                "VALUES (?, ?, ?, 'ACTIVE', 'PM', ?)",
                (spare_id, pm_wo_id, qty, materialised_at),
            )
            reservation_id = int(cur.lastrowid)
            reserved_so_far[spare_id] += qty
            conn.execute(
                "INSERT INTO stock_movements(spare_id, kind, qty, on_hand_after, reserved_after, "
                "wo_id, reservation_id, note, at) VALUES (?, 'RESERVE', ?, ?, ?, ?, ?, ?, ?)",
                (spare_id, qty, _spare_on_hand(spares, spare_id),
                 reserved_so_far[spare_id], pm_wo_id, reservation_id, "PM kit reserved",
                 materialised_at),
            )

    # ---- alerts at the snapshot -------------------------------------------------
    notices = [
        ("seed:wo401:priya", user_ids["priya"], None, "WARNING",
         "WO-401 waiting for parts",
         "M05 breakdown is WAITING_FOR_PARTS, but the transition time was never recorded. "
         "Wait duration is censored, not zero.",
         wo401, None),
        ("seed:wo401:mohan", user_ids["mohan"], None, "WARNING",
         "WO-401 waiting for parts",
         "M05 is waiting on a spindle bearing. There is no reservation for this WO and no PR.",
         wo401, None),
        ("seed:m07:priya", user_ids["priya"], None, "WARNING",
         "M07 PM is overdue",
         "PM was due 2026-11-09 08:00 and its filter is still reserved. Execute or reschedule.",
         None, "SP-FILT-10U"),
        ("seed:replenishment:mohan", user_ids["mohan"], None, "WARNING",
         "3 spares at/below ROP with no PR",
         "SP-BRG-6205, SP-BELT-HTD and SP-COOL-20L are at or below reorder point on free stock. "
         "The automatic trigger had not fired before this snapshot.",
         None, None),
    ]
    for key, user_id, role, severity, title, body, wo_id, spare_id in notices:
        conn.execute(
            "INSERT INTO notifications_outbox(dedupe_key, recipient_user_id, recipient_role, "
            "severity, title, body, wo_id, spare_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, user_id, role, severity, title, body, wo_id, spare_id, clock_value),
        )

    state_set(conn, "clock_now", clock_value)
    state_set(conn, "seq_wo", "401")
    state_set(conn, "seq_pr", "0")
    state_set(conn, "seeded", "1")
    state_set(conn, "seeded_at", clock_value)


def _spare_on_hand(spares: list[tuple], spare_id: str) -> int:
    for spare in spares:
        if spare[0] == spare_id:
            return int(spare[3])
    raise KeyError(spare_id)


def _seed_event(
    conn: sqlite3.Connection,
    wo_id: int,
    at: str | None,
    from_status: str | None,
    to_status: str,
    reason: str,
    recorded_at: str,
    actor_id: int | None,
    data_gap_reason: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO wo_events(wo_id, at, from_status, to_status, actor_id, reason, "
        "data_gap_reason, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (wo_id, at, from_status, to_status, actor_id, reason, data_gap_reason, recorded_at),
    )


# --------------------------------------------------------------------------- integrity


def integrity_report(conn: sqlite3.Connection) -> dict:
    checks = {}
    for view in (
        "v_reserved_mismatch",
        "v_wo_status_mismatch",
        "v_on_hand_mismatch",
        "v_reserved_ledger_mismatch",
    ):
        checks[view] = [dict(row) for row in conn.execute(f"SELECT * FROM {view}")]
    checks["ok"] = all(not rows for rows in checks.values() if isinstance(rows, list))
    return checks
