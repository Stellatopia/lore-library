# 跨库检索与跨库提问接口说明

一期只保留接口，页面入口放到二期。本说明记录 `files` 存储下两个跨库接口当前的真实行为，供二期页面和调用方对照；不新增能力，也不改行为。契约 schema 见
[`specs/contracts/files/library-search-and-ask.openapi.json`](../../specs/contracts/files/library-search-and-ask.openapi.json)，服务启动后也可看 `/openapi.json` 和 `/docs`。

两个接口都是本地可信服务上的 JSON 接口，不需要额外鉴权；错误统一用 RFC 9457 Problem Details，`Content-Type` 为 `application/problem+json`：

```json
{"type": "urn:lorelibrary:problem:<kind>", "title": "…", "status": 422, "detail": "…"}
```

`detail` 只在有说明时出现。请求体先校验，再打开或检索库；请求体不是 JSON 对象、带未知字段或字段取值不合法时为 4xx，不会先打开库。

## 1. 跨库检索 `POST /v1/search`

- operationId：`searchLibraries`
- 作用：对选中的每个库各自执行与单库检索相同的三步检索，再按库内名次逐轮合并命中。
- 一期状态：接口保留，页面不提供跨库检索入口。

### 请求参数（JSON body）

只允许下面三个字段，出现其他字段为 `422 invalid-input`。

| 字段 | 类型 | 必填 | 约束 | 说明 |
|---|---|---|---|---|
| `query` | string | 是 | 去除首尾空白后 1–500 个字符；不能含 NUL；必须能按 UTF-8 编码 | 检索词或问题 |
| `top_k` | integer | 否 | 1–20，默认 `5`；布尔值不算整数 | **每个库每一层**最多取的命中数，不是答案总数 |
| `library_ids` | string[] | 否 | 1–50 个互不重复的非空字符串 | 要检索的库编号；不传时取 Registry 中所有活动库（按库名排序） |

请求体为空、不是 JSON 对象、`query`/`top_k`/`library_ids` 不合上述约束都返回 `422 invalid-input`；JSON 本身语法错误或带
`NaN`/`Infinity` 这类常量返回 `400 malformed-json`。

### 选库与拒绝顺序

- **不传 `library_ids`**：使用 `hub.libraries(status="active")` 的结果，即所有活动库，按库名排序；已归档库不在其中。已登记但目录不在或 `config.md` 读不出的库在列表阶段被跳过（只记到 Root 的 warning，不出现在本次检索的响应里），其余库仍会检索。
- **传 `library_ids`**：先检查每个编号在 Registry 中都有条目（任一未知即 `404 library-not-found`）；所有编号都存在后，再检查是否已归档（任一已归档即 `409 library-archived`）；随后按给定顺序打开库，任一库打不开返回 `503 storage-failure`（如目录不在时为 `library-unavailable: …`）。任何一步被拒绝都不会有部分命中，也不会写运行记录。
- 选库失败时不会调用 QMD。

### 检索与合并行为

1. 按选中顺序对每个库独立调用单库检索的三步逻辑：先用原 `query` 直接检索该库 `wiki/` 层；没有命中时把 `query` 拆词再检索 `wiki/` 层；`wiki/` 层没有命中或所有命中都没有核实到原文引用的 `source_refs` 时，再检索该库 `raw/` 层。
2. 每个库的 `top_k` 只限制该库每一层的命中数，最终答案不裁剪。
3. 命中按库内名次逐轮合并：第一轮依次取每个库的第 1 条，第二轮依次取每个库的第 2 条，以此类推，直到所有库的命中取完。合并结果决定 `hit_id` 的编号顺序。
4. `fallback` 为各库 `fallback` 的逻辑或：只要有一个选中库走了 `raw/` 回退就是 `true`，未被选中的库或没有活动库时为 `false`。
5. `queries` 是各库实际检索过的词按库顺序拼接并去重后的列表；每个库内部仍按“原查询、拆出的词”的顺序记录。

### 返回结构（`SearchResponse`，200）

| 字段 | 类型 | 说明 |
|---|---|---|
| `query` | string | 去除首尾空白后的查询 |
| `queries` | string[] | 实际检索过的词，按首次检索顺序，去重 |
| `engine` | string | 固定 `"qmd"` |
| `mode` | string | 固定 `"bm25"` |
| `fallback` | boolean | 是否有选中库回退检索了 `raw/` 层 |
| `hits` | SearchHit[] | 按上述逐轮规则合并后的命中，不裁剪 |
| `run_id` | string(uuid) | 本次检索的运行记录编号 |

每个 `SearchHit`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `hit_id` | string | `qmd:<在最终 hits 中的位置，从 1 开始>` |
| `original_rank` | integer | 该命中在所属库、所属层中的名次，从 1 开始 |
| `score` | object | `{"value": number, "semantics": "bm25"}` |
| `layer` | string | `"wiki"` 或 `"raw"` |
| `library_id` | string | 该命中所属库的 `wiki_id` |
| `library_name` | string | 库目录名 |
| `library_title` | string | 库标题；没有标题时同 `library_name` |
| `title` | string | Wiki 文章标题，或原始来源标题 |
| `category` | string\|null | Wiki 文章类别；`raw` 命中为 `null` |
| `updated` | string\|null | Wiki 文章更新日期；`raw` 命中为 `null` |
| `needs_recompile` | boolean\|null | Wiki 文章是否待重写；`raw` 命中为 `null` |
| `snippet` | string | QMD 给出的上下文正文，去掉 `@@` 位置行 |
| `document` | object | `{filename, start_line, end_line, match_line}`，`filename` 相对库根目录 |
| `mapping_status` | string | `"mapped"` / `"partial"` / `"missing"`；`raw` 命中固定为 `"mapped"` |
| `source_count` | integer | 该命中核实到的原文引用条数（应用 10 条上限之前） |
| `source_refs` | SourceExcerpt[] | 核实到的原文片段，最多 10 条；`raw` 命中为 1 条 |

`SourceExcerpt` 字段：`library_id`、`source_id`、`version`（读取原文时的库修订号，即提交计数）、`path`（相对库根目录）、
`title`、`type`（`raw/` 下的目录名）、`status`（`current`/`expired`/`superseded` 等来源状态）、`start_line`、`end_line`
（原文正文内的行号，从 1 开始）、`file_line_start`（按编辑器计数的首行号，含 front matter）、`page`（PDF 页码或 `null`）、
`source_line`（可选，仅原始 HTML 来源出现：片段首行在原始 HTML 中的行号）、`text`（片段正文）、`content_sha256`（原文正文的 SHA-256）、
`cited_by`（引用它的 `{path, key}` 列表）。

### 错误码

| HTTP | problem type | 触发条件 |
|---|---|---|
| 400 | `malformed-json` | JSON 语法错误或含不允许的常量 |
| 422 | `invalid-input` | 请求体为空、不是对象、未知字段，或 `query`/`top_k`/`library_ids` 不合约束 |
| 404 | `library-not-found` | `library_ids` 中任一编号在 Registry 中不存在 |
| 409 | `library-archived` | `library_ids` 中任一库已归档 |
| 503 | `runtime-unavailable` | QMD 调用失败（如检索进程失败）；不写运行记录 |
| 503 | `storage-failure` | 选中的库无法打开或读取（例如目录不在的 `library-unavailable`）；不写运行记录 |

### 运行记录

检索成功后写 `<运行目录>/runs/search-<run_id>.json`。记录包含响应字段，以及 `kind: "search"`、`run_id`、`library_id`
（第一个选中库的 `wiki_id`；没有选中库时为空字符串）、`started_at`、`ended_at`、`calls` 和 `retrieval`：

```json
{
  "libraries": [
    {"library_id": "…", "wiki": {"queries": ["…"], "hits": 1, "verified_refs": 1},
     "raw": {"queries": ["…"], "hits": 0}}
  ],
  "rejected": [],
  "article_errors": [],
  "warnings": []
}
```

`libraries` 按选中顺序每库一项；只有该库回退到 `raw/` 且产生了 `raw` 检索词时才有 `raw` 键。`rejected`、`article_errors`、
`warnings` 为各库对应列表按顺序汇总。QMD 失败或选库/请求被拒绝时不会写记录。

### 与单库检索 `POST /v1/libraries/{library_id}/search` 的区别

| 方面 | 单库检索 | 跨库检索 `POST /v1/search` |
|---|---|---|
| 选库 | 路径参数 `library_id` 指定唯一库 | 可选 `library_ids`；不传时取所有活动库；传了按给定顺序 |
| 请求体 | 只有 `query`、`top_k` | 多一个 `library_ids`；其余校验相同 |
| 结果范围 | 该库的命中，`top_k` 限制该库每一层 | 每库各自搜、各自受 `top_k` 限制，再按名次逐轮合并，不裁剪 |
| `hit_id` | 在该库结果内 `qmd:1…` | 在合并后的最终结果内 `qmd:1…` |
| `fallback` / `queries` | 该库的值 | 各库按顺序汇总；`fallback` 为任意库为真则真 |
| 未知/归档库 | 路径库未知 404、归档 409 | `library_ids` 任一未知 404、任一归档 409（且先检查全部未知再检查归档） |
| 运行记录 `library_id` | 该库的 `wiki_id` | 第一个选中库的 `wiki_id`（无选中库为空字符串） |
| 页面 | 一期有库内页面入口（不属于本说明范围） | 一期只保留接口，页面入口在二期 |

## 2. 跨库提问 `POST /v1/ask`

- operationId：`askLibraries`
- 作用：从选中的库一起取材料，合并到同一次模型调用中回答，每个材料都带所属库。
- 一期状态：接口保留，页面不提供跨库提问入口。

### 请求参数（JSON body）

只允许下面两个字段，出现其他字段为 `422 invalid-input`。

| 字段 | 类型 | 必填 | 约束 | 说明 |
|---|---|---|---|---|
| `question` | string | 是 | 去除首尾空白后 1–2000 个字符；不能含 NUL；必须能按 UTF-8 编码 | 提问 |
| `library_ids` | string[] | 否 | 1–50 个互不重复的非空字符串 | 要提问的库编号；不传时取 Registry 中所有活动库（按库名排序） |

请求体为空、不是对象、`question`/`library_ids` 不合约束返回 `422 invalid-input`；JSON 语法错误或带不允许的常量返回
`400 malformed-json`。

### 选库与拒绝顺序

- **不传 `library_ids`**：取所有活动库，按库名排序；已归档库不在其中；已登记但目录不在的库被跳过，其余库照常参与。
- **传 `library_ids`**：按给定顺序依次查找并打开每个库；遇到第一个问题即拒绝：编号不在 Registry 为 `404 library-not-found`，已归档为
  `409 library-archived`，目录无法打开为 `503 storage-failure`（如 `library-unavailable: …`）。注意这里按列表顺序逐个检查，如果列表中同时有“归档库在前、未知库在后”，返回的是 409（检索接口先检查全部未知编号，返回 404）。
- 选库被拒绝时不写运行记录、不调用 QMD、不调用模型。

### 执行与错误分层

选库成功后依次检查并执行：

1. 未注入测试 QMD 且未配置 `LORE_LIBRARY_QMD_BIN`：`503 runtime-unavailable`，在模型锁之前，不写运行记录。
2. 读取提问设置（`LORE_LIBRARY_ASK_ARTICLES`：1–20，默认 5；`LORE_LIBRARY_ASK_EVIDENCE_CHARS`：1000–200000，默认 60000）：值非法时
   `503 runtime-unavailable`，不写运行记录。
3. 获取模型锁失败（已有提问/编译占用模型）：`503 runtime-busy`，不写运行记录。
4. 取得锁后创建运行记录，再解析模型配置并调用模型。从这一步开始，模型配置错误、模型调用失败、输出核对不过、QMD 检索失败或组装材料时的异常都返回
   **HTTP 200** 的 `Answer`，其中 `grounding_status: "failed"`、`run_ok: false`、`failure_reason` / `failure_detail` 记录原因，并写运行记录：
   - 模型配置缺失/错误：`failure_reason: "runtime-unavailable"`，`model_calls: 0`；
   - QMD 检索失败：`failure_reason: "runtime-unavailable"`，`model_calls: 0`；
   - 材料组装异常：`failure_reason: "internal-error"`，`model_calls: 0`；
   - 模型调用或输出错误：对应 `failure_reason`（如 `invalid-output`、`runtime-unavailable`、`runtime-rejected`、`runtime-failed`、`model-input-too-large`）。

> 与单库提问一致：选库/请求体/配置/锁失败走 4xx/503 且没有记录；一旦已开始运行，运行中的失败以 200 `failed` 答案和运行记录返回。

### 组装材料与回答

- 对每个选中库按顺序用 `search_library` 检索，每库内部 `top_k` 取 `max(articles_limit, 8)`；每库最多取前 `articles_limit` 条 Wiki 命中作为文章材料；若该库回退检索了 `raw/`，再取前 8 条原始命中作为证据材料。
- 所有库的材料进入同一个证据预算（`LORE_LIBRARY_ASK_EVIDENCE_CHARS`）：先按库顺序装入各库的 Wiki 文章及其证据，再按库顺序装入各库 `raw/` 回退证据；装不下的材料记入运行记录的 `skipped`。
- 模型只依据提示中的材料回答；材料中的 `[E<n>]` / `[A<n>]` 记号会写回给模型核验。程序检查回答中的记号：必须是现有的 `[E<n>]` 或 `[A<n>]`；有未知记号或格式不合法时带错误重问一次（第二次标签为 `ask:retry`）；第二次仍不合法一般为 `failed`（`failure_reason: "invalid-output"`），但第二次错误全部是“回答里没有任何 `[E<n>]` 或 `[A<n>]` 记号”时按 `insufficient_evidence` 处理。`model_calls` 为实际模型调用次数。
- 每个材料在提示和返回中都带所属库。选中的库多于一个时，提示里每条 `[E<n>]` 头部带 `库：<库名>（<库标题>）`；只选一个库时与单库提问一样省略该段。`[A<n>]` 头部始终带 `库：…`。

### 返回结构（`Answer`，200）

| 字段 | 类型 | 说明 |
|---|---|---|
| `question` | string | 去除首尾空白后的问题 |
| `grounding_status` | string | `grounded` / `article_only` / `insufficient_evidence` / `failed` |
| `answer` | string | 模型回答；`insufficient_evidence` 与 `failed` 时为固定句子 |
| `references` | Reference[] | 模型引用的 `[E<n>]` 证据，按 `n` 升序；`grounded` 时非空 |
| `articles` | ArticleRef[] | 模型引用的 `[A<n>]` 文章，按 `n` 升序 |
| `evidence_layer` | string\|null | 已装入证据来源层：有任一 Wiki 证据为 `"wiki"`，全部为原始证据为 `"raw"`，没有证据材料或 `failed` 时为 `null` |
| `missing` | string\|null | 模型在 `insufficient_evidence` 时给出的缺失说明 |
| `failure_reason` | string\|null | 失败原因（见上） |
| `failure_detail` | string\|null | 失败详情 |
| `model_calls` | integer | 模型调用次数（0、1 或 2） |
| `usage` | object | `{input_tokens, output_tokens, reasoning_tokens, cached_tokens, source}` |
| `duration_s` | number | 本次提问耗时秒数 |
| `run_ok` | boolean | 是否走完并给出有效结果；`failed` 时为 `false` |
| `run_id` | string(uuid) | 运行记录编号 |

各 `grounding_status` 的含义：

- `grounded`：模型至少引用了一个有效 `[E<n>]`；`references` 为引用到的证据（非空），可能同时有引用的 `articles`；`answer` 为模型回答。
- `article_only`：模型只引用了 `[A<n>]`、没有引用 `[E<n>]` 且答案合法；`references` 为空，`articles` 非空。
- `insufficient_evidence`：模型回答证据不足、或重问后仍没有可用记号、或没有装入任何证据材料；`answer` 固定为
  `库里的材料不足以回答这个问题：没有找到能核到原文行的依据。`，`references` 和 `articles` 为空。
- `failed`：模型调用失败、输出核对两次都不过，或运行中组装/检索异常；`answer` 固定为
  `回答没有生成：模型调用出错，或者给出的出处核对不过。`，`references` 和 `articles` 为空，`run_ok` 为 `false`。

`Reference` 字段：`evidence_id`（`E<n>`，对应提示中的记号）、`library_id`、`source_id`、`version`（库修订号）、`path`、`title`、`type`、
`status`（来源状态）、`start_line`、`end_line`（原文正文行号）、`file_line_start`、`page`、`source_line`（可选，仅原始 HTML 来源出现：片段首行在原始 HTML 中的行号）、
`text`、`content_sha256`、`cited_by`。

`ArticleRef` 字段：`library_id`、`path`、`title`、`start_line`、`end_line`。

运行记录写在 `<运行目录>/runs/ask-<run_id>.json`，包含 `Answer` 字段以及 `kind: "ask"`、`run_id`、`library_id`
（第一个选中库的编号；没有选中库时为空字符串）、`started_at`、`ended_at`、`calls`（模型调用记录）、`retrieval`（各库检索汇总）、
`evidence`（装入的材料 `{id, kind, library_id, path, start_line, end_line}`）、`skipped`（因预算跳过的材料编号）、`notes`。

### 错误码

| HTTP | problem type | 触发条件 |
|---|---|---|
| 400 | `malformed-json` | JSON 语法错误或含不允许的常量 |
| 422 | `invalid-input` | 请求体为空、不是对象、未知字段，或 `question`/`library_ids` 不合约束 |
| 404 | `library-not-found` | `library_ids` 中某个编号在 Registry 中不存在 |
| 409 | `library-archived` | `library_ids` 中某个库已归档 |
| 503 | `runtime-unavailable` | 未配置 `LORE_LIBRARY_QMD_BIN` 或提问设置非法；不写运行记录 |
| 503 | `runtime-busy` | 模型锁被占用；不写运行记录 |
| 503 | `storage-failure` | 选库时库无法打开；不写运行记录 |

运行开始后的失败按上一节返回 HTTP 200 的 `grounding_status: "failed"`，不返回 4xx/5xx。

### 与单库提问 `POST /v1/libraries/{library_id}/ask` 的区别

| 方面 | 单库提问 | 跨库提问 `POST /v1/ask` |
|---|---|---|
| 选库 | 路径参数 `library_id` 指定唯一库 | 可选 `library_ids`；不传时取所有活动库；传了按给定顺序 |
| 请求体 | 只有 `question` | 多一个 `library_ids`；其余校验相同 |
| 提示中的来源 | 证据头 `[E<n>]` 不带库名；文章头 `[A<n>]` 总带 `库：…` | 选中多个库时每个 `[E<n>]` 头加 `库：…`；只选一个库时同单库 |
| 材料与预算 | 单库材料进入预算 | 各库材料按库顺序合并，共用同一预算；每库检索 `top_k` 至少 8，每库最多取 `articles_limit` 篇文章、8 条原始证据 |
| 引用与记录里的库 | 全部指向该库 | 每条引用、文章和运行记录 `evidence` 都带各自 `library_id`；记录顶层 `library_id` 为第一个选中库 |
| 未知/归档库 | 路径库未知 404、归档 409 | `library_ids` 任一未知 404、任一归档 409；按列表顺序逐个检查 |
| 页面 | 一期有库内页面入口（不属于本说明范围） | 一期只保留接口，页面入口在二期 |

## 3. 已记录的行为要点

- **同名来源**：两个库可以有相同相对路径、相同标题、甚至相同内容的来源。命中、`source_refs` 和提问引用都以
  `library_id`（以及 `source_id`）区分，不按路径或标题去重；合并检索和跨库提问不会把两个库的同名来源合并成一份。跨库提问中，两库的相同证据片段各自占用独立的 `[E<n>]` 编号与引用条目。
- **过期来源**：已标记为 `expired` 的来源仍可被检索到，也仍可作为提问证据引用；检索返回的 `source_refs[].status` 和提问返回的 `references[].status`
  为 `"expired"`，提问提示的 `[E<n>]` 头会写明 `状态：过期`、有效期和原因。跨库不会自动过滤过期来源。
- **一个库不可用**：只要显式传入了不可用的库编号，整个请求按选库阶段的结果失败（归档 409、未知 404、目录不在等打不开为 503），返回部分结果的情况不存在，也不写运行记录；不传 `library_ids` 时，归档库不参与，目录不在的库被跳过，其余活动库正常检索/提问。
