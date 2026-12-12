"""SQLite database schema and connection helpers for FinPilot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    profile TEXT NOT NULL CHECK(profile IN ('personal', 'business')),
    account_type TEXT NOT NULL DEFAULT 'checking',
    currency TEXT NOT NULL DEFAULT 'INR',
    opening_balance REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    tx_date TEXT NOT NULL,
    description TEXT NOT NULL,
    merchant TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL,
    tx_type TEXT NOT NULL CHECK(tx_type IN ('income', 'expense', 'transfer')),
    profile TEXT NOT NULL DEFAULT 'unassigned' CHECK(profile IN ('personal', 'business', 'unassigned')),
    category TEXT NOT NULL DEFAULT 'Uncategorized',
    tax_deductible INTEGER NOT NULL DEFAULT 0,
    deductible_rate REAL NOT NULL DEFAULT 0.0,
    confidence REAL NOT NULL DEFAULT 0.0,
    needs_review INTEGER NOT NULL DEFAULT 1,
    reconciled_receipt_id INTEGER REFERENCES receipts(id) ON DELETE SET NULL,
    reconciled_invoice_id INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    anomaly_flag TEXT NOT NULL DEFAULT '',
    source_file TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_hash TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_type TEXT NOT NULL,
    merchant TEXT NOT NULL DEFAULT '',
    receipt_date TEXT NOT NULL DEFAULT '',
    subtotal REAL NOT NULL DEFAULT 0.0,
    tax_amount REAL NOT NULL DEFAULT 0.0,
    total_amount REAL NOT NULL DEFAULT 0.0,
    category_hint TEXT NOT NULL DEFAULT '',
    profile_hint TEXT NOT NULL DEFAULT 'unassigned',
    extracted_text TEXT NOT NULL DEFAULT '',
    line_items_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'unmatched' CHECK(status IN ('unmatched', 'matched', 'discrepancy')),
    matched_transaction_id INTEGER,
    discrepancy_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_number TEXT NOT NULL UNIQUE,
    client_name TEXT NOT NULL,
    client_email TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    issue_date TEXT NOT NULL,
    due_date TEXT NOT NULL,
    amount REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'sent' CHECK(status IN ('draft', 'sent', 'overdue', 'paid')),
    paid_date TEXT NOT NULL DEFAULT '',
    matched_transaction_id INTEGER,
    reminder_count INTEGER NOT NULL DEFAULT 0,
    last_reminded_at TEXT NOT NULL DEFAULT '',
    last_reminder_draft TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile TEXT NOT NULL CHECK(profile IN ('personal', 'business')),
    category TEXT NOT NULL,
    monthly_limit REAL NOT NULL,
    UNIQUE(profile, category)
);

CREATE TABLE IF NOT EXISTS merchant_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL UNIQUE,
    merchant_name TEXT NOT NULL,
    profile TEXT NOT NULL CHECK(profile IN ('personal', 'business')),
    category TEXT NOT NULL,
    tax_deductible INTEGER NOT NULL DEFAULT 0,
    deductible_rate REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_type TEXT NOT NULL,
    prompt TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    actions_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date);
CREATE INDEX IF NOT EXISTS idx_tx_profile ON transactions(profile);
CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category);
CREATE INDEX IF NOT EXISTS idx_invoices_status ON invoices(status);
"""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def tx_fingerprint(
    account_name: str,
    tx_date: str,
    description: str,
    amount: float,
    tx_type: str,
    occurrence: int = 1,
) -> str:
    """Create a deterministic deduplication hash for a bank transaction."""
    payload = (
        f"{account_name.strip().lower()}|{tx_date.strip()}|"
        f"{description.strip().lower()}|{amount:.2f}|{tx_type}|{occurrence}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    """Initialize SQLite tables and indexes if they do not exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def get_conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Yield a SQLite connection with Row factory and foreign keys enabled."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Convert SQLite Row objects into plain dictionaries."""
    return [dict(r) for r in rows]


def ensure_account(
    conn: sqlite3.Connection,
    name: str,
    profile: str = "business",
    account_type: str = "checking",
    opening_balance: float = 0.0,
) -> int:
    """Return an existing account id or create one."""
    row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
    if row:
        return int(row["id"])
    cur = conn.execute(
        """
        INSERT INTO accounts (name, profile, account_type, currency, opening_balance, created_at)
        VALUES (?, ?, ?, 'INR', ?, ?)
        """,
        (name, profile, account_type, opening_balance, utc_now_iso()),
    )
    return int(cur.lastrowid)


def log_agent_run(
    conn: sqlite3.Connection,
    run_type: str,
    summary: str,
    actions: list[dict[str, Any]] | None = None,
    prompt: str = "",
) -> int:
    """Persist an agent execution record for auditability."""
    cur = conn.execute(
        """
        INSERT INTO agent_runs (run_type, prompt, summary, actions_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (run_type, prompt, summary, json.dumps(actions or []), utc_now_iso()),
    )
    return int(cur.lastrowid)
