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

### 3.4 因果链（新增列）

**背景**：ADR-0003 把「一趟流程」的身份押在因果链的根事件 id 上，但库里一直没有这个指针，于是「issue-482 走到哪了」在页面上是散成互不相干的几行的。

`generic-architecture-impl.md` 原把因果链列为触发式项。核代码后发现关系其实**已经隐式落库**——journal 那次改动让下游 emit 带上 `dedup_key = f"ev{父事件id}:{序号}"`（`daemon.py:46,71`），父 id 就编码在里面。但那是**为去重设计的字符串**，拿它当因果指针等于把两个无关的东西焊死：谁改了 dedup_key 格式，因果链会静默断掉且没有测试兜住。

所以走显式列。零解析、比蹭字符串还短：

```sql
ALTER TABLE events ADD COLUMN causation_id INTEGER;   -- 幂等：捕获 OperationalError 即已存在
```

- `daemon.py` 两处下游 emit 传 `causation_id=ev["id"]`。
- 根事件（cron 投递、`loopflow emit`、MCP `emit_event`）保持 `NULL` —— **`causation_id IS NULL` 即一趟流程的起点**，正是 ADR-0003 说的身份。
- 存量行 `NULL`，无需回填。

`init_schema` 用的是 `CREATE TABLE IF NOT EXISTS`，改 `SCHEMA` 常量**不会**迁移已有库——必须显式 ALTER。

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

**三个概念在页面上的落点**（依 `CONTEXT.md`，不要自创第三个列表）：

| 概念 | 页面位置 | 为什么 |
|---|---|---|
| **Workflow** | 左栏的分组标题 | 它是 Loop 的命名归组、观测单位，**不是运行实体**（ADR-0003）。给它挂「运行中 / 失败」是概念错误——它没有状态 |
| **Loop** | 分组下的行 | 持久订阅规则，本身不 running。唯一能显示的状态是派生的：最近一次 run 的成败（行首圆点） |
| **Run（执行实例）** | **没有独立列表** | Run 不是实体，记录（`exit_code` / `output_summary`）寄存在事件行上。**右栏的事件流就是 run 历史**——每条 `loop_id` 非空且状态已终结的事件行，就是一次 Run |

左栏 = 规则，右栏 = 规则被触发的每一次。故两栏，非三栏。

- 左栏 loop 行显示：id、触发方式（cron 表达式 / 事件名）、agent、gate 标记、最近一次 run 的成败。
- 右栏 dead 事件高亮；每行 `<details>` 展开显示：消费它的 loop、payload 全文、`output_summary`（agent 打印的 EMIT 行），以及**它所属那一趟流程的完整因果链**（顺 `causation_id` 上溯到根、下探到子，渲染成一行 `#127 → #128 → #129`，当前行加重）。这是「一趟流程」在页面上的唯一呈现——不做泳道图。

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
| **因果链泳道图** | 因果**数据**已在范围内（§3.4），但只渲染成展开行里的一行链。把事件流重排成按趟分组的泳道要动整个右栏布局，等你真的同时跑多趟、看串了再说 |
| **`correlation_id`** | `causation_id` 上溯到根即得一趟流程的身份，够用。等要跨趟关联（同一 issue 的多趟）再加 |
| **过滤 / 搜索** | 50 行以内用不着 |
| **认证** | 只绑 127.0.0.1 |
| **实时推送（SSE/WS）** | 5s 轮询刷新对单人看板足够 |
| **写操作（ack/replay/emit）** | 见 §1。CLI 已覆盖 |

## 相关链接

- [`CONTEXT.md`](../../CONTEXT.md) — 词汇表（Loop / 事件 / Workflow / Daemon 等）
- [`docs/specs/generic-architecture-impl.md`](./generic-architecture-impl.md) — 因果链等触发式项的出处
- [`docs/acceptance-manual.md`](../acceptance-manual.md) — 实盘验收清单（本看板服务于其中未勾项）
