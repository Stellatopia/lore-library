# #357 真实 LightRAG 对照实测记录

日期：2026-12-25。执行：macOS 本地独立会话（不是离线替身）。只使用 `tests/network/sample_data.py`
生成的合成样例，未用真实个人资料。分支 `kn/357-real-run`，基线 `origin/feature/knowledge-network`
`54bfcb0`。本文为新增文档，未改动代码、测试或契约。

## 1. 环境

| 项 | 实际值 |
|---|---|
| LoreLibrary | 工作树 `lore-kn-357-run`，提交 `54bfcb0`，`files` 存储（不连数据库） |
| LoreLibrary 监听 | `127.0.0.1:8797` |
| LoreLibrary 临时目录 | `/private/tmp/lore-kn-357/service/{library-root,source-root,runtime}`（仓库外） |
| LightRAG 镜像 | `ghcr.io/hkuds/lightrag:v1.5.8` |
| 镜像 digest | `ghcr.io/hkuds/lightrag@sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG 版本 | `core_version: 1.5.8`，`api_version: 0355` |
| 合成库甲容器/端口 | `lightrag-kn-probe-a`，`127.0.0.1:9621`；数据目录 `~/.local/share/stellatopia/runtime/knowledge-net/lightrag/probe-a/rag_storage` |
| 合成库乙容器/端口 | `lightrag-kn-probe-b`，`127.0.0.1:9622`；数据目录 `~/.local/share/stellatopia/runtime/knowledge-net/lightrag/probe-b/rag_storage` |
| 生成模型 | `LLM_BINDING=openai`（OpenAI 兼容），`LLM_MODEL=glm-5.4`，host `https://open.bigmodel.cn/api/coding/paas/v4` |
| 向量模型 | `EMBEDDING_BINDING=ollama`，`EMBEDDING_MODEL=bge-m3`，`EMBEDDING_DIM=1024`，host `http://host.docker.internal:11440` |
| 存储后端（`/health` 实际报告） | `kv_storage`/`doc_status_storage`/`config_storage: JsonKVStorage`，`graph_storage: NetworkXStorage`，`vector_storage: NanoVectorDBStorage`；`enable_rerank: false`；`enable_llm_cache: true` |
| 鉴权 | 请求带 `X-API-Key` 头（值读自本机密钥文件，未写入仓库或本文）；容器 `/health` 实际报告 `auth_mode: "disabled"` |

## 2. 启动与停止命令

LoreLibrary 隔离服务（在 `lore-kn-357-run` 根目录执行，后台）：

```sh
LORE_LIBRARY_STORAGE=files \
LORE_LIBRARY_ROOT=/private/tmp/lore-kn-357/service/library-root \
LORE_LIBRARY_HOST=127.0.0.1 \
LORE_LIBRARY_PORT=8797 \
LORE_LIBRARY_SOURCE_ROOT=/private/tmp/lore-kn-357/service/source-root \
LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-357/service/runtime \
LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd \
NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
nohup uv run python -m lore_library > /private/tmp/lore-kn-357/service.log 2>&1 &
echo $! > /private/tmp/lore-kn-357/service.pid
```

启动时遇到两次拒绝，均已记录并按真实报错修正：

1. 未设 `LORE_LIBRARY_ROOT`：`Service startup refused: LORE_LIBRARY_ROOT is required when the storage is files`。
2. 把上述根设为 `/tmp/lore-kn-357/...`：`StartupRefused: symbolic-link: tmp`；改用真实路径 `/private/tmp/...` 后正常启动。

停止 LoreLibrary：

```sh
kill "$(cat /private/tmp/lore-kn-357/service.pid)"
```

LightRAG 容器（由二期主控预先启动，运行中；如需停止）：

```sh
docker stop lightrag-kn-probe-a lightrag-kn-probe-b
```

## 3. 实际步骤与命令

### 3.1 生成合成样例

```sh
PYTHONPATH=tests uv run python -m network.sample_data --out /tmp/lore-kn-357-samples
```

上传字节的 sha256（与正式调用返回的 `Source.sha256` 一致；上传的原文长度分别是 101、100、107 字节，服务返回的 `Source.byte_size` 536、535、597 含库生成的 front matter）：

- `library-a/shared-notes.md`：`f0df681b7fe5018d7158b88c18851294bf787d6ab5cd49a49604702dcc4ff264`（原文 101 字节；`byte_size` 536）
- `library-b/shared-notes.md`：`31cb54bb338c18697743b0faa30172c28c106f46c205846ecf2aa17b15bf1f3a`（原文 100 字节；`byte_size` 535）
- 两库 `common-glossary.md`：`f014ed231826ac87fc1d278afd462072156861de8353d254d84f9ad8b70145cd`（原文 107 字节；`byte_size` 597）

### 3.2 建库与上传（LoreLibrary 公开接口）

```sh
curl -sS -X POST http://127.0.0.1:8797/v1/libraries -H 'Content-Type: application/json' \
  -d '{"name":"synthetic-a","title":"合成库甲","description":"issue 357 合成样例：同名文件与唯一词"}'
curl -sS -X POST http://127.0.0.1:8797/v1/libraries -H 'Content-Type: application/json' \
  -d '{"name":"synthetic-b","title":"合成库乙","description":"issue 357 合成样例：同名文件与唯一词"}'

# 每库两份
curl -sS -X POST "http://127.0.0.1:8797/v1/libraries/$LIB_ID/sources?filename=shared-notes.md" \
  -H 'Content-Type: application/octet-stream' --data-binary @/tmp/lore-kn-357-samples/library-a/shared-notes.md
# common-glossary.md 同理；library-b 用 library-b 目录
```

实际返回（库与来源）：

| 库 | `library_id` | 来源文件 | `Source.id` / `sha256` | `Source.path` | `Source.version` | `byte_size` / `line_count` |
|---|---|---|---|---|---|---|
| synthetic-a | `fbb78c44-7bd0-4517-8154-472ed0b56e2c` | `shared-notes.md` | `f0df681b7fe5018d7158b88c18851294bf787d6ab5cd49a49604702dcc4ff264` | `raw/articles/2026-12-25-shared-notes.md` | 2 | 536 / 4 |
| synthetic-a | 同上 | `common-glossary.md` | `f014ed231826ac87fc1d278afd462072156861de8353d254d84f9ad8b70145cd` | `raw/articles/2026-12-25-common-glossary.md` | 3 | 597 / 3 |
| synthetic-b | `f17ff472-4117-4470-a0b1-18ddb46dbb49` | `shared-notes.md` | `31cb54bb338c18697743b0faa30172c28c106f46c205846ecf2aa17b15bf1f3a` | `raw/articles/2026-12-25-shared-notes.md` | 2 | 535 / 4 |
| synthetic-b | 同上 | `common-glossary.md` | `f014ed231826ac87fc1d278afd462072156861de8353d254d84f9ad8b70145cd` | `raw/articles/2026-12-25-common-glossary.md` | 3 | 597 / 3 |

`Source.version` 为加入该原始文件的提交在库历史中的修订号；两库同一天上传同名文件，路径与
`common-glossary.md` 的来源编号相同，符合准备文档第 1 节。列表用 `GET /v1/libraries/{id}/sources` 核对。

### 3.3 导入 LightRAG（`POST /documents/text`，`file_source` = 服务返回的 `Source.path`）

```sh
K=$(cat ~/.config/stellatopia/secrets/lightrag.key)
curl -sS -X POST http://127.0.0.1:9621/documents/text \
  -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  --data-binary @- <<'JSON'
{"text":"# 同名记录\n\nvelunara7 的合成盘点结果是 12 箱。\nquenlow3 的合成负责人是甲组。\n","file_source":"raw/articles/2026-12-25-shared-notes.md"}
JSON
# 每座库两份：甲用 9621，乙用 9622；乙 shared-notes 的 text 为 brimselk4/orvath9 那份。
# 轮询：curl -sS -H "X-API-Key: $K" http://127.0.0.1:9621/documents/track_status/$TRACK_ID
```

实际结果（`insert` 状态均为 `success`，无重试、无报错，文档状态均为 `processed`，每份 1 个 chunk）：

| 库 | 文件 | `file_source` | `track_id` | 文档 id | 耗时 | 轮询次数 |
|---|---|---|---|---|---|---|
| a | `shared-notes.md` | `raw/articles/2026-12-25-shared-notes.md` | `insert_20261225_041617_78351471` | `doc-3ebc2cc8f1375a6edf94df3e6fe98188` | 82.88 s | 41 |
| a | `common-glossary.md` | `raw/articles/2026-12-25-common-glossary.md` | `insert_20261225_041739_dfc7768e` | `doc-489f16c0de4f2475ae568c4813b51aa1` | 22.19 s | 11 |
| b | `shared-notes.md` | `raw/articles/2026-12-25-shared-notes.md` | `insert_20261225_041802_cac2f988` | `doc-3ebc2cc8f1375a6edf94df3e6fe98188` | 64.87 s | 32 |
| b | `common-glossary.md` | `raw/articles/2026-12-25-common-glossary.md` | `insert_20261225_041906_5f789773` | `doc-489f16c0de4f2475ae568c4813b51aa1` | 28.15 s | 14 |

**真实差异 1：LightRAG 保留并回显的是裸文件名。** 导入时 `file_source` 传的是
`raw/articles/2026-12-25-shared-notes.md`，但 `GET /documents/paginated` 与 `POST /query/data` 返回的
`file_path` 均为 `2026-12-25-shared-notes.md`（目录前缀 `raw/articles/` 被丢弃）。

**真实差异 2：文档 id 由裸文件名决定，跨库撞号。** 实测 `doc-3ebc2cc8...` = md5(`2026-12-25-shared-notes.md`)，
`doc-489f16c0...` = md5(`2026-12-25-common-glossary.md`)；两库的 `shared-notes.md` 内容不同，文档 id 却相同，
chunk id 前缀也相同（`<doc_id>-chunk-000`）。容器源码 `pipeline.py` 显示文档 id 按规范路径 basename 计算，
不是按库或内容计算。两库隔离靠的是各自容器/工作目录，不是这些 id。

### 3.4 查询（`POST /query/data`）

每座库 4 条请求：模式 `mix`（不传 `top_k`；请求带 `include_references: true`、
`include_chunk_content: true`、`stream: false`），保存脱敏原始响应后核对。

```sh
curl -sS -X POST http://127.0.0.1:9621/query/data \
  -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"query":"velunara7 的合成盘点结果是什么？","mode":"mix","include_references":true,"include_chunk_content":true,"stream":false}'
```

| # | 库 | 查询 | 耗时 | chunks | refs | entities | relationships |
|---|---|---|---|---|---|---|---|
| Q1 | a | `velunara7 的合成盘点结果是什么？` | 6.44 s | 2 | 2 | 10 | 10 |
| Q2 | a | `quenlow3 的合成负责人是谁？` | 9.34 s | 2 | 2 | 10 | 10 |
| Q3 | a | `同名记录 shared-notes.md 里写了什么？` | 9.64 s | 2 | 2 | 10 | 10 |
| Q4 | a（跨库反查） | `brimselk4 的合成盘点结果是什么？` | 4.94 s | 2 | 2 | 10 | 10 |
| Q5 | b | `brimselk4 的合成盘点结果是什么？` | 5.66 s | 2 | 2 | 7 | 5 |
| Q6 | b | `orvath9 的合成负责人是谁？` | 7.54 s | 2 | 2 | 7 | 5 |
| Q7 | b | `同名记录 shared-notes.md 里写了什么？` | 11.96 s | 2 | 2 | 7 | 5 |
| Q8 | b（跨库反查） | `velunara7 的合成盘点结果是什么？` | 5.93 s | 2 | 2 | 7 | 5 |

8 次查询全部 `status: "success"`，无失败。实际响应与准备文档第 3 节预期形状的差异：

- `data` 四类键名一致：`entities`、`relationships`、`chunks`、`references`。
- `chunks[]` 实际键：`chunk_id`、`content`、`file_path`、`reference_id`；**没有** `chunk_index`，多出 `reference_id`。
- `references[]` 实际键：`reference_id`、`file_path`；即使请求 `include_chunk_content: true`，`content` 仍为 `null`
  （实际响应中该键缺省，解析为 `None`）。片段正文只在 `chunks[].content` 里。
- 实体/关系实际字段与预期一致（`source_id` 为 LightRAG chunk id，`file_path` 为裸文件名），实际还带 `created_at`；
  关系带 `keywords`、`weight`。
- `metadata` 实际键：`query_mode`、`keywords.high_level/low_level`、`processing_info`（含
  `total_entities_found`、`total_relations_found`、`entities_after_truncation`、`relations_after_truncation`、
  `merged_chunks_count`、`final_chunks_count`）；**没有** `processing_time` 与 `total_results`。耗时取客户端计时。
- 实体/关系的 `source_id`（如 `doc-3ebc2cc8...-chunk-000`）都能在同响应的 `chunks[].chunk_id` 中找到，
  8 个响应中无法解析的 chunk id 数为 0。

脱敏后的实际响应样例（Q1，`entities`/`relationships` 各保留 1 条、`description` 原样未截断；
完整原始响应仅保存在本机 `/private/tmp/lore-kn-357/evidence/`，未入库）：

```json
{
  "request": {"query": "velunara7 的合成盘点结果是什么？", "mode": "mix",
              "include_references": true, "include_chunk_content": true, "stream": false},
  "response": {
    "status": "success",
    "message": "Query processed successfully",
    "data": {
      "chunks": [
        {"reference_id": "1", "file_path": "2026-12-25-shared-notes.md",
         "chunk_id": "doc-3ebc2cc8f1375a6edf94df3e6fe98188-chunk-000",
         "content": "# 同名记录\n\nvelunara7 的合成盘点结果是 12 箱。\nquenlow3 的合成负责人是甲组。"},
        {"reference_id": "2", "file_path": "2026-12-25-common-glossary.md",
         "chunk_id": "doc-489f16c0de4f2475ae568c4813b51aa1-chunk-000",
         "content": "# 通用词表\n\n这份词表在两座合成库中逐字节相同，用来确认来源身份按库区分。"}
      ],
      "references": [
        {"reference_id": "1", "file_path": "2026-12-25-shared-notes.md"},
        {"reference_id": "2", "file_path": "2026-12-25-common-glossary.md"}
      ],
      "entities": [
        {"entity_name": "12 Boxes", "entity_type": "data",
         "description": "The recorded synthesis inventory result for Velunara7.",
         "source_id": "doc-3ebc2cc8f1375a6edf94df3e6fe98188-chunk-000",
         "file_path": "2026-12-25-shared-notes.md", "created_at": 1798172249}
      ],
      "relationships": [
        {"src_id": "Synthesis", "tgt_id": "Velunara7",
         "description": "Velunara7 is associated with a synthesis whose inventory result is 12 boxes.",
         "weight": 1.0, "source_id": "doc-3ebc2cc8f1375a6edf94df3e6fe98188-chunk-000",
         "file_path": "2026-12-25-shared-notes.md", "created_at": 1798172249,
         "keywords": "inventoried under,involves"}
      ]
    },
    "metadata": {
      "query_mode": "mix",
      "keywords": {"high_level": ["synthesis inventory results"], "low_level": ["velunara7"]},
      "processing_info": {"total_entities_found": 10, "total_relations_found": 10,
        "entities_after_truncation": 10, "relations_after_truncation": 10,
        "merged_chunks_count": 2, "final_chunks_count": 2}
    }
  }
}
```

## 4. 映射与回读核对结果

### 4.1 路径映射（按准备文档第 3.1、3.3、5 节口径）

- 导入登记在清单里的键是 `(library_id, Source.path)`，如
  `(fbb78c44-..., raw/articles/2026-12-25-shared-notes.md)`。
- LightRAG 实际返回的所有 `file_path`（`chunks`、`references`、`entities`、`relationships`）是裸文件名
  `2026-12-25-shared-notes.md` / `2026-12-25-common-glossary.md`，**不在导入清单登记的路径里**。
- 按准备文档口径，这属于「路径只是裸文件名」，每项记 `unknown_mapping`，整份结果字段级记为
  `cannot_verify`：不能仅凭返回的 `file_path` 值直接回源，也不能跨库使用（两库裸文件名相同）。
- 若只在本库容器上下文内做 basename 归一化：每个 `(library_id, basename)` 在本库导入清单中恰好唯一对应一个
  `Source.path`，因此可以补充给出「库内唯一 basename 映射」；但这属于上层补充规则，不是 LightRAG 返回值本身的
  可靠身份。

### 4.2 片段内容回读（LoreLibrary 公开接口）

用 `GET /v1/libraries/{id}/sources/{source_id}/content` 回读原始字节，sha256 与上传一致（见 3.1）；
再用 `POST /v1/libraries/{id}/sources/resolve` 行级回读：

| 库 | 来源 | `Source.version` | `resolve` 返回 `version` | 行（正文行 / 含 front matter 行） |
|---|---|---|---|---|
| a | `shared-notes.md` | 2 | 3 | 第 3 行/file_line 18：`velunara7 的合成盘点结果是 12 箱。`；第 4 行/file_line 19：`quenlow3 的合成负责人是甲组。` |
| b | `shared-notes.md` | 2 | 3 | 第 3 行/file_line 18：`brimselk4 的合成盘点结果是 19 桶。`；第 4 行/file_line 19：`orvath9 的合成负责人是乙组。` |
| a / b | `common-glossary.md` | 3 | 3 | 第 3 行/file_line 18：`这份词表在两座合成库中逐字节相同，用来确认来源身份按库区分。` |

`resolve` 返回 `content_hash_verified: true`；`ResolvedSource.version` 为读取时库当前修订号（3），与
`Source.version`（shared-notes 为 2）不同，已分别记录。跨库用甲库来源 id 向乙库读取返回 HTTP 404（执行时会话观察，未单独保存响应产物）。

8 个查询响应中每份 chunk 的内容与该库对应来源原文逐字节比较：

- **逐字节相等：全部为否（16/16 个 chunk 均不等）。** 差异固定且唯一：LightRAG 去掉了原文末尾的一个换行符
  （例如 `shared-notes.md` 原文 53 字符，LightRAG `content` / `content_length` 为 52；乙库为 52 对 51）。
- 去掉末尾换行后比较：16/16 全部一致。

按准备文档「片段内容回读不一致记 `content_mismatch`」的严格口径，此处属于 `content_mismatch`（仅末尾换行被
LightRAG 规范化去除，正文其余字符、行序与唯一词完全一致）。是否允许上层对末尾换行做归一化后再比对，需主控决定，
本文不替主控放宽口径。

LightRAG 片段不返回起止行号，因此行级定位**未验**；只能做文档级内容匹配。LoreLibrary 自身对正文第 3、4 行的
行级回读已成功（见上表），可作为唯一词归属的库内证据。

### 4.3 唯一词与串库检查

对 8 个响应整体序列化扫描唯一词出现次数：

- 甲库（Q1–Q4）响应只出现 `velunara7`、`quenlow3`（各 1 次），`brimselk4`、`orvath9` 均为 0 次。
- 乙库（Q5–Q8）响应只出现 `brimselk4`、`orvath9`（各 5 次），`velunara7`、`quenlow3` 均为 0 次。
- 同名文件查询 Q3（甲）、Q7（乙）：各自只返回本库 `shared-notes.md` 正文与相同词表，甲库正文含
  `velunara7/quenlow3`，乙库正文含 `brimselk4/orvath9`，无串库。
- 跨库反查 Q4（甲库问 `brimselk4`）、Q8（乙库问 `velunara7`）：响应仅包含本库已有两份文档，正文与实体中
  不含对方唯一词；没有返回另一库内容。

注意：因为文档 id 与 chunk id 在两库相同（见 3.3），**只按 `chunk_id` 或 `doc_id` 映射会撞库**，必须结合
`library_id`（由请求发往哪个容器决定）和库内路径映射，实际验证中 8 个响应均未出现跨库内容。

## 5. 结论

- 两库建库、上传、LightRAG 导入（4/4 `processed`）、8 次 `mix` 查询、LoreLibrary 原文/行级回读全部成功；
  已执行步骤无失败、无重试、无跳过项；未执行的 Wiki 编译与行级定位单列未验（见下）。
- 唯一词归属正确，未观察到串库；实体/关系的 `source_id` 均能经同响应 `chunks[].chunk_id` 解析。
- **不能按准备文档口径稳定回源的两点真实差异**：
  1. LightRAG 1.5.8 `POST /documents/text` 丢弃 `file_source` 的目录前缀，`POST /query/data` 全部返回裸
     文件名；字段级映射为 `unknown_mapping` / `cannot_verify`。若上层登记 `(library_id, basename)` 映射并
     带库上下文归一化，可唯一对应回本库来源。
  2. 片段正文相比回读原文缺少末尾换行，严格逐字节核对为 `content_mismatch`（仅末尾换行差异）。
- 按 #357 验收口径，因无法按准备文档口径稳定回源，**暂停正式查询接入**，交二期主控决定是否允许上层登记 `(library_id, basename)` 并以末尾换行归一化后再比对。
- 离线验证（CI 没覆盖项之一）：在基线 `54bfcb0` 执行 `uv run pytest -q tests/network/test_lightrag_probe.py`，5 passed（2026-12-25）；PR 的 CI `verify`、`verify-files` 也均通过。
- 另记：`references[].content` 在 `/query/data` 中始终为 `null`；`chunks[]` 无 `chunk_index` 而有
  `reference_id`；`metadata` 无 `processing_time`/`total_results`；`doc_id` 由裸文件名 md5 生成，跨库同名文件
  及相同字节来源（`common-glossary.md`）都会得到相同 `doc_id`/`chunk_id`。
- 行级定位：LightRAG 片段不含行号，行级对应未验；仅文档级 + LoreLibrary 行级回读分别完成。
- 未纳入：真实 Wiki 编译（`POST /v1/libraries/{id}/wiki/generate`）未执行，Wiki/关系对照未验；本实测未生成
  Wiki 文章，也未写入或修改任何 Wiki 文件。

## 6. 回退、停止与清理

- 提交回退：把本文所在提交（原实测提交 `55e550e`，以及后续修正提交）`git revert`，或关闭所在 PR；不影响产品代码。

- LoreLibrary 服务已按第 2 节 `kill "$(cat /private/tmp/lore-kn-357/service.pid)"` 停止。
- LightRAG 容器 `lightrag-kn-probe-a`、`lightrag-kn-probe-b` 如不再需要：`docker stop lightrag-kn-probe-a
  lightrag-kn-probe-b`（数据卷位于上述 runtime 目录，属主控配置，未删除）。
- 临时目录 `/private/tmp/lore-kn-357/` 保存了服务库根、运行目录、脱敏原始响应与核对 JSON，可整目录删除；
  `/tmp/lore-kn-357-samples/` 为生成的样例副本，可删除。
