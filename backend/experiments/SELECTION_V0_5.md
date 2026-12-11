# 手写循环与图版选型记录

2026-12-11 · v0.5 · 选型：两种并用。

手写循环继续承接现有诊断与审批；LangGraph 用于独立的只读规划、状态和恢复实验。
图版显式保留计划、证据缺口和停止原因，便于验证重规划；现有证据不足以支持迁移生产审批。

| 比较项 | 手写循环 | 当前调查图 |
|---|---|---|
| 决策输入 | assistant/tool 消息，按调用 ID 回填 | planner/assessor/reporter 读取 plan、evidence、gaps |
| 状态更新 | 协程内 messages、seen、fail_count、用量 | plan 覆盖；evidence/events 只追加本次新增记录 |
| 停止条件 | 模型不再调工具、轮数或预算限制 | 证据充分、调查预算、可执行计划与可调查性分别判定 |
| 恢复与展示 | 进程内状态及审批 Future 不能跨重启恢复 | build_graph 未配置 checkpointer；custom 已发出不等于节点状态已保存 |

**轨迹。** [两版共享工具轨迹](evidence/v0.5/tool-trace.json)均经历
`read_log(0) → 错误 → read_log(20) → 日志 → search_code → 源码 → 报告`：
3 次请求、3 条关联结果、2 次函数体执行，错误与成功结果均进入后续决策。
图版保留 E1–E3，最终为 `no_available_investigation / insufficient`。
策略与返回值为确定性合成 fixture，不能据此判断真实诊断质量或模型延迟。

**恢复证据。** [只读边界](evidence/v0.5/recovery.json)、
[SQLite 假工单](evidence/v0.5/ticket-recovery.json)与
[PostgresSaver](evidence/v0.5/ticket-recovery-postgres.json)均记录不同 PID、同一 thread_id、
None 恢复输入与实际执行记录。

| 失败或暂停边界 | 恢复结果 |
|---|---|
| 工具返回、节点提交前失败 | 累计执行 2 次，最终 evidence 仅 1 条 |
| 节点提交后，暂停在下一节点前 | 工具累计执行 1 次 |
| 假工单写成功、节点未提交，无防重 | 两次尝试创建 2 张工单 |
| 同一窗口，存储侧 UNIQUE(action_id) 原子防重 | 两次尝试保留 1 张，返回已有 ticket_id |

两个同时放行的独立进程提交同一动作，也得到一张工单、一次插入和相同回执。
PostgresSaver 3.3.0 在 PostgreSQL 17.12 的独立 schema 中复现同样的 2/1 张结果；
工单目标仍为独立 SQLite，原 RAG 行数前后均为 36。
checkpoint 不保证副作用只发生一次；动态 interrupt 恢复从节点开头重跑，须由执行侧原子防重。

**验收与复现。** 后端全量 **238 passed**；两种用例、两条路径各采样三次，12 份契约核对通过。
真实模型探索及提示差异见[对照记录](TOOL_COMPARE_RESULTS.md)，不据小样本排名框架。
从 backend 运行；Postgres 依赖、连接环境和独立 schema 说明见[实验入口](README.md)：

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m experiments.run_tool_compare --repeats 3
.venv/bin/python -m experiments.run_ticket_recovery --checkpoint-backend postgres
```

本次不覆盖生产会话恢复、SSE 历史补发、动态 interrupt 审批恢复、强杀/断电或外部系统 exactly-once。
余量新增 `06-zero-price-fallback`：隔离回放定位缓存 0.0 被 or 回退为 99.0，源自既有提交 6006fe7；
[回放证据](evidence/v0.5/zero-price-fallback.json)不代表完整 HTTP 链路或真实模型诊断通过。

机制依据：[interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) 与
[checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)。检索提供当前文档，未提供
1.2.25 专版；附件保留实际运行版本与来源校验值。
