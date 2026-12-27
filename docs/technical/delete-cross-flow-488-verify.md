# 删网跨流程联验记录（#488）

在候选版本 `feature/knowledge-network-delete` 分支 `kn/488-delete-cross-flow-verify` 上，用新增合成测试补齐删除知识网的跨流程证明：删除一个知识网不带走个人库原件、不卡审批、不影响其他知识网，且远端清理只删自己的索引副本。全部使用隔离临时 PostgreSQL、真实 `files` 临时存储和本地 LightRAG/模型替身，不触碰真实服务与真实数据。

## 新增测试

`tests/network/test_delete_cross_flow.py`，两个用例，并已在 `tools/test-selection.toml` 登记（映射 `lore_library/network/`）。

### 用例一：`test_delete_candidate_spares_originals_and_every_state_of_the_survivors`

候选网走完整流程（共享库 a、上传并批准新来源、自有默认上传库含一条仍在待审的直传件、建索引、查询出带出处材料）后删除，分别覆盖剩余网的四种状态（已批、未批、零关联、已拒绝）：

- 原件：三座库的提交版本（revision）、来源清单、字节与 SHA-256 删除前后逐一相同；默认上传库降级为普通个人库后原件仍在。
- 待审件：删除时随最后解除关联释放到个人库，之后新网选入该库时该件以"已批准"出现（与删除确认页的说明一致），从未进入任何索引。
- 已批剩余网：成员、映射、摘要与查询全部保留，查询仍从库乙出处命中。
- 未批剩余网：待审映射保持 pending，未被删除激活。
- 零关联剩余网：原样存在，无成员无映射。
- 已拒绝剩余网：拒绝记录连同拒绝网与理由保留，被拒件不进任何索引，原件留在个人库。
- 三层证据分开：页面 404（`network-not-found`）、服务层旧 id 一律拒绝、远端恰好删除候选网自己的 5 个副本（3 raw + Wiki + 关系），其余网络的远端副本原样。

### 用例二：`test_blocked_cleanup_survives_a_same_named_rebuild_and_the_retry_keeps_only_live_copies`

远端持续应答 busy 阻塞清理，删除在另一网的一次在途查询中途提交：

- 在途结果不可再用：删除发生在共享索引应答之后、成员资格复核之前，该次 `materials` 以 `network-not-found` 结束，结果从未送达模型。
- 阻塞期间：待清理清单记录全部副本，远端文档原样；剩余网全程可查询。
- 同名重建：新 id、新远端命名；新网查询成立，被删网的旧远端副本在复核中以 `mapping-missing` 拒绝，剩余网自己的副本同样不被借用。
- 旧 id 全面失效：`get_network`/`list_mappings`/`locate`/再次 `delete_network` 均拒绝，旧审批无从引用；陈旧删除请求动不到同名新网。
- 重试清理：恰好删除被删网的全部副本；之后逐份核对剩余远端文档——每个 raw 文档去索引头后与个人库原件逐字节一致、SHA-256 与构建记录一致（Wiki/关系为编译件，另行存在）；查询不再返回被删网的任何名字。

## 命令与结果

```
PYTHONPATH=<本树> LORELIBRARY_TEST_ADMIN_URL='postgresql://postgres@127.0.0.1:5434/postgres' \
  <venv>/python -m pytest -q -o addopts="" \
  tests/network/test_membership.py tests/network/test_admission.py tests/network/test_rebuild.py \
  tests/network/test_query.py tests/network/test_pages.py tests/network/test_home.py \
  tests/network/test_delete_cross_flow.py tests/test_select_tests.py
```

结果见对应 PR 描述（本文件只记录结论）：上述集合全部通过，`ruff check` 与 `ruff format --check` 通过，选测不变量 `tests/test_select_tests.py::test_the_repository_map_covers_the_tree_and_names_existing_tests` 通过。

## 环境说明（内部）

- 指定的 `lore-library/.venv` 缺 `pypdf` 且无 `pytest-xdist`，未下载任何依赖；改用本机既有 `lore-local/.venv`（同样只读复用），测试以 `-o addopts=""` 串行运行（与 `-n 0` 等价）。
- 未运行真实 LightRAG、真实模型或任何真实服务；全部替身与隔离临时 PG，测试自建自清临时库与角色。
