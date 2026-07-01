import os
import sqlite3
from datetime import datetime

MAX_ATTEMPTS = int(os.environ.get("LOOPFLOW_MAX_ATTEMPTS", "3"))
POLL_INTERVAL = int(os.environ.get("LOOPFLOW_POLL_INTERVAL", "5"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS loops (
  id            TEXT PRIMARY KEY,
  trigger_type  TEXT NOT NULL,
  trigger_value TEXT NOT NULL,
  agent         TEXT NOT NULL,
  prompt        TEXT NOT NULL,
  gate          INTEGER NOT NULL DEFAULT 0,
  workflow_id   TEXT,
  workdir       TEXT,
  timeout       INTEGER,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workflows (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id             INTEGER PRIMARY KEY,
  type           TEXT NOT NULL,
  payload        TEXT,
  status         TEXT NOT NULL DEFAULT 'pending',
  attempts       INTEGER NOT NULL DEFAULT 0,
  acked          INTEGER NOT NULL DEFAULT 0,
  loop_id        TEXT,
  created_at     TEXT NOT NULL,
  dedup_key      TEXT UNIQUE,
  exit_code      INTEGER,
  output_summary TEXT
);
"""


def _now_iso():
    return datetime.now().isoformat(timespec="seconds")


def init_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    init_schema(conn)
    return conn
