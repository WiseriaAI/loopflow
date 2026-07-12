import argparse
import os
import shutil
import sys

from loopflow import core, daemon, web


def render_plist(program_args, home):
    args_xml = "".join(f"      <string>{a}</string>\n" for a in program_args)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key><string>com.loopflow.daemon</string>
    <key>ProgramArguments</key>
    <array>
{args_xml}    </array>
    <key>KeepAlive</key><true/>
    <key>RunAtLoad</key><true/>
    <key>EnvironmentVariables</key>
    <dict><key>LOOPFLOW_HOME</key><string>{home}</string></dict>
    <key>StandardOutPath</key><string>{home}/daemon.log</string>
    <key>StandardErrorPath</key><string>{home}/daemon.err.log</string>
  </dict>
</plist>
"""


def _daemon_argv():
    """launchd 用的绝对路径命令:优先 console 脚本,退到绝对 python -m(都躲开 launchd 最小 PATH)。"""
    exe = shutil.which("loopflow")
    base = [exe] if exe else [sys.executable, "-m", "loopflow"]
    return base + ["run"]


def _launchd_plist_path():
    return os.path.expanduser("~/Library/LaunchAgents/com.loopflow.daemon.plist")


def cmd_setup(args):
    agents = core.detect_agents()
    core.write_agents_config(core.agents_path(), agents)
    print(f"探测到 agent: {', '.join(agents) or '(无)'}")
    print(f"已写入 {core.agents_path()}")
    if not agents:
        print("未探测到 claude / codex,请确认已安装并在 PATH 中,然后手动编辑上面文件。")

    if sys.platform == "darwin":
        path = _launchd_plist_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(render_plist(_daemon_argv(), core.home()))
        print(f"已生成 launchd plist: {path}")
        print(f"  常驻启用(KeepAlive 保活): launchctl load {path}")
        print(f"  停用:                    launchctl unload {path}")
    else:
        print("常驻保活: 非 macOS —— Linux 用 systemd(Restart=always),"
              "或 nohup/tmux/supervisor 让 `loopflow run` 常驻。")

    print("下一步:")
    print("  loopflow loop add <id> --trigger 'cron:0 */6 * * *' "
          "--agent claude --prompt '...'")
    print("  launchctl load 上面的 plist(macOS)或手动 `loopflow run` 起 daemon")


def _conn():
    return core.connect(core.db_path())


def _print_rows(rows, fields):
    for r in rows:
        print("  ".join(str(r[f]) for f in fields))


def cmd_run(args):
    conn = _conn()
    agents = core.load_agents()
    daemon.run(conn, agents)


def cmd_loop_add(args):
    conn = _conn()
    core.register_loop(conn, args.id, args.trigger, args.agent, args.prompt,
                       gate=args.gate, workflow_id=args.workflow,
                       workdir=args.workdir, timeout=args.timeout)
    print(f"registered loop {args.id}")


def cmd_loop_ls(args):
    _print_rows(core.list_loops(_conn()),
                ["id", "trigger_type", "trigger_value", "agent", "gate"])


def cmd_loop_rm(args):
    core.remove_loop(_conn(), args.id)
    print("removed")


def cmd_wf_add(args):
    core.create_workflow(_conn(), args.id, args.name)
    print(f"created workflow {args.id}")


def cmd_wf_ls(args):
    _print_rows(core.list_workflows(_conn()), ["id", "name"])


def cmd_wf_status(args):
    st = core.get_workflow_status(_conn(), args.id)
    print(st["workflow"])
    for l in st["loops"]:
        print(f"  {l['loop_id']}: {l['last_status']} "
              f"exit={l['last_exit_code']} {l['last_summary'] or ''}")


def cmd_emit(args):
    eid = core.emit_event(_conn(), args.type, payload=args.payload,
                          dedup_key=args.dedup_key)
    print(f"emitted {args.type} -> id={eid}")


def cmd_status(args):
    st = core.status(_conn())
    print("  ".join(f"{k}={v}" for k, v in st.items()))


def cmd_ack(args):
    core.ack(_conn(), args.event_id)
    print(f"acked {args.event_id}")


def cmd_replay(args):
    core.replay(_conn(), args.event_id)
    print(f"replayed {args.event_id}")


def cmd_history(args):
    _print_rows(core.query_history(_conn(), loop_id=args.loop_id, limit=args.limit),
                ["id", "type", "status", "exit_code", "loop_id"])


def cmd_web(args):
    web.serve(port=args.port, open_browser=not args.no_open)


def build_parser():
    p = argparse.ArgumentParser(prog="loopflow")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("run").set_defaults(func=cmd_run)
    sub.add_parser("setup").set_defaults(func=cmd_setup)   # Task 11

    loop = sub.add_parser("loop").add_subparsers(dest="loopcmd", required=True)
    a = loop.add_parser("add")
    a.add_argument("id")
    a.add_argument("--trigger", required=True)
    a.add_argument("--agent", required=True)
    a.add_argument("--prompt", required=True)
    a.add_argument("--gate", action="store_true")
    a.add_argument("--workflow")
    a.add_argument("--workdir")
    a.add_argument("--timeout", type=int)
    a.set_defaults(func=cmd_loop_add)
    loop.add_parser("ls").set_defaults(func=cmd_loop_ls)
    rm = loop.add_parser("rm")
    rm.add_argument("id")
    rm.set_defaults(func=cmd_loop_rm)

    wf = sub.add_parser("wf").add_subparsers(dest="wfcmd", required=True)
    wa = wf.add_parser("add")
    wa.add_argument("id")
    wa.add_argument("name")
    wa.set_defaults(func=cmd_wf_add)
    wf.add_parser("ls").set_defaults(func=cmd_wf_ls)
    ws = wf.add_parser("status")
    ws.add_argument("id")
    ws.set_defaults(func=cmd_wf_status)

    em = sub.add_parser("emit")
    em.add_argument("type")
    em.add_argument("payload", nargs="?")
    em.add_argument("--dedup-key", dest="dedup_key")
    em.set_defaults(func=cmd_emit)

    sub.add_parser("status").set_defaults(func=cmd_status)

    w = sub.add_parser("web")
    w.add_argument("--port", type=int, default=8787)
    w.add_argument("--no-open", action="store_true")
    w.set_defaults(func=cmd_web)

    ak = sub.add_parser("ack")
    ak.add_argument("event_id", type=int)
    ak.set_defaults(func=cmd_ack)

    rp = sub.add_parser("replay")
    rp.add_argument("event_id", type=int)
    rp.set_defaults(func=cmd_replay)

    h = sub.add_parser("history")
    h.add_argument("loop_id", nargs="?")
    h.add_argument("--limit", type=int, default=50)
    h.set_defaults(func=cmd_history)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)
    return 0
