"""只读看板:一眼看清 daemon 死活、有哪些 loop/workflow、事件流转到哪了。

纯只读 —— ack / replay / emit / 增删 loop 仍走 CLI。
零新依赖:stdlib http.server + 服务端拼 HTML。
"""
import html
import subprocess
import sys
import webbrowser
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from loopflow import core

STALE_FACTOR = 3          # 心跳超过 POLL_INTERVAL × 3 秒未更新 = 轮询陈旧


def probe_process():
    """(pid, launchd_loaded)。探测失败一律降级返回 None,不让看板崩。"""
    pid = None
    try:
        r = subprocess.run(["pgrep", "-f", "loopflow.*run"],
                           capture_output=True, text=True, timeout=2)
        pids = [int(x) for x in r.stdout.split() if x.isdigit()]
        pid = pids[0] if pids else None
    except (OSError, subprocess.SubprocessError, ValueError):
        pid = None

    if sys.platform != "darwin":
        return pid, None
    try:
        r = subprocess.run(["launchctl", "list", "com.loopflow.daemon"],
                           capture_output=True, timeout=2)
        return pid, r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return pid, None


def _ago(iso, now):
    if not iso:
        return None
    s = int((now - datetime.fromisoformat(iso)).total_seconds())
    if s < 60:
        return f"{s} 秒前"
    if s < 3600:
        return f"{s // 60} 分 {s % 60} 秒前"
    return f"{s // 3600} 小时 {s % 3600 // 60} 分前"


def health(conn, now=None, probe=None):
    now = now or datetime.now()
    probe = probe or probe_process
    beat = core.get_meta(conn, "last_poll_at")
    running = core.get_meta(conn, "running_loop")
    since = core.get_meta(conn, "running_since")
    pid, launchd = probe()

    fresh = bool(beat) and (
        (now - datetime.fromisoformat(beat)).total_seconds()
        < core.POLL_INTERVAL * STALE_FACTOR)

    # 顺序不可换:daemon 跑 agent 时崩掉会把 running 标记留在库里,
    # 只看 running 会误报 busy —— 所以「没进程且心跳陈旧」必须先判。
    if not fresh and not pid:
        state, label = "down", "未运行"
    elif running:
        state, label = "busy", f"正在执行 {running}"
    elif fresh:
        state, label = "ok", "运行中"
    else:
        state, label = "stalled", "轮询停摆"

    return {"state": state, "label": label,
            "beat": beat, "beat_ago": _ago(beat, now),
            "pid": pid, "launchd": launchd,
            "running": running, "running_ago": _ago(since, now)}
