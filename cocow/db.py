"""Base SQLite : entreprises, opportunités, contacts, candidatures, réglages."""
from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    norm_name TEXT NOT NULL UNIQUE,
    website TEXT,
    city TEXT,
    sector TEXT,
    size_fte INTEGER,
    excluded INTEGER NOT NULL DEFAULT 0,
    exclusion_reason TEXT,
    already_contacted INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('offre', 'signal', 'manuel')),
    company_id INTEGER REFERENCES companies(id),
    title TEXT NOT NULL,
    url TEXT,
    source TEXT,
    summary TEXT,
    signal_type TEXT,
    published TEXT,
    location TEXT,
    distance_km INTEGER,
    apply_email TEXT,
    score INTEGER,
    score_reason TEXT,
    status TEXT NOT NULL DEFAULT 'nouvelle',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS opp_url ON opportunities(url) WHERE url IS NOT NULL AND url != '';
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    name TEXT,
    role TEXT,
    email TEXT NOT NULL,
    confidence TEXT NOT NULL,
    source_url TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(company_id, email)
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id),
    company_id INTEGER NOT NULL REFERENCES companies(id),
    contact_id INTEGER REFERENCES contacts(id),
    to_email TEXT,
    subject TEXT,
    body TEXT,
    cv_path TEXT,
    warnings TEXT,
    status TEXT NOT NULL DEFAULT 'a_valider',
    error TEXT,
    sent_at TEXT,
    message_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    log TEXT NOT NULL DEFAULT ''
);
"""

DEFAULT_SETTINGS = {
    # validation : rien ne part sans clic. auto : envoi automatique des candidatures sûres.
    "send_mode": "validation",
    "max_sends_per_day": "5",
    "min_score": "65",
    "auto_allow_pattern_emails": "0",
    "daily_run_time": "07:30",
    "daily_run_enabled": "0",
    "max_prepare_per_run": "5",
}

_LEGAL = r"\b(sa|sprl|srl|bv|nv|bvba|asbl|scrl|sc|snc|sas|sarl|gmbh|ltd|group|groupe)\b"


def normalize_company(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(_LEGAL, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or settings.db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    conn.commit()


@contextmanager
def session(path: Path | None = None):
    conn = connect(path)
    try:
        init(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_setting(conn, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def find_company(conn, name: str):
    norm = normalize_company(name)
    if not norm:
        return None
    row = conn.execute("SELECT * FROM companies WHERE norm_name = ?", (norm,)).fetchone()
    if row:
        return row
    # Rapprochement souple : « Brasserie de l'Abbaye du Val-Dieu » vs « Val-Dieu ».
    for r in conn.execute("SELECT * FROM companies"):
        a, b = r["norm_name"], norm
        if len(a) >= 5 and len(b) >= 5 and (f" {a} " in f" {b} " or f" {b} " in f" {a} "):
            return r
    return None


def upsert_company(conn, name: str, **fields) -> int:
    row = find_company(conn, name)
    if row:
        updates = {k: v for k, v in fields.items() if v not in (None, "") and not row[k]}
        if updates:
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE companies SET {cols} WHERE id = ?", (*updates.values(), row["id"]))
        return row["id"]
    cols = ["name", "norm_name", "created_at", *fields.keys()]
    vals = [name.strip(), normalize_company(name), now(), *fields.values()]
    cur = conn.execute(
        f"INSERT INTO companies({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals
    )
    return cur.lastrowid


def sync_exclusions(conn, profile: dict) -> None:
    """Applique les listes d'exclusion du profil à la base."""
    excl = profile.get("exclusions", {})
    for name in excl.get("entreprises", []):
        cid = upsert_company(conn, name)
        conn.execute(
            "UPDATE companies SET excluded = 1, exclusion_reason = COALESCE(exclusion_reason, 'Exclue dans le profil') WHERE id = ?",
            (cid,),
        )
    for name in excl.get("deja_contactees", []):
        cid = upsert_company(conn, name)
        conn.execute("UPDATE companies SET already_contacted = 1 WHERE id = ?", (cid,))


def log_run(conn, run_id: int, message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    conn.execute("UPDATE runs SET log = log || ? WHERE id = ?", (f"[{stamp}] {message}\n", run_id))
    conn.commit()
