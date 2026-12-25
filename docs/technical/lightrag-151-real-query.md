# #151 真实 LightRAG 查询与回源实测记录

日期：2026-12-25。执行：macOS 本地独立执行会话（真实 LightRAG、真实隔离 PostgreSQL、真实 GLM，不是离线替身）。
只使用本次新设计的合成业务与合成数据（潮汐观测站），未用真实个人资料、任职经历材料、生产库或密钥值。
分支 `kn/151-real-query`，基线 `origin/feature/knowledge-network` `334d2d8b670f10e830def32ae4f20379a6a36495`。
本文为新增文档，未改动产品代码、测试或契约。2026-12-25 按独立审阅意见补做有效期、过期/被取代/移除/版本失配、
点击出处与证据存档后修订。

## 1. 环境

| 项 | 实际值 |
|---|---|
| LoreLibrary | 工作树 `lore-kn-151-real`，提交 `334d2d8b670f10e830def32ae4f20379a6a36495`，`files` 存储；每阶段进程内 `TestClient`（`create_app(storage=FILES, library_root=..., runtime_dir=...)`），未启动常驻 HTTP 服务 |
| 临时目录 | `/private/tmp/lore-kn-151/{libraries,runtime,evidence}`（真实路径，脚本与脱敏证据见第 2 节） |
| LightRAG 容器 | `lightrag-kn-query`（二期主控预先启动，本次未启停），`http://127.0.0.1:9624` |
| LightRAG 镜像 | `ghcr.io/hkuds/lightrag:v1.5.8`，digest `sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG 版本（`/health`） | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"`，`pipeline_busy: false` |
| LightRAG 鉴权 | 由 `LightRAGClient(key_command=("cat", "~/.config/stellatopia/secrets/lightrag.key"))` 读取并只放 `X-API-Key` 请求头；key 未打印、未写入本文/证据/日志 |
| 生成模型 | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_TOKEN_COMMAND="cat ~/.config/stellatopia/secrets/glm.key"`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240`；由 `HttpModel.from_env()` 真实调用 |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`，本次新建独立库 `lore_kn_151_real`（`postgres` 超级用户连接），未触碰 `lore_knowledge_net` 及其他会话临时库 |
| 数据库迁移 | 用 `lore_library.network_migrate.apply` 应用 `0001_network`、`0002_network_index` |
| 清理 | 本次写入 LightRAG 的合成文档与注入文档均经 `DELETE /documents/delete_document` 删除，结束时 `/documents/paginated` 为 `status_counts.all == 0`、所有 track 为空；容器保持运行；PG 库 `lore_kn_151_real` 按任务约定保留供复核 |

## 2. 合成数据与执行方式

### 2.1 主网络 `t151-tide-network`

两座独立合成库（`files` 存储，各 2 份 raw 文档，文件名相同、内容相似、共享若干实体与不同唯一词）：

| 库 | 文档（上传 filename） | 内容要点 |
|---|---|---|
| 甲 `t151-tide-a`（`8ec3cbd0-5559-4f4f-8000-7c066a3aaf03`） | `ops-log.md` → `raw/articles/2026-12-25-ops-log.md` | 北港观测站、`tide-rig-17`、漂移 `0.4` 厘米、值班组甲、近岸观测规范第三章、浮标阵列季度校准 |
| 甲 | `stock-note.md` → `raw/articles/2026-12-25-stock-note.md` | 甲库仓房、备用浮标 `tide-spare-5` 两套 |
| 乙 `t151-tide-b`（`0571733c-33c4-4b57-86e4-89acd2c62e13`） | `ops-log.md` → `raw/articles/2026-12-25-ops-log.md` | 南礁观测站、`swell-rig-42`、漂移 `0.9` 厘米、值班组乙、近岸观测规范第三章、浮标阵列季度校准 |
| 乙 | `stock-note.md` → `raw/articles/2026-12-25-stock-note.md` | 乙库仓房、备用浮标 `swell-spare-9` 三套 |

- 两库 `ops-log.md` / `stock-note.md` 同名且结构相似，含各自唯一词与跨文档共有词，用于触发 LightRAG 跨文档 `<SEP>` 实体和关系。
- 场景 4a 在首次选库后向甲库上传 `pending-note.md`（`pendingword-77`），`refresh` 后成为 `pending` 映射，未批准、未进入重建。
- 场景 4b 直接向真实 LightRAG 注入一份不在当前重建批次的文档：`file_source=stellatopia-item-0000000000000000deadbeef-g1`，正文含 `rogueword-31`；随后删除。
- 空库网络 `t151-empty-network`：新建空库 `t151-empty`、选库并重建（0 文档），用于验证“全部检索材料不在当前构建内”的真实路径。
- 网络 `t151-tide-network`（`ed49ccba-b2bf-4fe1-b26b-ee5220c8c006`）：首次选入甲、乙两库，4 条来源映射均为 `approved`。

### 2.2 边界网络 `t151-edge-network`（审阅后补测）

独立合成库 `t151-edge-c`（`c10a5359-e910-4859-86f8-349a32526be8`），选库后 4 条映射均为 `approved`：

| 文档（上传 filename） | 上传参数 / 内容要点 | 用途 |
|---|---|---|
| `validity-note.md` → `raw/articles/2026-12-25-validity-note.md` | 上传带 `valid_from=2026-12-01`、`valid_until=2026-12-31`；正文“暖流浮标 `current-buoy-7` 的巡检间隔是 14 天。” | 有效期进入 prompt 与引用 |
| `replace-old.md` → `raw/articles/2026-12-25-replace-old.md` | “旧版观测锚 `anchor-old-3` 的打捞深度是 20 米。” | 被取代（`expire` + `replaced_by`） |
| `replace-new.md` → `raw/articles/2026-12-25-replace-new.md` | “新版观测锚 `anchor-new-8` 的打捞深度是 35 米。” | 取代者 |
| `remove-me.md` → `raw/articles/2026-12-25-remove-me.md` | “临时记录 `temp-note-5` 标记为待移除。” | 被移除（`remove`） |

上传后 `library.record` 的 frontmatter 确认：`validity-note.md` 的 `lore_valid_from=2026-12-01`、`lore_valid_until=2026-12-31`，其余三份无有效期字段（`edge-setup.json`）。
网络 `t151-edge-network`（`f97b16f4-7c5c-4226-b068-cac131262595`）。
版本失配的构造：文档存储的 `source_versions` 取“添加入口提交”的版本，自然流程下映射版本与之一致，未发现非人为的版本落后路径；
因此按单测同法用 SQL 将 `validity-note.md` 的 `network_source.version` 从 2 临时改为 1（研发说明：仅该映射行人工置旧，其余走真实服务路径），查询后恢复为 2（`edge-rejections.json`）。

### 2.3 执行方式

脚本（临时文件，未提交）：`/private/tmp/lore-kn-151/run.py`，状态 `/private/tmp/lore-kn-151/state.json`，
脱敏证据 `/private/tmp/lore-kn-151/evidence/*.json`。各阶段命令形如：

```sh
cd <worktree>
PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-151/run.py <stage>
# 主网络：setup / rebuild1 / rebuild2 / ask-cross / ask-one / ask-insufficient / pending / ask-pending / rogue-insert / ask-rogue / rogue-delete / empty-network / outage
# 边界网络：edge-setup / edge-rebuild1 / edge-probe-validity / edge-mutate / edge-rebuild2 / edge-after-rebuild / edge-view-check / cleanup
```

## 3. 重建实测

| 项 | 主网络 gen1 | 主网络 gen2（新增 pending 并 refresh） | 边界网络 gen1 | 边界网络 gen2（失效/移除后） |
|---|---|---|---|---|
| 耗时 | 269.22 s | 292.17 s | 257.89 s | 123.99 s |
| 状态 | `succeeded` | `succeeded` | `succeeded` | `succeeded` |
| 文档总数/成功/失败 | 4 / 4 / 0 | 4 / 4 / 0 | 4 / 4 / 0 | 2 / 2 / 0 |
| `skipped` | `[]` | `[]` | `[]` | 3 条（见下） |
| 当前代文档 | 4 份 `-g1`：`doc-9045884a…`、`doc-80feab90…`、`doc-167a14d8…`、`doc-4f523dfb…` | 4 份 `-g2`：`doc-9d61adc6…`、`doc-adce7766…`、`doc-7af83a38…`、`doc-5d338e72…` | 4 份 `-g1`：`doc-d1f96ed0…`、`doc-f8c1f1e1…`、`doc-575f69ed…`、`doc-4bc2c321…` | 2 份 `-g2`：`doc-4e36d571…`（validity-note）、`doc-de91e35c…`（replace-new） |
| 旧代清理 | — | gen1 4 份已不在 LightRAG 文档列表，只剩 4 份 `-g2` | — | gen1 4 份已不在 LightRAG 文档列表，只剩 2 份 `-g2` |

边界网络 gen2 的 `skipped`（`rebuild-edge-gen2.json`）：

- `remove-me.md`：`kind: raw`，`reason: "source-unverified"`，detail `source identity does not match the approved mapping`（来源已被移除）；
- `replace-old.md`：`kind: raw`，`reason: "source-unverified"`，detail `source status is superseded`（已被取代）；
- `lore/relations.jsonl`：`kind: relations`，`reason: "unapproved_source"`，`dropped_rows: 1`（`source-supersedes` 行指向失效来源）。

主网络 gen2 只收 4 份已批准来源，甲库新上传的 `pending` 来源未进入构建（`documents_total: 4`，`skipped: []`，不列待审项）。
空库网络重建：0 文档，`succeeded`，耗时约 0.01 s。

## 4. 场景实测表

所有网络查询经 `NetworkQueryService.ask`（LightRAG `POST /query/data` + 回源校验 + `HttpModel.from_env()`），
同步记录原始 `/query/data` 响应、原始返回条目数、`<SEP>` 字段数、模型实际调用次数与耗时。

| # | 场景 | 问题 | 模式 | 原始 `/query/data` | ask 耗时 | 命中材料/引用 | 模型调用 | 结果 |
|---|---|---|---|---|---:|---|---|---|
| 1 | 跨库宏观 | 两座观测站的浮标阵列季度校准分别由哪个值班组执行？数据漂移各是多少？依据哪个规范？ | `mix` | 0.18 s；chunks 4 / refs 4 / entities 24 / relationships 35；14 个含 `<SEP>` 字段 | 4.44 s（模型 3.93 s） | 67 项全接受（7 项多出处）；引用 E1、E2（乙、甲各 1） | 1 | `grounded`；回答含 [E1][E2]，两库数据与原文一致 |
| 2 | 单一库可答、另一库无关 | `swell-rig-42` 的数据漂移是多少，由哪个值班组执行？ | `mix` | 6.16 s；4 / 4 / 24 / 35 | 2.71 s（模型 2.24 s） | 67 项全接受；引用仅 E1（乙库） | 1 | `grounded`；回答未出现甲库内容/引用 |
| 3a | 材料不足（已建索引） | `zzzzqqqqxxxx 不存在的内容？`（ask 实际用题；另两问仅做原始 `/query/data` 探测） | `mix` | 3 个问题均 4 / 4 / 24 / 35（67 项），耗时 4.39–8.72 s | 21.88 s（含模型） | 67 项全接受；引用 0 | 1 | `insufficient_evidence`；模型判材料不足、无引用 |
| 3b | 材料不足（空库网络，补充） | `珊瑚移植项目 reef-project-88 的负责人是谁？` | `mix` | 0.19 s；4 / 4 / 23 / 34（65 项，均来自其他网络） | 0.14 s | 65 项全拒绝 `mapping-missing`；引用 0 | **0** | `insufficient_evidence`，未调用模型 |
| 4a | 未审批新来源（pending） | `pendingword-77` 的待审记录在哪里？ | `mix` | 8.45 s；4 / 4 / 23 / 34（65 项，均为 gen2） | 5.40 s（模型 4.73 s） | 65 项全接受；引用 0；pending 来源不在材料中 | 1 | `insufficient_evidence`；回答称无该记录 |
| 4b | 不在当前重建批次的来源（直插真实 LightRAG） | `rogueword-31` 的记录是什么？ | `naive`, `top_k=1` | 0.11 s；chunks 5 / refs 5 | 5.14 s（模型 4.63 s） | 2 项（rogue chunk + reference）拒绝 `mapping-missing`（`document is outside the current build`），8 项构建内材料接受；引用 0 | 1 | `insufficient_evidence`；rogue 内容未进入材料/回答 |
| 4c | 有效期问答（边界 gen1） | `current-buoy-7` 的巡检间隔是多少？ | `mix` | 3.7 s；4 / 4 / 16 / 17；2 个含 `<SEP>` 字段 | 3.01 s | 41 项全接受；引用 E1（validity-note） | 1 | `grounded`；引用 `valid_from=2026-12-01`、`valid_until=2026-12-31`，prompt 与引用对应无误 |
| 4d | 被取代/过期来源（gen1 构建后 expire 旧、`replaced_by` 新） | `旧版观测锚 anchor-old-3 的打捞深度是多少？` | `mix` | 4 / 4 / 16 / 17（gen1 文档仍被检索到） | 3.66 s | 41 项中 11 接受、30 拒绝；旧源 chunk 拒绝 `source-not-current`（`raw/…replace-old.md: superseded`）；新源接受；引用 0 | 1 | `insufficient_evidence`；旧源内容未进入回答；missing 明确只有 `anchor-new-8` |
| 4e | 已移除/撤回来源（gen1 构建后 `remove`） | `临时记录 temp-note-5 标记为什么？` | `mix` | 4 / 4 / 16 / 17 | 2.95 s | 41 / 11 / 30；remove-me chunk 拒绝 `removed`（`source 77b8e5b6…: source-not-found`）；引用 0 | 1 | `insufficient_evidence`；移除来源未进入回答 |
| 4f | 版本失配（映射行 version 临时置 1，库为 2） | `current-buoy-7` 的巡检间隔是多少？ | `mix` | 4 / 4 / 16 / 17 | 7.55 s | 41 / 11 / 30；validity-note chunk 拒绝 `version-mismatch`（`raw/…validity-note.md: mapped at version 1, library is at 2`）；引用 0 | 1 | `insufficient_evidence`；版本失配来源未进入回答 |
| 4g | 被取代后的新来源（同一 gen1 构建） | `新版观测锚 anchor-new-8 的打捞深度是多少？` | `mix` | 4 / 4 / 16 / 17 | 2.33 s | 41 / 11 / 30（旧源仍 `source-not-current`）；引用 E1（replace-new） | 1 | `grounded`；回答 35 米，只引新源 |
| 4h | 边界网络 gen2 重建后再问旧/移除问题 | `anchor-old-3` / `temp-note-5` 两问 | `mix` | 各 2 / 2 / 10 / 8（仅 gen2 两文档） | 2.23 s / 4.80 s | 22 项全接受，无旧/移除文档可检索；引用 0 | 1 / 1 | 两问均 `insufficient_evidence`；过期/移除来源不再参与回答 |
| 4i | 边界网络 gen2 重建后再问有效期/新来源 | `current-buoy-7` / `anchor-new-8` | `mix` | 各 2 / 2 / 10 / 8 | 5.51 s / 5.69 s | 引用 E1 分别为 validity-note、replace-new；回读校验通过 | 1 / 1 | 均 `grounded`，有效期/编号/片段仍一致 |
| 5a | LightRAG 不可达 | `swell-rig-42` 的数据漂移是多少，由哪个值班组执行？ | `mix`（端口 59999） | `materials` 抛 `LightRAGError`：`LightRAG request failed on POST /query/data: URLError`（0.02 s） | 0.02 s | 引用 0 | **0** | `failed`，`failure_reason: runtime-unavailable`，回答“知识网查询暂时不可用，没有生成回答。” |
| 5b | 个人库问答不受影响 | `tide-rig-17` 的数据漂移是多少？（`/v1/libraries/{id}/ask`） | — | QMD 由最小替身提供 1 条检索命中（未调用真实 QMD） | 1.87 s（模型 1 次） | 引用 E1（甲库、`raw/articles/2026-12-25-ops-log.md`，正文行 2–5，文件行 17 起） | 1 | `grounded`；回答与原文一致，未受 LightRAG 端口不可达影响 |

### 4.1 场景 1 回源核对

答案（合成样例短摘录）：

> 北港观测站（潮汐站甲）……由值班组甲执行……`tide-rig-17` 的数据漂移为 0.4 厘米 [E2]。
> 南礁观测站（潮汐站乙）……由值班组乙执行……`swell-rig-42` 的数据漂移为 0.9 厘米 [E1]。

回读校验（经 `library.source(source_id)` 与库内文件）：

| 引用 | 库 | 路径 | 正文行 / 文件行 | 摘要行数 | SHA-256 与映射一致 | 正文行回读 | 文件行回读 |
|---|---|---|---|---|---:|---|---|---|
| E1 | 乙 `t151-tide-b` | `raw/articles/2026-12-25-ops-log.md` | 1–5 / 16–20 | 5 | 是 | 是 | 是 |
| E2 | 甲 `t151-tide-a` | `raw/articles/2026-12-25-ops-log.md` | 1–5 / 16–20 | 5 | 是 | 是 | 是 |

- 原始响应共 14 个含 `<SEP>` 的 `file_path`/`source_id` 字段；7 个多出处条目（4 entities、3 relationships）全部被接受并映射到正确库，例如
  `entities[3].file_path = stellatopia-item-1ecd…-g1<SEP>stellatopia-item-01dac0…-g1<SEP>stellatopia-item-05bf4f…-g1<SEP>stellatopia-item-4fa47c…-g1`
  （甲库 2 份 + 乙库 2 份），`provenance` 分别指向对应库、来源、版本与摘要。
- 67 项 `items` 全部 `accepted`，`rejected` 与 `skipped` 均为空；全部查询证据中未出现 `source-unverified`、`index-untrusted`。
- 回读一致：引文文本与原文正文行、库内 raw 文件对应行均逐字相等（文件行号按 `file_line_start` 扣除 frontmatter/头部偏移）。
- 两库同名文件分别定位到各自库：E1 只落在乙库 `d9469169…`，E2 只落在甲库 `dfe202f1…`，没有按文件名混淆。

### 4.2 场景 2 核对

材料层仍包含两库 67 项（LightRAG 检索返回全量候选），但回答只使用并引用乙库 E1；
引用列表只有 `library_id=0571733c…`（乙），回答未出现甲库的 `tide-rig-17`、`0.4`、`值班组甲` 或甲库引用。
回读校验与场景 1 同法通过（SHA-256、正文行、文件行均一致）。

### 4.3 场景 3 说明（与“不调用模型”的差异）

真实 LightRAG v1.5.8 对无关问题仍返回全部候选。`ask-insufficient.json` 实际使用的提问是 `zzzzqqqqxxxx 不存在的内容？`；
另两个问题（`珊瑚移植项目 reef-project-88 的负责人是谁？`、`黑洞视界半径如何计算？`）只做了原始 `/query/data` 探测，
三者均返回 67 项（chunks 4 / refs 4 / entities 24 / relationships 35，`insufficient-candidates.json`）。
审阅后又在边界网络（4 文档）对无关问题 `reef-project-88` 做了一次模式探测并存档（`mode-probe.json`）：
`naive` 4 chunks / 4 refs / 0 / 0（0.10 s）；`local` 4 / 4 / 16 / 17（6.72 s）；`global` 4 / 4 / 16 / 17（6.08 s）；
`hybrid` 4 / 4 / 16 / 17（5.16 s）；`mix` 4 / 4 / 16 / 17（0.13 s），各模式均返回全量 chunks。
因此已建索引的网络里，“材料不足”问题会先命中全部可信材料并调用模型一次，由模型按提示词返回 `insufficient_evidence`、无引用（`model_calls: 1`，`counting_model_calls: 1`）。
服务的“不调用模型直接返回 `insufficient_evidence`”分支在真实环境里只在没有任何可信材料时触发：本次以空库网络 3b（65 项全被 `mapping-missing` 拒绝，`model_calls: 0`，0.14 s）验证。

### 4.4 场景 4 核对

- 4a：`pending` 来源上传后 `refresh` 仅新增 1 条 `pending` 映射，未被批准；gen2 重建 `documents_total=4`，未收录该来源。问题 `pendingword-77` 的原始响应只有 4 份 gen2 文档，无 pending 内容；回答 `insufficient_evidence`、无引用。
- 4b：直插文档耗时 107.19 s 处理完成（`doc-08bb21a3…`）；`naive, top_k=1` 查询时原始返回 5 chunks / 5 references（疑似该小语料下 top_k 未限制返回条数，见第 7 节）。rogue 的 chunk 与 reference 两项均被拒绝（`mapping-missing`，detail `document is outside the current build`），未进入 `evidence`、`references` 或回答文本；构建内 8 项被接受，所以模型仍被调用 1 次并回答材料不足。注入文档随后删除（`DELETE /documents/delete_document`，track 变空）。
- 空库网络 3b 同时验证批次外来源整体拒绝与不调模型路径；其原始响应带回了另一网络的 4 份 gen2 文档（见第 7 节多网络共享存储现象）。
- 4c–4f（边界网络，审阅补测）：
  - `expire` 旧源（带 `replaced_by` 新源）与 `remove` 临时源均返回 HTTP 200；旧源状态变为 `superseded`、新源状态 `current` 且 `supersedes` 含旧源 id；被移除来源再查 HTTP 404（`edge-rejections.json`）。
  - 在未重建的 gen1 构建上提问：旧源（superseded）被拒 `source-not-current`（detail `raw/articles/2026-12-25-replace-old.md: superseded`）；移除源被拒 `removed`（detail `source 77b8e5b6…: source-not-found`）；版本映射行置旧为 1 的 validity-note 被拒 `version-mismatch`（detail `raw/articles/2026-12-25-validity-note.md: mapped at version 1, library is at 2`）。三类拒绝均记录在 `rejected` 中，相关来源未进入 `evidence`/回答；新源仍被接受，`anchor-new-8` 回答 `grounded` 并只引新源 E1。
  - 4h/4i：边界网络 gen2 重建（2/2，`skipped` 记录两条 `source-unverified`）后再问，`anchor-old-3` 与 `temp-note-5` 两问在检索结果中已无对应文档、`insufficient_evidence`、0 引用；`current-buoy-7` 与 `anchor-new-8` 仍 `grounded` 且回读校验通过。
  - 版本失配的限定：文件存储自然流程下 `source_versions` 返回“添加入口提交”的版本，映射快照取自同一函数，未找到不借助映射行落后的自然失配路径；本次按单测同法把 `network_source.version` 临时减 1 构造，查询后恢复，其余链路为真实服务与真实库。

### 4.5 有效期（审阅补测，场景 4c/4i）

- 样例 `validity-note.md` 上传时带 `valid_from=2026-12-01`、`valid_until=2026-12-31`；库内 frontmatter 实际写入 `lore_valid_from=2026-12-01`、`lore_valid_until=2026-12-31`（`edge-setup.json`）。
- 真实重建 gen1 后 `ask("current-buoy-7 的巡检间隔是多少？")`：`grounded`，回答“current-buoy-7 的巡检间隔是 14 天 [E1]。……自 2026-12-01 起有效，有效期到 2026-12-31（含当天）[E1]。”
- 送入模型的 E1 片段（`edge-validity-ask.json` 的 `prompt_e_blocks`）：
  `[E1] 来源：validity-note。类型：articles。入库：2026-12-25。文件：raw/articles/2026-12-25-validity-note.md。编号：f34ea7e0dab9cf63d1ad9e81736c2a832e570a94c119e26359cf587a743f23b6。第 1 到 3 行。状态：现行，从 2026-12-01 起，有效到 2026-12-31（含当天）。`
  下接原文片段“# 有效期记录\n\n暖流浮标 current-buoy-7 的巡检间隔是 14 天。”
- 返回引用 E1 对应关系核对：`evidence_id=E1`、`source_id=f34ea7e0…`、`path=raw/articles/2026-12-25-validity-note.md`、`start_line=1`、`end_line=3`、`file_line_start=18`、`valid_from=2026-12-01`、`valid_until=2026-12-31`、`status=current`；`verify_reference` 校验 SHA-256、正文行、文件行均一致。
- gen2 重建后同样问题仍 `grounded`，E1 为同一来源与有效期字段，回读一致。
- 未另测“有效期已过但状态仍 current”的来源渲染（上传/更新接口会拒绝 current + 过去 `valid_until`，要过期需 `expire`/`validity`）；本次覆盖的是现行有效期范围的片段、编号与有效期对应。

### 4.6 点击出处 / `view_url` 访问核对（审阅补测）

- 引用链接按页面模块同一函数构造：`views.view_url(library_id, path, start=start_line, end=end_line)`，再在存在 `file_line_start` 时拼 `#L{file_line_start}`（与 `lore_library/page/views.py` 的 `ask_result_page` 一致）。
- 用 `TestClient(create_app(...), base_url="http://127.0.0.1")`（页面路由只接受 loopback Host；用默认 `http://testserver` 会得 403，已修正后重测）实际 GET 以下 4 个出处链接，结果均 HTTP 200、引用片段各行均出现在页面、文件行锚点存在（`view-url-checks.json`）：

| 来源证据 | 引用 | 链接 | 状态 | 原文行命中 | 锚点命中 |
|---|---|---|---|---|---|
| `ask-cross.json` | E1（乙库 ops-log） | `/page/libraries/0571733c-33c4-4b57-86e4-89acd2c62e13/view?path=raw%2Farticles%2F2026-12-25-ops-log.md&start=1&end=5#L16` | 200 | 是 | 是（`id="L16"`） |
| `ask-cross.json` | E2（甲库 ops-log） | `/page/libraries/8ec3cbd0-5559-4f4f-8000-7c066a3aaf03/view?path=raw%2Farticles%2F2026-12-25-ops-log.md&start=1&end=5#L16` | 200 | 是 | 是（`id="L16"`） |
| `ask-one.json` | E1（乙库 ops-log） | 同上 | 200 | 是 | 是（`id="L16"`） |
| `edge-validity-ask.json` | E1（丙库 validity-note） | `/page/libraries/c10a5359-e910-4859-86f8-349a32526be8/view?path=raw%2Farticles%2F2026-12-25-validity-note.md&start=1&end=3#L18` | 200 | 是 | 是（`id="L18"`） |

- 这说明服务返回的 `library_id/path/start_line/end_line/file_line_start` 可直接拼成有效的原文回源链接。
- 知识网页面对话入口：当前 base 的页面路由清单只有 `/page/networks`、`/page/networks/{network_id}`、`/libraries`、`/refresh`、`/approve`、`/rebuild`、`/graph`，没有知识网问答页或 `/ask` 路由；网络详情页 HTTP 200，页面中无提问表单（`network-page-routes.json`）。因此本次为**链接访问核对，知识网页面对话入口未在当前 base（#360 页面后续补）**，未用无头浏览器点击真实页面对话按钮。

### 4.7 场景 5 核对

- 不可达端口（`http://127.0.0.1:59999`，`timeout=2`）下，`NetworkQueryService.materials` 抛出 `LightRAGError`（`LightRAG request failed on POST /query/data: URLError`，0.02 s）；
  `ask` 返回 `grounding_status: "failed"`、`failure_reason: "runtime-unavailable"`、固定文案、`model_calls: 0`、引用为空。
- 同一阶段通过 `TestClient` 调个人库 `POST /v1/libraries/{甲库}/ask`：真实模型 1 次调用（计数 1），1.87 s，`grounded`；
  引用 E1 为甲库 `raw/articles/2026-12-25-ops-log.md` 正文行 2–5（文件行 17 起），内容与原文一致。个人库问答未因 LightRAG 不可达失败。
- 说明：受“不重启容器”约束，本次没有制造真实 LightRAG 进程宕机，而是用不可达端口实例验证失败分支；个人库检索用了最小 QMD 替身返回 1 条命中，模型调用与原文回读是真实的。该限定同样适用于本文结论。

## 5. 耗时汇总

| 操作 | 耗时 |
|---|---:|
| 主网络 gen1 重建（4 文档，真实 GLM 抽取） | 269.22 s |
| 主网络 gen2 重建（4 文档，真实 GLM 抽取） | 292.17 s |
| 边界网络 gen1 重建（4 文档） | 257.89 s |
| 边界网络 gen2 重建（2 文档，跳过 2 条来源 + 1 条关系） | 123.99 s |
| 空库网络重建（0 文档） | ≈ 0.01 s |
| 场景 1 跨库 ask（含原始 `/query/data` 0.18 s） | 4.44 s（模型 3.93 s） |
| 场景 2 单库 ask（原始 6.16 s） | 2.71 s（模型 2.24 s） |
| 场景 3a 材料不足 ask（原始候选 3 次共 21.26 s，ask 21.88 s 含模型） | 21.88 s |
| 场景 3b 空库网络 ask（原始 0.19 s） | 0.14 s |
| 场景 4a pending ask（原始 8.45 s） | 5.40 s（模型 4.73 s） |
| 场景 4b rogue 插入 / ask / 删除 | 107.19 s / 5.14 s（模型 4.63 s）/ 1.02 s |
| 场景 4c 有效期 ask（边界 gen1，原始 3.7 s） | 3.01 s |
| 场景 4d/4e/4f/4g 拒绝与新源 ask（每次原始 0.15–11.58 s） | 3.66 s / 2.95 s / 7.55 s / 2.33 s |
| 场景 4h/4i gen2 后 ask（原始 2/2/10/8） | 2.23 s / 4.80 s / 5.51 s / 5.69 s |
| 场景 5 不可达 ask / 个人库 ask | 0.02 s / 1.87 s |
| 清理删除（边界 gen2 2 份文档） | 1.02 s、1.03 s（每份含 track 变空轮询）；此前主网络 gen2 4 份 0.0/4.0/2.0/2.0 s、rogue 1.02 s |

## 6. 通过项与失败/跳过

- 通过：场景 1（跨库、同名文件区分、`<SEP>` 多出处处、行号/摘要/原文回读、无 `source-unverified`/`index-untrusted`）、场景 2（只引相关库）、场景 4（pending 不入构建；批次外文档被拒；过期/被取代来源 `source-not-current`；已移除来源 `removed`；版本失配 `version-mismatch`；重建后失效来源 `source-unverified` 跳过且不参与回答；新源回答 `grounded`）、场景 4c/4i（有效期在 prompt、编号、引用与原文对应无误）、场景 4.6（出处链接 200 与原文行/锚点命中）、场景 5（不可达明确失败且不调模型；个人库问答可用）。
- 不完全符合预期：场景 3“材料不足不调用模型”在已建非空索引中不成立（真实 LightRAG 检索不按相关度过滤，`model_calls=1`）；不调用模型的分支仅在空库/全部材料不可信时触发（3b 已验证）。
- 产品失败项：无（四次重建均成功；两次主网络无跳过，边界 gen2 的 3 条跳过均为预期真实报告）。
- 跳过/未验：未制造真实 LightRAG 进程宕机（不可达端口替代）；个人库 `/ask` 的 QMD 检索用最小替身；未上传 Wiki 文章、未验证 Wiki 引用层与 relations 文件；未测试更大语料、真实 `top_k` 取值效果、多网络并发重建；版本失配依赖映射行人工置旧（自然文件存储路径未发现非人为版本落后）；未测“有效期已过但状态仍 current”的渲染；知识网页面对话入口当前 base 不存在（#360 后续补），只核对出处链接。
- 临时脚本问题（非产品缺陷）：场景 1 首次运行因临时脚本校验引用时误取不存在的 `library_name` 字段退出，修正脚本后重跑；页面链接首次因 `TestClient` 默认 Host 被页面路由 403 拒绝，改用 loopback `base_url` 后重测成功；该过程不影响产品代码与结果。

## 7. 发现的问题与真实行为差异

1. **LightRAG 对无关问题也返回全部候选材料，“材料不足不调用模型”在非空网络不成立。**
   最小复现：在已建索引网络上 `ask("zzzzqqqqxxxx 不存在的内容？")`，原始 `/query/data` 返回 4 chunks / 4 refs / 24 entities / 35 relationships，`model_calls=1`，模型返回 `insufficient_evidence`；
   边界网络模式探测（已存档 `mode-probe.json`）中 `naive`/`local`/`global`/`hybrid`/`mix` 均返回全部 4 chunks（实体关系 0 或 16/17）。证据：`insufficient-candidates.json`、`ask-insufficient.json`、`mode-probe.json`。
   影响：服务无法把“问题无材料”判定提前到模型调用之前，每次无关提问都会产生一次模型调用。
2. **多个知识网共用同一个 LightRAG 容器时，检索会带回其它网络的文档。**
   最小复现：空库网络 `t151-empty-network` 查询时，原始 `/query/data` 返回 `t151-tide-network` 的 4 份 gen2 文档（65 项），服务全部以 `mapping-missing` 拒绝（未泄露内容，`model_calls=0`）。证据：`raw-empty-network.json`、`ask-empty-network.json`。
   风险：跨网络共享图谱会把其它网络的 `file_source` 拼进 `<SEP>`，导致一个网络中本可验证的实体/关系整项被拒；建议二期确认是否按网络隔离 LightRAG workspace 或明确单网络单实例约束。
3. **`naive` 模式 `top_k=1` 仍返回全部 5 个 chunks。**
   场景 4b 原始响应 `raw-rogue.json` 为 chunks 5 / references 5（4 份构建内 + 1 份 rogue），与传入 `top_k=1` 的预期条数不符；`mix` 在 4 文档网络上同样返回 4 chunks。需要时另行确认 LightRAG v1.5.8 的 `top_k` 语义，当前产品代码仅透传。
4. **`<SEP>` 与信任校验正常；失效来源按原因拒绝。**
   场景 1 的 14 个 `<SEP>` 字段、7 个多出处条目全部按段映射到正确库，无 `index-untrusted`；
   边界网络实测到 `source-not-current`（superseded）、`removed`（source-not-found）、`version-mismatch`（映射 1 / 库 2）与重建 `source-unverified` 跳过；主网络 gen1/gen2 `skipped: []`，边界 gen2 的跳过均为预期报告。
5. **引文与原文行号正确。**
   E1/E2 的正文行 1–5、文件行 16–20、SHA-256 均与库内原文一致；同名文件按库独立定位（甲/乙各 `ops-log.md`、`stock-note.md` 不混淆）；有效期样例的片段/编号/有效期字段一一对应。

## 8. 对 #151 验收的结论

- 真实环境主路径通过：两库同重建网后，`NetworkQueryService.ask` 能返回 `grounded` 答案，引用编号有效，引文/出处可经服务回读真实原文，行号与摘要正确，跨文档 `<SEP>` 多出处被接受；单一库问题只引相关库；未审批 pending 来源不进入构建和材料；不在当前重建批次的来源被拒绝且不当作可信材料；过期/被取代来源（`source-not-current`）、已移除来源（`removed`）、版本失配（`version-mismatch`）在查询时被拒并记录原因，重建时 `source-unverified` 跳过且不再参与回答；有效期字段进入 prompt 与引用且与原文对应；出处链接可访问并命中原文行与锚点；LightRAG 不可达时网络问答明确失败且不调模型，个人库问答不受影响。
- 限定：
  - “材料不足不调用模型”仅在无可信材料（空库/全部拒绝）时成立；已建非空索引中无关问题仍调用模型 1 次后才返回 `insufficient_evidence`。
  - 版本失配用映射行 `version` 临时减 1 构造（自然文件存储流程未发现非人为失配路径）；恢复原值。
  - 个人库问答的 QMD 检索为最小替身；LightRAG 不可达用不可达端口实例代替真实进程宕机。
  - 知识网页面对话入口在当前 base 不存在，只核对出处链接访问；Wiki/relations 未上传未测。
- 需二期主控注意的实现/验收差异：`ask` 的设计与测试把“材料不足”等同于“没有可信材料因而不调模型”，但真实 LightRAG 对已建索引的非空网络总是返回候选材料，因此无关问题的 `insufficient_evidence` 实际上经过一次模型调用。若验收要求“任何材料不足都不调用模型”，需增加检索相关度阈值/前置判定；若接受“模型判材料不足且不产生引用”，则当前真实行为满足。
- 另需决定多网络共享一个 LightRAG 存储的隔离方式（当前虽由信任层拒绝外部文档，但可能误伤跨网络 `<SEP>` 条目）。
- 未改动 `lore_library/` 产品代码与测试；发现仅记录，供后续 Issue/修复决定。

## 9. 回滚与清理

- 回退：`git revert` 本文所在提交或关闭所在 PR；不影响产品代码。
- LightRAG：本次创建的合成文档与 rogue 文档全部经 `DELETE /documents/delete_document` 删除。`cleanup.json` 记录：删除时每份耗时 0.0–4.0 s（边界 gen2 为 1.02/1.03 s）、删除后每条 track `[]`（含主网络 gen1/gen2、边界网络 gen1/gen2、rogue 全部 15 个 track）、最终 `/documents/paginated` `status_counts.all == 0`、文档数 0；未启停 `lightrag-kn-query`，未触碰 9621/9622/9623 容器。
- PostgreSQL：`lore_kn_151_real` 保留供复核（`cleanup.json` 记录：`network` 3、`network_library` 4、`network_source` 9、`network_index_build` 5、`network_index_document` 14）；不复核时可 `DROP DATABASE lore_kn_151_real`，未触碰 `lore_knowledge_net`。
- 临时目录 `/private/tmp/lore-kn-151/`（脚本 `run.py`、`state.json`、`libraries/`、`runtime/`、`evidence/`：含 `edge-*.json`、`edge-rejections.json`、`edge-validity-ask.json`、`cleanup.json`、`mode-probe.json`、`view-url-checks.json`、`network-page-routes.json` 等）可整目录删除；没有留下常驻进程。
