"""Acceptance tests for the domain layer. No third-party dependencies."""
from __future__ import annotations

import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from maintdesk import db, domain  # noqa: E402


class DomainTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "desk.db"
        self.conn = db.connect(self.path)
        db.init_db(self.conn)
        self.now = db.clock(self.conn)
        self.priya = self.user_id("priya")
        self.mohan = self.user_id("mohan")
        self.arun = self.user_id("arun")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def user_id(self, username: str) -> int:
        return int(self.conn.execute(
            "SELECT id FROM users WHERE username = ?", (username,)
        ).fetchone()["id"])

    def spare(self, spare_id: str) -> dict:
        return domain.get_spare(self.conn, spare_id)

    def wo(self, code: str) -> dict:
        return domain.get_wo(self.conn, code)

    def prs(self, spare_id: str | None = None) -> list[dict]:
        sql = "SELECT * FROM purchase_requisitions"
        params: tuple = ()
        if spare_id:
            sql += " WHERE spare_id = ?"
            params = (spare_id,)
        return [dict(row) for row in self.conn.execute(sql + " ORDER BY id", params)]

    # ------------------------------------------------------------------ seed

    def test_seed_matches_the_brief(self) -> None:
        self.assertEqual(db.iso(self.now), "2026-11-10T02:15:00+05:30")
        expected = {
            "SP-BRG-6205": (3, 3, 0, 4, 850_000),
            "SP-BELT-HTD": (2, 1, 1, 2, 320_000),
            "SP-FILT-10U": (6, 1, 5, 3, 145_000),
            "SP-COOL-20L": (1, 0, 1, 3, 480_000),
        }
        for spare_id, (on_hand, reserved, available, rop, paise) in expected.items():
            spare = self.spare(spare_id)
            self.assertEqual(
                (spare["on_hand"], spare["reserved"], spare["available"],
                 spare["reorder_point"], spare["unit_price_paise"]),
                (on_hand, reserved, available, rop, paise),
                spare_id,
            )
        self.assertEqual(self.wo("WO-401")["status"], "WAITING_FOR_PARTS")
        self.assertEqual(self.wo("WO-401")["data_gap_reason"], "WAITING_SINCE_UNKNOWN")
        self.assertEqual(
            [r["qty"] for r in self.conn.execute(
                "SELECT qty FROM reservations WHERE status='ACTIVE' ORDER BY id")],
            [2, 1, 1, 1],
        )
        self.assertEqual(self.prs(), [])
        report = db.integrity_report(self.conn)
        self.assertTrue(report["ok"], report)

    # ------------------------------------------------------------------ metrics

    def test_metrics_use_resolved_breakdowns_only(self) -> None:
        m = domain.metrics(self.conn, self.now)
        self.assertEqual(m["mttr"]["n"], 2)
        self.assertEqual(m["mttr"]["wo_ids"], ["WO-398", "WO-400"])
        self.assertAlmostEqual(m["mttr"]["hours"], 3.125)      # 3h00 + 3h15 / 2
        self.assertEqual(m["mttr"]["display"], "3h 07m 30s")
        self.assertAlmostEqual(m["wrench"]["hours"], 2.75)     # 2h30 + 3h00 / 2
        self.assertAlmostEqual(m["response"]["hours"], 0.375)  # 22m30
        self.assertEqual(m["parts_wait"]["n"], 2)
        self.assertEqual(m["parts_wait"]["hours"], 0.0)

    def test_mtbf_and_open_age(self) -> None:
        m = domain.metrics(self.conn, self.now)
        self.assertEqual(m["mtbf"]["M05"]["n"], 1)
        self.assertAlmostEqual(m["mtbf"]["M05"]["hours"], 84.0)
        self.assertEqual(m["mtbf"]["M01"]["display"], "insufficient")
        self.assertEqual(m["mtbf"]["M01"]["n"], 0)
        self.assertEqual(len(m["open"]), 1)
        self.assertEqual(m["open"][0]["wo"], "WO-401")
        self.assertEqual(m["open"][0]["age_hours"], 0.0)
        self.assertTrue(m["open"][0]["censored"])

    def test_pm_exclusion_and_wrong_answers(self) -> None:
        m = domain.metrics(self.conn, self.now)
        self.assertIn("planned", {row["reason"].split()[0] for row in m["excluded"]})
        # (3h00 + 3h15 + 1h45 PM) / 3 = 2h40m
        self.assertAlmostEqual(m["wrong_answers"]["include_pm_mttr_hours"], 2.666667, places=5)
        # (3h00 + 3h15 + 0 open) / 3 = 2h05m
        self.assertAlmostEqual(m["wrong_answers"]["open_as_zero_mttr_hours"], 2.083333, places=5)
        self.assertNotIn("WO-401", m["mttr"]["wo_ids"])
        self.assertNotIn("WO-399", m["mttr"]["wo_ids"])

    # ------------------------------------------------------------------ ROP / PR

    def test_replenishment_triggers_on_available_not_on_hand(self) -> None:
        # on_hand 5 > ROP 4, but available 2 <= ROP 4. An on_hand trigger misses it.
        self.conn.execute(
            "INSERT INTO spares(id, description, on_hand, reserved, reorder_point, unit_price_paise) "
            "VALUES ('SP-TEST-ROP', 'Available-basis regression spare', 5, 3, 4, 1000)"
        )
        result = domain.run_replenishment_check(
            self.conn, actor_id=self.mohan, now=self.now
        )
        created = {pr["spare_id"]: pr for pr in result["created"]}
        self.assertIn("SP-TEST-ROP", created)
        self.assertEqual(created["SP-TEST-ROP"]["qty"], 3)  # 4 - 2 + 1
        spare = self.spare("SP-TEST-ROP")
        self.assertGreater(spare["on_hand"], spare["reorder_point"])

    def test_replenishment_creates_three_prs_and_is_idempotent(self) -> None:
        first = domain.run_replenishment_check(
            self.conn, actor_id=self.mohan, now=self.now
        )
        created = {pr["spare_id"]: pr for pr in first["created"]}
        self.assertEqual(set(created), {"SP-BELT-HTD", "SP-BRG-6205", "SP-COOL-20L"})
        self.assertEqual(created["SP-BELT-HTD"]["qty"], 2)  # 2 - 1 + 1
        self.assertEqual(created["SP-BRG-6205"]["qty"], 5)  # 4 - 0 + 1
        self.assertEqual(created["SP-COOL-20L"]["qty"], 3)  # 3 - 1 + 1
        self.assertNotIn("SP-FILT-10U", created)

        second = domain.run_replenishment_check(
            self.conn, actor_id=self.mohan, now=self.now
        )
        self.assertEqual(second["created"], [])
        self.assertEqual(len(second["existing"]), 3)
        for spare_id in ("SP-BELT-HTD", "SP-BRG-6205", "SP-COOL-20L"):
            self.assertEqual(len(self.prs(spare_id)), 1)
        self.assertTrue(db.integrity_report(self.conn)["ok"])

    def test_one_active_pr_survives_concurrent_checks(self) -> None:
        def check() -> int:
            conn = db.connect(self.path)
            try:
                with db.write_tx(conn):
                    result = domain.run_replenishment_check(
                        conn, actor_id=self.mohan, now=self.now
                    )
                return len(result["created"])
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=6) as pool:
            counts = list(pool.map(lambda _: check(), range(6)))
        self.assertEqual(sum(counts), 3)
        rows = self.conn.execute(
            "SELECT spare_id, COUNT(*) AS n FROM purchase_requisitions "
            "WHERE status = 'ACTIVE' GROUP BY spare_id"
        ).fetchall()
        self.assertEqual({row["spare_id"]: row["n"] for row in rows},
                         {"SP-BELT-HTD": 1, "SP-BRG-6205": 1, "SP-COOL-20L": 1})

    # ------------------------------------------------------------------ preemption

    def test_donor_is_m09_for_every_lead_time_regime(self) -> None:
        requester = self.wo("WO-401")
        for lead in (10.0, 40.0, 60.0):
            self.conn.execute(
                "UPDATE spares SET lead_time_hours = ? WHERE id = 'SP-BRG-6205'", (lead,)
            )
            proposal = domain.find_donor(
                self.conn, "SP-BRG-6205", requester, 1, now=self.now
            )
            self.assertEqual(proposal["donor"]["wo_code"], "PM-M09", f"lead={lead}")
            self.assertEqual(
                {c["wo_code"] for c in proposal["candidates"]}, {"PM-M01", "PM-M09"}
            )

    def test_issue_without_accept_returns_preemption_proposal(self) -> None:
        with self.assertRaises(domain.PreemptionRequired) as raised:
            with db.write_tx(self.conn):
                domain.issue_part(
                    self.conn, "WO-401", "SP-BRG-6205", 1,
                    actor_id=self.priya, now=self.now, approver=True,
                )
        details = raised.exception.details
        self.assertEqual(details["remaining"], 1)
        self.assertEqual(details["free_qty"], 0)
        self.assertEqual(details["proposal"]["donor"]["wo_code"], "PM-M09")
        self.assertEqual(self.wo("WO-401")["status"], "WAITING_FOR_PARTS")
        self.assertEqual(self.spare("SP-BRG-6205")["reserved"], 3)

    def test_emergency_preemption_transfers_one_reservation(self) -> None:
        with db.write_tx(self.conn):
            result = domain.issue_part(
                self.conn, "WO-401", "SP-BRG-6205", 1,
                actor_id=self.priya, now=self.now, accept_preempt=True, approver=True,
            )
        self.assertEqual(result["wo"]["status"], "IN_PROGRESS")
        self.assertEqual(result["preemption"]["donor_wo_code"], "PM-M09")
        spare = self.spare("SP-BRG-6205")
        self.assertEqual((spare["on_hand"], spare["reserved"], spare["available"]), (2, 2, 0))

        m09 = self.wo("PM-M09")
        self.assertTrue(m09["at_risk_reason"].startswith("KIT_PREEMPTED"))
        self.assertEqual(m09["decide_by"], "2026-11-12T02:00:00+05:30")
        self.assertIsNone(
            self.conn.execute(
                "SELECT qty FROM reservations WHERE wo_id = ? AND status = 'ACTIVE'",
                (m09["id"],),
            ).fetchone()
        )
        m01 = self.wo("PM-M01")
        self.assertEqual(
            self.conn.execute(
                "SELECT qty FROM reservations WHERE wo_id = ? AND status = 'ACTIVE'",
                (m01["id"],),
            ).fetchone()["qty"],
            2,
        )
        pr = self.prs("SP-BRG-6205")[0]
        self.assertEqual((pr["qty"], pr["expedite"], pr["status"]), (5, 1, "ACTIVE"))
        self.assertEqual(pr["allocate_first_to_wo_id"], m09["id"])
        self.assertEqual(pr["donor_restore_qty"], 1)
        self.assertTrue(db.integrity_report(self.conn)["ok"])

    def test_receipts_rebuild_the_donor_kit_then_close_the_pr(self) -> None:
        with db.write_tx(self.conn):
            domain.issue_part(
                self.conn, "WO-401", "SP-BRG-6205", 1,
                actor_id=self.priya, now=self.now, accept_preempt=True, approver=True,
            )
        pr_code = self.prs("SP-BRG-6205")[0]["code"]

        with db.write_tx(self.conn):
            first = domain.receive_pr(
                self.conn, pr_code, 1, actor_id=self.mohan, now=self.now
            )
        self.assertEqual(first["restored_to_donor"], 1)
        self.assertTrue(first["at_risk_cleared"])
        self.assertEqual(first["donor_wo"], "PM-M09")
        self.assertEqual(first["pr"]["status"], "ACTIVE")
        self.assertIsNone(self.wo("PM-M09")["at_risk_reason"])
        spare = self.spare("SP-BRG-6205")
        self.assertEqual((spare["on_hand"], spare["reserved"], spare["available"]), (3, 3, 0))

        with db.write_tx(self.conn):
            second = domain.receive_pr(
                self.conn, pr_code, 4, actor_id=self.mohan, now=self.now
            )
        self.assertEqual(second["restored_to_donor"], 0)
        self.assertEqual(second["pr"]["status"], "CLOSED")
        spare = self.spare("SP-BRG-6205")
        self.assertEqual((spare["on_hand"], spare["reserved"], spare["available"]), (7, 3, 4))
        self.assertEqual(self.prs("SP-BRG-6205")[0]["status"], "CLOSED")
        self.assertTrue(db.integrity_report(self.conn)["ok"])

        with self.assertRaises(domain.Conflict):
            with db.write_tx(self.conn):
                domain.receive_pr(self.conn, pr_code, 1, actor_id=self.mohan, now=self.now)

    def test_reschedule_clears_at_risk(self) -> None:
        with db.write_tx(self.conn):
            domain.issue_part(
                self.conn, "WO-401", "SP-BRG-6205", 1,
                actor_id=self.priya, now=self.now, accept_preempt=True, approver=True,
            )
        with db.write_tx(self.conn):
            wo = domain.reschedule_pm(
                self.conn, "PM-M09", "2026-11-20T08:00:00+05:30",
                actor_id=self.priya, now=self.now,
            )
        self.assertIsNone(wo["at_risk_reason"])
        self.assertIsNone(wo["decide_by"])
        self.assertEqual(self.wo("PM-M09")["pm_due"], "2026-11-20T08:00:00+05:30")
        self.assertTrue(db.integrity_report(self.conn)["ok"])

    # ------------------------------------------------------------------ work orders

    def test_breakdown_lifecycle_and_duplicate_guard(self) -> None:
        with db.write_tx(self.conn):
            wo = domain.create_breakdown(
                self.conn, "M01", "Lube pump noisy", actor_id=self.arun, now=self.now
            )
        self.assertEqual(wo["code"], "WO-402")
        self.assertEqual(self.conn.execute(
            "SELECT status FROM assets WHERE id = 'M01'").fetchone()["status"],
            "BREAKDOWN",
        )
        with self.assertRaises(domain.Conflict):
            with db.write_tx(self.conn):
                domain.create_breakdown(
                    self.conn, "M01", "Duplicate call", actor_id=self.arun, now=self.now
                )

        with db.write_tx(self.conn):
            domain.transition_wo(
                self.conn, "WO-402", "IN_PROGRESS", actor_id=self.arun, now=self.now
            )
        with self.assertRaises(domain.Conflict):
            with db.write_tx(self.conn):
                domain.transition_wo(
                    self.conn, "WO-402", "CLOSED", actor_id=self.arun, now=self.now
                )
        for target in ("RESOLVED", "CLOSED"):
            with db.write_tx(self.conn):
                wo = domain.transition_wo(
                    self.conn, "WO-402", target, actor_id=self.arun,
                    now=self.now + timedelta(hours=1),
                )
        self.assertEqual(wo["status"], "CLOSED")
        self.assertEqual(self.conn.execute(
            "SELECT status FROM assets WHERE id = 'M01'").fetchone()["status"],
            "RUNNING",
        )
        self.assertTrue(db.integrity_report(self.conn)["ok"])

    def test_closing_resolved_wo_releases_unused_reservation(self) -> None:
        # PM-M01 holds 2 bearings; close it after resolve and the kit returns.
        with db.write_tx(self.conn):
            domain.transition_wo(
                self.conn, "PM-M01", "IN_PROGRESS", actor_id=self.priya, now=self.now
            )
            domain.transition_wo(
                self.conn, "PM-M01", "RESOLVED", actor_id=self.priya, now=self.now
            )
            domain.transition_wo(
                self.conn, "PM-M01", "CLOSED", actor_id=self.priya, now=self.now
            )
        spare = self.spare("SP-BRG-6205")
        self.assertEqual((spare["on_hand"], spare["reserved"], spare["available"]), (3, 1, 2))
        self.assertTrue(db.integrity_report(self.conn)["ok"])


if __name__ == "__main__":
    unittest.main()
