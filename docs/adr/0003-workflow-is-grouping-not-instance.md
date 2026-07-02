# Workflow 指 Loop 的命名分组，流程实例不设实体

多数 workflow 引擎里 workflow 指「有始有终的一趟流程实例」，loopflow 相反：Workflow 是一组 Loop 的命名归组（观测单位，持续存在、无界），即 workflows 表 + `loops.workflow_id` 的现状含义。「一趟流程」（如「处理 issue #42 的那一趟」）不设第二个实体——它的身份天然由事件因果链承担（根事件 id 即该趟的标识）。将来的编排控制语义（暂停一趟、追踪一趟、终止一趟）是因果链上的操作，从需求出现时长出，不预先建模。
