from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


def _db_path() -> str:
    base = os.environ.get("EVOTE_DB_PATH")
    if base:
        return base
    return str(Path(__file__).with_name("evote.sqlite3"))


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(_db_path(), detect_types=sqlite3.PARSE_DECLTYPES)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


@contextmanager
def db():
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT,
  email TEXT,
  phone TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE(email),
  UNIQUE(phone)
);

CREATE TABLE IF NOT EXISTS otps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT,
  phone TEXT,
  code_hash TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  consumed_at TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS elections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS universities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  election_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  FOREIGN KEY (election_id) REFERENCES elections(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS colleges (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  university_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  FOREIGN KEY (university_id) REFERENCES universities(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  election_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  symbol TEXT NOT NULL,
  FOREIGN KEY (election_id) REFERENCES elections(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS votes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  election_id INTEGER NOT NULL,
  university_id INTEGER NOT NULL,
  college_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  candidate_id INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE(election_id, user_id),
  FOREIGN KEY (election_id) REFERENCES elections(id),
  FOREIGN KEY (university_id) REFERENCES universities(id),
  FOREIGN KEY (college_id) REFERENCES colleges(id),
  FOREIGN KEY (user_id) REFERENCES users(id),
  FOREIGN KEY (candidate_id) REFERENCES candidates(id)
);

-- "Blockchain" ledger of votes: blocks are immutable rows linked by hash.
CREATE TABLE IF NOT EXISTS blocks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idx INTEGER NOT NULL UNIQUE,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

-- Shareable voting links (username + college_id) with a signed token.
CREATE TABLE IF NOT EXISTS vote_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  college_id INTEGER NOT NULL,
  username TEXT NOT NULL,
  token TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  first_opened_at TEXT,
  consumed_at TEXT,
  FOREIGN KEY (user_id) REFERENCES users(id),
  FOREIGN KEY (college_id) REFERENCES colleges(id)
);
"""


def init_db() -> None:
    with db() as con:
        con.executescript(SCHEMA)
        _migrate(con)


def _has_column(con: sqlite3.Connection, table: str, col: str) -> bool:
    rows = con.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(r["name"]) == col for r in rows)


def _migrate(con: sqlite3.Connection) -> None:
    # Simple forward migrations for existing local DBs.
    if not _has_column(con, "users", "username"):
        con.execute("ALTER TABLE users ADD COLUMN username TEXT")
    if not _has_column(con, "vote_links", "consumed_at"):
        con.execute("ALTER TABLE vote_links ADD COLUMN consumed_at TEXT")


def seed_demo_data() -> None:
    with db() as con:
        # Seed only if empty.
        row = con.execute("SELECT COUNT(*) AS n FROM elections").fetchone()
        if row and int(row["n"]) > 0:
            return

        con.execute("INSERT INTO elections(name,is_active) VALUES (?,1)", ("Student Council Election",))
        election_id = int(con.execute("SELECT id FROM elections LIMIT 1").fetchone()["id"])

        universities = ["State University", "Tech University"]
        uni_ids: list[int] = []
        for u in universities:
            con.execute("INSERT INTO universities(election_id,name) VALUES (?,?)", (election_id, u))
            uni_ids.append(int(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]))

        colleges = {
            uni_ids[0]: ["College of Science", "College of Arts", "College of Commerce"],
            uni_ids[1]: ["Engineering College", "Computer Science College", "Management College"],
        }
        for uni_id, cols in colleges.items():
            for c in cols:
                con.execute("INSERT INTO colleges(university_id,name) VALUES (?,?)", (uni_id, c))

        candidates = [("Aarav", "Tree"), ("Diya", "Book"), ("Kabir", "Star"), ("Vivek", "Thumb up")]
        for name, symbol in candidates:
            con.execute(
                "INSERT INTO candidates(election_id,name,symbol) VALUES (?,?,?)",
                (election_id, name, symbol),
            )


def ensure_candidate(*, name: str, symbol: str) -> None:
    """
    Idempotently adds a candidate to the active election in an existing DB.
    Safe to run multiple times.
    """
    with db() as con:
        election = con.execute(
            "SELECT * FROM elections WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not election:
            return
        election_id = int(election["id"])
        existing = con.execute(
            "SELECT 1 FROM candidates WHERE election_id = ? AND lower(name) = lower(?)",
            (election_id, name),
        ).fetchone()
        if existing:
            return
        con.execute(
            "INSERT INTO candidates(election_id,name,symbol) VALUES (?,?,?)",
            (election_id, name, symbol),
        )
