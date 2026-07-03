# 通用架构 实施 Spec

> **2026-07-03 收敛**：经 grill 会话，概念模型的权威在——词汇表 [`CONTEXT.md`](../../CONTEXT.md)（事件 / Loop / Run / Workflow / EMIT 等 9 词条）+ 三条 ADR（[0001 点对点消费](../adr/0001-point-to-point-event-consumption.md)、[0002 stdout EMIT 唯一规范通道](../adr/0002-stdout-emit-as-canonical-channel.md)、[0003 Workflow 指分组不指实例](../adr/0003-workflow-is-grouping-not-instance.md)）。本页据此收敛：**主心骨是三点核心，不是四层**——愿景文档（obsidian `wiki/projects/loopflow/通用架构.md`）的 L0–L3 降为「某一点需要变硬时的质量参考」。

## 0. 概念模型（主心骨）

核心只有三点，其他都是长出来的：

1. **Loop** — 持久的订阅规则（事件/cron → agent + prompt）
2. **事件驱动的状态流转** — 事件是唯一介质；统一定义（三类投递者：系统外 / 时钟 / 上游 Loop 的 EMIT），错过不补，点对点消费（一事件恰好一 Loop，fan-out 由生产方发多条）
3. **Workflow 编排** — Workflow = Loop 的命名分组（观测单位）；「一趟流程实例」不设实体，由因果链（根事件 id）标识

已明确砍掉的过设计：**consumer offset**（点对点语义下状态长在事件行上概念自洽，无 per-consumer 状态可言）、**envelope schema 版本**（payload 是自由文本，无 schema 可版本化）。

## 1. 现在做：journal 修复（唯一行动项）

**这不是「长出来的功能」，是第 2 点的正确性 bug**：daemon 崩溃在 `record_run` 与 `mark done` 之间（或 emit 循环中途），重启后 agent 整个重拉、下游事件重复发射——agent 的副作用执行两遍。

关键事实：journal 数据已全部落库——`record_run` 在 mark done 之前就写了 `exit_code` + EMIT 行（`output_summary` 存的就是 `grep_emit` 结果，`parse_emits` 直接可吃）。**零 DDL**，只改消费端，约 30 行：

### 1.1 下游 emit 全部带 dedup_key（幂等重放的前提）

```python
for i, (etype, payload) in enumerate(core.parse_emits(out)):
    core.emit_event(conn, etype, payload=payload,
                    dedup_key=f"ev{ev['id']}:{i}")   # 重放时 UNIQUE 挡重复
```

### 1.2 journal 命中跳过——置于每个事件处理的最前（拓扑匹配 `_match_loop` 之前）

```python
for ev in pending:
    if ev["exit_code"] == 0 and ev["loop_id"]:
        # 既往已成功执行:补发下游 + 标 done,不重跑 agent
        # 输入换 ev["output_summary"](= grep_emit 存的 EMIT 行,parse_emits 可吃)
        ...同 1.1 的 emit 循环...
        core.mark(conn, ev["id"], "done")
        continue
    loop = _match_loop(conn, ev)   # 之后才做拓扑匹配 / attempts / gate
    ...
```

失败事件（exit_code 非零）不算命中——重试语义就是要重拉 agent，不变；首跑事件 `exit_code` 为 NULL（`None == 0` 为假）也不命中。

**放置于拓扑匹配之前**（最终 review 收敛，非最初的「gate 后」）：一个已完成 run 的收尾只读 `ev`、与当前 loop 是否还存在/是否 gated 无关。若放在 `_match_loop` 之后，崩溃窗口内 loop 被删会走 `loop is None → done` 丢下游，被换成 gated loop 会把已跑完的 run 重挂 `waiting_human`。提前即消除这一拓扑依赖，并顺带补掉一个 pre-fix 的下游丢失缺陷。

这一步同时兑现 ADR-0002 的依据：stdout EMIT 因为可被 journal 才是唯一规范通道；MCP `emit_event` 是系统外入口，L3 prompt 不该用。

### 1.3 replay 语义修正（必须，否则 journal 让 replay 变 no-op）

replay = 声明「真重跑 agent」，需清 journal 字段：

```python
def replay(conn, event_id):
    conn.execute("UPDATE events SET status='pending', attempts=0, "
                 "exit_code=NULL, output_summary=NULL WHERE id=?", (event_id,))
```

真重跑后的下游 emit 撞旧 dedup_key 被去重——这是对的（下游只该发生一次）；连下游都要重发时，replay 下游事件本身。

### 1.4 验收

1. **崩溃不重拉**：注入 run 桩，首轮完成 `record_run` 后模拟崩溃（不 mark）；第二轮 `poll_once` 断言 agent 桩不被调用、事件 done、下游恰好一份。
2. **emit 中途崩溃**：首轮 emit 两条中一条后崩；重放后两条都在且无重复。
3. **replay 真重跑**：replay 后 agent 桩被再次调用。
4. **拓扑无关收尾**：journaled 事件的 loop 在崩溃窗口内被删，重跑仍补发下游 + 标 done（不因 loop 消失丢下游）。
5. **replay 下游 dedup**：replay 上游→真重跑 agent 再 emit 同行，下游因撞旧 dedup_key 仍只一条。
6. `./scripts/regression.sh` 全绿。

## 2. 触发式清单（不排期,需求出现才做）

| 项 | 触发条件 | 备注 |
|----|----------|------|
| **因果链两列**（`causation_id` / `correlation_id`） | 第一次调试多跳链路调到疼，或要操作「一趟流程」时 | 推迟零成本（一次幂等 ALTER TABLE）。ADR-0003 把流程实例身份押在因果链上，这是它将来的主要理由。下游 emit 届时补传两参即可 |
| **trace 观测薄皮**（`loopflow trace <event_id>` 一条 SQL 看整链） | 随因果链一起 | CLI + MCP 各包一层 |
| **流程实例控制**（暂停 / 追踪 / 终止一趟） | 第一次真的想暂停某一趟时 | 是因果链上的操作，不设实体（ADR-0003）；依赖因果链两列 |
| **广播消费**（一事件多订阅者） | fan-out 用事件名不够用时 | 是**概念升级**而非补课：需推翻 ADR-0001、引入 per-consumer 状态（offset 那套那时才有资格回来） |

## 3. 决策记录

概念决策的权威：[`CONTEXT.md`](../../CONTEXT.md) + [`docs/adr/`](../adr/)。本页只记实施取舍：

| 决策 | 立场 |
|------|------|
| 先做哪个 | 只做 journal 修复（正确性 bug，~30 行、零 DDL）；其余全部触发式 |
| 因果链 | 从「现在做」降为触发式——属可观测性改善，非正确性 |
| consumer offset | 过设计，砍掉（非「推迟」）；广播需求出现时作为概念升级重新评估 |
| journal 命中判据 | `exit_code == 0`（既往成功）；失败重试仍重拉 agent——编排 effectively-once + agent 步 at-least-once |
| replay | = 清 journal + 重置 status（真重跑）；journal 命中 = 补发编排（fast path） |

## 相关链接

- [`CONTEXT.md`](../../CONTEXT.md) / [`docs/adr/`](../adr/) — 概念模型与决策的权威
- obsidian `wiki/projects/loopflow/通用架构.md` — 愿景 / 质量参考（L0–L3）
- obsidian `wiki/projects/loopflow/Spec.md` — v0 自用最小实现
