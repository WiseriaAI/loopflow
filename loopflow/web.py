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
from urllib.parse import urlparse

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
    s = max(int((now - datetime.fromisoformat(iso)).total_seconds()), 0)   # 夹负:时钟回拨不该渲染成 "-30 秒前"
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

    interval = int(core.get_meta(conn, "poll_interval") or core.POLL_INTERVAL)
    stale_after = interval * STALE_FACTOR
    fresh = bool(beat) and (
        (now - datetime.fromisoformat(beat)).total_seconds()
        < stale_after)

    started = core.get_meta(conn, "started_at")
    prev = core.get_meta(conn, "prev_started_at")

    uptime = ((now - datetime.fromisoformat(started)).total_seconds()
              if started else None)
    # ponytail: 启发式 —— 上个进程活不过一个轮询周期 = 它是崩的;当前进程也还年轻 = 循环还在继续。
    # 当前进程熬过 stale_after 后告警自动消失(那就不是循环了,是一次正常重启)。
    prev_life = ((datetime.fromisoformat(started) - datetime.fromisoformat(prev)).total_seconds()
                 if started and prev else None)
    crashloop = (prev_life is not None and prev_life < stale_after
                 and uptime is not None and uptime < stale_after)

    # 顺序不可换:daemon 跑 agent 时崩掉会把 running 标记留在库里,
    # 只看 running 会误报 busy —— 所以「没进程且心跳陈旧」必须先判。
    # crashloop 必须排在 busy/ok 之前 —— 崩溃循环里心跳是新鲜的,不然会被 ok 吃掉。
    if not fresh and not pid:
        state, label = "down", "未运行"
    elif crashloop:
        state, label = "crashloop", "崩溃重启中"
    elif running:
        state, label = "busy", f"正在执行 {running}"
    elif fresh:
        state, label = "ok", "运行中"
    else:
        state, label = "stalled", "轮询停摆"

    return {"state": state, "label": label,
            "beat": beat, "beat_ago": _ago(beat, now),
            "pid": pid, "launchd": launchd,
            "running": running, "running_ago": _ago(since, now),
            "uptime": _ago(started, now)}


CSS = """
:root{
  --bg:#EEF1F3; --surface:#FFFFFF; --ink:#0B1B2B; --muted:#6B7C8C;
  --line:#D3DAE0; --row:#E7EBEE; --accent:#1B4F8A;
  --ok:#0F8A5F; --dead:#C2382F; --wait:#C78A16;
  --ui:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--ink);font:400 13px/1.5 var(--ui)}
code,.mono{font-family:var(--mono)}
header{display:flex;align-items:baseline;justify-content:space-between;
  padding:28px 32px 20px;border-bottom:1px solid var(--line)}
header h1{font-size:28px;font-weight:600;letter-spacing:-.02em}
.sub{font-family:var(--mono);font-size:12px;color:var(--muted)}
.body{display:flex;align-items:stretch;min-height:calc(100vh - 90px)}
.left{width:380px;flex-shrink:0;padding:24px 28px 24px 32px;
  border-right:1px solid var(--line);display:flex;flex-direction:column;gap:28px}
.right{flex:1;padding:24px 32px 24px 28px;display:flex;flex-direction:column;gap:14px}
.lbl{font-size:11px;font-weight:600;letter-spacing:.1em;color:var(--muted)}
.state{display:flex;align-items:center;gap:10px;margin:14px 0}
.state b{font-size:22px;font-weight:600;letter-spacing:-.01em}
.dot{width:9px;height:9px;border-radius:99px;flex-shrink:0}
.dot.sm{width:7px;height:7px}
.ok{background:var(--ok)} .dead{background:var(--dead)}
.wait{background:var(--wait)} .idle{background:var(--line)} .busy{background:var(--accent)}
.t-ok{color:var(--ok)} .t-dead{color:var(--dead)}
.t-wait{color:#8A5F0A} .t-busy{color:var(--accent)} .t-muted{color:var(--muted)}
.kv{display:flex;gap:12px;align-items:baseline;margin-bottom:7px}
.kv span:first-child{width:56px;flex-shrink:0;font-size:12px;color:var(--muted)}
.counts{display:flex}
.counts div{flex:1}
.counts b{display:block;font-family:var(--mono);font-size:22px;font-weight:500}
.counts span{font-size:11px;font-weight:500;color:var(--muted)}
.wf{margin-bottom:20px}
.wf>h3{font-size:13px;font-weight:600;color:var(--accent);display:inline}
.wf>.n{font-size:12px;color:var(--muted);margin-left:8px}
.loops{border-left:2px solid var(--line);padding-left:12px;margin-top:10px}
.loop{display:flex;gap:9px;margin-bottom:12px}
.loop .dot{margin-top:5px}
.loop .b{flex:1}
.loop .r1{display:flex;justify-content:space-between;align-items:baseline}
.loop .id{font-family:var(--mono);font-size:13px;font-weight:500}
.loop .ag{font-size:11px;color:var(--muted)}
.loop .tr{font-family:var(--mono);font-size:11px;color:var(--muted);margin-top:3px}
.gate{padding:1px 5px;margin-left:7px;border-radius:3px;background:#F6EAD2;
  font-size:10px;font-weight:600;letter-spacing:.04em;color:#8A5F0A}
table{width:100%;border-collapse:collapse}
th{text-align:left;font-size:11px;font-weight:500;color:var(--muted);
  padding:0 8px 8px;border-bottom:1px solid var(--line)}
th.r,td.r{text-align:right}
tbody tr{border-bottom:1px solid var(--row)}
tr.s-dead{background:#FCF1F0}
tr.s-waiting_human{background:#FDF8EE}
td{padding:11px 8px;vertical-align:middle}
td.id,td.exit,td.t{font-family:var(--mono);font-size:12px;color:var(--muted)}
td.ty{font-family:var(--mono);font-size:13px;font-weight:500}
td.pl{font-family:var(--mono);font-size:12px;color:var(--muted)}
td.st{font-size:12px;font-weight:500}
summary{cursor:pointer;list-style:none;font-size:11px;color:var(--accent)}
summary::-webkit-details-marker{display:none}
.detail{padding:2px 8px 16px 71px;background:var(--surface)}
.detail .kv span:first-child{width:64px;font-size:11px;font-weight:500}
.emit{padding:10px 12px;background:#F3F6F8;border-left:2px solid var(--accent);
  border-radius:0 4px 4px 0;font-family:var(--mono);font-size:12px;white-space:pre-wrap}
.chip{padding:2px 7px;border-radius:4px;background:#EDF1F5;
  font-family:var(--mono);font-size:12px}
.chip.me{background:var(--accent);color:#fff;font-weight:500}
.empty{color:var(--muted);font-size:12px;padding:16px 8px}
"""

# 展开着 <details> 时暂停刷新 —— 否则你正读 EMIT 输出,5 秒后它自己收起来了
JS = """
setInterval(() => {
  if (!document.querySelector('details[open]')) location.reload();
}, 5000);
"""


def _e(v):
    """转义 —— payload / EMIT 输出都是 agent 吐的自由文本,直接插会破页面。"""
    return html.escape(str(v)) if v is not None else ""


_DOT = {"done": "ok", "dead": "dead", "waiting_human": "wait", "pending": "idle"}
_ST_TEXT = {"done": ("done", "t-ok"), "dead": ("dead", "t-dead"),
            "waiting_human": ("等待 ack", "t-wait"), "pending": ("pending", "t-muted")}

_CHAIN_MAX = 20                              # 一行最多铺这么多 chip


def _clip_chain(chain, focus_id):
    """长链只铺首尾 + 本条附近。返回 (要渲染的项, 省略条数);None 项 = 省略号。

    不截断的话每个可展开行都把整条链铺一遍 —— 一条 runaway loop(v0 无环检测,
    见 CLAUDE.md)攒出的 2 万节点链会让单次渲染吐 63MB、耗时 8.6s,越过页面
    自己 5s 的刷新预算。何况没人读得下 2000 个 chip:链太长时它早就不提供信息了。
    """
    if len(chain) <= _CHAIN_MAX:
        return list(chain), 0

    keep = {chain[i]["id"] for i in (0, 1, 2, -3, -2, -1)}
    focus = next(i for i, r in enumerate(chain) if r["id"] == focus_id)
    keep |= {chain[i]["id"] for i in range(max(0, focus - 2),
                                           min(len(chain), focus + 3))}

    out, gap = [], False
    for r in chain:
        if r["id"] in keep:
            out.append(r)
            gap = False
        elif not gap:
            out.append(None)                 # 省略号占位;连续省略只放一个
            gap = True
    return out, len(chain) - sum(1 for r in out if r is not None)


def _render_health(h):
    rows = [("心跳", h["beat_ago"] or "无记录", "t-dead" if h["state"] in
             ("stalled", "down") else "")]
    if h["uptime"]:
        rows.append(("启动", h["uptime"], "t-dead" if h["state"] == "crashloop" else ""))
    rows.append(("进程", f"PID {h['pid']}" if h["pid"] else "未找到",
                 "" if h["pid"] else "t-dead"))
    if h["launchd"] is not None:
        rows.append(("launchd", "已加载" if h["launchd"] else "未加载",
                     "" if h["launchd"] else "t-dead"))
    if h["running"]:
        rows.insert(0, ("已执行", h["running_ago"] or "—", "t-busy"))

    kv = "".join(
        f'<div class="kv"><span>{_e(k)}</span>'
        f'<span class="mono {cls}">{_e(v)}</span></div>'
        for k, v, cls in rows)
    tone = {"ok": "ok", "busy": "busy", "stalled": "dead", "down": "dead",
            "crashloop": "dead"}[h["state"]]
    hint = ('<div style="color:var(--muted);font-size:12px;margin-top:4px">'
            '看 daemon.err.log —— agent 起不动 / 配置错了都会导致这个'
            '（$LOOPFLOW_HOME/daemon.err.log）</div>'
            if h["state"] == "crashloop" else "")
    return (f'<div class="lbl">DAEMON</div>'
            f'<div class="state"><i class="dot {tone}"></i>'
            f'<b class="t-{tone}">{_e(h["label"])}</b></div>{kv}{hint}')


def _render_counts(st):
    cells = ""
    for k in ("pending", "done", "dead", "waiting_human"):
        n = st[k]
        cls = ""
        if k == "dead" and n:
            cls = "t-dead"
        elif k == "waiting_human" and n:
            cls = "t-wait"
        elif not n:
            cls = "t-muted"
        label = "waiting" if k == "waiting_human" else k
        cells += (f'<div><b class="{cls}">{n}</b>'
                  f'<span class="{cls}">{label}</span></div>')
    return f'<div class="lbl">事件</div><div class="counts">{cells}</div>'


def _render_loop(conn, loop):
    last = conn.execute(
        "SELECT exit_code FROM events WHERE loop_id=? ORDER BY id DESC LIMIT 1",
        (loop["id"],)).fetchone()
    if last is None:
        tone = "idle"                       # 还没跑过
    elif last["exit_code"] is None:
        tone = "idle"                       # replay 过/尚未执行 —— 不是失败
    else:
        tone = "ok" if last["exit_code"] == 0 else "dead"
    trigger = ("cron " + loop["trigger_value"] if loop["trigger_type"] == "cron"
               else "event:" + loop["trigger_value"])
    gate = '<span class="gate">GATE</span>' if loop["gate"] else ""
    return (f'<div class="loop"><i class="dot sm {tone}"></i><div class="b">'
            f'<div class="r1"><div><span class="id">{_e(loop["id"])}</span>{gate}</div>'
            f'<span class="ag">{_e(loop["agent"])}</span></div>'
            f'<div class="tr">{_e(trigger)}</div></div></div>')


def _render_topology(conn):
    loops = core.list_loops(conn)
    workflows = core.list_workflows(conn)
    if not loops and not workflows:
        return ('<div class="lbl">WORKFLOW · LOOP</div>'
                '<div class="empty">还没有 loop —— '
                '<code>loopflow loop add ...</code></div>')

    # 先用 workflow 播种(哪怕它还没挂任何 loop),loop 再各自归位 ——
    # 否则刚建好还没挂 loop 的 workflow 完全不可见,像是创建失败了
    groups = {w["id"]: [] for w in workflows}   # workflow_id(None=未分组) → [loop]
    for l in loops:
        groups.setdefault(l["workflow_id"], []).append(l)
    names = {w["id"]: w["name"] for w in workflows}

    out = '<div class="lbl">WORKFLOW · LOOP</div>'
    for wf_id, ls in sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0])):
        # Workflow 是分组不是运行实体(ADR-0003) —— 故此处只有名字,没有状态
        if wf_id is None:
            head = '<h3 class="t-muted">未分组</h3>'
        else:
            head = f'<h3>{_e(wf_id)}</h3>'
            if names.get(wf_id):
                head += f'<span class="n">{_e(names[wf_id])}</span>'
        rows = "".join(_render_loop(conn, l) for l in ls)
        out += (f'<div class="wf">{head}<span class="n">{len(ls)} loops</span>'
                f'<div class="loops">{rows}</div></div>')
    return out


def _chain_cached(conn, event_id, cache):
    """同一趟的 50 行只走一遍因果图。

    不 memo 的话:一条 runaway loop 攒出的长链(CLAUDE.md 记着 v0 无环检测,
    自环 Loop 每 5s 拉起一次永不停止)会让每次刷页发几十万条 SQL、耗时数秒 ——
    单线程 server 上,看板恰好在你最需要它的时候卡死。
    """
    if event_id in cache:
        return cache[event_id]
    chain = core.event_chain(conn, event_id)
    for r in chain:
        cache[r["id"]] = chain      # 一趟里的每个节点都指向同一条链
    return chain


def _render_chain(conn, ev, cache):
    chain = _chain_cached(conn, ev["id"], cache)
    if len(chain) < 2:
        return ('<div class="kv"><span>这一趟</span>'
                '<span class="t-muted">只有本条 —— 没有上下游</span></div>')

    items, omitted = _clip_chain(chain, ev["id"])
    parts = []
    prev = None
    for r in items:
        if parts:
            # 只有后一项确实是前一项的孩子才画 → ;fan-out 出的兄弟(同父不同子)
            # 画成一条直线是在撒谎 —— 中性的 · 表示"同一趟,但不是承接关系"
            causal = (r is not None and prev is not None
                      and r["causation_id"] == prev["id"])
            parts.append(' <span class="t-muted">→</span> ' if causal
                         else ' <span class="t-muted">·</span> ')
        parts.append('<span class="t-muted">…</span>' if r is None else
                     f'<span class="chip{" me" if r["id"] == ev["id"] else ""}">#{r["id"]}</span>')
        prev = r
    chips = "".join(parts)
    note = (f' <span class="t-muted">（共 {len(chain)} 条,省略 {omitted}）</span>'
            if omitted else "")
    return (f'<div class="kv"><span>这一趟</span><span>{chips}{note}</span></div>'
            f'<div class="kv"><span>根事件</span>'
            f'<span class="mono t-muted">#{chain[0]["id"]}</span></div>')


def _render_events(conn):
    evs = core.query_history(conn, limit=50)
    if not evs:
        return ('<div class="lbl">事件流</div>'
                '<div class="empty">还没有事件 —— daemon 起来后 cron 到点会自动投递,'
                '或 <code>loopflow emit &lt;type&gt;</code> 手动注入</div>')

    cache = {}                       # 根事件 → 链;50 行同属一趟时只走一遍图
    rows = ""
    for ev in evs:
        st = ev["status"]
        text, cls = _ST_TEXT.get(st, (st, ""))
        if st == "dead":
            text = f"dead · {ev['attempts']}/{core.MAX_ATTEMPTS} 次"
        emit = (f'<div class="kv"><span>EMIT</span>'
                f'<div class="emit">{_e(ev["output_summary"])}</div></div>'
                if ev["output_summary"] else "")
        rows += f"""<tr class="s-{_e(st)}">
<td><i class="dot sm {_DOT.get(st, 'idle')}"></i></td>
<td class="id">{ev['id']}</td>
<td class="ty">{_e(ev['type'])}</td>
<td class="pl">{_e(ev['payload']) or '—'}</td>
<td class="st {cls}">{_e(text)}</td>
<td class="exit">{ev['exit_code'] if ev['exit_code'] is not None else '—'}</td>
<td class="t r">{_e(ev['created_at'][11:16])}</td>
</tr>
<tr><td colspan="7" style="padding:0"><details><summary style="padding:0 8px 8px 71px">
展开 payload / EMIT / 因果链</summary><div class="detail">
<div class="kv"><span>消费 loop</span><span class="mono">{_e(ev['loop_id']) or '—'}</span></div>
<div class="kv"><span>payload</span><span class="mono t-muted">{_e(ev['payload']) or '（空）'}</span></div>
{emit}{_render_chain(conn, ev, cache)}
</div></details></td></tr>"""

    return f"""<div class="lbl">事件流</div>
<table><thead><tr><th></th><th>#</th><th>事件类型</th><th>payload</th>
<th>状态</th><th>exit</th><th class="r">时间</th></tr></thead>
<tbody>{rows}</tbody></table>"""


def _db_path(conn):
    """从 conn 自己问出库路径 —— 不读环境变量,否则页面会显示一个它没在渲染的库。"""
    for _, name, file in conn.execute("PRAGMA database_list").fetchall():
        if name == "main":
            return file or "(内存库)"
    return "?"


def render_page(conn, now=None, probe=None):
    h = health(conn, now=now, probe=probe)
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>loopflow</title><style>{CSS}</style></head><body>
<header><div><h1>loopflow</h1> <span class="sub">{_e(_db_path(conn))}</span></div>
<span class="sub">每 5 秒自动刷新（展开时暂停）</span></header>
<div class="body">
<div class="left">
  <div>{_render_health(h)}</div>
  <div>{_render_counts(core.status(conn))}</div>
  <div>{_render_topology(conn)}</div>
</div>
<div class="right">{_render_events(conn)}</div>
</div>
<script>{JS}</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path   # 剥掉 query string —— "/?x=1" 也是首页
        if path not in ("/", "/index.html"):
            self.send_error(404)
            return
        # 每次请求开一条新连接(sqlite3 连接不跨线程),用 closing 关掉。
        # 注意:`with sqlite3.connect(...)` 只提交事务、**不关连接** —— 看板每 5s 刷一次,
        # 不关就是 FD 泄漏(MCP 当初踩过同一个坑,见 CLAUDE.md)。
        with closing(core.connect(core.db_path())) as conn:
            body = render_page(conn).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass                                # 别把每次自动刷新都刷进终端


def serve(port=8787, open_browser=True):
    url = f"http://127.0.0.1:{port}"
    try:
        httpd = HTTPServer(("127.0.0.1", port), Handler)   # 只绑本机 —— 故无需认证
    except OSError as e:
        raise SystemExit(f"端口 {port} 起不来({e})—— 换一个:loopflow web --port {port + 1}")
    print(f"loopflow 看板: {url}   （Ctrl-C 停）")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停了。")
