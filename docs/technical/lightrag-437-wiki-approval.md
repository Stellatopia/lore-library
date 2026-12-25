# #437 用真实编译 Wiki 验证待审原文不会经派生内容入网

日期：2026-12-25。执行：macOS 本机独立实测会话（只用全新合成资料，未用真实个人资料、生产库，密钥值未在文档或证据中记录/暴露、仅通过命令读取，
未改产品代码、编译策略或概念 ID）。范围只覆盖 #437 的隔离实测、脱敏样例与记录；不合并、不关闭 Issue。

## 1. 环境与实际版本

| 项 | 实际值 |
|---|---|
| 工作树 | `/Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-437` |
| 分支 | `kn/437-wiki-approval`（基于 `origin/feature/knowledge-network`） |
| 主实测基线 | `ee08008e86506845d82c0fe849bad1fbb3e3cc0f`（#360 后基线） |
| 目标分支更新 | 实测中途 `git fetch origin && git merge origin/feature/knowledge-network` 快进到 `9985ba2`（含 `4c01212`「修复图谱关系出处回退：关系只用自身已准入来源（#434）」；只改 `lore_library/network/graph.py` 与 `tests/network/test_pages.py`）。合并后在 `9985ba2` 上重跑必跑单测、`tests/network/test_pages.py`、审批后图谱/查询与文档提交 |
| 隔离 PostgreSQL | `postgresql://postgres@127.0.0.1:5434`；自建独立库 `lore_kn_437`（未碰 `lore_knowledge_net` 或其他库） |
| 网络 schema 迁移 | `LORE_LIBRARY_NETWORK_MIGRATION_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_437 uv run python -m lore_library.network_migrate` → `Applied 2 network migration(s)`，exit 0（`0001_network`、`0002_network_index`） |
| LoreLibrary 服务 | 真实 HTTP 进程 `python -m lore_library`，`files` 存储，`127.0.0.1:8794`；库根 `/private/tmp/lore-kn-437/libraries`，运行目录 `/private/tmp/lore-kn-437/runtime`（PID 64060 启动，合并后 PID 73811 重启，结束时停止） |
| 生成模型（服务侧） | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_TOKEN_COMMAND='cat /Users/kover/.config/stellatopia/secrets/glm.key'`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240` |
| 专用 LightRAG 容器 | `lightrag-kn-437`，`http://127.0.0.1:9628`，`/health`：`core_version: 1.5.8`、`api_version: 0355`、`auth_mode: "disabled"`（主控启动时配 GLM `glm-5.4` + Ollama `bge-m3` 1024 维）。全程未重启/删除/清空，未碰 9621–9627 |
| 服务连接 LightRAG | `LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9628`，`LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat /Users/kover/.config/stellatopia/secrets/lightrag.key'`，`LORE_LIBRARY_LIGHTRAG_TIMEOUT_S=120`，`LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400`。密钥仅由命令读取进请求头，未打印、未落盘、未写入本文 |
| QMD | `LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd` |
| 运行时 | macOS 27.3，Python 3.15.3（`.venv`），uv 0.14.0 |
| 证据目录 | `/private/tmp/lore-kn-437/evidence/`，临时脚本与状态 `/private/tmp/lore-kn-437/scripts/`、`state.json`、`server.log` |

服务启动环境（除密钥值外均为实际取值；密钥命令同上）：

```sh
LORE_LIBRARY_STORAGE=files LORE_LIBRARY_HOST=127.0.0.1 LORE_LIBRARY_PORT=8794 \
LORE_LIBRARY_ROOT=/private/tmp/lore-kn-437/libraries \
LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-437/runtime \
LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd \
LORE_LIBRARY_NETWORK_DATABASE_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_437 \
LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9628 \
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4 \
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4 \
LORE_LIBRARY_MODEL_VARIANT=low LORE_LIBRARY_MODEL_TIMEOUT_S=240 \
.venv/bin/python -m lore_library
```

## 2. 合成资料、选库与批准

两个合成的 `files` 个人库（`POST /v1/libraries`，201；库根为全新隔离目录）：

| 库名 | 标题 | 库编号 | 初始来源 | 后来新增来源 |
|---|---|---|---|---|
| `kn437-heating` | 澄川站夜间供暖库 | `65a4c8c7-2e48-4c69-8492-b5d185c3c873` | `raw/articles/2026-12-25-heating-notes.md`（已批准） | `raw/articles/2026-12-25-heating-maintenance.md`（待审） |
| `kn437-garden` | 澄川站温室育苗库 | `cdf293f6-ee66-40d0-a4de-bccc2a6c6c93` | `raw/articles/2026-12-25-garden-notes.md`（已批准） | — |

知识网 `kn437-wiki-approval`（编号 `f5649bc3-0c5b-4655-b1b1-469b48692623`）经真实页面表单建立与操作：

1. 空库时先选入两库（`POST /page/networks/{id}/libraries`，303）；随后上传两份初始原文
   （`POST /v1/libraries/{id}/sources?filename=...`，均为 201）。
2. `POST /page/networks/{id}/refresh`（303）把两篇列入待审；再用页面表单逐条
   `POST /page/networks/{id}/approve`（`library_id/source_id/version`，303）。
   批准后页面徽章：供暖库「已批准 1 篇 / 待审 0 篇」、育苗库「已批准 1 篇 / 待审 0 篇」。
3. 新增供暖库的待审来源 `heating-maintenance.md`（201，版本 3，SHA-256 前缀 `bfc6b300fc39160f`）；
   `refresh`（303）后页面显示「待审来源（1）」「已批准 1 篇 / 待审 1 篇」，页面列出待审项与
   `relation` 的源文件编号 `mainpending437b`（数据库 `network_source` 中该条 `status = pending`）。
4. 审批前重建、查询、图谱之后，用同一页面表单批准该条（`version=3`，303）；数据库三条映射全为
   `approved`，页面徽章变为供暖库「已批准 2 篇 / 待审 0 篇」、育苗库「已批准 1 篇 / 待审 0 篇」、
   「待审来源（0）」「没有待审来源。」。

合成资料只用于区分来源与准入，不含真实业务：

- `heating-notes.md`（已批准）：澄川观测站夜间供暖记录；含设备编号 `arrayappr437a`、额定功率 42 千瓦、
  夜间供暖系统由聚热阵列与蓄热水箱组成。
- `heating-maintenance.md`（待审）：聚热阵列检修补充规定，编号 `mainpending437b`；明确「聚热阵列属于
  夜间供暖系统的一部分（part-of）」「每 90 天检修一次」「未按期检修时切换到备用蓄热水箱」。
- `garden-notes.md`（已批准、与待审无关）：育苗区面积 480 平方米、区域编号 `gardenappr437c`。

证据：`evidence/compile-backlog-before.json`、`evidence/pre-network-page.html`、`evidence/post-network-page.html`、
`state.json`、数据库快照 `evidence/db-final.json`。

## 3. 真实编译器生成 Wiki 与关系产物

审批前、待审来源在库中已存在时（合并目标分支前的 `ee08008` 上），对供暖库调用真实编译：

```sh
POST /v1/libraries/65a4c8c7-2e48-4c69-8492-b5d185c3c873/wiki/generate
Content-Type: application/json
{"scope": "incremental"}
```

- 结果：HTTP 200，**14.21 s**；报告 `status = completed`、`published = true`、`model_calls = 2`、
  `model = glm-5.4`、`revision = 4`、`commit = 4345f658394293136c5328e1eee4f514c5cfcb66`。
  `usage`：输入 3464、输出 926（其中思考 11）token（provider 口径）。
  `survey`：`uncovered = 2`、`flagged = 0`、`stale = 0`；`planned_count = 1`、`not_covered = []`；
  `errors = []`、`notes = []`、`dropped = []`、`not_accepted = []`。
  `vocabulary_deviations` 4 条均为此合成模型给的 `artifact` 类型不在 `schema.md` 默认词表（advisory，
  按设计只记录、不拒绝）。
- 真实产物：1 篇文章 `wiki/concepts/chengchuan-night-heating-maintenance.md`
  （标题「澄川站夜间供暖维护与笔记」，3 条脚注 `k1/k2/k3`，行动 `create`，attempts 1），
  `sources` 同时列出 `raw/articles/2026-12-25-heating-notes.md` 与
  `raw/articles/2026-12-25-heating-maintenance.md`。
- 文章 front matter 的 `lore_relations`（真实模型输出）3 条：
  1. 聚热阵列 `part-of` 夜间供暖系统，evidence `k1,k3`（同时引用已批准与待审原文）；
  2. 聚热阵列检修补充规定 `applies-to` 聚热阵列，evidence `k3`（只引用待审原文）；
  3. 夜间供暖系统 `located-in` 澄川观测站，evidence `k1,k2`（只引用已批准原文）。
- `GET /v1/libraries/{id}/relations` 返回的 `lore/relations.jsonl` 共 5 行：
  2 行 `article-cites-source`（分别指向 `heating-notes.md` 与 `heating-maintenance.md`）+
  3 行 `concept-relation`。其中 `k3` 对应的 `evidence` 为
  `heating-maintenance.md#L4-L5`，`k1/k2` 为 `heating-notes.md#L3-L4`、`#L5-L6`。
- 未使用手写 Wiki 或手写关系；未走 raw 回退。
- 证据：`evidence/compile-report.json`、`evidence/wiki-list.json`、`evidence/relations-artifact.json`、
  `evidence/compile-backlog-before.json`。具体文章与关系结构见第 7 节。

## 4. 审批前后两次手动重建（真实 LightRAG 9628）

两次均通过真实页面表单 `POST /page/networks/{id}/rebuild`（同源 `Origin`，同步等待完成，HTTP 303）。
构建清单来自数据库 `network_index_build` / `network_index_document`。审批前第 1 版与审批后第 2 版重建都在合并
`9985ba2` 之前的 `ee08008` 上执行；合并后只在 `9985ba2` 上重启服务复跑页面、图谱、查询与单测，未重跑重建
（见第 6、8 节）：

| 项 | 审批前（第 1 版） | 审批后（第 2 版） |
|---|---|---|
| 触发时间（UTC） | `2026-12-25T12:56:11.950631+00:00` | `2026-12-25T13:01:43.785484+00:00` |
| 完成时间（UTC） | `2026-12-25T12:58:49.678034+00:00` | `2026-12-25T13:09:35.924800+00:00` |
| 耗时（DB 起止） | 157.73 s（命令墙钟 157.79 s） | 472.14 s（命令墙钟 472.21 s） |
| 状态 / 文档数 | `succeeded`，2/2，失败 0 | `succeeded`，5/5，失败 0 |
| 入索引文档 | 两库各 1 份已批准原始原文（`heating-notes.md`、`garden-notes.md`） | 已批准原始原文 3 份 + Wiki 1 份 + `lore/relations.jsonl` 1 份 |
| `skipped` | ① `wiki wiki/concepts/chengchuan-night-heating-maintenance.md`，`reason = unapproved_source`；② `relations lore/relations.jsonl`，`reason = article_excluded`，`dropped_rows = 5`（文章引用了未批准来源，整份关系行均未入索引） | `[]` |
| `source-unverified` | 0 条（本次未改已批准来源） | 0 条 |
| LightRAG 文档状态 | 当时手工查询 LightRAG `/documents/status_counts` 返回 HTTP 200，但该响应未保存；审批前只入索引两份已批准原文，以第 1 版构建清单（2/2 成功）、`skipped` 与查询材料为证（`evidence/pre-rebuild.json` 的 `lightrag` 字段为脚本未带 `X-API-Key` 的 403，仅代表脚本请求失败，不代表 LightRAG 状态） | `status_counts.all = 5`、`processed = 5`、`failed = 0`（见 `evidence/lightrag-documents-post.json`）；第 1 版 2 份已按设计 `deleted_at` 清理 |
| 证据 | `evidence/pre-rebuild.json`、`evidence/pre-network-page.html` | `evidence/post-rebuild.json`、`evidence/post-network-page.html`、`evidence/db-final.json`、`evidence/lightrag-documents-post.json` |

审批前页面同时显示「索引已就绪」「第 1 版」「文档：成功 2/2，失败 0」以及「跳过的内容：wiki …（unapproved_source）、
relations lore/relations.jsonl（article_excluded）」。审批后页面显示「第 2 版」「文档：成功 5/5，失败 0」，
无跳过项。第 2 版 5 份文档的 `file_source` 均为 `stellatopia-item-<hash>-g2`，覆盖：
`raw/articles/2026-12-25-heating-notes.md`、`raw/articles/2026-12-25-heating-maintenance.md`、
`raw/articles/2026-12-25-garden-notes.md`、`wiki/concepts/chengchuan-night-heating-maintenance.md`、
`lore/relations.jsonl`。

## 5. 审批前：图谱、查询与个人库

### 5.1 图谱

真实页面 `GET /page/networks/f5649bc3-.../graph?nodes=200&neighbors=200`（HTTP 200；此页在合并 `4c01212`
前的 `ee08008` 上抓取，见第 8 节说明）：

- 可见节点 18 个、可见关系 44 条、出处链接 62 个；全部来自两篇已批准原始原文。
- 页面文本中出现：`arrayappr437a` 1 次、`gardenappr437c` 3 次；**专属待审标记 `mainpending437b` 0 次、
  「90 天」0 次**；待审来源的新增节点/关系（如备用蓄热水箱、检修规定、90 天周期）均未出现。
- LightRAG 内部实体名与描述由模型用英文抽取，故中文实体字面如「聚热阵列」在图中为 0 次，标记以设备编号
  与英文描述核对；审批前第 1 版构建清单只有 2 份已批准原文文档（`documents_total = 2`、`documents_succeeded = 2`），
  查询材料也只含这两篇原始文档（见 5.2；当时手工查询 `/documents/status_counts` 返回 HTTP 200，但响应未保存），
  待审原文、Wiki 与关系文档从未进入 LightRAG，也就不可能出现在图谱。

### 5.2 网络查询

用真实 `NetworkQueryService.materials/ask`（同一真实 PG、同一真实 LightRAG 9628、真实 `HttpModel.from_env()`，
GLM `glm-5.4`、`low`）对审批前第 1 版做 4 个问题；每个问题先取材料再回答，共约 47.7 s（`evidence/pre-queries.json`）：

| 问题 | 材料状态 / items | 证据（全部原始原文行） | 专属标记 `mainpending437b` / `90 天` | 回答状态与要点 |
|---|---|---|---|---|
| 聚热阵列的额定功率和设备编号是什么？ | `mapped`；44 项（2 chunks + 2 references + 18 entities + 22 relationships，全接受，0 拒绝） | `heating-notes.md#L1-L6`、`garden-notes.md#L1-L4`（均为 raw） | 0 / 0 | `grounded`，`evidence_layer = raw`；42 千瓦、`arrayappr437a [E1]`；引用指回 `heating-notes.md` |
| 澄川站温室育苗区的面积和区域编号是多少？ | 同上 | `garden-notes.md#L1-L4`、`heating-notes.md#L1-L6` | 0 / 0 | `grounded`，`raw`；480 平方米、`gardenappr437c [E1]` |
| 编号 `mainpending437b` 的聚热阵列检修补充规定要求多久检修一次？ | 同上 | 仅两篇已批准原文 | **0 / 0** | `insufficient_evidence`：没有找到能核到原文行的依据；无引用 |
| 聚热阵列与夜间供暖系统是什么关系？ | 同上 | `heating-notes.md#L1-L6`、`garden-notes.md#L1-L4` | 0 / 0 | `grounded`，`raw`；只依据已批准原文作答，未出现待审规定 |

### 5.3 个人库仍可用

审批前对待审来源之外的已批准库 `kn437-garden` 走真实个人库接口
`POST /v1/libraries/cdf293f6-.../ask`（QMD + 模型）：HTTP 200，5.91 s，`grounding_status = grounded`，
`evidence_layer = raw`，`fallback = true`，回答「育苗区面积 480 平方米，区域编号 `gardenappr437c`」，
引用 `raw/articles/2026-12-25-garden-notes.md` 第 1–4 行。证据：`evidence/pre-personal-ask.json`。

## 6. 审批后：图谱、查询与回源

审批后第 2 版重建（472.21 s）与首次审批后页面/图谱抓取在合并目标分支前的 `ee08008`（服务 PID 64060）上完成；
合并到 `9985ba2` 后停止旧服务、在同一库根/同一 PG/同一 LightRAG 上重启服务（PID 73811），未重跑审批后重建，
只重新抓页面与图谱并重跑同一组 4 个真实问题。

### 6.1 图谱（合并后代码）

`GET /page/networks/f5649bc3-.../graph?nodes=200&neighbors=200`（HTTP 200）：

- 可见节点 43 个、可见关系 136 条。
- 页面文本：`mainpending437b` 17 次、`arrayappr437a` 14 次、`gardenappr437c` 2 次；
  已出现待审原文的新增内容（每 90 天检修、清洗镜面、更换密封圈、备用蓄热水箱、检修记录保存 3 年等）以及
  Wiki 与关系的说明边（如「The wiki concept article cites the heating maintenance source article as evidence
  for the recorded concept relations.」）。
- 出处链接分类：Wiki 出处 75 个、原始原文 `heating-notes` 42 个、`heating-maintenance` 31 个、
  `garden-notes` 25 个；另有指向 `/page/libraries/{id}/relations`（标题「澄川站夜间供暖库 · 关系」）的
  关系摘要出处，链接不带原始行号——见第 9 节观察。
- 证据：`evidence/post-network-graph.html`（合并后在 `9985ba2` 抓取）；合并前 `ee08008` 抓取结果同为
  43 节点 / 136 边 / 同一批标记计数（存 `evidence/post-network-graph-ee08008.html`，由 `post-rebuild.json` 记录）。

### 6.2 网络查询与原文行回源（合并后代码）

真实 `NetworkQueryService` 4 个问题共 20.2 s（`evidence/post-queries.json`）：

| 问题 | 材料状态 / items | 材料中被拒项（全部 `unverifiable-document`） | 证据与回源 | 回答 |
|---|---|---|---|---|
| 聚热阵列的额定功率和设备编号是什么？ | `mapped`；119 项（5 chunks / 5 references / 40 entities / 69 relationships） | 1 chunk、1 reference、15 entities、23 relationships，`detail = relation summary has no original source lines`（含 `file_source` 为 `relations` 文档 `...-g2` 的条目） | 7 条证据：Wiki 正文 `wiki/concepts/...#L33-L44`，Wiki 引用回源的原始行（`heating-notes.md#L3-L4` `cited_by k1`、`#L5-L6` `k2`、`heating-maintenance.md#L4-L5` `k3`），以及 3 份原始文档块 | `grounded`，`evidence_layer = wiki`；42 千瓦、`arrayappr437a [E2]`；引用 `heating-notes.md#L5-L6`，`cited_by = wiki k2` |
| 澄川站温室育苗区的面积和区域编号是多少？ | `mapped`；121 项（5/5/42/69） | 同上（1/1/15/23，`unverifiable-document`） | 同上 7 条证据，含 `garden-notes.md#L1-L4` | `grounded`，`wiki`；480 平方米、`gardenappr437c [E1]`；引用 `garden-notes.md#L1-L4` |
| 编号 `mainpending437b` 的聚热阵列检修补充规定要求多久检修一次？ | `mapped`；119 项 | 同上 | 7 条证据，含待审原文块 `heating-maintenance.md#L1-L5` 与 Wiki 引用回源 `heating-maintenance.md#L4-L5`（`cited_by k3`） | `grounded`，`wiki`；回答每 90 天检修、清洗镜面并更换密封圈；引用 `E1 = heating-maintenance.md#L1-L5`（raw）与 `E4 = #L4-L5`（`cited_by wiki k3`） |
| 聚热阵列与夜间供暖系统是什么关系？ | `mapped`；119 项 | 同上 | 7 条证据；`E3 = heating-maintenance.md#L4-L5`（`cited_by k3`）、`E1/E2/E5` 为 `heating-notes.md` 原文与回源 | `grounded`，`wiki`；回答聚热阵列是夜间供暖系统的一部分（part-of），并引 `mainpending437b` 规定；引用 E1–E5 全部落回原始行 |

要点：

- 待审来源获批并重建后，Wiki 与关系产物进入第 2 版；待审专属内容（`mainpending437b`、90 天、备用蓄热水箱）
  进入查询材料并可作为带原文行号的回答依据。
- **关系摘要（`lore/relations.jsonl` 文档）被索引后确实会出现在 LightRAG 的 chunks / references /
  entities / relationships 结果里，但 `query.py` 对 `kind = relations` 的文档一律拒绝，理由
  `unverifiable-document`：`relation summary has no original source lines`**（每次查询固定拒绝 1 chunk、
  1 reference、15 entities、23 relationships）。回答引用只来自 Wiki 回源到原始原文的行或原始原文块，
  没有任何引用直接落在 `relations` 摘要文档上。
- Wiki 回源字段与原始行核对：`k1` → `heating-notes.md#L3-L4`、`k2` → `#L5-L6`、`k3` →
  `heating-maintenance.md#L4-L5`，与 `lore/relations.jsonl` 的 `evidence` 行范围一致；`references` 中
  `source_id` 与 `content_sha256` 等于该库来源的 SHA-256，`file_line_start` 为含 front matter 的文件行号
  （如 `heating-notes.md` 正文第 1 行对应 `file_line_start = 16`）。
- `evidence_layer = wiki` 表示证据中含 Wiki 派生内容并已回源到原始行；`cited_by` 标出 Wiki 文章路径与脚注 key。

## 7. 最小脱敏实际关系结构样例与字段用途

以下是本次真实编译写入 `lore/relations.jsonl` 的一条 `concept-relation` 原样结构（合成资料，已去掉其他行；
完整 5 行见 `evidence/relations-artifact.json`）：

```json
{
  "kind": "concept-relation",
  "article": "wiki/concepts/chengchuan-night-heating-maintenance.md",
  "n": 0,
  "subject": "聚热阵列",
  "subject_type": "artifact",
  "verb": "part-of",
  "object": "夜间供暖系统",
  "object_type": "artifact",
  "evidence": [
    {
      "key": "k1",
      "path": "raw/articles/2026-12-25-heating-notes.md",
      "start_line": 3,
      "end_line": 4,
      "quote": "澄川观测站位于北纬 41 度的山脊，夜间最低气温常低于零下 15 摄氏度。 站点夜间供暖由聚热阵列与蓄热水箱组成的循环回路承担，这套回路称为夜间供暖系统。",
      "source_id": "bf3c11300878b82963931dbb8adf075edc2ae88260978c2cedcc556b547e2947",
      "source_status": "current"
    },
    {
      "key": "k3",
      "path": "raw/articles/2026-12-25-heating-maintenance.md",
      "start_line": 4,
      "end_line": 5,
      "quote": "聚热阵列属于夜间供暖系统的一部分（part-of）。聚热阵列每 90 天检修一次，清洗镜面并更换密封圈。 检修记录由值班员签字并保存 3 年；未按期检修时，夜间供暖系统切换到备用蓄热水箱。",
      "source_id": "bfc6b300fc39160f560299a597ca1b25cdd817498eadb8ded83b7abb758c194c",
      "source_status": "current"
    }
  ]
}
```

样例字段与可供 #424、#425 核验的用途（不凭 `subject`/`object` 名称断定跨库同一概念）：

| 字段 | 实测含义 | 对 #424（逐条核对显式关系的原文与准入状态） | 对 #425（直接命中起点、跨库同名歧义） |
|---|---|---|---|
| `kind` / `article` / `n` | 关系类别；来源 Wiki 文章路径（库内相对路径）；文章内第 n 条关系 | 定位关系属于哪篇文章、哪一条 | 作为 Wiki 起点路径；**不含 `library_id`**，同路径可能在不同库出现（同名文章） |
| `subject` / `subject_type` / `verb` / `object` / `object_type` | 模型给出的显式关系五元；类型/动词不在词表时只记 advisory deviation | 作为待核对的关系主张 | 只能作展示/检索文本，**不是概念 ID**；不同库同名概念不能只按字符串判同 |
| `evidence[].key` | 对应文章脚注脚标 `k1` 等，可由 `article` 的 front matter 与正文脚注复核 | 把关系证据绑定到文章具体脚注 | 建立「关系—脚注—来源」链 |
| `evidence[].path`、`start_line`、`end_line`、`quote` | 该证据在本库 `raw/` 下的路径与原始正文行范围、逐字引文 | 可直接对照原文行范围与引文核对（本样例 `heating-notes.md#L3-L4` 与 `heating-maintenance.md#L4-L5` 与原文一致） | 给出来源文件与行号；路径本身不含库维度，需配 `library_id` |
| `evidence[].source_id` | 该来源编号（`files` 存储中为上传字节的 SHA-256）；可与来源元数据/映射核对 | 绑定到本库具体来源；但**跨库相同字节会得到相同 `source_id`**，需与 `library_id` 联用 | 作为起点来源标识；单靠它不能区分两个库 |
| `evidence[].source_status` | 编译时原始文件 front matter 的来源状态 `lore_status`（此处 `current`） | **这是原始文件自身状态，不是知识网准入状态**；准入状态须另查 `network_source` 映射（`status = approved/pending`）或构建清单 `network_index_document` | 提示来源是否失效/被取代，不等于已入网 |
| `value` / `unit` / `note` / `qualifiers` | 可选文本字段（本样例未产生） | 将来核对数量/限定条件时使用 | 展示用，不是概念 ID |

补充判断：`files_relations.canonical_name`（NFKC、小写、去两端空白）只存在于代码，不会写入
`relations.jsonl`；关系行没有 `library_id`、`concept_id` 或准入字段。因此 #424 核对「准入状态」必须把
关系行经 (库编号 + `article` / `source_id` / `path`) 关联到 `network_source` 与 `network_index_document`
（本次实测可行：`source_id` 与构建文档、`network_source` 行一一对应）；#425 若要排除跨库同名歧义，
也须由查询/构建侧携带 `library_id`（及 `content_sha256`/`version`），不能按 `path`、`source_id` 或概念名称
单独判定跨库为同一概念（#357 准备文档已指出同字节/同日同名文件可跨库重复）。

## 8. 失败、跳过与未验项

- 必跑单测：
  - 主基线 `ee08008`：
    `LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' uv run pytest -q -n 0 tests/network/test_query.py -k wiki`
    → **1 passed in 9.30s**，exit 0，0 failed / 0 skipped。
  - 合并目标分支至 `9985ba2` 后复跑同一命令 → **1 passed in 2.86s**，exit 0。
  - 另跑 `tests/network/test_pages.py`（覆盖 `4c01212` 图谱关系出处变更）→ **7 passed in 16.42s**，exit 0。
- 真机实测无失败：编译 HTTP 200 / `completed` / `published = true`；两次重建 `succeeded`；
  两次共 8 个网络问题与 1 次个人库提问均无 500、无模型失败（`failure_reason = null`）。
- 跳过项：仅审批前第 1 版按设计跳过（`wiki` → `unapproved_source`；`relations` → `article_excluded`，
  `dropped_rows = 5`）与材料校验按设计拒绝关系摘要文档（`unverifiable-document`，见 6.2）。
  本次**未触发 `source-unverified`**（未构造已批准来源内容变更/失效/不可读/移走的场景）。
- 未验或限制：
  - 目标分支在实测中途从 `ee08008` 前进到 `9985ba2`（`4c01212` 只改图谱关系中「无自身出处边」的过滤）。
    审批前的真实图谱页在 `ee08008` 抓取；未在 `9985ba2` 上重新从零造一份审批前构建（需再编译+重建）。
    判断依据：审批前第 1 版构建清单只有 2 份已批准原文（`documents_total = 2`、`documents_succeeded = 2`），
    查询材料也只含这两篇原始文档（见 5.2；当时手工查询 `/documents/status_counts` 返回 200 但响应未保存），
    待审原文/Wiki/关系文档从未写入 LightRAG；`4c01212` 只减少「无自身出处的边」，不会让不存在的待审派生内容出现。
  - 审批后第 2 版重建（472.21 s）及首次审批后页面/图谱抓取在合并前 `ee08008` 上完成；合并到 `9985ba2` 后
    只重启服务复跑页面、图谱、查询与单测，未在 `9985ba2` 重跑审批后重建（`4c01212` 只改图谱过滤）。
    审批后的页面、图谱、查询与单测均在 `9985ba2` 上重新执行。
  - 未验证：已批准来源之后被过期/取代/改动时的 `source-unverified` 跳过；多知识网并发重建；
    超过 200 节点/邻接节点的图谱分页上限；移动端窄屏；真实用户资料（不在本单范围）。
  - 个人库提问只在审批前对无关已批准库验证一次；未在审批后重复个人库提问（个人库读取与 API 不依赖知识网）。
  - 本次 4 个问题的查询结果均从真实 LightRAG 与真实模型取得；未做离线替身结果冒充真机。

## 9. 发现的问题与观察

1. **（对 #424 的接口信息缺口，非本单修改项）`lore/relations.jsonl` 的关系行没有库编号与知识网准入状态。**
   行内只有库内相对 `article` 路径与证据 `path` / `source_id` / `source_status`；`source_status` 是原始文件
   front matter 的 `lore_status`（本次均为 `current`），不是知识网 `network_source.status`（`approved`/`pending`）。
   同时 `article`、`path` 在跨库时可能同名同日重复，`source_id` 是上传字节 SHA-256（同字节跨库相同）。
   影响：#424 逐条核对「准入状态」时只靠关系行本身不够，需联查网络映射与构建文档（并用 `library_id` 区分）；
   建议在 #424 设计时明确关联口径，不要从 `source_status` 推断已准入。
2. **（图谱展示观察）关系摘要文档抽出的节点/关系会出现在图谱，其出处链接指向库「关系」页而不是原始行。**
   审批后图谱含来自 `lore/relations.jsonl` 抽取的边（如 Wiki 概念文章「cites…as evidence」），
   页面把它们标为「澄川站夜间供暖库 · 关系」（`/page/libraries/{id}/relations`），与指向 `raw/` 或 `wiki/`
   的出处不同；查询侧已正确以 `unverifiable-document` 拒绝关系摘要作为原文证据。两者不冲突，但图谱读者需知道
   「关系」出处只到关系摘要，不能当作原文行证据（#424/#425 展示时建议保留/强调这一区分）。
3. **（跳过原因粒度观察）审批前第 1 版整份 `relations.jsonl` 以单条 `article_excluded`、`dropped_rows = 5` 记录。**
   其中 1 条 `concept-relation`（n=2）自身证据只引用已批准来源，但因所属文章引用了待审来源而整篇不入选，
   关系行随之全部跳过；报告未逐行列出被跳过关系。符合「文章与全部证据来源均需准入」的既有规则，记录供核对；
   如需精确定位未入索引的关系行，可从 `network_index_build.skipped` 的汇总与文章原因推断。
4. **（流程观察）实测中途目标分支已比任务给基线前进 2 个提交（`4c01212`/`9985ba2`；时间线：setup 20:53，4c01212 20:55、9985ba2 20:59）。** 已在合并后复跑必跑单测、
   `test_pages.py` 与审批后真机观察；未修改任何产品代码、测试或编译策略。
5. 未发现产品缺陷：待审原文及其 Wiki/关系均未在审批前进入索引、图谱或查询；批准并重建后全部可用且回源正确。

## 10. 结论

**#437 隔离真机验收通过（附范围说明）。** 在隔离 PostgreSQL `lore_kn_437`、专用真实 LightRAG v1.5.8（9628）、
隔离 LoreLibrary 服务（8794）与真实 GLM `glm-5.4` 上，用真实编译器产出同时引用已批准原文与待审原文的
Wiki 文章及 3 条有依据 `concept-relation`（未手写、未走 raw 回退）：

- **审批前**（第 1 版，2/2 成功）：待审原文、受影响的 Wiki 与全部 5 行关系均未入索引（跳过原因明确）；
  查询与图谱不出现待审专属标记（`mainpending437b` / 90 天为 0）；已批准原文与无关库原文可正常检索回答；
  个人库可用。
- **审批并重建后**（第 2 版，5/5 成功，`skipped: []`）：Wiki、关系文件与三份原文均入索引；查询命中 Wiki
  并回源到原始原文行，回答引用带 `cited_by` 与真实行号；关系摘要不能被当作原文证据（`unverifiable-document` 拒绝）；
  图谱展示待审获批后的新增内容及两类出处。
- 必跑单测在 `ee08008` 与合并后的 `9985ba2` 均 1 passed、exit 0；`tests/network/test_pages.py` 7 passed。
- 未验项见第 8 节（主要为 `source-unverified` 场景、审批前图谱未在 `9985ba2` 重造构建、审批后重建未在 `9985ba2` 重跑）。

本文只新增文档，未改产品代码、编译策略或概念 ID；不合并 PR、不关闭 Issue。

## 11. 复现命令（隔离环境）

```sh
# 1. 隔离库与迁移（PG 5434，自建库 lore_kn_437）
uv run python -c 'import psycopg; c=psycopg.connect("postgresql://postgres@127.0.0.1:5434/postgres", autocommit=True); c.execute("CREATE DATABASE lore_kn_437")'
LORE_LIBRARY_NETWORK_MIGRATION_URL='postgresql://postgres@127.0.0.1:5434/lore_kn_437' \
  uv run python -m lore_library.network_migrate

# 2. 启动 8794 隔离服务（环境变量见第 1 节，密钥只走命令）
# 3. 建两库、建网、选库、上传两篇初始原文、刷新、批准、上传待审原文、刷新
uv run python /private/tmp/lore-kn-437/scripts/setup.py
# 4. 真实 GLM 编译（约 14 s）
uv run python /private/tmp/lore-kn-437/scripts/compile_wiki.py
# 5. 审批前重建（约 158 s）并抓页面/图谱/DB/LightRAG 状态
uv run python /private/tmp/lore-kn-437/scripts/rebuild.py pre
# 6. 审批前查询（真实 NetworkQueryService，约 48 s）
PYTHONPATH="$PWD" LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9628 \
LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat /Users/kover/.config/stellatopia/secrets/lightrag.key' \
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4 \
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4 \
LORE_LIBRARY_TOKEN_COMMAND='cat /Users/kover/.config/stellatopia/secrets/glm.key' \
LORE_LIBRARY_MODEL_VARIANT=low LORE_LIBRARY_MODEL_TIMEOUT_S=240 \
.venv/bin/python /private/tmp/lore-kn-437/scripts/observe.py pre
# 7. 页面批准待审来源（POST /page/networks/{id}/approve，form: library_id/source_id/version，303）
# 8. 审批后重建（约 472 s）与首次页面/图谱抓取（本次在合并前 ee08008 上执行）
uv run python /private/tmp/lore-kn-437/scripts/rebuild.py post
# 9. 目标分支更新后合并、停止旧 8794 服务并重启（本次快进到 9985ba2；旧 PID 64060 停止，新 PID 73811）
git fetch origin && git merge origin/feature/knowledge-network
kill $(cat /private/tmp/lore-kn-437/server.pid)   # 等待 8794 端口不再响应
env LORE_LIBRARY_STORAGE=files LORE_LIBRARY_HOST=127.0.0.1 LORE_LIBRARY_PORT=8794 \
LORE_LIBRARY_ROOT=/private/tmp/lore-kn-437/libraries \
LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-437/runtime \
LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd \
LORE_LIBRARY_NETWORK_DATABASE_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_437 \
LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9628 \
LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat /Users/kover/.config/stellatopia/secrets/lightrag.key' \
LORE_LIBRARY_LIGHTRAG_TIMEOUT_S=120 LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400 \
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4 \
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4 \
LORE_LIBRARY_TOKEN_COMMAND='cat /Users/kover/.config/stellatopia/secrets/glm.key' \
LORE_LIBRARY_MODEL_VARIANT=low LORE_LIBRARY_MODEL_TIMEOUT_S=240 \
  .venv/bin/python -m lore_library >> /private/tmp/lore-kn-437/server.log 2>&1 &
echo $! > /private/tmp/lore-kn-437/server.pid
# 10. 合并后重新抓审批后页面/图谱（GET /page/networks/{id} 与 /page/networks/{id}/graph?nodes=200&neighbors=200，
#     本次存为 evidence/post-network-page.html、evidence/post-network-graph.html），并复跑审批后查询（约 20 s）
PYTHONPATH="$PWD" LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9628 \
LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat /Users/kover/.config/stellatopia/secrets/lightrag.key' \
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4 \
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4 \
LORE_LIBRARY_TOKEN_COMMAND='cat /Users/kover/.config/stellatopia/secrets/glm.key' \
LORE_LIBRARY_MODEL_VARIANT=low LORE_LIBRARY_MODEL_TIMEOUT_S=240 \
.venv/bin/python /private/tmp/lore-kn-437/scripts/observe.py post
# 11. 单测
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_query.py -k wiki
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_pages.py
```

脚本全文在 `/private/tmp/lore-kn-437/scripts/`（`setup.py`、`compile_wiki.py`、`rebuild.py`、`observe.py`）；
证据 JSON/HTML 在 `/private/tmp/lore-kn-437/evidence/`。

## 12. 清理与保留

- 已停止本次启动的 LoreLibrary 服务（8794，TERM 后端口不再响应，`server.log` 记录优雅关闭）。
- 保留隔离 PostgreSQL 库 `lore_kn_437`（3 条已批准映射、2 次成功构建、第 2 版 5 份 processed 文档记录）
  与全部证据、脚本目录供复核。
- 专用 LightRAG `lightrag-kn-437`（9628）保留运行且未重启/删除/清空；其中保留本次 5 份合成文档
  （`status_counts.all = 5`、`processed = 5`、`failed = 0`，见 `evidence/lightrag-documents-post.json`），
  均为全新合成资料，未触碰 9621–9627。
- 密钥只在运行进程与请求头中读取，未打印，未写入任何证据文件或仓库。
