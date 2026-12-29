# #438 LightRAG 候选数与文本块上限实测记录

日期：2026-12-25。执行：macOS 本地独立实测会话（真实 LightRAG v1.5.8、真实隔离 PostgreSQL、真实 GLM，
模型调用数用计数包装记录，不是替身模型）。
只使用本次新设计的合成业务与合成数据（河港渡轮调度），未用真实个人资料、任职经历材料、生产库或密钥值。
分支 `kn/438-lightrag-limits`，分支点 `origin/feature/knowledge-network` `ee08008e86506845d82c0fe849bad1fbb3e3cc0f`。
审阅时目标分支已到 `9985ba2`（#434 仅改图谱 `graph.py` 与 `test_pages.py`），本次修订 fetch 时已到 `e84c22b`（PR #451/#435，同样只改 `graph.py` 与 `test_pages.py`），均不影响本次查询链路。
本文为新增文档；未改动产品代码、测试、默认召回、阈值或 #415 QMD。

## 1. 环境

| 项 | 实际值 |
|---|---|
| LoreLibrary | 工作树 `/Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-438`，提交 `ee08008e86506845d82c0fe849bad1fbb3e3cc0f`，`files` 存储 |
| 临时目录 | `/private/tmp/lore-kn-438/{libraries,runtime,evidence}`；脚本 `setup.py`、`rebuild.py`、`matrix.py`、`cleanup.py`、`state.json` |
| 服务端口 | 仅 `127.0.0.1:8795`（`python -m lore_library`），用于真实 HTTP 创建库、上传 5 份合成文档、创建知识网并选库；因 `files` 库根有独占进程锁，随后停止该进程，再用进程内 `TestClient`/`NetworkQueryService` 做原始返回、校验与 `ask` 测量。无常驻服务残留 |
| LightRAG 容器 | `lightrag-kn-query`（未启停、未改容器），`http://127.0.0.1:9624`，镜像 `ghcr.io/hkuds/lightrag:v1.5.8`，镜像 ID `sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c`；`/health`：`core_version: 1.5.8`、`api_version: 0355`、`auth_mode: "disabled"` |
| LightRAG 鉴权 | `LORE_LIBRARY_LIGHTRAG_KEY_COMMAND` 读取 `lightrag.key` 只放 `X-API-Key`；密钥未打印、未写入本文或证据 |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`，自建独立库 `lore_kn_438`；`lore_library.network_migrate.apply` 应用 `0001_network`、`0002_network_index`（退出码 0） |
| 生成模型 | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_TOKEN_COMMAND` 读取 `glm.key`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240`，`LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400`；`HttpModel.from_env()` 真实调用 |

## 2. 接口契约与实现事实

- LightRAG v1.5.8 容器 OpenAPI 的 `QueryRequest` 接受 `top_k` 与 `chunk_top_k`，均为 1–1000 的可选整数；
  `top_k` 描述为“local 模式的实体、global 模式的关系的检索条数”，`chunk_top_k` 为“向量检索初始取回并重排后保留的文本块数”。
- 只读查看容器内 v1.5.8 源码确认：
  - `QueryParam` 默认 `top_k=40`、`chunk_top_k=20`（`/app/lightrag/base.py`）。
  - `naive_query` 调用的 `_get_vector_context` 用 `search_top_k = query_param.chunk_top_k or query_param.top_k` 查向量库（`/app/lightrag/operate.py` 5869 行附近）；
    由于 `chunk_top_k` 默认 20 非空，只传 `top_k=1` 时 `naive` 仍按 20 取块。
  - `process_chunks_unified` 在 `chunk_top_k` 非空时把去重后的块截到 `chunk_top_k` 条（`/app/lightrag/utils.py` 7693–7696 行）；`naive` 与 `mix` 都经过它。
  - `kg_query` 的实体/关系向量检索分别用 `query_param.top_k`（`_get_node_data`、`_get_edge_data`），向量块检索仍走 `chunk_top_k or top_k`。
- 当前产品代码只透传 `top_k`：`LightRAGClient.query_data(query, *, mode="mix", top_k=None)`（`lore_library/network/lightrag.py` 328 行）只写 `payload["top_k"]`；
  `NetworkQueryService.materials(network_id, query, *, mode="mix", top_k=None)`（`lore_library/network/query.py` 486 行）与 `ask(...)` 也没有 `chunk_top_k` 参数。
- 因此本实验的 `chunk_top_k` 组用一个临时测试包装 `ProbeLightRAG`（继承 `LightRAGClient`，同一 `_request("POST", "/query/data", payload)`，仅按实验参数附加 `chunk_top_k`）注入；
  这是实测脚本的注入，不是产品改动。`top_k` 组直接使用产品同款请求体。产品代码没有改动。

## 3. 固定数据、三题与重建

### 3.1 合成资料（5 份、2 个库、同一知识网）

| 库 | 上传文件名 → 库内路径 | 正文要点 |
|---|---|---|
| 甲 `kn438-ferry-a`（`df65d291-b4ef-4c42-b9a3-814f0bdf44cd`） | `dispatch-manual.md` → `raw/articles/2026-12-25-dispatch-manual.md` | 早班渡轮 `ferry-amber-11` 06:40 青岸渡口→雾屿码头，核定载客 48 人，值守组 晨星组，《内河渡运细则》第 4 条 |
| 甲 | `pier-inventory.md` → `raw/articles/2026-12-25-pier-inventory.md` | 青岸渡口 2 号栈桥备用缆绳 `coil-harbor-73` 六卷，用于 `ferry-amber-11` 季度更换 |
| 甲 | `pilot-roster.md` → `raw/articles/2026-12-25-pilot-roster.md` | 领航员 林舟（`pilot-438-k`）负责 `ferry-amber-11`，周三周五在青岸渡口 |
| 乙 `kn438-ferry-b`（`d2d8e473-588b-4325-bd97-4da42fb195b5`） | `dispatch-manual.md` → `raw/articles/2026-12-25-dispatch-manual.md` | 晚班渡轮 `ferry-cedar-29` 18:15 雾屿码头→青岸渡口，核定载客 36 人，值守组 暮潮组，《内河渡运细则》第 4 条 |
| 乙 | `pier-inventory.md` → `raw/articles/2026-12-25-pier-inventory.md` | 雾屿码头 1 号栈桥备用缆绳 `coil-fog-58` 四卷，用于 `ferry-cedar-29` 季度更换 |

网络 `kn438-ferry-network`（`39e7451d-a3ce-4cd7-bba2-34a6fc07c28d`）：选入甲、乙两库，5 条来源映射全部 `approved`（版本 2/3/4/2/3）。
甲/乙各有同名 `dispatch-manual.md`、`pier-inventory.md`，正文含各自唯一词与跨文档共有实体/来源（`ferry-amber-11`、`ferry-cedar-29`、《内河渡运细则》第 4 条、青岸渡口/雾屿码头）。

### 3.2 固定三题与期望出处

| 题 | 问题 | 期望正确出处 |
|---|---|---|
| `precise`（精确题） | 早班渡轮 `ferry-amber-11` 的核定载客人数和负责值守组分别是什么？ | 甲 `raw/articles/2026-12-25-dispatch-manual.md`（48 人、晨星组） |
| `cross`（跨文档题） | 青岸渡口与雾屿码头的备用缆绳编号和数量分别是什么？ | 甲 `pier-inventory.md` + 乙 `pier-inventory.md`（`coil-harbor-73` 六卷、`coil-fog-58` 四卷） |
| `irrelevant`（无关题） | 火山观测台的地震仪校准周期是多久？ | 无（合成库无此内容） |

### 3.3 唯一一次真实重建

| 项 | 值 |
|---|---|
| 命令 | `PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-438/rebuild.py`，退出码 0 |
| 耗时 | 366.95 s（`state["build"]["elapsed_s"]`，`rebuild.json`） |
| 结果 | `succeeded`，`generation: 1`，`documents_total: 5`、`documents_succeeded: 5`、`documents_failed: 0`、`skipped: []`，`error: null` |
| build_id | `15026f63-5364-4c70-ad8a-7303a0bfb4a0` |
| 文档 | 5 份 `-g1` 文档均 `processed`；`file_source` 为 `stellatopia-item-…-g1`（`rebuild.json`、`evidence/doc-map.json`） |

之后 24 组原始/校验对照与 18 组 `ask` 全部复用这一构建，没有再次重建。

## 4. 测量方法与口径

- 每组（模式 × 参数 × 题目，共 2 × 4 × 3 = 24 组）调用一次 `NetworkQueryService.materials`；
  `ProbeLightRAG` 记录该次实际发往 `POST /query/data` 的请求体和完整响应。
  因而“原始返回”就是产品 `materials` 发起的同一次 HTTP 响应（原始字段原样存 `evidence/raw/<组>.json`），“校验后”是同一调用返回的 `items`/`evidence`/`rejected`。
  请求体为 `{query, mode, include_references:true, include_chunk_content:true, stream:false}` 加该组参数（`top_k` 和/或临时注入的 `chunk_top_k`）。
- 参数矩阵：`default`（不传）、`top_k=1`、`chunk_top_k=1`、`top_k=1,chunk_top_k=1`；模式 `naive`、`mix`。
- 指标口径：
  - 原始 `chunks/references/entities/relationships` 为 `/query/data` 各节条目数；原始 `chunks 来源`按 chunks 的 `file_path` 映射到 5 份文档；`mix` 的 entities/relationships 同样自带 `file_path`（本次 34/34 实体、50/50 关系），同时带内部 `source_id`（chunk id），来源汇总优先用 `file_path`，缺失时才按 `source_id → chunk_sources` 回退。
  - 原始上下文字符 = chunks `content` 字符 + entities `content/description` 字符 + relationships `content/description` 字符（近似，不含 JSON 结构与引用表）。
  - `materials` 校验后的“接受/拒绝”是 `items` 的 `status` 计数；`evidence` 为通过校验并进入模型材料的片段（只有 chunks 生成证据，entities/relationships 只接受、不生成 E 片段）；“有效出处”为证据片段的 `(library:path)` 集合，evidence 字符为证据片段 `text` 长度之和。
  - `materials` 无跳过阶段，“跳过”在 `ask` 的预算截断阶段记录（本批 18 次 `ask` 的 `skipped` 全为 `[]`）。
  - `ask` 用 `CountingModel(HttpModel.from_env())` 包装真实 GLM（计数包装，不是替身）；`model_calls` 取产品返回值，`counting_model_calls` 为包装实际调用数；引用逐条经库内原文回读核对 SHA-256、正文行、文件行。
- `ask` 为控制成本只跑代表配置（18/24 组）：`cross` 与 `irrelevant` 跑两模式全部 4 组；`precise` 只跑两模式 `default`；其余 6 组只做 raw/materials（表中“未测”）。没有重试、没有并发付费批量；未出现 GLM 429。
- `mix` 的耗时包含 LightRAG 内部关键词抽取调用；同一题首次 `mix` 请求触发抽取，后续同题复用 LightRAG 缓存，所以 `mix default` 的 6.8–12.1 s 与 `mix top_k=1` 的 0.15 s 差异来自关键词缓存，不是 `top_k` 造成的加速。

## 5. 矩阵结果

缩写：`甲dispatch` = `kn438-ferry-a:raw/articles/2026-12-25-dispatch-manual.md`，`甲pier` = 甲 `pier-inventory.md`，`甲pilot` = 甲 `pilot-roster.md`，`乙dispatch` = `kn438-ferry-b:raw/articles/2026-12-25-dispatch-manual.md`，`乙pier` = 乙 `pier-inventory.md`。
`ask` 列为“状态；model_calls；引用（出处）”，全部 `model_calls` 与计数包装实际调用数一致（=1），真实 GLM。

### 5.1 `naive` 模式

| 参数 | 题 | 原始 chunks/refs/entities/relationships | 原始 chunks 来源 | 原始上下文字符 | 原始耗时 s | materials 接受/拒绝 | materials 证据（有效出处） | evidence 字符 | materials 耗时 s | ask 结果（真实 GLM） |
|---|---|---|---|---:|---:|---|---|---:|---:|---|
| default | precise | 5/5/0/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 767 | 0.083 | 10/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 442 | 0.49 | grounded；1；甲dispatch（正确） |
| default | cross | 5/5/0/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 767 | 0.078 | 10/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 442 | 0.37 | grounded；1；甲pier、乙pier（均正确） |
| default | irrelevant | 5/5/0/0 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 767 | 0.082 | 10/0 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 442 | 0.36 | insufficient_evidence；1；0（拒答） |
| top_k=1 | precise | 5/5/0/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 767 | 0.077 | 10/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 442 | 0.36 | 未测（仅 raw/materials） |
| top_k=1 | cross | 5/5/0/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 767 | 0.068 | 10/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 442 | 0.29 | grounded；1；甲pier、乙pier（均正确） |
| top_k=1 | irrelevant | 5/5/0/0 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 767 | 0.080 | 10/0 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 442 | 0.36 | insufficient_evidence；1；0（拒答） |
| chunk_top_k=1 | precise | 1/1/0/0 | 1：甲dispatch | 164 | 0.072 | 2/0 | 1：甲dispatch | 99 | 0.16 | 未测（仅 raw/materials） |
| chunk_top_k=1 | cross | 1/1/0/0 | 1：甲pier | 143 | 0.066 | 2/0 | 1：甲pier | 78 | 0.13 | insufficient_evidence；1；0（缺乙pier，拒答） |
| chunk_top_k=1 | irrelevant | 1/1/0/0 | 1：乙pier | 140 | 0.083 | 2/0 | 1：乙pier | 75 | 0.21 | insufficient_evidence；1；0（拒答） |
| top_k=1,chunk_top_k=1 | precise | 1/1/0/0 | 1：甲dispatch | 164 | 0.071 | 2/0 | 1：甲dispatch | 99 | 0.17 | 未测（仅 raw/materials） |
| top_k=1,chunk_top_k=1 | cross | 1/1/0/0 | 1：甲pier | 143 | 0.060 | 2/0 | 1：甲pier | 78 | 0.12 | insufficient_evidence；1；0（缺乙pier，拒答） |
| top_k=1,chunk_top_k=1 | irrelevant | 1/1/0/0 | 1：乙pier | 140 | 0.064 | 2/0 | 1：乙pier | 75 | 0.15 | insufficient_evidence；1；0（拒答） |

### 5.2 `mix` 模式

| 参数 | 题 | 原始 chunks/refs/entities/relationships | 原始 chunks 来源 | 原始上下文字符 | 原始耗时 s | materials 接受/拒绝 | materials 证据（有效出处） | evidence 字符 | materials 耗时 s | ask 结果（真实 GLM） |
|---|---|---|---|---:|---:|---|---|---:|---:|---|
| default | precise | 5/5/34/50 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 10113 | 6.808 | 94/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 442 | 7.08 | grounded；1；甲dispatch（正确） |
| default | cross | 5/5/34/50 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 10113 | 12.060 | 94/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 442 | 12.32 | grounded；1；甲pier、乙pier（均正确） |
| default | irrelevant | 5/5/34/50 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 10113 | 10.860 | 94/0 | 5：乙pier、乙dispatch、甲dispatch、甲pier、甲pilot | 442 | 11.14 | insufficient_evidence；1；0（拒答） |
| top_k=1 | precise | 5/5/3/2 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 1701 | 0.148 | 15/0 | 5：甲dispatch、甲pilot、乙dispatch、甲pier、乙pier | 442 | 0.43 | 未测（仅 raw/materials） |
| top_k=1 | cross | 5/5/3/3 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 1558 | 0.145 | 16/0 | 5：甲pier、乙pier、甲dispatch、乙dispatch、甲pilot | 442 | 0.37 | grounded；1；甲pier、乙pier（均正确） |
| top_k=1 | irrelevant | 5/5/3/2 | 5：乙pier、甲pilot、乙dispatch、甲dispatch、甲pier | 1330 | 0.146 | 15/0 | 5：乙pier、甲pilot、乙dispatch、甲dispatch、甲pier | 442 | 0.44 | insufficient_evidence；1；0（拒答） |
| chunk_top_k=1 | precise | 1/1/34/50 | 1：甲dispatch | 9510 | 0.175 | 86/0 | 1：甲dispatch | 99 | 0.47 | 未测（仅 raw/materials） |
| chunk_top_k=1 | cross | 1/1/34/50 | 1：甲pier | 9489 | 0.162 | 86/0 | 1：甲pier | 78 | 0.43 | insufficient_evidence；1；0（缺乙pier，拒答） |
| chunk_top_k=1 | irrelevant | 1/1/34/50 | 1：乙pier | 9486 | 0.167 | 86/0 | 1：乙pier | 75 | 0.41 | insufficient_evidence；1；0（拒答） |
| top_k=1,chunk_top_k=1 | precise | 1/1/3/2 | 1：甲dispatch | 1098 | 0.151 | 7/0 | 1：甲dispatch | 99 | 0.34 | 未测（仅 raw/materials） |
| top_k=1,chunk_top_k=1 | cross | 1/1/3/3 | 1：甲pier | 934 | 0.146 | 8/0 | 1：甲pier | 78 | 0.24 | insufficient_evidence；1；0（缺乙pier，拒答） |
| top_k=1,chunk_top_k=1 | irrelevant | 1/1/3/2 | 1：乙pier | 703 | 0.157 | 7/0 | 1：乙pier | 75 | 0.33 | insufficient_evidence；1；0（拒答） |

### 5.3 校验与引用核对

- 24 组 `materials` 中被拒绝项均为 0（`rejected_reasons: {}`），接受项全部是当前构建的已批准来源；`source-unverified`、`index-untrusted` 未出现。
- 18 组 `ask` 的 `model_calls` 均为 1，计数包装实际调用均为 1（真实 GLM，非替身），`run_ok` 全为 true，`failure_reason` 全为空，`skipped` 全为 `[]`；无 429 / provider 失败。
- 18 组中 6 组 `grounded`（`precise` 两模式 default；`cross` 两模式 default 与 `top_k=1`），12 组 `insufficient_evidence`（全部 `irrelevant` 8 组 + `cross` 的 `chunk_top_k=1` 与 `top_k=1,chunk_top_k=1` 4 组）。
- 全部 6 组 `grounded` 的引用经库内原文回读：SHA-256、正文行、文件行均一致（`matrix.json` 中 `reference_verifications` 的 `sha256_matches`/`body_lines_match_text`/`file_lines_match_text` 全为 true）。
- `cross` 的 `chunk_top_k=1`（含与 `top_k=1` 同设）只保留甲 `pier-inventory.md` 一块，丢失乙 `pier-inventory.md`；真实 GLM 在两模式下都返回 `insufficient_evidence`，回答缺乙库缆绳信息、引用 0。对照组 `default` 与 `top_k=1` 两模式均 `grounded` 并同时引用甲/乙两份清单。
- `cross` 在 `mix` 的 `chunk_top_k=1` 组中 `raw` 的实体/关系自带 `file_path`、仍可指向其他文件（`naive` 的 entities/relationships 为 0/0，无此现象），但 chunks 只有 1 块，产品证据只从 chunks 生成，所以有效出处只剩甲 `pier-inventory.md`；产品 `materials` 仍凭实体/关系 `file_path` 接受其 86 项（覆盖 5 文档）。
- 无关题在所有已实测配置（`naive`、`mix` 各 4 组，共 8 组）都返回 1 个以上 chunks / 至少 1 条通过校验的证据片段，因此都调用回答模型 1 次，再由模型返回 `insufficient_evidence`、无引用；没有任何配置做到“无关题 0 次模型调用”或“完全不返回候选”。

## 6. 判定与是否改客户端的证据建议

1. **`top_k` 是否真实生效、影响哪层**：
   - `naive`：不生效。`top_k=1` 与 default 在 chunks/references/来源/上下文/ask 状态上完全相同（均 5 chunks、5 refs、767 字符、grounded 或 insufficient 同 default）。原因是 LightRAG `QueryParam.chunk_top_k` 默认 20，`search_top_k = chunk_top_k or top_k` 始终取 20；这也解释了 #151 §7 记录的 `naive top_k=1` 仍有 5 块。
   - `mix`：`top_k` 生效在知识图谱层。`top_k=1` 把 entities 34→3、relationships 50→2/3（视题），原始上下文字符 10113→1330–1701（约降 83%–87%）；chunks 仍为 5、evidence 仍为 5 块/442 字符，`cross` 的 ask 仍 `grounded` 且正确引用甲/乙两份清单。它没有减少文本块候选，也没有让无关题跳过模型调用（仍 1 次）。
2. **`chunk_top_k` 是否真实生效、影响哪层**：
   - 两模式都真实生效在 chunks 与引用层。`chunk_top_k=1` 把 chunks/refs 5→1，evidence 5→1、evidence 字符 442→75–99，`naive` 上下文 767→140–164；`mix` 因实体/关系未变，总上下文字符仍约 9.5k（KG 占大头），但有效证据字符同样降到 75–99。
   - 代价是丢掉跨文档正确出处：`cross` 只留甲 `pier-inventory.md`，乙 `pier-inventory.md` 丢失，真实回答降为 `insufficient_evidence` 且 0 引用；对单纯问题 `precise`，原始/校验层仍命中正确甲 `dispatch-manual.md`（未跑 ask）。
   - `chunk_top_k=1` 对无关题仍返回 1 块（`naive`/`mix` 都可能是乙 `pier-inventory.md` 等无关片段），仍调用模型 1 次、拒答、无引用。
3. **是否改客户端/默认值的建议（仅建议，本次未改）**：
   - 不建议把 `chunk_top_k=1` 或 `top_k=1` 设为默认：`chunk_top_k=1` 在本固定跨文档题上直接丢正确出处；`top_k=1` 虽保住本批引用，但只测了小语料且未验证多跳/多实体问题。
   - 当前产品层没有透传 `chunk_top_k` 的能力（`NetworkQueryService.materials/ask` 与 `LightRAGClient.query_data` 仅支持 `top_k`）。若后续主控决定开放 `chunk_top_k`，需先在服务接口与客户端增加可选参数并保留默认值（`None` 不发），然后做更大语料与相关度阈值评估；仅透传不会自动改善无关题成本，因为只要返回 ≥1 块，产品仍会调用回答模型。
   - 要真正减少无关题调用与候选，应评估检索相关度分数阈值或前置“无可信高相关候选”判定（超出本单与 #151 范围），而不是把 `chunk_top_k` 降到 1。`mix` 的 `top_k=1` 能降低 KG 上下文，但同样不阻止无关题调用模型。
   - 本单没有足够的“必须改客户端”证据：`top_k` 已由客户端透传；若要采用 `chunk_top_k` 才需要加透传参数，且目前数据不支持默认开启小值。建议交主控决定是否另开单。

## 7. 失败、跳过与未验

- 产品失败项：无。重建 5/5 `succeeded`；24 组 raw/materials 与 18 组 ask 均正常返回；18 组 ask 均为真实 GLM 且 1 次调用，无 429 或模型失败；清理后 `status_counts.all == 0`。
- 计划的跳过：`precise` 在 6 个非 default 配置（`naive` 的 `top_k=1`、`chunk_top_k=1`、两者；`mix` 同三类）只做了 raw/materials，未跑 `ask`（成本控制，见 4 节）。
- 未验/限定：
  - 未测其他模式（`local`/`global`/`hybrid`/`bypass`）、其他 `top_k` 值（如 2、5、10）、`chunk_top_k` 2–4 或多题不同候选取值；未测更大语料、多网络共享容器、并发重建。
  - 未测 LightRAG 内部关键词抽取/实体抽取的模型调用次数与 token 成本；`mix` 原始耗时包含关键词抽取，且同题第二次起命中 LightRAG 关键词缓存，故表中 `mix` 耗时只反映当次实测、不用于断言参数对耗时的因果影响。
  - 服务端 8795 只用于 HTTP 建库/上传/建网/选库；矩阵与 ask 是在进程内直接调用同一产品类完成（`files` 库根有排他进程锁，避免与常驻服务并发冲突）。未另跑浏览器页面 `/page/ask`。
  - 临时脚本问题（非产品缺陷）：`setup.py` 首次运行页面 POST 因未带 `Origin`/`Sec-Fetch-Site` 被页面同源校验 403 拒绝，脚本补头后重跑成功（退出码 0）；不影响产品代码与数据。
- 未发现 `materials` 拒绝原因异常；所有来源都在当前构建内且映射为 `approved`，所以 24 组拒绝数均为 0。

## 8. 发现的问题与需要主控知道的事实

1. **`naive` 的 `top_k` 被 LightRAG 默认 `chunk_top_k=20` 掩盖**：只传 `top_k=1` 仍返回全部块；若上层把 `top_k` 当作文本块上限用于 `naive`，会误判召回不变。要限制文本块必须传 `chunk_top_k`（或改 LightRAG 默认配置，但本单不改容器）。
2. **产品当前没有 `chunk_top_k` 透传**：`LightRAGClient.query_data` 与 `NetworkQueryService.materials/ask` 只有 `top_k`。本次只能在测试脚本包装层注入验证，说明产品即使想用 `chunk_top_k` 也需先补接口。
3. **`chunk_top_k=1` 丢正确出处且不阻止无关题调用模型**：跨文档题只剩一个来源、答案降为 `insufficient_evidence`；无关题在所有配置下都返回候选并调用模型 1 次。与 #151 §7.1“已建非空网络无关题仍调用模型”一致，阈值/前置过滤需另行设计。
4. **`mix` 中 `top_k=1` 主要限制 KG 层**：实体/关系数大幅下降、chunks/证据/正确引用保持不变；是否作为成本优化默认值需要更广问题集验证，不能按本单小样本定默认。
5. **原始 `mix` 的 entities/relationships 都自带 `file_path`，产品优先用它**：本次 `mix` 原始响应 34/34 实体、50/50 关系均带 `file_path`，并同时带内部 `source_id`（chunk id）；产品 `query.py::_entry_sources` 优先用 `file_path`，只有 `file_path` 缺失时才回退 `source_id → chunk_sources`。因此 `mix chunk_top_k=1` 时 chunks 虽只剩 1 块，实体/关系仍凭 `file_path` 指向 5 份文档，`materials` 仍接受全部 86 项。本次证据汇总按同类规则优先 `file_path`，缺失时才按 `document_id`/`chunk_id` 还原，不影响产品校验。另原始 `mix` 响应顶层 `metadata` 才有 `processing_info`，`data` 内没有 metadata；证据汇总按响应顶部读取。

## 9. 复现命令与证据

- 临时目录：`/private/tmp/lore-kn-438/`（脚本、`state.json`、`libraries/`、`runtime/`、`evidence/`；证据 JSON 不含密钥、真实个人资料或生产数据）。
- 关键命令（环境变量按第 1 节设置；密钥只经命令替换给服务进程，不落盘/不打印）：
  - 建库/迁移：`.venv/bin/python` 调 `network_migrate.apply("postgresql://postgres@127.0.0.1:5434/lore_kn_438")` → `['0001_network', '0002_network_index']`，退出码 0。
  - 建固定资料与网络（真实服务 8795）：`.venv/bin/python /private/tmp/lore-kn-438/setup.py`，退出码 0。
  - 唯一一次重建：`PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-438/rebuild.py`，退出码 0，366.95 s。
  - 矩阵 + 代表性 ask：`PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-438/matrix.py`，退出码 0，24 组 raw/materials + 18 组真实 GLM ask。
  - 清理：`PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-438/cleanup.py`，退出码 0。
- 证据文件：
  - `/private/tmp/lore-kn-438/evidence/rebuild.json`（重建报告、映射、状态）
  - `/private/tmp/lore-kn-438/evidence/matrix.json`（24 组 raw 摘要 + materials 校验结果 + 18 组 ask 明细与引用回读）
  - `/private/tmp/lore-kn-438/evidence/doc-map.json`（5 个 file_source/document_id/库/路径映射）
  - `/private/tmp/lore-kn-438/evidence/raw/*.json`（24 份脱敏原始请求体与响应，按 `<mode>__<config>__<question>.json`）
  - `/private/tmp/lore-kn-438/evidence/cleanup.json`（删除 5 份文档耗时、track 清空、`status_counts.all==0`）
  - `/private/tmp/lore-kn-438/state.json`、`/private/tmp/lore-kn-438/{setup,rebuild,matrix,cleanup}.py`

## 10. 清理与保留

- LightRAG 9624：用 `DELETE /documents/delete_document` 删除本次 5 份合成文档，每份 0.52–0.54 s，5 个 track 均返回 `[]`；最终 `POST /documents/paginated`：`status_counts.all == 0`、`total_count: 0`、`documents: []`（`cleanup.json`）。容器未启停、未改，未碰 9621–9623、9625–9628。
- PostgreSQL `lore_kn_438` 按任务约定保留供复核（`network` 1、`network_library` 2、`network_source` 5、`network_index_build` 1、`network_index_document` 5）；未触碰其他库。
- 专用服务 8795 已停止，无监听残留；`/private/tmp/lore-kn-438/` 保留供复核，可整目录删除。
- 回退：本次只新增本文；`git revert` 本文所在提交或关闭 PR 即可，不影响产品运行。
