# Loopflow

终端原生的 Loop 编排**协调层**。一个统一调度内核(`core` = SQLite schema + 读写函数),常驻 daemon 轮询,用 cron / 事件拉起本地 agent(Claude Code / Codex)执行固定任务,多个 Loop 经事件流转组成 Workflow。

三层调用链:L1 调用方 agent(交互态 Claude Code)→ L2 协调层(本仓库)→ L3 底层 runner agent(headless `claude -p` / `codex exec`)。

## v0 范围

`core` + `daemon` + CLI 三件,用 CLI 手动 `register_loop` 跑通自用 pipeline(分诊 → 确认 → 实现)。SDK 与 Claude Code 插件是同一内核的后续薄皮。

## 设计文档

见 Obsidian vault:`~/obsidian-knowledge/wiki/projects/loopflow/`

- `PRD.md` — 需求(四大能力、非目标、成功标准)
- `Spec.md` — 架构、数据模型、core 接口、L3 调用契约、CLI

## 状态

idea — 设计定稿,源码待 writing-plans 阶段落地。
