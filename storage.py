"""SQLite-backed persistence for Genesis trade analytics.

Supports multiple users: each user has their own accounts and trades, so
anyone with a link to the app can sign up and get their own dashboard.

Re-importing the same CSV is idempotent: (user_id, account, ticket,
open_time) is UNIQUE and duplicates are silently skipped.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime

import numpy as np
import pandas as pd

DEFAULT_DB_PATH = os.environ.get(
    "GENESIS_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "genesis.db"),
)


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------
def _connect(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def _cursor(db_path: str = DEFAULT_DB_PATH):
    conn = _connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    """Create tables if they don't exist and, if needed, migrate the older
    single-user schema (pre-multiuser) into a default user."""
    with _cursor(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT    NOT NULL UNIQUE COLLATE NOCASE,
                display_name  TEXT    NOT NULL,
                password_hash TEXT    NOT NULL,
                password_salt TEXT    NOT NULL,
                created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS accounts (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                name       TEXT    NOT NULL,
                created_at TEXT    NOT NULL DEFAULT (datetime('now')),
                UNIQUE (user_id, name),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS trades (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL,
                account     TEXT    NOT NULL,
                ticket      TEXT    NOT NULL,
                symbol      TEXT,
                open_time   TEXT,
                close_time  TEXT,
                action_open TEXT,
                lots        REAL,
                entry_price REAL,
                exit_price  REAL,
                swap        REAL,
                profit      REAL,
                UNIQUE (user_id, account, ticket, open_time),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts(user_id);
            CREATE INDEX IF NOT EXISTS idx_trades_user_account ON trades(user_id, account);
            CREATE INDEX IF NOT EXISTS idx_trades_open_time ON trades(open_time);
            """
        )


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
def _hash_password(password: str, salt: str) -> str:
    # PBKDF2-HMAC-SHA256 with 200k iterations — good enough for a free tool.
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000
    ).hex()


def create_user(
    username: str,
    display_name: str,
    password: str,
    db_path: str = DEFAULT_DB_PATH,
) -> dict:
    username = (username or "").strip().lower()
    display_name = (display_name or "").strip()
    if not username or not display_name or not password:
        raise ValueError("Username, display name and password are required.")
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters.")
    salt = secrets.token_hex(16)
    pw_hash = _hash_password(password, salt)
    with _cursor(db_path) as conn:
        existing = conn.execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)
        ).fetchone()
        if existing:
            raise ValueError(f"User {username!r} already exists.")
        cur = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, password_salt) VALUES (?,?,?,?)",
            (username, display_name, pw_hash, salt),
        )
        return {
            "id": cur.lastrowid,
            "username": username,
            "display_name": display_name,
        }


def authenticate(
    username: str, password: str, db_path: str = DEFAULT_DB_PATH
) -> dict | None:
    username = (username or "").strip().lower()
    if not username or not password:
        return None
    with _cursor(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, display_name, password_hash, password_salt FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    if not row:
        return None
    expected = row["password_hash"]
    computed = _hash_password(password, row["password_salt"])
    if not hmac.compare_digest(expected, computed):
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
    }


def get_user(user_id: int, db_path: str = DEFAULT_DB_PATH) -> dict | None:
    with _cursor(db_path) as conn:
        row = conn.execute(
            "SELECT id, username, display_name FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def user_count(db_path: str = DEFAULT_DB_PATH) -> int:
    with _cursor(db_path) as conn:
        return conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]


# ---------------------------------------------------------------------------
# Account / trades helpers (all scoped to a single user_id)
# ---------------------------------------------------------------------------
def list_accounts(user_id: int, db_path: str = DEFAULT_DB_PATH) -> list[str]:
    with _cursor(db_path) as conn:
        rows = conn.execute(
            "SELECT name FROM accounts WHERE user_id = ? ORDER BY created_at ASC, name ASC",
            (user_id,),
        ).fetchall()
        return [r["name"] for r in rows]


def ensure_account(user_id: int, account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    if not account or not account.strip():
        raise ValueError("Account name cannot be empty")
    with _cursor(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO accounts(user_id, name) VALUES (?, ?)",
            (user_id, account.strip()),
        )


def _as_str(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and np.isnan(value):
        return None
    if pd.isna(value):
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return pd.Timestamp(value).isoformat()
    return str(value)


def _as_float(value) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except Exception:
        return None


def add_trades(
    user_id: int,
    account: str,
    grouped: pd.DataFrame,
    db_path: str = DEFAULT_DB_PATH,
) -> tuple[int, int]:
    """Insert trades for *account*. Returns (inserted, skipped_duplicates)."""
    if grouped is None or grouped.empty:
        ensure_account(user_id, account, db_path)
        return 0, 0

    ensure_account(user_id, account, db_path)
    account = account.strip()

    rows: list[tuple] = []
    for _, r in grouped.iterrows():
        rows.append(
            (
                user_id,
                account,
                _as_str(r.get("Ticket")) or "",
                _as_str(r.get("Symbol")),
                _as_str(r.get("OpenTime")),
                _as_str(r.get("CloseTime")),
                _as_str(r.get("ActionOpen")),
                _as_float(r.get("Lots")),
                _as_float(r.get("EntryPrice")),
                _as_float(r.get("ExitPrice")),
                _as_float(r.get("Swap")),
                _as_float(r.get("Profit")),
            )
        )

    with _cursor(db_path) as conn:
        before = conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE user_id = ? AND account = ?",
            (user_id, account),
        ).fetchone()["c"]
        conn.executemany(
            """
            INSERT OR IGNORE INTO trades
              (user_id, account, ticket, symbol, open_time, close_time, action_open,
               lots, entry_price, exit_price, swap, profit)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        after = conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE user_id = ? AND account = ?",
            (user_id, account),
        ).fetchone()["c"]
        inserted = after - before
    return inserted, len(rows) - inserted


def get_trades(
    user_id: int,
    account: str | None = None,
    db_path: str = DEFAULT_DB_PATH,
) -> pd.DataFrame:
    query = (
        "SELECT account, ticket, symbol, open_time, close_time, action_open, "
        "lots, entry_price, exit_price, swap, profit FROM trades WHERE user_id = ?"
    )
    params: tuple = (user_id,)
    if account is not None:
        query += " AND account = ?"
        params = (user_id, account)
    query += " ORDER BY open_time ASC"
    with _cursor(db_path) as conn:
        df = pd.read_sql_query(query, conn, params=params)

    if df.empty:
        return pd.DataFrame(
            columns=[
                "Account", "Ticket", "Symbol", "OpenTime", "CloseTime",
                "ActionOpen", "Lots", "EntryPrice", "ExitPrice", "Swap",
                "Profit", "Date", "Win", "Loss", "BreakEven", "CumProfit",
            ]
        )

    df = df.rename(
        columns={
            "account": "Account",
            "ticket": "Ticket",
            "symbol": "Symbol",
            "open_time": "OpenTime",
            "close_time": "CloseTime",
            "action_open": "ActionOpen",
            "lots": "Lots",
            "entry_price": "EntryPrice",
            "exit_price": "ExitPrice",
            "swap": "Swap",
            "profit": "Profit",
        }
    )
    df["OpenTime"] = pd.to_datetime(df["OpenTime"], errors="coerce")
    df["CloseTime"] = pd.to_datetime(df["CloseTime"], errors="coerce")
    df["Profit"] = pd.to_numeric(df["Profit"], errors="coerce").fillna(0.0)
    df["Date"] = df["OpenTime"].dt.normalize()
    df["Win"] = df["Profit"] > 0
    df["Loss"] = df["Profit"] < 0
    df["BreakEven"] = df["Profit"] == 0
    df = df.sort_values("OpenTime").reset_index(drop=True)
    df["CumProfit"] = df["Profit"].cumsum()
    return df


def delete_account(user_id: int, account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    with _cursor(db_path) as conn:
        conn.execute(
            "DELETE FROM trades WHERE user_id = ? AND account = ?",
            (user_id, account),
        )
        conn.execute(
            "DELETE FROM accounts WHERE user_id = ? AND name = ?",
            (user_id, account),
        )


def clear_account(user_id: int, account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    with _cursor(db_path) as conn:
        conn.execute(
            "DELETE FROM trades WHERE user_id = ? AND account = ?",
            (user_id, account),
        )


def rename_account(
    user_id: int, old: str, new: str, db_path: str = DEFAULT_DB_PATH
) -> None:
    new = new.strip()
    if not new:
        raise ValueError("New account name cannot be empty")
    if old == new:
        return
    with _cursor(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM accounts WHERE user_id = ? AND name = ?",
            (user_id, new),
        ).fetchone()
        if exists:
            raise ValueError(f"Account {new!r} already exists")
        conn.execute(
            "UPDATE accounts SET name = ? WHERE user_id = ? AND name = ?",
            (new, user_id, old),
        )
        conn.execute(
            "UPDATE trades SET account = ? WHERE user_id = ? AND account = ?",
            (new, user_id, old),
        )


def export_all_csv(user_id: int, db_path: str = DEFAULT_DB_PATH) -> bytes:
    df = get_trades(user_id, None, db_path)
    return df.to_csv(index=False).encode("utf-8")


def account_summary(user_id: int, db_path: str = DEFAULT_DB_PATH) -> list[dict]:
    with _cursor(db_path) as conn:
        rows = conn.execute(
            """
            SELECT a.name AS name,
                   a.created_at AS created_at,
                   COUNT(t.id) AS trade_count,
                   COALESCE(SUM(t.profit), 0) AS net_profit,
                   MAX(t.open_time) AS last_trade_at
            FROM accounts a
            LEFT JOIN trades t
              ON t.account = a.name AND t.user_id = a.user_id
            WHERE a.user_id = ?
            GROUP BY a.name
            ORDER BY a.created_at ASC, a.name ASC
            """,
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]
