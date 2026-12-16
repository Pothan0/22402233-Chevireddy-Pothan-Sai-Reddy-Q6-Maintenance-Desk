-- Unit-2 Maintenance Desk — schema
-- SQLite 3.35+. All timestamps are ISO-8601 with the IST offset (+05:30).
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  username      TEXT NOT NULL UNIQUE,
  display_name  TEXT NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('MANAGER','STORE','TECH')),
  pin_salt      TEXT NOT NULL,
  pin_hash      TEXT NOT NULL,
  active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);

CREATE TABLE IF NOT EXISTS sessions (
  token         TEXT PRIMARY KEY,
  user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at    TEXT NOT NULL,
  last_seen_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_state (
  key           TEXT PRIMARY KEY,
  value         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  cell          TEXT,
  tier          INTEGER NOT NULL CHECK (tier IN (1,2)),
  status        TEXT NOT NULL DEFAULT 'RUNNING'
                CHECK (status IN ('RUNNING','BREAKDOWN'))
);

CREATE TABLE IF NOT EXISTS spares (
  id                TEXT PRIMARY KEY,
  description       TEXT NOT NULL,
  unit              TEXT NOT NULL DEFAULT 'pcs',
  on_hand           INTEGER NOT NULL CHECK (on_hand >= 0),
  reserved          INTEGER NOT NULL CHECK (reserved >= 0),
  reorder_point     INTEGER NOT NULL CHECK (reorder_point >= 0),
  unit_price_paise  INTEGER NOT NULL CHECK (unit_price_paise >= 0),
  lead_time_hours   REAL CHECK (lead_time_hours IS NULL OR lead_time_hours >= 0),
  available         INTEGER GENERATED ALWAYS AS (on_hand - reserved) VIRTUAL,
  CHECK (reserved <= on_hand)
);

CREATE TABLE IF NOT EXISTS pm_plans (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  asset_id      TEXT NOT NULL REFERENCES assets(id),
  due_at        TEXT NOT NULL,
  kit_json      TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'PLANNED'
                CHECK (status IN ('PLANNED','MATERIALISED','DONE','CANCELLED')),
  created_at    TEXT NOT NULL,
  UNIQUE (asset_id, due_at)
);

CREATE TABLE IF NOT EXISTS work_orders (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  code             TEXT NOT NULL UNIQUE,
  asset_id         TEXT NOT NULL REFERENCES assets(id),
  type             TEXT NOT NULL CHECK (type IN ('BREAKDOWN','PM')),
  status           TEXT NOT NULL
                   CHECK (status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS','RESOLVED','CLOSED','CANCELLED')),
  description      TEXT,
  reported_at      TEXT NOT NULL,
  materialised_at  TEXT,
  started_at       TEXT,
  resolved_at      TEXT,
  closed_at        TEXT,
  pm_plan_id       INTEGER UNIQUE REFERENCES pm_plans(id),
  created_by       INTEGER REFERENCES users(id),
  at_risk_reason   TEXT,
  at_risk_since    TEXT,
  decide_by        TEXT,
  data_gap_reason  TEXT,
  CHECK ((at_risk_reason IS NULL) = (at_risk_since IS NULL)),
  CHECK (at_risk_reason IS NULL OR decide_by IS NOT NULL),
  CHECK (type = 'PM' OR pm_plan_id IS NULL)
);

CREATE TABLE IF NOT EXISTS wo_events (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  wo_id            INTEGER NOT NULL REFERENCES work_orders(id),
  at               TEXT,
  from_status      TEXT,
  to_status        TEXT NOT NULL,
  actor_id         INTEGER REFERENCES users(id),
  reason           TEXT,
  data_gap_reason  TEXT,
  recorded_at      TEXT NOT NULL,
  CHECK (at IS NOT NULL OR data_gap_reason IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS reservations (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  spare_id    TEXT NOT NULL REFERENCES spares(id),
  wo_id       INTEGER NOT NULL REFERENCES work_orders(id),
  qty         INTEGER NOT NULL CHECK (qty > 0),
  status      TEXT NOT NULL CHECK (status IN ('ACTIVE','RELEASED','ISSUED','PREEMPTED')),
  priority    TEXT NOT NULL CHECK (priority IN ('PM','BREAKDOWN','EMERGENCY')),
  created_at  TEXT NOT NULL,
  closed_at   TEXT,
  CHECK ((status = 'ACTIVE') = (closed_at IS NULL))
);

CREATE TABLE IF NOT EXISTS purchase_requisitions (
  id                       INTEGER PRIMARY KEY AUTOINCREMENT,
  code                     TEXT NOT NULL UNIQUE,
  spare_id                 TEXT NOT NULL REFERENCES spares(id),
  qty                      INTEGER NOT NULL CHECK (qty > 0),
  received_qty             INTEGER NOT NULL DEFAULT 0
                           CHECK (received_qty >= 0 AND received_qty <= qty),
  status                   TEXT NOT NULL DEFAULT 'ACTIVE'
                           CHECK (status IN ('ACTIVE','CLOSED','CANCELLED')),
  reason                   TEXT NOT NULL,
  expedite                 INTEGER NOT NULL DEFAULT 0 CHECK (expedite IN (0,1)),
  allocate_first_to_wo_id  INTEGER REFERENCES work_orders(id),
  donor_restore_qty        INTEGER NOT NULL DEFAULT 0 CHECK (donor_restore_qty >= 0),
  donor_restored_qty       INTEGER NOT NULL DEFAULT 0
                           CHECK (donor_restored_qty >= 0 AND donor_restored_qty <= donor_restore_qty),
  created_at               TEXT NOT NULL,
  created_by               INTEGER REFERENCES users(id),
  closed_at                TEXT,
  CHECK ((status = 'ACTIVE') = (closed_at IS NULL))
);

CREATE TABLE IF NOT EXISTS preemptions (
  id                    INTEGER PRIMARY KEY AUTOINCREMENT,
  spare_id              TEXT NOT NULL REFERENCES spares(id),
  donor_reservation_id  INTEGER NOT NULL REFERENCES reservations(id),
  donor_wo_id           INTEGER NOT NULL REFERENCES work_orders(id),
  requester_wo_id       INTEGER NOT NULL REFERENCES work_orders(id),
  qty                   INTEGER NOT NULL CHECK (qty > 0),
  reason                TEXT NOT NULL,
  actor_id              INTEGER REFERENCES users(id),
  at                    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_movements (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  spare_id        TEXT NOT NULL REFERENCES spares(id),
  kind            TEXT NOT NULL
                  CHECK (kind IN ('RECEIPT','RESERVE','RELEASE','ISSUE_FREE',
                                  'ISSUE_RESERVED','PREEMPT_OUT','PREEMPT_IN','ADJUSTMENT')),
  qty             INTEGER NOT NULL CHECK (qty > 0),
  on_hand_after   INTEGER NOT NULL CHECK (on_hand_after >= 0),
  reserved_after  INTEGER NOT NULL CHECK (reserved_after >= 0),
  wo_id           INTEGER REFERENCES work_orders(id),
  reservation_id  INTEGER REFERENCES reservations(id),
  pr_id           INTEGER REFERENCES purchase_requisitions(id),
  actor_id        INTEGER REFERENCES users(id),
  note            TEXT,
  at              TEXT NOT NULL,
  CHECK (reserved_after <= on_hand_after)
);

CREATE TABLE IF NOT EXISTS notifications_outbox (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT,
  dedupe_key         TEXT NOT NULL UNIQUE,
  recipient_user_id  INTEGER REFERENCES users(id),
  recipient_role     TEXT CHECK (recipient_role IS NULL OR recipient_role IN ('MANAGER','STORE','TECH')),
  severity           TEXT NOT NULL CHECK (severity IN ('INFO','WARNING','CRITICAL')),
  title              TEXT NOT NULL,
  body               TEXT NOT NULL,
  wo_id              INTEGER REFERENCES work_orders(id),
  spare_id           TEXT REFERENCES spares(id),
  pr_id              INTEGER REFERENCES purchase_requisitions(id),
  created_at         TEXT NOT NULL,
  delivered_at       TEXT,
  read_at            TEXT,
  CHECK (recipient_user_id IS NOT NULL OR recipient_role IS NOT NULL)
);

-- One ACTIVE reservation per (spare, work order).
CREATE UNIQUE INDEX IF NOT EXISTS one_active_reservation
  ON reservations(spare_id, wo_id) WHERE status = 'ACTIVE';

-- One ACTIVE PR per spare. This is the duplicate-PR guard, not an app check.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_pr
  ON purchase_requisitions(spare_id) WHERE status = 'ACTIVE';

-- A machine can have only one unfinished breakdown at a time.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_breakdown
  ON work_orders(asset_id)
  WHERE type = 'BREAKDOWN' AND status IN ('OPEN','IN_PROGRESS','WAITING_FOR_PARTS');

CREATE INDEX IF NOT EXISTS idx_wo_asset ON work_orders(asset_id, type, reported_at);
CREATE INDEX IF NOT EXISTS idx_events_wo ON wo_events(wo_id, id);
CREATE INDEX IF NOT EXISTS idx_res_spare ON reservations(spare_id, status);
CREATE INDEX IF NOT EXISTS idx_mov_spare ON stock_movements(spare_id, id);
CREATE INDEX IF NOT EXISTS idx_pr_spare ON purchase_requisitions(spare_id, status);

-- Append-only ledgers.
CREATE TRIGGER IF NOT EXISTS wo_events_no_update
BEFORE UPDATE ON wo_events
BEGIN SELECT RAISE(ABORT, 'wo_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS wo_events_no_delete
BEFORE DELETE ON wo_events
BEGIN SELECT RAISE(ABORT, 'wo_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS stock_movements_no_update
BEFORE UPDATE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stock_movements is append-only'); END;

CREATE TRIGGER IF NOT EXISTS stock_movements_no_delete
BEFORE DELETE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stock_movements is append-only'); END;

-- Integrity views: the app exposes these; the test suite asserts they are empty.
CREATE VIEW IF NOT EXISTS v_reserved_mismatch AS
SELECT s.id AS spare_id, s.reserved, COALESCE(SUM(r.qty), 0) AS active_reserved
FROM spares s
LEFT JOIN reservations r ON r.spare_id = s.id AND r.status = 'ACTIVE'
GROUP BY s.id
HAVING s.reserved <> COALESCE(SUM(r.qty), 0);

CREATE VIEW IF NOT EXISTS v_wo_status_mismatch AS
SELECT w.id AS wo_id, w.code, w.status AS stored_status, e.to_status AS projected_status
FROM work_orders w
LEFT JOIN wo_events e ON e.id = (SELECT MAX(id) FROM wo_events WHERE wo_id = w.id)
WHERE e.id IS NULL OR e.to_status <> w.status;

CREATE VIEW IF NOT EXISTS v_on_hand_mismatch AS
SELECT s.id AS spare_id, s.on_hand AS stored_on_hand,
       COALESCE(SUM(CASE
         WHEN m.kind = 'RECEIPT' THEN m.qty
         WHEN m.kind IN ('ISSUE_FREE','ISSUE_RESERVED') THEN -m.qty
         ELSE 0 END), 0) AS ledger_on_hand
FROM spares s
LEFT JOIN stock_movements m ON m.spare_id = s.id
GROUP BY s.id
HAVING s.on_hand <> COALESCE(SUM(CASE
  WHEN m.kind = 'RECEIPT' THEN m.qty
  WHEN m.kind IN ('ISSUE_FREE','ISSUE_RESERVED') THEN -m.qty
  ELSE 0 END), 0);

CREATE VIEW IF NOT EXISTS v_reserved_ledger_mismatch AS
SELECT s.id AS spare_id, s.reserved AS stored_reserved,
       COALESCE(SUM(CASE
         WHEN m.kind IN ('RESERVE','PREEMPT_IN') THEN m.qty
         WHEN m.kind IN ('RELEASE','ISSUE_RESERVED','PREEMPT_OUT') THEN -m.qty
         ELSE 0 END), 0) AS ledger_reserved
FROM spares s
LEFT JOIN stock_movements m ON m.spare_id = s.id
GROUP BY s.id
HAVING s.reserved <> COALESCE(SUM(CASE
  WHEN m.kind IN ('RESERVE','PREEMPT_IN') THEN m.qty
  WHEN m.kind IN ('RELEASE','ISSUE_RESERVED','PREEMPT_OUT') THEN -m.qty
  ELSE 0 END), 0);
