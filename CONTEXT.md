# Loopflow

单机 agent loop 协调层：把「事件驱动的 agent 调用」编排成可持续运行的 loop 网络。核心只有三件事：Loop、以事件驱动为核心的任务和状态流转、由前两者组合出的 Workflow。

## Language

**事件（Event）**:
投递进系统并被记录的一条消息。投递者有三类：系统外（人 / webhook / `loopflow emit`）、时钟（cron 到点）、上游 Loop（agent 的 EMIT 输出）——定义不区分来源。时间事件语义为「错过不补」：事件是事实的记录，不是义务清单。
_Avoid_: 输入、消息、任务

**Loop**:
一条持久的订阅规则：「当某事件（或 cron 时点）发生时，用某 agent 跑某 prompt」。Loop 之「循环」来自订阅的持续性，每次触发是一次 Run。消费语义为点对点：一个事件恰好被一个 Loop 消费，fan-out 由生产方显式发多条事件（见 ADR-0001）。
_Avoid_: 订阅者、consumer、worker

**Run（执行）**:
一个事件被其订阅 Loop 消费的那一次 agent 执行。不是独立实体——记录（最近一次的 exit_code 与产出）寄存在事件上；「状态流转」指事件的消费状态机，而非某个任务对象的状态。
_Avoid_: 任务、job

**Workflow**:
一组 Loop 的命名归组，观测单位；持续存在、无界。不指「有始有终的一趟流程」——那是流程实例，不设实体，由事件因果链（根事件 id）标识（见 ADR-0003）。
_Avoid_: 流程（指一趟时）、pipeline、DAG

**EMIT**:
Loop 间事件流转的唯一规范通道：agent 在 stdout 打印 `EMIT <事件名> [payload]`，由 daemon 抓取转为新事件（见 ADR-0002）。MCP / CLI 的 `emit_event` 不是 Loop 间通道，是系统外投递者的入口。
_Avoid_: 发事件（指 Loop 间时）、publish

**Gate**:
需要人工放行的 Loop：其事件在执行前挂起，等 ack。ack 是人的放行动作。
_Avoid_: 审批、approval

**死信（Dead-letter）**:
重试超限的事件，不再触发，等人工 replay。毒丸逃生舱。
_Avoid_: 失败事件、error queue

**Daemon**:
唯一执行 Loop 的常驻进程，兼唯一路由器——所有事件消费、agent 拉起、EMIT 抓取都经过它。
_Avoid_: worker、scheduler

**Agent adapter**:
命令模板（`{prompt}` 插值、必须 headless 免授权），loopflow 与具体 agent 的唯一耦合点。
_Avoid_: agent 配置、runner
