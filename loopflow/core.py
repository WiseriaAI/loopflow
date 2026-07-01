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


_UPDATABLE = {"trigger_type", "trigger_value", "agent", "prompt",
              "gate", "workflow_id", "workdir", "timeout"}


def register_loop(conn, id, trigger, agent, prompt, gate=False,
                  workflow_id=None, workdir=None, timeout=None):
    ttype, sep, tval = trigger.partition(":")
    if not sep or ttype not in ("cron", "event"):
        raise ValueError(f"trigger 必须是 'cron:...' 或 'event:...',得到 {trigger!r}")
    now = _now_iso()
    conn.execute(
        "INSERT INTO loops (id, trigger_type, trigger_value, agent, prompt, "
        "gate, workflow_id, workdir, timeout, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (id, ttype, tval, agent, prompt, int(gate),
         workflow_id, workdir, timeout, now, now))
    conn.commit()


def list_loops(conn):
    return conn.execute("SELECT * FROM loops ORDER BY id").fetchall()


def get_loop(conn, id):
    return conn.execute("SELECT * FROM loops WHERE id=?", (id,)).fetchone()


def remove_loop(conn, id):
    conn.execute("DELETE FROM loops WHERE id=?", (id,))
    conn.commit()


def update_loop(conn, id, **fields):
    cols = {k: v for k, v in fields.items() if k in _UPDATABLE}
    if not cols:
        return
    sets = ", ".join(f"{k}=?" for k in cols) + ", updated_at=?"
    conn.execute(f"UPDATE loops SET {sets} WHERE id=?",
                 (*cols.values(), _now_iso(), id))
    conn.commit()
