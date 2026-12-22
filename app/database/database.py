"""SQLite storage for users, sessions and saved business reports.

Reports are upserted by a normalized business key, so searching the same
place again updates its existing report instead of creating a duplicate.
"""

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).resolve().parent / "business.db"


def normalize_business_key(text):
    """Normalize a business query so the same place maps to one saved report."""

    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def get_connection():
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    # WAL lets background jobs read while another job writes.
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def create_table():
    """Create all tables and migrate older databases in place."""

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
        connection.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL
            )
        """)
        existing = {
            row[1] for row in connection.execute("PRAGMA table_info(business_reports)").fetchall()
        }
        NEW_COLUMNS = {
            "intelligence_json": "TEXT",
            "status": "TEXT DEFAULT 'completed'",
            "duration_seconds": "REAL",
            "user_id": "INTEGER",
            "business_key": "TEXT",
            "updated_at": "TEXT",
            "search_count": "INTEGER DEFAULT 1",
        }
        for column, column_type in NEW_COLUMNS.items():
            if column not in existing:
                connection.execute(
                    f"ALTER TABLE business_reports ADD COLUMN {column} {column_type}"
                )
                logger.info("Migrated business_reports: added column %s", column)

        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_reports_user_business "
            "ON business_reports(user_id, business_key)"
        )
        _dedupe_saved_reports(connection)


def _dedupe_saved_reports(connection):
    """Fill missing business keys and collapse old duplicates (keep latest)."""

    rows = connection.execute(
        """
        SELECT id, user_id, business_name, user_prompt, business_key,
               created_at, updated_at, search_count
        FROM business_reports
        ORDER BY COALESCE(updated_at, created_at) ASC, id ASC
        """
    ).fetchall()

    latest_by_key = {}
    for row in rows:
        key = row["business_key"] or normalize_business_key(row["user_prompt"]) \
            or normalize_business_key(row["business_name"])
        updated_at = row["updated_at"] or row["created_at"]
        search_count = row["search_count"] or 1
        if key != row["business_key"] or updated_at != row["updated_at"] \
                or search_count != row["search_count"]:
            connection.execute(
                """
                UPDATE business_reports
                SET business_key = ?, updated_at = ?, search_count = ?
                WHERE id = ?
                """,
                (key, updated_at, search_count, row["id"]),
            )

        if not key:
            continue
        group_key = (row["user_id"], key)
        previous_id = latest_by_key.pop(group_key, None)
        if previous_id is not None:
            connection.execute("DELETE FROM business_reports WHERE id = ?", (previous_id,))
        latest_by_key[group_key] = row["id"]


def _find_saved_report(connection, business_key, user_id):
    """Return the id of a user's existing report for the same business key."""

    if not business_key:
        return None

    if user_id is None:
        row = connection.execute(
            """
            SELECT id FROM business_reports
            WHERE business_key = ? AND user_id IS NULL
            ORDER BY id DESC LIMIT 1
            """,
            (business_key,),
        ).fetchone()
    else:
        row = connection.execute(
            """
            SELECT id FROM business_reports
            WHERE business_key = ? AND user_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (business_key, user_id),
        ).fetchone()
    return row["id"] if row else None


def save_report(business_name, user_prompt, report, results=None, intelligence=None,
                status="completed", duration_seconds=None, user_id=None):
    """Create a report, or update the existing report for the same business."""

    now = datetime.now(timezone.utc).isoformat()
    business_key = normalize_business_key(user_prompt) or normalize_business_key(business_name)
    results_json = json.dumps(results or {}, ensure_ascii=False, default=str)
    intelligence_json = (
        json.dumps(intelligence, ensure_ascii=False, default=str) if intelligence else None
    )

    with get_connection() as connection:
        existing_id = _find_saved_report(connection, business_key, user_id)
        if existing_id:
            connection.execute(
                """
                UPDATE business_reports
                SET business_name = ?, user_prompt = ?, report = ?,
                    results_json = ?, intelligence_json = ?, status = ?,
                    duration_seconds = ?, updated_at = ?, business_key = ?,
                    search_count = COALESCE(search_count, 1) + 1
                WHERE id = ?
                """,
                (
                    business_name, user_prompt, report, results_json,
                    intelligence_json, status or "completed", duration_seconds,
                    now, business_key, existing_id,
                ),
            )
            return existing_id

        cursor = connection.execute(
            """
            INSERT INTO business_reports
            (business_name, user_prompt, report, results_json, intelligence_json,
             status, duration_seconds, created_at, updated_at, business_key,
             search_count, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                business_name, user_prompt, report, results_json, intelligence_json,
                status or "completed", duration_seconds, now, now, business_key, user_id,
            ),
        )
        return cursor.lastrowid


def get_report_meta(report_id, user_id=None):
    """Return small report metadata used by API/UI after saving."""

    query = """
        SELECT id, business_name, created_at, updated_at, search_count
        FROM business_reports WHERE id = ?
    """
    params = [report_id]
    if user_id is not None:
        query += " AND user_id = ?"
        params.append(user_id)
    with get_connection() as connection:
        row = connection.execute(query, params).fetchone()
    return dict(row) if row else None


def get_reports(limit=20, user_id=None):
    query = """
        SELECT id, business_name, user_prompt, status, duration_seconds,
               created_at, updated_at, search_count
        FROM business_reports
    """
    params = []
    if user_id is not None:
        query += " WHERE user_id = ?"
        params.append(user_id)
    query += " ORDER BY COALESCE(updated_at, created_at) DESC, id DESC LIMIT ?"
    params.append(limit)

    with get_connection() as connection:
        rows = connection.execute(query, params).fetchall()

    reports = []
    for row in rows:
        item = dict(row)
        item["status"] = item.get("status") or "completed"
        reports.append(item)
    return reports


def get_report(report_id, user_id=None):
    """Return one saved report with parsed results and intelligence (or None)."""

    query = "SELECT * FROM business_reports WHERE id = ?"
    params = [report_id]
    if user_id is not None:
        query += " AND user_id = ?"
        params.append(user_id)

    with get_connection() as connection:
        row = connection.execute(query, params).fetchone()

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


def count_reports(user_id=None):
    query = "SELECT COUNT(*) AS n FROM business_reports"
    params = []
    if user_id is not None:
        query += " WHERE user_id = ?"
        params.append(user_id)
    with get_connection() as connection:
        row = connection.execute(query, params).fetchone()
    return int(row["n"]) if row else 0


def delete_report(report_id, user_id=None):
    query = "DELETE FROM business_reports WHERE id = ?"
    params = [report_id]
    if user_id is not None:
        query += " AND user_id = ?"
        params.append(user_id)
    with get_connection() as connection:
        cursor = connection.execute(query, params)
        return cursor.rowcount > 0


def clear_reports(user_id=None):
    query = "DELETE FROM business_reports"
    params = []
    if user_id is not None:
        query += " WHERE user_id = ?"
        params.append(user_id)
    with get_connection() as connection:
        cursor = connection.execute(query, params)
        return cursor.rowcount
