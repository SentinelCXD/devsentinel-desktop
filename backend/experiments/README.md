# Plan-and-Execute 图实验

v0.6新增的八场景隔离验证、Git历史恢复与范围说明见[靶场说明](../fault_lab/README.md)，
本轮版本状态见[v0.6验收记录](../../docs/V0_6_ACCEPTANCE.md)。
父子图私有状态、原文回查与真实模型小样本见[子图对照](SUBGRAPH_V0_6.md)，
完整/缺证据工单及批准/拒绝阶段复验见[共享Reporter实验](ticket_reporter_lab/README.md)。
后续Harness环境预装、锁定版本、Web启动与默认工作区边界见[独立实验目录](harness_lab/README.md)。

手写循环与图版的分工、契约轨迹及跨进程恢复证据见
[v0.5 选型记录](SELECTION_V0_5.md)。记录注明实测范围与生产恢复能力的边界。

复用 12/10 共享只读 fixture 的 AgentScope 2.0.13 实验见
[一页对照](agentscope_lab/COMPARISON.md)及[独立环境与复现命令](agentscope_lab/README.md)。

`plan_execute.py` 提供共享状态、单步工具执行器、证据评估后的路由和最小 StateGraph。
调查计划、证据评估、最终报告通过三个异步回调接入。真实运行和确定性测试使用同一张图。
现有工具通过 `services.agent.registry.call_tool` 调用，实验提供 `read_log`、`search_code`、
`git_log`、`git_show`、`search_docs`。

安装可选依赖后，从 `backend` 运行：

```bash
.venv/bin/python -m pip install -r experiments/requirements-plan-execute.txt
.venv/bin/python -m pytest -q tests/test_plan_execute.py
```

运行单场景真实模型实验（读取现有 `.env` 的模型配置）：

```bash
.venv/bin/python -m experiments.run_plan_execute --scenario 03-request-hang --max-steps 8 --timeout 300
```

输出保存在已忽略的 `eval/runs/<时间>_plan_execute/`，包括：

- `input.json`：实际发送的故障输入；默认只有症状及场景提供的日志文件名。
- `nodes.jsonl`、`graph.mmd`：节点更新与实际图结构。
- `model_calls.json`：各阶段的模型上下文、校验后的输出和用量。
- `plan_checks.json`：规划理由、接受的计划及被程序拒绝的候选项。
- `tool_trace.json`、`events.json`、`state.json`：实际工具调用、展示事件和最终 state。
- `answer.md`、`summary.json`、`report.md`：最终答案、自动核对与轨迹摘要。

标准根因及目标提交仅用于运行结束后的核对，不进入模型输入。加 `--symptom-only`
可只发送原始症状；这会改变输入条件，应保留参数并单独解释结果。运行入口只调用本地工具，
不启动 FastAPI，也不连接外部 MCP 工具。真实模型调用使用现有服务配置。

回调契约：

- `planner(state)` 返回新版剩余计划，每项为 `{goal, tool, args}`。
- `assessor(state)` 返回 `{sufficient, need_replan, can_investigate, gaps}`。
- `reporter(state)` 返回报告字符串，须区分停止原因与结论证据是否充分。

`plan_execute_model.py` 提供上述三个模型回调。planner 使用现有 Args 模型验证参数并补全默认值，
按规范化参数去重；尚未从真实 `git_log` 结果获得的提交 hash 不能进入 `git_show` 计划。
每次工具结果都进入下一次评估，重规划时再传入历史 observation、证据缺口和旧的剩余计划。
reporter 校验 E 编号是否确实存在；引用内容是否支持结论仍需人工核对。

状态中的 `plan` 覆盖更新，`evidence` 与 `events` 追加更新。错误 observation 同样记录并消耗一次调查次数。
`tool_failures` 按工具名记录连续失败次数：`[错误]` 结果累加，其他结果（包括未命中）清零该工具计数，
其他工具的结果不影响它。达到两次后，本次诊断不再调用该工具。新计划和旧的剩余计划均会过滤停用工具；
跳过计划项不产生工具调用事件，也不消耗调查次数。可执行计划被清空时，仍可调查则重规划，
否则进入报告；规划节点未提供可执行行动时同样收尾。
执行节点通过 `custom` 在工具执行前后分别发送调用与结果，并在返回值中追加相同事件供 state 保存。
每次调查前发送 `step`，报告节点发送独立步骤及校验后的 `content`；调用和结果之间不切换步骤，
以兼容现有时间线只在最后一步中查找工具结果的规则。`tool_result` 沿用 2000 字符展示上限，
证据记录保留工具返回的完整 observation。`updates` 中的事件不得再次转发给 UI。

`graph_sse.py` 将图的 custom 数据转换为既有业务事件，外层在正常收尾或已处理异常后追加 `done`。
取消不被转换成正常收尾。本适配器限定于当前没有 interrupt 的只读实验图，尚未实现会话恢复、
事件持久化补发或连接断开后继续执行。

## 独立 SSE 与 UI 实验

从 `backend` 启动独立服务，复用前端原有诊断请求格式：

```bash
.venv/bin/python -m experiments.run_graph_sse --serve --port 8001 --delay 2
```

默认使用本地 `eval/runs/20261209_sse_mapping/baseline/` 中记录的模型输出与工具结果，重新执行实际图。
每个工具人为等待 2 秒，以观察调用事件提前出现。该目录为忽略的本地实验产物；其他环境须用
`--baseline` 指定包含 `input.json`、`model_calls.json`、`tool_trace.json` 的已有运行目录。
固定模式的请求内容须与 `input.json` 中的完整 question 相同；不是新的真实模型或现场工具诊断。

前端仍请求 8000，本次通过独立浏览器页内的 fetch 探针将该诊断请求转向 8001，响应字节保持原样。
无需改动生产服务或前端源码。浏览器刷新会移除探针；复现时需重新安装该页的实验探针。
本地运行记录中的 `ui-probe.js`、`ui-probe.json` 和 `report.md` 保存接线方式与证据。
报告引用不存在的 E99 的失败变式见本地 `failure-report.md`：应发 error、不发 content，并保留已有调查。
该变式发现时间线曾将无工具的已结束步骤误标为“给出结论”，现使用“无工具调用”描述实际记录。

命令行运行、真实采样分别为：

```bash
.venv/bin/python -m experiments.run_graph_sse --delay 0
.venv/bin/python -m experiments.run_graph_sse --live --timeout 300
```

`--live` 使用既有真实模型配置与本地只读工具，可能与固定轨迹产生不同结果；未指定时不请求模型。
产物包括 input/origin、events 与 SSE 帧、接收时刻、节点更新、最终 state、工具调用和核对摘要。
实验代码使用 Python 3.11+ 的超时上下文；当前验证环境为 Python 3.14。

运行时给 LangGraph 的节点执行上限留出余量；`max_steps` 只计算工具调查次数，
LangGraph 的 `recursion_limit` 还计算规划、评估和守卫节点所在的 super-step：

```python
state = initial_state(question, max_steps=6)
result = await graph.ainvoke(
    state,
    config={"recursion_limit": 4 * state["max_steps"] + 4},
)
```

测试使用确定性模型输出和假工具，验证状态更新、规划参数校验、重规划、错误结果、引用编号
与终止边界。真实诊断效果依据实际运行产物另行复核，不能由测试通过或提交关键词命中推断。

## 假工单的恢复与防重

`run_ticket_recovery.py` 使用独立 SQLite 假工单数据库和独立 checkpoint 数据库，
在工单成功写入后、节点返回状态前抛受控异常。第二个进程用同一 thread_id 和 None
恢复，验证稳定 action_id 的执行侧防重；不注册生产工具，不接入审批或外部工单系统。

```bash
.venv/bin/python -m experiments.run_ticket_recovery
.venv/bin/python -m pytest -q tests/test_ticket_recovery.py
```

无防重时两次尝试生成两张工单；`UNIQUE(action_id)` 配合原子插入时只生成一张，
恢复返回已有 ticket_id。只约束每次新生成的 ticket_id 唯一不能防止同一动作重复写入。
另用两个同时放行的独立进程和独立连接验证相同动作返回同一回执；它不并发恢复同一图会话。
同一 action_id 改绑不同内容会失败，避免把另一份工单当作原动作的成功回执。

产物位于已忽略的 `eval/runs/<时间>_ticket_recovery/`，包含两种恢复模式和并发模式的
summary、进程状态、执行日志与本地数据库。本次可分享摘录见
[假工单恢复证据](evidence/v0.5/ticket-recovery.json)。实验不包含动态 interrupt 审批、
强杀、断电或生产恢复接口，不能推广为外部系统的 exactly-once 保证。

### Postgres checkpoint

安装独立可选依赖，复用 W4 的 PostgreSQL 实例，并在终端设置既有数据库密码：

```bash
.venv/bin/python -m pip install -r experiments/requirements-recovery-postgres.txt
.venv/bin/python -m experiments.run_ticket_recovery --checkpoint-backend postgres
```

连接默认使用 `127.0.0.1:5433`、数据库/用户 `devsentinel`，密码读取
`DEVSENTINEL_DB_PASSWORD`；可通过 `DEVSENTINEL_DB_HOST/PORT/NAME/USER` 调整连接。
数据库须已启动；既有环境操作见 [Postgres 实验](../rag/PGVECTOR_LAB.md)。

每个恢复用例创建独立的 `ticket_lab_<uuid>` schema，仅将 saver 的迁移表与检查点写入其中，
schema 名保存在本地 `checkpoint.json`，供第二个进程加载同一份状态。连接使用 autocommit
与 dict_row；密码不进入产物。实验保留 schema 以便复核，不自动清理数据库对象。
checkpoint 改用 Postgres，假工单目标和并发防重用例仍使用独立 SQLite，不能将其称为
Postgres 工单写入幂等验证。运行版本与跨进程记录见
[PostgresSaver 证据](evidence/v0.5/ticket-recovery-postgres.json)。

## 第六个靶场场景：缓存零值回退

`06-zero-price-fallback` 复用既有 `6006fe7` 提交中的 `unit_price`：缓存能保留 0.0，
但 `lookup(...) or BASE_PRICES[...]` 会回退到 99.0，正常正数则原样保留。
以下命令核对本地靶场函数、三种输入、合成日志和原始提交：

```bash
.venv/bin/python -m experiments.check_zero_price_fallback
```

源码依赖已独立管理、被主仓库忽略的 `fault_lab/order-service/` 及其 Git 历史；
仅克隆主仓库不足以复现此项。场景隔离 cache/pricing 函数，不执行 HTTP 请求、订单写入或模型诊断。
这避免把其他既有库存/重试故障混入零值回退的验证。结果见
[回放证据](evidence/v0.5/zero-price-fallback.json)。
