"""SQLite storage: users, per-request usage, and per-user memory facts.

The standard library's sqlite3 is enough here, and it means a fresh machine
needs nothing installed. API keys are stored only as SHA-256 hashes.
"""
import hashlib
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    key_hash TEXT UNIQUE NOT NULL,
    key_hint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    disabled INTEGER NOT NULL DEFAULT 0,
    requests_per_day INTEGER,
    tokens_per_day INTEGER
);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    ts TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    backend TEXT
);
CREATE INDEX IF NOT EXISTS usage_user_ts ON usage(user_id, ts);
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS memory_user ON memory(user_id);
"""


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def hash_key(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key():
    return "sk-" + secrets.token_urlsafe(32)


class Store:
    def __init__(self, path):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    # --- users -----------------------------------------------------------
    def create_user(self, name, requests_per_day=None, tokens_per_day=None):
        key = new_key()
        with self._lock:
            self._conn.execute(
                "INSERT INTO users (name, key_hash, key_hint, created_at, requests_per_day, tokens_per_day)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (name, hash_key(key), key[-6:], now_iso(), requests_per_day, tokens_per_day),
            )
            self._conn.commit()
        return key

    def user_by_key(self, key):
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE key_hash = ?", (hash_key(key),)).fetchone()
        return dict(row) if row else None

    def user_by_name(self, name):
        with self._lock:
            row = self._conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None

    def list_users(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, key_hint, created_at, disabled, requests_per_day, tokens_per_day FROM users ORDER BY name"
            ).fetchall()
        return [dict(r) for r in rows]

    def set_disabled(self, name, disabled):
        with self._lock:
            cur = self._conn.execute("UPDATE users SET disabled = ? WHERE name = ?", (1 if disabled else 0, name))
            self._conn.commit()
        return cur.rowcount > 0

    def rotate_key(self, name):
        key = new_key()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE users SET key_hash = ?, key_hint = ? WHERE name = ?", (hash_key(key), key[-6:], name)
            )
            self._conn.commit()
        return key if cur.rowcount else None

    # --- usage -----------------------------------------------------------
    def record_usage(self, user_id, model, prompt_tokens, completion_tokens, status, backend=None):
        with self._lock:
            self._conn.execute(
                "INSERT INTO usage (user_id, ts, model, prompt_tokens, completion_tokens, status, backend)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, now_iso(), model, int(prompt_tokens), int(completion_tokens), status, backend),
            )
            self._conn.commit()

    def usage_today(self, user_id, day_start_iso):
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS requests, COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens"
                " FROM usage WHERE user_id = ? AND ts >= ?",
                (user_id, day_start_iso),
            ).fetchone()
        return {"requests": row["requests"], "tokens": row["tokens"]}

    def usage_summary(self, day_start_iso):
        with self._lock:
            rows = self._conn.execute(
                "SELECT u.name, COUNT(x.id) AS requests,"
                " COALESCE(SUM(x.prompt_tokens + x.completion_tokens), 0) AS tokens"
                " FROM users u LEFT JOIN usage x ON x.user_id = u.id AND x.ts >= ?"
                " GROUP BY u.id ORDER BY u.name",
                (day_start_iso,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- memory ----------------------------------------------------------
    def add_memory(self, user_id, text):
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memory (user_id, text, created_at) VALUES (?, ?, ?)", (user_id, text, now_iso())
            )
            self._conn.commit()
            return cur.lastrowid

    def list_memory(self, user_id):
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, created_at FROM memory WHERE user_id = ? ORDER BY id", (user_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_memory(self, user_id, memory_id):
        with self._lock:
            cur = self._conn.execute("DELETE FROM memory WHERE user_id = ? AND id = ?", (user_id, memory_id))
            self._conn.commit()
        return cur.rowcount > 0

    def clear_memory(self, user_id):
        with self._lock:
            cur = self._conn.execute("DELETE FROM memory WHERE user_id = ?", (user_id,))
            self._conn.commit()
        return cur.rowcount
