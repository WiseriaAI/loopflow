import os
import re
import shutil
import sqlite3
import tomllib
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
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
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


def create_workflow(conn, id, name):
    conn.execute("INSERT INTO workflows (id, name, created_at) VALUES (?,?,?)",
                 (id, name, _now_iso()))
    conn.commit()


def list_workflows(conn):
    return conn.execute("SELECT * FROM workflows ORDER BY id").fetchall()


def get_workflow_status(conn, wf_id):
    wf = conn.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone()
    loops = conn.execute("SELECT * FROM loops WHERE workflow_id=?",
                         (wf_id,)).fetchall()
    rows = []
    for l in loops:
        last = conn.execute(
            "SELECT status, exit_code, output_summary FROM events "
            "WHERE loop_id=? ORDER BY id DESC LIMIT 1", (l["id"],)).fetchone()
        rows.append({
            "loop_id": l["id"],
            "last_status": last["status"] if last else None,
            "last_exit_code": last["exit_code"] if last else None,
            "last_summary": last["output_summary"] if last else None,
        })
    return {"workflow": dict(wf) if wf else None, "loops": rows}


def emit_event(conn, type, payload=None, dedup_key=None):
    try:
        cur = conn.execute(
            "INSERT INTO events (type, payload, status, attempts, created_at, dedup_key) "
            "VALUES (?, ?, 'pending', 0, ?, ?)",
            (type, payload, _now_iso(), dedup_key))
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        conn.rollback()
        return None


def list_events(conn, status=None):
    if status:
        return conn.execute("SELECT * FROM events WHERE status=? ORDER BY id",
                            (status,)).fetchall()
    return conn.execute("SELECT * FROM events ORDER BY id").fetchall()


def mark(conn, event_id, status):
    conn.execute("UPDATE events SET status=? WHERE id=?", (status, event_id))
    conn.commit()


def bump_attempts(conn, event_id):
    conn.execute("UPDATE events SET attempts=attempts+1 WHERE id=?", (event_id,))
    conn.commit()


def ack(conn, event_id):
    conn.execute("UPDATE events SET acked=1, status='pending' WHERE id=?",
                 (event_id,))
    conn.commit()


def replay(conn, event_id):
    conn.execute("UPDATE events SET status='pending', attempts=0, "
                 "exit_code=NULL, output_summary=NULL WHERE id=?", (event_id,))
    conn.commit()


def record_run(conn, event_id, loop_id, exit_code, summary):
    conn.execute(
        "UPDATE events SET exit_code=?, output_summary=?, loop_id=? WHERE id=?",
        (exit_code, summary, loop_id, event_id))
    conn.commit()


def status(conn):
    rows = conn.execute(
        "SELECT status, COUNT(*) c FROM events GROUP BY status").fetchall()
    counts = {r["status"]: r["c"] for r in rows}
    return {s: counts.get(s, 0)
            for s in ("pending", "done", "dead", "waiting_human")}


def query_history(conn, loop_id=None, limit=50):
    if loop_id:
        return conn.execute(
            "SELECT * FROM events WHERE loop_id=? ORDER BY id DESC LIMIT ?",
            (loop_id, limit)).fetchall()
    return conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?",
                        (limit,)).fetchall()


def _match_field(field, value, lo, hi):
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(part)
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_due(expr, dt):
    minute, hour, dom, mon, dow = expr.split()
    cron_dow = dt.isoweekday() % 7          # Sun=0 .. Sat=6
    ok_min = _match_field(minute, dt.minute, 0, 59)
    ok_hour = _match_field(hour, dt.hour, 0, 23)
    ok_mon = _match_field(mon, dt.month, 1, 12)
    hit_dom = _match_field(dom, dt.day, 1, 31)
    hit_dow = _match_field(dow, cron_dow, 0, 6)
    if dom != "*" and dow != "*":
        ok_day = hit_dom or hit_dow          # cron 标准:两者皆限定时取 OR
    else:
        ok_day = hit_dom and hit_dow
    return ok_min and ok_hour and ok_mon and ok_day


_EMIT_RE = re.compile(r"^EMIT\s+(\S+)(?:\s+(.*))?$")


def render_prompt(template, ev_type, payload):
    payload = payload or ""
    return template.replace("{payload}", payload).replace("{event_type}", ev_type)


def parse_emits(output):
    out = []
    for line in (output or "").splitlines():
        m = _EMIT_RE.match(line.strip())
        if m:
            out.append((m.group(1), (m.group(2) or "").strip()))
    return out


def grep_emit(output):
    return "\n".join(l.strip() for l in (output or "").splitlines()
                     if l.strip().startswith("EMIT"))


def home():
    return os.environ.get("LOOPFLOW_HOME") or os.path.expanduser("~/.loopflow")


def db_path():
    return os.path.join(home(), "loopflow.db")


def agents_path():
    return os.path.join(home(), "agents.toml")


def load_agents(path=None):
    with open(path or agents_path(), "rb") as f:
        return tomllib.load(f).get("agents", {})


def write_agents_config(path, agents):
    # ponytail: 命令模板不含双引号,直接 f-string 写 TOML;要含引号再上转义
    lines = ["[agents]"] + [f'{k} = "{v}"' for k, v in agents.items()]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def detect_agents():
    found = {}
    if shutil.which("claude"):
        found["claude"] = "claude -p --dangerously-skip-permissions {prompt}"
    if shutil.which("codex"):
        found["codex"] = "codex exec {prompt}"
    return found
