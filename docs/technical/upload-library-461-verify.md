# #461 独立验证记录：上传库独立使用、全体审批后生效、删网保留原件

日期：2026-12-26。执行：macOS 本地独立验证会话（只做隔离合成验证，不改产品实现）。分支
`kn/461-verify-upload-library`，基线 `2ae1718bd0eda665b158add8df486d0caad5d9ad`
（`feature/knowledge-network-source-selection`，含 #460/#462/#469/#470/#473/#474）。
只使用合成文本，未用真实个人资料、生产库或密钥值。

## 1. 改动

只新增一个跨流程回归测试模块和本记录，未改产品代码、契约或既有断言：

- `tests/network/test_upload_library_flow.py`：4 个用例，复用 #358/#150 套件的隔离
  PostgreSQL（每用例临时库与最小权限角色）、临时 `files` 存储和 LightRAG 本地替身；上传走
  网络页面路由，使批准后的自动增量更新是生产路径。两网共用一个替身命名空间，因此查询按
  每网各自的 `file_source` 用脚本化应答（与既有套件对多网场景的处理一致）。
- `docs/technical/upload-library-461-verify.md`：本记录。

## 2. 命令与结果（真实数字）

| 命令（隔离环境变量已设） | 结果 |
|---|---|
| `LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' uv run pytest -q -n 0 tests/network/test_upload_library_flow.py`（含 a-first / b-first 参数化，共 5 例） | 5 passed（约 18s） |
| 同上 `tests/network/test_admission.py tests/network/test_pages.py`（工单命令） | 80 passed（约 128s） |
| `uv run ruff check .` / `uv run ruff format --check .` | 无问题 / 216 files already formatted |
| 真 实 LightRAG 关键路径临时用例（运行后已删除，不入库） | 1 passed（约 107s） |

迁移断言：每个用例开头断言 `network_db.migrate()` 依次为
`0001_network`、`0002_network_index`、`0003_network_default_upload`、
`0004_network_source_pending`、`0005_network_source_joined_via`、
`0006_network_source_approval`、`0007_network_index_cleanup`、
`0008_network_source_rejection`、`0009_incremental_submission`。

## 3. 覆盖与验收对应

1. 默认上传库身份与全员审批：A 首次直传建库（库名 `upload-<network hex>`，注册为
   `default_upload_library`）；从普通个人库列表页进入、查看、读来源均 200；B 显式
   `select_library` 后新来源在两网分别 pending（`joined_via` 分别为 `direct-upload` 与
   `library`）；个人库仍可列出和读取该来源（管理/预览），两网 `source_approval.effective`
   均为 False，索引检索与材料引用都不出现它；A 先批而 B 未批时同样不可检索；最后一方批准
   后两网各自自动增量更新，均可回到同一原件（同库、同来源、同路径、同 `content_sha256`，
   各用本网一代 `file_source`）。
2. 同名不同字节与过期：同名文件以不同字节入库为独立来源，原件映射的身份、路径、版本、
   `content_sha256` 与批准不变；未标过期时原件保持原状态并继续可检索；主动 expire 后，
   `source_approval` 变为不生效，两网对旧标记的检索与引用均被拒（拒绝或整答拒收），新来源
   待审期间同样不可引用；两个独有标记（`sundial9`/`orbit31`）核对了磁盘原文件与实际引用，
   未靠文件名判断。
3. 阻塞增量写入与单项失败：替身阻塞 B 网新文档的写入期间，B 网状态仍 `ready`，旧有效文档
   可检索，未完成的新文档不可检索、引用为空并带拒绝标记；丢失插入应答后用重建的索引服务
   重试即恢复，成功上传恰好 1 份，`fake.deleted` 为空，两网 `latest_build` 停在第 1 代且
   `documents_total == documents_succeeded == 2`，4 个去重 `file_source` 无重复上传、无全量
   重建。
4. 解绑拒绝与删网模拟：`remove_library(A, 默认上传库)` 以 `default-upload-library` 拒绝且
   注册不变；仅在隔离数据库内 `DELETE FROM public.network WHERE id = A`（级联）后核对：库
   编号与 `revision` 不变、库页面仍 200、磁盘原件字节未动、B 的批准与 `source_approval`
   生效保持、B 检索仍引用同一原件；对已删网络的调用以 `network-not-found` 失败，不会解析到
   B 的数据。
5. 真实 LightRAG v1.5.8 关键路径：独立容器 `lightrag-kn-461`（镜像
   `ghcr.io/hkuds/lightrag:v1.5.8`，仅绑定 `127.0.0.1:9629`，全新挂卷），密钥经
   `LightRAGClient(key_command=...)` 读取，未打印、未写入任何文件。A 首传建库、两网批准、
   自动增量更新写入真服务并处理成功（两网各 1 份 `processed`，`documents_total ==
   documents_succeeded == 1`），真实 `/query/data` 按独有标记检索到两网的文档。隔离
   PostgreSQL 为容器 `lore-kn-pg16`（`127.0.0.1:5434`），每用例临时库/角色用后即删并断言
   无残留。

## 4. 未验项与边界

- 用户删网入口未验：本卡只在隔离数据库内模拟删除整个 A；真实删除页面归 #482 验收，本卡
  不依赖 #482。
- 浏览器（Playwright）实测未跑：页面行为经 `TestClient` 页面路由覆盖（列表进入、查看、
  上传、批准的 303 与后台自动更新）。
- 真实 LightRAG 只核了「审批到自动可检索」关键路径的单文档场景；多文档、长文与编译/问答
  模型路径不在本卡范围（既有 #437/#150 记录覆盖）。注意边界：共用同一 LightRAG 命名空间
  时，原始服务对独有标记的响应能同时查到两网的文档，这不等于产品层逐网可查——产品查询按
  各网构建核对 `file_source`，喂入对方网文档会整答拒收（`index-untrusted`）；本卡在替身与
  真服务两侧都以每网自己的 `file_source` 核对，不代表跨网检索可用。
- 两网共用同一 LightRAG 服务命名空间时，查询会因对方网文档而触发 `index-untrusted` 拒答；
  这是既有守卫的既有行为，非本卡引入，未在本卡处理。

## 5. 清理与回退

- 真 实服务用例的临时文件已删除；容器 `lightrag-kn-461` 与其全新挂卷目录在验证后停止并
  删除；临时 PostgreSQL 库/角色由用例自身清理并断言无残留。
- 回退办法：`git revert <本 PR 合并提交>`；新增文件仅测试与本记录，回退不影响产品行为。
