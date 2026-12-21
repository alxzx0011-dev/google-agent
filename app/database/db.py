import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

# ── Backend selection ─────────────────────────────────────────────────
# Set USE_SUPABASE=1 in your .env to switch to PostgreSQL/Supabase.
# Otherwise the project falls back to SQLite (default, safe for local dev).
USE_SUPABASE = os.getenv("USE_SUPABASE", "").lower() in ("1", "true", "yes")

if USE_SUPABASE:
    # PostgreSQL via psycopg2 (Supabase, ElephantSQL, Render, etc.)
    import psycopg2

    DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL environment variable not set when USE_SUPABASE=1")

    _pg_conn = None

    def get_connection():
        global _pg_conn
        if _pg_conn is None or _pg_conn.closed:
            _pg_conn = psycopg2.connect(DATABASE_URL)
            _pg_conn.autocommit = True
        return _pg_conn

    # psycopg2 uses %s placeholders, not SQLite's ?.  Helper to adapt.
    _q = lambda q: q.replace("?", "%s")
else:
    # ── SQLite (default, for local development) ──────────────────────
    DB_PATH = Path(__file__).resolve().parent / "business.db"

    def get_connection():
        import sqlite3
        connection = sqlite3.connect(DB_PATH, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    # Convert %s (PostgreSQL) to ? (SQLite) when running with SQLite backend.
_q = lambda q: q.replace("%s", "?") if not USE_SUPABASE else q


# ── Column migration definitions (SQLite dialect) ───────────────────────
# When using PostgreSQL, these columns should already exist in your table;
# the CREATE TABLE / ALTER logic is skipped for the PG path.
NEW_COLUMNS = {
    "intelligence_json": "TEXT",
    "status": "TEXT DEFAULT 'completed'",
    "duration_seconds": "REAL",
}


def create_table():
    """Create the reports table and migrate older SQLite databases in place.

    For PostgreSQL/Supabase callers should ensure the table exists
    (e.g. via Supabase dashboard SQL editor).
    """

    if USE_SUPABASE:
        logger.info("USE_SUPABASE=1: skipping SQLite table creation; "
                     "ensure business_reports table exists in your Supabase project.")
        return

    with get_connection() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS business_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                business_name TEXT NOT NULL,
                user_prompt TEXT NOT NULL,
                report TEXT NOT NULL,
                results_json TEXT,
                created_at TEXT NOT NULL
            )
        """)
        existing = {
            row[1] for row in connection.execute("PRAGMA table_info(business_reports)").fetchall()
        }
        for column, column_type in NEW_COLUMNS.items():
            if column not in existing:
                connection.execute(
                    f"ALTER TABLE business_reports ADD COLUMN {column} {column_type}"
                )
                logger.info("Migrated business_reports: added column %s", column)


def _execute(connection, sql, params=None):
    """Run a SQL statement with placeholders safely adapted to the backend."""
    adapted = _q(sql)
    params = (params or ())
    # psycopg2 and sqlite3 both accept a 2-tuple/list of params.
    connection.execute(adapted, params)


def _fetchone(connection, sql, params=None):
    adapted = _q(sql)
    params = params or ()
    return connection.execute(adapted, params).fetchone()


def _fetchall(connection, sql, params=None):
    adapted = _q(sql)
    params = params or ()
    return connection.execute(adapted, params).fetchall()


def save_report(business_name, user_prompt, report, results=None, intelligence=None,
                status="completed", duration_seconds=None):
    created_at = datetime.now(timezone.utc).isoformat()

    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO business_reports
            (business_name, user_prompt, report, results_json, intelligence_json,
             status, duration_seconds, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                business_name,
                user_prompt,
                report,
                json.dumps(results or {}, ensure_ascii=False, default=str),
                json.dumps(intelligence or {}, ensure_ascii=False, default=str) if intelligence else None,
                status or "completed",
                duration_seconds,
                created_at,
            ),
        )
        return cursor.lastrowid if not USE_SUPABASE else cursor.fetchone()[0]


def get_reports(limit=20):
    with get_connection() as connection:
        rows = _fetchall(connection, """
            SELECT id, business_name, user_prompt, status, duration_seconds, created_at
            FROM business_reports
            ORDER BY id DESC LIMIT %s
            """, (limit,))
    if USE_SUPABASE:
        rows = rows or []
    reports = []
    for row in rows:
        item = dict(row)
        item["status"] = item.get("status") or "completed"
        reports.append(item)
    return reports


def get_report(report_id):
    """Return one saved report with parsed results and intelligence (or None)."""

    with get_connection() as connection:
        row = _fetchone(connection, "SELECT * FROM business_reports WHERE id = %s", (report_id,))

    if not row:
        return None

    data = dict(row)
    raw_results = data.pop("results_json", None)
    raw_intelligence = data.pop("intelligence_json", None)

    try:
        data["results"] = json.loads(raw_results) if raw_results else {}
    except (TypeError, json.JSONDecodeError):
        data["results"] = {}

    try:
        data["intelligence"] = json.loads(raw_intelligence) if raw_intelligence else {}
    except (TypeError, json.JSONDecodeError):
        data["intelligence"] = {}

    data["status"] = data.get("status") or "completed"
    return data


def count_reports():
    with get_connection() as connection:
        row = _fetchone(connection, "SELECT COUNT(*) AS n FROM business_reports")
    return int(row["n"]) if row else 0


def delete_report(report_id):
    with get_connection() as connection:
        cursor = connection.execute(_q("DELETE FROM business_reports WHERE id = %s"), (report_id,))
        return cursor.rowcount > 0


def clear_reports():
    with get_connection() as connection:
        cursor = connection.execute(_q("DELETE FROM business_reports"))
        return cursor.rowcount
