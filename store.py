"""Storage for generated accounts: SQLite locally, Postgres when DATABASE_URL is set."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any


class SQLiteStore:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                password TEXT NOT NULL,
                mail_token TEXT NOT NULL,
                invite_url TEXT NOT NULL,
                status TEXT NOT NULL,
                share_id TEXT,
                error TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_accounts_status_completed
                ON accounts(status, completed_at);
            """
        )
        self.conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self.conn.commit()

    def add_account(
        self,
        email: str,
        password: str,
        mail_token: str,
        invite_url: str,
        status: str,
        share_id: str = "",
        error: str = "",
    ) -> int:
        cursor = self.conn.execute(
            "INSERT INTO accounts(email, password, mail_token, invite_url, status, "
            "share_id, error, completed_at) VALUES(?, ?, ?, ?, ?, ?, ?, datetime('now'))",
            (email, password, mail_token, invite_url, status, share_id, error[:500]),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM accounts ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM accounts GROUP BY status"
        ).fetchall()
        return {row["status"]: int(row["n"]) for row in rows}

    def successful_count(self) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM accounts WHERE status = 'imported'"
        ).fetchone()
        return int(row["n"]) if row else 0


class PostgresStore:
    def __init__(self, dsn: str):
        from psycopg_pool import ConnectionPool  # type: ignore
        from psycopg.rows import dict_row  # type: ignore

        # Render free Postgres closes idle connections. The pool checks and
        # reopens them before every checkout instead of failing the request.
        self.pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=4,
            kwargs={"autocommit": True, "row_factory": dict_row},
            check=ConnectionPool.check_connection,
            open=True,
        )
        self._init()

    def _init(self) -> None:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS accounts (
                    id SERIAL PRIMARY KEY,
                    email TEXT NOT NULL,
                    password TEXT NOT NULL,
                    mail_token TEXT NOT NULL,
                    invite_url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    share_id TEXT,
                    error TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

    def get_setting(self, key: str, default: str = "") -> str:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT value FROM settings WHERE key = %s", (key,))
            row = cur.fetchone()
        return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO settings(key, value) VALUES(%s, %s) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def add_account(
        self,
        email: str,
        password: str,
        mail_token: str,
        invite_url: str,
        status: str,
        share_id: str = "",
        error: str = "",
    ) -> int:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO accounts(email, password, mail_token, invite_url, status, "
                "share_id, error, completed_at) VALUES(%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP) "
                "RETURNING id",
                (email, password, mail_token, invite_url, status, share_id, error[:500]),
            )
            return int(cur.fetchone()["id"])

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM accounts ORDER BY id DESC LIMIT %s", (limit,)
            )
            return [dict(row) for row in cur.fetchall()]

    def counts(self) -> dict[str, int]:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, COUNT(*) AS n FROM accounts GROUP BY status"
            )
            return {row["status"]: int(row["n"]) for row in cur.fetchall()}

    def successful_count(self) -> int:
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM accounts WHERE status = 'imported'"
            )
            row = cur.fetchone()
        return int(row["n"]) if row else 0


class Store:
    def __new__(cls, path: Path) -> SQLiteStore | PostgresStore:
        dsn = os.environ.get("DATABASE_URL", "").strip()
        if dsn:
            return PostgresStore(dsn)
        return SQLiteStore(path)
