# 个人知识库走查：`main` 在八步流程里实际做了什么

| 项目 | 值 |
| --- | --- |
| 修订 | `main` `91c461ed7a55c6d6659279bcc03f542318b5069e`，分支 `explore/main-walkthrough`，产品代码未改 |
| 执行 | executor-mac（GLM-5.4，Claude Code），2026-12-18 20:32–21:04 UTC；脚本模型部分和 OpenCode 真实模型部分都在这一个时段里 |
| 对应 | [lore-library#120](https://github.com/Stellatopia/lore-library/issues/120) |
| 机器 | macOS（Apple Silicon），本机 Docker 里的 PostgreSQL 16.16，QMD 2.9.0（`@tobilu/qmd`），Python 3.12.16，uv 0.14.0 |

## 结论

八步里两步做到，三步部分做到，三步没有。

| 步骤 | 结论 | 差在哪里 |
| --- | --- | --- |
| 1. 建多个主题的个人库 | 做到了 | — |
| 2. 上传资料并解析 | 部分做到 | 上传、校验、按行计数有；“解析”只是校验，没有任何结构化产物 |
| 3. 生成派生内容、Wiki 文章和关系并落盘 | 部分做到 | Wiki 文章有，权威副本只在 PostgreSQL；派生 JSON 和资料之间的关系没有；库目录里没有任何文章文件 |
| 4. 每个库用本地 Git 记录版本 | 没有 | 没有任何 Git 调用；再次生成是整组替换，旧文章从库里消失，只在运行日志里留有文本 |
| 5. 用 QMD 建索引并检索，定位到原文行 | 做到了 | 索引的是 Wiki 而不是原文；没有 Wiki 就检索不了 |
| 6. 带出处地提问；证据不够时明说 | 部分做到 | 接口和约束做到了，真实模型四个问题里三个带正确出处、一个正确地答“证据不足”；提问和回答不入库，处理记录没有接口，模型的说明不返回给提问的人 |
| 7. 企业库：知识节点构成图谱 | 没有 | 契约、表结构和代码里都没有 |
| 8. 页面：目录树、文章跳转、提问、处理记录 | 没有 | 只有 HTTP 接口和框架自带的 Swagger 页 |

一句话：`main` 是“数据库为准”的实现。原件在服务自己的目录里按 `<库 UUID>/<资料 UUID>` 存放，其余一切（资料元数据、Wiki 文章）在 PostgreSQL 的两张业务表里；检索索引和 Wiki 的物化副本是可以重建的派生物，放在运行目录。库这个概念只存在于数据库的一行里，磁盘上没有一个“库目录”。

## 怎么走的

资料用 #117 的 `bench/corpus/`（`explore/bench-baseline` 的 `de9cfa5`）：4 个库、19 份虚构资料。每个目录建一个库，文件名保持不变。

Wiki 生成先用 `tests/fake_opencode.py` 的脚本模型驱动：它按产品真实的运行时接口调用工具，每份资料写成一篇逐行转述并引用该行的文章。它只证明流程走得通，不代表模型写得怎么样。真实模型在“OpenCode 尝试”一节。

每一步记四样东西：怎么触发（实际请求）、磁盘上有什么、数据库里有什么、结论。磁盘和数据库的事实由一个本会话的工具在每一步前后采集：它调用 HTTP 接口，列出实例目录里新增和变化的文件（路径、字节数、开头一段），再用运行时登录查 PostgreSQL 的行。这个工具没有提交；下文“怎么重现”给出等价的命令。

实例设置（非密钥部分）：

```text
LORE_LIBRARY_DATABASE_URL=postgresql://lore_library_walk:…@127.0.0.1:5433/lore_library_walk
LORE_LIBRARY_PORT=8020
LORE_LIBRARY_SOURCE_ROOT=<worktree>/runtime/walkthrough/source-root
LORE_LIBRARY_RUNTIME_DIR=<worktree>/runtime/walkthrough/runtime
LORE_LIBRARY_QMD_BIN=<npm 前缀>/bin/qmd
LORE_LIBRARY_OPENCODE_BIN=<脚本模型目录>/bin/opencode      # 脚本模型，见 bench/README.md
LORE_LIBRARY_MODEL=scripted/scripted-model
```

下文用 `<source-root>`、`<runtime>` 代指后两个目录，`2933a318-…` 代指观测站库的 UUID（`2933a318-cb89-44e7-8f99-60baa4df4b14`）。

## 第 1 步：建个人库 — 做到了

**怎么触发。** 每个主题一次 `POST /v1/libraries`，请求体是名字和描述：

```http
POST /v1/libraries
{"name": "observatory", "description": "Personal library: the hilltop observatory of the astronomy society"}
```

四次都返回 `201`，4.2 到 26.4 毫秒。四个库是 `observatory`、`lighthouse`、`bakery`、`greenhouse`。

**响应。**

```json
{"id": "2933a318-cb89-44e7-8f99-60baa4df4b14", "name": "observatory",
 "description": "Personal library: the hilltop observatory of the astronomy society",
 "status": "active", "revision": 1,
 "created_at": "2026-12-18T20:32:53.603207Z", "updated_at": "2026-12-18T20:32:53.603207Z"}
```

**磁盘上有什么。** 没有新文件。建库不在磁盘上建目录。

**数据库里有什么。** `library` 表 4 行。整库只有四张表：`library`、`raw_source`、`wiki_article`、`schema_migration`（3 行，对应迁移 0001 到 0003）。

| id | name | status | revision | created_at |
| --- | --- | --- | --- | --- |
| `2933a318-…` | observatory | active | 1 | 2026-12-18 20:32:53.603207+00 |
| `eb01274f-…` | lighthouse | active | 1 | 2026-12-18 20:32:53.611302+00 |
| `8c48441d-…` | bakery | active | 1 | 2026-12-18 20:32:53.616571+00 |
| `dd771451-…` | greenhouse | active | 1 | 2026-12-18 20:32:53.620673+00 |

`library` 的列：`id, name, description, status, revision, created_at, updated_at`。

**结论。** 做到了。库就是这一行；名字可以重复，身份是 UUID。

## 第 2 步：上传资料并解析 — 部分做到

**怎么触发。** 19 份资料各一次上传，请求体是原始字节，文件名走查询参数：

```http
POST /v1/libraries/2933a318-…/sources?filename=telescope-log.csv
Content-Type: application/octet-stream

date,instrument,target,seeing_grade,notes
2026-04-03,16-inch reflector,M42,3,first light after mirror cleaning
…
```

之后 `GET /v1/libraries/2933a318-…/sources?limit=100` 列元数据，`GET /v1/libraries/2933a318-…/sources/a978f509-…/content` 读回内容。

**响应。** 每次返回 `201`，4.2 到 5.8 毫秒：

```json
{"id": "a978f509-d56a-4a0a-8b92-13cb9fabad40", "library_id": "2933a318-…",
 "filename": "telescope-log.csv", "format": "csv", "version": 1, "byte_size": 459,
 "sha256": "f85a2334ab613fa6c3fb5210be286a692cc118d43578e73982e28a33e2a9f8fc",
 "created_at": "2026-12-18T20:33:20.062529Z"}
```

读回的 CSV 和 JSONL 与上传的字节逐字节相同。

**磁盘上有什么。** 19 个新文件，路径是 `<source-root>/<库 UUID>/<资料 UUID>`，没有扩展名，不含原文件名，大小等于上传字节数：

| 路径 | 大小 | 开头 |
| --- | --- | --- |
| `<source-root>/2933a318-…/a978f509-…` | 459 字节 | `date,instrument,target,seeing_grade,notes ⏎ 2026-04-03,16-inch reflector,M42,3,…` |
| `<source-root>/2933a318-…/56ce61f5-…` | 684 字节 | `{"checkin_id": "obs-1001", "member": "M-017", …} ⏎ {"checkin_id": "obs-1002", …` |
| `<source-root>/2933a318-…/d72759da-…` | 1563 字节 | `# Vesper Hollow Observatory Handbook ⏎ Revised 2026-01-12 by the committee …` |

**数据库里有什么。** `raw_source` 表 19 行。列：`id, library_id, filename, format, version, byte_size, line_count, sha256, created_at`。

| id | filename | format | version | byte_size | line_count | sha256（前 12 位） |
| --- | --- | --- | --- | --- | --- | --- |
| `a978f509-…` | telescope-log.csv | csv | 1 | 459 | 7 | `f85a2334ab61` |
| `56ce61f5-…` | member-checkins.jsonl | jsonl | 1 | 684 | 6 | `18bcf5e95106` |
| `d72759da-…` | handbook.md | md | 1 | 1563 | 39 | `826b5b47d743` |

**结论。** 部分做到。上传是原件原样落盘加一行元数据；服务读回时按记录的大小和 SHA-256 核对。“解析”没有：`.md`、`.csv`、`.jsonl` 只被当作 UTF-8 文本校验（无 BOM、无 NUL、非空）并按换行计数，没有分块、字段抽取或任何中间产物。原件不可变，也不能更新、删除或替换；同名文件再传一次是多一行、多一个文件。

## 第 3 步：生成派生内容、Wiki 文章和关系并落盘 — 部分做到

**怎么触发。** 每个库一次 `POST /v1/libraries/<库 UUID>/wiki/generate`，没有请求体。

**响应。** 四次都是 `200`，返回生成报告：

| 库 | duration_s | planned / saved / completed | 文章数 | 引用数合计 |
| --- | --- | --- | --- | --- |
| observatory | 2.41 | 6 / 6 / 6 | 6 | 83 |
| lighthouse | 1.30 | 4 / 4 / 4 | 4 | 46 |
| bakery | 1.28 | 4 / 4 / 4 | 4 | 49 |
| greenhouse | 1.36 | 5 / 5 / 5 | 5 | 56 |

报告的关键列（观测站库）：

```json
{"model": "scripted/scripted-model", "status": "complete", "published": true,
 "planned_count": 6, "saved_count": 6, "completed_count": 6, "duration_s": 2.41,
 "articles": [{"filename": "03-handbook.md", "title": "Handbook",
               "sources": ["d72759da-125d-48b4-99bb-d4f8a6af8721"],
               "citations": 28, "unverified": 0, "attempts": 1}, …],
 "runs": [{"name": "wiki-plan", "steps": 1, "tool_calls": 2, "finish_reason": "tool-calls", "duration_s": 0.95},
          {"name": "wiki-03-handbook-a1", "steps": 1, "tool_calls": 2, "finish_reason": "tool-calls", "duration_s": 0.08}, …],
 "index": {"engine": "qmd", "mode": "bm25", "collection": "lib-2933a318-…",
           "wiki_articles": 6, "files_indexed": 6, "current": true, "duration_s": 0.87}}
```

之后 `GET /v1/libraries/2933a318-…/wiki` 列文章，`GET /v1/libraries/2933a318-…/wiki/03-handbook.md` 读正文：

```markdown
# Handbook

Scripted mirror of `handbook.md` (md, 39 lines): each entry restates one original line and cites it.

## Lines

- L1: # Vesper Hollow Observatory Handbook [[src:d72759da-125d-48b4-99bb-d4f8a6af8721#L1]]
- L3: Revised 2026-01-12 by the committee of the Vesper Hollow Amateur Astronomy Society. [[src:d72759da-…#L3]]
- L8: - The dome key hangs in the combination lockbox at the toolshed door. [[src:d72759da-…#L8]]
```

**磁盘上有什么。** 这一步新增 55 个文件，分四类：

| 类别 | 路径 | 数量 | 大小 | 开头 |
| --- | --- | --- | --- | --- |
| 给 QMD 用的 Wiki 物化副本（可重建） | `<runtime>/qmd/libraries/<库 UUID>/wiki/NN-*.md` | 19 | 734–3232 字节 | 与数据库里的正文逐字节相同 |
| 索引当前性标记 | `<runtime>/qmd/libraries/<库 UUID>/manifest.json` | 4 | 358–557 字节 | `{"01-dome-hours-2026-03.md": "413322de2ba8…", …}` |
| QMD 索引和配置 | `<runtime>/qmd/cache/qmd/index.sqlite`、`<runtime>/qmd/config/qmd/index.yml`、`index.yml.lock.sqlite` | 3 | 323584、1195、4096 字节 | `index.yml`：`collections: ⏎   lib-2933a318-…: ⏎     path: <runtime>/qmd/libraries/2933a318-…/wiki ⏎     pattern: "**/*.md"` |
| 模型运行配置与痕迹 | `<runtime>/opencode/config/opencode/opencode.json`（1064 字节）、`<runtime>/opencode/plugin/index.js`（4697 字节）、`<runtime>/opencode/runs/<时间>_<库>_<运行名>.jsonl`（23 个，1151–3784 字节）、`<runtime>/reports/<库 UUID>/<时间>-generate.json`（4 个，2921–4076 字节） | 29 | 见左 | `opencode.json`：`{"$schema": "https://opencode.ai/config.json", "model": "scripted/scripted-model", "instructions": [], …}` |

没有一个文件是派生 JSON；没有一个文件表达“资料 A 与资料 B 相关”。文章之间也没有链接：脚本模型写的是逐行镜像，没有 `[](NN-….md)` 形式的跳转（真实模型写的文章里有，见“OpenCode 尝试”）。

**数据库里有什么。** `wiki_article` 表 19 行。列：`library_id, filename, title, content, sha256, citations, unverified, created_at`。主键是 `(library_id, filename)`。

| library_id | filename | title | 正文字符数 | citations | unverified |
| --- | --- | --- | --- | --- | --- |
| `2933a318-…` | 01-dome-hours-2026-03.md | Dome hours 2026 03 | 1532 | 13 | 0 |
| `2933a318-…` | 03-handbook.md | Handbook | 3232 | 28 | 0 |
| `2933a318-…` | 05-sponsorship-terms.md | Sponsorship terms | 1898 | 16 | 0 |

**结论。** 部分做到。Wiki 文章是有的，生成后自动重建了索引，引用逐条对照原件校验过（19 篇文章 234 条引用，0 条未校验）。缺三样：派生内容（例如 JSON）没有；分析出的资料之间的关系没有；“落盘”只落在了数据库，磁盘上的 `.md` 是给 QMD 的物化副本，产品文档明确说它可随时丢弃重建。文章由模型一次写成，文件名由“计划里的序号加主题 slug”决定。

## 第 4 步：每个库用本地 Git 记录版本 — 没有

**怎么触发。** 三件事：查有没有 Git；同名文件改了再传一次；重新生成两次。

```http
POST /v1/libraries/2933a318-…/sources?filename=dome-hours-2026-09.md      （把 23:30 改成 23:45 的同名文件）
POST /v1/libraries/2933a318-…/wiki/generate                                 （七份资料）
POST /v1/libraries/2933a318-…/wiki/generate                                 （去掉赞助条款那一份）
GET   /v1/libraries/2933a318-…/wiki/05-sponsorship-terms.md
POST  /v1/libraries/2933a318-…/search   {"query": "sponsorship renewal committee meeting June written notice"}
```

**磁盘上有什么。** 在 `<source-root>`、`<runtime>` 和脚本模型目录下找 `.git*`，一个都没有。产品包里没有任何 Git 调用。

再传一次同名文件，多出一个原件文件 `<source-root>/2933a318-…/499a05f8-…`（691 字节）。两份都留着：第一份是 `b0bf591b-…`，改过的那份是 `499a05f8-…`，在数据库里都是 `version = 1`，两者之间没有任何关联。

每次重新生成，物化目录 `<runtime>/qmd/libraries/2933a318-…/wiki/` 整个被改写：第二次生成后多了 `07-dome-hours-2026-09-changed.md`；第三次生成后 `05-sponsorship-terms.md` 被删除。运行痕迹只增不减：`<runtime>/opencode/runs/` 每次生成多 7 到 8 个 `.jsonl`，`<runtime>/reports/2933a318-…/` 每次多一个 `…-generate.json`。

**数据库里有什么。**

- 第二次生成：`raw_source` 多一行（改过的那份）；`wiki_article` 里原有 6 行全部被改写，第 7 行新增。
- 第三次生成：`05-sponsorship-terms.md` 这一行被删除。

| 时刻 | filename | sha256（前 12 位） | 变化 |
| --- | --- | --- | --- |
| 20:33:26.565 | 03-handbook.md | `2e8f9cc14aef` | 第一次生成 |
| 20:34:05.148 | 03-handbook.md | `2e8f9cc14aef` | 第二次生成：内容相同，`created_at` 变了 |
| 20:34:06.580 | 03-handbook.md | `2e8f9cc14aef` | 第三次生成：同上 |
| 20:33:26.565 | 05-sponsorship-terms.md | `34768f365a21` | 第一次生成 |
| — | 05-sponsorship-terms.md | — | 第三次生成后这一行不存在 |

**再次导入之后能看到之前的样子吗。** 通过接口看不到：`GET …/wiki/05-sponsorship-terms.md` 返回 `404 wiki-not-found`，按它的原话去搜返回 0 条命中，`GET …/wiki` 的列表里也没有它。旧文章的文本只剩一处：模型运行痕迹 `<runtime>/opencode/runs/20261218T203326_2933a318-…_wiki-05-sponsorship-terms-a1.jsonl`（2456 字节），那是写文章的那次工具调用的参数，产品并不把它当版本记录，也没有接口去读。原件本身还在：`sponsorship-terms.md` 的文件和 `raw_source` 行都没动，消失的只是讲它的那篇 Wiki。

**结论。** 没有。再次生成是“整组删除再整组插入”，没有历史、没有修订号、没有回退入口。资料这一侧同样没有版本：每份资料永远是 `version 1`，改过的文件是另一个 UUID。

## 第 5 步：用 QMD 建索引并检索，定位到原文行 — 做到了

**怎么触发。**

```http
GET  /v1/libraries/2933a318-…/index
POST /v1/libraries/2933a318-…/index
POST /v1/libraries/2933a318-…/search   {"query": "dome key combination lockbox toolshed", "top_k": 3}
POST /v1/libraries/2933a318-…/sources/resolve
     {"source_ref": {"library_id": "2933a318-…", "source_id": "d72759da-…", "version": 1,
                     "filename": "handbook.md", "start_line": 6, "end_line": 6,
                     "content_sha256": "826b5b47…"},
      "context_lines": 2}
```

**响应。**

```json
GET /index  → {"engine": "qmd", "mode": "bm25", "collection": "lib-2933a318-…",
               "wiki_articles": 6, "files_indexed": 6, "current": true}
POST /index → 同上，另有 "duration_s": 0.67
POST /search → {"hits": [{"hit_id": "qmd:1", "original_rank": 1, "score": {"value": 0.93, "semantics": "bm25"},
                         "title": "Handbook",
                         "snippet": "@@ -10,4 @@ (9 before, 22 after)\n- L6: ## Dome key [[src:d72759da-…#L6]]\n- L8: - The dome key hangs in the combination lockbox …",
                         "document": {"filename": "03-handbook.md", "start_line": 10, "end_line": 13},
                         "mapping_status": "mapped",
                         "source_refs": [{…, "filename": "handbook.md", "start_line": 6, "end_line": 6, …},
                                         {…, "start_line": 8, "end_line": 8}, {…, "start_line": 9, "end_line": 9},
                                         {…, "start_line": 10, "end_line": 10}]}]}
POST /sources/resolve → {"source_id": "d72759da-…", "version": 1, "filename": "handbook.md",
                         "start_line": 6, "end_line": 6, "content_sha256": "826b5b47…",
                         "status": "resolved", "line_count": 39, "content_hash_verified": true,
                         "text": "## Dome key",
                         "context": "This handbook covers the hilltop dome, its instruments and the rules for members.\n\n## Dome key\n\n- The dome key hangs in the combination lockbox at the toolshed door.",
                         "context_start_line": 4, "context_end_line": 8}
POST /search（"ski lift service interval"）→ {"hits": []}
```

耗时：看索引状态 250 毫秒，重建索引 688 毫秒，检索 353 毫秒，定位 11.5 毫秒。

**磁盘上有什么。** 重建索引改写了 `<runtime>/qmd/cache/qmd/index.sqlite`（344064 字节，内容变了大小没变）和 `manifest.json`（566 字节，内容相同）。没有别的。

**数据库里有什么。** 没有变化。检索和定位不写库。

**结论。** 做到了。命中的是 Wiki 的第 10 到 13 行，映射到原文 `handbook.md` 的第 6、8、9、10 行；定位接口返回原文那几行，并核对存储字节与记录的 SHA-256 一致。范围上要知道两点：索引的是 Wiki 文章，原文本身不可检索，所以没有模型就没有可检索的内容；一次检索约 350 毫秒，几乎全是 QMD 进程启动的时间（见 #117）。

## 第 6 步：带出处地提问；证据不够时明说 — 部分做到

**怎么触发。** 四次 `POST /v1/libraries/2933a318-…/ask`，请求体只有问题。脚本模型被安排了四种行为：读了证据再答、没有证据、引用没读过的行、直接退出。

**响应（脚本模型）。**

| 脚本模型的行为 | grounding_status | run_ok | references | 回答 |
| --- | --- | --- | --- | --- |
| 检索一次、读一行、给出读过的那一行 | `grounded` | true | `handbook.md` 第 10 行 | “Collect the dome key at least twenty minutes before your booked session.” |
| 检索无命中，不给引用 | `insufficient_evidence` | true | 空 | “The library does not establish enough verified evidence to answer this question: the answer could not be grounded in original lines that were read.” |
| 声称“钥匙在挂锁盒里”，但引用的是没读过的第 999 行 | `insufficient_evidence` | true | 空 | 同上一句；模型写的那句话没有返回 |
| 以状态 1 退出 | `failed` | false | 空 | “The answer could not be produced because the model run failed; no generated claim is returned.” |

四次耗时 0.46、0.41、0.07、0.06 秒（服务报告的 `duration_s`）。

**磁盘上有什么。** 提问不写数据库，只在运行目录留两类文件：

| 路径 | 数量 | 大小 | 开头 |
| --- | --- | --- | --- |
| `<runtime>/reports/2933a318-…/<时间>-ask.json` | 3 | 377–677 字节 | `{"question": "How long before a booked session must I collect the dome key?", "answer": "Collect the dome key …", "references": […], …}` |
| `<runtime>/opencode/runs/<时间>_2933a318-…_ask.jsonl` | 2 | 55–708 字节 | 模型每次输出的事件流 |

模型拿到了什么、工具回了什么，服务自己不落盘；脚本模型替身有自己的观察记录（`prompt` 911 字符，以及每次工具调用的请求和响应），那是测试替身的产物，不是产品的。

**数据库里有什么。** 没有变化。没有存问题、回答或引用的表。

**结论。** 部分做到。接口和约束做到了：只有模型在这次提问里真正读过的行才能成为出处，没读过的引用会让整个回答降为“证据不足”，模型运行失败时不返回任何它生成的话。用真实模型问的四个问题见“OpenCode 尝试”：三个有出处且回答与原文一致，一个没有证据时返回了“证据不足”。缺的是留痕：提问和回答只在运行目录的报告文件里，不入库，也没有接口读取；模型写的说明（例如它试过哪些检索词）不会返回给提问的人，只在运行痕迹里；给模型发了什么、模型返回了什么，产品没有一份可展开的记录。

## 第 7 步：企业库由多个知识节点构成图谱 — 没有

**怎么触发。** 没有可触发的操作。读服务给出的契约 `GET /openapi.json`，逐个核对；再读数据库的表和列。

**响应。** 契约里共 18 个操作，全部围绕库、资料、Wiki、索引、检索、定位、提问：

```text
GET    /v1/libraries                      GET    /v1/libraries/{library_id}
PATCH  /v1/libraries/{library_id}         POST   /v1/libraries
POST   /v1/libraries/{library_id}/archive POST   /v1/libraries/{library_id}/restore
POST   /v1/libraries/{library_id}/sources GET    /v1/libraries/{library_id}/sources
GET    /v1/libraries/{library_id}/sources/{source_id}
GET    /v1/libraries/{library_id}/sources/{source_id}/content
POST   /v1/libraries/{library_id}/sources/resolve
GET    /v1/libraries/{library_id}/wiki    POST   /v1/libraries/{library_id}/wiki/generate
GET    /v1/libraries/{library_id}/wiki/{filename}
GET    /v1/libraries/{library_id}/index   POST   /v1/libraries/{library_id}/index
POST   /v1/libraries/{library_id}/search  POST   /v1/libraries/{library_id}/ask
```

名字里带 graph、node、relation、enterprise、edge、link 的操作或 schema：没有。

**磁盘上有什么。** 没有新文件。

**数据库里有什么。** 没有变化。四张表的全部列：

| 表 | 列 |
| --- | --- |
| `library` | id, name, description, status, revision, created_at, updated_at |
| `raw_source` | id, library_id, filename, format, version, byte_size, line_count, sha256, created_at |
| `wiki_article` | library_id, filename, title, content, sha256, citations, unverified, created_at |
| `schema_migration` | version, checksum, applied_at |

名字里带 relation、link、edge、graph、parent、supersed 的列：没有。表与表之间只有两条外键：`raw_source.library_id` 和 `wiki_article.library_id` 指向 `library.id`。

**结论。** 没有。`main` 里没有“企业库”“知识节点”“图谱”的任何痕迹；库与库之间也没有任何关联，一次提问只绑定一个库。

## 第 8 步：页面 — 没有

**怎么触发。** 用 `GET` 访问几个常见路径。

| 路径 | 结果 |
| --- | --- |
| `/` | `404 {"detail": "Not Found"}` |
| `/docs` | `200`，1033 字符的 HTML，标题 “lorelibrary library management api - swagger ui” |
| `/redoc`、`/wiki`、`/libraries` | `404` |

**磁盘上有什么。** 没有新文件。

**数据库里有什么。** 没有变化。

**处理记录在哪里。** 只在运行目录里，没有接口：

| 路径 | 这一次走查后的数量 | 内容 |
| --- | --- | --- |
| `<runtime>/opencode/runs/<时间>_<库>_<运行名>.jsonl` | 41 | 每次模型运行一个文件：事件流（工具调用及其参数、模型的文字输出、用量）；其中 39 个来自 7 次生成，2 个来自提问 |
| `<runtime>/reports/<库 UUID>/<时间>-generate.json` | 6 | 生成报告：篇数、每篇的引用数、每次运行的步数和 token |
| `<runtime>/reports/<库 UUID>/<时间>-ask.json` | 3 | 一次提问的问题、回答、出处、状态 |

“查了哪些库、用了哪些词、命中什么”：库由运行令牌绑定（一次一个库），检索词和命中只出现在模型那次运行的工具调用里，产品不另存。“发给模型的请求和模型的返回”：完整的提示词只有测试替身记录过；产品的报告只有步数和 token 数。

**结论。** 没有。`main` 只有 HTTP 接口。`/docs` 是 FastAPI 自带的接口文档页，不是产品页面。目录树、文章跳转、提问界面、可展开的处理记录都不存在。

## OpenCode 尝试（限时 60 分钟）

**结果：成了。** `main` 的代码没有改，用 OpenCode 1.19.6 加 GLM Coding Plan 完成了一次真实的 Wiki 生成，又问了四个问题。从开始计时刻生成完成是 26 分 30 秒；连同四次提问和取证是 29 分 29 秒，没有到上限。

| 时刻（UTC） | 做了什么 | 耗时 / 大小 |
| --- | --- | --- |
| 20:34:41 | 开始计时 | — |
| 20:34:41–20:34:56 | `npm install -g opencode-ai@1.19.6` | 15 秒，"added 2 packages"；装后 347.4 MiB（6 个文件，其中两份 173.7 MiB 的二进制：`bin/opencode.exe` 和 `node_modules/opencode-darwin-arm64/bin/opencode`） |
| 20:35:27 | 启动：`opencode --version` 输出 `1.19.6` | 5 次的中位数 215 毫秒 |
| 20:35:30–20:36:10 | 预装插件 SDK：`npm install --prefix <runtime>/opencode/config/opencode` | 11 秒，27 个包，约 53 MiB |
| 20:36:38 | `opencode models`（在一个临时 HOME 里） | 列出了模型，但没有写服务要求的 `<runtime>/opencode/cache/opencode/models.json` |
| 20:37:23–20:38:05 | 预装模型目录：`curl https://models.dev/api.json` | 7,086,229 字节，330 个 provider |
| 20:38:47–20:39:17 | 起服务（端口 8021） | — |
| 20:39:23–21:01:11 | 一次真实的 Wiki 生成 | 1307.8 秒 |
| 21:02:30–21:03:38 | 四次提问 | 9.5、17.8、25.4、16.1 秒 |
| 21:04:10 | 取证结束，停止计时 | 共 29 分 29 秒 |

**怎么接的。**

```text
LORE_LIBRARY_OPENCODE_BIN=/opt/homebrew/bin/opencode
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4
LORE_LIBRARY_TOKEN_COMMAND="cat ~/.config/stellatopia/secrets/glm.key"
```

接口地址和模型名取自公开文档页（`docs.bigmodel.cn/cn/coding-plan/tool/opencode`）和模型目录本身：目录里 `zhipuai-coding-plan` 的 `api` 字段就是这个地址，`glm-5.4` 的上下文上限 1,000,000、输出上限 131,072，支持工具调用。密钥只由服务的读取命令交给模型进程的环境。四次提问和生成全部结束后扫描了整个运行目录：没有任何文件含密钥。

**预装时遇到的三件事。**

1. npm 默认不运行 `opencode-ai` 和 `@tobi/qmd` 的安装脚本（allowScripts），提示可以放开。没有放开，两个工具都能运行。
2. 1.19.6 的 `opencode models` 不写服务要求的 `models.json`，还会在配置目录里写一个 `opencode.jsonc`。服务只允许配置目录里有 `opencode.json`、`package.json`、`package-lock.json`、`node_modules` 和内容固定的 `.gitignore`，多一个文件就拒绝运行。所以模型目录是在一个临时 HOME 里试着取的，没取到，最后用 `curl` 把 `https://models.dev/api.json` 放到位（Python 的 `urllib` 取这个地址得到 403）。`opencode run` 自己不写 `opencode.jsonc`，生成和提问的 11 次运行都通过了服务每次启动前的目录校验。
3. 运行目录放在仓库的 worktree 里，OpenCode 的日志显示它把这个 worktree 当作项目，还列出了同一个仓库的全部 worktree，并用它自己的快照仓库跟踪工作目录（`<runtime>/opencode/data/opencode/snapshot/…`）。项目配置被产品的原生开关关掉了：运行目录里没有任何文件含两份 `AGENTS.md` 的特征语句。产品的测试替身对真实启动要求“运行目录的任何上级都没有 `AGENTS.md`”，并且要求只有回环网卡的网络命名空间；这台 Mac 上两条都做不到，这次是按本会话的明确授权在本机直接跑的，不是隔离环境。

**Wiki 生成：怎么触发。** 库里先上传 6 份观测站资料，然后一次 `POST /v1/libraries/479e4e15-…/wiki/generate`，没有请求体。

**响应。** `200`，耗时 1307.8 秒。`status: complete`，`published: true`，`planned = saved = completed = 6`，每篇都是第一次尝试就通过，`unverified` 都是 0，索引随之重建（0.98 秒，`current: true`）。

| 运行 | 模型步数 | 工具调用 | 输入 token | 输出 token | 推理 token | 耗时（秒） |
| --- | --- | --- | --- | --- | --- | --- |
| `wiki-plan` | 4 | 8 | 25,569 | 1,728 | 7,159 | 91.1 |
| `wiki-01-dome-hours-and-booking-limits-a1` | 5 | 7 | 46,281 | 6,586 | 14,196 | 269.8 |
| `wiki-02-dome-key-and-shutter-opening-a1` | 4 | 4 | 25,441 | 3,129 | 7,174 | 143.0 |
| `wiki-03-instrument-care-and-mirror-cleaning-a1` | 4 | 5 | 43,306 | 5,125 | 21,993 | 287.6 |
| `wiki-04-guest-nights-a1` | 4 | 7 | 38,043 | 5,335 | 14,686 | 229.4 |
| `wiki-05-observing-log-and-session-records-a1` | 4 | 5 | 30,118 | 4,777 | 9,089 | 115.5 |
| `wiki-06-aster-bakehouse-sponsorship-a1` | 5 | 8 | 41,690 | 4,222 | 15,083 | 168.7 |
| 合计 | 30 | 44 | 250,448 | 30,902 | 89,380 | 1305.1 |

计划那一步，模型调了 `list_inputs`、六次 `read_input`（把六份资料各自从头读到尾）和 `write_plan`，定了 6 个主题，覆盖全部 6 份资料。写文章的六次运行里，模型只调用了 `list_inputs`、`read_input`、`write_wiki` 三个工具，共 36 次。

产物是 6 篇文章：

| 文件 | 标题 | 字符数 | 行数 | 引用 | 引用的资料数 | 文章间链接 |
| --- | --- | --- | --- | --- | --- | --- |
| `01-dome-hours-and-booking-limits.md` | Dome Hours and Booking Limits | 14,237 | 117 | 127 | 3 | 3 |
| `02-dome-key-and-shutter-opening.md` | Dome Key and Shutter Opening Procedure | 8,274 | 99 | 51 | 2 | 5 |
| `03-instrument-care-and-mirror-cleaning.md` | Instrument Care and Mirror Cleaning | 11,697 | 111 | 98 | 3 | 3 |
| `04-guest-nights.md` | Guest Nights | 12,959 | 93 | 98 | 5 | 4 |
| `05-observing-log-and-session-records.md` | Observing Log and Session Records | 10,361 | 116 | 77 | 3 | 4 |
| `06-aster-bakehouse-sponsorship.md` | Aster Bakehouse Sponsorship | 9,446 | 83 | 64 | 6 | 4 |

第一篇的开头：

```markdown
# Dome Hours and Booking Limits

The Vesper Hollow Amateur Astronomy Society sets the dome's closing times and weekly booking limit by notice, and members with questions write to the dome steward [[src:b672d877-…#L3]] [[src:b672d877-…#L20]]. The 2026-03 notice held from 2026-03-01 until the 2026-09 notice replaced it in full on 2026-09-01, moving closing times later and raising the weekly cap from two to three evening sessions while cutting the warm-room allowance from thirty to fifteen minutes [[src:b672d877-…#L4]] [[src:fcf301ae-…#L4]] [[src:fcf301ae-…#L8-L10]] [[src:fcf301ae-…#L14]]. All six recorded member check-ins, totalling 14 hours, date from April and May 2026 and are therefore counted against the 2026-03 cap of two sessions per week; no member recorded more than one check-in in any week [[src:b6786ac2-…#L1-L6]] [[src:b672d877-…#L14]].

## The two notices

### Issue, effect and contact

| Item | Notice 2026-03 (superseded) | Notice 2026-09 (current) |
…
```

文章里有从资料算出来的结论（例如“六次签到都在 2026-09 通知生效之前，所以按每周两次的上限算”“没有成员在同一周签到超过一次”），每篇末尾有 `## Sources`，文章之间有 `[](NN-….md)` 形式的链接，共 23 个。这些派生内容只存在于 Wiki 的正文里，没有单独的文件。

**磁盘上有什么。**

| 路径 | 数量 | 大小 | 内容 |
| --- | --- | --- | --- |
| `<source-root>/479e4e15-…/<资料 UUID>` | 6 | 459–1563 字节 | 上传的 6 份原件 |
| `<runtime>/opencode/runs/<时间>_479e4e15-…_<运行名>.jsonl` | 7 | 20,898–30,712 字节 | 每次模型运行的事件流：工具调用、输入、输出、模型的文字、用量 |
| `<runtime>/reports/479e4e15-…/20261218T210110-generate.json` | 1 | 4,892 字节 | 生成报告（篇数、引用数、每次运行的步数和 token） |
| `<runtime>/qmd/libraries/479e4e15-…/wiki/*.md` 和 `manifest.json` | 7 | 与数据库里的正文逐字节相同 | 给 QMD 的物化副本和当前性标记 |
| `<runtime>/opencode/data/opencode/`（`opencode.db` 及其 `-wal`、`log/opencode.log`、`snapshot/…`） | 27 | 约 2.1 MiB | OpenCode 自己的会话库、日志和快照仓库；发给模型的完整消息在会话库里 |
| `<runtime>/opencode/config/opencode/` | 3,650 | 约 53 MiB | 服务生成的 `opencode.json`、插件 SDK（`node_modules`）、`package.json`、`package-lock.json`、OpenCode 启动时写的 `.gitignore` |
| `<runtime>/opencode/cache/opencode/models.json` | 1 | 7,086,229 字节 | 预装的模型目录 |

整个 `<runtime>` 此时有 3,706 个文件、约 62.6 MiB，其中 53 MiB 是插件 SDK。

**数据库里有什么。** `wiki_article` 新增 6 行，`created_at` 都在 21:01:09.74 的 4 毫秒之内（一个事务里整组写入）；`raw_source` 新增 6 行。全库此时是 `library` 5 行、`raw_source` 26 行、`wiki_article` 25 行。

**四次提问。**

| 问题 | grounding_status | 耗时 | 模型步数 | 工具调用 | 输入 token | 出处 |
| --- | --- | --- | --- | --- | --- | --- |
| How long before a booked session must I collect the dome key? | `grounded` | 9.3 秒 | 3 | 2 | 8,712 | `handbook.md` 第 10 行 |
| According to the notice in force on 2026-05-01, at what time does the dome close on weekdays? | `grounded` | 17.5 秒 | 4 | 5 | 8,751 | `dome-hours-2026-03.md` 第 3–7 行；`dome-hours-2026-09.md` 第 3 行 |
| What is the ski lift service interval? | `insufficient_evidence` | 25.2 秒 | 5 | 7 | 13,902 | 空 |
| How many check-in hours did member M-017 record in total, and on which dates? | `grounded` | 15.8 秒 | 3 | 3 | 9,897 | `member-checkins.jsonl` 第 1–6 行；`telescope-log.csv` 第 2–3 行 |

- 第 1 题：模型搜了 `dome key collect before session`，读了 `handbook.md` 第 10 行，答“至少提前 20 分钟”，与原文一致。
- 第 2 题（版本陷阱）：模型搜了 `dome closing time weekdays notice`，先对两份 20 行的通知各读第 1–22 行，两次都得到 `line_range_out_of_bounds`，再改读第 1–20 行。答“22:00”，并说明 2026-05-01 时生效的是 2026-03 通知、它到 2026-09-01 才被取代。答案是对的。出处里除了有效的那一版，还带了 2026-09 通知的第 3 行（它的发布日期）：按 #117 量具对版本陷阱的严格判定，这算“错误来源”；只看答案文本是对的。
- 第 3 题：模型换了七种说法去搜（`ski lift service interval`、`ski lift maintenance schedule`、`chairlift servicing interval hours`、`lift inspection frequency`、`ski lift`、`service interval`、`gondola cableway maintenance`），全部没有命中，没有可读的出处。它写了一段说明（列出试过的词），服务没有采用这段文字，返回的是固定的“证据不足”声明。这段说明只在运行痕迹里。
- 第 4 题（要从资料算）：模型搜了 `M-017 check-in hours`，读了签到记录和观测日志，答“共 5 小时，分两次（3 小时和 2 小时）”，与原文一致。

四次提问合计输入 41,262、输出 1,098、推理 1,512 个 token。磁盘上多出 4 个运行痕迹（5,270–15,508 字节）和 4 个报告文件（427–1,533 字节）；数据库没有变化。

**这次没有做的。** 只生成了一次，没有测第二次生成或“改了再生成”；没有在隔离网络里跑；没有另外验证 OpenCode 的有效工具面，依据只有配置里的拒绝列表和运行痕迹（模型确实只调用了产品的五个工具）；四个问题的答案只和原文人工核对过，没有用 #117 的用例集跑。

## 关键发现

以下都是实测，标了“按代码”的除外。

1. **`main` 是“数据库为准”。** 库是 `library` 表的一行，原件按 `<库 UUID>/<资料 UUID>` 存在服务目录，Wiki 在 `wiki_article` 表。磁盘上没有库目录，没有一篇可以作为文件打开的文章。给 QMD 的 Wiki 副本和索引在运行目录里，产品文档说它们可以随时丢弃重建。
2. **没有“解析”。** 上传只校验（UTF-8、无 BOM、无 NUL、非空）并按换行计数。只收 `.md`、`.csv`、`.jsonl`，单文件上限 1 MiB（按规格 SRC-02、SRC-03）；CSV 和 JSONL 被当作普通文本。
3. **没有版本，没有撤回。** 原件不可变，永远是 `version 1`；同名文件改了再传是多一个 UUID，两者没有关联。Wiki 每次生成是整组替换，旧行被删除，没有修订号，也没有回退入口。把一份资料移出库做不到：能做的只有重新生成一篇不提它的 Wiki，原件和元数据仍在库里，下一次生成时模型仍能读到它（按代码：`list_inputs` 列出库里的全部资料）。
4. **检索和提问都以 Wiki 为入口。** 索引里只有 Wiki 文章；原文只能通过 Wiki 里的引用定位。所以没有模型就没有检索，也没有提问。#117 记录了另外三件事：引用里的 UUID 也被索引、纯虚词查询返回分数为 0 的命中、没有 Wiki 的库索引永远不会 current。
5. **一次请求的耗时。** 建库和上传各 4 到 26 毫秒；定位原文 11 毫秒；检索约 350 毫秒、重建索引约 0.7 到 0.9 秒（6 篇文章），其中绝大部分是 QMD 进程启动。每次生成之后和每次 `POST /index` 都对 QMD 存储里的全部 collection 跑一次 `qmd update`（按代码：它不带 collection 参数）。库多了会怎样没有测；#117 的实例里累计到 24 个 collection 时，重建仍是 0.72 到 0.77 秒。
6. **留痕只在运行目录，没有接口。** 提问和回答不入库。运行痕迹 `.jsonl` 里有这一次运行的全部工具调用及其输入和输出；OpenCode 自己的数据库（`<runtime>/opencode/data/opencode/opencode.db`）里存有发给模型的完整消息。产品写的报告文件只有篇数、引用数、步数和 token 数。
7. **macOS 上有两处环境问题，不是产品缺陷，但在一台 Mac 上验证时必须知道。** 这台机器设了系统 HTTP 代理，httpx 把回环请求也交给它并拿回空的 503，测试里的共享服务因此永远“not ready”，设 `NO_PROXY=127.0.0.1,localhost` 后正常。产品在模型超时后的清理路径读 `/proc`（按代码，`lore_library/knowledge/opencode.py` 的 `_group_alive`），macOS 没有这个目录；对应的两个测试 `test_timeout_does_not_leave_owned_wrapper_child_running[*]` 在本机失败。
8. **真实模型这条路在 `main` 上走得通，但慢，而且是串行的。** 6 份小资料（合计约 4.8 KiB）生成 6 篇文章用了 21.8 分钟：计划 91 秒，每篇文章 115 到 288 秒。输入 250,448、输出 30,902、推理 89,380 个 token，推理是输出的 2.9 倍。一次提问 9 到 25 秒，输入 8.7k 到 13.9k 个 token。模型一次只跑一个回合，文章一篇接一篇写（按代码：`KnowledgeService` 用一把运行锁把模型执行串行化）。
9. **模型写得出派生内容，但只在 Wiki 正文里。** 真实模型的文章里有从签到记录和观测日志算出来的结论，文章之间有 23 个 Markdown 链接，每篇末尾列出引用的资料。没有单独的派生文件（例如 JSON），资料之间的关系也只体现在“哪篇文章引用了哪几份资料”上，没有页面可以点这些链接。
10. **版本陷阱在真实模型上的表现。** 答案是对的（2026-05-01 时工作日 22:00 关闭），模型还说明了生效和被取代的日期；但出处里同时带了新版通知的第 3 行。模型第一次读两份 20 行的通知时都要了第 1–22 行，被接口以 `line_range_out_of_bounds` 拒绝后才改对。
11. **“证据不足”时，模型写的说明不返回给提问的人。** 模型换了七种检索词都没有命中，写了一段列出这些词的说明；服务把它换成一句固定的“证据不足”声明。这段说明只在运行痕迹里。
12. **OpenCode 运行时的部署门槛比产品文档写的具体得多。** 要预装版本严格等于 1.19.6 的插件 SDK 和一份模型目录；配置目录里多任何一个文件（例如 `opencode.jsonc`）服务就拒绝运行；1.19.6 的 `opencode models` 不会替你写出那份目录。运行目录放在仓库里时，OpenCode 会把整个仓库当作项目。

## 对“在 `main` 上改，还是从文件结构重新起”有用的事实

这里只分组，不做选择。

**与存储方式无关、两种做法下都能原样用的部分**（按代码）：

- 引用语法 `[[src:UUID#L起-L止]]` 和逐条校验（`verify_citations`）。
- 出处定位接口 `POST …/sources/resolve`：返回原文行，核对版本和 SHA-256，带上下文行，上限 400 行。
- 模型运行时边界：按次运行的令牌、只暴露给模型的工具接口（`/runtime`）、插件、子进程环境最小化、密钥只进模型进程的环境。
- 提问的落地约束：只有这次提问里真正读过的行才能成为出处；证据不足或运行失败时不返回模型生成的话。
- QMD 适配器：输入是一组文章，输出索引和检索结果；它不关心文章存在哪里。
- 契约测试和脚本模型替身。

**和“数据库为准”绑在一起、换成文件为准就要重做的部分**：

- `wiki_article` 表：Wiki 正文和元数据的唯一权威副本。
- `raw_source` 表加原件目录：元数据在库里，原件按 UUID 存放、不带原文件名、不可变、无版本。
- 生成的“整组替换”语义和它没有历史的后果。
- 运行目录里的 `manifest.json`：用文章内容的哈希判断索引是否 current。

**两种做法都要新做的部分**：库目录与文件布局、本地 Git 版本、派生内容（JSON）、资料之间的关系、撤回、图谱、页面、处理记录的接口。

## 怎么重现

脚本模型部分约十分钟，不需要模型。真实模型部分见上一节。

1. **准备实例。** 按 `bench/README.md`“Prepare an instance”起 PostgreSQL 16（角色和授权照 `.github/workflows/ci.yml`）、`uv sync --frozen`、迁移、装 QMD，然后：

   ```bash
   git worktree add <worktree> -b explore/main-walkthrough origin/main
   git -C <worktree> restore --source=explore/bench-baseline --worktree -- bench   # 只取 bench/ 到工作目录，不提交
   cd <worktree>
   python bench/scripted_model.py --root "$SCRIPTED" --runtime "$RUNTIME" --source-root "$SOURCE_ROOT"
   # 把它打印的五个设置和“怎么走的”一节列出的设置一起交给服务
   uv run python -m lore_library
   ```

2. **逐步发请求。** 每一步的请求都在上文原样给出，用 `curl` 即可，例如：

   ```bash
   curl -s -X POST localhost:8020/v1/libraries -H 'content-type: application/json' \
        -d '{"name": "observatory"}'
   curl -s -X POST "localhost:8020/v1/libraries/$LIB/sources?filename=handbook.md" \
        -H 'content-type: application/octet-stream' --data-binary @bench/corpus/observatory/handbook.md
   ```

   生成前要给脚本模型排好脚本（每个模型回合一步）。`bench/scripted_model.py` 的 `queue()` 会为一次生成写好全部脚本；提问的脚本是一个 `{"match": "ask", "steps": [...]}` 文件，写法见 `tests/fake_opencode.py` 开头的说明。

3. **看磁盘。** 实例停下来之后：

   ```bash
   find "$SOURCE_ROOT" -type f -printf '%s %p\n' | sort -k2     # Linux；macOS 用 find … -exec stat -f '%z %N' {} +
   find "$RUNTIME" -type f -not -path '*/node_modules/*' -printf '%s %p\n' | sort -k2
   cat "$RUNTIME"/qmd/libraries/*/manifest.json
   ```

4. **看数据库。** 用迁移管理员或运行时登录连同一个库：

   ```sql
   SELECT table_name, string_agg(column_name, ', ' ORDER BY ordinal_position)
     FROM information_schema.columns WHERE table_schema = 'public' GROUP BY 1 ORDER BY 1;
   SELECT id, name, status, revision, created_at, updated_at FROM library ORDER BY created_at;
   SELECT id, library_id, filename, format, version, byte_size, line_count, left(sha256, 12), created_at
     FROM raw_source ORDER BY library_id, created_at;
   SELECT library_id, filename, title, length(content), left(sha256, 12), citations, unverified, created_at
     FROM wiki_article ORDER BY library_id, filename;
   ```

5. **查版本痕迹。** `find "$SOURCE_ROOT" "$RUNTIME" -name '.git*'` 应当什么都没有；再按第 4 步做一次“同名文件改了再传、重新生成”，比较 `wiki_article.created_at` 和 `GET …/wiki` 的列表。

本会话里，上面的 `find`、`ls`、`du` 和 `mkdir` 被会话的权限模式拒绝了，磁盘和目录部分是同一个 Python 工具按步骤前后各采集一次得到的；结论不依赖采集方式。

真实模型部分（约半小时，其中生成 22 分钟，会消耗 GLM Coding Plan 额度）：

```bash
npm install -g opencode-ai@1.19.6
mkdir -p "$RUNTIME/opencode/config/opencode"            # 另起一个运行目录，不要和脚本模型的共用
#    在这个目录里放 package.json：{"name": "lore-library-runtime", "private": true,
#    "dependencies": {"@opencode-ai/plugin": "1.19.6"}}，然后：
npm install --prefix "$RUNTIME/opencode/config/opencode"
mkdir -p "$RUNTIME/opencode/cache/opencode"
curl -s -o "$RUNTIME/opencode/cache/opencode/models.json" https://models.dev/api.json
```

服务的设置换成 `LORE_LIBRARY_OPENCODE_BIN`、`LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`、`LORE_LIBRARY_LLM_BASE_URL` 和 `LORE_LIBRARY_TOKEN_COMMAND` 四项，值见“OpenCode 尝试”。建库、上传 6 份 `bench/corpus/observatory/` 的资料，`POST …/wiki/generate` 要等 20 多分钟（客户端超时设长一些），然后 `POST …/ask`，请求体 `{"question": "…"}`。运行痕迹在 `<runtime>/opencode/runs/*.jsonl`，每行一个 JSON 事件，`type` 是 `tool_use` 的事件里 `part.state.input` 和 `part.state.output` 就是一次工具调用的输入和输出。

## 八步结论表

| 步骤 | 结论 | 一句话 |
| --- | --- | --- |
| 1. 建多个主题的个人库 | 做到了 | 一个库是 `library` 表的一行，名字可重复，身份是 UUID |
| 2. 上传资料并解析 | 部分做到 | 原件原样落盘并记一行元数据；“解析”只是校验和计行 |
| 3. 生成派生内容、Wiki 文章和关系并落盘 | 部分做到 | Wiki 文章只在 PostgreSQL；派生 JSON 和关系没有；磁盘上只有给 QMD 的副本 |
| 4. 每个库用本地 Git 记录版本 | 没有 | 没有任何 Git 调用；再次生成整组替换，旧文章只能在该次运行的痕迹文件里找到文本 |
| 5. 用 QMD 建索引并检索，定位到原文行 | 做到了 | 命中 Wiki 的行，映射到原文的行并核对哈希；索引里没有原文 |
| 6. 带出处地提问；证据不够时明说 | 部分做到 | 出处必须是这次读过的行；证据不足时返回固定声明；提问和回答不入库，没有处理记录接口 |
| 7. 企业库：知识节点构成图谱 | 没有 | 契约 18 个操作、数据库 4 张表里都没有 |
| 8. 页面：目录树、文章跳转、提问、处理记录 | 没有 | 只有 HTTP 接口和框架自带的 Swagger 页；处理记录只在运行目录 |
