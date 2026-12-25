# #359 知识网管理页真实浏览器走查与真实 LightRAG 图谱验证

日期：2026-12-25。执行：macOS 本地独立执行会话（真机，不是替身）。只用全新合成的业务与文档，
未用真实个人资料、生产库、生产数据或密钥值。分支 `kn/359-real-pages`，基线
`origin/feature/knowledge-network` `334d2d8b670f10e830def32ae4f20379a6a36495`。本文为新增文档，
未改动产品代码、测试或契约。

## 1. 环境与实际版本

| 项 | 实际值 |
|---|---|
| 工作树 | `/Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-359-real` |
| 被测产品代码提交 | `334d2d8b670f10e830def32ae4f20379a6a36495`（`origin/feature/knowledge-network`，`kn/359-real-pages` 的基线） |
| 文档提交 | 本文件所在分支 `kn/359-real-pages` 的提交（首版 `9c1219448376ba41492f89a1033858d3b1cfcd52`，本次审阅修订后为分支最新提交）；只改文档，产品代码仍为上述基线 |
| LoreLibrary 服务 | 真实 HTTP 进程，`python tools/start_local.py`，`files` 存储，`127.0.0.1:8791`（PID 记录在 `/private/tmp/lore-kn-359-real/server.pid`） |
| 库根 / 运行目录 | `/private/tmp/lore-kn-359-real/libraries`、`/private/tmp/lore-kn-359-real/runtime`（真实路径，不用 `/tmp` 符号链接） |
| LightRAG 容器 | `lightrag-kn-pages`（主控预先启动，全程未重启/删除），`127.0.0.1:9625`，镜像 `ghcr.io/hkuds/lightrag:v1.5.8` |
| LightRAG `/health` | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"` |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`（`postgres:16`），`127.0.0.1:5434`；自建独立库 `lore_kn_359_real`（未触碰 `lore_knowledge_net` 及其他会话的库） |
| 网络 schema 迁移 | `LORE_LIBRARY_NETWORK_MIGRATION_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_359_real`，`python -m lore_library.network_migrate` 应用 `0001_network`、`0002_network_index` |
| 浏览器 | Playwright Chromium（`chromium-1260`，headless，1280×900，`zh-CN`），由 `.venv` 内 Playwright 启动；非 HTML 源码解析，真实点击与导航 |
| 鉴权 | 环境 `LORE_LIBRARY_LIGHTRAG_KEY_COMMAND="cat /Users/kover/.config/stellatopia/secrets/lightrag.key"`；手工 `GET /graphs` 读取同一文件放入 `X-API-Key` 头。密钥未打印、未写入本文或证据文件 |

服务环境变量（除密钥命令外的实际取值）：

```sh
LORE_LIBRARY_STORAGE=files
LORE_LIBRARY_HOST=127.0.0.1
LORE_LIBRARY_PORT=8791
LORE_LIBRARY_ROOT=/private/tmp/lore-kn-359-real/libraries
LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-359-real/runtime
LORE_LIBRARY_NETWORK_DATABASE_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_359_real
LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9625
LORE_LIBRARY_LIGHTRAG_KEY_COMMAND='cat /Users/kover/.config/stellatopia/secrets/lightrag.key'
LORE_LIBRARY_LIGHTRAG_TIMEOUT_S=120
LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=1500
```

源码确认：页面网络服务由 `lore_library/page/routes.py` 的 `network_runtime()` 从
`LORE_LIBRARY_NETWORK_DATABASE_URL` 和 `LightRAGClient.from_env()`（`LORE_LIBRARY_LIGHTRAG_URL`、
`LORE_LIBRARY_LIGHTRAG_KEY_COMMAND`、`LORE_LIBRARY_LIGHTRAG_TIMEOUT_S`、
`LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S`）创建；`files` 存储不需要 `LORE_LIBRARY_DATABASE_URL`。

## 2. 合成资料与个人库

真实文件上传接口 `POST /v1/libraries` 与 `POST /v1/libraries/{id}/sources`（带
`Sec-Fetch-Site: same-origin`，缺该头 POST 返回 422）建两个个人库：

| 库名 | 标题 | 编号 |
|---|---|---|
| `personal-alpha` | 个人库甲 | `7411edc4-43c4-4924-a88b-6ec21fd8a294` |
| `personal-beta` | 个人库乙 | `caa8fd3c-cef7-4774-a4f4-ff153a7308a7` |

每个库先上传 2 份，走查选库后再上传第 3 份以触发待审/审批流程：

| 库 | 文件名 | 路径 | 来源编号（前 16 位） |
|---|---|---|---|
| 甲 | `blue-whale-plan.md` | `raw/articles/2026-12-25-blue-whale-plan.md` | `8990885f07534aaa` |
| 甲 | `port-operations.md` | `raw/articles/2026-12-25-port-operations.md` | `518c1d5c7b3483f9` |
| 甲 | `glossary.md` | `raw/articles/2026-12-25-glossary.md` | `5f500ba8c0cfaef2` |
| 乙 | `blue-whale-supply.md` | `raw/articles/2026-12-25-blue-whale-supply.md` | `186efd6326387877` |
| 乙 | `harbor-sensors.md` | `raw/articles/2026-12-25-harbor-sensors.md` | `92d10dff5a749f39` |
| 乙 | `glossary.md` | `raw/articles/2026-12-25-glossary.md` | `205578ac5914bfde` |

资料内容为合成港口能源项目：共同实体有「蓝鲸计划」「雾港市」「银杉能源」「赤陶实验室」
「青禾物流」「北岸港」「海鸥码头」「灰塔仓库」，另有库内唯一词 `alphaonly-731`、`betaonly-842`，
用于验证跨文档实体（`<SEP>` 多来源）与来源归属。

## 3. 真实浏览器走查

脚本（临时文件，不在仓库）：`/private/tmp/lore-kn-359-real/scripts/walkthrough.py`、
`cap_walkthrough.py`、`failure_walkthrough.py`；截图与脱敏 JSON 证据在
`/private/tmp/lore-kn-359-real/evidence/`。以下均为实际点击路径与结果。

### 3.1 知识网管理页主流程

1. 打开 `GET /page/networks`（截图 `01-networks-empty.png`）：页面标题「知识网」，有到
   `/page/libraries` 的导航链接。
2. 填名字 `synthetic-kn-359`，点「新建知识网」：`POST /page/networks` → 303 →
   `/page/networks/dfb778e3-424b-4a5c-86e9-0861afd55e2b`（网络编号），页面显示网络名。
3. 在「个人库」下拉框依次选择个人库甲、个人库乙，各点一次「加入知识网」：
   `POST /page/networks/{id}/libraries` → 303；首次选库自动纳入已有来源，页面显示
   「个人库甲 已批准 2 篇 待审 0 篇」「个人库乙 已批准 2 篇 待审 0 篇」，
   「没有可以加入的个人库。」（截图 `03-network-libraries-selected.png`）。
4. 重建前访问 `/page/networks/{id}/graph`：显示「还没有重建过索引，图谱里还没有内容。」
   （无数据状态，截图 `04-graph-not-built.png`）。
5. 通过上传接口给两库各加 `glossary.md`（201），回管理页点「刷新待审来源」：
   `POST .../refresh` → 303；待审区显示「待审来源（2）」，两条 `glossary`、路径
   `raw/articles/2026-12-25-glossary.md`、所属库与「来源版本 4」（截图 `05-network-pending.png`）。
6. 逐条点「批准」（两次 `POST .../approve` → 303）：显示「没有待审来源。」，两库均为
   「已批准 3 篇 待审 0 篇」（截图 `06-network-approved.png`）。
7. 点「重建 / 更新索引」（`POST .../rebuild`，同步等待完成），同时用第二个浏览器页轮询图谱页：
   重建开始约 2.1 s 时观测到「索引正在重建，完成后再查看图谱。」（运行中状态，截图
   `07-graph-running.png`）。
8. 重建结束返回管理页：显示「索引已就绪」「第 1 版」「文档：成功 6/6，失败 0」
   「上次完成：2026-12-25T07:43:48.687077Z」（截图 `08-network-after-rebuild.png`）。
   数据库 `network_index_build` 记录：`started_at 07:37:18.163481+00`、
   `finished_at 07:43:48.687077+00`，以 DB 起止时间计实际耗时 **390.52 s**（6 分 30.5 秒）；
   浏览器观测区间为步骤时间戳 15:37:20→15:43:48（388 s），以 DB 390.52 s 为准。6 份文档全部 `processed`。
   （临时脚本记录的 `elapsed_s=2.14` 是脚本等待时机问题：`wait_for_load_state` 在旧文档上提前
   返回；不是产品缺陷。）
9. 点「查看图谱」进入 `/page/networks/{id}/graph`（截图 `09-graph-initial.png`）：
   - 显示「图谱已就绪」；初始 `article.graph-node` 数量为 **10**，可见关系 `li.graph-edge` 15 条；
   - 点「显示更多节点」3 次（每次 +10 节点，链接为 `?nodes=20/30/35` 形态），最终显示全部
     **35** 个节点（截图 `10-graph-all-nodes.png`），无 422、无截断提示（LightRAG
     `is_truncated: false`，35 < 200，故自然数据未出现「最多显示前 200 个节点」）；
   - 点首屏某节点的「展开更多相邻节点」链接（`...?nodes=35&node=...&neighbors=14`）正常渲染
     相邻节点/展开/收起链接（截图 `11-graph-node-expanded.png`）；
   - 页面共有 136 个关系出处链接、61 个节点出处链接，均指向
     `/page/libraries/{library_id}/view?path=...`；点第一条关系出处链接打开原文页
     （标题 `blue-whale-plan`，正文含「蓝鲸计划」等合成内容，截图 `12-relation-source-page.png`）；
   - 直接请求边界：`?nodes=200` 返回 200，`?nodes=201` 返回 422（输入校验），走查中页面生成的
     链接从未超过 200（`ui_links_exceed_200: false`）。
10. 回管理页在「检索」框填 `蓝鲸计划`，点「去首页检索」：跳转
    `/page/libraries?network=dfb778e3-...&query=%E8%93%9D%E9%B2%B8%E8%AE%A1%E5%88%92`，首页显示
    「已为检索预选知识网：synthetic-kn-359（搜索从首页发起，使用这个知识网）」与
    「待检索词：蓝鲸计划」（截图 `13-home-preselected.png`）。

### 3.2 超过 200 个节点时的上限与 422

为验证超过 200 个节点时的页面行为，向个人库甲追加一份合成实体目录
`raw/articles/2026-12-25-beichen-catalog.md`（308 行、28,429 字节：300 个「站点-NNN」、300 个
「线路-NNN」与中心实体「北辰总站」，每条记录带连接关系），用真实浏览器新建第二个知识网
`synthetic-kn-359-cap`（编号 `d964dead-aee7-410b-8041-652c351a2c43`），选择个人库甲（首次选库
自动纳入全部 4 篇），点「重建 / 更新索引」。脚本 `cap_walkthrough.py`，截图 `17`–`20`。

- 真实重建耗时：脚本墙钟 **922.91 s**；DB 起止 `07:46:30.372+00`→`08:01:52.830+00` 为
  **922.46 s**（两者差 0.45 s 为页面导航与脚本计时边界）。文档成功 4/4、失败 0，无错误
  （截图 `17-cap-network-after-rebuild.png`）。
- 重建后 LightRAG 共享工作区 `GET /graphs` 返回 607 节点 / 854 边（`is_truncated: false`）；
  按该网络当前构建 4 份文档过滤后，图谱页实际有 **583 节点 / 814 条唯一边**
  （`evidence/cap_graph_stats.json`）。初始显示 10 个节点（`18-cap-graph-initial.png`）。
- 连续点击「显示更多节点」**19 次**（每次 +10，链接参数 `nodes=20...200`）：第 19 次后显示
  **200** 个节点，页面显示「**最多显示前 200 个节点。**」，不再提供更多链接（截图
  `19-cap-graph-200-nodes.png`）；全程没有出现 422。
- 边界直接请求：`?nodes=200` 返回 200，`?nodes=201` 返回 422，`?nodes=abc` 返回 422
  （输入校验，不是页面链接会生成的请求）。
- 相邻节点上限：实测最大邻接节点数为 78（中心实体卡片显示 10 条关系与展开链接，展开后 38 条，
  未超过 200），因此「最多显示前 200 个相邻节点」在真实数据下没有触发；这是数据规模所致的
  未观测项，不是失败。说明：`20-cap-hub-card.png` 与 `19-cap-graph-200-nodes.png` 是同一页面
  （`?nodes=200`），hub 展开后的 38 条只在 `cap_walkthrough.json` 的 `hub_final` 记录中，没有另存截图。
- 共享工作区观察：LightRAG 的 `/graphs` 是整体工作区数据，页面按当前构建文档和已批准映射过滤。
  加入目录文档并重建上限网络后，主网络仍为 35 个节点，但边数从 58 变为 60：其中 2 条边
  （`海鸥码头 -> 蓝鲸计划`、`赤陶实验室 -> 青禾物流`）的原始 `file_path` 指向上限网络新代的
  文档 `stellatopia-item-fd0e59c2ed9bee83908e3045-g1`，因当前构建无出处而走了 `graph.py` 的端点
  出处回退，仍以主网络节点出处显示。证据：
  `/private/tmp/lore-kn-359-real/evidence/shared_workspace_edges.json`（复现命令：
  `.venv/bin/python /private/tmp/lore-kn-359-real/scripts/shared_workspace_edges.py`），
  其中 `synthetic-kn-359` 为 35 节点 / 60 条唯一边 / 2 条端点回退边，`synthetic-kn-359-cap` 为
  583 节点 / 814 条唯一边 / 4 条端点回退边。内容与主网络来源文本一致，但出处不是该边原始归属，
  属于轻微来源归属偏差。

### 3.3 失败状态（真实不可达 LightRAG）

为不重启/不删除主控启动的 LightRAG 容器，停止本次 8791 服务后，用相同库根、运行目录和隔离库
重启同一真实 LoreLibrary 服务（`server-offline.pid`），只把 `LORE_LIBRARY_LIGHTRAG_URL` 改为
没有进程监听的 `http://127.0.0.1:9699`（`TIMEOUT_S=10`、`POLL_TIMEOUT_S=60`），再跑真实浏览器
`failure_walkthrough.py`（截图 `14`–`16`）：

1. 打开主网络图谱页：显示「索引可能已就绪，但读取图谱失败：LightRAG request failed on
   GET /graphs?label=%2A&max_depth=3&max_nodes=1000: URLError」，与「上次重建失败」不同类
   （截图 `14-graph-read-failure.png`）。
2. 新建网络 `synthetic-kn-359-offline`（编号 `b14c5123-362b-4be6-87aa-01ec6452fc5e`），
   选择个人库甲（自动纳入 4 篇），点「重建 / 更新索引」：0.19 s 内返回，管理页显示「上次重建
   失败」「第 1 版」「文档：成功 0/4，失败 4」「失败原因：insert_failed: LightRAG request failed
   on POST /documents/text: URLError」（截图 `15-network-rebuild-failure.png`）。
3. 打开该失败网络图谱页：显示「上次重建失败：insert_failed: LightRAG request failed on
   POST /documents/text: URLError」，没有误显示为读取图谱失败（截图 `16-graph-build-failure.png`）。

至此真实观察到四种页面状态：无数据（未重建）、运行中（重建中轮询）、读取图谱失败、重建失败；
此外主流程为成功就绪。之后已停止该离线服务。

### 3.4 审阅补充实测：待审来源不进真实图谱、新客户端读回一致、路由测试

为补齐 #359「新客户端读回一致，待审内容不在图中」的验收点，重新启动在线服务（9625）后执行：

1. **已归档/已有图谱后新增待审来源**（脚本 `review_supplement.py`）：在主网络 `synthetic-kn-359`
   已「索引已就绪」后，向个人库乙上传新合成来源 `pending-check.md`（唯一标记 `pendingonly-359x`，
   实体「待审专用码头」），在管理页点「刷新待审来源」：出现「待审来源（2）」——个人库甲
   `beichen-catalog.md`（此前只在上限网络批准，主网络仍是待审）与个人库乙 `pending-check.md`；
   两库徽章均为「已批准 3 篇 待审 1 篇」（截图 `21-network-pending-after-ready.png`）。
2. **待审内容不在真实图谱**：刷新后打开主网络图谱页，仍显示「图谱已就绪」，默认首屏 10 个节点；
   页面 HTML 与文本都不含 `pendingonly-359x`、`待审专用码头`，也不含主网络中待审的目录内容
   `北辰总站`/`Beichen`/`站点-001`（截图 `22-graph-after-pending.png`）。直接调用真实 LightRAG
   `/graphs` 得到 607 节点 / 854 边：`pendingonly-359x` 与「待审专用码头」完全不存在（未送进
   LightRAG）；`北辰总站` 存在，但因为只在其他网络批准，主网络页面把它过滤掉了。
3. **全新 HTTP 客户端读回一致**（脚本 `new_client_readback.py`，独立 Python 进程 + `urllib`，
   无浏览器 cookie/session）：`GET /page/networks` 找到同名网络后，`GET /page/networks/{id}`
   返回 200，含网络名 `synthetic-kn-359`、个人库甲/乙、2 个「已批准 3 篇」、2 个「待审 1 篇」、
   「待审来源（2）」、`pending-check.md`、`beichen-catalog.md`、「索引已就绪」、「文档：成功 6/6，
   失败 0」；`GET /page/networks/{id}/graph?nodes=35` 返回 200，含「图谱已就绪」、35 个
   `graph-node`、115 行 `graph-edge`，且不含待审内容。结果存
   `evidence/new_client_readback.json`，与浏览器页面/数据库一致。
4. **路由测试**：在隔离 PG（5434，测试自建临时库与最小权限角色，未触碰 `lore_kn_359_real`）运行
   `LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' uv run pytest -q tests/network/test_pages.py`：
   **4 passed in 14.47s**（该测试用本地 Fake LightRAG 替身覆盖路由、上限、状态与输入拒绝，
   与本次真机走查互补；产品代码未改）。

## 4. 真实 `GET /graphs` 响应字段对照

调用 `GET http://127.0.0.1:9625/graphs?label=*&max_depth=3&max_nodes=1000`（带 `X-API-Key` 头，
脚本 `/private/tmp/lore-kn-359-real/scripts/graph_compare.py`，脱敏结果
`evidence/graph_compare.json`）。实测主网络 35 节点 / 58 边：

| 项 | LightRAG v1.5.8 实际 | `lore_library/network/graph.py` 假设/解析 | 对照结果 |
|---|---|---|---|
| 顶层字段 | `nodes`、`edges`、`is_truncated`（布尔） | `payload["nodes"]`、`payload["edges"]`、`payload.get("truncated")`（由 `LightRAGClient.graph_data` 从 `is_truncated` 映射） | 一致 |
| 节点字段 | `id`、`labels`、`properties` | 只读这三个字段 | 一致 |
| 节点 `labels` | `["<实体名>"]`，如 `["蓝鲸计划"]`（即与 `id` 同值，不是实体类型） | 优先用 `labels`，否则用 `properties.entity_type` | 解析可用，但页面把 `labels` 显示为与标题同名的标签（`properties.entity_type` 如 `event` 被忽略），见问题 1 |
| 节点 `properties` | `entity_id`、`entity_type`、`description`、`file_path`、`source_id`、`created_at`、`truncate`；**没有** `entity_name`/`name` | 名字取 `properties.entity_name` 或 `properties.name`，否则回退 `id` | 实际回退到 `id`（`id` 就是实体名），显示正确 |
| 边字段 | `id`、`type`、`source`、`target`、`properties` | 只读 `source`/`target`/`properties`；忽略 `id`/`type`（全部为 `DIRECTED`） | 一致 |
| 边 `properties` | `weight`（浮点，如 2.0）、`description`、`keywords`、`source_id`、`file_path`、`created_at`、`truncate` | 读 `description`、`keywords`、`weight`，出处读 `file_path`/`source_id` | 一致 |
| `<SEP>` 多来源 | 节点 8/35、边 8/58 的 `file_path` 与 `source_id` 是由 `<SEP>` 连接的单字符串（不是列表）；`description` 也由 `<SEP>` 连接多段 | `_pieces` 按 `<SEP>` 拆分 `file_path`/`source_id`（`source_id` 另按空白拆），按当前构建文档与前缀去 `-chunk-NNN` 映射 | 一致：`assemble_graph` 用当前构建 6 份文档 + 已批准映射得到 35 节点 / 58 边，0 丢弃，8 个多来源节点、8 条多来源边 |
| `description` / `keywords` 内 `<SEP>` | 多文档合并的描述以字面 `<SEP>` 连接 | 未拆分，原样转义显示 | 页面出现字面 `<SEP>`，见问题 2 |
| 边端点 | 全部 `source`/`target` 都在节点 `id` 集合内 | 端点不在节点集合的边被丢弃 | 一致（0 丢弃） |
| 节点 `truncate` 字段 | 空字符串 `""` | 未使用 | 无影响 |

`assemble_graph` 输出（脚本用当前构建文档与 `network_source` 已批准映射直接调用产品函数）：
35 节点 / 58 条唯一边，示例名包括 `alphaonly-731`、`Blue Whale Project`、`Fog Harbor City`、
`银杉能源`、`蓝鲸计划`；节点出处映射回 `raw/articles/2026-12-25-*.md`，与浏览器页面节点/关系数一致。

说明：上表快照取自追加目录文档前（LightRAG 工作区 35 节点 / 58 边）；之后上限网络也在同一
LightRAG 工作区写入文档，`GET /graphs` 整体变为 607 节点 / 854 边，`assemble_graph` 按各网络当前
构建文档过滤后，主网络仍为 35 节点 / 60 边（见 3.2 的共享工作区观察），上限网络为 583 节点 /
814 边（`evidence/cap_graph_stats.json`），说明当前构建与已批准映射过滤在真实响应上有效。

## 5. 发现的问题

1. **节点标签重复显示实体名，未显示实体类型。** LightRAG v1.5.8 `GET /graphs` 的节点
   `labels` 是 `[实体名]`，`properties.entity_type` 是类型（如 `event`、`organization`）。
   `graph.py` 优先取 `labels`，页面标签徽章与标题同名（如徽章「蓝鲸计划」、标题「蓝鲸计划」），
   类型信息未展示。最小复现：对当前图谱 `GET /graphs` 查看任一节点 `labels` 与
   `properties.entity_type`。影响：展示冗余，非功能阻塞（低优先级展示问题）。
2. **多文档合并的 `description`/`keywords` 中的字面 `<SEP>` 直接显示在页面上。** 同一实体或关系
   来自多份文档时，LightRAG 用 `<SEP>` 连接多段描述；图谱页 `graph-description` 与
   `edge-relation` 原样显示 `&lt;SEP&gt;`：`evidence/graph-page-all.html` 中 **8 个节点描述
   （共 26 处）与 12 条关系（共 15 处）合计 20 个元素、41 处字面 `<SEP>`**。最小复现：
   打开 `/page/networks/dfb778e3-424b-4a5c-86e9-0861afd55e2b/graph?nodes=35` 搜索 `<SEP>`。
   证据文件来源命令：`curl -sS 'http://127.0.0.1:8791/page/networks/dfb778e3-424b-4a5c-86e9-0861afd55e2b/graph' -o /private/tmp/lore-kn-359-real/evidence/graph-page.html`
   与 `curl -sS '.../graph?nodes=35' -o /private/tmp/lore-kn-359-real/evidence/graph-page-all.html`。
   影响：文案可读性，非功能阻塞（内容已 HTML 转义，无 XSS）。
3. **临时走查脚本的耗时记录（非产品问题）。** 主走查脚本的 `elapsed_s=2.14` 是 `wait_for_load_state`
   在旧文档提前返回导致；实际重建耗时以数据库起止时间 390.52 s 为准。
4. **共享 LightRAG 工作区下边的跨网络出处回退。** 见 3.2 与
   `evidence/shared_workspace_edges.json`：上限网络重建后，主网络图谱多出 2 条 `file_path` 只属于
   上限网络新代文档的边，因当前构建无出处而回退显示为主网络节点出处（上限网络本身也有 4 条端点
   回退边）。最小复现：`shared_workspace_edges.py`（同一 LightRAG 工作区让两个网络选同一库并分别
   重建，再按各网络当前构建过滤 `/graphs`）。内容一致，仅出处归属有偏差；属共享 LightRAG 工作区
   部署边界（中优先级后续跟踪），非功能阻塞，不阻断 #359。

## 6. 失败、跳过与未验项

- 失败：无产品主路径失败。主网络重建 6/6 成功（DB 390.52 s），上限网络重建 4/4 成功（墙钟
  922.91 s / DB 922.46 s）。失败状态是故意把 LightRAG 地址指向未监听端口后由真实页面观察到的
  （读取图谱失败、重建失败各 1 次）。
- 跳过：无浏览器步骤跳过。
- 已补验（见 3.4）：已有图谱后新增待审来源经刷新不出现在真实图谱中；全新 HTTP 客户端读回
  网络、映射与构建状态一致；`uv run pytest -q tests/network/test_pages.py` 4 passed in 14.47s。
- 未验：
  - 未主动制造真实 LightRAG 处理中断（LLM 报错/超时）导致的 `processing_failed`；本次只验证了
    `insert_failed`（连接失败）和读取图谱失败两类失败状态。
  - 相邻节点上限 200 未由真实数据触发（上限网络最大邻接 78）；节点上限 200 已真实触发。
  - 未走 Wiki 文章和 `lore/relations.jsonl` 来源（真实网络只含 raw 来源）；未验证查询/问答接口
    （属 #150/#151 范围，不在本次页面走查内）。
  - `POST /v1/libraries/{id}/sources` 缺少 `Sec-Fetch-Site: same-origin` 时返回 422（预期跨站保护），
    脚本与页面上下文已带该头。
  - 主网络重建首次流程的脚本耗时字段有误（见问题 3），已用数据库时间与步骤时间戳核对。
- 未改动 `lore_library/` 产品代码或测试；发现的问题只记录，不自行修复。

## 7. 验收结论

- **#359 知识网管理页与图谱视图真机项：通过。** 用真实浏览器、真实 LoreLibrary HTTP 服务、真实
  隔离 PostgreSQL、真实 LightRAG v1.5.8（GLM 抽取）实际完成：建网、选两库、刷新发现待审并逐条
  审批、重建（6/6 成功，390.52 s）、图谱初始 10 节点与展开到 35、583 节点场景下展开到 200 并显示
  上限提示且不产生 422、关系/节点出处链接打开原文、首页预选知识网并带待检索词、无数据/运行中/
  读取图谱失败/重建失败四种状态的真实区分、已就绪后新增待审来源不进真实图谱、全新 HTTP 客户端
  读回一致，且 `tests/network/test_pages.py` 4 项路由测试通过。真实 `/graphs` 的节点/边结构、
  `<SEP>` 多来源、`is_truncated` 与 `graph.py` 解析一致。
- 发现的问题 1、2 为低优先级展示问题（有 HTML 转义无 XSS，功能不受影响），问题 4 为共享 LightRAG
  工作区部署边界（中优先级后续跟踪）；均不阻断 #359，建议后续单独处理。
- 本结论仅覆盖 #359 页面与图谱真机项，不代表 #150 重建/查询在全部场景可用，也不合并、不关闭 Issue。

## 8. 清理与复现

- 结束后已停止本次启动的 LoreLibrary 服务（端口 8791，含审阅补充实测后重启的一次）；保留隔离
  PostgreSQL 库 `lore_kn_359_real`（含主网络、上限网络与失败网络记录；主网络留有待审的
  `beichen-catalog.md` 与 `pending-check.md` 供复核“待审不进图谱”）和临时目录
  `/private/tmp/lore-kn-359-real/`（脚本、脱敏证据、截图）供复核；未重启/删除 LightRAG 容器
  `lightrag-kn-pages`，未触碰 9621–9624 容器、`lore_knowledge_net` 库或生产数据。
- LightRAG 容器内保留了本次合成文档（`document_id` 可在 `network_index_document` 查询）；
  如需清空可按 #150 记录用 `/documents/delete_document` 删除（未在本次执行，以免影响复核）。
- 复现：按第 1 节环境启动服务，重新上传第 2 节合成资料，再运行第 3 节脚本或按点击路径手工走查。
