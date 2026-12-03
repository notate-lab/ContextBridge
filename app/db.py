"""SQLite スキーマと接続。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
  session_id   TEXT PRIMARY KEY,
  short_id     TEXT,
  tool         TEXT NOT NULL,
  origin       TEXT NOT NULL,
  title        TEXT,
  cwd          TEXT,
  started_at   TEXT,
  last_at      TEXT,
  source_path  TEXT,
  scope        TEXT NOT NULL DEFAULT 'private',
  scope_locked INTEGER NOT NULL DEFAULT 0,
  msg_count    INTEGER NOT NULL DEFAULT 0,
  updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_last  ON sessions(last_at);
CREATE INDEX IF NOT EXISTS idx_sessions_short ON sessions(short_id);
CREATE TABLE IF NOT EXISTS messages(
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  seq        INTEGER NOT NULL,
  role       TEXT NOT NULL,
  ts         TEXT,
  text       TEXT NOT NULL,
  h          TEXT NOT NULL,
  UNIQUE(session_id, seq)
);
CREATE TABLE IF NOT EXISTS ingest_meta(
  key        TEXT PRIMARY KEY,
  sig        TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS embeddings(
  model_id   TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  dim        INTEGER NOT NULL,
  vec        BLOB NOT NULL,
  PRIMARY KEY(model_id, message_id)
) WITHOUT ROWID;
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    fts = False
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts "
            "USING fts5(text, tokenize='trigram')"
        )
        fts = True
    except sqlite3.OperationalError:
        fts = False
    del_fts = "DELETE FROM messages_fts WHERE rowid=old.id;" if fts else ""
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS msg_ad AFTER DELETE ON messages BEGIN "
        "DELETE FROM embeddings WHERE message_id=old.id; " + del_fts + " END"
    )
    if fts:
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS msg_ai AFTER INSERT ON messages BEGIN "
            "INSERT INTO messages_fts(rowid,text) VALUES(new.id,new.text); END"
        )


def connect(cfg) -> sqlite3.Connection:
    p = cfg.db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    conn.execute("PRAGMA synchronous=NORMAL")
    init_schema(conn)
    return conn


def has_fts(conn: sqlite3.Connection) -> bool:
    r = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='messages_fts'"
    ).fetchone()
    return bool(r)


@contextmanager
def tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
