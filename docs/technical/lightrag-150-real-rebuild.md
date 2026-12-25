# #150 真实 LightRAG 重建与查询实测记录

日期：2026-12-25。执行：macOS 本地独立执行会话（不是离线替身）。只使用 `tests/network/sample_data.py`
的合成样例及其合成变体，未用真实个人资料、生产库或密钥值。分支 `kn/150-real-rebuild`，基线
`origin/feature/knowledge-network` `d3ef676`。本文为新增文档，未改动代码、测试或契约。

## 1. 环境

| 项 | 实际值 |
|---|---|
| LoreLibrary | 工作树 `lore-kn-150-real`，提交 `d3ef676`，`files` 存储；用进程内 `TestClient`（`create_app(storage=FILES, ...)`），未启动 HTTP 服务进程 |
| LoreLibrary 临时目录 | `/private/tmp/lore-kn-150{,b,c,d}/libraries` 与 `.../runtime`（真实路径，不用 `/tmp` 符号链接） |
| LightRAG 容器 | `lightrag-kn-real`（由二期主控预先启动），`127.0.0.1:9623` |
| LightRAG 镜像 | `ghcr.io/hkuds/lightrag:v1.5.8` |
| 镜像 digest | `ghcr.io/hkuds/lightrag@sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG 版本（`/health`） | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"` |
| LightRAG 数据目录 | 容器挂载 `~/.local/share/stellatopia/runtime/knowledge-net/lightrag/real-150/{inputs,rag_storage}`；每轮前后用公开接口清空并核对 `status_counts.all == 0` |
| 生成模型 | `LLM_BINDING=openai`（OpenAI 兼容），`LLM_MODEL=glm-5.4`，host `https://open.bigmodel.cn/api/coding/paas/v4` |
| 向量模型 | `EMBEDDING_BINDING=ollama`，`EMBEDDING_MODEL=bge-m3`，host `http://host.docker.internal:11440` |
| 存储后端 | `kv_storage`/`doc_status_storage`/`config_storage: JsonKVStorage`，`graph_storage: NetworkXStorage`，`vector_storage: NanoVectorDBStorage`；`enable_llm_cache: true`，`enable_rerank: false` |
| 鉴权 | 请求带 `X-API-Key` 头；值由 `LightRAGClient(key_command=("cat", "~/.config/stellatopia/secrets/lightrag.key"))` 或同文件读取后放入请求头，未打印、未写库、未写入本文或日志 |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`（映射容器 5432），loopback 以 `postgres` 超级用户可连（trust） |
| 数据库隔离方式 | 每轮新建临时库 `lore_kn150*` 与最小权限角色 `kn150*`（仅 `CONNECT`/`public` 用法与默认表增删改查），用管理员连接执行 `lore_library.network_migrate.apply`（应用 `0001_network`、`0002_network_index`）；轮末终止连接并 `DROP DATABASE`/`DROP ROLE`；未触碰库 `lore_knowledge_net`，结束时核对无残留库与角色 |

## 2. 启动、停止与清理命令

LightRAG 容器由主控预先启动，本次实测全程保持运行，未启停、未触碰 `lightrag-kn-probe-a/b`。如需停止/再起：

```sh
docker stop lightrag-kn-real
docker start lightrag-kn-real
```

清空本次写入 LightRAG 的文档（实测结束已执行并核对为空）：

```sh
K=$(cat ~/.config/stellatopia/secrets/lightrag.key)
# 列出文档 id
curl -sS -X POST http://127.0.0.1:9623/documents/paginated -H "X-API-Key: $K" \
  -H 'Content-Type: application/json' -d '{"page":1,"page_size":100}'
# 按 id 删除（delete_file=false，不删 inputs）
curl -sS -X DELETE http://127.0.0.1:9623/documents/delete_document -H "X-API-Key: $K" \
  -H 'Content-Type: application/json' -d '{"doc_ids":["<doc-id>"],"delete_file":false,"delete_llm_cache":false}'
```

LoreLibrary 未启动单独进程，无需停止。临时 PostgreSQL 库/角色在每轮脚本 `finally` 中删除；核对命令：

```sh
docker exec lore-kn-pg16 psql -U postgres -h 127.0.0.1 -p 5432 -Atc \
  "select datname from pg_database where datname like 'lore_kn150%'; select rolname from pg_roles where rolname like 'kn150%';"
```

临时目录 `/private/tmp/lore-kn-150/`（脚本 `run.py`/`run2.py`/`run3.py`/`run4.py` 与脱敏证据 `evidence/`）和
`/private/tmp/lore-kn-150{b,c,d}/` 可整目录删除。

## 3. 实际步骤

四轮都以同一流程建两座合成库、上传文件、用 `NetworkService` 建网并选库（首次选库把已有来源标为
`approved`），再用 `LightRAGClient("http://127.0.0.1:9623", key_command=("cat", KEY_FILE), timeout=60,
poll_timeout=900, poll_interval=1.0)` 构造 `NetworkIndexService` 调 `rebuild` / `query`。

脚本（临时文件，不在仓库）：

- `/private/tmp/lore-kn-150/run.py`：原样例（两库 `shared-notes.md` 各含唯一词，`common-glossary.md` 两库逐字节相同）。
- `/private/tmp/lore-kn-150/run2.py`：两库词表首行改为各自库名、其余相同（四份字节均不同）。
- `/private/tmp/lore-kn-150/run3.py`：同 run2 的 gen1；随后每库重传同名新内容（实际路径为
  `raw/articles/2026-12-25-common-glossary-2.md`、`raw/articles/2026-12-25-shared-notes-2.md`），对旧来源
  `POST /v1/libraries/{id}/sources/{old_id}/expire` `{"replaced_by": new_id}`（HTTP 200），
  `service.refresh` 得到 4 条 `pending`，逐条 `approve`，再 rebuild gen2。
- `/private/tmp/lore-kn-150/run4.py`：两库各一份内容互不重叠的文档（甲库原 `shared-notes.md`；乙库新合成
  `b-only.md`，仅含 `brimselk4`/`orvath9` 与甲库不同的词汇），重建后直接查询并回源。

调用形态（`key_command` 即上表方式；本轮未另发手工 curl，全部经 `LightRAGClient` / 同请求头的原始 HTTP 辅助读取）：

```python
report = index.rebuild(network["id"])  # POST /documents/text，轮询 /documents/track_status/{id}
status = index.status(network["id"])  # 最新构建与逐文档结果
result = index.query(network["id"], "velunara7 的合成盘点结果是什么？")  # POST /query/data，mode="mix"
```

## 4. 两次重建结果与耗时

### 4.1 轮 A：原样例（两库 `common-glossary.md` 同字节）

| 项 | 第 1 次（gen1） | 第 2 次（gen2） |
|---|---|---|
| 耗时 | 136.14 s | 5.38 s |
| 状态 | `failed` | `failed` |
| 文档总数/成功/失败 | 4 / 2 / 2 | 4 / 2 / 2 |
| 错误 | `processing_failed: Identical content already exists under another filename. Original doc_id: doc-f398ff908174424e34a237c89c948432, Status: DocStatus.PROCESSED` | `processing_failed: Identical content already exists under another filename. Original doc_id: doc-2e65662ca309bd3e27d8d09677b1e5d8, Status: DocStatus.PROCESSED` |
| `skipped` | `[]` | `[]` |

过程：两库各 2 份、共 4 个 item，按 `item_key` 顺序处理。乙库 `shared-notes.md` 先处理时，甲库两份已
`processed`；处理到两库第二份同内容 `common-glossary.md` 时，LightRAG 在 track_status 里返回该文档
`status: failed`、`id: dup-<hash>`（错误指向已处理的原始 doc id），`wait_processed` 返回 `failed`，构建中止；
剩余 item 标 `not attempted`。因 `failure` 非空，触发回滚清理：本轮已插入文档全部删除并 `deleted_at` 置位；
两轮结束后 LightRAG `/documents/paginated` 为空（`all: 0`），旧文档 track_status 也都为空。

### 4.2 轮 B：四份内容均不同，不改源连续重建两次

| 项 | 第 1 次（gen1） | 第 2 次（gen2） |
|---|---|---|
| 耗时 | 171.61 s | 1.21 s |
| 状态 | `succeeded` | `failed` |
| 文档总数/成功/失败 | 4 / 4 / 0 | 4 / 0 / 4 |
| `skipped` | `[]` | `[]` |
| 错误 | 无 | `processing_failed: Identical content already exists under another filename. Original doc_id: doc-ff54eceb34fd4f104ad492df3384c1c2, Status: DocStatus.PROCESSED` |

gen1 四个文档 `file_source`、`track_id`、文档 id：

| `file_source` | `track_id` | LightRAG 文档 id |
|---|---|---|
| `stellatopia-item-6f896de8e17c7df1803de062-g1` | `insert_20261225_063831_5ade9b71` | `doc-ff54eceb34fd4f104ad492df3384c1c2` |
| `stellatopia-item-457607956b090c10bc065de2-g1` | `insert_20261225_063911_0369cfdd` | `doc-47f7e8db2dbcfb084afd16330fc5b59f` |
| `stellatopia-item-dd33dc9ae3957e19c769be94-g1` | `insert_20261225_064026_e9125b37` | `doc-a0e7803b341fa846310d637570a88bb1` |
| `stellatopia-item-de95368578ac5f2bd4473031-g1` | `insert_20261225_063912_9365980e` | `doc-751ef2b0d79ff8dd116fc42bf7d9c082` |

gen2 第一个文档提交后被 LightRAG 以“相同内容已存在于 `doc-ff54…`（gen1 同一内容）”拒绝，标记失败后中止；
gen2 已插入的残留文档（`dup-8870…`）被清理，LightRAG 中只剩 gen1 的 4 份 `processed` 文档；最新构建为
`failed`，`index.status` 为 `paused`，`index.query` 抛 `NetworkError("index-paused")`。

### 4.3 轮 C：gen1 成功后改源（替换 + 过期 + 批准），再重建 gen2

| 项 | 第 1 次（gen1） | 第 2 次（gen2） |
|---|---|---|
| 耗时 | 203.15 s | 202.89 s |
| 状态 | `succeeded` | `succeeded` |
| 文档总数/成功/失败 | 4 / 4 / 0 | 4 / 4 / 0 |
| `skipped` | `[]` | 6 条（见下） |

gen2 的 6 条 `skipped` 都是真实报告：每库 1 条被 `superseded` 的旧来源（`kind: raw`，`reason:
"source-unverified"`，detail `source status is superseded`），共 4 条；每库 1 条 `lore/relations.jsonl` 的
`source-supersedes` 行被丢弃（`kind: relations`，`reason: "unapproved_source"`，`dropped_rows: 2`），共 2 条
（这两行由 `expire` 写进来源关系文件，指向旧来源路径，未通过 `approved_by_path` 校验）。

gen2 四个文档（均为 `-g2`）：

| `file_source` | `track_id` | LightRAG 文档 id |
|---|---|---|
| `stellatopia-item-7ac9e11768c377d863cd571c-g2` | `insert_20261225_064736_71552c82` | `doc-c74a7d40142c13037760089a53db5cf0` |
| `stellatopia-item-51ea10c5102c8b4f56fee243-g2` | `insert_20261225_064843_060c14a2` | `doc-722a181f11d854232d846915800daff5` |
| `stellatopia-item-5e21eeba2cd3320e0861cef6-g2` | `insert_20261225_064931_4b4e93dd` | `doc-cb87daf35f4563912a34f9e20ac6ecac` |
| `stellatopia-item-48353acf950305caf44b1520-g2` | `insert_20261225_065013_1dba7def` | `doc-ceb7bd685ed74e3a30ca1f4ebef54b43` |

gen1 四个 `track_id`（`insert_20261225_064410_ee98f0c8`、`insert_20261225_064450_7f6785b9`、
`insert_20261225_064647_b2128563`、`insert_20261225_064600_3871a955`）在 gen2 完成后查询
`GET /documents/track_status/{id}` 均为 `documents: []`；gen1 文档 id
（`doc-675ed7…`、`doc-90d0ec…`、`doc-2a54cf…`、`doc-512fb1…`）已不在 `/documents/paginated` 中；
LightRAG 恰有 4 份 `processed` 文档，全部为当前代 `-g2`，无重复、无旧代残留，`file_path` 原样等于
`file_source`（扁平唯一名下 LightRAG 未再出现 #357 的裸文件名问题）。

### 4.4 轮 D：两库各一份互不重叠文档，验证查询与回源主路径

| 项 | 第 1 次（gen1） |
|---|---|
| 耗时 | 55.88 s |
| 状态 | `succeeded` |
| 文档总数/成功/失败 | 2 / 2 / 0 |
| `skipped` | `[]` |

| `file_source` | `track_id` | LightRAG 文档 id |
|---|---|---|
| `stellatopia-item-4f13dbd5cdb221e5bf5429f5-g1` | `insert_20261225_065312_e573db49` | `doc-3d9d70d6f720df41c8a3559f4680408c` |
| `stellatopia-item-3578a78cd829e3fb68a413f4-g1` | `insert_20261225_065311_e456647e` | `doc-37d51ed3bb6cdb87ad78991540964d82` |

## 5. 查询与回源核对

轮 C gen1/gen2 各发 6 条 `NetworkIndexService.query`（`mode="mix"`）：`velunara7 的合成盘点结果是什么？`、
`quenlow3 的合成负责人是谁？`、`brimselk4 的合成盘点结果是什么？`、`orvath9 的合成负责人是谁？`、
`同名记录 shared-notes.md 里写了什么？`、`通用词表里写了什么？`。**12 次全部失败**为
`NetworkError("index-untrusted", "LightRAG returned a document outside the current build")`；同一请求的原始
`POST /query/data` 均 `status: "success"`，返回 4 chunks、4 references、15–16 entities、12–18 relationships。

原因（原始响应直接可见）：LightRAG 把同时出现在多份文档 chunk 里的实体合并为一条，其 `file_path` 不再是
单个值，而是用 `<SEP>` 连接的单字符串，如：

```json
{"entity_name": "Source Identity",
 "file_path": "stellatopia-item-41bf9e53d2500f11c303e9dd-g1<SEP>stellatopia-item-a2fa0a2ba587af58adf54d3a-g1",
 "source_id": "doc-675ed7fc0f9fe0b03a1c317776e161eb-chunk-000<SEP>doc-512fb1baecee76826f11ac4f27a4a725-chunk-000"}
```

`lore_library/network/rebuild.py` 的 `_entry_file_source` 先看 `file_path` 字符串，把整串（含 `<SEP>`）当作
一个 `file_source`，在 `by_source` 中查不到 → 判为当前构建之外的文档 → 整份响应用 `index-untrusted` 拒绝。
即使先按 `<SEP>` 拆开，它仍对应两份文档（多路径），按现有规则也返回 `None` 并触发同一拒绝。因此轮 C
（两库各有同名/共有词表，图内必然出现跨文档实体）中查询接口完全不可用。轮 B gen1 同样存在跨文档实体，
因此未在 `succeeded` 状态上再查（其 gen2 失败后查询为 `index-paused`）。

轮 D（两份内容互不重叠的文档）中，原始响应没有任何 `<SEP>`，6 条 `NetworkIndexService.query` 全部
`status: "mapped"`，每次 18 items（2 chunks + 2 references + 8 entities + 6 relationships），耗时
0.15–9.63 s；原始 `/query/data` 返回形状一致（同一 `chunks`/`references`/`entities`/`relationships` 条目数）。

回源核对（轮 D，12 个 chunk item，覆盖 6 次查询）：

- 每个 item 的 `document` 由 `file_source` 经当前构建映射回 `library_id` + `source_id` + `path`；
  与原始响应 `file_path` 一致（`file_path` 就是 `stellatopia-item-…-g1`）。
- 用 `library.source(source_id)` 回读原文与 `item["text"]` 比较：**逐字节相等 0/12，去末尾换行后相等 12/12**；
  每份原文比 chunk 正文多 1 个末尾换行（甲库 53 vs 52 字符，乙库 61 vs 60 字符），与 #357 结论一致。
- 唯一词归属：甲库来源的 chunk 只含 `velunara7`/`quenlow3`，乙库来源的 chunk 只含 `brimselk4`/`orvath9`；
  没有把甲库内容映射到乙库来源或反之的错误映射。注意本网络同时选择了两库，LightRAG 返回两条 chunk 时
  两条来自不同库，这是网络范围本身包含两库，不是串库。
- 原始响应字段：`chunks[]` 有 `chunk_id`/`content`/`file_path`/`reference_id`（无 `chunk_index`）；
  `references[]` 只有 `reference_id`/`file_path`（无 `content`）；实体/关系带 `description`、`source_id`、
  `file_path`、`created_at`，关系另带 `keywords`/`weight`；`metadata` 无 `processing_time`，含
  `query_mode`/`keywords`/`processing_info`（与 #357 记录一致）。
- 对照原始响应与 `NetworkIndexService.query` 结果：轮 D 中实体的 `text` 取 `description`，条目顺序与
  `index` 保持一致；`references`/`chunks` 文本取 `content`；结果 `documents` 去重后为两份来源。
- 删除后的 `track_status`：旧代文档被删除后 `GET /documents/track_status/{旧track_id}` 返回空列表
  （`documents: []`），LightRAG 无残留文档；被 LightRAG 拒绝的重复文档清理后同样为空。

## 6. 真实行为差异与发现

1. **LightRAG v1.5.8 拒绝“相同字节、不同文件名”的文档。** 原样例两库 `common-glossary.md` 逐字节相同，
   第二份在 `wait_processed` 得到失败（错误 `Identical content already exists under another filename.
   Original doc_id: …, Status: DocStatus.PROCESSED`，文档 id 形如 `dup-<hash>`）。#150 只为每份 item
   生成网络内唯一 `file_source`，未规避按内容的去重，导致原样例两次重建都 `failed` 并回滚清空。最小复现：
   同一 LightRAG 网络内送入两份字节相同、`file_source` 不同的文本（如轮 A）。影响：两库共享同字节词表等
   真实场景无法重建。
2. **旧代文档在新代全部处理后才删除，导致“内容未变的重建”必然失败。** 轮 B gen2 在 1.21 s 失败，
   LightRAG 以 gen1 同内容文档（不同文件名）为由拒绝 gen2 首个文档。任何未改动来源的网络第二次 `rebuild`
   都会失败；失败后最新构建为 `failed`、查询 `index-paused`，虽然旧代文档仍在 LightRAG 中。最小复现：
   轮 B（gen1 成功后不改源再 `rebuild` 一次）。只有像轮 C 那样先替换全部来源内容，gen2 才能成功。
3. **跨文档实体/关系的 `<SEP>` 导致查询整体 `index-untrusted`。** 轮 C 12/12 次查询失败，轮 D（无跨文档
   实体）全部成功。LightRAG 实际返回的 `file_path` 是 `<SEP>` 连接的单字符串（不是列表），`source_id`
   同为 `<SEP>` 连接；当前 `_entry_file_source` 把整串当 `file_source` 查映射而失败。影响：只要网络内
   不同文档共享至少一个实体/关系（真实资料中很常见），查询就不可用。
4. **片段正文去末尾换行。** 与 #357 一致：12/12 chunk 与回读原文“去掉末尾换行后相等”，严格逐字节 0/12。
   #150 的 `query` 不修改文本，直接用 LightRAG `content`。
5. **`file_source` 扁平唯一名被 LightRAG 原样回显。** 实测 `chunks`/`references`/`entities`/`relationships`
   的 `file_path` 均为 `stellatopia-item-<hash>-gN`，无目录前缀，也没有 #357 的裸文件名冲突。
6. **失败与清理行为。** 重复内容失败时能触发回滚：已处理文档被删除（track_status 变空），未处理文档标
   `not attempted`，`deleted_at` 均置位；LightRAG 最终为空。重建耗时受 LLM 抽取与缓存影响明显：原样例
   gen1 136 s、gen2 5.38 s（同内容命中 LLM 缓存）；轮 C 两代各约 203 s；轮 D 55.88 s（甲库内容命中缓存）。
   被拒绝文档在 track_status 中的 id 为 `dup-…`，错误消息里引用原始 `doc_id`。

## 7. 失败、跳过与未验项

- 失败：轮 A 两次重建失败（同字节去重）；轮 B gen2 失败（跨代同内容去重）；轮 C 12 次查询因 `<SEP>`
  跨文档实体全部 `index-untrusted`（不是构建失败）。所有失败均保留原始证据。
- 跳过：轮 A/B 与轮 C gen1 `skipped: []`；轮 C gen2 跳过 6 条（4 条 superseded 旧来源 + 2 条关系行）。
- 未验：未上传 Wiki 文章、未编译 Wiki，Wiki/关系过滤只观察到 `expire` 产生的 2 条 `source-supersedes`
  行被 `unapproved_source` 丢弃；未主动制造插入失败、处理超时、删除失败等故障路径；未验证 `top_k` 参数
  与 `local`/`global`/`naive`/`bypass` 模式；未测“部分文档失败后下一次重建重试清理”的专门场景。
- 未改动 `lore_library/` 产品代码；本文如实记录，不调整代码来迁就实测。

## 8. 结论

- **按「Mac 上用真实 LightRAG 实际重建两次并核对命中与来源」的验收口径：不通过。**
  - 原样例（两库同字节词表）两次重建均失败；
  - 四份异内容文档 gen1 成功，但未改源直接重建（gen2）因跨代同内容去重失败；
  - 只有先替换全部来源（轮 C）gen2 才成功；此时旧代删除与“只剩当前代”得到验证（旧 track 为空、旧
    doc id 消失、仅 4 份 `-g2`），但该网络的查询因跨文档 `<SEP>` 实体全部被 `index-untrusted` 拒绝；
  - 查询与回源映射的代码路径在轮 D（两份互不重叠文档）可用：6 次查询均 `mapped`，12/12 chunk 去末尾
    换行后与原文一致、来源按库映射正确、唯一词不串库；但该结果不能覆盖轮 C 的典型跨文档实体场景。
- 已确认的正向行为：扁平 `file_source` 原样回显、失败回滚清理、成功时旧代删除、从 `file_source` 映射回
  `library_id`/`source_id` 并回读原文、查询结果保留原始条目顺序与源信息。
- 交二期主控决定：是否修 #150 对这些真实 LightRAG 行为的处理（同字节去重、重建时旧代删除次序、跨文档
  `<SEP>` 映射），修复前建议不把该索引接口视为可用的真实重建/查询能力。

## 9. 回退与清理

- 提交回退：`git revert` 本文所在提交或关闭所在 PR；不影响产品代码。
- 本次实测未留下运行中的 LoreLibrary 进程、临时数据库或角色；LightRAG 容器 `lightrag-kn-real` 按要求保持
  运行，工作目录已清空（`status_counts.all == 0`）。
- 未触碰 `lightrag-kn-probe-a/b`、`lore-kn-pg16` 的 `lore_knowledge_net` 库及其他会话临时库。
- 临时目录 `/private/tmp/lore-kn-150/`（含脚本与脱敏 JSON 证据）、`/private/tmp/lore-kn-150b`、
  `/private/tmp/lore-kn-150c`、`/private/tmp/lore-kn-150d` 可删除；如需复现，可按第 3 节重跑。
