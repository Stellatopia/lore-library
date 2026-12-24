# 当前状态（一期集成分支）

记录日期：2026-12-23（UTC）。本页是一期 `feature/library-on-disk` 的“当前状态”入口，给最终验收和二期当起点。
机器可读的完整快照在 [`freezes/2026-12-23-6a979814.json`](freezes/2026-12-23-6a979814.json)，
人读摘要见 [`freezes/2026-12-23-6a979814.md`](freezes/2026-12-23-6a979814.md)。

以后每次固定候选时运行：

```sh
uv run python tools/freeze_snapshot.py --output-dir docs/freezes
```

脚本只读：用 git 读分支、提交、契约文件哈希，用 `gh issue list` / `gh pr list` 只读开放单和 PR，
导出指定提交的 `tests/` 收集测试数量，然后把 JSON 和摘要写进指定目录；`--from-json <文件>` 可以重读
已归档的 JSON 并重新打印摘要。上面这次快照记录了 79 个开放单、6 个开放 PR、7 份契约文件和 1880 个测试
（82 个测试文件），集成分支领先 `main` 228 个提交、`main` 领先 0 个提交。

## 分支关系

```text
main (df18a7f)
└─ feature/library-on-disk (6a97981)  领先 main 228 个提交
   ├─ minion/199-glm-25                  开放 PR #228
   ├─ minion/276-220-221-224-async-227   开放 PR #305
   ├─ minion/281-62-url                  开放 PR #314
   ├─ minion/283-task                    开放 PR #322
   └─ minion/284-task                    开放 PR #330
```

另外 `explore/bench-baseline` 的开放 PR #121 直接面向 `main`，不在集成分支下面。

## 最近合并（合入 feature/library-on-disk 的 PR）

| 合并时间（UTC） | PR | 内容 |
|---|---|---|
| 2026-12-23 22:24 | #327 | QMD 健康检查：索引状态区分可用/不可用/缺失，检索与提问带回退标记 |
| 2026-12-23 22:15 | #312 | 测试补强：repair 参数断言、content context_pages 非法值、回退测试集合名 |
| 2026-12-23 22:05 | #315 | feat(source): 解析并入库 HTML 来源 (#282) |
| 2026-12-23 21:37 | #310 | chore: 删除 _listed 与 empty_receive 死代码（#241、#226） |
| 2026-12-23 21:12 | #307 | fix: answer bad input with 4xx and whitelist acceptance node ids (#271) |
| 2026-12-23 20:52 | #306 | refactor(upload): 上传上限同名不同义两处改名（#262） |
| 2026-12-23 20:21 | #261 | 上传大小上限在接口与页面一致，页面上传分块受限读取，索引状态不误报 |
| 2026-12-23 20:17 | #303 | feat(ops): 开始真用的操作文档、启动/配置检查/备份恢复脚本 |
| 2026-12-23 20:01 | #294 | fix(versions): 全数字短提交号仍按提交读取历史版本 |
| 2026-12-23 19:53 | #275 | 收拢：把编译抽成一个共用函数，页面不再伪造请求调用它 |
| 2026-12-23 19:24 | #268 | 目标是 main 的 PR 自动跑全量，并加本机全量验收入口 |
| 2026-12-23 19:11 | #274 | test: keep probing while the service answers 503 during its startup (anchor #199) |
| 2026-12-23 19:09 | #264 | 按编号取单份来源、回查引用、版本操作不再每次扫全库 |
| 2026-12-23 18:47 | #263 | 页面自动化第一批：Playwright 主流程场景（建库到点出处） |
| 2026-12-23 18:42 | #260 | test: admin authority over the loopback, for a local PostgreSQL container (anchor #199) |

## 已知未修的问题

以下是快照时仍开放、且已经定位到的缺陷单；完整开放单（79 个）见快照 JSON。

- [#309](https://github.com/Stellatopia/lore-library/issues/309)（bug）：`page_count` 被手工改坏时 `source_body` 仍可能 500。
- [#320](https://github.com/Stellatopia/lore-library/issues/320)（bug）：HTML 正文中的 Markdown 特殊字符未转义。
- [#302](https://github.com/Stellatopia/lore-library/issues/302)（ready）：编译的写作输出 relation 校验不过，GLM 的 evidence 为空、脚注 key 格式错（真机 e2e 发现）。
- [#242](https://github.com/Stellatopia/lore-library/issues/242)：文件头 `textless_pages` 格式异常时接口 500。
- [#240](https://github.com/Stellatopia/lore-library/issues/240)：手工调用时 index 越界会抛 `IndexError`。
- [#239](https://github.com/Stellatopia/lore-library/issues/239)：标题缺失时总账行会写“标题“None””。
- [#233](https://github.com/Stellatopia/lore-library/issues/233)：wiki 命中缺 `filename` 时会生成空 path 的链接。
- [#218](https://github.com/Stellatopia/lore-library/issues/218)：未知 `library_id` 时新路由回 500 而非 404。
- [#328](https://github.com/Stellatopia/lore-library/issues/328)：QMD 不可用时 `index_missing` 可如实标出。
