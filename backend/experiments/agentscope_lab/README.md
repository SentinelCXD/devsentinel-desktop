# AgentScope 2.0.13 消息与只读工具实验

本目录用于独立实验。官方稳定版为 AgentScope 2.0.13；1.x 的 `ReActAgent`、
`register_tool_function` 示例不能直接套用。采用 2.0.13 的 `Agent`、`UserMsg`、
`Toolkit` 与 `reply_stream` 入口。

方法、实测结果与框架分工见 [一页对照](COMPARISON.md)，可分享的轨迹摘录见
[evidence.json](evidence.json)，完整依赖快照见 [requirements.lock.txt](requirements.lock.txt)。

## 环境与最小消息示例

从 `backend` 执行：

```bash
.venv/bin/python -m venv experiments/agentscope_lab/.venv
experiments/agentscope_lab/.venv/bin/python -m pip install -r experiments/agentscope_lab/requirements.lock.txt
experiments/agentscope_lab/.venv/bin/python -m experiments.agentscope_lab.quickstart
```

AgentScope 2.0.13 依赖 `mcp>=2`，本项目后端依赖 `mcp>=1,<2`，所以必须分别安装。
目录内的 `.venv/` 和运行产物 `eval/runs/` 均被现有忽略规则排除。

如果 VS Code 或 Cursor 提示无法解析 `agentscope.agent`，打开命令面板，选择
`Python: Select Interpreter` → `Enter interpreter path...`，指定本目录的 `.venv/bin/python`。
同时编辑后端时，可以在单独窗口打开 `experiments/agentscope_lab`，为该窗口选择实验解释器。
从 `backend` 运行下面的命令可以单独确认导入是否成功。

```bash
experiments/agentscope_lab/.venv/bin/python -c 'from agentscope.agent import Agent; print(Agent)'
```

`quickstart.py` 是官方最小例子的离线适配：保留真实 Agent、消息、formatter 和事件流，
在 `_call_api` 边界返回固定文本，不调用 provider。示例保存每次模型输入、格式化消息、
事件、最终 Msg、校验结果和全部安装版本，输出路径由 `--output-dir` 指定。
它验证消息通路；不验证真实模型服务、工具执行或诊断能力。

2026-12-12 最小示例实测：五项检查均通过（单次请求、原问题可见、固定回答一致、
正常结束、无工具事件）。环境为 Python 3.14.10、AgentScope 2.0.13、OpenAI SDK
3.68.0、MCP 2.3.0、jsonschema 4.26.0；`pip check` 无依赖冲突。
原始记录位于本地 `eval/runs/20261212_134724_349524_agentscope_quickstart/`。
后端仍为 MCP 1.30.0、OpenAI SDK 2.54.0；后端全量测试为 238 passed。

输入快照还显示默认 Agent 会注入包含当前时间的 `HintBlock`，formatter 将其转换成
额外 user 消息。同题对照时须显式记录这项框架附加上下文，不能宣称实际 prompt 完全一致。

## 共享工具验收

工具适配直接读取 [`../fixtures/readonly_tools_v1.json`](../fixtures/readonly_tools_v1.json)，
不得另写一套参数范围、合成输出或请求序列。复用 12/10 的脚本化模型请求和固定最终文本，
不把固定最终文本当成诊断质量证据。

| 用例 | 调用请求 | 预期结果数 | 预期函数体执行数 |
|---|---|---|---|
| success | read_log(20) → search_code(POOL_MAX) | 2 | 2 |
| invalid_then_repair | read_log(0) → read_log(20) → search_code(POOL_MAX) | 3 | 2 |

验收须交叉核对实际函数体记录、框架调用与结果的 ID、下一次模型请求快照；
错误文字本身不能证明函数体没有执行。

以上两条用例已在框架原生路径和严格 fixture 路径通过。原生路径以框架自身的错误正文
回填；严格路径保留 fixture 的 `[错误]` 正文，非法调用在应用的原始 schema 检查处拒绝。
两条路径均由框架生成结果事件、按 ID 写回消息并发起下一轮模型请求。

从 `backend` 复现：第一条生成手写/图版基线，记下输出目录，再将其传入最后一条命令。

```bash
.venv/bin/python -m experiments.run_tool_compare --repeats 1
experiments/agentscope_lab/.venv/bin/python -m unittest experiments.agentscope_lab.checks -v
experiments/agentscope_lab/.venv/bin/python -m experiments.agentscope_lab.compare --baseline-dir eval/runs/<基线目录>
```

省略 `--baseline-dir` 可单独运行 AgentScope；提供时检查 fixture 哈希和基线验收结果。
每次运行产生四条主轨迹（两用例 × 原生/严格路径）和两条数字字符串探针，保存原生事件、
原生 Msg 输入、formatter 输出、实际包装函数入口、函数体执行、校验来源和最终 state。
`summary.json` 与 `report.md` 汇总检查结果；脚本检查失败时返回非零退出码。

当前验收：8 项独立环境检查通过，覆盖 7 种非法参数及错 ID、下一轮丢失/改写/重复错误、
formatter 漏结果等反例；后端 238 项测试通过。完整主轨迹在本地
`eval/runs/20261212_140534_903059_agentscope_compare/`，同题基线在
`eval/runs/20261212_135455_563170_tool_compare/`。

严格路径的 `RawFixtureAgent` 在框架修复前执行原始 JSON schema 校验，保证 `"20"`
不会隐式变成合法整数。它使用 2.0.13 的私有 `_execute_tool_call` 和
`_handle_error_tool_call` 扩展点，必须锁版本并在升级时重跑检查。此路径是应用适配，
不能将其对原始参数的拒绝归因给框架；原生路径的独立轨迹用于核对框架自身行为。

`FixtureTools` 按文件加载生产纯工具模块中的同一个 `_truncate`，避免导入
`services.agent` 包入口时初始化生产模型客户端。合成工具及本实验无需 provider 密钥。
工具未注册到生产 registry 或 MCP，两个 FunctionTool 的允许范围仅为固定合成数据。

## 官方依据

- [2.0.13 Quickstart](https://docs.agentscope.io/en/versions/2.0.13/quickstart)
- [Message & Event](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/message-and-event)
- [Python Tool](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/tool/python-tool)
- [Agent 循环](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/agent/overview)
- [模型接口](https://docs.agentscope.io/en/versions/2.0.13/building-blocks/model/llm)

文档核对日期：2026-12-12。Context7 对指定版本仅提供相近版本索引，最终以官方
2.0.13 文档、已安装 SDK 源码和本次轨迹交叉核对。累计调用与结果保存在
`state.context` 的 assistant 消息中；本锁定版本通过流返回的最终 Msg 仅含最后一轮文本。
只读工具实验不替代权限、审批、中断或持久化恢复验证。
