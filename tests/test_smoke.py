"""端到端冒烟:补 test_integration(注入 run)之外的实盘路径 —— 真 subprocess、真 CLI 入口。

这些跑得比单测慢(起子进程 / sleep),但抓的是打包、入口、真执行链的回归。
随 pytest 一起跑(scripts/regression.sh)。
"""
import os
import subprocess
import sys
from datetime import datetime

from loopflow import core, daemon

NOW = datetime(2026, 7, 2, 12, 0)


def _sh(script):
    """一个真起 sh 子进程的 fake agent 命令模板。"""
    return f"sh -c {script!r} {{prompt}}"


def test_real_subprocess_pipeline(db):
    """cron 触发 → 真 subprocess → EMIT → 下游 loop 被触发,全程真执行(非注入 run)。"""
    core.register_loop(db, "up", "cron:* * * * *", "emit", "任务 {payload}")
    core.register_loop(db, "down", "event:go", "sink", "下游")
    agents = {"emit": _sh("echo EMIT go done"), "sink": _sh("echo ok")}
    daemon.poll_once(db, agents, now=NOW)   # up 真跑 → EMIT go
    daemon.poll_once(db, agents, now=NOW)   # go → down 真跑
    st = core.status(db)
    assert st["done"] == 2 and st["dead"] == 0
    assert any(e["type"] == "go" for e in core.list_events(db))


def test_real_timeout_is_124(db):
    """loop.timeout 到点杀掉慢 agent,记为 124(失败进重试),不堵轮询。"""
    core.register_loop(db, "slow", "event:s", "sleeper", "x", timeout=1)
    core.emit_event(db, "s")
    daemon.poll_once(db, {"sleeper": _sh("sleep 5")}, now=NOW)
    ev = [e for e in core.list_events(db) if e["loop_id"] == "slow"][0]
    assert ev["exit_code"] == 124


def test_cli_entrypoint_runs(tmp_path):
    """真起 `python -m loopflow` 子进程,验打包 / 入口没坏。"""
    env = {**os.environ, "LOOPFLOW_HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, "-m", "loopflow", "loop", "ls"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
