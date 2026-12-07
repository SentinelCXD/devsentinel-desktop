# RAG 实验语料与 Embedding 验证

本目录提供故障诊断检索实验的首批语料，以及可复现的本地 embedding 维度验证。
准备日期：2026-11-27。当前成果为 5 篇靶场复盘、3 篇合成干扰案例，以及
`BAAI/bge-small-zh-v1.5` 的真实编码记录。2026-11-28，已在本地
Postgres + pgvector 上手动完成 8 篇语料、36 块的入库及单条跨段证据召回验证，未接入 Agent。

复盘由 AI 依据靶场材料起草，经部分人工补充与 AI 材料核对；
整体仍保留 `draft_pending_human_review` 状态，不作为 `backend/skills/` 的生效手册。
正文中的修复及验收步骤是建议，未执行故障恢复或负载测试。

## Embedding 选型

| 项目 | 配置与记录 |
|---|---|
| 模型 | `BAAI/bge-small-zh-v1.5` |
| 运行方式 | 本地；独立 `rag/.venv` 环境使用 Sentence Transformers，CPU 编码 |
| 向量维度 | **512**；已实际编码 2 段中文，得到 `(2, 512)` |
| 选择理由 | 语料以中文为主，使用 small 版本建立本地小样本基线 |
| 相似度约定 | 向量做 L2 归一化，后续用 cosine 或等价内积；入库与查询配置一致 |
| 查询处理 | 后续检索按模型卡采用查询指令，正文不加查询指令；本次仅编码两段正文验证维度 |
| 模型版本 | `7999e1d3359715c523056ef9478215996d62a620`；验证脚本按 manifest 中的 revision 加载 |

官方资料：[模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) ·
[模型配置](https://huggingface.co/BAAI/bge-small-zh-v1.5/blob/main/config.json)。
实际验证已通过：`get_embedding_dimension()` 为 512，编码数组为 `(2, 512)`，
两条归一化向量的范数均为 1。详见 [运行记录](embedding-verification.json)。
依赖安装在本目录的独立环境内；[依赖锁定文件](requirements.lock.txt)
记录本次 Python 3.13.3、macOS arm64 环境的安装版本。

## 安装与运行

在项目根目录执行以下步骤。首次安装依赖及下载公开模型需要联网：

```bash
cd backend
python3.13 -m venv rag/.venv
rag/.venv/bin/python -m pip install -r rag/requirements.lock.txt
rag/.venv/bin/python rag/verify_embedding.py
```

脚本根据 manifest 中的 revision 加载模型，将模型缓存放在 `rag/.venv/model-cache`，
输出编码形状、实际维度、前六个向量数值和软件版本，并更新运行记录及 manifest。
虚拟环境、依赖和模型缓存由现有 `.venv/` 规则忽略。

模型已缓存后，在 `backend/` 目录离线重跑：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/verify_embedding.py
```

验证范围为实际编码维度及 L2 归一化，不代表检索质量已经通过评测。

本次 macOS 环境的 Python 默认 CA 路径缺失，安装时通过 pip 的
`--cert /etc/ssl/cert.pem` 指定系统证书，模型下载时使用
`SSL_CERT_FILE=/etc/ssl/cert.pem`；全程保留证书验证。其他环境按自身证书配置运行。

## 首批语料

`corpus/` 有 5 篇靶场复盘草稿，每个场景 1 篇；另有 3 篇独立的合成案例，
提供相似表面症状和不同根因。`manifest.json` 是标注文件，只供实验管理，
不要作为检索正文入库。正文中的标题可用于比较按标题分块与定长分块。

| 文档 ID | 正文 | 类型 |
|---|---|---|
| pool-exhausted | [连接池耗尽](corpus/pool-exhausted.md) | 靶场复盘 |
| zero-price-orders | [零金额订单](corpus/zero-price-orders.md) | 靶场复盘 |
| request-hang | [请求挂起](corpus/request-hang.md) | 靶场复盘 |
| silent-logs | [日志稀少](corpus/silent-logs.md) | 靶场复盘 |
| false-out-of-stock | [有货却拒绝下单](corpus/false-out-of-stock.md) | 靶场复盘 |
| report-export-timeout | [报表上传超时](corpus/report-export-timeout.md) | 合成干扰案例 |
| image-log-rotation | [日志采集缺失](corpus/image-log-rotation.md) | 合成干扰案例 |
| warehouse-reservation | [库存预占未释放](corpus/warehouse-reservation.md) | 合成干扰案例 |

人工审阅时核对：症状与哪条日志对应；哪些内容来自场景标准答案；源码是否
确实支持解释；哪些判断还缺运行环境或执行证据。干扰案例都是人为合成，
不代表曾发生在订单服务。

## 证据边界

- 统一来源：`fault_lab/scenarios/`、各场景自己的 `fault_lab/logs/0*.log`、
  靶场仓库的源码及指定提交；不混用通用 `order-service.log` 的 50→5 记录。
- 上述路径相对 `backend/`。代码证据位于独立管理的 `fault_lab/order-service/`
  嵌套仓库，复核代码需另行准备该仓库；本地 embedding 验证可独立运行。
- 各场景日志时间为 2026-11-08，而靶场 git 提交时间为 2026-11-09。
  这些是独立构造的教学材料，不能用日期证明真实部署因果；各文档据此注明边界。
- 靶场当前工作树叠加多个故障。标准根因来自场景定义，不意味着一次真实运行
  必然沿该路径触发；复现实验需隔离场景。
- `03-request-hang` 的场景说明称无报错，但当前代码会发 WARNING；
  `04-silent-logs` 的静态样例仍有 INFO。复盘保留这些差异，不把它们改写成一致事实。

## Agent 文档检索工具

本地注册表已接入 `search_docs(query, top_k=3)`，实现位于
`services/agent/doc_search.py`。`query` 必填且不能仅含空白，`top_k` 范围为 1–5。
工具默认融合当前语料快照的向量检索与 BM25，再用 RRF 排序，返回带 `doc#chunk`、来源、章节、资料类型、
审阅状态及正文的字符串。执行失败返回 `[错误]`，空结果返回 `[未命中]`。
本次只接入本地工具注册表，未增加 MCP 导出。

真实调用需要同一个 Python 环境同时具备后端和 RAG 依赖。在 `backend/` 下，
已有 RAG 环境可补装项目后端依赖：

```bash
rag/.venv/bin/python -m pip install -r requirements.txt
```

模型须已缓存，Postgres 须运行、当前快照须完整入库，并在运行终端导出
`DEVSENTINEL_DB_PASSWORD`。初始化步骤见 [入库实验说明](PGVECTOR_LAB.md)。
通过真实注册分发执行一次查询：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python -c 'from services.agent.registry import call_tool; print(call_tool("search_docs", {"query": "连接池超时故障中，日志日期、提交日期和部署映射有哪些证据限制？", "top_k": 3}))'
```

通过 API 运行 Agent 时也需使用包含以上依赖的环境，例如
`rag/.venv/bin/python -m uvicorn server:app --reload`。契约测试使用假检索，
仍可通过后端原有 `.venv/bin/python -m pytest -q` 运行，不要求数据库或模型依赖。

模型按模型名/revision 在进程内复用；分块按语料内容快照失效。修改文档不沿用旧快照，
更换模型版本不混用向量。BM25 保留英文标识符和中文双字词项，当前小语料直接计分，未引入额外分词依赖。

每片段正文默认最多 900 字符，超限时节选原始行、保留首尾并标记遗漏；当总输出超出
80 行/4000 主体字符时，按候选分配块预算，保留后续候选的出处和资料范围。
`Related` 仅列同小节分片名称，不能作为已见正文引用。把完整 ID 放进 query 可精确补查：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python -c 'from services.agent.registry import call_tool; print(call_tool("search_docs", {"query": "zero-price-orders#H2.p2", "top_k": 1}))'
```

需要回退候选排序时，启动后端前设置 `DEVSENTINEL_RAG_RETRIEVAL=vector`；默认是 `hybrid`。
精确 ID 补查在两种模式都可用。依赖或数据库不可用时工具返回 `[错误]`，不把不可用伪装成未命中。

真实 Agent 已接入有界请求副本：预算按包含 tools 的 JSON UTF-8 字节计算，默认 64000，
与 provider token 计量分开。原始轨迹保持完整；先节选工具正文，再按完整调用组裁剪，
必要指令或最新工具组无法容纳时停止请求。每次模型输出预留上限为 1800 tokens。
最终回答的完整 `doc#chunk` 会核对当前可见 search_docs 正文；未提供引用允许一次补查/修正，
仍不成立则返回证据不足。检查不证明语义支持或真实事故归因，仍需按正文和适用范围复核。

当前限制：没有统一相关性阈值，候选可能无关；节选仍可能丢证据，UI 事件另有 2000 字符限制；
没有接入模型 reranker 或通用生成式历史摘要。原文、候选、模型可见文本和回答需要分层检查。
功能、复现命令和回归取舍见 [集成验收](INTEGRATION.md)。

## 后续实验

2026-12-05 已新增六条辅导标注查询的开发集基线，以及同一零金额问题的固定先查/按需查对照。
宏平均 chunk Recall@1 为 0.3333、Recall@3 为 0.7500；这是已读语料、含 AI 修正的开发样本，
不作为独立人工标注或未见测试集。标注分母、证据锚点限制、模型轨迹与运行方式见
[小样本评测记录](EVAL_RECALL.md)。入口为 `eval_recall.py` 与 `compare_retrieval.py`；
固定查询与证据标注位于 `eval/queries-guided-v1.json`，计分函数位于 `metrics.py`。
上述历史对照未改变生产 Agent；12/06 的生产接入与评测另见 [集成验收](INTEGRATION.md)。
审批与权限逻辑保持原实现；原始运行结果保存在本地。

Postgres + pgvector 的逐步操作、表设计及跨段检查见
[入库实验说明](PGVECTOR_LAB.md)，命令入口为 `store.py preview / ingest / search / verify`。

1. 人工审阅草稿，保留版本和稳定文档 ID。
2. 在现有分块入库脚本基础上，补充按标题与定长分块的可复现对照。
3. 固定查询与目标证据标注，加入干扰片段，评估召回及引用是否正确。

11/28 的入库验收只覆盖一条固定查询的两处原文证据，实际版本、排序及范围见
[入库实验记录](PGVECTOR_LAB.md)。12/05 的六条开发查询结果另见上述评测记录；
尚无未见查询集或全量检索质量结论。
