# #360 首页统一入口 Mac 小规模真机试跑与验收记录

日期：2026-12-25。执行：macOS 本地独立执行会话（真机，不是替身）。只用本次全新合成的业务与资料
（合成「澄川站」天文观测与园艺温室），未用任职经历、真实个人资料、生产库、生产数据或密钥值。
分支 `kn/360-real-trial`，首次试跑基线 `origin/feature/knowledge-network`
`43bc2d43cee8298d322dd95381d779977514069a`。最终整合版本在基线之上合入了 PR #409（`d1e2ade`，
图谱标签/`<SEP>` 展示修复）与 PR #411（`a4b0648`，修复提交 `fb9cf57e`，e2e 未知网络断言与重建按钮
等待修复）。本文为新增文档，未改动产品代码、测试或契约。

## 1. 环境与实际版本

| 项 | 实际值 |
|---|---|
| 工作树 | `<worktree>`（`Stellatopia/.worktrees/lore-kn-360-real`） |
| 被测产品代码提交 | 首次试跑基线 `43bc2d43cee8298d322dd95381d779977514069a`（`origin/feature/knowledge-network`，`git merge` 无更新）；最终整合为合入 #409 `d1e2ade` 与 #411 `a4b0648`（`fb9cf57e`）后的 `feature/knowledge-network`；#360 首页产品代码本身未变，e2e 修复后复跑通过 |
| 文档提交 | 本文件所在分支 `kn/360-real-trial` 的提交（只新增本文档，产品代码仍为上述基线） |
| LoreLibrary 服务 | 真实 HTTP 进程，`.venv/bin/python tools/start_local.py`，`files` 存储，`127.0.0.1:8765`（服务进程 PID 47789，日志 `/private/tmp/lore-kn-360-real/server.log`） |
| 库根 / 运行目录 | `/private/tmp/lore-kn-360-real/libraries`、`/private/tmp/lore-kn-360-real/runtime`（真实路径，不用 `/tmp` 符号链接） |
| LightRAG 主试跑容器 | `lightrag-kn-360`（主控预先启动，全程未重启/删除/清空），`http://127.0.0.1:9626`，镜像 `ghcr.io/hkuds/lightrag:v1.5.8`，digest `ghcr.io/hkuds/lightrag@sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG `/health` | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"`，`pipeline_busy: false`（重建前） |
| LightRAG 模型配置 | 主控启动时配置：生成模型真实 GLM `glm-5.4`（OpenAI 兼容接口），向量模型 Ollama `bge-m3`（1024 维） |
| e2e 用 LightRAG 容器 | 已清空的 `lightrag-kn-query`（`http://127.0.0.1:9624`），仅用于 `e2e/test_network.py`；用前 `/health` 正常，用后删除本次文档并核对 `status_counts.all == 0` |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`（`postgres:16`），`127.0.0.1:5434`；主试跑独立库 `lore_kn_360_real`，e2e 独立库 `lore_kn_360_e2e`（均自建，未触碰 `lore_knowledge_net` 或其他会话库） |
| 网络 schema 迁移 | `LORE_LIBRARY_NETWORK_MIGRATION_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_360_real`，`python -m lore_library.network_migrate` 应用 `0001_network`、`0002_network_index` |
| 生成模型（服务侧） | `LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4`，`LORE_LIBRARY_TOKEN_COMMAND='cat ~/.config/stellatopia/secrets/glm.key'`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240` |
| LightRAG 鉴权（服务侧） | `LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat ~/.config/stellatopia/secrets/lightrag.key'`，`LORE_LIBRARY_LIGHTRAG_TIMEOUT_S=120`，`LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400`；密钥未打印、未写入本文或证据文件 |
| QMD | `LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd` |
| 浏览器 | Playwright Chromium（`chromium-1260`，headless，1280×900，`zh-CN`），真实点击与导航 |
| 运行时版本 | macOS 27.3，Python 3.15.3（`.venv`），uv 0.14.0，Playwright 1.66.1 |

服务环境变量（除密钥命令外的实际取值）：

```sh
LORE_LIBRARY_STORAGE=files
LORE_LIBRARY_HOST=127.0.0.1
LORE_LIBRARY_PORT=8765
LORE_LIBRARY_ROOT=/private/tmp/lore-kn-360-real/libraries
LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-360-real/runtime
LORE_LIBRARY_QMD_BIN=/opt/homebrew/bin/qmd
LORE_LIBRARY_NETWORK_DATABASE_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_360_real
LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9626
LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat ~/.config/stellatopia/secrets/lightrag.key'
LORE_LIBRARY_LIGHTRAG_TIMEOUT_S=120
LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400
LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4
LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4
LORE_LIBRARY_TOKEN_COMMAND='cat ~/.config/stellatopia/secrets/glm.key'
LORE_LIBRARY_MODEL_VARIANT=low
LORE_LIBRARY_MODEL_TIMEOUT_S=240
LORE_LIBRARY_API_URL=http://127.0.0.1:8765
```

## 2. 合成资料、上传与独立读回

两个个人库（`files` 存储，独立 HTTP 客户端 `urllib` 经 `/v1/libraries` 创建，`201`）：

| 库名 | 标题 | 库编号 |
|---|---|---|
| `astro-observatory` | 天文观测库 | `6fdbaa9e-6b24-4a9d-b984-61e35077cf8c` |
| `garden-greenhouse` | 园艺温室库 | `5cea3bf8-3098-42ae-aa67-326c8aa169ee` |

18 份合成资料（每库 9 份），经 `POST /v1/libraries/{id}/sources?filename=...` 上传，再用独立
`GET /v1/libraries/{id}/sources/{source_id}/content?start_line=1&end_line=N` 读回正文行并逐字比对。
首次上传 18 份均返回 `201`；纳入证据文件的第二次上传为同字节重复上传，按契约幂等返回 `200`，不新增来源。
18 份读回 `content_sha256 == Source.sha256` 且正文与上传字节逐字一致（18/18）。

| 库 | 上传文件名 | 存储路径 | 来源编号（前 16 位） | 版本 | 行数 | 上传状态 | SHA-256（前 16 位） | 读回一致 | 有效期 |
|---|---|---|---|---|---:|---|---|---|---|---|
| 天文观测库 | `telescope-spec.md` | `raw/articles/2026-12-25-telescope-spec.md` | `b7588c5f03e78c45` | 2 | 5 | 201（重传 200） | `b7588c5f03e78c45` | 是 | — |
| 天文观测库 | `calibration.md` | `raw/articles/2026-12-25-calibration.md` | `37abf7929c4fb6eb` | 3 | 5 | 201（重传 200） | `37abf7929c4fb6eb` | 是 | `2026-12-01`～`2026-12-31` |
| 天文观测库 | `star-chart.md` | `raw/articles/2026-12-25-star-chart.md` | `f0ad65cd0f7b63b3` | 4 | 4 | 201（重传 200） | `f0ad65cd0f7b63b3` | 是 | — |
| 天文观测库 | `observing-log.md` | `raw/articles/2026-12-25-observing-log.md` | `8fa3a4d2c5fb8702` | 5 | 4 | 201（重传 200） | `8fa3a4d2c5fb8702` | 是 | — |
| 天文观测库 | `equipment-inventory.md` | `raw/articles/2026-12-25-equipment-inventory.md` | `a423cc5730a497d5` | 6 | 4 | 201（重传 200） | `a423cc5730a497d5` | 是 | — |
| 天文观测库 | `aurora-project.md` | `raw/articles/2026-12-25-aurora-project.md` | `8ab8e05e046cd2ce` | 7 | 4 | 201（重传 200） | `8ab8e05e046cd2ce` | 是 | — |
| 天文观测库 | `dome-maint.md` | `raw/articles/2026-12-25-dome-maint.md` | `719e7841380d8626` | 8 | 4 | 201（重传 200） | `719e7841380d8626` | 是 | — |
| 天文观测库 | `glossary.md` | `raw/articles/2026-12-25-glossary.md` | `fe86cbd0291da94e` | 9 | 7 | 201（重传 200） | `fe86cbd0291da94e` | 是 | — |
| 天文观测库 | `weather-protocol.md` | `raw/articles/2026-12-25-weather-protocol.md` | `1a262638338b041f` | 10 | 4 | 201（重传 200） | `1a262638338b041f` | 是 | — |
| 园艺温室库 | `greenhouse-spec.md` | `raw/articles/2026-12-25-greenhouse-spec.md` | `bddbcf2222ffedb9` | 2 | 5 | 201（重传 200） | `bddbcf2222ffedb9` | 是 | — |
| 园艺温室库 | `irrigation.md` | `raw/articles/2026-12-25-irrigation.md` | `9a4b005296aec2cc` | 3 | 4 | 201（重传 200） | `9a4b005296aec2cc` | 是 | — |
| 园艺温室库 | `star-chart.md` | `raw/articles/2026-12-25-star-chart.md` | `a0425b76bdecbb4f` | 4 | 4 | 201（重传 200） | `a0425b76bdecbb4f` | 是 | — |
| 园艺温室库 | `planting-log.md` | `raw/articles/2026-12-25-planting-log.md` | `fdcd4e815c2ad09f` | 5 | 4 | 201（重传 200） | `fdcd4e815c2ad09f` | 是 | — |
| 园艺温室库 | `seed-inventory.md` | `raw/articles/2026-12-25-seed-inventory.md` | `b9eabcdce099f1ff` | 6 | 4 | 201（重传 200） | `b9eabcdce099f1ff` | 是 | — |
| 园艺温室库 | `aurora-project.md` | `raw/articles/2026-12-25-aurora-project.md` | `0f2ef4e55ab955be` | 7 | 4 | 201（重传 200） | `0f2ef4e55ab955be` | 是 | — |
| 园艺温室库 | `compost-protocol.md` | `raw/articles/2026-12-25-compost-protocol.md` | `74a664d46aff3f6c` | 8 | 4 | 201（重传 200） | `74a664d46aff3f6c` | 是 | — |
| 园艺温室库 | `glossary.md` | `raw/articles/2026-12-25-glossary.md` | `c4ae9a73875b817c` | 9 | 7 | 201（重传 200） | `c4ae9a73875b817c` | 是 | — |
| 园艺温室库 | `pest-control.md` | `raw/articles/2026-12-25-pest-control.md` | `777ee1811de26208` | 10 | 4 | 201（重传 200） | `777ee1811de26208` | 是 | — |

- 同名文件：两库各有 `star-chart.md`、`aurora-project.md`、`glossary.md`；存储路径相同、内容不同。
- 跨库共同实体：`澄川站`、`极光计划`、`北辰星图`（另有各库自己的 `银环望远镜`、`观测穹顶`
  与 `云杉温室`、`园艺组` 等）。
- 每库独有唯一词：甲库 `astroonly-360a`（银环望远镜主镜口径 1.8 米），乙库 `gardenonly-360b`
  （云杉温室育苗区面积 480 平方米）。
- 有效期：甲库 `calibration.md` 的 front matter 实际写入 `lore_valid_from: "2026-12-01"`、
  `lore_valid_until: "2026-12-31"`（`Source.valid_from/valid_until` 与读回一致）。
- 证据：`/private/tmp/lore-kn-360-real/evidence/upload-evidence.json`。

## 3. 建网、选库、逐条审批与真实重建

知识网 `synthetic-kn-360`（编号 `06cd57a7-f13e-4d70-b687-84358132114f`）通过真实浏览器
`/page/networks` 新建；在库为空时先选入两库（首次选库自动纳入现有来源，此时均为 0 篇），随后才上传
18 份资料，以便按验收要求逐条审批全部 18 份。

1. 刷新待审来源（`POST /page/networks/{id}/refresh`）：页面「待审来源（18）」。
2. 在真实页面上逐条点击「批准」18 次（每次 `POST .../approve` → 303）：结束后两库徽章均为
   「已批准 9 篇」「待审 0 篇」，待审区「没有待审来源。」；数据库 `network_source` 为 18 条
   `approved`（两库各 9 条）。
3. 点击「重建 / 更新索引」（`POST .../rebuild`，同步等待，Playwright 以 `no_wait_after` 等待页面出现
   「索引已就绪」）：页面显示「第 1 版」「文档：成功 18/18，失败 0」。
   - 数据库 `network_index_build`：`started_at 2026-12-25T08:39:24.136723Z`、
     `finished_at 2026-12-25T08:57:02.427245Z`，以 DB 起止计实际耗时 **1058.29 s（17 分 38.3 秒）**；
     浏览器墙钟 1058.99 s（与 DB 差 0.7 s 为计时边界）。
   - 状态 `succeeded`；文档总数 18、成功 18、失败 0；`skipped: []`；18 份文档均 `processed`。
   - LightRAG `POST /documents/paginated` 最终 `status_counts.all == 18`，`processed == 18`，
     `failed == 0`。
   - 证据：`evidence/db-evidence.json`、`evidence/network-02-approved.png`、
     `evidence/network-03-rebuilt.png`、`/private/tmp/lore-kn-360-real/network-setup.log`。
4. 图谱页（真实 `/page/networks/06cd57a7-.../graph`）：
   - 显示「图谱已就绪」与「文档：成功 18/18，失败 0」；
   - 首屏 `article.graph-node` **10** 个、可见关系 `li.graph-edge` **18** 条；节点出处链接 30 个、
     关系出处链接 18 个；
   - 点「显示更多节点」8 次后显示全部 **90** 个节点、**242** 条可见关系，未出现「最多显示前 200 个节点」
     （节点数 90 < 200，未触发上限，属数据规模所致的未观测项）；
   - 点第一条关系出处链接打开原库原文页：`/page/libraries/5cea3bf8-.../view?path=raw%2Farticles%2F2026-12-25-planting-log.md`，
     标题 `planting-log`，正文显示 4 行合成原文（`2026-12-04 云杉温室播种耐寒云杉 1200 株。`等）；
   - 说明：图谱页的节点/关系出处链接只带 `path`、不带行号范围，所以打开原文页不高亮行段（带行号与
     高亮的是首页回答的「出处」链接，见第 4 节）。证据：`evidence/network-04-graph.png`、
     `evidence/network-05-source-view.png`、`state.json` 的 `graph`。

## 4. 首页统一入口真机演练

演练脚本（临时文件，不在仓库）：`/private/tmp/lore-kn-360-real/scripts/home_walkthrough.py`，用
Playwright Chromium 打开 `http://127.0.0.1:8765/`（307 → `/page/libraries`），在 `#home-message`
填写问题并真实点击「提问」，等待 `/page/ask` 的回答／候选／错误区出现；同时用不带 cookie 的独立
`urllib` 读取 `GET /v1/runs/{run_id}` 核对实际检索与模型调用。完整证据：
`/private/tmp/lore-kn-360-real/evidence/home-walkthrough.json`（21 个用例，全部无异常）。

为验证重名和混搜，另通过真实页面临时创建：两个同名标题库 `重名观测库`（`dup-astro-a`、
`dup-astro-b`，空库）、一个与网络同名的库 `dup-net-360`（标题 `重名网库`，空库）、网络
`dup-net-360`（空网）、第二个网络 `synthetic-kn-360-b`（空网）。它们都不含资料，不参与主网络索引。

### 4.1 各写法与串库实测表（答案类 12 项）

“实际请求范围”列对个人库取自 `run.retrieval.libraries[*].library_id`（等价于页面内部显式传入的
`library_ids`）；“材料”为 `run.evidence` 条数（送入模型/可引用的材料草稿）；网络问题页面不产生
`run` 记录（见 4.3 补充），引用数取页面 `ul.references li.reference` 数量。所有答案均显示
「有原文依据」，问题区在右、回答区在左（见 4.2 布局核对）。

| 用例 | 输入消息 | 显示范围与状态 | 实际请求范围 | model_calls / 材料 / 引用 | 页面耗时 | 答案要点与原文核对 |
|---|---|---|---|---:|---:|---|
| `at_single_title` | `@天文观测库 银环望远镜的主镜口径是多少，设备编号是什么？` | 已选范围：个人库 天文观测库；有原文依据 | 仅甲库 `6fdbaa9e…` | 1 / 7 / 2 | 5.98 s | 1.8 米、`astroonly-360a`；两条出处均甲库（`telescope-spec.md`、`glossary.md`），点首条落到 `#L16`，高亮 16–20 行与出处文字逐行一致 |
| `at_single_name` | `@astro-observatory 银环望远镜的主镜口径是多少，设备编号是什么？` | 已选范围：个人库 天文观测库；有原文依据 | 仅甲库 `6fdbaa9e…` | 1 / 7 / 2 | 3.49 s | 同 `at_single_title`；别名（库名）解析到同一库；点首条出处 `#L16` 行段一致 |
| `at_dual` | `@天文观测库 @园艺温室库 银环望远镜主镜口径和云杉温室育苗区面积分别是多少？` | 已选范围：个人库 天文观测库、园艺温室库；有原文依据 | 甲 `6fdbaa9e…` + 乙 `5cea3bf8…`（两项） | 1 / 4 / 2 | 9.38 s | 1.8 米 [E1] 与 480 平方米 [E3]；出处分别指向甲 `telescope-spec.md`、乙 `greenhouse-spec.md`；点首条出处 `#L16` 行段一致 |
| `natural_single` | `在 天文观测库 里问 银环望远镜的主镜口径是多少？` | 已选范围：个人库 天文观测库；有原文依据 | 仅甲库 `6fdbaa9e…` | 1 / 8 / 1 | 6.70 s | 1.8 米 [E2]；出处甲库 `telescope-spec.md`；问题原文保留在 `问题：…`；点出处 `#L16` 一致 |
| `natural_dual` | `天文观测库和园艺温室库 银环望远镜主镜口径和云杉温室育苗区面积分别是多少？` | 已选范围：个人库 天文观测库、园艺温室库；有原文依据 | 甲 + 乙（两项） | 1 / 8 / 2 | 4.31 s | 1.8 米 [E1]、480 平方米 [E5]；出处分属甲/乙；点首条出处 `#L16` 一致 |
| `hash_network` | `#synthetic-kn-360 银环望远镜主镜口径和云杉温室育苗区面积分别是多少？` | 已选范围：知识网 synthetic-kn-360；有原文依据；显示「知识网索引：第 1 版」 | `NetworkQueryService.ask(network_id, …)`；页面出处来自甲 2 条 + 乙 2 条 | 页面无 run 记录（见 4.3：直接调用 1 / 188 项 LightRAG 材料 → 18 项证据 / 2 引用） | 19.34 s | 1.8 米 [E1] 与 480 平方米 [E3]，并引两库术语表 [E5][E7]；点首条出处 `#L16` 甲库原文一致 |
| `natural_network` | `在 synthetic-kn-360 里问 极光计划由哪个站发起？` | 已选范围：知识网 synthetic-kn-360；有原文依据；第 1 版 | 同上（网络范围） | 页面无 run 记录 / 2 引用 | 16.13 s | 回答「极光计划由澄川站发起」；出处为甲库 `aurora-project.md` 与甲库术语表；点首条出处 `#L16`，高亮 16–19 行一致 |
| `single_library_unique_word` | `@天文观测库 设备编号 astroonly-360a 对应的主镜口径是多少？` | 已选范围：个人库 天文观测库；有原文依据 | 仅甲库 `6fdbaa9e…` | 1 / 4 / 2 | 3.28 s | 1.8 米、`astroonly-360a`；两条出处均甲库；材料库编号仅甲库 |
| `cross_library_word_in_b` | `@园艺温室库 设备编号 astroonly-360a 对应的主镜口径是多少？` | 已选范围：个人库 园艺温室库；**库里的材料不足以回答这个问题** | 仅乙库 `5cea3bf8…` | 1 / 2 / 0 | 3.71 s | 答案仅有「库里的材料不足以回答这个问题：没有找到能核到原文行的依据。」；无引用；答案与 run 材料均不含甲库内容或 `astroonly-360a`/`1.8 米` |
| `validity` | `@天文观测库 银环望远镜的校准周期是多少天，校准记录有效期到哪天？` | 已选范围：个人库 天文观测库；有原文依据 | 仅甲库 `6fdbaa9e…` | 1 / 7 / 1 | 9.44 s | 21 天、校准日期 2026-12-02、有效期 2026-12-01 到 2026-12-31（含当天）；出处 `calibration.md`；点出处 `#L18`，高亮 18–22 行含有效期原文，逐行一致 |
| `network_unique_a` | `#synthetic-kn-360 银环望远镜的设备编号 astroonly-360a 对应的主镜口径是多少？` | 已选范围：知识网 synthetic-kn-360；有原文依据；第 1 版 | 网络范围；页面引用仅甲库 2 条 | 页面无 run 记录（4.3：直接调用 1 / 162 项 → 18 项证据 / 2 引用均甲库） | 13.62 s | 1.8 米、`astroonly-360a`；出处仅甲库 `telescope-spec.md`、甲库 `glossary.md`，无乙库内容；点出处 `#L16` 一致 |
| `network_unique_b` | `#synthetic-kn-360 云杉温室的编号 gardenonly-360b 对应的育苗区面积是多少？` | 已选范围：知识网 synthetic-kn-360；有原文依据；第 1 版 | 网络范围；页面引用仅乙库 2 条 | 页面无 run 记录 / 2 引用 | 11.64 s | 480 平方米、`gardenonly-360b`；出处仅乙库 `greenhouse-spec.md`、乙库 `glossary.md`，无甲库内容；点出处 `#L16` 一致 |

说明：本次主试跑的两个个人库只上传、未执行 Wiki 编译，个人库提问按设计走 QMD 索引的 raw 回退
（`run.evidence_layer = "raw"`、`run.fallback = true`；首次提问同时触发按需建索引，`index_missing`
首次为 true、之后为 false）；引用的原文行号仍是 raw 文件正文行号并真实高亮。Wiki 证据层路径在
`e2e/test_network.py` 第一个场景（真实编译两库与 `@` 单库/双库、自然语言、意图不清候选）在修复后的
最终复跑中已用真实编译与真实服务通过（见 5.2）。网络提问无 run 记录的补充数据见 4.3。

### 4.2 布局、出处与原始行核对

- 12 个答案类用例均通过：`.chat-question` 与 `.chat-answer` 均可见，问题框左边界 x 在 229–457 px，
  回答框左边界均为 19.19 px，问题始终在答右、回答在左（`layout.question_right_of_answer == true`）。
- 12 个答案类用例中 11 个点击了首条出处链接（`cross_library_word_in_b` 无引用可点）：
  - 跳转 URL 均为 `/page/libraries/{所选库 id}/view?path=...&start=...&end=...#L{文件行}`；
  - `div.source-line.highlight` 的高亮行号等于 `#L{file_line_start}`；高亮行文本与引用原文逐行一致
    （11/11），行文本拼接与页面 `pre.reference-text` 逐字相同；有效期用例高亮 18–22 行，其余首条出处
    通常高亮 16–20 行（`natural_network` 为 16–19 行），与 `GET /v1/libraries/{id}/sources/{source_id}/content`
    读回的行一致。
- 未出现 500/错误页；点击出处后页面无 `section.error`。

### 4.3 网络查询补充数据（直连产品服务类，非页面）

页面 `/page/ask` 的 `NetworkQueryService.ask` 响应不写 `run` 记录，页面也不显示 `model_calls`/材料数，
因此用同一真实 PG 库、同一真实 LightRAG 客户端（`LIGHTRAG_URL=9626`）与真实
`HttpModel.from_env()`（GLM `glm-5.4`、`low`）直接调用产品 `NetworkQueryService.ask` 做补充记录
（`evidence/network-direct-dual.json`、`evidence/network-direct-unique-a.json`）：

| 问题 | 状态 | 模型调用 | 耗时 | LightRAG 原始材料 | 校验后证据 | 引用 | 材料来源库计数 |
|---|---|---:|---:|---|---|---|---|
| 银环望远镜主镜口径和云杉温室育苗区面积分别是多少？ | `grounded` | 1 | 3.5 s | 188 项全部接受（0 拒绝） | 18（甲 9 + 乙 9） | E1 甲 `telescope-spec.md`、E3 乙 `greenhouse-spec.md` | 甲 89 / 乙 139（网络内） |
| 银环望远镜的设备编号 astroonly-360a 对应的主镜口径是多少？ | `grounded` | 1 | 3.1 s | 162 项全部接受（0 拒绝） | 18（甲 9 + 乙 9） | E1、E3 均甲库 | 甲 127 / 乙 68（网络内） |

网络范围是两库整体，送入模型的证据包含两库材料是预期行为；最终回答与引用只使用与问题相关的库。
`network_unique_a` 的页面引用与直接调用引用均为甲库，`network_unique_b` 页面引用均为乙库。

### 4.4 模糊、重名与非法范围实测表（9 项）

这些用例均返回候选选择页（HTTP 200，无 `section.home-answer`）或 422 错误页（无 `section.home-answer`），
**均未发起检索、未调用模型**：页面耗时 0.08–0.19 s；个人库用例 `runtime/runs/ask-*.json` 新增数为 0，
网络用例无回答内容；错误/候选页不含资料正文。

| 用例 | 输入消息 | 实际结果 | 候选/细节 | 新增 ask run | 耗时 |
|---|---|---|---|---:|---:|
| `ambiguous_title` | `重名观测库 银环望远镜的主镜口径是多少？` | 候选选择页 | 「有重名或叫法一样的范围：重名观测库；请选择要查的范围。」候选两个：`dup-astro-a`、`dup-astro-b`（均为个人库） | 0 | 0.18 s |
| `ambiguous_library_network_same_name` | `dup-net-360 银环望远镜的主镜口径是多少？` | 候选选择页 | 「有重名或叫法一样的范围：dup-net-360；请选择要查的范围。」候选两个：`重名网库`（个人库 `dup-net-360`）与知识网 `dup-net-360` | 0 | 0.18 s |
| `unknown_library` | `@不存在的库 银环望远镜的主镜口径是多少？` | 候选选择页 | 「没有找到个人库：@不存在的库；请选择要查的范围。」列出全部 5 个个人库，不默认搜全部 | 0 | 0.17 s |
| `unknown_scope_natural` | `完全不认识的范围 银环望远镜的主镜口径是多少？` | 候选选择页 | 「没有认出要查的范围，请选择要查的范围。」列出全部 5 个个人库 + 3 个知识网 | 0 | 0.18 s |
| `mixed_kinds_natural` | `天文观测库 和 synthetic-kn-360 银环望远镜的主镜口径是多少？` | 候选选择页 | 「同时提到了个人库和知识网，请选择要查的范围。」候选仅天文观测库与 synthetic-kn-360 | 0 | 0.19 s |
| `mixed_at_hash` | `@天文观测库 #synthetic-kn-360 银环望远镜的主镜口径是多少？` | 422 错误页 | `scope-mixed`：一次只查个人库或知识网中的一种，不能同时指定 | 0 | 0.08 s |
| `too_many_networks` | `#synthetic-kn-360 #synthetic-kn-360-b 银环望远镜的主镜口径是多少？` | 422 错误页 | `scope-too-many-networks`：一次只能查一个知识网 | 0 | 0.09 s |
| `too_many_networks_natural` | `synthetic-kn-360 和 synthetic-kn-360-b 银环望远镜的主镜口径是多少？` | 422 错误页 | `scope-too-many-networks`：一次只能查一个知识网 | 0 | 0.08 s |
| `too_many_libraries` | `@天文观测库 @园艺温室库 @重名网库 银环望远镜的主镜口径是多少？` | 422 错误页 | `scope-too-many-libraries`：一次最多查两个个人库 | 0 | 0.08 s |

候选按钮显示「标题 + 类型（名字）」，用户点选后才发起该单一范围提问（`e2e` 第一个场景步骤 5 已用
真实浏览器点击候选完成一次提问并通过）。错误页只显示状态码、错误种类和说明，不泄露库/网络内容。

## 5. 两条命令实跑结果

### 5.1 `tests/network/test_home.py`

在隔离 PG 5434（测试自建临时库与最小权限角色，未触碰 `lore_kn_360_real`）实跑：

```sh
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q tests/network/test_home.py
```

结果：**12 passed in 12.47s**（0 failed、0 skipped、0 errors）。该测试用本地 QMD/模型/LightRAG 替身与
真实隔离 PostgreSQL 覆盖首页范围解析、审批、串库拒绝、布局与路由，与本次真机走查互补。

### 5.2 `e2e/test_network.py`（真实隔离服务）

真实隔离服务实例：空库根 `/private/tmp/lore-kn-360-real/e2e/libraries`、空运行目录
`/private/tmp/lore-kn-360-real/e2e/runtime`、独立库 `lore_kn_360_e2e`、LightRAG 指向已清空的
`http://127.0.0.1:9624`，端口 8765（`server-e2e.log`）。

首次按工单命令原样执行因 `pyproject.toml` 默认 `pytest-xdist` 并发被 e2e 门禁拒绝
（`真实页面测试只允许串行执行，请传 -n 0`，0.93s，未执行任何写操作）。按 `e2e/README.md` 加
`-n 0` 后实跑：

```sh
LORE_E2E_LIVE=1 LORE_E2E_BASE_URL=http://127.0.0.1:8765 \
  uv run pytest -q -n 0 e2e/test_network.py
```

结果：**0 passed, 2 failed in 127.52s**（无 skip）。两项失败如下，均未改产品代码或测试：

1. `test_home_dialog_selects_libraries_by_at_or_name_and_asks_the_user_when_unclear`：
   步骤 1–5（建两库、上传并编译、`@` 单库点出处、`@` 两库、自然语言选库、意图不清让用户选择）
   全部通过；步骤 6 失败。失败现象：测试发 `#net-one #net-two <问题>` 后期望
   `section.error` 的 `scope-too-many-networks`，但当时隔离库里并不存在 `net-one`/`net-two` 两个网络，
   产品按设计对**未找到的名字**返回候选选择页（HTTP 200，`没有找到知识网：#net-one、#net-two；请选择要查的范围。`），
   不报 422，测试等待 `section.error` 30 秒超时。最小复现（只读，无模型调用）：
   `POST /page/ask` 表单 `message=#net-one #net-two 银环望远镜的主镜口径是多少？` 返回 200 且含
   `scope-chooser`、无 `error`；证据：
   `/private/tmp/lore-kn-360-real/evidence/e2e-issue-unknown-networks-chooser.json`。
   对照 `tests/network/test_home.py` 同名用例，单测先创建了 `net-one` 与 `net-two` 两个真实网络再断言
   422；e2e 场景缺少创建这两个网络的步骤，属**测试前置条件缺失**，不是产品行为回归。
2. `test_home_dialog_asks_one_knowledge_network_on_a_configured_service`：
   页面建库、上传编译、建网、选库、「已批准 1 篇」、点「重建 / 更新索引」均执行到；失败在
   `e2e/test_network.py:341` 的 `rebuild.click()`：Playwright `click` 默认超时 30 秒，而该真实重建
   （3 份文档）超过 30 秒，点击在等待导航完成时超时（`Locator.click: Timeout 30000ms exceeded ...
   waiting for scheduled navigations to finish`）。证据：该次重建在数据库 `network_index_build`
   记录 `started_at 08:34:11.804800Z`、`status: running`（pytest 结束后仍在服务进程内继续），
   9624 最终出现 2 份文档且 10 秒级仍在处理；同文件步骤 `_upload_and_compile` 对编译按钮显式传了
   `no_wait_after=True`，而重建按钮这一处没有传，属**e2e 测试等待方式问题**（应以
   `no_wait_after=True` 后等待「索引已就绪」或把 click 超时调到 `compile_timeout_s`），不是产品页面缺陷。
   本次已停止 e2e 服务，并用真实 LightRAG `DELETE /documents/delete_document` 清理 9624 上本次产生的
   文档，核对 `status_counts.all == 0`（`evidence/e2e-9624-*.json`）。

**修复后最终复跑（PR #411 合入后）**：上述两处 e2e 测试问题已由 PR #411（修复提交 `fb9cf57e`，合入
提交 `a4b0648`）修复：未知网络名断言改为 200 候选页「没有找到知识网」；第二场景真实创建第二个网络后
断言两个真实网络 422 `scope-too-many-networks`；未知名字候选页无答案；`rebuild.click(no_wait_after=True)`。
在独立隔离服务（端口 8792、独立库 `lore_kn_e2e_fix`、真实 LightRAG 9624、GLM `glm-5.4`）上按同一串行
命令复跑：

```sh
LORE_E2E_LIVE=1 LORE_E2E_BASE_URL=http://127.0.0.1:8792 \
  uv run pytest -q -n 0 e2e/test_network.py
```

结果：**2 passed in 338.93s（0:05:38）**。复跑结束后独立服务已停止，9624 文档已删至
`status_counts.all == 0`；日志 `/private/tmp/lore-kn-e2e-fix/pytest-live.log`。

## 6. 外部调用方与外部接入观察

- 本次上传与读回：独立 Python `urllib` 进程（无浏览器 cookie/session），调用服务公开 HTTP 接口
  `/v1/libraries`、`/v1/libraries/{id}/sources[...]`、`/sources/{id}/content`；证据在
  `evidence/upload-evidence.json`。
- 真实网页操作：Playwright Chromium（真实点击、表单提交、页面导航、出处链接跳转）。
- 真实流程中核对用的独立只读客户端：`urllib` 读取 `/v1/runs/{run_id}` 与 `/v1/libraries`（不带 cookie）。
- 两条测试命令：`test_home.py` 使用 `fastapi.testclient` + 本地 QMD/模型/LightRAG 替身 + 隔离 PG；
  `e2e/test_network.py` 使用 Playwright 浏览器与无 cookie 的 `httpx` 校验客户端，并真实调用服务的
  编译、建网、重建和首页提问。
- 网络查询补充采集：临时脚本直接调用产品 `NetworkQueryService.ask`（真实 PG、真实 LightRAG 客户端、
  真实 `HttpModel.from_env()`），不经 HTTP。
- LightRAG 管理调用：临时脚本用 `urllib` 读取/删除 9624 与 9626 的 `/documents/paginated`、
  `/documents/delete_document`（key 只放请求头）。
- 外部模型/向量服务：服务侧 `HttpModel` 调 GLM（`open.bigmodel.cn`）；LightRAG 容器内部按主控配置调
  GLM 与 Ollama `bge-m3`。未观察到其他接入本服务的客户端、集成或外部调用方，服务只绑定回环地址。

## 7. 失败、跳过与未验项

- 主试跑失败：无。18 份上传与读回全部一致；18 条映射逐条批准；真实重建 18/18 成功
  （1058.29 s）；图谱与 21 个首页浏览器用例全部到达预期状态，无 500、无异常页。
- `tests/network/test_home.py`：12 passed，0 failed，0 skipped。
- `e2e/test_network.py`：首次原命令因 xdist 并发被门禁拒绝（0.93 s，未执行写操作）；加 `-n 0`
  后在原基线 `43bc2d4` 上 **0 passed, 2 failed, 0 skipped**（127.52 s），两个失败均为 e2e 测试自身的
  前置条件/等待问题（已由 PR #411 修复并合入 `a4b0648`）。在修复后的最终整合版本上，用独立隔离服务
  （8792、独立库 `lore_kn_e2e_fix`）复跑 **2 passed in 338.93s（0:05:38）**，无失败、无跳过；详见 5.2。
- 已补验：网络查询的 `model_calls`、材料数、拒绝数、耗时用直接真实调用 `NetworkQueryService.ask`
  记录（4.3）；图谱节点包含跨库共同实体与两库唯一词（`evidence/graph-nodes.json`）。
- 未验或未覆盖：
  - 主试跑的个人库未编译 Wiki，个人库提问走 raw 回退；Wiki 证据层在 `e2e/test_network.py` 修复后的
    最终复跑中已真实编译并通过，但未在主试跑 18 份资料上重复验证 Wiki 层回答。
  - 有效期只验证了当前在窗口内（2026-12-25 在 2026-12-01～2026-12-31 内）；过期/被取代/已移除
    来源在首页对话中的表现未单独构造（#151 记录已覆盖网络侧）。
  - 图谱页超过 200 节点/200 相邻节点的上限提示未触发（本次真实图谱 90 节点/242 条关系；数据规模所致）。
  - 未构造归档个人库来验证首页候选排除；未在移动端窄屏验证布局（仅 1280×900）。
  - 网络问答页面不写 run 记录、不展示 `model_calls` 与材料数（低优先级可追溯性观察，与 8.3 一致）；
    相关数字通过直接调用 `NetworkQueryService.ask` 补充记录。
  - 未改动 `lore_library/` 产品代码或测试；发现的问题只记录，不自行修复。
- 资源收尾：9624 文档已全部删除并核对 `status_counts.all == 0`；e2e 临时库 `lore_kn_360_e2e` 保留供
  复核；修复后复跑的独立库 `lore_kn_e2e_fix` 同样保留，独立服务 8792 已停止。

## 8. 发现的问题

1. **（已修复：PR #411，`fb9cf57e`，合入 `a4b0648`）e2e 测试缺少“两个已有知识网”的前置条件，却断言 `scope-too-many-networks`。**
   位置：`e2e/test_network.py` 第一个场景步骤 6（第 276–278 行）。测试在未创建 `net-one`、`net-two`
   两个网络的隔离库上发送 `#net-one #net-two <问题>`；产品按设计对未找到的名字返回候选选择页
   （HTTP 200：「没有找到知识网：#net-one、#net-two；请选择要查的范围。」），不返回 422
   `scope-too-many-networks`，测试等待 `section.error` 30 s 超时。最小复现：
   `POST /page/ask` 表单 `message=#net-one #net-two 银环望远镜的主镜口径是多少？` → 200 且含
   `scope-chooser`、无 `error`（`evidence/e2e-issue-unknown-networks-chooser.json`）。对照单测
   `tests/network/test_home.py::test_home_refuses_mixed_or_multiple_network_scopes_and_offers_choices`
   先创建了这两个网络再断言 422。影响：该 e2e 场景在空库服务上必然失败；PR #411 已把未知网络名断言改
   为 200 候选页「没有找到知识网」，并在场景中真实创建两个网络后断言 422 `scope-too-many-networks`，
   修复后实跑通过。非产品缺陷。
2. **（已修复：PR #411，`fb9cf57e`，合入 `a4b0648`）e2e 点击同步重建按钮未禁用等待导航，30 s 默认超时短于真实重建耗时。**
   位置：`e2e/test_network.py` 第 340–341 行 `with page.expect_navigation(timeout=...): rebuild.click()`。
   Playwright `click` 默认 30 s 总超时，真实重建 3 份文档超过 30 s 时点击在“等待已调度的导航完成”处
   超时；同文件 `_upload_and_compile` 对编译按钮使用 `click(no_wait_after=True)` 并单独等待 URL，这里遗漏。
   证据：失败时数据库 `network_index_build` 已开始（`08:34:11.804800Z`，`status=running`，3 份文档），
   失败后服务线程继续处理，9624 出现 2 份 processed 文档（`evidence/e2e-db-evidence.json`、
   `evidence/e2e-9624-before-cleanup.json`）。影响：真实重建耗时超过 30 s 时该 e2e 场景必然失败；
   PR #411 已改为 `rebuild.click(no_wait_after=True)` 后等待「索引已就绪」，修复后真实重建实跑通过。
   非产品缺陷。
3. **（低优先级可追溯性观察）页面上网络提问不写处理记录，也不展示 `model_calls`/材料数。**
   `/page/ask` 走 `NetworkQueryService.ask` 后只渲染回答、出处、索引版本；`/v1/runs/{run_id}` 只对
   个人库提问存在。验收/审计网络问答需要直接调用服务类或另加日志。功能不受影响，非 #360 阻塞项。
4. **（低优先级展示观察）图谱页的节点/关系出处链接只带 `path` 不带行号范围。**
   点开原文页正常显示原文件，但不高亮行段；首页回答的出处链接带 `start/end` 和 `#L…` 并高亮。
   属 #359 既有设计，不影响 #360；如需要一致体验可后续补充行范围。
5. **（命令说明）`e2e/test_network.py` 需串行执行。**
   工单给出的命令未带 `-n 0`，而 `pyproject.toml` 默认启用 xdist，e2e 门禁会直接拒绝并提示
   「真实页面测试只允许串行执行，请传 -n 0」。这是有意的保护，不是产品缺陷；本文按提示加 `-n 0` 实跑，
   PR #411 修复后在独立隔离服务复跑 2 passed。

## 9. 对 #360 验收的结论

- **#360 首页统一搜索与对话入口的真机行为：通过。** 在真实 LoreLibrary 服务（files 存储、端口 8765）、
  真实隔离 PostgreSQL（`lore_kn_360_real`）、真实 LightRAG v1.5.8（9626，GLM 抽取 + Ollama bge-m3）、
  真实 GLM `glm-5.4` 与真实 Chromium 上完成：
  - 18 份合成资料两库上传、独立 HTTP 读回一致；建网、选两库、刷新发现 18 条待审并逐条批准、真实重建
    18/18 成功（1058.29 s）；真实图谱页可见（90 节点、242 条关系，节点/关系出处打开原库原文）；
  - 首页 `@` 单库（标题/库名）、`@` 双库、自然语言单库/双库、`#` 知识网、自然语言知识网全部解析到
    正确范围并显示；问题在右、回答在左；实际请求范围与 `run.retrieval.libraries`/引用库编号一致；
  - 串库检查通过：甲库唯一词只在甲库被回答与引用，向乙库提问只返回材料不足、无甲库内容；双库问题
    分别引用两库正确原文；知识网单库唯一词问题引用只落在对应库；
  - 模糊/重名/未知/混搜/多网络/多库全部按设计返回候选或 422，不默认搜全部、不发起检索/模型调用、
    不泄露资料内容；点击出处跳转原库并高亮正确原文行段（11/11 逐行一致）。
- **两条命令实跑**：`tests/network/test_home.py` 12 passed；`e2e/test_network.py` 原样命令因 xdist
  门禁被拒，按 `e2e/README.md` 加 `-n 0` 后在原基线 `43bc2d4` 上 0 passed / 2 failed（均为 e2e 测试自身
  的前置条件/点击等待问题），PR #411（`fb9cf57e`，合入 `a4b0648`）修复后在独立隔离服务 8792 复跑
  **2 passed in 338.93s（0:05:38）**，无失败、无跳过。
- 结论：基于最终整合版本（产品代码 `43bc2d4` + 合入 #409 `d1e2ade`、#411 `a4b0648` 后测试复跑），
  #360 的产品功能与真实运行验收点满足要求；首次记录的问题 1、2 已由 PR #411 修复并在真实隔离服务
  复跑通过，剩余 3、4 为低优先级观察，均不阻断 #360 产品验收。本结论只覆盖 #360 首页统一入口与
  小规模真机试跑，不合并、不关闭 Issue。

## 10. 清理与复现

- 结束时已停止本次启动的 8765 LoreLibrary 服务（PID 47789，TERM 后端口不再响应）；保留隔离
  PostgreSQL 库 `lore_kn_360_real`（18 条批准映射、1 次成功构建、18 份索引文档）与 LightRAG 9626 上
  的 18 份合成文档供复核（`status_counts.all == 18`、`processed == 18`）；未重启/删除 9621–9626 容器。
- e2e 使用的 9624 文档已全部删除并核对 `status_counts.all == 0`、`processed == 0`；本次 e2e 临时库
  `lore_kn_360_e2e` 与临时目录 `/private/tmp/lore-kn-360-real/e2e/` 保留供复核（未用于主试跑）；修复后
  复跑使用的独立库 `lore_kn_e2e_fix` 保留，独立服务 8792 已停止，9624 文档同样已删至
  `status_counts.all == 0`。
- 临时脚本、状态与脱敏证据在 `/private/tmp/lore-kn-360-real/`：`scripts/`（`make_data.py`、
  `upload.py`、`network_setup.py`、`home_walkthrough.py`、`network_direct.py`、`collect_evidence.py`、
  `lightrag_tools.py`）、`samples/`、`evidence/`、`state.json`、`server.log`、`server-e2e.log`；
  截图与证据较大（如 `network-04-graph.png` 6.6 MB）只在临时目录，不提交仓库；密钥仅在运行进程/
  请求头中读取，未打印、未写入任何文件。
- 复现：按第 1 节环境启动 8765 服务（空库根与空 `lore_kn_360_real`），依次运行 `upload.py … create`
  → `network_setup.py … create-select` → `upload.py … upload` → `network_setup.py … approve-rebuild`
  → `network_setup.py … graph` → `home_walkthrough.py`。e2e 需先启动空库根 + 空 `lore_kn_360_e2e`、
  LightRAG 指向 9624 的独立 8765 服务，并用 `-n 0` 运行。
