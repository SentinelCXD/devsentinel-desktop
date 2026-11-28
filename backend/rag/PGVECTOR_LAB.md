# Postgres + pgvector：独立入库与跨段召回实验

目标：把 manifest 中八篇教学语料按标题/段落切块写入数据库，只验证一条固定查询
是否覆盖两处目标证据。不接 Agent，不生成诊断答案，不把单条检查当作全量召回评测。

## 环境与当前状态

已通过 `compose.yaml` 手动启动数据库，实际环境如下：

- PostgreSQL 17.12，aarch64；容器 healthy。
- 当前 devsentinel 数据库已启用 vector 扩展，版本 0.8.7。
- Python 数据库驱动：`psycopg` 与 `psycopg-binary` 均为 3.3.9。
- `'[1,0,0]'::vector <=> '[1,0,0]'::vector` 的结果为 0。
- 连接地址为 `127.0.0.1:5433`，数据库及用户均为 `devsentinel`。
- 数据卷为 `devsentinel-lab_postgres_data`，供后续 W5 复用实例。

脚本及测试由 AI 编写，Docker 操作、测试、分块预览、入库和固定查询由项目作者手动执行，
以下验收记录依据实际终端输出。

## 2026-11-28 实际验收记录

- 后端测试：`78 passed in 1.43s`。
- preview：8 篇文档，36 个块，模型输入上限 512 tokens；各块通过脚本长度检查。
- ingest：当前快照 36 行，编码数组形状 `(36, 512)`，事务成功提交。
- 快照 ID：`9905c69fe46077377deb1755276af275eede93fe4b6c9329651121fb966fb4cd`。
- verify：保持固定查询及 `top_k=3`，`passed: true`。原始结果由命令保存为
  `pgvector-verification.json`，具体输出已核对。

| 排名 | 引用 | 余弦距离 | 相似度 |
|---|---|---:|---:|
| 1 | `pool-exhausted#H2` | 0.291567841 | 0.708432159 |
| 2 | `report-export-timeout#H5` | 0.300179043 | 0.699820957 |
| 3 | `pool-exhausted#H3` | 0.340591013 | 0.659408987 |

目标一的原文区间 `[278, 426)` 被 `pool-exhausted#H2` 的 `[210, 867)` 完整覆盖；
目标二的 `[924, 974)` 被 `pool-exhausted#H3` 的 `[867, 995)` 完整覆盖。
因此一条查询的 top-3 同时召回了参数变化/503 机制与日期/部署映射限制，跨段验收通过。

第二名来自合成报表案例的“与目标故障怎样区分”一节，包含订单接口、连接超时及
POOL_MAX 等相关描述，但明确声明不能作为订单服务实际证据。
这说明相关性排序仍需结合原文及来源判断；若沿用本次排序只取 top-2，
则缺少第二处预标注的完整目标证据，不能通过相同的两区间检查。

本次未接 Agent、未调用生成模型，未验证答案或引用生成质量；未独立重复入库验证
幂等性，也未对多条查询作评测。

## 分块和表设计

`store.py` 首先按 `##` 标题切分；若小节超过模型 token 上限，再按空行段落拆分。
每块编码时携带文档引言，包括总标题和合成案例标签。若单个段落本身超长，明确报错，
请先整理该段，不交给模型静默截断。

表名为 `rag_lab_chunks`。除 `embedding vector(512)` 外，同时保存原文、文档引言、
文档及块 ID、章节、来源路径、零基左闭右开的字符区间、语料类型、草稿状态和模型版本。
引用形式为 `doc_id#chunk_id`，例如 `pool-exhausted#H2`；超长小节增加 `.p1` 等段落组后缀。

`snapshot_id` 根据 manifest、语料原文及编码/分块约定计算。主键为
`(snapshot_id, doc_id, chunk_id)`。同一快照重复入库跳过已有行，修改资料后生成新快照，
保留旧快照；检索只选择与当前语料及模型一致的完整快照。脚本不删除旧资料。

本实验使用小语料上的精确余弦距离排序，不创建 HNSW/IVFFlat 索引。
SQL 使用参数绑定；向量作为字符串参数显式转换为 `vector`，不需要额外 Python pgvector 适配库。

## 操作顺序

以下命令均在 `backend/` 目录执行。数据库密码使用当前终端的
`DEVSENTINEL_DB_PASSWORD` 环境变量；脚本不输出密码。

首次启动时，在 zsh 中设置本地密码，再创建数据库服务。已设置变量且服务已运行时，
可直接继续后续步骤：

```zsh
read -s "DEVSENTINEL_DB_PASSWORD?设置本地数据库密码："
export DEVSENTINEL_DB_PASSWORD
docker compose -f rag/compose.yaml up -d
docker compose -f rag/compose.yaml ps
```

等待状态为 healthy 后，在当前数据库中启用向量扩展：

```bash
docker compose -f rag/compose.yaml exec postgres psql -U devsentinel -d devsentinel -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

数据库初始化参数用于空数据卷的首次初始化；重开终端时应设置与已有数据库一致的密码。

先安装唯一新增的数据库驱动，安装在已有独立 RAG 环境中：

```bash
rag/.venv/bin/python -m pip install -r rag/requirements-db.txt
```

若出现与此前相同的本机 CA 证书路径错误，保留证书校验并显式指定系统 CA：

```bash
rag/.venv/bin/python -m pip install --cert /etc/ssl/cert.pem -r rag/requirements-db.txt
```

运行后端测试；新加的分块和证据覆盖测试不依赖数据库、模型或数据库驱动：

```bash
.venv/bin/python -m pytest -q
```

先预览块数、token 数和出处，不连接数据库：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/store.py preview
```

确认没有超长或出处问题后再入库：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/store.py ingest
```

入库先完成全部编码和向量校验，再在一个数据库事务中建表并写入；失败时回滚。
同一命令可重复运行，当前快照的行数应不变。重跑只用于需要检查幂等性时。

执行一条固定的跨段证据检查，并保存实际结果：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/store.py verify --top-k 3 --output rag/pgvector-verification.json
```

查询为：

> 订单获取连接超时和503与POOL_MAX从10改为1有什么关系？结合日志和提交日期，还缺什么证据才能确认部署因果？

该查询预先针对连接池复盘的两处不同段落，检查：

1. 参数变化及超时到 503 的代码机制原文区间。
2. 日志/提交日期及实际部署映射缺失的原文区间。

`passed: true` 需要两处原文区间都被返回块完整覆盖。输出含所有 top-k 原文、出处、
余弦距离、相似度及区间检查。若未覆盖，返回非零退出码，仍保留失败结果；
先查漏了哪处证据，再考虑修改一个条件，不临时增大 k 把失败记为原配置成功。

如需自主查询：

```bash
HF_HUB_OFFLINE=1 rag/.venv/bin/python rag/store.py search --query "排查超时日志和真实部署映射" --top-k 3
```

## 验收范围

本次通过表示：真实数据库保存了语料块和 512 维向量，SQL 检索在八篇资料中对该查询
返回了两处目标证据，并能按原文位置核对。它不表示根因已确认、生成答案正确、
语料人工审阅通过或所有查询都能成功。

数据库驱动固定为已验证的 3.3.9。可用
`rag/.venv/bin/python -m pip show psycopg psycopg-binary` 记录具体版本；
原 embedding 锁定文件保持原样。完整预览和查询 JSON 为可重新生成的本地产物，
不纳入版本控制；实际查询、快照、排序和证据覆盖摘要保留在本文中。
