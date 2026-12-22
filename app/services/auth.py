"""Secure login: PBKDF2-salted passwords + DB-backed session cookies."""

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from app.database.database import get_connection

SESSION_COOKIE = "session_token"
SESSION_DAYS = 7
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _now():
    return datetime.now(timezone.utc).isoformat()


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000)
    return f"{salt}${digest.hex()}"


def verify_password(password, stored):
    try:
        salt, expected = stored.split("$", 1)
    except (ValueError, AttributeError):
        return False
    actual = hash_password(password, salt).split("$", 1)[1]
    return hmac.compare_digest(actual, expected)


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_user(name, email, password):
    name = " ".join((name or "").split())[:80]
    email = (email or "").strip().lower()[:200]
    if len(name) < 2:
        raise ValueError("Name must be at least 2 characters")
    if not EMAIL_RE.match(email):
        raise ValueError("Enter a valid email address")
    if len(password or "") < 6:
        raise ValueError("Password must be at least 6 characters")

    with get_connection() as connection:
        exists = connection.execute(
            "SELECT 1 FROM users WHERE email = ?", (email,)
        ).fetchone()
        if exists:
            raise ValueError("An account with this email already exists")

        cursor = connection.execute(
            "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (name, email, hash_password(password), _now()),
        )
        user_id = cursor.lastrowid

        # First account claims reports saved before login existed.
        total_users = connection.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        if total_users == 1:
            connection.execute(
                "UPDATE business_reports SET user_id = ? WHERE user_id IS NULL",
                (user_id,),
            )
    return {"id": user_id, "name": name, "email": email}


def authenticate(email, password):
    email = (email or "").strip().lower()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT id, name, email, password_hash FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    if not row or not verify_password(password or "", row["password_hash"]):
        return None
    return {"id": row["id"], "name": row["name"], "email": row["email"]}


def create_session(user_id):
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat()
    with get_connection() as connection:
        connection.execute("DELETE FROM sessions WHERE expires_at < ?", (_now(),))
        connection.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), user_id, expires),
        )
    return token


def delete_session(token):
    if not token:
        return
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),)
        )


def get_session_user(token):
    if not token:
        return None
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT u.id, u.name, u.email
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (_token_hash(token), _now()),
        ).fetchone()
    return dict(row) if row else None


def request_token(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        header = request.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
    return token


def current_user(request: Request):
    """FastAPI dependency: returns the logged-in user or raises 401."""

    user = get_session_user(request_token(request))
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in to continue")
    return user
