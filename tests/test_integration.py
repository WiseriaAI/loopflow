from datetime import datetime
from loopflow import core, daemon

NOW = datetime(2026, 7, 2, 12, 0)


def _scripted_run(script):
    """按 loop 语义返回输出:{loop 触发的 event.type: (code, stdout)}。"""
    def run(template, prompt, workdir, timeout):
        for key, out in script.items():
            if key in prompt:
                return out
        return (0, "")
    return run


def test_triage_confirm_impl_pipeline(db):
    core.create_workflow(db, "pipe", "分诊线")
    core.register_loop(db, "triage", "cron:* * * * *", "fake",
                       "分诊", workflow_id="pipe")
    core.register_loop(db, "confirm", "event:confirm-ready", "fake",
                       "确认", gate=True, workflow_id="pipe")
    core.register_loop(db, "impl", "event:impl-ready", "fake",
                       "实现", workflow_id="pipe")

    agents = {"fake": "noop {prompt}"}
    run = _scripted_run({
        "分诊": (0, "EMIT confirm-ready item-1"),
        "确认": (0, "EMIT impl-ready item-1"),
        "实现": (0, "done"),
    })

    # 轮 1:cron 触发 triage → emit confirm-ready
    daemon.poll_once(db, agents, now=NOW, run=run)
    assert any(e["type"] == "confirm-ready"
               for e in core.list_events(db, status="pending"))

    # 轮 2:confirm 是 gate → 挂 waiting_human
    daemon.poll_once(db, agents, now=NOW, run=run)
    assert core.status(db)["waiting_human"] == 1

    # 人放行
    conf_ev = [e for e in core.list_events(db) if e["type"] == "confirm-ready"][0]
    core.ack(db, conf_ev["id"])

    # 轮 3:confirm 执行 → emit impl-ready
    daemon.poll_once(db, agents, now=NOW, run=run)
    assert any(e["type"] == "impl-ready"
               for e in core.list_events(db, status="pending"))

    # 轮 4:impl 执行 → done
    daemon.poll_once(db, agents, now=NOW, run=run)

    st = core.get_workflow_status(db, "pipe")
    by_loop = {l["loop_id"]: l for l in st["loops"]}
    assert by_loop["triage"]["last_exit_code"] == 0
    assert by_loop["confirm"]["last_exit_code"] == 0
    assert by_loop["impl"]["last_exit_code"] == 0
    assert core.status(db)["dead"] == 0
