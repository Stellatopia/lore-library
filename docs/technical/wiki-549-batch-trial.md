# #549 Wiki 整批审批联验

验证基线为 `feature/knowledge-network-wiki-approval@bf4cb079e3a09475e9f0c2fc8d1299a0034e2bf0`。其中 #539、#540、#546、#548 的合入提交分别为 `2384028`、`4674340`、`28ec556`、`bf4cb07`。本卡只增加联验和记录。正式验收仍需在同一候选上用专用 LightRAG 与获准模型复跑。[工单](https://github.com/Stellatopia/lore-library/issues/549) · [父 Feature](https://github.com/Stellatopia/lore-library/issues/534)

## 环境和观察点

使用 Python 3.12.16、pytest 9.2.0、PostgreSQL 16.16、独立临时库和角色。TestClient 经过产品页面与 JSON HTTP 路由，编译器自行生成候选、Git 提交和关系文件。模型提供固定的计划及文章回答。个人搜索使用读取已登记目录的 QMD 替身。LightRAG 客户端连接回环 HTTP 替身，可以计数、保留文档、按文档返回指定候选、模拟丢回执及呈现合成图谱。问答服务仍须自行核验材料、引文及网络归属。

原始资料为两份三行 Markdown，行 3 分别为 `alpha1 appears here.` 和 `Violet reflects amber.`。未关联网时先检索第一份原文，再经生成接口正式发布一篇旧文章。加入 A、B 后，在两个网建立可查询的旧版索引。再次调用同一生成接口，这次改写旧文章并新增七篇。仅第八篇依赖第二份资料，且有一条指向旧文章的链接。以 `OLD549`、`NEW549` 区分正式旧版与候选。每个用例重建独立起点。[联验用例](../../tests/network/test_wiki_batch_flow.py)

## 脱敏实测结果

先在上述基线串行执行卡定回归，522 项通过，零失败、零跳过，耗时 19 分 47 秒。其中编译 124 项，网络 398 项。随后运行新增联验 5 项，均通过，耗时 43 秒。两次运行各有一条已有的 TestClient 弃用提示。测试结束时，专属 PG 中新增数据库和角色的剩余数量均为 0。Ruff 检查及 240 个文件的格式检查通过。

| 步骤 | 从实际入口核对的结果 |
| --- | --- |
| 编译、归集与预览 | 原文先可检索，无关联网时旧文章直接发布。关联 A/B 后，一次主动编译生成 8 篇的同一版本；每网仅 1 条待办。逐篇预览第八篇时仍显示整批 8 篇，引用指向第二份原文的确切版本。 |
| A 页面批准，B 尚未决定 | 发布 0 篇，Git 头和 HTTP 投递数均未变化。正式目录、旧文章反链、关系文件、个人检索及两网图谱均隔离候选。在 A/B 分别召回旧文章，回读两次旧版引用。 |
| B 通过通用 API 批准 | 一次 Git 提交发布 8 篇。正式目录、反链、关系出现新内容，旧版专属词从检索和图谱消失。在 A/B 对 8 篇分别提供对应的底层候选，共 16 次核对引用路径、来源 ID、版本、第 3 行与原文 SHA-256。 |
| 单网丢回执及重试 | A/B 各接收 8 篇 Wiki 和 1 份关系，共 18 次 HTTP 接收。A 的回执丢失，B 完成。页面重试 A 和重放末票后，新增接收 0 次，Git 头不变。两网生成代次与各 2 份原文的远端 ID 保持一致。独立 C 网的图谱仍显示自己的原文，向 C 返回 A 的底层候选时无有效引文。 |
| A 通用 API 批准，B 页面拒绝 | 两种旧版对照均发布 0 篇、没有新增投递；API 读回原拒绝原因。旧版依据有效时仍可查，先让旧依据过期再拒绝时，旧版仍无命中。 |
| 单项引用失效 | 仅第八篇所依赖的原文在末票前过期。末票返回 HTTP 409；7 篇引用仍有效也未部分发布。正式 Git 头、投递数不变，有效旧版仍可查。 |
| 最后一个网退出 | A 退出时仍待 B，Git 头不变；B 退出后整批按普通库规则一次发布。原 A/B 均未收到新增文档。 |

上述 HTTP 次数由本机 LightRAG 替身记录。逐篇回源使用指定的底层候选，证明应用对引用的核验；真实引擎能否自行召回这些候选仍待实测。

## 空环境复跑

从待验提交的干净工作树运行。依赖按锁文件准备，可通过 `UV_PROJECT_ENVIRONMENT` 指向与该锁文件相符的现有环境。本次使用已有的 `postgres:16` 镜像，下例只发布随机回环端口，数据卷在内存中。凭据只用于本次临时实例。每个数据库用例另建并回收自己的测试库和角色。

```sh
set -eu
scratch=$(mktemp -d)
chmod 700 "$scratch"
openssl rand -hex 24 > "$scratch/password"
pg=$(docker run --rm -d --pull=never --publish 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql/data:rw,size=320m \
  --mount "type=bind,src=$scratch/password,dst=/run/pg-password,readonly" \
  -e POSTGRES_PASSWORD_FILE=/run/pg-password postgres:16 \
  -c shared_buffers=16MB -c max_wal_size=96MB -c min_wal_size=32MB)
trap 'docker stop "$pg" >/dev/null; rm -f "$scratch/password"; rmdir "$scratch"' EXIT
until docker exec "$pg" pg_isready -qh 127.0.0.1; do sleep 1; done
port=$(docker port "$pg" 5432/tcp | cut -d: -f2)
export LORELIBRARY_TEST_ADMIN_URL="host=127.0.0.1 port=$port user=postgres password=$(cat "$scratch/password")"
export PYTEST_ADDOPTS="-p no:cacheprovider -o tmp_path_retention_policy=none"
uv run --frozen pytest -q -n 0 tests/files/test_wiki_generate.py tests/network --junitxml=/tmp/wiki-549-regression.xml
uv run --frozen pytest -q -n 0 tests/network/test_wiki_batch_flow.py --junitxml=/tmp/wiki-549-flow.xml
```

## 真实服务待验

开工时本机可用空间 4.4 GiB。专用 LightRAG 的实际分块、抽取、向量召回、图谱更新与故障恢复，以及获准模型生成和回答的行为仍待验证。复跑时需在相同提交对比 A/B 投票前后和失败恢复后的远端文档、原始候选、问答输入、引文、图谱与关系，核对两个网络的生成代次、原文文档 ID 和投递次数。[#437 编译实测方法](lightrag-437-wiki-approval.md) · [#466 分层核对方法](lightrag-466-single-source-delete.md)

撤销本次验证提交即可回退，无产品或数据迁移。
