# #357 二期 LightRAG 小样本准备

状态：仅准备，未安装 LightRAG，未启动服务，未调用模型、向量或外部网络，未使用真实个人资料。
基线：`feature/library-on-disk` 的 `57a2e9f`；分支 `docs/357-lightrag-sample-prep`。真实导入、查询和
来源核对仍须在获准的 Mac 独立会话里执行。

## 1. 两座合成库的小样本

只用合成数据。两座库各有两份 Markdown，上传时作为原始正文，不带库生成的 front matter。

| 库名 | `shared-notes.md` 唯一词 | `common-glossary.md` |
|---|---|---|
| `synthetic-a`（合成库甲） | `velunara7`、`quenlow3` | 两库逐字节相同 |
| `synthetic-b`（合成库乙） | `brimselk4`、`orvath9` | 两库逐字节相同 |

同名文件 `shared-notes.md` 在正文第 3、4 行各带一个本库唯一词；两库的库名、标题不同，文件名与
标题相同。`common-glossary.md` 两库完全一样，用来证明：

- 同一天上传同名文件时，两库生成的相对路径也相同（如 `raw/articles/2026-12-24-shared-notes.md`）；
- 相同字节在两库得到相同的来源编号（`id` 是上传字节的 sha256），只有 `library_id` 能区分；
- 因此按路径、文件名或来源编号单独映射都会串库。

样例文件在 `tests/network/samples/library-a/` 与 `library-b/`。同一份内容由
`tests/network/sample_data.py` 生成，可用下面命令写到隔离目录：

```sh
PYTHONPATH=tests uv run python -m network.sample_data --out /tmp/lightrag-357-samples
```

（不装依赖时也可用本机 `python3` 执行同一模块。）真实运行按实际返回的 `path` 记录，不硬编码日期；
同一天上传两份同名文件时，两库路径仍会相同。

离线夹具另手写一篇同名 Wiki 文章 `wiki/topics/shared-topic.md`，标题同为「同名条目的合成汇编」：
它引用各自库的 `shared-notes.md` 第 3 行，并带一条 `concept-relation`。这是离线读取夹具，不是模型
编译产物；真实阶段是否生成 Wiki 由获准的编译步骤决定。

## 2. 核对到的现有公开接口和字段（`files` 存储）

以下来自 `specs/contracts/files/*.openapi.json` 与实现读取，均在本工作树 `57a2e9f` 核对。

### 来源与正文

- `POST /v1/libraries` 建库；`GET /v1/libraries/{library_id}` 返回 `id`、`name`、`title`、
  `description`、`status`、`revision`、`path`、`created_at`、`updated_at`。
- `POST /v1/libraries/{library_id}/sources?filename=...` 上传原始字节；`GET /v1/libraries/{library_id}/sources`
  返回 `{items, next_offset, warnings?}`。
- `Source` 字段：`id`、`library_id`、`filename`、`format`、`version`、`byte_size`、`sha256`、`created_at`、
  `path`、`type`、`line_count`、`status`、`valid_from`、`valid_until`、`reason`、`supersedes`、
  `superseded_by`（PDF 另有 `page_count`、`textless_pages`）。
  - `files` 存储里 `id` 与 `sha256` 相同，都是上传字节的 sha256。
  - `path` 形如 `raw/articles/<摄入日>-<slug>.md`，由库内生成，不是 `source_id` 的别名。
  - `version` 是加入该原始文件的提交在库历史中的修订号（库修订号 = 提交计数，从 1 开始）。
- `GET /v1/libraries/{library_id}/sources/{source_id}` 读取单个来源元数据；跨库取不存在的来源返回
  404 `source-not-found`。
- `GET /v1/libraries/{library_id}/sources/{source_id}/content`：
  - 不带行参数返回原始上传字节（`application/octet-stream`）；
  - 带 `start_line`、`end_line` 返回 `{source_id, path, start_line, end_line, content_sha256, lines}`，
    每行 `{line, file_line, page, text}`（HTML 来源另有 `source_line`）；`line` 是正文行号，`file_line`
    是含 front matter 的编辑器行号。例：样例 `shared-notes.md` 正文第 3 行 `file_line` 为 18。
- `POST /v1/libraries/{library_id}/sources/resolve`：请求 `{source_ref:{source_id, start_line, end_line,
  content_sha256?, version?, filename?, library_id?}, context_lines?, context_pages?, quote?}`。
  成功返回 `status: "resolved"`、`library_id`、`source_id`、`version`、`path`、`filename`、
  `start_line`、`end_line`、`line_count`、`content_sha256`、`content_hash_verified: true`、`text`、
  `lines`；失败返回 HTTP 200 `{status:"failed", content_hash_verified:false, library_id, error, message}`，
  `error` 可为 `source_not_found`、`invalid_line_range`、`line_range_out_of_bounds`、`range_too_large`、
  `content_hash_mismatch`。
  - 注意：`ResolvedSource.version` 是本次读取时库的当前修订号；`Source.version` 是加入该原始文件时的
    修订号。两者在后续提交后会不同，记录时要分别写清。
  - `source_ref` 的 `library_id`、`version`、`filename` 给值但不参与定位；库由路由决定。
- `POST /v1/libraries/{library_id}/citations/verify` 对 `raw/` 路径的行和引文做核对，返回 `ok`、`code`、
  `file_line_start`、`file_line_end`、`page` 等。

### Wiki、引用与关系

- `GET /v1/libraries/{library_id}/wiki` 返回 `{items, warnings}`；每项 `slug`、`title`、`category`、
  `path`、`summary`、`tags`、`sources`、`updated`、`needs_recompile`。
- `GET /v1/libraries/{library_id}/wiki/{filename}` 返回 `path`、`slug`、`category`、`text`、
  `frontmatter`、`body_start_line`、`checks`、`markers`、`lore_relations`、`needs_recompile`。
  - `checks[]` 字段：`key`、`path`、`start_line`、`end_line`、`quote`、`ok`、`code`、`detail`、
    `file_line_start`、`file_line_end`、`page`（HTML 另有 `source_line`）。`path` 指向本库原始文件。
- `GET /v1/libraries/{library_id}/relations?kind=...` 返回 `{relations: [...]}`，行来自
  `lore/relations.jsonl`，四类：
  - `article-cites-source`：`article`、`n`、`path`、`source_id`、`source_status`；
  - `article-see-also`：`article`、`n`、`target`；
  - `concept-relation`：`article`、`n`、可选 `subject`/`subject_type`/`verb`/`object`/`object_type`/
    `value`/`unit`/`note`/`qualifiers`，以及 `evidence[]`；
  - `source-supersedes`：`path`、`supersedes`、`source_status`。
  - `evidence[]` 每项：`key`、`path`、`start_line`、`end_line`、`quote`、`source_id`、`source_status`。
  - 关系行里的 `source_id` 是 LoreLibrary 来源编号，能把同名 Wiki、同名原始路径绑定回本库来源。
- `GET /v1/libraries/{library_id}/wiki/backlog` 返回 `uncovered`、`flagged`、`stale`、`warnings`；
  `POST /v1/libraries/{library_id}/wiki/generate` 触发编译，需模型运行配置。

### 版本历史

- `GET /v1/libraries/{library_id}/history?path=...&limit=` 返回 `library_id`、`path`、`exists`、
  `revisions`、`commits[]`；每条 `revision`、`commit`、`committed_at`、`operation`、`summary`。
- `GET /v1/libraries/{library_id}/history/{revision}?path=...` 返回 `library_id`、`path`、`revision`、
  `commit`、`committed_at`、`content`；原始文件的 `content` 含 front matter 与正文。
- 样例上传在 `files` 库中形成 `ingest` 提交；`Source.version` 等于该提交的 `revision`。手写 Wiki 夹具
  通过一次 `compile` 提交写入文章与 `lore/relations.jsonl`，不改原始来源的 `version`。

## 3. LightRAG `POST /query/data` 映射与核对

本节是准备阶段的预期形状，**本机未安装 LightRAG、未联网，不能当作固定版本实测**。真实阶段先选定
并记录 LightRAG 版本/提交，保存一次脱敏原始响应，再核对字段；实际字段与下表不同或缺失时，按第 5 节
报告「不能核对」，不改预期去迎合实现。

请求预期形状（参数以实际版本支持为准）：

```json
{
  "query": "velunara7 的合成盘点结果是什么？",
  "mode": "local",
  "include_references": true,
  "top_k": 5,
  "chunk_top_k": 5,
  "stream": false
}
```

响应按上游文档的预期形状（`data` 下四类检索材料）：

```json
{
  "status": "success",
  "message": "Query processed successfully",
  "data": {
    "entities": [{"entity_name": "...", "entity_type": "...", "description": "...", "source_id": "chunk-...", "file_path": "..."}],
    "relationships": [{"src_id": "...", "tgt_id": "...", "description": "...", "source_id": "chunk-...", "file_path": "..."}],
    "chunks": [{"chunk_id": "chunk-...", "content": "...", "file_path": "...", "chunk_index": 1}],
    "references": [{"reference_id": "1", "file_path": "...", "content": "..."}]
  },
  "metadata": {"query_mode": "...", "keywords": {"high_level": [], "low_level": []}, "processing_time": 0.0, "total_results": 0}
}
```

字段映射与核对要求：

| LightRAG 字段 | 本地对应 | 核对方式 |
|---|---|---|
| `chunks[].file_path`、`references[].file_path`、实体/关系的 `file_path` | 导入时登记的 `(library_id, file_path)` 到本地文档 | 必须能唯一映射；映射清单由本轮实际上传结果生成，不靠猜 |
| `chunks[].chunk_id` | 片段标识，不是来源身份 | 记录到结果；配合 `file_path` 定位文档 |
| `references[].reference_id` | 引用序号，不是来源身份 | 记录；配合 `file_path` 定位 |
| 实体/关系的 `source_id` | LightRAG 的 chunk 标识（可能与 `<SEP>` 分隔的多个 chunk id） | 先经同响应 `chunks[]` 的 `chunk_id` 找到 `file_path`；找不到或多文档时报告不能核对。注意它**不是** LoreLibrary 的 `source_id` |
| `chunks[].content`、`references[].content` | 原始来源正文或 Wiki 文章正文 | 用本地公开接口回读：原始来源取 `GET .../sources/{id}/content` 或 `POST .../sources/resolve`，Wiki 取 `GET .../wiki/{filename}`；内容对不上报告 `content_mismatch` |
| 实体/关系的 `description`、`entity_name` 等 | 模型生成的抽取结果 | 只用于唯一词归属与关联核对，不当作原文引用 |
| `metadata` | 本轮模式、耗时、关键词 | 原样脱敏记录；字段缺失或改名时记实际键名 |

映射与回读规则：

1. **每库独立 LightRAG 工作区/数据目录**，查询响应先绑定所属库（`library_id`）。同一天上传同名文件时，
   两库原始路径相同；相同字节的 `common-glossary.md` 连 LoreLibrary 来源编号也相同。因此映射键必须是
   `(library_id, file_path)`，缺 `library_id` 时同一路径属多库，必须报告 `ambiguous_mapping`。
2. 导入时把实际送入 LightRAG 的 `file_path` 写进映射清单；建议直接用服务返回的 `Source.path`（原始来源），
   Wiki 则用 `wiki/<category>/<slug>.md`。若使用单工作区，必须在导入时给 `file_path` 加库唯一前缀并记入
   清单；否则同名路径撞在一起只能报告不能核对。
3. 缺失 `file_path`、路径只是裸文件名或不在清单中：该项 `missing_mapping` / `unknown_mapping`，整份结果
   `cannot_verify`，不按内容或名次反推来源。
4. 唯一词核对：`velunara7`、`quenlow3` 只应出现在甲库映射到甲库来源的检索项里，`brimselk4`、`orvath9`
   只应在乙库；出现在另一库或映射失败的项里，分别报 `wrong_source` 或 `cannot_verify`。
5. 行级回读：样例正文第 3、4 行明确；原始来源用 `POST /sources/resolve` 传 `source_id`、行范围和
   `content_sha256`（如需核对当时版本，另记 `Source.version` 与 `ResolvedSource.version` 的差别）。
   真实 LightRAG 片段若不能确定起止行，只能报告文档级映射和内容匹配，行级记为未验。
6. 同一份响应可能同时返回 entities、relationships、chunks、references；若实体/关系缺少 `file_path`
   但 `source_id` 能经本响应 chunks 唯一解析，可视为映射成功并记录推导路径；解析不了就报告不能核对。

离线探针 `tests/network/lightrag_mapping.py` 实现了上述纯数据检查：`build_manifest`、`map_file_path`、
`check_query_data`（含 `verify_readback`）、`unique_word_status`。离线测试里的响应是文档形状的替身，
只验证检查逻辑，不证明 LightRAG 的实际返回。

## 4. 真实阶段需要的授权与资源

| 项 | 需要谁授权/提供 | 记录内容 |
|---|---|---|
| 隔离 LoreLibrary `files` 服务与临时库根、运行目录、Git | Kover/PMO 授权 Mac 独立会话执行；仅合成资料 | 服务版本/提交、端口、临时目录（在仓库外） |
| 安装并运行固定版本 LightRAG | 授权安装环境、版本/提交号、只绑 `127.0.0.1`、端口、启动/停止命令 | 版本、安装来源、端口、实际工作目录 |
| 每座合成库独立 LightRAG 工作区/数据目录 | 授权目录位置与清理方式；不得用生产数据目录 | 两套目录路径及映射清单 |
| LightRAG 所需模型与向量配置 | 授权模型提供方/接口地址/模型名/向量维度或本地模型；凭据只经环境或密钥命令提供 | 配置类型、模型名、实际参数；不记密钥、不提交凭据 |
| 外部模型/向量网络请求 | 授权仅对合成样例发请求；如不允许外部请求则改本地获准模型或停止 | 请求期间、耗时、失败点、脱敏错误 |
| LoreLibrary 真实 Wiki 编译（若纳入本单真实对照） | 授权模型环境与 `wiki/generate` 调用；QMD 非读文章必需 | 编译报告 `status`、`published`、文章路径、失败原因 |
| 保存脱敏请求/响应样例和命令 | 按工单要求保存到本分支或指定记录位置，不提交凭据 | 命令、实际返回字段、耗时、失败/跳过项 |

## 5. 阻塞点和“不能核对”的报告

遇到以下情况停该项并明确记录，不用推测补齐：

- 未获准安装/启动 LightRAG，或模型、向量、外部网络未授权：真实阶段根本未开始，记未验。
- 实际 LightRAG 版本没有 `POST /query/data`、不支持所选模式，或响应结构与预期不同：先保存实际响应和
  版本，记录差异，不能直接套用离线替身。
- 返回项缺 `file_path`、只有文件名、未经导入登记、或在两库间无法唯一归属：报告该标识 `missing_mapping`
  / `unknown_mapping` / `ambiguous_mapping`，整项记 `cannot_verify`。
- 片段内容回读不一致（含把乙库内容返回在甲库工作区的情形）：记 `content_mismatch`，不把唯一词当作
  来源证明。
- 片段无法确定正文起止行：只给文档级回读结果，行级记未验；不得编造行号或 `content_sha256`。
- 真实 Wiki 编译失败或未生成文章：关系/引用对照记未验；离线手写夹具不替代真实编译结果。
- 找不到来源映射、或同源关系里的 `source_id` 与当前库来源不一致：报不能核对，暂停正式查询接入并交主控。

## 6. 离线验证

工单指定的离线命令：

```sh
uv run pytest -q tests/network/test_lightrag_probe.py
```

覆盖内容（不调真实模型、QMD、LightRAG，不监听端口，不连数据库）：

- 样例文件与生成脚本一致；同名文件、唯一词、相同字节词表符合设计；
- 两库上传与回读：同名路径/来源编号差异、相同词表跨库相同 `id`、正文行号与 `content_sha256`、
  跨库取来源 404、`POST /sources/resolve` 正反例、`history` 中 `Source.version`；
- 手写 Wiki 的 `checks`、`lore_relations` 与 `relations` 行把同名文章绑定回各自库的 `source_id`；
- `POST /query/data` 替身载荷的映射、回读、唯一词归属、缺映射/裸文件名/歧义/错库内容拒绝；
- 未实际调用 LightRAG，真实对照仍待授权后执行。
