# #151 真实 LightRAG 查询与回源实测记录

日期：2026-12-25。执行：macOS 本地独立执行会话（真实 LightRAG、真实隔离 PostgreSQL、真实 GLM，不是离线替身）。
只使用本次新设计的合成业务与合成数据（潮汐观测站），未用真实个人资料、任职经历材料、生产库或密钥值。
分支 `kn/151-real-query`，基线 `origin/feature/knowledge-network` `334d2d8b670f10e830def32ae4f20379a6a36495`。
本文为新增文档，未改动产品代码、测试或契约。

## 1. 环境

| 项 | 实际值 |
|---|---|
| LoreLibrary | 工作树 `lore-kn-151-real`，提交 `334d2d8b670f10e830def32ae4f20379a6a36495`，`files` 存储；每阶段进程内 `TestClient`（`create_app(storage=FILES, library_root=..., runtime_dir=...)`），未启动常驻 HTTP 服务 |
| 临时目录 | `/private/tmp/lore-kn-151/{libraries,runtime,evidence}`（真实路径，脚本与脱敏证据见第 2 节） |
| LightRAG 容器 | `lightrag-kn-query`（二期主控预先启动，本次未启停），`http://127.0.0.1:9624` |
| LightRAG 镜像 | `ghcr.io/hkuds/lightrag:v1.5.8`，digest `sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG 版本（`/health`） | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"`，`pipeline_busy: false` |
| LightRAG 鉴权 | 由 `LightRAGClient(key_command=("cat", "/Users/kover/.config/stellatopia/secrets/lightrag.key"))` 读取并只放 `X-API-Key` 请求头；key 未打印、未写入本文/证据/日志 |
| 生成模型 | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_TOKEN_COMMAND="cat /Users/kover/.config/stellatopia/secrets/glm.key"`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240`；由 `HttpModel.from_env()` 真实调用 |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`，本次新建独立库 `lore_kn_151_real`（`postgres` 超级用户连接），未触碰 `lore_knowledge_net` 及其他会话临时库 |
| 数据库迁移 | 用 `lore_library.network_migrate.apply` 应用 `0001_network`、`0002_network_index` |
| 清理 | 本次写入 LightRAG 的 4 份合成文档与 1 份注入文档均经 `DELETE /documents/delete_document` 删除，结束时 `/documents/paginated` 为 `status_counts.all == 0`；容器保持运行；PG 库 `lore_kn_151_real` 按任务约定保留供复核 |

## 2. 合成数据与执行方式

两座独立合成库（`files` 存储，各 2 份 raw 文档，文件名相同、内容相似、共享若干实体与不同唯一词）：

| 库 | 文档（上传 filename） | 内容要点 |
|---|---|---|
| 甲 `t151-tide-a`（`8ec3cbd0-5559-4f4f-8000-7c066a3aaf03`） | `ops-log.md` → `raw/articles/2026-12-25-ops-log.md` | 北港观测站、`tide-rig-17`、漂移 `0.4` 厘米、值班组甲、近岸观测规范第三章、浮标阵列季度校准 |
| 甲 | `stock-note.md` → `raw/articles/2026-12-25-stock-note.md` | 甲库仓房、备用浮标 `tide-spare-5` 两套 |
| 乙 `t151-tide-b`（`0571733c-33c4-4b57-86e4-89acd2c62e13`） | `ops-log.md` → `raw/articles/2026-12-25-ops-log.md` | 南礁观测站、`swell-rig-42`、漂移 `0.9` 厘米、值班组乙、近岸观测规范第三章、浮标阵列季度校准 |
| 乙 | `stock-note.md` → `raw/articles/2026-12-25-stock-note.md` | 乙库仓房、备用浮标 `swell-spare-9` 三套 |

- 两库 `ops-log.md` / `stock-note.md` 同名且结构相似，含各自唯一词与跨文档共有词（浮标阵列、季度校准、近岸观测规范、备用浮标），用于触发 LightRAG 跨文档 `<SEP>` 实体和关系。
- 场景 4a 在首次选库后向甲库上传 `pending-note.md`（`pendingword-77`），`refresh` 后成为 `pending` 映射，未批准、未进入重建。
- 场景 4b 直接向真实 LightRAG 注入一份不在当前重建批次的文档：`file_source=stellatopia-item-0000000000000000deadbeef-g1`，正文含 `rogueword-31`；随后删除。
- 空库网络 `t151-empty-network`：新建空库 `t151-empty`、选库并重建（0 文档），用于验证“全部检索材料不在当前构建内”的真实路径。
- 网络 `t151-tide-network`（`ed49ccba-b2bf-4fe1-b26b-ee5220c8c006`）：首次选入甲、乙两库，4 条来源映射均为 `approved`。

脚本（临时文件，未提交）：`/private/tmp/lore-kn-151/run.py`，状态 `/private/tmp/lore-kn-151/state.json`，
脱敏证据 `/private/tmp/lore-kn-151/evidence/*.json`。各阶段命令形如：

```sh
cd /Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-151-real
PYTHONPATH=$PWD .venv/bin/python /private/tmp/lore-kn-151/run.py <stage>
# stage: setup / rebuild1 / rebuild2 / ask-cross / ask-one / ask-insufficient 等
```

## 3. 重建实测

| 项 | gen1 | gen2（新增 pending 来源并 refresh 后） |
|---|---|---|
| 耗时 | 269.22 s | 292.17 s |
| 状态 | `succeeded` | `succeeded` |
| 文档总数/成功/失败 | 4 / 4 / 0 | 4 / 4 / 0 |
| `skipped` | `[]` | `[]` |
| 当前代文档 | 4 份 `-g1`，`doc-9045884a…`、`doc-80feab90…`、`doc-167a14d8…`、`doc-4f523dfb…` | 4 份 `-g2`，`doc-9d61adc6…`、`doc-adce7766…`、`doc-7af83a38…`、`doc-5d338e72…` |
| 旧代清理 | — | gen1 4 份已不在 LightRAG 文档列表，只剩 4 份 `-g2` |

gen2 只收 4 份已批准来源，甲库新上传的 `pending` 来源未进入构建（`documents_total: 4`，`skipped: []`，不列待审项）。
空库网络重建：0 文档，`succeeded`，耗时约 0.01 s。

## 4. 场景实测表

所有网络查询经 `NetworkQueryService.ask`（LightRAG `POST /query/data` + 回源校验 + `HttpModel.from_env()`），
同步记录原始 `/query/data` 响应、原始返回条目数、`<SEP>` 字段数、模型实际调用次数与耗时。

| # | 场景 | 问题 | 模式 | 原始 `/query/data` | ask 耗时 | 命中材料/引用 | 模型调用 | 结果 |
|---|---|---|---|---|---:|---|---|---|
| 1 | 跨库宏观 | 两座观测站的浮标阵列季度校准分别由哪个值班组执行？数据漂移各是多少？依据哪个规范？ | `mix` | 0.18 s；chunks 4 / refs 4 / entities 24 / relationships 35；14 个含 `<SEP>` 字段 | 4.44 s（模型 3.93 s） | 67 项全接受（7 项多出处）；引用 E1、E2（乙、甲各 1） | 1 | `grounded`；回答含 [E1][E2]，两库数据与原文一致 |
| 2 | 单一库可答、另一库无关 | `swell-rig-42` 的数据漂移是多少，由哪个值班组执行？ | `mix` | 6.16 s；4 / 4 / 24 / 35 | 2.71 s（模型 2.24 s） | 67 项全接受；引用仅 E1（乙库） | 1 | `grounded`；回答未出现甲库内容/引用 |
| 3a | 材料不足（已建索引） | 珊瑚移植项目 `reef-project-88` 的负责人是谁？（另测 2 个无关问题） | `mix` | 3 个问题均 4 / 4 / 24 / 35（67 项），耗时 4.39–8.72 s | 21.88 s（含模型） | 67 项全接受；引用 0 | 1 | `insufficient_evidence`；模型判材料不足、无引用 |
| 3b | 材料不足（空库网络，补充） | 同上 | `mix` | 0.19 s；4 / 4 / 23 / 34（65 项，均来自其他网络） | 0.14 s | 65 项全拒绝 `mapping-missing`；引用 0 | **0** | `insufficient_evidence`，未调用模型 |
| 4a | 未审批新来源（pending） | `pendingword-77` 的待审记录在哪里？ | `mix` | 8.45 s；4 / 4 / 23 / 34（65 项，均为 gen2） | 5.40 s（模型 4.73 s） | 65 项全接受；引用 0；pending 来源不在材料中 | 1 | `insufficient_evidence`；回答称无该记录 |
| 4b | 不在当前重建批次的来源（直插真实 LightRAG） | `rogueword-31` 的记录是什么？ | `naive`, `top_k=1` | 0.11 s；chunks 5 / refs 5 | 5.14 s（模型 4.63 s） | 2 项（rogue chunk + reference）拒绝 `mapping-missing`（`document is outside the current build`），8 项构建内材料接受；引用 0 | 1 | `insufficient_evidence`；rogue 内容未进入材料/回答 |
| 5a | LightRAG 不可达 | `swell-rig-42` 的数据漂移是多少，由哪个值班组执行？ | `mix`（端口 59999） | `materials` 抛 `LightRAGError`：`LightRAG request failed on POST /query/data: URLError`（0.02 s） | 0.02 s | 引用 0 | **0** | `failed`，`failure_reason: runtime-unavailable`，回答“知识网查询暂时不可用，没有生成回答。” |
| 5b | 个人库问答不受影响 | `tide-rig-17` 的数据漂移是多少？（`/v1/libraries/{id}/ask`） | — | QMD 由最小替身提供 1 条检索命中（未调用真实 QMD） | 1.87 s（模型 1 次） | 引用 E1（甲库、`raw/articles/2026-12-25-ops-log.md`，正文行 2–5，文件行 17 起） | 1 | `grounded`；回答与原文一致，未受 LightRAG 端口不可达影响 |

### 4.1 场景 1 回源核对

答案（合成样例短摘录）：

> 北港观测站（潮汐站甲）……由值班组甲执行……`tide-rig-17` 的数据漂移为 0.4 厘米 [E2]。
> 南礁观测站（潮汐站乙）……由值班组乙执行……`swell-rig-42` 的数据漂移为 0.9 厘米 [E1]。

回读校验（经 `library.source(source_id)` 与库内文件）：

| 引用 | 库 | 路径 | 正文行 / 文件行 | 摘要长度（字符） | SHA-256 与映射一致 | 正文行回读 | 文件行回读 |
|---|---|---|---|---|---:|---|---|---|
| E1 | 乙 `t151-tide-b` | `raw/articles/2026-12-25-ops-log.md` | 1–5 / 16–20 | 5 行 | 是 | 是 | 是 |
| E2 | 甲 `t151-tide-a` | `raw/articles/2026-12-25-ops-log.md` | 1–5 / 16–20 | 5 行 | 是 | 是 | 是 |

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

真实 LightRAG v1.5.8 对无关问题（`reef-project-88`、黑洞视界、`zzzzqqqqxxxx`）仍返回全部 4 个 chunks、24 entities、35 relationships；
另用只读探测在同一索引上试 `naive`/`local`/`global`/`hybrid`/`mix`，均为 4 chunks（`naive` 为 4 chunks + 4 references、0 实体关系）。
因此已建索引的网络里，“材料不足”问题会先命中全部可信材料并调用模型一次，由模型按提示词返回 `insufficient_evidence`、无引用（`model_calls: 1`，`counting_model_calls: 1`）。
服务的“不调用模型直接返回 `insufficient_evidence`”分支在真实环境里只在没有任何可信材料时触发：本次以空库网络 3b（65 项全被 `mapping-missing` 拒绝，`model_calls: 0`，0.14 s）验证。

### 4.4 场景 4 核对

- 4a：`pending` 来源上传后 `refresh` 仅新增 1 条 `pending` 映射，未被批准；gen2 重建 `documents_total=4`，未收录该来源。问题 `pendingword-77` 的原始响应只有 4 份 gen2 文档，无 pending 内容；回答 `insufficient_evidence`、无引用。
- 4b：直插文档耗时 107.19 s 处理完成（`doc-08bb21a3…`）；`naive, top_k=1` 查询时原始返回 5 chunks / 5 references（疑似该小语料下 top_k 未限制返回条数，见第 7 节）。rogue 的 chunk 与 reference 两项均被拒绝（`mapping-missing`，detail `document is outside the current build`），未进入 `evidence`、`references` 或回答文本；构建内 8 项被接受，所以模型仍被调用 1 次并回答材料不足。注入文档随后删除（`DELETE /documents/delete_document`，track 变空）。
- 空库网络 3b 同时验证批次外来源整体拒绝与不调模型路径；其原始响应带回了另一网络的 4 份 gen2 文档（见第 7 节多网络共享存储现象）。

### 4.5 场景 5 核对

- 不可达端口（`http://127.0.0.1:59999`，`timeout=2`）下，`NetworkQueryService.materials` 抛出 `LightRAGError`（`LightRAG request failed on POST /query/data: URLError`，0.02 s）；
  `ask` 返回 `grounding_status: "failed"`、`failure_reason: "runtime-unavailable"`、固定文案、`model_calls: 0`、引用为空。
- 同一阶段通过 `TestClient` 调个人库 `POST /v1/libraries/{甲库}/ask`：真实模型 1 次调用（计数 1），1.87 s，`grounded`；
  引用 E1 为甲库 `raw/articles/2026-12-25-ops-log.md` 正文行 2–5（文件行 17 起），内容与原文一致。个人库问答未因 LightRAG 不可达失败。
- 说明：受“不重启容器”约束，本次没有制造真实 LightRAG 进程宕机，而是用不可达端口实例验证失败分支；个人库检索用了最小 QMD 替身返回 1 条命中，模型调用与原文回读是真实的。

## 5. 耗时汇总

| 操作 | 耗时 |
|---|---:|
| gen1 重建（4 文档，真实 GLM 抽取） | 269.22 s |
| gen2 重建（4 文档，真实 GLM 抽取） | 292.17 s |
| 空库网络重建（0 文档） | ≈ 0.01 s |
| 场景 1 跨库 ask（含原始 `/query/data` 0.18 s） | 4.44 s（模型 3.93 s） |
| 场景 2 单库 ask（原始 6.16 s） | 2.71 s（模型 2.24 s） |
| 场景 3a 材料不足 ask（原始候选 3 次共 21.26 s，ask 21.88 s 含模型） | 21.88 s |
| 场景 3b 空库网络 ask（原始 0.19 s） | 0.14 s |
| 场景 4a pending ask（原始 8.45 s） | 5.40 s（模型 4.73 s） |
| 场景 4b rogue 插入 / ask / 删除 | 107.19 s / 5.14 s（模型 4.63 s）/ 1.02 s |
| 场景 5 不可达 ask / 个人库 ask | 0.02 s / 1.87 s |

## 6. 通过项与失败/跳过

- 通过：场景 1（跨库、同名文件区分、`<SEP>` 多出处处、行号/摘要/原文回读、无 `source-unverified`/`index-untrusted`）、场景 2（只引相关库）、场景 4（pending 不入构建；批次外文档被拒）、场景 5（不可达明确失败且不调模型；个人库问答可用）。
- 不完全符合预期：场景 3“材料不足不调用模型”在已建非空索引中不成立（真实 LightRAG 检索不按相关度过滤，`model_calls=1`）；不调用模型的分支仅在空库/全部材料不可信时触发（3b 已验证）。
- 产品失败项：无（两次重建均成功，无跳过项）。
- 跳过/未验：未制造真实 LightRAG 进程宕机（不可达端口替代）；个人库 `/ask` 的 QMD 检索用最小替身；未上传 Wiki 文章、未验证 Wiki 引用层与 relations 文件；未测试更大语料、真实 `top_k` 取值效果、多网络并发重建。
- 临时脚本问题（非产品缺陷）：场景 1 首次运行因临时脚本校验引用时误取不存在的 `library_name` 字段退出，修正脚本后重跑；该次不影响产品代码与结果。

## 7. 发现的问题与真实行为差异

1. **LightRAG 对无关问题也返回全部候选材料，“材料不足不调用模型”在非空网络不成立。**
   最小复现：在已建索引网络上 `ask("珊瑚移植项目 reef-project-88 的负责人是谁？")`，原始 `/query/data` 返回 4 chunks / 4 refs / 24 entities / 35 relationships，`model_calls=1`，模型返回 `insufficient_evidence`；`naive`/`local`/`global`/`hybrid`/`mix` 均为全量候选。证据：`/private/tmp/lore-kn-151/evidence/insufficient-candidates.json`、`ask-insufficient.json`。影响：服务无法把“问题无材料”判定提前到模型调用之前，每次无关提问都会产生一次模型调用。
2. **多个知识网共用同一个 LightRAG 容器时，检索会带回其它网络的文档。**
   最小复现：空库网络 `t151-empty-network` 查询时，原始 `/query/data` 返回 `t151-tide-network` 的 4 份 gen2 文档（65 项），服务全部以 `mapping-missing` 拒绝（未泄露内容，`model_calls=0`）。证据：`raw-empty-network.json`、`ask-empty-network.json`。风险：跨网络共享图谱会把其它网络的 `file_source` 拼进 `<SEP>`，导致一个网络中本可验证的实体/关系整项被拒；建议二期确认是否按网络隔离 LightRAG workspace 或明确单网络单实例约束。
3. **`naive` 模式 `top_k=1` 仍返回全部 5 个 chunks。**
   场景 4b 原始响应 `raw-rogue.json` 为 chunks 5 / references 5（4 份构建内 + 1 份 rogue），与传入 `top_k=1` 的预期条数不符；`mix` 在 4 文档网络上同样返回 4 chunks。需要时另行确认 LightRAG v1.5.8 的 `top_k` 语义，当前产品代码仅透传。
4. **`<SEP>` 与信任校验正常。** 14 个 `<SEP>` 字段、7 个多出处条目全部按段映射到正确库，无 `index-untrusted`；gen1/gen2 重建 `skipped: []`，未出现 `source-unverified`。
5. **引文与原文行号正确。** E1/E2 的正文行 1–5、文件行 16–20、SHA-256 均与库内原文一致；同名文件按库独立定位（甲/乙各 `ops-log.md`、`stock-note.md` 不混淆）。

## 8. 对 #151 验收的结论

- 真实环境主路径通过：两库同重建网后，`NetworkQueryService.ask` 能返回 `grounded` 答案，引用编号有效，引文/出处可经服务回读真实原文，行号与摘要正确，跨文档 `<SEP>` 多出处被接受；单一库问题只引相关库；未审批 pending 来源不进入构建和材料；不在当前重建批次的来源被拒绝且不当作可信材料；LightRAG 不可达时网络问答明确失败且不调模型，个人库问答不受影响。
- 需二期主控注意的实现/验收差异：`ask` 的设计与测试把“材料不足”等同于“没有可信材料因而不调模型”，但真实 LightRAG 对已建索引的非空网络总是返回候选材料，因此无关问题的 `insufficient_evidence` 实际上经过一次模型调用。若验收要求“任何材料不足都不调用模型”，需增加检索相关度阈值/前置判定；若接受“模型判材料不足且不产生引用”，则当前真实行为满足。
- 另需决定多网络共享一个 LightRAG 存储的隔离方式（当前虽由信任层拒绝外部文档，但可能误伤跨网络 `<SEP>` 条目）。
- 未改动 `lore_library/` 产品代码与测试；发现仅记录，供后续 Issue/修复决定。

## 9. 回滚与清理

- 回退：`git revert` 本文所在提交或关闭所在 PR；不影响产品代码。
- LightRAG：本次创建的 4 份 gen2 文档与 rogue 文档均已删除并核对 `status_counts.all == 0`、对应 track 为空；未启停 `lightrag-kn-query`，未触碰 9621/9622/9623 容器。
- PostgreSQL：`lore_kn_151_real` 保留供复核（`network` 2、`network_library` 3、`network_source` 5、`network_index_build` 3、`network_index_document` 8）；不复核时可 `DROP DATABASE lore_kn_151_real`，未触碰 `lore_knowledge_net`。
- 临时目录 `/private/tmp/lore-kn-151/`（脚本 `run.py`、`state.json`、`libraries/`、`runtime/`、`evidence/`）可整目录删除；没有留下常驻进程。
