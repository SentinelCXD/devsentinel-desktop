# AgentScope 与手写、LangGraph：一页只读工具对照

2026-12-12，Python 3.14.10、AgentScope 2.0.13。复用 12/10 的
[`readonly_tools_v1.json`](../fixtures/readonly_tools_v1.json)：问题、两项 schema、
合成输出、请求序列、最终文本不变，三个适配器共用调查提示。模型为固定脚本，
没有 provider 请求；修正请求也由脚本给出，不代表真实模型的自主修正或诊断质量。

| 路径 | 成功：请求/结果/函数体 | 非法后修正：请求/结果/函数体 | 决策回调：成功/修正 |
|---|---|---|---|
| 生产手写循环 | 2/2/2 | 3/3/2 | 3/4 |
| 现有 LangGraph 调查图 | 2/2/2 | 3/3/2 | 5/7 |
| AgentScope 原生 | 2/2/2 | 3/3/2 | 3/4 |
| AgentScope + 应用原始参数校验 | 2/2/2 | 3/3/2 | 3/4 |

全部主用例通过。图版回调包含 planner/assessor/reporter，与聊天模型轮数含义不同。
原生 AgentScope 的 `max_lines=0` 由框架拒绝，包装函数未进入；框架返回
`Input validation failed ... 0 is less than the minimum of 1`。严格路径在修复前拒绝，
返回 fixture 原文 `[错误] read_log.max_lines 必须为 1 到 50 的整数；本次未执行工具函数。`
两者的错误均关联 `repair_log_01`，并出现在第二次模型请求的原生消息和格式化请求中。

| 关注点 | 手写循环 | LangGraph 调查图 | AgentScope 2.0.13 |
|---|---|---|---|
| 调用与反馈的载体 | assistant 调用 + tool 消息 | evidence/state | assistant Msg 中的 ToolCallBlock/ToolResultBlock；formatter 转 provider 协议 |
| 注册与分发 | 应用提供 schema 与 dispatcher | 图节点使用应用 dispatcher | Toolkit + FunctionTool；本实验显式传入共享 schema |
| 下一次决策 | 应用 append 消息并继续循环 | 节点更新、reducer 与路由 | SDK 写入上下文、按 ID 关联结果并继续循环 |
| 参数拒绝 | 共享 FixtureTools | 共享 FixtureTools | 原生先尝试修复，再做 schema 校验；严格原始参数契约由应用补充 |

变式 `max_lines="20"`：原生框架转换成整数 20 后实际执行一次，严格路径执行零次。
所以“框架有 schema 校验”不能替代“原始请求必须符合 schema”的应用要求。
严格适配复用共享校验与输出，使用两个 SDK 私有扩展点；锁版本并保留升级检查。

框架自动提供循环、工具解析与分发、结构化结果、事件流、ID 关联和 provider 格式化。
应用仍需定义工具契约、数据访问边界、原始参数策略、统一错误正文、输出截断和验证口径。
本实验仅允许两个合成只读函数；生产审批、权限、恢复、预算语义与副作用幂等需另行验证。

消息细节：完整调用轨迹在 `state.context` 的 assistant Msg 中；这个版本流尾返回的
最终 Msg 仅含最后一轮文本，不能仅检查该对象判定工具记录丢失。正式对照显式关闭
默认时间 HintBlock 和 CompressContext 工具，确保提示和可见工具一致；消息形状仍不同。

证据：[摘录与来源哈希](evidence.json)、[脚本与复现说明](README.md)。8 项离线检查通过，
包含 7 种非法参数以及错配 ID、丢失/改写/重复错误、formatter 漏结果反例；后端 238 passed。
AgentScope 环境为 OpenAI SDK 3.68.0、MCP 2.3.0、json-repair 0.64.10；基线为 OpenAI
SDK 2.54.0、MCP 1.30.0、LangGraph 1.2.25。SDK 版本不同但模型边界均替换为固定响应，
不做真实模型延迟、成本或框架性能排名。依赖分别安装，完整快照见 requirements.lock.txt。

官方依据：[消息](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/message-and-event)、
[工具](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/tool/python-tool)、
[循环](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/agent/overview)。
