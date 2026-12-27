# 接口错误码

已登记路由的错误用 `application/problem+json` 返回。响应体至少有 `type`、`title`、`status` 三个字段，`detail` 只在部分错误里有，用来给出这一回的细节（例如哪个文件、哪一天、哪个 revision）。`type` 的形式是：

```text
urn:lorelibrary:problem:<kind>
```

`kind` 是下表的 `kind`，`title` 是表中「含义」列括号里的固定英文标题，`status` 是 HTTP 状态码。返回字段和每个接口可能出现的状态码以 `specs/contracts/files/*.openapi.json` 为准。未登记的路径或 HTTP 方法由 Web 框架返回默认的 404/405 JSON，不是这里的 problem 错误体。

这份清单列出所有 4xx 的 `kind`，覆盖 `files` 和 `postgres` 两种存储。`files` 是当前集成分支使用的存储。

## 4xx 错误码

| kind | HTTP | 含义 | 触发条件 |
|---|---|---|---|
| `malformed-json` | 400 | 请求体不是合法的 UTF-8 JSON，或含有 `NaN`、`Infinity` 这类 JSON 不允许的常量（`Malformed JSON`） | `files` 存储所有 JSON 请求体路由：库管理、修改来源有效期的 `PATCH`、`expire`、`reinstate`、`remove`、`resolve`、`verify`、编译、检索和提问。`postgres` 存储的库管理路由相同；它的 `knowledge_api` 路由把非法 JSON 答成 422 `invalid-input`。 |
| `invalid-input` | 422 | 请求参数或请求体不符合契约的输入要求（`Invalid input`） | 请求体不是对象、缺必需字段、带不接受的字段、字段类型或长度不对、文本含 NUL 或不是 Unicode；`If-Match` 不是恰好一个带引号的正整数；列表的 `status` 不是 `active`、`archived`、`all`，`limit`/`offset` 不是范围内的非负整数；上传的 `filename`、`type`、日期、`status`、`reason` 不合法；`start_line`、`end_line`、`page`、`context_pages` 不是允许的整数或范围（只给一个行号、范围越界、单次超过 400 行等）；`resolve` 引用字段不对、`context_lines` 超过 20、`context_pages` 超过 5、同时给两种上下文或引用行号不是整数；`verify` 的路径不以 `raw/` 开头、行号不是整数或 `quote` 不是文本；`relations` 的 `kind` 不是四种之一；检索或提问的 `query`/`question`、`top_k`/`library_ids` 不合法；版本操作的日期不是日历上有的 `YYYY-MM-DD`、`valid_from` 晚于 `valid_until`、现行来源的 `valid_until` 早于今天、`status=superseded`、`reason` 去掉两端空白后不是 1 到 500 个字符、`replaced_by` 等于来源自己；历史接口的 `path` 为空、超长、以 `/` 开头、含 `..` 段或控制字符，`limit` 不在 1 到 500，`revision` 既不是十进制数字也不是 4 到 40 位十六进制串；`files` 存储的 JSON 请求用了非 JSON 的 `Content-Type`；知识网的 `name` 不是 1 到 120 个字符的文本、带 NUL，或 `POST /v1/networks` 的请求体带 `name` 以外的字段，或 `GET /v1/networks/{network_id}` 的 `network_id` 不是 UUID；`postgres` 存储对路径里的 `library_id` 用了不是 UUID 的文本。 |
| `library-not-found` | 404 | 路径里的 `library_id` 找不到库（`Library not found`） | 库根的 `wikis.json` 里没有这个 id。`files` 存储对任意字符串都按找不到处理；`postgres` 存储先把格式不对的 `library_id` 答成 422 `invalid-input`。 |
| `library-archived` | 409 | 库已归档，而这个操作要求打开的库在用（`Archived library metadata conflict`） | 读、写、上传、修改来源、版本操作、检索、提问、编译和课题关系等路由遇到归档库；`archive` 对已归档库返回 200 且不写，`restore` 是恢复入口。`detail` 说明是哪个归档库。 |
| `network-not-found` | 404 | 路径里的 `network_id` 找不到知识网（`Network not found`） | `GET /v1/networks/{network_id}` 的 `network_id` 是合法 UUID，但不是任何知识网的 id。不是 UUID 的文本属于 422 `invalid-input`。`detail` 写明该 id。 |
| `duplicate-library-name` | 409 | 要创建或采用的库名已经存在（`Duplicate library name`） | `POST /v1/libraries` 或 `POST /v1/libraries/adopt` 的 `name` 已登记在 `wikis.json`，或 `topics/<name>` 目录已经存在。`detail` 以 `library-exists:` 开头。 |
| `stale-revision` | 412 | `If-Match` 里的 revision 不是库现在的 revision（`Stale precondition`） | `PATCH /v1/libraries/{id}`、`POST .../archive`、`POST .../restore` 的 `If-Match` 与库当前 commits 数不符。`PATCH` 即使不改变字段也先比较 revision；`restore` 对在用的库也比较。`detail` 写明两边的 revision。 |
| `missing-precondition` | 428 | 需要 `If-Match` 的路由没有带这个头（`Missing precondition`） | `PATCH /v1/libraries/{id}`、`POST .../archive`、`POST .../restore` 缺少 `If-Match`。 |
| `source-not-found` | 404 | 指定的 `source_id` 不是该库任何 raw 文件的 id（`Source not found`） | `GET .../sources/{source_id}`、`GET .../content`、`PATCH .../sources/{source_id}`、`expire`、`reinstate`、`remove`，以及 `expire` 的 `replaced_by` 指向的来源不存在时。`resolve` 和 `verify` 找不到来源仍回答 200，分别在结果里给 `source_not_found` 或 `code=source_not_found`。 |
| `source-too-large` | 413 | 上传请求体超过大小上限（`Source too large`） | 文本上传（含 HTML）超过 1 MiB，PDF 上传超过 `LORE_LIBRARY_MAX_UPLOAD_BYTES`（默认 20 MiB；`postgres` 存储统一 1 MiB）。声明的 `Content-Length` 超限或流式接收中超过上限都返回，并关闭连接。 |
| `unsupported-media-type` | 415 | 上传的媒体类型、编码、扩展名或 PDF/HTML 内容不被接受（`Unsupported media type`） | `Content-Type` 不是 `application/octet-stream`、`Content-Encoding` 不是 `identity`（或未给）、`filename` 的扩展名不是 `.md`、`.pdf`、`.html`、`.csv`、`.jsonl`（`postgres` 存储为 `.md`、`.csv`、`.jsonl`）；`files` 存储下 PDF 内容不以 `%PDF-` 开头、PDF 抽取被拒绝（例如整份 PDF 没有可抽取的文字层，需要先 OCR），或 HTML 文件没有 HTML 元素或没有可见文字，原因写在 `detail`。 |
| `upload-timeout` | 408 | 上传请求体没有按时收完（`Upload timeout`） | 请求进入后的 15 秒内没收到完整上传体，或客户端在传完前断开。返回后关闭连接。 |
| `invalid-source-file` | 422 | 涉及的 raw 文件读不出合法内容（`Invalid source file`） | 文件 front matter 不能解析、记录的 `lore_line_count` 与正文实际行数不符、PDF/HTML 位置映射文件读不出或已过期；`verify` 的路径落在 `raw/` 下但不构成合法文件路径时也属于这一类。`GET .../sources/{source_id}`、`GET .../content`、`PATCH .../sources/{source_id}`、`resolve`、`verify`、`expire`、`reinstate`、`remove` 会因此返回 422。`listSources` 不失败，读不出的文件被跳过并写进 `warnings`。PDF/HTML 原件与记录 sha256 不符属于 500 `source-integrity-failure`，不是这一项。 |
| `invalid-source-state` | 409 | 来源当前状态不允许这次版本操作（`Invalid source state`） | `expire` 的来源不是 `current`；`expire` 的 `replaced_by` 指向的来源不是 `current`；`reinstate` 的来源已经是 `current`。`detail` 写来源当前的 `status`。 |
| `invalid-wiki-state` | 409 | 当前 Wiki 整批变更与请求的票据或决定冲突（`Invalid Wiki batch state`） | 知识网的 `approve` 或 `reject` 遇到候选版本、成员选择、发布证据已变化或已有相冲的决定。重新读取该网的整批管理预览，核对版本、`selected_at` 和审批进度。 |
| `remove-blocked` | 409 | 删除来源被引用它的文章阻塞（`Remove blocked`） | `POST .../sources/{source_id}/remove` 时，引用该来源的文章有改写不了或解析不了的，或改写后引用核对比改写前多出失败项；整个删除不提交。`detail` 列出阻塞的文章和原因。 |
| `library-referenced` | 409 | 库仍被知识网引用，归档被拒（`Library still referenced by a knowledge network`） | `POST .../archive`（JSON 与页面共用入口）在配置了知识网时复核当前引用：仍被普通关联的知识网引用时返回 409，不隐式解绑，`detail` 列出需要先解除关联的知识网。 |
| `default-upload-library` | 409 | 库是知识网的默认上传库，归档被拒（`Default upload library of a knowledge network`） | 同一归档入口复核到默认上传库绑定时返回 409；所属网存续期间不能解绑或归档，`detail` 写明所在知识网并提示保留原库。所属网删除后按普通规则处理。 |
| `wiki-not-found` | 404 | 按名字找不到 Wiki 文章（`Wiki article not found`） | `GET /v1/libraries/{id}/wiki/{filename}` 的 `filename`（`.md` 可省）不在三个文章目录里；`postgres` 存储读取单篇文章找不到时也用它。 |
| `run-not-found` | 404 | 找不到运行记录（`Run not found`） | `GET /v1/runs/{run_id}` 在运行目录下没有该 id 的处理记录：运行未正常结束没有记录，或旧记录已被清理。 |
| `revision-not-found` | 404 | 历史接口找不到该 revision 或提交（`Revision not found`） | `GET /v1/libraries/{id}/history/{revision}` 的 `revision` 不在该库 revision 范围内，或按十六进制提交 id 解析不到一次提交。`detail` 写明 revision 和路径。 |
| `path-not-found` | 404 | 该提交里没有请求的路径（`Path not found`） | `GET /v1/libraries/{id}/history/{revision}` 的提交存在，但那次提交里没有 `path` 这个文件；页面路由读写不存在的库内路径时也用它。 |
| `index-missing` | 409 | `postgres` 存储的库索引不存在或不是最新的（`Index missing`） | 只在 `postgres` 存储的检索或提问上出现：当前操作需要已建好且最新的索引。`files` 存储在检索前按需更新索引，不用这个错误码。 |

## 不是 HTTP 错误的码

`resolve` 和 `verify` 在 HTTP 200 的响应体里也会报告检查结果，例如 `ResolveResult` 的 `error`（`source_not_found`、`invalid_line_range`、`line_range_out_of_bounds`、`range_too_large`、`content_hash_mismatch`）和 `VerifyResult` 的 `code`（再加 `quote_too_short`、`quote_not_found`、`lines_not_shown`）。这些是引用核对规则的结果，不是 HTTP error，清单和含义见契约里的 `ResolvedSource`、`FailedResolve`、`VerifyResult`。

5xx 错误（`internal-error`、`persistence-unavailable`、`commit-outcome-unknown`、`runtime-unavailable`、`runtime-busy`、`storage-failure`、`source-integrity-failure`）不属于这份 4xx 清单；各自状态码和触发条件看契约的 responses。
