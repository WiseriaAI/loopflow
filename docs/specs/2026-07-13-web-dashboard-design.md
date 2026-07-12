# Web 看板 设计 Spec

> 2026-07-13 brainstorm 产出。目标不是做一个产品，是让人对「daemon 现在到底什么状态」有体感——这是当前唯一没有观测手段的东西。

## 0. 问题

`loopflow status` / `history` 能从 DB 读出事件计数和历史，但**读不出 daemon 是死是活**：三张表（`loops` / `workflows` / `events`）全是业务数据，daemon 的存活、上一轮轮询时刻，SQLite 一个字都不知道。实际情况是 launchd plist 已被停用、DB 里只有 7 条冒烟事件——项目功能齐备却从没真跑起来，根因之一就是没有观测。

## 1. 范围

**纯只读看板。** 不做 ack / replay / emit / 增删 loop——那些继续敲 CLI。零写路径 = 零误触风险 + 最小代码量。

一个新文件 `loopflow/web.py`（约 150 行）+ 一个 CLI 子命令 `loopflow web`。

## 2. 技术形态

stdlib `http.server` + 服务端拼 HTML 字符串 + 内联 CSS。**零新依赖、零 npm、零构建**，保住项目「pip install 完就能跑」的性质。只绑 `127.0.0.1:8787`（故无需认证）。

前端交互全部用原生能力：

- 事件行展开看 payload / EMIT 输出 → 原生 `<details>`，零 JS。
- 自动刷新 → 一小段 JS 每 5s `location.reload()`，**检测到任何 `<details open>` 时暂停**（否则正在读的输出会被刷没）。

除此之外没有 JavaScript。

## 3. 数据来源

### 3.1 现成的（零 schema 改动）

`loops` / `workflows` / `events` 三张表直接 SELECT：

- 四个计数：`SELECT status, count(*) FROM events GROUP BY status`
- workflow 分组 + 其下 loop：join `loops.workflow_id`
- 每个 loop 最近一次 run 的成败：`events` 里按 `loop_id` 取最新的 `exit_code`
- 最近 50 条事件：`SELECT * FROM events ORDER BY id DESC LIMIT 50`

### 3.2 心跳（新增）

新增单行表，`core.py` 里定义：

```sql
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
```

`poll_once` 每轮 UPSERT `last_poll_at = now()`。看板判定：

| 距上次心跳 | 判定 |
|---|---|
| < 3 × `POLL_INTERVAL`（默认 15s） | 健康 |
| ≥ 15s 或无记录 | **轮询停摆**（红） |

这是唯一能抓到「进程活着但轮询循环卡死」的信号——进程探测做不到。

### 3.3 进程存在性（新增）

`subprocess` 跑 `pgrep -f "loopflow run"` 拿 PID；macOS 额外读一次 `launchctl list | grep loopflow`。与心跳**并列显示**，于是两种故障可区分：

- 进程没了 → pgrep 空
- 进程在但卡死 → pgrep 有 PID，但心跳陈旧

## 4. 页面

两栏。左栏「系统长什么样」，右栏「刚才发生了什么」。

```
┌────────────────┬─────────────────────────────┐
│ ● daemon 健康   │ 事件历史                      │
│   心跳 3s 前     │ #7 plan-ready  done ✓ 10:32 │
│   PID 4821      │ #6 day-start   done ✓ 09:00 │
│   launchd 已加载 │ #5 __cron__hi  dead ✗ 08:15 │
├────────────────┤ #4 __cron__a   done ✓ 08:00 │
│ pending      0  │ #3 kick        done ✓ 07:41 │
│ done         7  │ #2 confirm-rdy wait ⏸ 07:30 │
│ dead         0  │ #1 hello       done ✓ 07:12 │
│ waiting      0  │                             │
├────────────────┤   └ 点开看 payload / EMIT     │
│ ▾ pipe 分诊线    │                             │
│   triage   cron │                             │
│   confirm  ⏸evt │                             │
│   impl     evt  │                             │
│ ▾ (无分组)       │                             │
│   daily    cron │                             │
└────────────────┴─────────────────────────────┘
```

- 左栏 loop 行显示：id、触发方式（cron 表达式 / 事件名）、agent、gate 标记、最近一次 run 的成败。
- 右栏 dead 事件高亮；每行 `<details>` 展开显示 payload 全文 + `output_summary`（即 agent 打印的 EMIT 行）。

### 4.1 视觉系统

Paper 文件 `Loopflow WebUI`，两块画板：`Dashboard — 健康态`（1280×860 全页）、`状态变体 — 故障态`（轮询停摆 / 未运行 / 死信行）。写 CSS 时以画板取值为准。

配色取自 **maritime**（海雾灰 × 深海军蓝）。选它是因为航海信号灯天然给出语义色——右舷绿 / 左舷红 / 钠灯琥珀，三种状态色和底色出自同一场景，不像贴上去的。

| CSS 变量 | 值 | 用途 |
|---|---|---|
| `--color-bg` | `#EEF1F3` | 页底 |
| `--color-surface` | `#FFFFFF` | 面板 / 展开态行 |
| `--color-ink` | `#0B1B2B` | 主文字 |
| `--color-muted` | `#6B7C8C` | 次要文字、列头 |
| `--color-line` | `#D3DAE0` | 分隔线（行分隔用更浅的 `#E7EBEE`） |
| `--color-accent` | `#1B4F8A` | workflow 名、EMIT 块左边框、命令文本 |
| `--color-ok` | `#0F8A5F` | 健康 / done |
| `--color-dead` | `#C2382F` | 轮询停摆 / 未运行 / dead（行底 `#FCF1F0`） |
| `--color-wait` | `#C78A16` | waiting_human（行底 `#FDF8EE`，文字用更深的 `#8A5F0A` 保对比度） |

字型：**Inter** 做界面（28/600 wordmark，22/600 状态词与计数，13/500 行文，11px 全大写 + 0.1em 字距做分区标签），**JetBrains Mono** 做所有需要逐字读的标识符——事件 id、事件类型、cron 表达式、payload、EMIT 输出。比例字体会让人看错 cron 表达式。

三个语义色**只出现在状态上**，别处不用；结构性强调统一走海军蓝。

## 5. 测试

- `tests/test_web.py` — 起 handler 打一次首页，断言页面含已注册 loop 的 id、事件计数、心跳状态文案。
- `tests/test_core.py` — 补心跳读写函数单测。
- `./scripts/regression.sh` 全绿。

## 6. 明确不做（YAGNI）

| 砍掉 | 理由 / 何时加 |
|---|---|
| **run 耗时** | `events` 无起止时间列，要加 DDL。等真的想优化耗时再说 |
| **因果链泳道图** | 需 `causation_id` / `correlation_id`，`generic-architecture-impl.md` 已列为触发式项 |
| **过滤 / 搜索** | 50 行以内用不着 |
| **认证** | 只绑 127.0.0.1 |
| **实时推送（SSE/WS）** | 5s 轮询刷新对单人看板足够 |
| **写操作（ack/replay/emit）** | 见 §1。CLI 已覆盖 |

## 相关链接

- [`CONTEXT.md`](../../CONTEXT.md) — 词汇表（Loop / 事件 / Workflow / Daemon 等）
- [`docs/specs/generic-architecture-impl.md`](./generic-architecture-impl.md) — 因果链等触发式项的出处
- [`docs/acceptance-manual.md`](../acceptance-manual.md) — 实盘验收清单（本看板服务于其中未勾项）
