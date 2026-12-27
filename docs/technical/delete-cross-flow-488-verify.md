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

A 的查询进行到共享索引返回结果时，查询钩子调用服务层删除 A。数据库提交后，测试单独调用索引层 `cleanup_deleted_network`，经 HTTP 向 LightRAG 替身请求删除旧副本。

- 在途结果不可再用：删除发生在共享索引应答之后、成员资格复核之前，该次 `materials` 以 `network-not-found` 结束，结果从未送达模型。
- 阻塞期间，替身对 DELETE 实际返回 `busy`。在 A 的一份副本正核验远端身份时，B 的查询完成并命中自己的原件摘要。清理返回 4 个 `failed`，逐项错误含 `busy`；待清表保留 A 的 4 个文档 ID，每行的 `cleanup_error` 均含 `busy`。替身实际删除清单为空，A 的副本全部仍在。等待重试时，B 再次查到原出处。
- 同名重建：新 id、新远端命名；新网查询成立，被删网的旧远端副本在复核中以 `mapping-missing` 拒绝，剩余网自己的副本同样不被借用。
- 以旧 ID 调用 `get_network`、`list_mappings`、`locate` 和再次 `delete_network` 均被拒绝，陈旧删除请求不影响同名新网。
- 解除 busy 后对旧 ID 重试，4 个原待清项均返回 `deleted`，待清表清空。替身实际删除的文档 ID 集合恰好等于 A 的旧副本。B 与同名新网仍可查询，两网剩余 raw 文档去索引头后与个人库原件逐字节一致，SHA-256 与构建记录一致。

在首版 `e2fb489` 上复跑同一探针，阻塞窗口中没有收到 busy 应答，4 行待清错误均为空。仅在解除阻塞后观察到 4 次成功删除。首返用例增加对忙时调用、逐项错误和实际删除清单的核对。

## 命令与结果

```
# LORELIBRARY_TEST_ADMIN_URL 指向专用的隔离测试 PostgreSQL。
python -m pytest -q -n 0 \
  tests/network/test_membership.py tests/network/test_admission.py tests/network/test_rebuild.py \
  tests/network/test_query.py tests/network/test_pages.py tests/network/test_home.py \
  tests/network/test_delete_cross_flow.py tests/test_select_tests.py
```

结果见对应 PR 描述（本文件只记录结论）：上述集合全部通过，`ruff check` 与 `ruff format --check` 通过，选测不变量 `tests/test_select_tests.py::test_the_repository_map_covers_the_tree_and_names_existing_tests` 通过。

## 验证边界

- 用例复用既有依赖。PostgreSQL 临时库和角色随用例创建、回收；页面由 TestClient 调用。远端删除记录来自本地 HTTP 替身。真实浏览器和专用 LightRAG v1.5.8 实例上的删网与恢复仍待验收。
