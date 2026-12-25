# #436 真机验证：重建清理失败后再次手动重建能恢复（Mac 独立实测）

日期：2026-12-25。执行：macOS 本地独立实测会话（隔离环境，非离线替身）。只使用全新合成资料，
未使用任职经历材料、未触碰现有实例、生产数据库或凭据内容。分支 `kn/436-rebuild-recovery`，
基线 `origin/feature/knowledge-network` `ee08008e86506845d82c0fe849bad1fbb3e3cc0f`。本文为新增文档，
未改动产品代码、测试或默认策略。实测后目标分支已前进到 `9985ba28fd222490c7decd0900b5659366558695`
（#434 / PR #450 合入），本 PR 仅新增本文档，与目标分支无冲突（mergeable）。

## 1. 环境与实际版本

| 项 | 实际值 |
|---|---|
| 工作树 | `/Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-436`，分支 `kn/436-rebuild-recovery`，提交 `ee08008e86506845d82c0fe849bad1fbb3e3cc0f` |
| LoreLibrary | `files` 存储，进程内真实 HTTP 服务，监听 `127.0.0.1:8793`；库根 `/private/tmp/lore-kn-436/libraries`，运行目录 `/private/tmp/lore-kn-436/runtime` |
| 隔离 PostgreSQL | `postgresql://postgres@127.0.0.1:5434`，新建独立库 `lore_kn_436`；`python -m lore_library.network_migrate` 应用 `0001_network`、`0002_network_index`（退出码 0，`Applied 2 network migration(s)`）。未触碰 `lore_knowledge_net` 或其他 `lore_kn_*` 库 |
| LightRAG 容器 | 专用 `lightrag-kn-436`，`http://127.0.0.1:9627`（主控预先启动，全程未重启/删除/清空）；`/health` 实测 `core_version: 1.5.8`、`api_version: 0355`、`auth_mode: "disabled"` |
| 生成模型 | `zhipuai-coding-plan/glm-5.4`，`LORE_LIBRARY_MODEL_VARIANT=low`，`LORE_LIBRARY_MODEL_TIMEOUT_S=240`；密钥经 `LORE_LIBRARY_TOKEN_COMMAND="cat /Users/kover/.config/stellatopia/secrets/glm.key"` 交给进程（未打印、未落盘） |
| 向量模型 | 容器内置配置：Ollama `bge-m3`，1024 维（未改动容器） |
| LightRAG 鉴权 | 经 `LORE_LIBRARY_LIGHTRAG_KEY_COMMAND="cat /Users/kover/.config/stellatopia/secrets/lightrag.key"` 放入请求头；密钥值未出现在日志、证据或本文 |
| 故障注入代理 | `/private/tmp/lore-kn-436/proxy.py`，`127.0.0.1:9630 -> 127.0.0.1:9627`，仅转发与一次性注入，不动容器进程/数据 |
| 合成资料 | `/private/tmp/lore-kn-436/samples/fernhollow-bakery-notes.md`（139 字节）、`lumenforge-kitchen-notes.md`（134 字节）；全新合成烘焙/厨房记录，未使用 `tests/network/sample_data.py` 或任职经历材料 |

## 2. 现有定向测试

命令与结果：

```sh
cd /Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-436
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_rebuild.py -k failed_cleanup
```

实际输出：`1 passed in 10.81s`（墙钟 15.89 s），退出码 `0`。命中的用例是
`test_failed_cleanup_keeps_index_paused_and_next_rebuild_removes_leftovers`；该替身用例通过，
但真实残留仅在下一节实测中验证。

## 3. 隔离环境与启动命令

```sh
mkdir -p /private/tmp/lore-kn-436/{libraries,runtime,evidence,samples}
# 建库并迁移（只新建 lore_kn_436）
LORE_LIBRARY_NETWORK_MIGRATION_URL='postgresql://postgres@127.0.0.1:5434/lore_kn_436' \
  uv run python -m lore_library.network_migrate

# 故障注入代理（9630 -> 9627）
nohup python3 /private/tmp/lore-kn-436/proxy.py > /private/tmp/lore-kn-436/evidence/proxy.out 2>&1 &
echo $! > /private/tmp/lore-kn-436/proxy.pid

# 隔离 LoreLibrary 服务（先指向代理，恢复阶段重启为直连 9627）
nohup env \
  NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
  LORE_LIBRARY_STORAGE=files \
  LORE_LIBRARY_ROOT=/private/tmp/lore-kn-436/libraries \
  LORE_LIBRARY_RUNTIME_DIR=/private/tmp/lore-kn-436/runtime \
  LORE_LIBRARY_HOST=127.0.0.1 LORE_LIBRARY_PORT=8793 \
  LORE_LIBRARY_API_URL=http://127.0.0.1:8793 \
  LORE_LIBRARY_NETWORK_DATABASE_URL=postgresql://postgres@127.0.0.1:5434/lore_kn_436 \
  LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9630 \
  LORE_LIBRARY_LIGHTRAG_KEY_COMMAND="cat /Users/kover/.config/stellatopia/secrets/lightrag.key" \
  LORE_LIBRARY_LIGHTRAG_POLL_TIMEOUT_S=2400 \
  LORE_LIBRARY_MODEL=zhipuai-coding-plan/glm-5.4 \
  LORE_LIBRARY_LLM_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4 \
  LORE_LIBRARY_TOKEN_COMMAND="cat /Users/kover/.config/stellatopia/secrets/glm.key" \
  LORE_LIBRARY_MODEL_VARIANT=low LORE_LIBRARY_MODEL_TIMEOUT_S=240 \
  uv run python -m lore_library > /private/tmp/lore-kn-436/evidence/service_8793.log 2>&1 &
```

服务 2 秒内就绪（`GET /v1/libraries` 返回 200，Uvicorn 启动完成）。通过公开接口创建两座合成库并
上传来源；创建知识网 `kn-436-network`，选取两库。按 `select_library` 规则，首次选取把当前来源记为
`approved`，因此无需再逐条审批。

| 项 | 实际值 |
|---|---|
| 同步脚本 | `/private/tmp/lore-kn-436/step_setup.py`（初次因页面表单缺 Origin 头在 403 处停下）、`/private/tmp/lore-kn-436/step_network.py`（完成建网与映射，退出码 0） |
| 库甲 | `synthetic-bakery-a`，id `04461caa-0562-4b5c-bf6f-b0c6bec49860`；来源 `fdacd325…ae28`，`raw/articles/2026-12-25-fernhollow-bakery-notes.md`，version 2 |
| 库乙 | `synthetic-kitchen-b`，id `5f3151eb-1a63-43cd-9ad1-d0a8c846ac6b`；来源 `22f3e792…c52f`，`raw/articles/2026-12-25-lumenforge-kitchen-notes.md`，version 2 |
| 知识网 | `kn-436-network`，id `b947120c-7935-4692-876e-b7c55641b7f6` |

> 首次手测 `curl -d` 探测接口时额外建了 `probe-not-created` 库并上传 1 个测试文件；它未被选入知识网，
> 已在实测末用 `If-Match: "2"` 归档（`status: archived`），不影响网络构建与查询。

## 4. 真实过程与时效

重建通过页面路由触发：`POST /page/networks/{id}/rebuild`（带 `Origin` 与表单头），脚本
`step_rebuild.py` 记录开始/结束时间、返回码与数据库/LightRAG 状态：

| 阶段 | 开始（UTC） | 耗时 | HTTP / 脚本退出码 | 结果 |
|---|---|---|---|---|
| gen1 重建 | 12:57:19Z | 109.10 s | HTTP 200 / 0 | `succeeded`，2/2 成功 |
| gen2 重建（注入） | 13:00:49Z | 119.68 s | HTTP 200 / 0 | `failed`，1 成功 / 1 失败，含 `cleanup failed` |
| gen3 重建（恢复后手动） | 13:03:40Z | 100.06 s | HTTP 200 / 0 | `succeeded`，2/2 成功 |

### 4.1 gen1（成功一代）

- 构建记录：`generation=1, status=succeeded, documents_total=2, documents_succeeded=2, documents_failed=0, error=null, skipped=[]`；
  `NetworkIndexService.status` 视角 `state=ready, generation=1`。
- 真实端点文档（以 `observe_gen1.json` 为准）：LightRAG `/documents/paginated` 恰有 2 份 `processed`：
  - `doc-84fdda154ac2b0f99a7a42ec4b4c94a6`，`file_path=stellatopia-item-88c3b25be1cb8bbb6839667c-g1`（库甲）
  - `doc-1ceb1f0c4f39cdf9022bb782cbd688a4`，`file_path=stellatopia-item-50b9745ab1f938baf7112b19-g1`（库乙）
  - `status_counts.all=2`
  - 说明：`rebuild_gen1.json` 的 `lightrag_docs={"total":0,"documents":[]}` 来自当时尚未修正的旧版
    观测辅助函数（`observe.py` 当时按 `items`/`total` 解析，后改为按 `documents` 解析）；gen1 真实端点
    文档以上述 `observe_gen1.json` 为准。
- 查询 `auraberry 的合成库存编号是多少？`：`/query/data`（`mode=mix`）各节 2 chunks / 2 references /
  14 entities / 14 relationships；所有 `file_source` 均为 `-g1`，映射校验 `mapped`，无未信任项。
- 页面问答：3.26 s 返回，页面标注“知识网索引：第 1 版”，回答分别引用 `[E1]` AB-77（库甲）与
  `[E2]` LM-31（库乙），出处指向两份来源的第 1–5 行。

### 4.2 一次性故障注入与 gen2（部分写入后处理/清理失败）

注入点与时间（证据：`evidence/proxy_events.jsonl`、`evidence/proxy_state.json`）：

1. **启用**：13:00:49Z 向 `POST http://127.0.0.1:9630/__control` 发送
   `{"arm": true, "gen2_fail_index": 1, "fail_cleanup": true}`；只对 `-g2` 文档生效，仅一次，可关闭。
2. **请求阶段：gen2 写入与处理阶段**。
   - `-g2` 第 1 份：`stellatopia-item-88c3b25be1cb8bbb6839667c-g2`，13:00:49Z 插入成功，
     track `insert_20261225_130049_10c9b622`，真实 LightRAG 正常处理完成（约 55 s）。
   - `-g2` 第 2 份：`stellatopia-item-50b9745ab1f938baf7112b19-g2`，13:01:44Z 插入成功，
     track `insert_20261225_130144_9cde1768`，**请求先正常转发给真实 LightRAG，真实文档确实处理完成**
     （真实 id `doc-f0470a3b35bd24bdb62528bed48a33fb`）。产品轮询 `GET /documents/track_status/…` 首次
     看到真实 `processed` 时（13:02:48Z），代理一次性改写为 `status=failed`、
     `error_msg="injected processing failure (issue 436 test proxy)"`（保持真实文档 id）。产品据此
     记为 `processing_failed`。
3. **清理阶段**：产品按 `item_key` 顺序清理本代文档。第 2 份失败文档删除成功
   （`deleted_at=13:02:48.993306+00`）；第 1 份已处理文档的
   `DELETE /documents/delete_document` 被代理一次性返回 HTTP 500
   `{"detail": "injected cleanup failure (issue 436 test proxy)"}`，未删除，成为真实残留。
   注入随即消耗完毕；13:03:22Z 调用 `{"disarm": true}`（`proxy_events.jsonl` 控制事件与
   `proxy_state.json` 修改时间一致），`armed=false, disarm=true`（之后不再注入）。

gen2 实测结果：

- 构建记录：`generation=2, status=failed, documents_total=2, documents_succeeded=1, documents_failed=1`，
  `error` 原文：
  `processing_failed: injected processing failure (issue 436 test proxy); cleanup failed: stellatopia-item-88c3b25be1cb8bbb6839667c-g2: LightRAG HTTP 500 on DELETE /documents/delete_document: {"detail": "injected cleanup failure (issue 436 test proxy)"}`。
- 各文档行（可定位失败与残留）：
  - `88c3…-g2`：`status=processed`，`track_id`/`document_id`（`doc-be958f4ec88b8ce46793feaa4ca78233`）
    均记录，`deleted_at=NULL` ← **未删残留**；
  - `50b9…-g2`：`status=failed`，`error=injected processing failure (issue 436 test proxy)`，
    `document_id=doc-f0470a3b35bd24bdb62528bed48a33fb`，`deleted_at=13:02:48.993306+00` ← 已清理；
  - 无 `pending` 残留（失败后统一标 `failed`）。
- 真实 LightRAG 端点：`status_counts.all=3`，均为 `processed`：gen1 两份 `-g1` + 残留
  `doc-be958f4ec88b8ce46793feaa4ca78233`（`stellatopia-item-88c3b25be1cb8bbb6839667c-g2`）。
  gen1 仍保留是因旧代清理只在整代成功后执行（设计如此，索引仍暂停）。
- 网络状态：`NetworkIndexService.status` 为 `state=paused, generation=None`；最新构建为 gen2 失败。
  页面显示“上次重建失败 / 第 2 版 / 文档：成功 1/2，失败 1”并列出上述失败原因。
- 半成品不暴露：`POST /page/ask`（作用域 `#kn-436-network`）0.09 s 返回
  “知识网查询暂时不可用，没有生成回答。”，未调用模型；同一时刻的观测记录（`observe_gen2.json`）
  中 `raw_query` 为 `index-paused`（最新构建失败，查询被拒绝），`status_view` 为
  `state=paused, generation=None`。
- 个人库仍可用：暂停期间 `GET /v1/libraries/{id}/sources/{sid}/content` 两库均 200 且与上传字节一致
  （sha256 `fdacd325…ae28`、`22f3e792…c52f`）；`GET /v1/libraries/{id}/sources` 200；暂停期间
  `POST /v1/libraries/5f31…/sources?filename=post-failure-smoke.md` 返回 201
  （`raw/articles/2026-12-25-post-failure-smoke.md`，version 3），写入正常。

## 5. 恢复过程与 gen3 核对

1. 13:03:22Z 关闭注入（`disarm`）；停止 8793 服务（pid 65605，约 2 s 释放端口）与 9630 代理
   （pid 65497，约 1 s 释放端口），确认两端口无监听。
2. 以同一组环境变量重启 8793 服务，把 `LORE_LIBRARY_LIGHTRAG_URL` 改回真实端点
   `http://127.0.0.1:9627`（不再经过代理）；2 秒内就绪。
3. 13:03:40Z 通过 `POST /page/networks/{id}/rebuild` 手动重建（gen3）。

gen3 实测结果：

- 构建记录：`generation=3, status=succeeded, documents_total=2, documents_succeeded=2, documents_failed=0, error=null`；
  耗时 100.06 s。
- 真实端点文档：LightRAG `/documents/paginated` 恰有 2 份 `processed`，无其他文档：
  - `doc-6b3615763ec43b6d1c70f5cde981ca3e`，`stellatopia-item-88c3b25be1cb8bbb6839667c-g3`（库甲）
  - `doc-b0741e6c162765aa41d34293c6c120ca`，`stellatopia-item-50b9745ab1f938baf7112b19-g3`（库乙）
  - `status_counts.all=2`；gen1 两份与 gen2 残留的 id 均已从真实端点消失，旧 track 不再对应文档。
- 数据库清理结果（`evidence/final_checks.json`）：
  - gen1 两行 `deleted_at` 为 `13:05:19.627534+00`、`13:05:19.846813+00`；
  - gen2 残留 `88c3…-g2` 的 `deleted_at` 为 `13:05:20.479565+00`（**由下一次成功重建补删**）；
  - gen2 失败行 `50b9…-g2` 保持失败记录与 `deleted_at=13:02:48.993306+00`；
  - gen3 两行 `processed`、`deleted_at=NULL`；`status` 视角 `state=ready, generation=3`。
- 映射：`network_source` 仍为 2 条 `approved`（库甲/库乙，version 2）；暂停期间上传的
  `post-failure-smoke.md` 未出现在映射中，也未出现在 `network_index_document`（0 行），gen3 未索引
  未批准来源，符合预期。
- 查询与引用（经产品 `NetworkIndexService.query` 与真实 9627）：
  - `status=mapped, generation=3`，27 items（2 chunks / 2 references / 12 entities / 11 relationships）；
  - 查询返回的 `documents` 只有 gen3 两份，分别映射到库甲 `raw/articles/2026-12-25-fernhollow-bakery-notes.md`
    与库乙 `raw/articles/2026-12-25-lumenforge-kitchen-notes.md`，全部 `generation=3`；
  - 原始 `/query/data` 各节 `file_source` 全部以 `-g3` 结尾，无 `-g1`/`-g2`、无未信任项。
- 页面问答：4.35 s 返回，页面标注“知识网索引：第 3 版”，回答 `[E1]` AB-77、`[E2]` LM-31 分别对应
  库甲、库乙；出处指向两份来源第 1–5 行。网络页显示“索引已就绪 / 第 3 版 / 文档：成功 2/2，失败 0”。

## 6. 失败、跳过与未验

- 未出现功能性失败；注入安全完成，未修改/重启/清空 9627 容器，未触碰其他端口或数据库。
- 测试驱动小问题（非产品缺陷，已如实记录）：
  - `rebuild_gen1.json` 的 `lightrag_docs` 为旧观测辅助函数的解析结果（`{"total":0,"documents":[]}`）：
    `observe.py` 当时按 `items`/`total` 读取，后改为按 `documents` 解析；修正后 `observe_gen1.json`
    记录 gen1 真实端点 2 份 `processed` 且均为 `-g1`，gen1 真实端点以 `observe_gen1.json` 为准；
  - 初次 `POST /page/networks` 返回 403，因页面表单只接受同源请求（需 `Origin`/`Sec-Fetch-Site`），
    补齐请求头后正常；
  - 测试代理日志把注入 DELETE 的 `doc_ids` 解析成 `null`（代理只在 POST 时解析请求体），残留文档
    身份改由数据库行与 LightRAG 文档列表核对；
  - 页面表单建档探测留下一座 `probe-not-created` 库（未选入知识网），已归档。
- 未验/未覆盖：
  - 本次合成集只有 2 份已批准的原始来源，未覆盖 Wiki 文章、关系行、来源过期/替换（supersede）与多分块长文档；
  - 只验证 `query` 默认 `mode=mix`，未测 `top_k` 与其他模式；
  - 注入只做一次（#436 要求），未测连续第二次故障或删除超时；
  - 未触发真实供应商限流（429）；注入的“处理失败”是代理在真实处理后改写一次 `track_status`，
    非 LightRAG 真实失败。

## 7. 发现的问题

1. **#436 验收范围未发现产品缺陷**：失败原因、未删残留均可从公开状态/页面与数据库定位；索引暂停且
   个人库可读可写；半成品不暴露；恢复后手动重建会清理旧代与失败代残留并恢复检索与引用。
2. **可读性小观察（非阻断，供 PMO/架构会话评估）**：重建失败时网络页显示“上次重建失败 / 第 2 版”，
   而 `status()` 语义为 `state=paused, generation=None`。页面上的“第 N 版”是失败构建的代号，
   容易被读成当前就绪版本；建议后续评估文案是否区分“最近构建代号”和“就绪版本”。
3. **设计确认**：失败期间旧代文档仍留在 LightRAG，直到下一次成功重建才清理；产品层查询始终拒绝，
   旧数据不会暴露，与模块说明一致。真实清理后 `deleted_at` 能追溯每个残留的补删时间。

## 8. 结论

**按 #436 验收口径：通过。** 在隔离 PostgreSQL `lore_kn_436`、专用 LightRAG v1.5.8（9627）与
隔离 LoreLibrary 8793 上，以全新合成资料真实调用 GLM-5.4（low）与 bge-m3 完成 gen1 成功、gen2 部分写入后
一次性注入处理失败与清理失败、暂停期间核对状态与个人库可用性、恢复端点后手动重建 gen3 成功；gen2 残留
在 gen3 被补删，真实端点、映射、查询与引用只包含有效第 3 版。

## 9. 复现命令

临时驱动脚本与证据在 `/private/tmp/lore-kn-436/`（不提交仓库）：

```sh
cd /Users/kover/WorkSpace/Stellatopia/.worktrees/lore-kn-436

# 1) 定向测试
LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  uv run pytest -q -n 0 tests/network/test_rebuild.py -k failed_cleanup

# 2) 隔离库与迁移
LORE_LIBRARY_NETWORK_MIGRATION_URL='postgresql://postgres@127.0.0.1:5434/lore_kn_436' \
  uv run python -m lore_library.network_migrate

# 3) 启动代理与服务（环境变量见第 3 节）
python3 /private/tmp/lore-kn-436/proxy.py &
# 启动 8793 服务（LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9630）

# 4) 建库、上传、建网、选库、映射
uv run python /private/tmp/lore-kn-436/step_network.py

# 5) gen1 成功
uv run python /private/tmp/lore-kn-436/step_rebuild.py gen1
uv run python /private/tmp/lore-kn-436/verify_state.py gen1 'auraberry 的合成库存编号是多少？'

# 6) 开启一次性注入并跑 gen2（处理失败 + 清理失败）
curl -sS -X POST http://127.0.0.1:9630/__control -H 'Content-Type: application/json' \
  -d '{"arm": true, "gen2_fail_index": 1, "fail_cleanup": true}'
uv run python /private/tmp/lore-kn-436/step_rebuild.py gen2
uv run python /private/tmp/lore-kn-436/verify_state.py gen2 'auraberry 的合成库存编号是多少？'

# 7) 关闭注入、停服务与代理，以 LORE_LIBRARY_LIGHTRAG_URL=http://127.0.0.1:9627 重启 8793 服务
curl -sS -X POST http://127.0.0.1:9630/__control -H 'Content-Type: application/json' -d '{"disarm": true}'
# kill 8793 服务与 9630 代理后重启服务

# 8) 恢复后手动重建并核对
uv run python /private/tmp/lore-kn-436/step_rebuild.py gen3
uv run python /private/tmp/lore-kn-436/verify_state.py gen3 'auraberry 的合成库存编号是多少？'
uv run python /private/tmp/lore-kn-436/final_checks.py
```

页面触发等价于：

```sh
curl -sS -X POST http://127.0.0.1:8793/page/networks/b947120c-7935-4692-876e-b7c55641b7f6/rebuild \
  -H 'Origin: http://127.0.0.1:8793' -H 'Sec-Fetch-Site: same-origin' -H 'Content-Type: application/x-www-form-urlencoded' --data ''
```

## 10. 清理与证据

- 已停止：8793 LoreLibrary 服务（端口已释放）、9630 故障注入代理（端口已释放，`armed=false`）。
- 保留供复核：PostgreSQL 库 `lore_kn_436`（3 次构建、6 行文档、2 条 approved 映射）、
  `/private/tmp/lore-kn-436/`（脚本、合成样例与 `evidence/` 脱敏证据）。
- 专用容器 `lightrag-kn-436`（9627）未重启/未删除/未清空，当前保留 gen3 两份 `processed` 文档；
  未触碰 9621–9626、9628 或其他数据库/容器。
- 主要证据路径：
  - `/private/tmp/lore-kn-436/evidence/rebuild_gen1.json`、`rebuild_gen2.json`、`rebuild_gen3.json`
  - `/private/tmp/lore-kn-436/evidence/observe_gen1.json`、`observe_gen2.json`、`observe_gen3.json`
  - `/private/tmp/lore-kn-436/evidence/final_checks.json`、`state.json`
  - `/private/tmp/lore-kn-436/evidence/proxy_events.jsonl`、`proxy_state.json`
  - `/private/tmp/lore-kn-436/evidence/network_page_gen2_paused.html`、`network_page_gen3_ready.html`、`ask_gen1.html`
  - `/private/tmp/lore-kn-436/evidence/lightrag_9627_health.json`、`service_8793.log`、`service_8793_recovered.log`
