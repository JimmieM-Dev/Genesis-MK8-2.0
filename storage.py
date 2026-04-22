"""SQLite-backed persistence for Genesis trade analytics.

All trade imports are saved to a local SQLite database so the user does
not have to re-upload their data every time the app restarts. The same
file can be re-imported many times safely: the (account, ticket, open_time)
tuple is UNIQUE, so duplicates are silently ignored.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Iterable

import numpy as np
import pandas as pd

DEFAULT_DB_PATH = os.environ.get(
    "GENESIS_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "genesis.db"),
)

# Columns we persist per trade. These mirror the output of process_mt5_df(...)
# in app.py so we can round-trip without loss.
TRADE_COLUMNS = [
    "account",
    "ticket",
    "symbol",
    "open_time",
    "close_time",
    "action_open",
    "lots",
    "entry_price",
    "exit_price",
    "swap",
    "profit",
]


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
    with _cursor(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                name TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS trades (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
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
                UNIQUE (account, ticket, open_time),
                FOREIGN KEY (account) REFERENCES accounts(name) ON DELETE CASCADE ON UPDATE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_trades_account ON trades(account);
            CREATE INDEX IF NOT EXISTS idx_trades_open_time ON trades(open_time);
            """
        )


def list_accounts(db_path: str = DEFAULT_DB_PATH) -> list[str]:
    with _cursor(db_path) as conn:
        rows = conn.execute(
            "SELECT name FROM accounts ORDER BY created_at ASC, name ASC"
        ).fetchall()
        return [r["name"] for r in rows]


def ensure_account(account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    if not account or not account.strip():
        raise ValueError("Account name cannot be empty")
    with _cursor(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO accounts(name) VALUES (?)", (account.strip(),)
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
    account: str,
    grouped: pd.DataFrame,
    db_path: str = DEFAULT_DB_PATH,
) -> tuple[int, int]:
    """Insert trades for *account*. Returns (inserted, skipped_duplicates).

    ``grouped`` is expected to look like the output of ``process_mt5_df`` —
    Ticket, Symbol, OpenTime, CloseTime, ActionOpen, Lots, EntryPrice,
    ExitPrice, Swap, Profit.
    """
    if grouped is None or grouped.empty:
        ensure_account(account, db_path)
        return 0, 0

    ensure_account(account, db_path)
    account = account.strip()

    rows: list[tuple] = []
    for _, r in grouped.iterrows():
        rows.append(
            (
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

    inserted = 0
    with _cursor(db_path) as conn:
        before = conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE account = ?", (account,)
        ).fetchone()["c"]
        conn.executemany(
            """
            INSERT OR IGNORE INTO trades
              (account, ticket, symbol, open_time, close_time, action_open,
               lots, entry_price, exit_price, swap, profit)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        after = conn.execute(
            "SELECT COUNT(*) AS c FROM trades WHERE account = ?", (account,)
        ).fetchone()["c"]
        inserted = after - before
    return inserted, len(rows) - inserted


def get_trades(
    account: str | None = None, db_path: str = DEFAULT_DB_PATH
) -> pd.DataFrame:
    """Return a DataFrame of trades. Columns match ``process_mt5_df`` output."""
    query = (
        "SELECT account, ticket, symbol, open_time, close_time, action_open, "
        "lots, entry_price, exit_price, swap, profit FROM trades"
    )
    params: tuple = ()
    if account is not None:
        query += " WHERE account = ?"
        params = (account,)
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


def delete_account(account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    with _cursor(db_path) as conn:
        # ON DELETE CASCADE drops trades automatically
        conn.execute("DELETE FROM accounts WHERE name = ?", (account,))


def clear_account(account: str, db_path: str = DEFAULT_DB_PATH) -> None:
    with _cursor(db_path) as conn:
        conn.execute("DELETE FROM trades WHERE account = ?", (account,))


def rename_account(old: str, new: str, db_path: str = DEFAULT_DB_PATH) -> None:
    new = new.strip()
    if not new:
        raise ValueError("New account name cannot be empty")
    if old == new:
        return
    with _cursor(db_path) as conn:
        exists = conn.execute(
            "SELECT 1 FROM accounts WHERE name = ?", (new,)
        ).fetchone()
        if exists:
            raise ValueError(f"Account {new!r} already exists")
        # ON UPDATE CASCADE keeps trades linked
        conn.execute(
            "UPDATE accounts SET name = ? WHERE name = ?", (new, old)
        )


def export_all_csv(db_path: str = DEFAULT_DB_PATH) -> bytes:
    df = get_trades(None, db_path)
    return df.to_csv(index=False).encode("utf-8")


def account_summary(db_path: str = DEFAULT_DB_PATH) -> list[dict]:
    with _cursor(db_path) as conn:
        rows = conn.execute(
            """
            SELECT a.name AS name,
                   a.created_at AS created_at,
                   COUNT(t.id) AS trade_count,
                   COALESCE(SUM(t.profit), 0) AS net_profit,
                   MAX(t.open_time) AS last_trade_at
            FROM accounts a
            LEFT JOIN trades t ON t.account = a.name
            GROUP BY a.name
            ORDER BY a.created_at ASC, a.name ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]
