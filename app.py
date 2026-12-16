"""Unit-2 Maintenance Desk — standard-library HTTP server.

Run:  python app.py
Then: http://127.0.0.1:8080
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import secrets
import sqlite3
import sys
import time
import traceback
from datetime import timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from maintdesk import db, domain

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
MAX_BODY = 1_000_000
SESSION_COOKIE = "md_session"


def _cookie_header(token: str, max_age: int = 43_200) -> str:
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
        f"Max-Age={max_age}"
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "MaintenanceDesk/1.0"
    protocol_version = "HTTP/1.1"

    # ---- plumbing ---------------------------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:
        if not getattr(self.server, "quiet", False):
            sys.stderr.write(
                f"[{time.strftime('%H:%M:%S')}] {self.client_address[0]} {fmt % args}\n"
            )

    def _conn(self) -> sqlite3.Connection:
        return db.connect(self.server.db_path)  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: Any, headers: list[tuple[str, str]] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in headers or []:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> None:
        """Buffer the whole POST body before routing.

        Without this, a request rejected early (401/403/404) leaves its body in
        the keep-alive stream and the next request line is parsed as "{}GET ...".
        """
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length else 0
        except ValueError as exc:
            raise domain.DomainError("Invalid Content-Length") from exc
        if length < 0 or length > MAX_BODY:
            raise domain.DomainError("Request body is too large")
        self._raw_body = self.rfile.read(length) if length else b""

    def _body(self) -> dict:
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise domain.DomainError("Content-Type must be application/json")
        raw = getattr(self, "_raw_body", b"")
        try:
            value = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise domain.DomainError("Invalid JSON body") from exc
        if not isinstance(value, dict):
            raise domain.DomainError("JSON body must be an object")
        return value

    def _require_fetch(self) -> None:
        if self.headers.get("X-Requested-With") != "fetch":
            raise domain.Forbidden("State-changing requests must be same-origin fetch")

    def _authenticate(self, conn: sqlite3.Connection) -> dict | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get(SESSION_COOKIE)
        if not morsel:
            return None
        row = conn.execute(
            "SELECT u.id, u.username, u.display_name, u.role, s.last_seen_at "
            "FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token = ? AND u.active = 1",
            (morsel.value,),
        ).fetchone()
        if not row:
            return None
        last_seen = db.parse_dt(row["last_seen_at"])
        if last_seen is None or db.real_now() - last_seen > timedelta(hours=db.SESSION_HOURS):
            conn.execute("DELETE FROM sessions WHERE token = ?", (morsel.value,))
            return None
        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE token = ?",
            (db.iso(db.real_now()), morsel.value),
        )
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
        }

    @staticmethod
    def _require_role(user: dict | None, *roles: str) -> dict:
        if not user:
            raise domain.Unauthorized("Sign in required")
        if user["role"] not in roles:
            raise domain.Forbidden(f"Requires role: {', '.join(roles)}")
        return user

    @staticmethod
    def _q(query: dict, key: str, default: str | None = None) -> str | None:
        values = query.get(key)
        return values[0] if values else default

    # ---- dispatch ---------------------------------------------------------

    def do_GET(self) -> None:
        self._safe("GET")

    def do_POST(self) -> None:
        self._safe("POST")

    def _safe(self, method: str) -> None:
        try:
            if method == "POST":
                self._read_body()
            self._dispatch(method)
        except domain.DomainError as exc:
            self._send_json(
                exc.status,
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            )
        except (BrokenPipeError, ConnectionResetError):
            pass
        except sqlite3.IntegrityError as exc:
            if getattr(self.server, "quiet", False):
                traceback.print_exc()
            self._send_json(
                409,
                {"error": {"code": "CONSTRAINT", "message": "A database invariant rejected this operation.",
                           "details": {"detail": str(exc)}}},
            )
        except Exception:
            traceback.print_exc()
            try:
                self._send_json(
                    500,
                    {"error": {"code": "INTERNAL", "message": "Internal server error."}},
                )
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/"):
            if method == "GET":
                self._serve_static(path)
                return
            raise domain.NotFound("Unknown endpoint")

        conn = self._conn()
        try:
            if method == "POST":
                self._require_fetch()
            user: dict | None = None
            public = path in ("/api/health", "/api/directory") or (
                method == "POST" and path == "/api/login"
            )
            if not public:
                user = self._authenticate(conn)
                if not user:
                    raise domain.Unauthorized("Sign in required")
            if method == "GET":
                self._route_get(conn, user, path, parse_qs(parsed.query))
            else:
                self._route_post(conn, user, path)
        finally:
            conn.close()

    # ---- static -----------------------------------------------------------

    def _serve_static(self, path: str) -> None:
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        rel = "index.html" if path == "/" else path.lstrip("/")
        candidate = (WEB_DIR / rel).resolve()
        if not candidate.is_relative_to(WEB_DIR.resolve()) or not candidate.is_file():
            raise domain.NotFound("File not found")
        content_type = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if candidate.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        elif candidate.suffix == ".js":
            content_type = "text/javascript; charset=utf-8"
        elif candidate.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        self._send_bytes(200, candidate.read_bytes(), content_type)

    # ---- GET routes -------------------------------------------------------

    def _route_get(self, conn: sqlite3.Connection, user: dict | None, path: str, query: dict) -> None:
        if path == "/api/health":
            report = db.integrity_report(conn)
            self._send_json(
                200 if report["ok"] else 503,
                {"ok": report["ok"], "clock": db.iso(db.clock(conn)), "integrity": report,
                 "version": self.server_version},
            )
            return
        if path == "/api/directory":
            rows = conn.execute(
                "SELECT id, username, display_name, role FROM users WHERE active = 1 ORDER BY id"
            ).fetchall()
            self._send_json(200, {"users": [dict(row) for row in rows]})
            return
        if path == "/api/me":
            self._send_json(200, {"user": user, "clock": db.iso(db.clock(conn))})
            return
        if path == "/api/clock":
            self._send_json(200, {"clock": db.iso(db.clock(conn))})
            return
        if path == "/api/dashboard":
            self._send_json(200, domain.dashboard(conn, user, db.clock(conn)))
            return
        if path == "/api/assets":
            self._send_json(200, {"assets": domain.assets_list(conn, db.clock(conn))})
            return
        if path == "/api/spares":
            self._send_json(200, {"spares": domain.spares_list(conn, db.clock(conn))})
            return
        match = re.fullmatch(r"/api/spares/([^/]+)/movements", path)
        if match:
            self._send_json(200, {"movements": domain.movements_for(conn, match.group(1))})
            return
        if path == "/api/work-orders":
            self._send_json(
                200,
                {"work_orders": domain.work_orders_list(
                    conn, db.clock(conn), status=self._q(query, "status"),
                    wo_type=self._q(query, "type"), asset_id=self._q(query, "asset_id"),
                )},
            )
            return
        match = re.fullmatch(r"/api/work-orders/([^/]+)", path)
        if match:
            self._send_json(200, domain.work_order_detail(conn, match.group(1), db.clock(conn)))
            return
        if path == "/api/requisitions":
            self._send_json(200, {"requisitions": domain.requisitions_list(conn)})
            return
        if path == "/api/metrics":
            self._send_json(200, domain.metrics(conn, db.clock(conn)))
            return
        if path == "/api/notifications":
            unread_only = self._q(query, "unread") == "1"
            items = domain.notifications_for(conn, user, unread_only=unread_only)
            self._send_json(
                200,
                {"notifications": items,
                 "unread": sum(1 for item in items if not item["read_at"])},
            )
            return
        if path == "/api/integrity":
            self._require_role(user, "MANAGER")
            self._send_json(200, db.integrity_report(conn))
            return
        raise domain.NotFound("Unknown endpoint")

    # ---- POST routes ------------------------------------------------------

    def _route_post(self, conn: sqlite3.Connection, user: dict | None, path: str) -> None:
        if path == "/api/login":
            self._post_login(conn)
            return
        if path == "/api/logout":
            self._post_logout(conn)
            return
        if path == "/api/clock/advance":
            self._require_role(user, "MANAGER")
            body = self._body()
            try:
                minutes = int(body.get("minutes", 0))
            except (TypeError, ValueError) as exc:
                raise domain.DomainError("minutes must be an integer") from exc
            if minutes < 1 or minutes > 1440:
                raise domain.DomainError("minutes must be between 1 and 1440")
            with db.write_tx(conn):
                value = db.advance_clock(conn, minutes)
            self._send_json(200, {"clock": db.iso(value)})
            return
        if path == "/api/work-orders":
            self._require_role(user, "TECH", "MANAGER")
            body = self._body()
            with db.write_tx(conn):
                wo = domain.create_breakdown(
                    conn, str(body.get("asset_id", "")), str(body.get("description", "")),
                    actor_id=user["id"], now=db.clock(conn),
                )
            self._send_json(201, {"work_order": wo})
            return
        match = re.fullmatch(r"/api/work-orders/([^/]+)/(start|wait|resume|resolve|close)", path)
        if match:
            self._require_role(user, "TECH", "MANAGER")
            code, action = match.group(1), match.group(2)
            target = {
                "start": "IN_PROGRESS",
                "wait": "WAITING_FOR_PARTS",
                "resume": "IN_PROGRESS",
                "resolve": "RESOLVED",
                "close": "CLOSED",
            }[action]
            with db.write_tx(conn):
                wo = domain.transition_wo(
                    conn, code, target, actor_id=user["id"], now=db.clock(conn),
                    reason=f"{action} by {user['display_name']}",
                )
            self._send_json(200, {"work_order": wo})
            return
        match = re.fullmatch(r"/api/work-orders/([^/]+)/issue", path)
        if match:
            self._require_role(user, "TECH", "STORE", "MANAGER")
            body = self._body()
            try:
                qty = int(body.get("qty", 0))
            except (TypeError, ValueError) as exc:
                raise domain.DomainError("qty must be an integer") from exc
            with db.write_tx(conn):
                result = domain.issue_part(
                    conn, match.group(1), str(body.get("spare_id", "")), qty,
                    actor_id=user["id"], now=db.clock(conn),
                    accept_preempt=bool(body.get("accept_preempt")),
                    approver=(user["role"] == "MANAGER"),
                )
            self._send_json(200, result)
            return
        match = re.fullmatch(r"/api/work-orders/([^/]+)/reschedule", path)
        if match:
            self._require_role(user, "MANAGER")
            body = self._body()
            with db.write_tx(conn):
                wo = domain.reschedule_pm(
                    conn, match.group(1), str(body.get("due_at", "")),
                    actor_id=user["id"], now=db.clock(conn),
                )
            self._send_json(200, {"work_order": wo})
            return
        if path == "/api/replenishment/check":
            self._require_role(user, "STORE", "MANAGER")
            with db.write_tx(conn):
                result = domain.run_replenishment_check(
                    conn, actor_id=user["id"], now=db.clock(conn)
                )
            self._send_json(200, result)
            return
        match = re.fullmatch(r"/api/requisitions/([^/]+)/receive", path)
        if match:
            self._require_role(user, "STORE", "MANAGER")
            body = self._body()
            try:
                qty = int(body.get("qty", 0))
            except (TypeError, ValueError) as exc:
                raise domain.DomainError("qty must be an integer") from exc
            with db.write_tx(conn):
                result = domain.receive_pr(
                    conn, match.group(1), qty, actor_id=user["id"], now=db.clock(conn)
                )
            self._send_json(200, result)
            return
        match = re.fullmatch(r"/api/notifications/(\d+)/read", path)
        if match:
            with db.write_tx(conn):
                item = domain.mark_notification_read(
                    conn, int(match.group(1)), user, now=db.clock(conn)
                )
            self._send_json(200, {"notification": item})
            return
        if path == "/api/notifications/read-all":
            with db.write_tx(conn):
                count = domain.mark_all_notifications_read(
                    conn, user, now=db.clock(conn)
                )
            self._send_json(200, {"marked": count})
            return
        raise domain.NotFound("Unknown endpoint")

    # ---- auth handlers ----------------------------------------------------

    def _post_login(self, conn: sqlite3.Connection) -> None:
        body = self._body()
        username = str(body.get("username", "")).strip().lower()
        pin = str(body.get("pin", "")).strip()
        row = conn.execute(
            "SELECT * FROM users WHERE lower(username) = ? AND active = 1", (username,)
        ).fetchone()
        if not row or not db.check_pin(pin, row["pin_salt"], row["pin_hash"]):
            time.sleep(0.15)
            raise domain.Unauthorized("Invalid username or PIN")
        token = secrets.token_urlsafe(32)
        now = db.iso(db.real_now())
        conn.execute(
            "INSERT INTO sessions(token, user_id, created_at, last_seen_at) VALUES (?, ?, ?, ?)",
            (token, row["id"], now, now),
        )
        user = {
            "id": int(row["id"]), "username": row["username"],
            "display_name": row["display_name"], "role": row["role"],
        }
        self._send_json(
            200, {"user": user, "clock": db.iso(db.clock(conn))},
            headers=[("Set-Cookie", _cookie_header(token))],
        )

    def _post_logout(self, conn: sqlite3.Connection) -> None:
        raw = self.headers.get("Cookie")
        if raw:
            jar = SimpleCookie()
            try:
                jar.load(raw)
                morsel = jar.get(SESSION_COOKIE)
                if morsel:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (morsel.value,))
            except Exception:
                pass
        self._send_json(
            200, {"ok": True}, headers=[("Set-Cookie", _cookie_header("", 0))]
        )


# --------------------------------------------------------------------------- server


def make_server(host: str, port: int, db_path: str | Path, quiet: bool = False) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.db_path = str(db_path)  # type: ignore[attr-defined]
    httpd.quiet = quiet  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    httpd.allow_reuse_address = True
    return httpd


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unit-2 Maintenance Desk prototype")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", default=str(BASE_DIR / "maintenance.db"))
    parser.add_argument("--reset", action="store_true", help="delete the database and reseed")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if args.reset:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
        print(f"Reset: removed {db_path}")

    conn = db.connect(db_path)
    try:
        db.init_db(conn)
        report = db.integrity_report(conn)
    finally:
        conn.close()
    if not report["ok"]:
        print("WARNING: integrity views are not empty:", file=sys.stderr)
        for key, value in report.items():
            if isinstance(value, list) and value:
                print(f"  {key}: {value}", file=sys.stderr)

    try:
        httpd = make_server(args.host, args.port, db_path, quiet=args.quiet)
    except OSError as exc:
        print(f"Cannot bind {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    print("Unit-2 Maintenance Desk")
    print(f"  http://{args.host}:{args.port}")
    print(f"  database: {db_path}")
    print("  demo PINs: Priya 1111  |  Mohan 2222  |  Arun 3333")
    print("  Ctrl+C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
