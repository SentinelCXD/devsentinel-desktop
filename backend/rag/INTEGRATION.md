# 上下文管理与 RAG 接入真实诊断链路

2026-12-06。沿用 FastAPI → 手写 agent_loop → 注册工具 → SSE 的现有链路，
将参考资料与现场日志/源码/git 联合使用。未更改 HTTP/SSE 字段、工具权限级别或 HITL 决策。

## 运行行为

1. 诊断提示要求先检索参考机制及已知限制，再用现场工具核对。资料不可用时继续现场调查。
2. search_docs 默认以向量候选和 BM25 候选做 RRF；中文双字词项和英文标识符覆盖故障词与配置键。
   候选池取 `min(语料块数, max(12, top_k*4))`，RRF 常数 60，最终仍只返回请求的 top_k。
3. 显式 `doc#chunk` 按当前快照精确取块；同小节其他分片仅以 Related 名称提示，必须补查正文再引用。
4. 模型按版本复用，语料准备按内容哈希失效。只保留当前模型与当前准备快照，避免进程缓存无限增长。
5. 工具优先完整展示 900 字以内正文；超限节选原始行并保留首尾。总预算紧张时逐块分配，
   防止第一块挤掉后续出处、资料类型和范围。最终仍经过 `_truncate` 行数/字符限制。
6. 每次模型请求构造副本，包含 tools 的 JSON UTF-8 字节预算为 64000；超限先节选，
   再按相关性删除旧完整调用组，保留 system/user 与最新组。不修改原始 observation 和审计轨迹。
   必要上下文无法容纳时返回错误，不发送孤立调用/结果。这是字节预算，不是精确 token 估算。
7. 完整资料引用对当前请求中的 search_docs Content 检查可见性；Related 与 assistant 自述不算正文。
   未提供引用先允许一次修正或补查，仍失败则输出证据不足。预算收尾也做同样可见性检查。
8. 输出限定事实、机制/候选原因、未确认项和验证建议；当前源码不自动证明运行配置，合成案例不证明现场根因。

实现入口：`services/agent/context.py`、`evidence.py`、`loop.py`、`doc_search.py`，
以及 `rag/ranking.py`、`store.py`。schema 参数仍为 query/top_k；没有新增 MCP 导出，
参考库仍是本地实验语料，外部 Host 没有额外入口。

## 真实固定集对照

固定 `eval/queries-guided-v1.json` 的六题、gold 和原文锚点，未因排名修改标签。
这是既有辅导开发集，含 AI 裁定，非独立未见测试集。语料仍为 8 篇/36 块，
snapshot=`9905c69fe46077377deb1755276af275eede93fe4b6c9329651121fb966fb4cd`；
模型 `BAAI/bge-small-zh-v1.5`，revision=`7999e1d3359715c523056ef9478215996d62a620`，
512 维、查询前缀、归一化与分块保持相同。最终 top_k=3，精确余弦排序。

| 配置 | macro Recall@1 | macro Recall@3 | raw 锚点齐全题数 | tool 锚点齐全题数 | UI 锚点齐全题数 |
|---|---:|---:|---:|---:|---:|
| 纯向量，最终同一格式化实现 | 0.3333 | 0.7500 | 5/6 | 5/6 | 5/6 |
| BM25 + 向量 + RRF | 0.3750 | 0.7083 | 6/6 | 6/6 | 6/6 |

| 查询 | vector Recall@3 | hybrid Recall@3 | 主要观察 |
|---|---:|---:|---|
| Q01 请求挂起 | 1.00 | 1.00 | 机制与结束条件可见 |
| Q02 连接池 | 1.00 | 1.00 | 机制与日期边界可见 |
| Q03 零金额 | 0.50 | 0.50 | hybrid 找回 H2.p2，原预标注历史参数锚点覆盖 |
| Q04 日志配置 | 0.50 | 0.75 | 多找回一块重复支持 |
| Q05 库存 | 0.50 | 0.50 | 业务比较边界可见 |
| Q06 日志采集 | 1.00 | 0.50 | 排名替换使 chunk Recall 下降；预标注要求仍由 H2 覆盖 |

默认 hybrid 的取舍是本批问题要求覆盖更完整，并非所有指标提高。
`DEVSENTINEL_RAG_RETRIEVAL=vector` 可回退排序。没有证明混合检索对未见数据普遍更优。
锚点覆盖也不等于语义正确；Q03 原有 p1 日志仍可能提供替代支持，不能把原锚点缺失解释为完全没有证据。

原始输出在本地 `rag/runs/20261206-integration-vector-final/` 与
`rag/runs/20261206-integration-hybrid-final/`，分别保留 dataset.json、results.json、report.md 和逐题工具文本。

## 复现命令

在 backend/ 下，先具备 `rag/.venv`、本地模型缓存和已入库数据库。生产使用
`DEVSENTINEL_DB_PASSWORD`；没有导出密码时，以下评测可显式选择既有容器本地只读 psql。
该选项不修改生产连接实现或数据库内容。

```bash
HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false rag/.venv/bin/python rag/eval_recall.py \
  --dataset rag/eval/queries-guided-v1.json --retrieval vector \
  --docker-container devsentinel-lab-postgres-1 --output-dir rag/runs/vector-repro

HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false rag/.venv/bin/python rag/eval_recall.py \
  --dataset rag/eval/queries-guided-v1.json --retrieval hybrid \
  --docker-container devsentinel-lab-postgres-1 --output-dir rag/runs/hybrid-repro
```

真实 Agent 回归会使用已配置 LLM，保存实际模型请求、完整工具结果、SSE 事件字典、引用和请求字节数。
默认五个故障场景；评测消费者拒绝写操作审批，不创建工单，不绕过生产审批逻辑。

```bash
HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false rag/.venv/bin/python eval/run_rag_context.py \
  --docker-container devsentinel-lab-postgres-1 --output-dir eval/runs/default-repro

HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false rag/.venv/bin/python eval/run_rag_context.py \
  --docker-container devsentinel-lab-postgres-1 --context-bytes 18000 \
  --output-dir eval/runs/compression-repro
```

`--dataset rag/eval/queries-guided-v1.json` 可替换为六个固定查询；`--scenario` 可选单条。
生产 psycopg 已配置时可省略容器参数。容器参数只替换向量查询传输，编码、混合排序、工具分发和上下文管理不替换。
输出目录必须是新目录；不要覆盖历史失败轨迹。旧 `compare_retrieval.py` 仍用于固定先查/按需查受控实验，
新增 `--retrieval vector|hybrid`，基线与后续查询模式必须匹配。

## 验证范围和未解决项

- 后端全量 149 passed，覆盖消息配对、旧证据保留、工具 schema 字节开销、无法满足预算、
  五块输出公平分配、精确补查、语料失效、排序回退、引用修正及仍不成立时的证据不足路径。
- 真实默认五场景与 18000 字节压缩实验的结果、失败例和语义复核见 `../eval/baseline-v3.md`。
- 不把累计 30000 token 阈值当成严格硬上限：它在响应后检查，收尾请求也消耗 tokens。
- 字节预算不保证匹配所有 provider 的 token 窗口，需按部署模型留余量；本次只验证当前模型与指定预算。
- 节选仍可能丢中部关键证据；引用可见性不证明语义支持，未引用资料的回答也不能靠该检查验证事实。
- 不提供自动根因正确性保证。未知问题拒答、独立未见评测、模型 reranker、通用历史摘要和跨会话恢复仍需单独建设。
- 后端依赖和审批、权限级别、HTTP/SSE 字段保持原实现；没有自动修改故障靶场或手册审阅状态。
