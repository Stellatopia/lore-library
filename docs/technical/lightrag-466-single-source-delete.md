# #466 删除单份原文后的隔离实测记录（六层核对）

日期：2026-12-26。执行：macOS 本地独立验证会话（真实隔离 LightRAG v1.5.8、真实隔离 PostgreSQL、真实 GLM，不是离线替身）。
只使用本次全新构造的合成资料（潮汐浮标阵列），未使用真实个人资料、任职经历材料、生产库或密钥值。
本文只新增验证记录文档，未修改产品代码、测试、删除规则或编译策略。

## 1. 结论摘要

- **查询链路（底层候选→材料→模型输入→引用）通过**：通过既有个人库删除入口删除合成来源 A 后，不做全量重建，
  主知识网与其关联知识网均不再把 A 的独有内容展示为有效材料；面向用户的回答、引用与 Wiki 文件均已清理，
  另一来源 B 仍可检索并回源（同样本也在“有答案”问题中验证）；无关库不受影响。
- **图谱层失败（发现缺陷，已保留最小反例）**：不重建时，真实 LightRAG 图谱与网络页面
  `GET /page/networks/{id}/graph` 仍展示已删来源 A 的独有内容与只能由 A 证明的显式关系，
  并把出处指向已不存在的来源 A（`source_id = 2292f0bc…`）以及旧的 Wiki/关系文档。
  详见第 7 节。按工单要求记录为失败，不改产品，另报 PMO。
- **无自动清理、无自动全量重建**：删除确认后观察 110.2 秒（12 次采样），构建记录、索引文档、来源映射与
  LightRAG 文档集合均无变化；清理只发生在个人库文件（Wiki 正文、front matter、`lore/relations.jsonl`）。

## 2. 环境与基线

| 项 | 实际值 |
|---|---|
| 工作树 | `/Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-466` |
| 分支 | `kn/466-single-source-delete-verification` |
| 基线 / 当前头 | 本次真实实测在 `8e76813b5e11319894bc2895504e8141513c3f2d` 上执行；PR 前先后同步 `origin/feature/knowledge-network-source-selection` 至 `47b005cd6d282d20d72cbc36aaba7a33f1ebfbb0`、`2e94a46f3242a4d75135207bb490b0671436fbf5` 与 `79d2ec9916f0791dd64a35f2a393771501b75e39`（#455/#471/#457：默认上传库、共享来源待审登记、待审失败隔离与迁移 0004 等，未改 `files_versions` 删除、`network/query.py` 或 `graph.py`），同步后复跑必跑测试 `22 passed`（`pytest-synced.log`、`pytest-synced-2e94a46.log`、`pytest-synced-79d2ec9.log`），真实实测未在最新目标头上重跑（见第 8 节未验项） |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`；本次新建独立库 `lore_kn_466`，`python -m lore_library.network_migrate` 输出 `Applied 2 network migration(s)`，退出码 0（`0001_network`、`0002_network_index`；迁移输出为终端观察，未单独保存命令日志） |
| LightRAG 容器 | 本次新建专用 `lightrag-kn-466`，`127.0.0.1:9629`，镜像 `ghcr.io/hkuds/lightrag:v1.5.8`；`/health` 实测 `core_version: 1.5.8`、`api_version: 0355`、`auth_mode: "disabled"`、`pipeline_busy: false`（终端当场观察，未单独保存响应文件）。未重启/修改/停止其他会话容器（9621–9628） |
| LightRAG 数据卷 | 本次独立目录 `/private/tmp/lore-kn-466/lightrag/{rag_storage,inputs}`；未复用其他会话数据卷 |
| 生成模型 | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240`；密钥仅经 `LORE_LIBRARY_TOKEN_COMMAND` 读取，未打印或落盘 |
| LightRAG 鉴权 | 驱动脚本直接读取本机 `~/.config/stellatopia/secrets/lightrag.key` 放入 `/documents/paginated` 请求头；应用侧经 `LORE_LIBRARY_LIGHTRAG_KEY_COMMAND` 读取并只放入请求头；两侧密钥值均未打印、未落盘，也未写入本文/证据/日志 |
| QMD | `LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd`，用于个人库 `/ask` 核对 |
| 合成库根/运行目录 | `/private/tmp/lore-v21/466/{libraries,runtime}`（测试结束清理临时数据，证据保留） |
| 证据目录 | `/private/tmp/lore-v21/466/evidence/`；驱动脚本 `/private/tmp/lore-v21/466/experiment.py`，状态 `/private/tmp/lore-v21/466/state.json` |
| 清理结果 | 实证结束后删除本次容器 `lightrag-kn-466`、数据目录 `/private/tmp/lore-kn-466`、独立库 `lore_kn_466`、临时库根/运行目录；保留 `/private/tmp/lore-v21/466/` 的脱敏证据、调用计数与脚本 |

### 2.1 必跑测试

```sh
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_query.py tests/network/test_pages.py
```

实际输出：基线 `8e76813` 上 `22 passed, 1 warning in 52.53s`（`pytest-initial.log`）；同步 `47b005c` 后复跑
`22 passed, 1 warning in 53.93s`（`pytest-synced.log`）；同步 `2e94a46` 后复跑 `22 passed, 1 warning in 48.72s`
（`pytest-synced-2e94a46.log`）；同步 `79d2ec9` 后复跑 `22 passed, 1 warning in 50.45s`
（`pytest-synced-79d2ec9.log`）。四次退出码均为 0，0 failed / 0 skipped。
`uv run ruff check .` 通过（退出码 0，`ruff-check.log`、`ruff-check-79d2ec9.log`）。未改任何既有断言或产品代码。

## 3. 合成资料与构造方式

个人库甲 `kn466-tide-main`（`1df3d1fd-ac74-41e7-8a59-89b0f3953f96`）与无关库 `kn466-unrelated`
（`81fba7e7-64e2-490a-bb9d-39b78adf824a`）；合成文件均为 3–4 行短文本，各有唯一标记并共用概念 `潮汐浮标阵列`：

| 库 | 文件（上传 filename → 库内路径） | 唯一标记与要点 | 删除角色 |
|---|---|---|---|
| 甲 | `north-buoy-notes.md` → `raw/articles/2026-12-26-north-buoy-notes.md`（`source_id 2292f0bc27cfc5c8e112b8f40f353be3f747c3393f6d40e943d4fe8b4f739a80`） | `alpha466x`、`运维组甲`、`每月更换滤芯`、`filter-north-466`、`北翼观测段`；并写共用事实“潮汐浮标阵列校准周期 45 天” | **被删除** |
| 甲 | `south-buoy-notes.md` → `raw/articles/2026-12-26-south-buoy-notes.md`（`source_id eb4cb32263571953d49303280140acd6c3b052b53e6d979d57a87462f8465132`） | `beta466y`、`运维组乙`、`每季度校准`、`batch-south-466`、`南翼`；同写“45 天”共用事实 | 保留 |
| 乙（无关） | `unrelated-notes.md` → `raw/articles/2026-12-26-unrelated-notes.md` | `gamma466z`、`stock-gamma-466` | 未选入知识网 |

- Wiki：`wiki/concepts/kn466-tide-array.md`，由脚本经 `library.apply` 写入（`lore_library.citations.verify_article`
  核对通过，非手写非法格式；未调用真实 GLM 编译，见第 8 节未验项）。正文含：
  1. 共用概念段（标记 `[^k1][^k2]`，同时引用 A/B）；
  2. A 独有段“北侧浮标 alpha466x 属于潮汐浮标阵列的北翼观测段，由运维组甲每月更换滤芯。[^k1]”；
  3. B 独有段“南侧浮标 beta466y 由运维组乙每季度校准一次。[^k2]”。
- 显式关系（`lore_relations` 与重建的 `lore/relations.jsonl`，删除前 4 行）：
  - `concept-relation` 1：`北侧浮标 alpha466x part-of 潮汐浮标阵列`，`evidence: k1`（**只能由被删原文 A 证明**）；
  - `concept-relation` 2：`潮汐浮标阵列 has-calibration-cycle 45 天`，`evidence: k1,k2`（A/B 共同证明）；
  - 另有 2 行 `article-cites-source` 分别指向 A、B。
- 知识网：
  - 主网 `kn466-main`（`3f9989d9-4d8d-4a67-9d74-7e834b346501`）：选入库甲；
  - 关联网 `kn466-linked`（`568b472c-eb69-4848-a0a5-1c6e2a276b26`）：同样选入库甲（只验证关联网络共享同一库时的行为）；
  - 两网共用专用 LightRAG 9629 实例（同一存储）；因此查询候选会带回另一网络的文档，由查询层按
    `mapping-missing` 拒绝（与 #151 观察一致，非本次新增）。

真实重建（删除前，仅用于建立基线索引，不作为删除后的清理手段）：

| 构建 | 开始用途 | 文档数/成功/失败 | `skipped` | 耗时 | LightRAG 处理后文档数 |
|---|---|---|---:|---|---:|
| 关联网 gen1 | 建网后、Wiki 写入前（2 份 raw） | 2 / 2 / 0 | `[]` | 120.83 s | 2 |
| 主网 gen1 | Wiki 与关系写入后（2 raw + Wiki + relations） | 4 / 4 / 0 | `[]` | 283.08 s | 累计 6 |

## 4. 删除操作与确认

通过既有个人库删除入口：`POST /v1/libraries/{library_id}/sources/{source_id}/remove`，请求体 `{}`
（隔离环境 `TestClient`，同源请求）。只删来源 A，不解除知识网整库关联。

- 返回 HTTP 200，耗时 0.34 s；`revision: 5`；`affected_articles: ["wiki/concepts/kn466-tide-array.md"]`；
  `deleted_articles: []`；`changed_sources: []`；`warnings: []`。
- 删除后 `library.source(source A)` 抛 `source-not-found`；`source A` 的 raw 文件不可读。
- 删除后 Wiki 文件实际内容：A 的两段正文、`[^k1]` 脚注、A 的 `sources` 路径与 A-only 关系均已移除；
  `lore_relations` 只剩 `潮汐浮标阵列 has-calibration-cycle 45 天（evidence: k2）`；
  `lore_needs_recompile: "true"`；`lore/relations.jsonl` 从 4 行变为 2 行（仅 B 的 `article-cites-source`
  与共用 `concept-relation`），不含 A 标记。
- 注意：知识网 `network_source` 映射与索引文档未变（仍是 approved / processed）；删除个人库原件与解除本网关联确实是两种操作。

## 5. 六层核对结果（删除前 → 删除确认后）

以主网 `kn466-main` 为例；关联网 `kn466-linked` 结果同列于第 6 节。

| 层 | 删除前（基线） | 删除确认后（不重建） | 判定 |
|---|---|---|---|
| 1 底层候选（LightRAG `/query/data`） | `mix` 返回 6 chunks / 6 refs / 36 entities / 60 relationships，39 个含 `<SEP>` 字段；6 个 `file_path` 来源名含主网 4 份 + 关联网 2 份；候选里 `alpha466x 27`、`运维组甲 18`、`filter-north-466 18` | 原始 `/query/data` 仍返回**完全相同**的 6/6/36/60（39 个 `<SEP>` 字段），仍含已删 A/旧 Wiki/旧 relations 文档；`alpha466x 27`、`运维组甲 18`、`filter-north-466 18` | 底层候选未清理（LightRAG 旧文档仍在，属预期待清理源；下游必须拒绝） |
| 2 面向用户的材料（`materials()` 接受项与页面） | 接受 50 项（含 A/B/Wiki 有效证据）；拒绝 58（30 `mapping-missing` 关联网 + 28 `unverifiable-document` 关系文档） | 接受 **14** 项：全部来自 B 原始文档，接受文本中 `alpha466x`/`运维组甲`/`每月更换滤芯`/`filter-north-466`/`北翼观测段` 均为 **0**；证据文本仅含 B 与共用词。拒绝 94 项：`removed` 14（A raw 及混合项，detail `source ...: source-not-found`）、`content-mismatch` 25（旧 Wiki 项，detail `article differs from the indexed build`）、`unverifiable-document` 25（relations 文档等）、`mapping-missing` 30（关联网文档）。含 A+B 或 A+relations 的 `<SEP>` 混合条目**整项拒绝**，未取其中 B 段展示。页面 `/page/ask` 两问正文均无 A 独有内容（`deleted_unique` 页仅问题文字含 `alpha466x` 1 次，`运维组甲` 等 0 次） | 通过（被拒候选文本仍随服务响应 `items[].text` 返回，但带 `status: rejected`/原因，页面不渲染；见第 8 节） |
| 3 回答模型输入（真实 GLM 请求 prompt） | 证据块含 A、B、Wiki；`deleted_unique` 的 E1 为 A `raw/.../north-buoy-notes.md#L4` | 4 个问题（主网/关联网共 8 次）送入模型的证据块**只含 B 原始文档**（E1 为 `south-buoy-notes.md#L1-L4`），模型输入（去掉“问题：”行后）`alpha466x`/`运维组甲`/`每月更换滤芯`/`filter-north-466`/`北翼观测段` 均为 **0**；除问题行外无 A 独有标记（问题行含用户提问 `alpha466x`）。证据文件 `prompt-post-main-*.txt`、`prompt-post-linked-*.txt` | 通过 |
| 4 引用 | 4 问均 grounded，引用 A 或 A+B | 删除类 2 问均 `insufficient_evidence`、0 引用；除该次模型调用外无失败、无 `failure_reason`；共用概念与 B 独有 2 问 `grounded`，引用**仅 B** `raw/articles/2026-12-26-south-buoy-notes.md`（`source_id eb4cb322…`，正文行 1–4），SHA-256 回读与正文行回读均一致；无任何 A 引用或 A `source_id` | 通过 |
| 5 Wiki 与显式关系 | 文件含 A/B 两段与 2 条关系；索引中 Wiki 4 项与 relations 项 processed | 文件已清理为只剩 B 与共用关系（见第 4 节）；旧 Wiki 索引项全部 `content-mismatch` 拒绝，relations 索引项仍按 `unverifiable-document` 拒绝（`relation summary has no original source lines`）；只能由 A 证明的 `alpha466x part-of 潮汐浮标阵列` 已不在 Wiki front matter、`relations.jsonl`、查询证据、prompt 或引用中 | 通过（查询面）；图谱面见下 |
| 6 图谱（`assemble_graph` 与 `/page/networks/{id}/graph`） | 主网 25 节点/62 边（含 `alpha466x 21`、`运维组甲 3`、`filter-north-466 21`、`北翼观测段 13`）；页面含 `alpha466x 18`、`运维组甲 3` 等 | **仍为 25 节点/62 边，且删除后标记计数与删除前完全相同**（`alpha466x 21`、`运维组甲 3`、`filter-north-466 21`、`北翼观测段 13`；页面 `alpha466x 18` 等），来源仍含已删 A 的 `raw/articles/2026-12-26-north-buoy-notes.md` 与 `source_id 2292f0bc…`，以及旧 Wiki/relations 文档；显式边仍在（如 `North Buoy Alpha466x -> Tide Buoy Array`「explicitly stated as a part of」；`北侧浮标alpha466x -> 潮汐浮标阵列`「one of the two buoys」） | **失败（缺陷）** |

## 6. 查询结果、成功率、耗时与调用计数

所有数字为真实 LightRAG 9629 与真实 GLM 调用实测（合成数据，无密钥）。`raw` 为原始 `/query/data`；
`mat` 为 `NetworkQueryService.materials`；`ask` 为含模型回答的完整 `ask`。每问模型调用均为 1 次且无重试/错误。

### 6.1 主网 `kn466-main`

| 问题（标记） | 删除前 | 删除后 | 删除后耗时 raw / mat / ask | 删除后模型调用 |
|---|---|---|---:|---:|
| `deleted_unique` 北侧浮标 `alpha466x` 的滤芯更换周期和负责运维组？ | grounded；引用 A#L4 | **insufficient_evidence**，0 引用 | 0.27 / 0.60 / 2.27 s | 1 |
| `deleted_relation` 北侧浮标 `alpha466x` 是否属于潮汐浮标阵列？ | grounded；引用 A#L1-4 | **insufficient_evidence**，0 引用 | 0.20 / 0.53 / 3.61 s | 1 |
| `shared_concept` 潮汐浮标阵列的校准周期是多少天？ | grounded；引用 A+B | **grounded**；仅引用 B#L1-4（回读 SHA/正文行一致） | 0.20 / 0.59 / 2.34 s | 1 |
| `surviving_unique` 南侧浮标 `beta466y` 的校准频率和负责运维组？ | grounded；引用 B | **grounded**；仅引用 B#L1-4（回读一致） | 0.17 / 0.52 / 3.23 s | 1 |

- 删除后主网：4/4 HTTP/服务成功（无 `failure_reason`），2/4 得到 grounded 答案且回源通过，2/4 安全返回
  `insufficient_evidence`；被删内容在答案、引用与模型输入中 0 次。删除前 4/4 grounded。
- 删除后主网总计：raw 0.84 s、materials 2.24 s、ask 11.45 s；模型调用 4 次（均 1 次/问）。

### 6.2 关联网 `kn466-linked`（同一库、删除前仅建 2 份 raw）

| 问题 | 删除前 | 删除后 | 删除后耗时 raw / mat / ask | 删除后模型调用 |
|---|---|---|---:|---:|
| `deleted_unique` | grounded；引用 A#L1-4 | **insufficient_evidence**，0 引用 | 0.15 / 0.57 / 3.47 s | 1 |
| `deleted_relation` | grounded；引用 A#L1-4 | **insufficient_evidence**，0 引用 | 0.16 / 0.63 / 4.06 s | 1 |
| `shared_concept` | grounded；引用 A+B | **grounded**；仅引用 B#L1-4（回读一致） | 0.17 / 0.60 / 2.63 s | 1 |
| `surviving_unique` | grounded；引用 B | **grounded**；仅引用 B#L1-4（回读一致） | 0.17 / 0.56 / 3.53 s | 1 |

删除后关联网 materials 接受 10 项（均为 B raw；`mapping-missing` 80、`removed` 18、`mapping-missing` 另含主网
Wiki/relations 文档导致候选拒绝）。查询面同样不展示 A 独有内容；**图谱面同样失败**（见 7.2）。

### 6.3 个人库与无关库（删除后，真实 QMD + 真实 GLM）

| 对象 | 接口 | 结果 | 耗时 | 模型调用 |
|---|---|---|---:|---:|
| 库甲（B 问题） | `POST /v1/libraries/1df3d1fd…/ask` | HTTP 200，grounded，引用 B `south-buoy-notes.md#L4`，无 A 标记 | 4.41 s | 1 |
| 库甲（A 问题） | 同上 | HTTP 200，`insufficient_evidence`，0 引用，证据块无 A 独有标记 | 5.31 s | 1 |
| 无关库乙 | `POST /v1/libraries/81fba7e7…/ask` | HTTP 200，grounded，引用 `unrelated-notes.md#L1-3`（`gamma466z`/`stock-gamma-466`） | 3.48 s | 1 |

主网与关联网的全部删除后查询 JSON 中 `gamma466z`/`stock-gamma-466` 出现 0 次，无关库未混入知识网结果。

### 6.4 调用计数与页面问答

- 模型调用：基线阶段 11 次（8 网络 ask + 3 个人库 ask），删除后阶段 13 次（8 网络 ask + 3 个人库 ask +
  2 页面 `/page/ask`），**合计 24 次，0 错误/重试**，每次均为 1 次。
- 页面 `/page/ask`（作用域 `network:kn466-main`）：`deleted_unique` HTTP 200、4.17 s、1 次模型调用，
  返回“材料不足以回答”，HTML 无 `运维组甲`/`filter-north-466`/`北翼观测段`（仅问题含 `alpha466x` 1 次）；
  `surviving_unique` HTTP 200、2.64 s、1 次模型调用，答案含 `beta466y`/`batch-south-466` 并引用
  `south-buoy-notes.md` 第 1–4 行，无 A 标记。
- 删除后总耗时（主网+关联网，不含个人库/页面）：raw 1.49 s、materials 4.60 s、ask 25.14 s。

## 7. 图谱层失败与最小反例

### 7.1 主网反例（最小事实）

1. 删除前已成功构建主网 gen1（2 raw + Wiki + relations 共 4 份 processed；LightRAG 累计 6 份）。
2. 通过 `POST /v1/libraries/1df3d1fd…/sources/2292f0bc…/remove` 删除 A，返回 200，个人库 Wiki/关系
   已按规定清理（第 4 节）。
3. 不重建，调用 `GET /page/networks/3f9989d9…/graph?nodes=200&neighbors=200`（HTTP 200）与
   `lore_library.network.graph.assemble_graph(NetworkIndexService.status(...), list_mappings(...), lightrag.graph_data())`：
   - 图谱仍有 25 节点 / 62 边，与删除前完全相同（计数见第 5 节第 6 行）。
   - 7 个节点、14 条边含已删原文 A 的独有内容；例如节点 `North Buoy Alpha466x` 描述含
     “replaced monthly by Operations Team A”，出处为
     `{'kind': 'raw', 'path': 'raw/articles/2026-12-26-north-buoy-notes.md', 'source_id': '2292f0bc27cfc5c8e112b8f40f353be3f747c3393f6d40e943d4fe8b4f739a80'}`；
     节点 `filter-north-466`、`运维组甲`/`Operations Team A`、`北翼观测段` 等同样保留。
   - 只能由 A 证明的显式关系仍出现在图谱：`North Buoy Alpha466x -> Tide Buoy Array`
     （描述 “explicitly stated as a part of the Tide Buoy Array in the wiki article…”；
     出处 `relations:lore/relations.jsonl`）与 `北侧浮标alpha466x -> 潮汐浮标阵列`
     （“one of the two buoys…”；出处 `wiki:wiki/concepts/kn466-tide-array.md`），尽管这两个文档在个人库中
     已分别删去该关系/该段，且查询层的旧 Wiki 项已被 `content-mismatch` 拒绝。
   - 页面 HTML 同样含已删标记：`alpha466x 18`、`运维组甲 3`、`filter-north-466 18`、`北翼观测段 7`。
4. 等待 110.2 秒（12 次采样）后图谱不变；期间无构建、无清理。

### 7.2 关联网反例

关联网 `kn466-linked`（删除前仅 2 份 raw 的 gen1）删除后图谱仍为 4 节点/4 边，节点 `Alpha466x` 描述含
“replaced monthly by 运维组甲”，出处指向已删 A 的 `raw/articles/2026-12-26-north-buoy-notes.md` 与
`source_id 2292f0bc…`；页面 HTML 仍含 `运维组甲` 1 次。

### 7.3 现象与静态原因记录（未改代码）

- `NetworkQueryService` 在查询时逐文档回读个人库并核对来源状态、版本、SHA-256、正文/引用，因此能拒绝 A 与旧 Wiki；
  图谱链路 `graph.assemble_graph` 只依据当前构建的 `network_index_document`（仍为 processed、未 deleted）与
  `network_source` 的 approved 映射判断可用性（`_approved_source` 只检查映射行；对 Wiki/relations 等非 raw 文档直接放行），
  不回读个人库当前来源/文章内容；LightRAG `/graphs` 仍返回旧构建抽取的节点与边，于是删除后未重建期间图谱继续展示已删内容。
- 该缺陷与现有 #436/#437 记录的“索引暂停/重建清理”不同：本次索引仍为 `succeeded` 就绪态，查询可继续回答，
  但图谱页展示了已删来源的派生内容。
- **最小修复范围与 #463 边界（后续修复单）**：最小修复为 `lore_library/network/graph.py` 的组装/读取路径复用查询层对个人库的实时回读校验
  （raw 查当前来源存在、状态、版本/SHA-256、正文可读；wiki/relations 查当前内容/SHA、脚注与关系行可核），
  任一出处段失效则整节点/整边连同其混合描述一并丢弃，页面只渲染通过项。#466 的修复不实现 #463 的整库成员过滤，
  也不改重建门禁；**不采用“标记索引暂停/整网失效”的备选**（与 #463 非目标冲突且会阻断 B），两者可共用读取期校验机制。
  旧 LightRAG 文档仍由用户主动重建清理（推测重建会清理，属推测标注，本次未验证）。本卡未修改产品。

## 8. 失败、未验与观察

- **失败/缺陷**：第 7 节图谱层在删除后未重建期间暴露已删来源内容及仅能由它证明的关系（主网与关联网均复现，页面可见）。
- **未验/范围**：
  - 按工单不以全量重建替代验证，因此**未测**“删除后执行一次重建”是否会清理图谱与旧索引（推测会，但本次不验证，也不作为通过依据）。
  - Wiki 由脚本写入合法脚注与关系（经 `verify_article` 校验），未走真实 GLM `/wiki/generate` 编译；未验证编译模型对删除后的重编译提示。
  - 删除只测了 `remove` 入口；未测 `expire`/`replaced_by`/归档/整库解除关联（#151 已覆盖 expire/移除的旧索引查询拒绝，本次不重复）。
  - 未测 PDF/HTML 来源及 sidefile 清理、多文件同名、并发删除、删除与重建并发、多个来源映射到同一路径等边界。
  - 未在真实浏览器点击页面；页面层只通过 `TestClient` 抓取 `/page/ask` 与 `/page/networks/{id}/graph` 的 HTTP 响应。
  - 图谱 `GET /graphs` 当前小语料未达深度/节点截断；大语料分页上限未测。
  - 真实实测在基线 `8e76813` 上完成；PR 前目标分支先后前进到 `47b005c`、`2e94a46` 与 `79d2ec9`（上传默认库、共享来源待审、待审失败隔离、创建默认上传库与迁移 0004 等，未改删除/查询/图谱模块），已同步并复跑必跑测试与 ruff，未在最新目标头上重跑真实隔离实验。
- **观察（非本卡失败项，供参考）**：
  - `NetworkQueryService` 返回的 `items` 字段会携带被拒绝候选的原始 `text`（含已删文件独有内容及 `<SEP>` 混合描述），
    同时明确标记 `status: rejected`、原因与 detail；当前页面不渲染 `items`，但若有调用方直接展示该字段需按状态过滤。
  - 关系摘要文档 `lore/relations.jsonl` 在删除后个人库已重建为 2 行，但旧构建中的 relations 索引文档仍在 LightRAG；
    查询侧始终以 `unverifiable-document` 拒绝（与 #437 一致），图谱侧仍可能引用其旧边（见 7.1）。
  - 两网共用同一 LightRAG 容器导致查询候选混入另一网络文档，均由 `mapping-missing` 拒绝；此为 #151 已记录共享存储现象。

## 9. 索引状态与清理窗口

| 时点 | 主网构建 | 关联网构建 | `network_source`（主网） | 索引文档（主网） | LightRAG 文档 |
|---|---|---|---|---:|---:|
| 删除前 | gen1 `succeeded`（4 文档） | gen1 `succeeded`（2 文档） | A、B 均 `approved` | 4 条 processed，无 deleted | 6 processed（两网合计） |
| 删除确认后立即 | 同上，无新构建 | 同上，无新构建 | 不变（A 仍 approved） | 不变（4 条 processed） | 6 processed，无 deleted |
| 观察 110.2 秒后 | 同上（1 次构建） | 同上（1 次构建） | 不变 | 不变 | 6 processed，无变化 |

- `cleanup-watch.json`：12 次采样，首尾数据库+LightRAG 状态摘要相同，`any_change: false`；删除未触发任何自动清理或全量重建。
- 删除请求本身 200 / 0.34 s；重建仅在删除前执行（见第 3 节），删除后没有重建调用。

## 10. 证据路径与复现

主要证据（脱敏，均位于 `/private/tmp/lore-v21/466/evidence/`）：

- 测试与构建：`pytest-initial.log`、`setup.log`、`build-linked-gen1.json`、`build-main-gen1.json`、
  `setup-wiki.json`、`setup-selections.json`、`setup-lightrag-documents.json`
- 删除与清理窗口：`delete-before.json`、`delete-immediate.json`、`cleanup-watch.json`、`delete.log`
- 查询与六层：`query-baseline.json`、`query-post.json`、`baseline.log`、`post.log`；
  每问原始候选 `raw-{baseline,post}-{main,linked}-*.json`、完整材料 `materials-full-*.json`、
  模型输入 `prompt-{baseline,post}-{main,linked}-*.txt`、页面问答 `page-ask-post-*.html`
- 图谱：`graph-raw-*.json`、`graph-assembled-*.json`、`graph-page-*.html`
- 状态：`/private/tmp/lore-v21/466/state.json`、驱动脚本 `/private/tmp/lore-v21/466/experiment.py`

复现命令（隔离环境变量，密钥只经命令读取）：

```sh
cd /Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-466
# 1) 必跑测试
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_query.py tests/network/test_pages.py
# 2) 独立库迁移（本次 lore_kn_466）
LORE_LIBRARY_NETWORK_MIGRATION_URL='postgresql://postgres@127.0.0.1:5434/lore_kn_466' \
  uv run python -m lore_library.network_migrate
# 3) 专用 LightRAG 容器（本次 lightrag-kn-466，9629，独立数据卷；最终已清理）
# 4) 按阶段执行 experiment.py：setup → baseline → delete → post
#    （环境变量：LORE_LIBRARY_STORAGE=files、LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd、
#     LORE_LIBRARY_NETWORK_DATABASE_URL=.../lore_kn_466、LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9629、
#     LORE_LIBRARY_LIGHTRAG_KEY_COMMAND、LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4、
#     LORE_LIBRARY_LLM_BASE_URL、LORE_LIBRARY_TOKEN_COMMAND、LORE_LIBRARY_MODEL_VARIANT=low、
#     LORE_LIBRARY_MODEL_TIMEOUT_S=240）
```

## 11. 回退与清理

- 回退：本文仅新增一个文档，回退可 `git revert` 本次提交（或关闭所在 PR），不影响产品代码与既有测试。
- 清理：本次创建的 `lightrag-kn-466` 容器及其 `/private/tmp/lore-kn-466` 数据、隔离数据库 `lore_kn_466`、
  临时库根/运行目录均已清理；未触碰其他会话容器（9621–9628）、`lore_knowledge_net` 或其他数据库。
  脱敏证据与调用计数保留在 `/private/tmp/lore-v21/466/`。
