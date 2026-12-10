#!/usr/bin/env python3
"""Serve the four project showcase operations against a running Oracle database."""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from threading import Lock
import time
import webbrowser

from oracle import LauncherError, OracleLauncher, Settings
from start_project import add_engine_paths, local_configuration, prepare_schema, select_backend, start_runtime

ROOT = Path(__file__).resolve().parents[1]
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/styles.css": ("styles.css", "text/css; charset=utf-8")}
PRESENTATION_SQL = ROOT / "db" / "05_demo.sql"
SQL_SETUP = """SET ECHO OFF VERIFY OFF FEEDBACK OFF HEADING OFF PAGESIZE 0
SET LINESIZE 32767 TRIMSPOOL ON TRIMOUT ON TAB OFF
ALTER SESSION SET NLS_DATE_FORMAT='YYYY-MM-DD';
"""
ORACLE_TIME = "TO_CHAR(SYSTIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.FF3\"Z\"')"
TIMESTAMP_SQL = f"SELECT 'OSB_META='||JSON_OBJECT('database_time' VALUE {ORACLE_TIME}) FROM dual;"
STATUS_SQL = f"""SELECT 'OSB_META='||JSON_OBJECT(
    'schema' VALUE SYS_CONTEXT('USERENV', 'SESSION_USER'),
    'pdb' VALUE SYS_CONTEXT('USERENV', 'CON_NAME'),
    'version' VALUE (SELECT MAX(product||' '||version_full)
                     FROM product_component_version WHERE product LIKE 'Oracle%'),
    'database_time' VALUE {ORACLE_TIME},
    'tables' VALUE (SELECT COUNT(*) FROM user_tables),
    'foreign_keys' VALUE (SELECT COUNT(*) FROM user_constraints
                          WHERE constraint_type='R' AND status='ENABLED'),
    'open_loans' VALUE (SELECT COUNT(*) FROM loan WHERE returned_on IS NULL),
    'invalid_objects' VALUE (SELECT COUNT(*) FROM user_objects WHERE status='INVALID')
) FROM dual;"""
QUERIES = {
    "Q1": ("Outstanding loans", (("loan_id", "Loan"), ("matric_no", "Member ID"),
                                 ("title_name", "Book title"), ("barcode", "Barcode"),
                                 ("due_on", "Due date"), ("days_overdue", "Days overdue"))),
    "Q2": ("Borrowing by title", (("title_id", "Title ID"), ("title_name", "Book title"),
                                  ("total_loans", "Total loans"), ("active_loans", "Open loans"))),
    "Q3": ("Unmet reservations", (("title_id", "Title ID"), ("title_name", "Book title"),
                                   ("waiting_members", "Waiting members"))),
    "Q4": ("Return and roll back", (("stage", "Transaction stage"), ("loan_id", "Loan"),
                                    ("copy_id", "Copy"), ("returned_on", "Returned on"),
                                    ("can_lend", "Lendable"), ("open_loans", "Open loans"))),
}
RESULT_ORDER = {"Q1": "due_on, loan_id", "Q2": "total_loans DESC, title_id",
                "Q3": "waiting_members DESC, title_id"}


def json_rows(output: str, marker: str) -> list[dict]:
    rows = []
    for line in output.splitlines():
        if line.lstrip().startswith(marker):
            try:
                row = json.loads(line.lstrip().removeprefix(marker))
            except ValueError:
                raise LauncherError("Oracle returned an unreadable result.") from None
            if not isinstance(row, dict):
                raise LauncherError("Oracle returned a result with an unexpected format.")
            rows.append(row)
    return rows


def canonical_sql(source: str) -> tuple[dict[str, str], str, str]:
    """Use the SQL shown in the existing assessed console demo."""
    statements = {}
    for question in RESULT_ORDER:
        pattern = rf"^PROMPT \[{question}\][^\n]*\n(SELECT .*?);$"
        match = re.search(pattern, source, re.MULTILINE | re.DOTALL)
        if match is None:
            raise LauncherError(f"Cannot find the {question} SELECT in db/05_demo.sql.")
        statements[question] = match.group(1)
    action = re.search(r"^PROMPT \[Q4\][^\n]*\n(BEGIN circulation_api\.return_loan\(1, DATE '(\d{4}-\d{2}-\d{2})'\); END;\n/)$",
                       source, re.MULTILINE)
    if action is None:
        raise LauncherError("Cannot find the Q4 return demonstration in db/05_demo.sql.")
    return statements, action.group(1), action.group(2)


def select_result(statement: str, fields: tuple[tuple[str, str], ...], order: str) -> str:
    expressions = {"due_on": "TO_CHAR(due_on, 'YYYY-MM-DD')"}
    values = ", ".join(f"'{key}' VALUE {expressions.get(key, key)}" for key, _ in fields)
    return f"SELECT 'OSB_ROW='||JSON_OBJECT({values})\nFROM (\n{statement}\n)\nORDER BY {order};"


def snapshot(stage: str) -> str:
    return f"""SELECT 'OSB_ROW='||JSON_OBJECT(
    'stage' VALUE '{stage}', 'loan_id' VALUE l.loan_id, 'copy_id' VALUE l.copy_id,
    'returned_on' VALUE TO_CHAR(l.returned_on, 'YYYY-MM-DD'), 'can_lend' VALUE c.can_lend,
    'open_loans' VALUE (SELECT COUNT(*) FROM loan WHERE returned_on IS NULL)
) FROM loan l JOIN v_copy_availability c ON c.copy_id=l.copy_id
WHERE l.loan_id=1;"""


class Showcase:
    def __init__(self, launcher: OracleLauncher):
        self.launcher = launcher
        self.statements, self.return_call, self.demo_date = canonical_sql(
            PRESENTATION_SQL.read_text(encoding="utf-8-sig"))
        self.return_sql = "\n".join(("SAVEPOINT demo_return;", snapshot("Before return"),
                                     self.return_call, snapshot("After return"),
                                     "ROLLBACK TO demo_return;", snapshot("After rollback")))
        self.operation = Lock()

    def execute(self, sql: str) -> tuple[dict, list[dict]]:
        with self.operation:
            output = self.launcher.app_sql(SQL_SETUP + sql, show=False, timeout=25)
        meta = json_rows(output, "OSB_META=")
        if len(meta) != 1 or not meta[0].get("database_time"):
            raise LauncherError("Oracle did not return the session result.")
        return meta[0], json_rows(output, "OSB_ROW=")

    def status(self) -> dict:
        status, _ = self.execute(STATUS_SQL)
        if (status.get("schema") != self.launcher.schema or status.get("pdb") != "FREEPDB1"
                or not status.get("version") or status.get("tables") != 11
                or status.get("foreign_keys") != 12 or status.get("invalid_objects") != 0):
            raise LauncherError("The connected Oracle schema does not match the Open Shelf Books project.")
        return status

    def run(self, question: str) -> dict:
        title, fields = QUERIES[question]
        started = time.monotonic()
        extras = {}
        if question == "Q4":
            sql = self.return_call
            meta, rows = self.execute(self.return_sql + "\n" + TIMESTAMP_SQL)
            self.verify_return(rows)
            extras = {"rolled_back": True, "return_date": self.demo_date}
        else:
            statement = self.statements[question]
            sql = statement + ";"
            meta, rows = self.execute(TIMESTAMP_SQL + "\n" + select_result(statement, fields, RESULT_ORDER[question]))
            if question == "Q1":
                extras = {"evaluation_date": self.demo_date}
        return {"query": question, "title": title,
                "columns": [{"key": key, "label": label} for key, label in fields],
                "rows": rows, "sql": sql, "database_time": meta["database_time"],
                "elapsed_ms": round((time.monotonic() - started) * 1000), "meta": extras}

    def verify_return(self, rows: list[dict]) -> None:
        if len(rows) != 3:
            raise LauncherError("Oracle did not return all three return and rollback states.")
        before, updated, restored = rows
        if (before.get("stage") != "Before return" or updated.get("stage") != "After return"
                or restored.get("stage") != "After rollback"
                or before.get("loan_id") != 1 or before.get("copy_id") != 1
                or updated.get("loan_id") != 1 or updated.get("copy_id") != 1
                or before.get("returned_on") is not None or before.get("can_lend") != "NO"
                or updated.get("returned_on") != self.demo_date or updated.get("can_lend") != "YES"
                or not isinstance(before.get("open_loans"), int)
                or updated.get("open_loans") != before["open_loans"] - 1
                or {**restored, "stage": before["stage"]} != before):
            raise LauncherError("Observed return and rollback states differ from the demo contract.")


class DemoServer(ThreadingHTTPServer):
    def __init__(self, port: int, showcase: Showcase):
        self.showcase = showcase
        super().__init__(("127.0.0.1", port), DemoHandler)


class DemoHandler(BaseHTTPRequestHandler):
    server: DemoServer
    server_version = "OpenShelfBooks"
    sys_version = ""

    def setup(self) -> None:
        self.request.settimeout(8)
        super().setup()

    def log_message(self, format, *args) -> None:
        pass

    def send_body(self, code: int, content: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, code: int, value: dict) -> None:
        self.send_body(code, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def valid_host(self) -> bool:
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host in allowed and (origin is None or origin == f"http://{host}"):
            return True
        self.send_json(403, {"error": "Open this demo at its local URL."})
        return False

    def do_GET(self) -> None:
        if not self.valid_host():
            return
        if self.path == "/api/status":
            try:
                self.send_json(200, self.server.showcase.status())
            except LauncherError as error:
                self.send_json(503, {"error": str(error)})
        elif self.path in ASSETS:
            name, content_type = ASSETS[self.path]
            self.send_body(200, (ROOT / "demo" / "live" / name).read_bytes(), content_type)
        else:
            self.send_json(404, {"error": "This route was not found."})

    def do_POST(self) -> None:
        if not self.valid_host():
            return
        match = re.fullmatch(r"/api/demo/(Q[1-4])", self.path)
        if match is None:
            self.send_json(404, {"error": "Choose one of the four demo operations."})
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "This route expects an empty JSON object."})
            return
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,3}", length) or not 2 <= int(length) <= 64:
            self.send_json(400, {"error": "This route expects an empty JSON object."})
            return
        try:
            request = json.loads(self.rfile.read(int(length)))
        except (ValueError, TimeoutError):
            request = None
        if request != {}:
            self.send_json(400, {"error": "This demo runs the supplied Oracle statements without parameters."})
            return
        try:
            self.send_json(200, self.server.showcase.run(match.group(1)))
        except LauncherError as error:
            self.send_json(503, {"error": str(error)})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["auto", "docker", "podman", "lima", "external"], default="auto")
    parser.add_argument("--port", type=int, default=8765, help="Local browser port (default: 8765).")
    parser.add_argument("--open", action="store_true", help="Open the browser after the Oracle check passes.")
    parser.add_argument("--prepare", action="store_true", help="Start Oracle and prepare the dedicated synthetic schema first.")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be 1024–65535")
    try:
        environment = dict(os.environ)
        schema = environment.get("OPEN_SHELF_SCHEMA", "OPEN_SHELF_BOOKS_DEMO")
        if not re.fullmatch(r"OPEN_SHELF_BOOKS_(?:DEMO|LIVE[A-Z0-9_]{0,7})", schema):
            raise LauncherError("Use the dedicated synthetic OPEN_SHELF_BOOKS_DEMO schema, or an OPEN_SHELF_BOOKS_LIVE* schema.")
        environment["OPEN_SHELF_SCHEMA"] = schema
        add_engine_paths(environment)
        backend, local_root = select_backend(ROOT, args.backend, local_configuration(ROOT), environment)
        launcher = OracleLauncher(Settings.load(ROOT), environment)
        if args.prepare:
            start_runtime(launcher, backend, local_root, open_desktop=True)
            prepare_schema(launcher)
        else:
            launcher.ask_password()
        showcase = Showcase(launcher)
        status = showcase.status()
        with DemoServer(args.port, showcase) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Oracle: {status['version']} · {status['schema']} @ {status['pdb']} ({backend})", flush=True)
            print(f"OPEN_SHELF_LIVE_DEMO={url}", flush=True)
            if args.open:
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (LauncherError, OSError) as error:
        print(f"Demo could not start: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
