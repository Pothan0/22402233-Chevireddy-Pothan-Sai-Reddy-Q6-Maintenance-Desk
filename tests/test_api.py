"""HTTP acceptance tests for the Maintenance Desk app."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from maintdesk import db  # noqa: E402


class ApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "api.db"
        conn = db.connect(self.path)
        db.init_db(conn)
        conn.close()

        self.httpd = app.make_server("127.0.0.1", 0, self.path, quiet=True)
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers

    def opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(CookieJar())
        )

    def request(self, method: str, path: str, *, body=None, opener=None,
                fetch: bool = True) -> tuple[int, dict, dict]:
        data = None
        headers = {"Connection": "close"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if fetch:
            headers["X-Requested-With"] = "fetch"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        client = opener or self.opener()
        try:
            with client.open(request, timeout=10) as response:
                raw = response.read()
                return (
                    response.status,
                    json.loads(raw) if raw else {},
                    dict(response.headers),
                )
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw else {}, dict(exc.headers)

    def raw_get(self, path: str) -> tuple[int, bytes, dict]:
        request = urllib.request.Request(
            self.base + path, headers={"Connection": "close"}, method="GET"
        )
        try:
            with self.opener().open(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def login(self, username: str = "priya", pin: str = "1111") -> urllib.request.OpenerDirector:
        client = self.opener()
        status, data, _ = self.request(
            "POST", "/api/login", body={"username": username, "pin": pin}, opener=client
        )
        self.assertEqual(status, 200, data)
        return client

    # ------------------------------------------------------------------ auth / shell

    def test_health_directory_and_login(self) -> None:
        status, health, _ = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, directory, _ = self.request("GET", "/api/directory")
        self.assertEqual(status, 200)
        self.assertEqual(
            [user["username"] for user in directory["users"]],
            ["priya", "mohan", "arun"],
        )
        self.assertTrue(all("pin" not in user for user in directory["users"]))

        status, data, _ = self.request(
            "POST", "/api/login", body={"username": "priya", "pin": "0000"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "UNAUTHORIZED")

        status, data, headers = self.request(
            "POST", "/api/login", body={"username": "priya", "pin": "1111"}
        )
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("md_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_dashboard_requires_login_and_csrf(self) -> None:
        status, data, _ = self.request("GET", "/api/dashboard")
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "UNAUTHORIZED")

        client = self.login()
        status, data, _ = self.request("GET", "/api/me", opener=client)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "MANAGER")

        # Authenticated POST without the same-origin header is refused.
        status, data, _ = self.request(
            "POST", "/api/replenishment/check", body={}, opener=client, fetch=False
        )
        self.assertEqual(status, 403)

        status, data, _ = self.request(
            "POST", "/api/replenishment/check", body={}, opener=client
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(data["created"]), 3)

    def test_logout_invalidates_session(self) -> None:
        client = self.login()
        status, _, _ = self.request("POST", "/api/logout", body={}, opener=client)
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/api/me", opener=client)
        self.assertEqual(status, 401)

    def test_static_index_scripts_and_traversal(self) -> None:
        status, body, headers = self.raw_get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Maintenance Desk", body)
        self.assertIn("Content-Security-Policy", headers)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])

        status, body, headers = self.raw_get("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", headers["Content-Type"])

        status, _, _ = self.raw_get("/%2e%2e%2fapp.py")
        self.assertEqual(status, 404)

    # ------------------------------------------------------------------ emergency flow

    def test_emergency_preemption_flow_over_http(self) -> None:
        client = self.login()

        status, data, _ = self.request(
            "POST", "/api/work-orders/WO-401/issue",
            body={"spare_id": "SP-BRG-6205", "qty": 1}, opener=client,
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "PREEMPTION_REQUIRED")
        details = data["error"]["details"]
        self.assertEqual(details["free_qty"], 0)
        self.assertEqual(details["proposal"]["donor"]["wo_code"], "PM-M09")
        self.assertEqual(details["proposal"]["donor"]["slack_hours"], 51.75)

        status, result, _ = self.request(
            "POST", "/api/work-orders/WO-401/issue",
            body={"spare_id": "SP-BRG-6205", "qty": 1, "accept_preempt": True},
            opener=client,
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["wo"]["status"], "IN_PROGRESS")
        self.assertEqual(result["preemption"]["donor_wo_code"], "PM-M09")
        self.assertEqual(result["pr"]["code"], "PR-001")
        self.assertEqual(result["spare"]["available"], 0)
        self.assertEqual(
            (result["spare"]["on_hand"], result["spare"]["reserved"]), (2, 2)
        )

        status, detail, _ = self.request("GET", "/api/work-orders/PM-M09", opener=client)
        self.assertEqual(status, 200)
        self.assertTrue(detail["wo"]["at_risk_reason"].startswith("KIT_PREEMPTED"))
        self.assertEqual(detail["wo"]["decide_by"], "2026-11-12T02:00:00+05:30")

        status, dashboard, _ = self.request("GET", "/api/dashboard", opener=client)
        self.assertEqual(status, 200)
        self.assertEqual([wo["code"] for wo in dashboard["at_risk"]], ["PM-M09"])
        brg = next(s for s in dashboard["spares"] if s["id"] == "SP-BRG-6205")
        self.assertEqual((brg["on_hand"], brg["reserved"], brg["available"]), (2, 2, 0))
        self.assertEqual(brg["active_pr"]["code"], "PR-001")

        status, metrics, _ = self.request("GET", "/api/metrics", opener=client)
        self.assertEqual(metrics["mttr"]["display"], "3h 07m 30s")
        self.assertEqual(metrics["mtbf"]["M05"]["display"], "84h 00m 00s")
        self.assertEqual(metrics["open"][0]["wo"], "WO-401")

        status, report, _ = self.request("GET", "/api/integrity", opener=client)
        self.assertEqual(status, 200)
        self.assertTrue(report["ok"], report)

        status, first, _ = self.request(
            "POST", "/api/requisitions/PR-001/receive", body={"qty": 1}, opener=client
        )
        self.assertEqual(status, 200, first)
        self.assertEqual(first["restored_to_donor"], 1)
        self.assertTrue(first["at_risk_cleared"])
        self.assertEqual(first["pr"]["status"], "ACTIVE")

        status, second, _ = self.request(
            "POST", "/api/requisitions/PR-001/receive", body={"qty": 4}, opener=client
        )
        self.assertEqual(status, 200, second)
        self.assertEqual(second["pr"]["status"], "CLOSED")
        self.assertEqual(second["spare"]["available"], 4)

        status, data, _ = self.request(
            "POST", "/api/requisitions/PR-001/receive", body={"qty": 1}, opener=client
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "CONFLICT")

    # ------------------------------------------------------------------ RBAC

    def test_role_permissions(self) -> None:
        store = self.login("mohan", "2222")
        status, _, _ = self.request(
            "POST", "/api/work-orders", body={"asset_id": "M01", "description": "x"},
            opener=store,
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/integrity", opener=store)
        self.assertEqual(status, 403)
        status, data, _ = self.request(
            "POST", "/api/replenishment/check", body={}, opener=store
        )
        self.assertEqual(status, 200, data)

        tech = self.login("arun", "3333")
        status, _, _ = self.request(
            "POST", "/api/replenishment/check", body={}, opener=tech
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request(
            "POST", "/api/clock/advance", body={"minutes": 60}, opener=tech
        )
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/integrity", opener=tech)
        self.assertEqual(status, 403)
        status, data, _ = self.request(
            "GET", "/api/requisitions", opener=tech
        )
        self.assertEqual(status, 200)

        manager = self.login()
        status, data, _ = self.request(
            "POST", "/api/clock/advance", body={"minutes": 60}, opener=manager
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["clock"], "2026-11-10T03:15:00+05:30")

    # ------------------------------------------------------------------ work orders

    def test_report_breakdown_duplicate_and_lifecycle(self) -> None:
        tech = self.login("arun", "3333")
        status, data, _ = self.request(
            "POST", "/api/work-orders",
            body={"asset_id": "M01", "description": "Lube pump noisy"}, opener=tech,
        )
        self.assertEqual(status, 201, data)
        code = data["work_order"]["code"]
        self.assertEqual(code, "WO-402")

        status, data, _ = self.request(
            "POST", "/api/work-orders",
            body={"asset_id": "M01", "description": "Duplicate call"}, opener=tech,
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["details"]["existing_wo"], code)

        status, data, _ = self.request(
            "POST", "/api/work-orders",
            body={"asset_id": "M99", "description": "Ghost"}, opener=tech,
        )
        self.assertEqual(status, 404)

        for action, expected in (
            ("start", "IN_PROGRESS"), ("wait", "WAITING_FOR_PARTS"),
            ("resume", "IN_PROGRESS"), ("resolve", "RESOLVED"), ("close", "CLOSED"),
        ):
            status, data, _ = self.request(
                "POST", f"/api/work-orders/{code}/{action}", body={}, opener=tech
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(data["work_order"]["status"], expected)

        status, data, _ = self.request("GET", f"/api/work-orders/{code}", opener=tech)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(data["events"]), 6)
        self.assertEqual(data["wo"]["status"], "CLOSED")
        status, assets, _ = self.request("GET", "/api/assets", opener=tech)
        m01 = next(asset for asset in assets["assets"] if asset["id"] == "M01")
        self.assertEqual(m01["status"], "RUNNING")

    # ------------------------------------------------------------------ notifications

    def test_notifications_read_mark(self) -> None:
        client = self.login()
        status, data, _ = self.request("GET", "/api/notifications", opener=client)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(data["notifications"]), 2)
        unread = [n for n in data["notifications"] if not n["read_at"]]
        self.assertGreaterEqual(len(unread), 2)

        status, data, _ = self.request(
            "POST", f"/api/notifications/{unread[0]['id']}/read", body={}, opener=client
        )
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "POST", "/api/notifications/read-all", body={}, opener=client
        )
        self.assertEqual(status, 200)
        status, data, _ = self.request(
            "GET", "/api/notifications?unread=1", opener=client
        )
        self.assertEqual(data["notifications"], [])

    def test_unknown_endpoint_is_404(self) -> None:
        client = self.login()
        status, data, _ = self.request("GET", "/api/nope", opener=client)
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
