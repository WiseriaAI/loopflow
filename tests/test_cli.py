from loopflow import cli, core, daemon


def run(monkeypatch, tmp_path, *args):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    return cli.main(list(args))


def test_loop_add_ls_rm(monkeypatch, tmp_path, capsys):
    assert run(monkeypatch, tmp_path, "loop", "add", "triage",
               "--trigger", "cron:* * * * *", "--agent", "claude",
               "--prompt", "分诊") == 0
    run(monkeypatch, tmp_path, "loop", "ls")
    assert "triage" in capsys.readouterr().out
    run(monkeypatch, tmp_path, "loop", "rm", "triage")
    run(monkeypatch, tmp_path, "loop", "ls")
    assert "triage" not in capsys.readouterr().out


def test_wf_add_and_status(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path, "wf", "add", "pipe", "分诊线")
    run(monkeypatch, tmp_path, "loop", "add", "t", "--trigger", "cron:* * * * *",
        "--agent", "claude", "--prompt", "p", "--workflow", "pipe")
    run(monkeypatch, tmp_path, "wf", "status", "pipe")
    assert "t" in capsys.readouterr().out


def test_emit_status_ack_replay_history(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path, "emit", "go", "issue-1")
    run(monkeypatch, tmp_path, "status")
    assert "pending" in capsys.readouterr().out
    # 手动把事件设为死信再 replay
    conn = core.connect(str(tmp_path / "loopflow.db"))
    eid = core.list_events(conn)[0]["id"]
    core.mark(conn, eid, "dead")
    conn.close()
    run(monkeypatch, tmp_path, "replay", str(eid))
    run(monkeypatch, tmp_path, "history")
    assert "go" in capsys.readouterr().out


def test_loop_add_with_gate_and_timeout(monkeypatch, tmp_path):
    run(monkeypatch, tmp_path, "loop", "add", "c", "--trigger", "event:go",
        "--agent", "claude", "--prompt", "p", "--gate",
        "--workdir", "/tmp", "--timeout", "30")
    conn = core.connect(str(tmp_path / "loopflow.db"))
    loop = core.get_loop(conn, "c")
    assert loop["gate"] == 1 and loop["timeout"] == 30 and loop["workdir"] == "/tmp"
    conn.close()


def test_render_plist_contains_essentials():
    xml = cli.render_plist(["/usr/bin/loopflow", "run"], "/Users/me/.loopflow")
    assert "com.loopflow.daemon" in xml
    assert "<key>KeepAlive</key>" in xml
    assert "/usr/bin/loopflow" in xml
    assert "/Users/me/.loopflow" in xml


def test_setup_writes_agents_config(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    # 重定向 plist 路径,别在 darwin 上写真实 ~/Library/LaunchAgents
    monkeypatch.setattr(cli, "_launchd_plist_path",
                        lambda: str(tmp_path / "com.loopflow.daemon.plist"))
    # 假装本机装了 claude,没装 codex
    monkeypatch.setattr(core.shutil, "which",
                        lambda name: "/bin/claude" if name == "claude" else None)
    cli.main(["setup"])
    agents = core.load_agents(str(tmp_path / "agents.toml"))
    assert "claude" in agents and "codex" not in agents
    # 绝对路径,不是裸命令名 —— launchd 最小 PATH 找不到裸名(见 core.detect_agents)
    assert agents["claude"].startswith("/bin/claude -p")


def test_cli_run_wires_daemon(monkeypatch, tmp_path):
    """`loopflow run` 接线:connect + load_agents + daemon.run(注入 daemon.run 拦住,不真轮询)。"""
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    core.write_agents_config(core.agents_path(), {"x": "echo {prompt}"})
    seen = {}
    monkeypatch.setattr(daemon, "run", lambda conn, agents, **k: seen.update(agents=agents))
    cli.main(["run"])
    assert seen["agents"] == {"x": "echo {prompt}"}


def test_render_plist_has_runatload_and_logs():
    xml = cli.render_plist(["/abs/loopflow", "run"], "/Users/me/.loopflow")
    assert "<key>RunAtLoad</key>" in xml
    assert "/Users/me/.loopflow/daemon.log" in xml
    assert "/Users/me/.loopflow/daemon.err.log" in xml


def test_setup_writes_launchd_plist_on_darwin(monkeypatch, tmp_path):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(cli.shutil, "which", lambda n: f"/abs/bin/{n}")
    plist = tmp_path / "com.loopflow.daemon.plist"
    monkeypatch.setattr(cli, "_launchd_plist_path", lambda: str(plist))
    cli.main(["setup"])
    txt = plist.read_text()
    assert "/abs/bin/loopflow" in txt          # 绝对路径 console 脚本
    assert "<string>run</string>" in txt
    assert "<key>RunAtLoad</key>" in txt and "com.loopflow.daemon" in txt


def test_setup_non_darwin_prints_hint(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("LOOPFLOW_HOME", str(tmp_path))
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr(cli.shutil, "which", lambda n: None)
    cli.main(["setup"])
    out = capsys.readouterr().out
    assert "systemd" in out
    assert not (tmp_path / "com.loopflow.daemon.plist").exists()   # 非 darwin 不写 plist


def test_cli_web_wires_to_serve(monkeypatch):
    from loopflow import cli, web

    seen = {}
    monkeypatch.setattr(web, "serve",
                        lambda **kw: seen.update(kw))

    cli.main(["web", "--port", "9999", "--no-open"])

    assert seen == {"port": 9999, "open_browser": False}


def test_cli_web_defaults(monkeypatch):
    from loopflow import cli, web

    seen = {}
    monkeypatch.setattr(web, "serve", lambda **kw: seen.update(kw))

    cli.main(["web"])

    assert seen == {"port": 8787, "open_browser": True}
