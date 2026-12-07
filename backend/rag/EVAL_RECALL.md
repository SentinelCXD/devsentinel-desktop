# 12/05 · 六条辅导标注查询的纯向量开发集基线

## 范围和标签口径

固定使用现有 8 篇语料、36 个 chunk，查询取 top-3，报告 chunk Recall@1/@3。
这是对已读语料的开发实验：查询由 AI 起草，项目作者回答并参与标注，AI 辅导、纠正引用 ID、
字段边界及相关性判断。最终版本保留这些分工，不作为独立人工标注的未见测试集。

相关性按“片段正文直接支持问题的实质部分”判断，不要求单块回答整个问题。
同一事实的多个支持片段都计入相关集合；只含相似故障词、调查建议或标题标签不自动计入。
合成资料中的一般规则可能相关，但不能用来证明订单服务某次实际运行的配置或根因。

固定标签：[eval/queries-guided-v1.json](eval/queries-guided-v1.json)；每条相关数为 2、2、4、4、4、2。
入库文件 SHA-256：`a5c2e926ec78a250194a1cf744e8ca9467744897df93509a5b843b2c09a0263d`。
该文件从本轮原始标注导出，保留全部查询、相关片段、排除理由和证据锚点，移除个人学习过程，
补充 36 块的原文区间与校验值。原文件哈希保存在 `source_annotation_sha256`，统计口径没有改变。
个人标注草案、辅导记录及原始模型轨迹按已有规则只留本地；重跑不需要这些私人文件。

## 固定配置

- 快照：`9905c69fe46077377deb1755276af275eede93fe4b6c9329651121fb966fb4cd`。
- embedding：`BAAI/bge-small-zh-v1.5`，revision `7999e1d3359715c523056ef9478215996d62a620`。
- 维度 512，CPU 离线编码、L2 归一化；查询使用 `store.py` 的同一指令前缀。
- 分块：`h2-paragraph-v1`；Postgres 上 pgvector 精确余弦排序，距离相同时按 doc_id、chunk_id 排序。
- 语料中 21 块来自场景复盘、15 块来自合成案例。后者并非对所有查询都是负例；Q06 就查询合成案例。

## 实际基线

| 查询 | 相关数 | Recall@1 | Recall@3 | 预标注锚点是否完整进入工具文本 |
|---|---:|---:|---:|---|
| Q01 请求挂起 | 2 | 0.50 | 1.00 | 是 |
| Q02 连接池与部署 | 2 | 0.50 | 1.00 | 是 |
| Q03 零金额与历史参数 | 4 | 0.00 | 0.50 | 否，缺 H2.p2 的历史参数边界锚点 |
| Q04 日志配置 | 4 | 0.25 | 0.50 | 是 |
| Q05 库存边界 | 4 | 0.25 | 0.50 | 是 |
| Q06 日志采集 | 2 | 0.50 | 1.00 | 是 |

宏平均 Recall@1 为 **0.3333**，Recall@3 为 **0.7500**。Q03 的第一名是症状片段 H1，
前三名为 H1、H3、H2.p1，没有 H2.p2。Q04、Q05 虽然也为 0.50，但关键要求已经覆盖，
未取回的是重复支持。相关数为 4 的查询，Recall@3 上限只有 0.75。

`eval_recall.py` 使用从项目作者练习实现提取的 `metrics.py` 计分函数，不依赖个人练习文件。
原始数据库命中回放至真实 `search_docs` 的格式化与截断；该步骤不调用生成模型，也不声称
生产 Agent 已执行工具。另按现有循环的 2000 字符 UI 事件规则检查展示文本；模型实际收到的是
工具层处理后的完整字符串。所有原始片段、工具文本、分数和标签副本保存在
`runs/20261205-vector-v1/`。

## 锚点检查的边界

脚本只检查预先指定的原文锚点。锚点缺失不等于所有可用证据缺失：Q03 返回的 p1 仍展示
原始日志字段，模型可由这些样例判断其没有实际单价和折扣。不能因为没召回 p2 就断言
模型完全没有依据，也不能从几个样例推广为所有历史日志均未记录这些字段。

保留 v1 标签、分数和原始报告，不在查看排名后修改分母。后续若改进证据覆盖标注，
应另建标签版本，记录改动理由，并与检索改进分开比较。

## 同场景的固定先查与按需查

`compare_retrieval.py` 是独立只读实验循环，只提供真实注册表的 `search_docs`。
它不修改生产 `agent_loop`、审批逻辑或权限。固定组由应用在第一次模型请求前检索完整问题，
预填带调用 ID 的工具消息；按需组让模型自行决定是否检索。两组使用相同系统提示、问题、
模型、temperature=0.3、top_k=3，每组最多 4 次模型请求及 4 次检索尝试。
同查询共享真实命中缓存，不把固定先查伪装成模型主动调用。

真实模型：DeepSeek `deepseek-chat`；每组一次采样，固定组先执行。

| 模式 | 模型请求 | 检索尝试 | 总 tokens | 召回 H2.p2 | 最终回答 |
|---|---:|---:|---:|---|---|
| 固定先查 | 1 | 1（应用触发） | 1934 | 否 | 解释零折扣机制，指出所展示日志没有单价折扣，不能确认历史参数 |
| 按需查 | 2 | 2（模型首轮提出） | 3403 | 否 | 同样守住历史参数边界，识别并排除报表上传干扰案例 |

按需组在首轮一次提出机制查询和日志参数查询，看到结果后没有继续发起新查询。
因此这条轨迹只证明主动拆查询，不能证明发现检索缺口后自适应补查成功。
两组所有出现的 doc#chunk 均来自实际提供的工具文本；该检查只证明出处对应。
AI 已按可见正文做语义复核，详见本地 `runs/20261205-retrieval-comparison-v1/CITATION_REVIEW.md`，
人工抽查仍可继续。不能据一次采样宣布任一策略普遍更好。

## 运行方式

均在 `backend/` 下执行。依赖、模型缓存及数据库准备沿用 [README](README.md) 与
[pgvector 实验](PGVECTOR_LAB.md)。先核对入库的固定标签，不查看排名：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/eval_recall.py \
  --dataset rag/eval/queries-guided-v1.json --validate-only
```

若当前终端已导出数据库密码，省略容器参数即可通过现有 psycopg 检索；本轮实际采用
容器内 psql 的本地认证方式，SQL 使用只读事务，不读取密码或修改表：

纯向量模式不会请求生成模型，但回放现有工具格式时，工具包入口仍会初始化项目客户端。
下面只为该进程提供明确的占位配置，不需要真实 API 密钥；离线标签校验无需此配置。

```bash
LLM_API_KEY=offline-placeholder HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false \
  rag/.venv/bin/python rag/eval_recall.py \
  --dataset rag/eval/queries-guided-v1.json \
  --retrieval vector \
  --docker-container devsentinel-lab-postgres-1 \
  --output-dir rag/runs/vector-new-run
```

下面的模型对照会使用项目现有 API 配置，实际请求模型；标签沿用入库版本，基线文件使用
上一条命令生成的结果，不依赖个人历史轨迹：

```bash
HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false rag/.venv/bin/python rag/compare_retrieval.py \
  --dataset rag/eval/queries-guided-v1.json --query-id Q03 \
  --baseline rag/runs/vector-new-run/results.json \
  --docker-container devsentinel-lab-postgres-1 \
  --output-dir rag/runs/comparison-new-run
```

输出目录必须是新目录，避免覆盖原始失败例。验证命令：

```bash
.venv/bin/python -m pytest -q tests/test_rag_metrics.py tests/test_rag_eval.py tests/test_rag_compare.py
.venv/bin/python -m pytest -q
```

原计分练习的 11 项检查已转入 pytest，固定标签另有不依赖模型、数据库或私人运行产物的
原文校验测试。入库前后端全量 **124 passed**；无 `.env`、个人练习或运行产物的干净副本中，
新增评测测试 **24 passed**。未实现关键词/RRF 或 reranker，未修复现有 600 字正文截断。

以上为 12/05 历史实验状态。12/06 的混合检索、生产上下文管理与最终回归见
[INTEGRATION.md](INTEGRATION.md)；新评测入口默认 hybrid，复现原纯向量配置需显式加 `--retrieval vector`。
