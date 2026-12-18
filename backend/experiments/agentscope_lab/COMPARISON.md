# AgentScope 与手写、LangGraph：一页只读工具对照

2026-12-17 复验；Python 3.14.10、AgentScope 2.0.13。三版复用 12/10 的
[共享 fixture](../fixtures/readonly_tools_v1.json)：固定问题、两项 schema、合成输出、
请求序列和最终文本，共用调查提示。模型为固定脚本，provider 请求数为 0；修正请求也由脚本给出。

| 路径 | 成功：请求/结果/函数体 | 非法后修正：请求/结果/函数体 | 决策回调：成功/修正 |
|---|---|---|---|
| 生产手写循环 | 2/2/2 | 3/3/2 | 3/4 |
| 现有 LangGraph 调查图 | 2/2/2 | 3/3/2 | 5/7 |
| AgentScope 原生 | 2/2/2 | 3/3/2 | 3/4 |
| AgentScope + 应用原始参数校验 | 2/2/2 | 3/3/2 | 3/4 |

全部通过。手写/图版每用例各保存 3 次采样；图版回调包含 planner/assessor/reporter，
与聊天模型轮数含义不同。AgentScope 原生/严格路径各保存两条主轨迹。

`read_log(0)` 的错误结果关联 `repair_log_01`，之后两条成功结果关联 `repair_log_02`、
`repair_code_03`。包装函数和函数体均只有两次合法执行；严格路径非法调用的函数体计数
为 0 → 0。四轮模型输入的累计结果数为 0、1、2、3，原生消息及 formatter 输出均按 ID 和完整正文核对。

| 关注点 | 手写循环 | LangGraph 调查图 | AgentScope 2.0.13 |
|---|---|---|---|
| 调用与反馈的载体 | assistant 调用 + tool 消息 | evidence/state | assistant Msg 中的调用/结果块；formatter 转 provider 协议 |
| 注册与分发 | 应用提供 schema 与 dispatcher | 图节点使用应用 dispatcher | Toolkit + FunctionTool；本实验显式传入共享 schema |
| 下一次决策 | 应用 append 消息并继续循环 | 节点更新、reducer 与路由 | SDK 写入上下文、按 ID 关联结果并继续循环 |
| 参数拒绝 | 共享 FixtureTools | 共享 FixtureTools | 原生先尝试修复再校验；原始参数契约由应用补充 |

原生路径拒绝 `0` 时返回 `Input validation failed ...`；严格路径由应用在修复前拒绝，
保留 fixture 的 `[错误]` 正文。`max_lines="20"` 探针中，原生路径转为整数后执行一次，
严格路径执行零次。因此原始参数策略与错误正文仍需应用定义。严格适配使用 SDK 私有扩展点，须锁版本并在升级时复验。

框架自动处理循环、分发、结果块、事件、ID 关联和格式化；应用负责工具契约、数据范围、
原始参数策略、错误正文、输出截断和验收规则。只读实验未验证生产审批、恢复、预算和副作用幂等，亦不测诊断质量、真实模型自主修正或性能排名。

本次短轨迹的完整调用记录在 `state.context`，`state.summary` 为空；实测流尾 Msg 仅含最后一轮文本。
对照禁用时间 HintBlock 注入，显式不暴露 CompressContext 工具；后者不关闭阈值触发的自动压缩。
本次结果逐字进入后续输入，提示和可见工具经断言一致，各版消息形状仍不同。

8 项检查覆盖 7 种非法参数及错配/丢失/改写/重复结果；另保存三条审计输入副本反例，
检出错 ID、原生输入漏错误、格式化输入漏错误。后端上午回归 348 passed；本轮仅更新文档和证据。
依赖独立：AgentScope 环境为 OpenAI 3.68.0、MCP 2.3.0；基线为 OpenAI 2.54.0、MCP 1.30.0、LangGraph 1.2.25。

证据：[每轮输入与来源哈希](evidence.json)、[脚本、版本及复现说明](README.md)。本地原始目录：
`eval/runs/20261217_142426_510276_agentscope_afternoon/`，保留 `baseline/`、`agentscope/`、脚本快照和完整依赖快照。

官方依据：[消息](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/message-and-event)、
[工具](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/tool/python-tool)、
[循环](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/agent/overview)。
