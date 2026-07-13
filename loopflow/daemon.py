import shlex
import subprocess
import time
from datetime import datetime

from loopflow import core


def exec_agent(template, prompt, workdir, timeout):
    argv = [prompt if tok == "{prompt}" else tok
            for tok in shlex.split(template)]
    try:
        p = subprocess.run(argv, cwd=workdir, timeout=timeout,
                           capture_output=True, text=True)
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or "")
    except OSError as e:
        # 起不动 agent(二进制找不到 / 没执行权限 / workdir 不存在)→ 127(shell 惯例)。
        # 必须在这里兜住:异常穿透会把 daemon 打死,launchd KeepAlive 无限重拉 →
        # 崩溃循环,而事件的 attempts 从没 bump 过,连死信都进不去。
        return 127, f"exec 失败: {e}"


def _match_loop(conn, ev):
    t = ev["type"]
    if t.startswith("__cron__"):
        return core.get_loop(conn, t[len("__cron__"):])
    # ponytail: 一事件配一 Loop(取首个订阅者);fan-out 用不同事件名
    for l in core.list_loops(conn):
        if l["trigger_type"] == "event" and l["trigger_value"] == t:
            return l
    return None


def poll_once(conn, agents, now=None, run=exec_agent):
    now = now or datetime.now()
    core.beat(conn, now)          # 心跳:看板据此判断轮询循环还在不在转

    # 1) cron 到点 → 投递 __cron__ 事件(dedup_key 保证每分钟至多一条)
    #    cron 事件是根事件(causation_id 留空)——它是一趟流程的起点
    for loop in core.list_loops(conn):
        if loop["trigger_type"] == "cron" and core.cron_due(loop["trigger_value"], now):
            core.emit_event(conn, f"__cron__{loop['id']}",
                            dedup_key=f"{loop['id']}:{now:%Y-%m-%dT%H:%M}")

    # 2) 处理 pending 事件(快照;本轮新 emit 的下轮再处理)
    for ev in core.list_events(conn, status="pending"):
        # journal 命中:既往已成功执行(崩溃在 mark 前) → 补发下游 + 标 done,不重跑 agent。
        # 置于拓扑匹配之前:已完成的 run 收尾与当前 loop 是否存在/gated 无关。
        if ev["exit_code"] == 0 and ev["loop_id"]:
            for i, (etype, payload) in enumerate(core.parse_emits(ev["output_summary"])):
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}",
                                causation_id=ev["id"])
            core.mark(conn, ev["id"], "done")
            continue
        loop = _match_loop(conn, ev)
        if loop is None:
            core.mark(conn, ev["id"], "done")
            continue
        if ev["attempts"] >= core.MAX_ATTEMPTS:
            core.mark(conn, ev["id"], "dead")           # F8 毒丸逃生舱
            continue
        if loop["gate"] and not ev["acked"]:
            core.mark(conn, ev["id"], "waiting_human")  # F9 人机 gate
            continue
        template = agents.get(loop["agent"])
        if template is None:
            core.record_run(conn, ev["id"], loop["id"], 127,
                            f"unknown agent: {loop['agent']}")
            core.mark(conn, ev["id"], "dead")
            continue
        prompt = core.render_prompt(loop["prompt"], ev["type"], ev["payload"])
        # 不传 now:now 是这一轮开始的时刻,但 poll_once 串行排空 pending,
        # 一轮可能跨几小时 —— running_since 要的是这个 agent 真正开跑的时刻。
        core.set_running(conn, loop["id"])
        try:
            code, out = run(template, prompt, loop["workdir"], loop["timeout"])
        finally:
            core.set_running(conn, None)   # agent 抛异常也要清,否则看板永远「正在执行」
            core.beat(conn)      # agent 可能跑了几十分钟,顶部那次心跳早陈旧了
        core.record_run(conn, ev["id"], loop["id"], code, core.grep_emit(out))
        if code == 0:
            for i, (etype, payload) in enumerate(core.parse_emits(out)):  # F5 事件流转
                core.emit_event(conn, etype, payload=payload,
                                dedup_key=f"ev{ev['id']}:{i}",
                                causation_id=ev["id"])
            core.mark(conn, ev["id"], "done")
        else:
            core.bump_attempts(conn, ev["id"])              # 下轮重试直到 MAX


def run(conn, agents, poll_interval=None, sleep=time.sleep, once=False):
    poll_interval = poll_interval or core.POLL_INTERVAL
    core.set_running(conn, None)   # 新进程 = 没有 agent 在跑;清掉上次崩溃遗留的标记
    core.set_meta(conn, "poll_interval", str(poll_interval))  # 看板据此算陈旧阈值,
                                                              # 否则各进程各读各的 env 会误报停摆
    core.note_boot(conn)
    while True:
        poll_once(conn, agents)
        if once:
            return
        sleep(poll_interval)
