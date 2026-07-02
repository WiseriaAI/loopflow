# Loop 间事件流转的唯一规范通道是 stdout EMIT 行，而非 MCP emit_event

MCP server 明明暴露了 `emit_event`，headless agent 却被要求用「在 stdout 打印 `EMIT <事件名> [payload]`」发下游事件——刻意如此。原因有二：其一，stdout EMIT 行会被 daemon 存进事件的 `output_summary`，成为 Run 的 journal（崩溃重放时补发下游、不重跑 agent 的依据）；MCP 直接 emit 绕过 journal，agent 被重跑时会重复发射，幂等责任被推给 prompt。其二，EMIT 约定让 L3 agent 零集成（不需要装任何 loopflow 工具，照 prompt 打印即可）。MCP / CLI 的 `emit_event` 定位为系统外投递者（人、交互态 agent、webhook 桥）的入口，与事件定义的三类投递者对齐。若未来改用结构化通道，需同时解决 emit 的 journal 化（如 staging + Run 结束提交），是一次显式重设计。
