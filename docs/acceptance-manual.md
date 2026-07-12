# Loopflow V0 手动验收清单

自动化回归(`./scripts/regression.sh`,62 项)覆盖了 core / daemon / cli / mcp / 端到端 /

真 subprocess / CLI 入口 / MCP 真协议往返。**本清单只列自动化够不到、必须真机 / 真 agent /**

**靠时间验的部分。** 逐条勾。

> 约定:除 E(实盘)外,A–D、F 用**临时配置目录**验,不碰你日常的 `~/.loopflow`:
>
> `export LOOPFLOW_HOME=$(mktemp -d)`(每节可各起一个)。E 才用真实 `~/.loopflow`。

## 0. 基线(先确认自动化全绿)

- [x] `cd ~/repos/loopflow && ./scripts/regression.sh` → `62 passed` + `✅ 回归通过`
- [x] `loopflow setup` 跑通:打印探测到的 agent、写出 `agents.toml`,macOS 上还生成
  ```
  `~/Library/LaunchAgents/com.loopflow.daemon.plist`
  ```

---

## A. 真 L3 agent 执行 ⭐(最关键——fake `sh` agent 验不了的 headless 契约)

- [x] **真 `claude -p` 被拉起且不卡权限提示**
  ```bash
  export LOOPFLOW_HOME=$(mktemp -d)
  loopflow setup                          # 探测真 claude/codex → agents.toml
  loopflow loop add hello --trigger 'event:kick' --agent claude \
    --prompt '用一句话打个招呼,然后另起一行只打印:EMIT done ok' --workdir ~/repos/loopflow
  loopflow emit kick
  LOOPFLOW_POLL_INTERVAL=2 loopflow run &  # 起 daemon,等几秒~几十秒
  sleep 30; loopflow history hello; kill %1
  ```

  **通过**:`history` 显示 `exit_code=0`、`output_summary` 含 `EMIT done ok`。

  **失败信号**:进程卡住不返回 = 命令模板不是真 headless(缺 `-p` /

  `--dangerously-skip-permissions`),违反 L3 契约——最容易踩的坑。
- [ ] **timeout 真能杀住卡死的真 agent**:给上面 loop 加 `--timeout 30`,喂个会长时间跑的
  ```
  prompt → 到点 `exit_code=124`、daemon 没被堵住,继续处理下一个。
  ```

## B. 成本安全(毒丸不烧钱)

- [ ] **真失败 → 死信,不空转**:注册一个必然失败的真 loop(prompt 指向不存在的 repo /
  ```
  让 agent 报错),`emit` 触发 → 观察它重试 `MAX_ATTEMPTS` 次(默认 3)后进 `dead`、
  `loopflow status` 里 `dead` +1、之后不再拉起。**通过**:调用次数有限、`status` 看得到死信。
  ```
- [ ] **无自环烧钱**:逐个检查真 loop 的 prompt,确认它 EMIT 的是**下游**事件类型、
  ```
  不 EMIT 自身触发类型(README 无环告警)。跑一天看 `loopflow status` 的 `done` 增长合理
  (没有某 loop 每 5s 自触发)。
  ```

## C. daemon 常驻 / launchd 保活(macOS)

> `loopflow setup` 已生成正确 plist(绝对路径 + KeepAlive/RunAtLoad + 日志),不用再手拼。

- [x] **加载 + KeepAlive**
  ```bash
  launchctl load ~/Library/LaunchAgents/com.loopflow.daemon.plist
  launchctl list | grep loopflow          # 第一列是【数字 PID】即成功(不是 -)
  kill <那个数字 PID>                       # 注意:第二列是退出码不是 PID
  launchctl list | grep loopflow          # PID 变成新数字 = KeepAlive 自动重启 ✅
  ```

  **通过**:被杀后自动拉起;重启 / 重登后仍在。
- [x] **排错入口**:若第一列是 `-`(没起),看第二列退出码 + `cat $LOOPFLOW_HOME/daemon.err.log`。
- [x] **停用**:`launchctl unload ~/Library/LaunchAgents/com.loopflow.daemon.plist`(测完停掉,
  ```
  免得整点用真 claude 花钱)。
  ```

## D. MCP 在真 Claude Code 里用(L1 交互)

- [x] **注册后交互态 Claude 能用工具**
  ```bash
  python3.11 -m pip install -e ".[mcp]"
  claude mcp add loopflow -- python3.11 -m loopflow.mcp
  ```

  然后在交互态 Claude Code 里说:"注册一个每 6 小时的分诊 loop""现在有哪些 loop"

  "pipe 这个 workflow 跑到哪了""放行那个 gate 挂起的事件"。

  **通过**:Claude 认出 14 个工具、挑对并正确调用;改动在 `loopflow status` /

  `loopflow loop ls` 里能看到(证明与 daemon 共享同一 DB)。
  > 协议往返已自动测;这里验的是**真 Claude 认得懂工具描述、会挑对工具**——只有真人机交互能验。

## E. PRD 成功标准(真正的验收锚点 —— 需实盘)

> 用真实 `~/.loopflow`,挂真实 pipeline。

- [ ] 挂真实 pipeline(分诊 → 确认[gate] → 实现),**连续跑 ≥ 2 周**替掉现在的散装 cron + 手工
- [ ] 加一个新 Loop / 新 agent **≤ 5 分钟**(一条 `loop add` / 改 `agents.toml` 一行)
- [ ] 首次接入靠 `loopflow setup` 起步,**没手写配置**
- [ ] 出现"毒丸"issue 时不烧钱,自动进死信、`loopflow status` 可见
- [ ] 全程**纯终端**,没打开浏览器

## F. 并发眼验(可选,低优先)

- [ ] daemon 在跑的同时,另开终端 `loopflow loop add/emit/ack`、或让 MCP 里的 Claude 改 loop
  ```
  → 无报错、无锁死、数据一致(WAL + `busy_timeout` 兜底,已论证安全,这里只做一次眼验)。
  ```

---

## 刻意不自动化的边界(不是漏,是不该 / 没法)

- **连续跑 ≥2 周替换实盘** —— PRD 验收标准,靠时间 / 你,非单测(= E)
- **真 `claude`/`codex` 调用** —— 外部、烧钱、非确定性;回归里用 fake `sh` agent 代替(= A/B/D 手验)
- **launchd `launchctl load`** —— 会动系统配置,不进自动化(只测 plist 内容合法)(= C 手验)
- **跨机 / 并发竞争** —— 单机场景,WAL 正确性是 sqlite 的事(= F 眼验)

## 已知 V0 后续项(非验收失败项 —— 刻意范围,`.superpowers/sdd/progress.md` 有记录)

- 单线程串行跑 agent:长任务(实现 issue 几十分钟)会堵后续 —— 真遇到再上进程池
- 一事件配一 Loop(取首个订阅者),fan-out 用不同事件名
- 自环 / 循环 Loop 无检测 —— 靠 README 告警约束
- 不做 exactly-once / 分布式 / 鉴权 / 带写操作的 Web UI(`loopflow web` 看板本身只读,见下方 G 节)
- MCP:未发 PyPI/marketplace(测试期手动注册);写工具 except 未扩到 `sqlite3.Error`(不可达);

  remove/ack/replay 对不存在 id 返回 ok(与 CLI 同)

## G. Web 看板

- [x] `loopflow web` 开得起来,浏览器能打开 `http://127.0.0.1:8787`
- [x] **daemon 死活如实反映**:daemon 没起时显示「未运行」;`loopflow run` 起来后刷新显示「运行中」且心跳在走;Ctrl-C 停掉、等 15 秒后刷新变回「未运行」
- [ ] **长跑 agent 不误报**:给某 loop 挂一个跑 ≥ 1 分钟的真 agent,执行期间页面显示「正在执行 <loop>」而**不是**「轮询停摆」
- [x] **因果链可见**:跑通一条 A --EMIT--> B 的链,展开 A 能看到「这一趟 #A → #B」
- [ ] 死信行标红、gate 行标黄,`loopflow replay <id>` 后刷新页面状态回到 pending
- [ ] 展开某条事件明细时页面**不会**在 5 秒后自己刷掉

