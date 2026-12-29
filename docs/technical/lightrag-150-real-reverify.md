# #150 修复后真实 LightRAG 复测记录（PR #402 之后）

日期：2026-12-25。执行：macOS 本地独立执行会话（不是离线替身）。只使用 `tests/network/sample_data.py`
的合成样例及其合成变体，未用真实个人资料、生产库或密钥值。分支 `kn/150-real-reverify`，基线
`2dd8075`（含 #402 修复 `d42a91a`：#150 内容唯一头部 `[lorelibrary-index] <file_source>` 与 `<SEP>`
多文档路径解析）。本文为新增文档，未改动代码、测试或契约。

前次实测记录见 [lightrag-150-real-rebuild.md](lightrag-150-real-rebuild.md)（发现同内容去重、跨代重建失败、
跨文档 `<SEP>` 实体触发 `index-untrusted`）。本次在同一真实环境按同样四轮场景复测修复效果，并增加长文档
多分块头部形态验证。

## 1. 环境

| 项 | 实际值 |
|---|---|
| 工作树 | `lore-kn-150-real2`，基线提交 `2dd8075`，`files` 存储；进程内 `TestClient`（`create_app(storage=FILES, ...)`），未启动 HTTP 服务进程 |
| LoreLibrary 临时目录 | `/private/tmp/lore-kn-150r/<round>/{libraries,runtime}`（真实路径，不用 `/tmp` 符号链接） |
| LightRAG 容器 | `lightrag-kn-real`（主控预先启动，全程保持运行），`127.0.0.1:9623` |
| LightRAG 镜像 | `ghcr.io/hkuds/lightrag:v1.5.8` |
| 镜像 digest | `ghcr.io/hkuds/lightrag@sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c` |
| LightRAG 版本（`/health`） | `core_version: 1.5.8`，`api_version: 0355`，`auth_mode: "disabled"` |
| 数据目录 | 容器挂载 `~/.local/share/stellatopia/runtime/knowledge-net/lightrag/real-150/{inputs,rag_storage}`；每轮前后用公开接口清空并核对 `status_counts.all == 0` |
| 生成模型 | `LLM_BINDING=openai`（OpenAI 兼容），`LLM_MODEL=glm-5.4`，host `https://open.bigmodel.cn/api/coding/paas/v4` |
| 向量模型 | `EMBEDDING_BINDING=ollama`，`EMBEDDING_MODEL=bge-m3`，host `http://host.docker.internal:11440` |
| 鉴权 | 请求带 `X-API-Key` 头；值由 `LightRAGClient(key_command=("cat", "~/.config/stellatopia/secrets/lightrag.key"))` 或同文件读取后放入请求头，未打印、未写库、未写入本文或日志 |
| 隔离 PostgreSQL | 容器 `lore-kn-pg16`，`127.0.0.1:5434`，loopback 以 `postgres` 超级用户可连（trust） |
| 数据库隔离方式 | 每轮新建临时库 `lore_kn150r_*` 与最小权限角色 `kn150r_*`，执行 `network_migrate.apply`（`0001_network`、`0002_network_index`），轮末终止连接并删除库/角色；结束时核对无残留库与角色，未触碰 `lore_knowledge_net` |

## 2. 启动、停止与清理命令

LightRAG 容器由主控预先启动，本次实测未启停，未触碰 `lightrag-kn-probe-a/b`。如需停止/再起：

```sh
docker stop lightrag-kn-real
docker start lightrag-kn-real
```

清空本次写入 LightRAG 的文档（实测结束已执行并核对为空）：

```sh
K=$(cat ~/.config/stellatopia/secrets/lightrag.key)
curl -sS -X POST http://127.0.0.1:9623/documents/paginated -H "X-API-Key: $K" \
  -H 'Content-Type: application/json' -d '{"page":1,"page_size":100}'
curl -sS -X DELETE http://127.0.0.1:9623/documents/delete_document -H "X-API-Key: $K" \
  -H 'Content-Type: application/json' -d '{"doc_ids":["<doc-id>"],"delete_file":false,"delete_llm_cache":false}'
```

LoreLibrary 未启动单独进程，无需停止。临时 PostgreSQL 库/角色在每轮脚本 `finally` 中删除；核对：

```sh
docker exec lore-kn-pg16 psql -U postgres -h 127.0.0.1 -p 5432 -Atc \
  "select count(*) from pg_database where datname like 'lore_kn150r%'; select count(*) from pg_roles where rolname like 'kn150r%';"
```

临时目录 `/private/tmp/lore-kn-150r/`（脚本 `run_reverify.py`、`resume_roundE.py` 与脱敏证据 `evidence/`）
可整目录删除。

## 3. 实际步骤

脚本（临时文件，不在仓库）：

- `/private/tmp/lore-kn-150r/run_reverify.py`：依次跑轮 A–E；前四轮完成后在轮 D 汇总处因本地核对脚本
  取 `r["path"]` 不存在而 `KeyError`（核对脚本自身缺陷，非产品问题），D 的库/角色已清理、证据 JSON 已写盘。
- `/private/tmp/lore-kn-150r/resume_roundE.py`：从 D 的证据重建汇总（未重跑 A–D），清空 LightRAG 残留后跑轮 E。
  轮 E 共 3 次失败重试：两次 GLM 账户速率限制（HTTP 429，`code 1302`）失败并回滚清空，另一次是
  脚本复跑前未清理 `roundE` 临时库目录导致建库阶段 409 `duplicate-library-name`（未进入重建/GLM，未涉及回滚）；
  随后清理临时目录、把长文档改短为 45 行重试成功（详见 4.5）。409 属脚本/清理瑕疵，不是 GLM 或产品缺陷。

每轮都由两座合成库（`NetworkService.create_network` + `select_library` 得到 approved 映射）、隔离
files 根与临时 PG 库开始；调用 `NetworkIndexService.rebuild`/`query`，经 `LightRAGClient`（`key_command=("cat", KEY_FILE)`，
`timeout=60`，`poll_timeout=1200`，`poll_interval=1.0`）真实访问 9623；另用同请求头的原始 HTTP 辅助读取
`/documents/paginated`、`/documents/track_status/{id}` 与 `/query/data`（参数同客户端：`mode="mix"`、
`include_references: true`、`include_chunk_content: true`、`stream: false`）。轮间用 `DELETE /documents/delete_document`
清空并确认 `all == 0`。

## 4. 五轮真实结果与耗时

### 4.1 轮 A：原样例（两库 `common-glossary.md` 逐字节相同）两次重建

| 项 | 第 1 次（gen1） | 第 2 次（gen2） |
|---|---|---|
| 耗时 | 282.37 s | 281.27 s |
| 状态 | `succeeded` | `succeeded` |
| 成功/总数 | 4/4 | 4/4 |
| `skipped` | `[]` | `[]` |

gen2 四个文档（`file_source`、`track_id`、文档 id）：

| `file_source` | `track_id` | LightRAG 文档 id |
|---|---|---|
| `stellatopia-item-056e17d9a580fe3d9ac4391f-g2` | `insert_20261225_072020_bdf7ef4b` | `doc-0b43009078a22ed3526de33bed219da2` |
| `stellatopia-item-8f08a10dc01b34f9faca81f0-g2` | `insert_20261225_072109_7bff4ab8` | `doc-e0925f43b6ff06859101f5491a459fc2` |
| `stellatopia-item-f12813553fec246d173a119a-g2` | `insert_20261225_072401_70aab091` | `doc-c518b9ec0aba2e627f0cf3a60471ba64` |
| `stellatopia-item-890d8e55006c5864c42eb374-g2` | `insert_20261225_072306_1391c63c` | `doc-bf266e79a5b42cff7d22f05163255228` |

- 旧代验证：gen1 四个文档 id（`doc-1437ac…`、`doc-019796…`、`doc-391ee8…`、`doc-e7c11c…`）都不在
  gen2 的 `/documents/paginated` 中；gen1 四个 `track_id` 的 `track_status` 均为空列表；LightRAG 恰有
  4 份 `processed` 文档，全部为 `-g2`，无重复、无残留。
- 查询（gen2 上 3 条：`velunara7`、`quenlow3`、`通用词表`）：全部 `mapped`，每次 55 items（4 chunks +
  4 references + 21 entities + 26 relationships），与原始 `/query/data` 条目数一致；含 3 条跨文档
  `<SEP>` 实体/关系，均正确解析为两个来源。
- 12 个 chunk item 全部以头部行开头（`has_header: true`），`strip_index_header` 后与回读原文
  “去末尾换行后相等” 12/12，严格逐字节 0/12。

### 4.2 轮 B：四份内容均不同、不改源连续重建两次

| 项 | 第 1 次（gen1） | 第 2 次（gen2） |
|---|---|---|
| 耗时 | 183.26 s | 273.56 s |
| 状态 | `succeeded` | `succeeded` |
| 成功/总数 | 4/4 | 4/4 |
| `skipped` | `[]` | `[]` |

gen1 文档 id（`doc-a6fdbc…`、`doc-12b7e8…`、`doc-08e311…`、`doc-cd16e5…`）在 gen2 的 paginated 中全部
消失，gen1 四个 track 的 `track_status` 均为空；LightRAG 仅有 4 份 `-g2` `processed` 文档。gen2 上
3 条查询全部 `mapped`（每次 42 items：4/4/18/16），含 6 条跨文档 `<SEP>` 条目且与原始响应
`<SEP>` 拆分结果一致；12/12 chunk 含头部、去头部去末尾换行后与原文一致。

### 4.3 轮 C：gen1 成功后改源（替换 + 过期 + 批准）、跨文档实体查询与 gen2

| 项 | 第 1 次（gen1） | 第 2 次（gen2，改源后） |
|---|---|---|
| 耗时 | 264.72 s | 307.27 s |
| 状态 | `succeeded` | `succeeded` |
| 成功/总数 | 4/4 | 4/4 |
| `skipped` | `[]` | 6 条 |

- gen1 四份 `-g1` 文档，6 条查询全部 `mapped`：每次 40 items（4/4/17/15），6 条跨文档 `<SEP>` 条目，
  24 个 chunk 全部含头部、去头部去末尾换行后 24/24 与原文一致。
- 改源步骤：每库重传同名新内容（实际新路径 `raw/articles/2026-12-25-common-glossary-2.md`、
  `raw/articles/2026-12-25-shared-notes-2.md`），旧源 `POST /v1/libraries/{id}/sources/{old_id}/expire`
  `{"replaced_by": new_id}` 均返回 HTTP 200；`service.refresh` 新增 4 条 `pending`，逐条 `approve` 后重建。
- gen2 的 6 条 `skipped`：每库 2 条旧源 `source-unverified`（`source status is superseded`，共 4 条）与
  每库 1 条关系文件行 `unapproved_source`（`dropped_rows: 2`，共 2 条，由 `expire` 写入的
  `source-supersedes` 行）。
- 旧代验证：gen1 四份文档 id（`doc-da153d…`、`doc-1be035…`、`doc-1546cf…`、`doc-c5c125…`）从 paginated 消失，
  gen1 四个 track（`insert_20261225_073244_fbf7af3b`、`insert_20261225_073333_20381fa1`、
  `insert_20261225_073510_2cec7edb`、`insert_20261225_073405_539d68e9`）的 `track_status` 均为空；LightRAG
  仅 4 份 `-g2`（`doc-9e0ae6…`、`doc-a1eb12…`、`doc-b7d028…`、`doc-ce4628…`）。
- gen2 6 条查询全部 `mapped`：每次 45 items（4/4/19/18），6 条跨文档 `<SEP>` 条目（对应旧错误场景的
  `Source Identity` 等），均解析为 2 个 `file_paths`/`documents` 且来源映射正确；24 个 chunk 全部含头部、
  去头部去末尾换行后 24/24 与原文一致。

### 4.4 轮 D：两库各一份互不重叠文档（无跨文档实体）查询回源

| 项 | 真实值 |
|---|---|
| 耗时 / 状态 | 133.82 s，`succeeded`，2/2 |
| 文档 | `stellatopia-item-9336348f711217af4b15304f-g1`（`doc-df9f6c…`）、`stellatopia-item-bd54c9960f2d646c195cd906-g1`（`doc-7d4d0d…`） |
| 查询 | 6 条全部 `mapped`，每次 27 items（2 chunks + 2 references + 12 entities + 11 relationships），无 `<SEP>` |
| chunk 核对 | 12 个 chunk 全部含头部、去头部去末尾换行后 12/12 与原文一致 |
| 唯一词归属 | 甲库来源 chunk 只含 `velunara7`/`quenlow3`，乙库来源 chunk 只含 `brimselk4`/`orvath9`，无错误映射 |

### 4.5 轮 E：长文档多分块下的合成头部形态

轮 E 共 3 次失败重试后成功，按时间顺序如实记录：

1. `resume.log`（80 行长文档，约 3 个分块）：55.81 s 后失败，`processing_failed: C[1/3]:
   doc-…-chunk-002: RateLimitError: Error code: 429 - {'error': {'code': '1302', 'message':
   '您的账户已达到速率限制，请您控制请求频率'}}`，状态 `failed`、LightRAG 回滚为空。
2. `resume2.log`：脚本复跑前未清理 `/private/tmp/lore-kn-150r/roundE/` 下的旧 files 库根，建库阶段即
   `AssertionError: 409 duplicate-library-name`（`library-exists: a library named synthetic-a is registered already`），
   未进入重建/GLM、未涉及回滚清空；属脚本/清理瑕疵，不是 GLM 或产品缺陷。
3. `resume3.log`（同一 80 行长文档，等待后重试）：11.28 s 后再次 429，`processing_failed: C[1/3]:
   doc-…-chunk-001: RateLimitError: Error code: 429 - {'error': {'code': '1302', 'message':
   '您的账户已达到速率限制，请您控制请求频率'}}`，状态 `failed`、LightRAG 回滚为空。
4. `resume4.log`：删除 `roundE` 临时目录、把长文档改短为 45 行（2239 字符）后重试成功（215.41 s）。

| 项 | 真实值 |
|---|---|
| 耗时 / 状态 | 215.41 s，`succeeded`，2/2（长文档 + 1 份短文档 `b-only.md`） |
| 查询 | `longmark07 的数量是多少？`、`长记录里写了什么？` 均 `mapped`；Q1 142 items（3 chunks + 2 references + 52 entities + 85 relationships，4.90 s），Q2 43 entities/80 relationships（13.87 s） |
| 原始 chunk 数 | 长文档 2 个 chunk（`doc-5c316e…-chunk-000` 1830 字符、`…-chunk-001` 622 字符）+ 短文档 1 个 chunk（80 字符；这是含合成头部行的 LightRAG chunk 长度，正文 `短记录 longtail99。\n` 仅 16 字符） |
| 头部形态 | `chunk-000` 以 `[lorelibrary-index] stellatopia-item-fbdc7862c63916ff3a11b023-g1\n` 开头（`has_header: true`）；`chunk-001` 没有头部行，直接从正文中段（`33 单位，…第34段记录…`）开始；短文档 `chunk-000` 以 `[lorelibrary-index] stellatopia-item-df8fad447ae53a236d5a74ab-g1\n` 开头 |
| 去头部核对 | 6 个查询 chunk item 中 4 个含头部（两份 `chunk-000` 各出现于两次查询）；去掉头部后全部 6 个都是对应原文的连续子串（`stripped_is_body_substring: true`）；短文档整篇 2/2 与原文去末尾换行后相等；长文档分块因按 token 边界切分，`stripped_equal` 为 0（不是整篇），且均不以头部行开头以外的形态重复头部 |
| 跨文档条目 | Q2 有 1 条实体横跨长文档 `chunk-000` 与短文档 `chunk-000`（原始 `file_path` 为 `<SEP>` 连接），解析为两个来源成功 |

结论：头部行只出现在被切分的首块；后续分块保持原文连续片段，不会每块重复头部。查询返回的 `item["text"]`
仍是 LightRAG 原始 chunk 文本（含头部行，服务不改写），调用方要与原文逐字节/去换行比对时需先按
`strip_index_header` 去掉头部（多分块的非首块不含头部，函数原样返回）。

## 5. 与修复前的差异

1. **同内容去重已解决**：轮 A（两库同字节 glossary）与各轮 gen1→gen2 均无 `Identical content already exists`
   或 `dup-` 文档；所有重建 4/4、2/2 成功。LightRAG 实际保存的 chunk 首行带
   `[lorelibrary-index] stellatopia-item-…-gN` 头部，`file_path` 回显仍为扁平 `file_source` 原值。
2. **不改源连续重建已解决**：轮 A/B gen2 均成功，并在成功处理完新代后删除旧代；旧文档 id 从 paginated
   消失、旧 track `track_status` 为空、仅剩当前代，无重复。
3. **跨文档 `<SEP>` 实体/关系不再导致 `index-untrusted`**：A-gen2/B-gen2/C-gen1/C-gen2 分别出现
   3 + 6 + 6 + 6 条跨文档条目，以及轮 E 的 1 条，全部映射成功。查询结果项的契约改为列表字段：`file_paths: [file_source, …]` 与
   `documents: [{generation, item_key, kind, library_id, source_id, path, content_sha256, file_source}, …]`；
   单文档条目列表长度为 1，跨文档条目按 `<SEP>` 拆分顺序返回，与原始 `file_path` 拆分结果一致。
4. **片段末尾换行**：LightRAG 仍会去掉 chunk 文本末尾换行（单 chunk 全篇核对严格逐字节 0/N，去末尾换行
   N/N）；这是 #357 已记录的 LightRAG 行为，不是本次修复范围。
5. **失败与重试**：轮 E 两次 429 是模型提供方速率限制，重建按设计失败回滚并暂停查询；另一次 409 是脚本
   复跑前未清临时库目录的瑕疵（未进入重建/GLM）。本轮未改代码，清理临时目录并换 2 分块文档后成功；其余
   所有轮次无重建失败、无重试、无跳过。
6. **耗时**：各代耗时 133–307 s 不等（4 份文档约 183–307 s，2 份文档约 56–215 s），主要来自真实 GLM 抽取；
   因头部随 `file_source` 变化，同内容跨代不命中 LLM 抽取缓存，gen2 与 gen1 耗时接近。

## 6. 未验项

- Wiki 文章编译与 Wiki/关系过滤仍未实测（仅上传原始来源；关系只观察到 `expire` 生成的 2 条
  `source-supersedes` 行被 `unapproved_source` 丢弃）。
- 未做故障注入（插入失败、处理超时、删除失败、失败后下一次重建的清理重试）；但轮 E 两次非故意注入的
  429 实际验证了失败时不暴露半成品且查询被暂停（`index-paused`），只是未测试失败后下一次重建对残留清理的
  重试，与 #150 第二条验收对齐。
- 未验证 `top_k` 及其他查询模式（仅 `mix`）；未验证 `file_path` 以 JSON 列表而非 `<SEP>` 字符串返回时的路径。
- 未测来源正文自身首行就是 `[lorelibrary-index] …` 时与合成头部的交互（`strip_index_header` 只按精确头部前缀去除）。
- 未评估头部行进入 LLM 抽取对实体/关系语义的长期影响；多分块只验证到 2 个分块。

## 7. 结论

**按 #150 Mac 真实重建验收口径：通过。**

- 原样例（两库逐字节相同词表）两次重建均成功（282.37 s、281.27 s，4/4），无重复，旧代删除且只剩当前代。
- 异内容不改源连续重建两次均成功（183.26 s、273.56 s，4/4），旧代清理完整。
- 改源后 gen2 成功（307.27 s，4/4，跳过 6 条已说明的 superseded 来源与关系行），旧代删除；跨文档实体的
  查询不再 `index-untrusted`，6+6 次查询全部 `mapped` 并回源到正确库/来源。
- 查询结果文本含合成头部行（首块/整篇），去头部、去末尾换行后与回读原文一致；多分块时头部只在首块。
- 唯一遗留的非产品问题：真实 GLM 速率限制会在长文档多分块时导致抽取失败并按设计回滚；重试可成功。
  未验项见第 6 节，不改变上述验收结论。

## 8. 回退与清理

- 提交回退：`git revert` 本文所在提交或关闭所在 PR；不影响产品代码。
- 本次未留下运行中的 LoreLibrary 进程、临时数据库或角色；LightRAG 工作目录已清空（`status_counts.all == 0`），
  容器 `lightrag-kn-real` 按要求保持运行。
- 未触碰 `lightrag-kn-probe-a/b`、`lore-kn-pg16` 的 `lore_knowledge_net` 库及其他会话临时库。
- `/private/tmp/lore-kn-150r/`（脚本与脱敏证据）可删除；如需复现可按第 3 节重跑（轮 E 注意 GLM 速率限制）。
