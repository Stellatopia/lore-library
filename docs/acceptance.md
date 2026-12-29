# 发布候选最终验收清单与记录模板

本页是发布候选合入 `main` 的最终验收清单和记录模板，同时适用于一期源分支 `feature/library-on-disk` 和二期源分支 `feature/knowledge-network`。只有这两条同仓库分支指向 `main` 的 PR 才是允许的发布候选；记录和快照必须写明实际源分支，不能把一期结果标成二期，也不能拿一期报告代替二期（或反之）。它规定要核什么、怎么核、留下什么证据；**写成本页或交付本页不代表验收已经执行或通过**。

- 实际最终验收由主控在最终窗口另行组织，Issue #288 保留到最终验收完成。模板交付不算验收完成。
- 通过后只提交发布建议；合并需要另外的授权，不得自批自合，未经独立会话按工单复核不关单。
- 候选变化后重新核验全部必需项，不继承旧的结果。缺步骤、脏工作区或版本不符一律记为未验。

## 1. 开始前的条件与候选固定

### 1.1 前置阻断项

实际发布验收等 Issue 列表里仍适用的阻断项通过。以最终窗口时各单的实际状态为准；相关单包括 #355、#356、#198、#199、#250、#251、#252、#253、#269、#286 和 #47。#254、#280、#281 与二期不是前置。#336、#341、#348 的便利优化不要求实现。

任一阻断项仍开放或尚未进入候选时，不开始最终验收结论，也不能把已有局部结果当成整单通过。

### 1.2 固定候选

开工时先记录实际 SHA，并确认这段时间没有其他写入者。禁止改 `main`、强推或直接写入生产数据。

```sh
git fetch --no-tags origin <源分支> main
git rev-parse origin/<源分支> origin/main
gh pr view <PR号> --repo Stellatopia/lore-library \
  --json number,title,headRefOid,baseRefName,headRefName,mergeable,mergeStateStatus,mergeCommit,reviewDecision,statusCheckRollup,reviews,url
```

其中 `<源分支>` 只能是 `feature/library-on-disk`（一期）或 `feature/knowledge-network`（二期），并与 PR 的实际源分支一致。必须记下：PR 号、实际源分支的名称和 SHA、目标分支 `main` 的 SHA、PR 目标分支是 `main`，以及 PR 当前头 SHA 与源 SHA 相同。实际候选的临时合并提交在单独的脱离分支工作区里做，不推送：

```sh
git worktree add --detach /tmp/lore-acceptance-<编号> <目标 main SHA>
cd /tmp/lore-acceptance-<编号>
git -c user.name=acceptance -c user.email=acceptance@local merge --no-ff --no-edit <源分支 SHA>
git rev-parse HEAD
git status --porcelain
```

记录临时合并提交 SHA 和工作区状态；`git status --porcelain` 必须没有输出。合并冲突时停在候选固定这一步，把冲突路径交给主控，不要自行改代码。候选固定后到验收完成前不得再推送；源 SHA、目标 SHA 或临时合并提交有变化，所有项重新核验。

### 1.3 隔离、替身和版本

- 自动化检查使用仓库自带的替身（测试里的假模型、假 QMD 等）。真机项由 Mac 独立会话在获准环境执行，使用真实 GLM、真实 QMD 和真实 Chromium；不得把替身结果写成真机通过。
- 临时库根目录、运行目录、测试数据库和 Git 工作区都要隔离。库根和运行目录用仓库外、不在任何 Git 仓库里的新临时目录；测试数据库只用 `lore_library_test` 数据库和 `lore_library_test` 登录，或本机容器里的回环测试库。不得读写生产数据或共享开发库。
- 不把密钥、令牌、凭据命令的输出、真实用户资料或个人资料写进命令、文件、日志或公开记录。真实资料只放在获准环境，敏感内容留本地。
- 每项记录实际版本和端口，命令示例见下面各节。至少记录：

```sh
uv --version
uv run python --version
git --version
uv run playwright --version
shasum -a 256 "$LORE_LIBRARY_QMD_BIN"
```

并记录模型名（`LORE_LIBRARY_MODEL` 的值，不记录密钥）、QMD 路径、端口、操作系统版本和实际执行环境。

## 2. 证据归档规则

- 每次尝试一个独立归档目录，例如本机 `/tmp/lore-acceptance-<日期>-<编号>/`；不覆盖以前的尝试。归档目录和证据不提交到公开仓库；脱敏后的摘要和记录位置写进 PR 或交付记录。
- 每步保留运行编号（`run_id`）、原始计数（通过/失败/跳过数、201/415 数、文章数、引用数、关系数、token 数等）、退出码、命令、版本和原始输出；不要只写“通过”。
- 冻结快照用 `tools/freeze_snapshot.py` 归档到本次独立目录。脚本的写入文件名是“日期 + 提交前 8 位”，同一天同一提交重跑会覆盖同名文件（#335），所以写入前确认目标 JSON 和摘要不存在；被覆盖的旧归档不算有效证据。需要重新渲染已有 JSON 时用 `--from-json`。

```sh
uv run python tools/freeze_snapshot.py --output-dir <本次独立归档目录> --commit <候选提交> \
  --integration-branch <实际源分支>
uv run python tools/freeze_snapshot.py --from-json <本次归档目录>/<快照 JSON>
```

记录快照路径、JSON 的 SHA-256、候选提交、实际源分支与阶段、分支关系、契约文件哈希、开放单和 PR 数量、收集到的测试数量。`--integration-branch` 只接受 `feature/library-on-disk`（一期）或 `feature/knowledge-network`（二期），快照 JSON 和摘要会写明实际源分支及其阶段；不能沿用另一期快照或把一期结果标成二期。快照只读，不写 GitHub。

- 记录状态只用：`通过`、`失败`、`没跑`、`未到达`。“没跑”和“未到达”都是未验，不得算通过。失败时记第一个失败点和未到达的后续步骤。

## 3. 检查项

### 3.1 静态检查、隔离 PostgreSQL 迁移与黑盒、files 全量

在固定好的候选检出里运行；脚本不接受参数，`--help` 也会按用法错误退出。

```sh
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
LORELIBRARY_ACCEPTANCE_PR=<PR号> \
LORELIBRARY_ACCEPTANCE_SOURCE_SHA=<实际源分支 SHA> \
LORELIBRARY_ACCEPTANCE_TARGET_SHA=<目标 main SHA> \
python3 tools/local_acceptance.py
```

脚本不接受多余参数，且必须先绑定指定候选：它核对本仓 PR、PR 的实际源分支（只能是 `feature/library-on-disk` 或 `feature/knowledge-network`）、目标分支 `main`、固定的源/目标 SHA、`git merge-tree` 的实际临时合并结果、HEAD 的两父合并提交和干净工作区，并在全部步骤后复查候选和远端分支；缺候选或任一不符以退出码 2 拒绝，运行中变化以退出码 1 拒绝。输出中的 `候选绑定:` 必须写明实际源分支，不能把一期结果标成二期或反之。`tools/local_acceptance.py` 会按工作流执行同样的非模型步骤：`uv sync --frozen`、两项 Ruff 检查、`uv run pytest -q tests/files`，并在显式配置了测试数据库时先运行 `uv run python -m lore_library.migrate` 再运行 `tests` 全量（含隔离 PostgreSQL 的迁移和黑盒用例）。每个 pytest 阶段产生 JUnit 证据，`tools/test-selection.toml` 的 `[acceptance]` 列出的必需用例必须被收集且通过；缺少或跳过必需项即失败。运行前在当前 shell 按本机授权方式设好这三个测试数据库变量，不把它们的值写进仓库或记录：

- `LORELIBRARY_TEST_DATABASE_URL`：只指向本机回环地址、`lore_library_test` 库和 `lore_library_test` 登录。
- `LORELIBRARY_TEST_ADMIN_URL`：只指向本机 Unix socket 或本机回环地址的 `postgres` 迁移授权。
- `LORELIBRARY_TEST_CLUSTER_ID`：那个私有集群的 `pg_control_system().system_identifier`（十进制）。

脚本的输出自带验收信息，必须原样保存：

- 开头和结尾的 `候选提交: <完整 SHA>（工作区干净）` 与 `候选绑定:`（PR 号、实际源分支、源/目标/合并 SHA、合并树）；工作区不干净、SHA 不是固定候选或候选在运行中变化时记未验。
- 版本行（Python、git、uv）和实际执行项各自的返回码、pytest 收集/通过/失败/跳过数与必需项结果。
- 结尾的 `通过:`、`没跑:`、`失败:` 清单和 `退出码: <0/1/2/3>`。
- `退出码 0` 才是全部步骤都跑了并通过、必需项全部收集并通过且候选复查未变；`1` 有失败、必需项缺失/被跳过或候选在运行中变化；`2` 是配置或用例参数错误（含候选绑定不符）；`3` 表示其他步骤通过但数据库全量没跑，属于不完整，不是通过。缺必测项、pytest 有跳过必需项或没有隔离数据库回归时，记未验。

`tools/local_acceptance.py` 不调真实模型；真实模型和真实 QMD 场景在 3.2 节另跑。记录 pytest 汇总的实际数字，包括通过、失败、跳过和跳过的用例名；跳过必需项不能算通过。

修改或制作本页时的开发检查只跑下面这些，不代表候选验收：

```sh
uv run pytest -q tests/test_local_acceptance.py tests/test_freeze_snapshot.py
uv run python tools/select_tests.py origin/<实际源分支>...HEAD --run
```

CI 与独立审阅也要核对实际提交：

```sh
gh pr checks <PR号> --repo Stellatopia/lore-library
gh pr view <PR号> --repo Stellatopia/lore-library \
  --json number,headRefOid,baseRefName,headRefName,statusCheckRollup,reviews,url
```

记录每个检查项的名称、结论、运行链接和它对应的提交 SHA；CI 的提交不是固定的候选或临时合并提交时记未验。最终窗口的入口按 #253 合入后的新入口执行；#253 未合入时记录为阻断/未验，不擅自改入口。记录 CI 的完整运行和独立审阅：审阅人/独立会话、审阅日期、审阅的完整提交 SHA、发现问题及处理结果、是否有未解决意见。实现者自己批准无效。

### 3.2 真机场景：真实 GLM 自动规划、QMD、Playwright 七步和拒绝场景

真机项在 Mac 独立会话和获准环境执行，只用隔离测试资料。先准备隔离服务（示例端口 `8765`，记为实际值）：

```sh
uv sync --frozen
uv run python tools/start_local.py --check
# 按获准环境设置 LORE_LIBRARY_ROOT、LORE_LIBRARY_RUNTIME_DIR、LORE_LIBRARY_PORT、
# LORE_LIBRARY_API_URL、LORE_LIBRARY_QMD_BIN 和模型四项（见 docs/technical/start-using.md）
uv run python tools/start_local.py
```

另开终端确认配置生效（只读，不调模型）：

```sh
uv run python tools/check_config.py --port <端口>
```

记录输出里的模型、编译正文思考强度 `low`、输出上限 `16384`。确实有意配置成 `32768` 时先核实模型支持，再用 `--expect-output-limit 32768` 核对并在记录里写明原因。记录服务进程号、端口、模型名和 QMD 路径；不得回传密钥。

停服务后在另一个终端确认不再响应：

```sh
curl -sS -o /dev/null http://127.0.0.1:<端口>/openapi.json
```

#### 真实 GLM 自动规划与 QMD

在隔离库里上传资料后，通过页面“编译”或接口触发一次编译。必须确认规划（`plan` 调用）来自真实模型，不是重放脚本，也不是替身：

```sh
curl -sS -X POST "http://127.0.0.1:<端口>/v1/libraries/<库编号>/wiki/generate" \
  -H 'Content-Type: application/json' -d '{}'
curl -sS "http://127.0.0.1:<端口>/v1/runs/<run_id>"
curl -sS "http://127.0.0.1:<端口>/v1/libraries/<库编号>/index"
```

记录编译报告里的 `run_id`、`status`、`published`、`articles`、`not_accepted`、`not_covered`、`skipped`、`model`、`model_calls`、`usage`、`duration_s`、`revision`、`commit`、`failure_reason`、`failure_detail`、`index_status`、`index_error`，以及运行记录里每次调用的 `label`、`request.model`、`request.reasoning_effort`、`request.max_tokens`、`response.finish_reason`、`usage`、`error`。检查 QMD 状态为可用、已建且最新、集合属于本库，并记录实际命中数；QMD 失败、回退或索引没建不能记成 QMD 通过。

页面或接口的编译必须真实产生文章并发布；失败时记失败原因和运行编号。若只跑了下面 3.5 节的重放编译（已核计划），只能记“已核计划重放”，不能写成“真实自动规划通过”。

#### Playwright 七步

按 `e2e/README.md` 在另一个终端运行；需要真实服务、真实模型、真实 QMD 和 Chromium：

```sh
uv run playwright install chromium
uv run pytest e2e --collect-only -q
LORE_E2E_LIVE=1 LORE_E2E_BASE_URL=http://127.0.0.1:<端口> \
  uv run pytest -q e2e/test_main_path.py
```

需要时可设 `LORE_E2E_COMPILE_TIMEOUT_S`（默认 600）和 `LORE_E2E_ASK_TIMEOUT_S`（默认 300）。记录七步各自的结果：建库、上传并打开来源、编译、打开文章、检索、提问、点出处；失败时记第一个失败点、未到达步骤和临时目录 `lore-e2e-*` 里的 `steps.txt`、`failure.png`、`trace.zip`（这些目录只留本机）。成功时保存运行编号、编译报告、文章引用和检索/提问运行记录；后台无 Cookie 客户端的核对由场景自己完成，不能只记“页面点通了”。

#### 删除和超限上传场景

这两条反例场景由 #286 补入，必须用真实页面控件和独立无 Cookie 客户端核对；不能用单元测试或直接调用接口代替。运行前确认场景可被收集：

```sh
uv run pytest e2e --collect-only -q
LORE_E2E_LIVE=1 LORE_E2E_BASE_URL=http://127.0.0.1:<端口> \
  uv run pytest -q e2e
```

正常和拒绝分支都要实际跑到：

- 上传两份来源，删除确认页取消或缺少理由都不写入；确认后目标来源 404、另一份仍 200，关联文章按现有约定更新。记录删除前后库 Git 提交和文件状态。
- 合法 PDF 正好等于上传上限成功，超一字节被明确拒绝；拒绝后来源、附件和库 Git 都没有新增。记录上限值、请求体大小、响应状态和前后 Git 状态。

截至编写本页时，`feature/library-on-disk` 的 `e2e/` 只有一条七步场景，没有这两条删除和超限场景。候选缺少场景或场景未收集到时，这两项记未验，不得用旧结果或接口测试顶替。

#### 其他单库页面走查

在真机隔离服务上逐页点开并核对页面显示与后端读回一致，记录页面地址、库编号、操作和结果。至少要覆盖：

| 页面类别 | 地址与操作 | 期望和记录 |
|---|---|---|
| 管理 | `/page/libraries` 新建库、归档库列表；库页 `/page/libraries/<库编号>` 的信息和设置表单、来源列表 `/sources`、待办 `/backlog`、关系 `/relations` | 标题/描述修改后页面和后端一致；来源、待办、关系与接口读回一致 |
| 归档恢复 | 库页 `/page/libraries/<库编号>/archive` 确认归档；在 `/page/libraries` 的归档列表恢复到同一库；`/page/libraries/adopt` 的目录收养流程 | 归档后从活动列表消失、在归档列表出现且可恢复；恢复后库编号、来源和文章不变；收养确认前不写 |
| 来源与版本 | `/page/libraries/<库编号>/view?path=<路径>` 的来源页；有效期、过期、恢复、被取代/取代关系操作；删除确认页 `/sources/<来源编号>/remove` | 过期、恢复、有效期、`replaced_by`/被取代关系按预期显示在页面和接口；删除确认页取消或缺少理由不写，确认后按约定删除 |
| 历史 | `/page/libraries/<库编号>/history?path=<路径>`、`history/diff?path=<路径>&revision=<版本>`、`history/view?path=<路径>&revision=<版本>` | 提交按新的在前列出；版本内容和相邻版本差异与库 Git 中的那一版一致；已删除来源仍有历史 |
| 索引 | `/page/libraries/<库编号>/index`，执行重建 | 状态页只读；重建后显示最新和用时；QMD 不可用或缺失时如实显示，不报最新 |
| 检索与提问 | `/page/libraries/<库编号>/search`、`/page/libraries/<库编号>/ask` | 命中是真实 QMD 的新文章命中；答案引用、出处行与后端读回逐项一致；仅原始资料回退不算通过 |

相关离线用例只能作为补充核对，不能代替真机页面走查。当前分支的 `e2e/README.md` 只需七步页面；其他单库页面走查没有专用 page 自动化入口时，由独立会话人工逐页记录。

### 3.3 25 份授权样本与至少五题

使用获准环境的隔离库和 25 份授权样本；样本只放本机，不提交到仓库。逐份通过上传接口核对状态码，并把每份文件名（或本地脱敏编号）、状态码和响应 `detail` 记入记录：

```sh
curl -sS -o <本次归档>/upload-<序号>.json -w '%{http_code}\n' \
  -X POST "http://127.0.0.1:<端口>/v1/libraries/<库编号>/sources?filename=<URL编码后的文件名>" \
  -H 'Content-Type: application/octet-stream' --data-binary @<样本路径>
```

预期和核对规则：

- 25 份逐份核对，结果必须是 24 个 `201`、指定的那个不支持样本为 `415`，其他状态码一律记失败/未验；明细里要能看到是哪一份 415 和 `detail`。
- #199 曾记录 23 个 201、2 个 415，那是旧运行；不能沿用，也不能把预期改成 24 个以外的分布。出现偏差时停在该项并交主控，不要改样本或调预期。
- 真实编译后用真实自动规划产物回答至少 5 道题，记录每题的题目、答案、`run_id`、`references`（`evidence_id`、`library_id`、`source_id`、`path`、`start_line`、`end_line`、`text`）、模型调用次数和用量。逐条核对每个引用在原文对应行确实存在，且足以支持答案；记下人工判定“答对/答错”和原文行对照。答错、引用找不到原文、只靠合成结果或被截断的答案不能算通过。
- 若这次只跑了已核计划重放（见下），要单独写明“重放”，不能记成真实自动规划通过。

### 3.4 双库 API、独立客户端与用户试用

在隔离服务里建两个库（A、B），各上传一份同名但内容不同的来源，并用有效期/替代关系准备证据。过期或标记被取代用 `POST /v1/libraries/<库编号>/sources/<来源编号>/expire`，请求体可带 `valid_until`、`reason`、`replaced_by`（另一个现行来源编号）；改有效期用 `PATCH /v1/libraries/<库编号>/sources/<来源编号>`（`valid_from`/`valid_until`/`reason`）。然后用 API 核对传给回答模型的材料是否准确，不能只看最终答案：

```sh
curl -sS -X POST "http://127.0.0.1:<端口>/v1/ask" \
  -H 'Content-Type: application/json' \
  -d '{"question":"<问题>","library_ids":["<库A编号>","<库B编号>"]}'
curl -sS "http://127.0.0.1:<端口>/v1/runs/<run_id>"
```

逐项核对并记录：

- 两个库的同名来源没有合并：`references` 和运行记录 `evidence` 都带各自的 `library_id`、`source_id`、`path`；两库相同片段各自占独立编号。
- 片段、来源、行号准确：查看 `GET /v1/runs/<run_id>` 的 `calls[].request.prompt` 中 `[E<n>]` 头，以及返回的 `references` 和运行记录 `evidence`。prompt 头里核对 `库：`、`来源：`、`文件：`、`编号：`、起止行、`状态：`和文本片段；`references` 里核对 `library_id`、`source_id`、`path`、`title`、`status`、`start_line`、`end_line`、`file_line_start`、`text`、`content_sha256`；与原文读回逐项一致。
- 有效期和替代关系准确传给回答模型：在 prompt 的 `[E<n>]` 头里核对 `从 … 起`、`有效到 …`、`原因：`、`取代它的是：`/`它取代的是：` 等文字，并和 `GET /v1/runs/<run_id>` 的记录、来源 front matter 对照。过期或被取代的来源不能被写成现行规定。记录实际看到的字段原文（脱敏）。
- 独立客户端：用不带浏览器 Cookie 的另一个客户端上传一次，再让另一个客户端读回 `GET /v1/libraries/<库编号>/sources/<来源编号>`、`/content` 或运行记录；页面再核对来源和文章属于同一个库、同一个来源，不串库。记录两个客户端的用途和读回的 `library_id`、`source_id`、`path`。
- 外部应用实际接入另记：记录应用名/版本、接入地址、调用结果和日期，单独列在验收记录中；不能拿浏览器或 curl 当作外部应用接入的证明。
- 用户在获准环境试用并确认：由用户在获准环境用自己的真实流程试用，记录日期、环境（不含敏感信息）、试用范围和用户确认结论；敏感内容留本地。只用合成结果或由实现者代为确认不算通过。

双库接口的字段和示例见 `docs/technical/cross-library-search-and-ask.md`；离线回归可补跑 `uv run pytest -q tests/files/test_cross_library.py`，但不算真机或用户确认。

### 3.5 编译机器核对、模型调用档案与排障

#### 一次编译的机器核对（吸收 #287）

不新增运行器，直接用编译报告、运行记录、库 Git 和现有引文核对接口核对一次编译。用 `run_id` 保存报告并读取运行记录：

```sh
curl -sS "http://127.0.0.1:<端口>/v1/runs/<run_id>"
git -C <库目录> log --oneline -n 10
git -C <库目录> show --stat <编译提交>
curl -sS -X POST "http://127.0.0.1:<端口>/v1/libraries/<库编号>/citations/verify" \
  -H 'Content-Type: application/json' \
  -d '{"path":"<来源路径>","start_line":<起始行>,"end_line":<结束行>,"quote":"<引用原文>"}'
```

逐项核对并记录数字：

1. 本轮新增/更新了哪些文章（对照 `report.commit` 与库 Git 提交、`report.articles`/`not_accepted`），每篇的标题和 slug 与实际文件一致。
2. 每篇文章引用的来源存在，引用行号在原文范围内，引用校验返回 `ok: true` 或报告里没有拒收项；失败的引用要写出哪篇哪一条。
3. 发布状态与报告一致：`published: true` 时 `status`、提交、revision 与库 Git 和文件相符；`published: false` 时没有半篇文章发布。
4. `lore/relations.jsonl`（或页面 `/page/libraries/<库编号>/relations`）里本轮新增的关系指向存在的来源和文章；无依据或悬空的关系要记出。

任何一项不符就记失败，不在记录里改数字。

#### 模型调用档案与排障（吸收 #292）

每次模型调用的记录在 `GET /v1/runs/<run_id>` 的 `calls[]` 里：`label`、`outcome`、`request.model`、`request.reasoning_effort`、`request.max_tokens`、`response.finish_reason`、`usage`、`error`、`reasoning_chars`、`elapsed_ms`、`attempts`、`attempt_log`。报告里的 `model_calls`、`usage` 和 `failure_reason`/`failure_detail` 与运行记录对照。一次写作和它触发的修复用标签配对：`write:<slug>` 与 `write:<slug>:repair`；计划和提问各有 `plan`/`plan:retry`、`ask`/`ask:retry`。记录调用次数、用量和配对关系，不能只靠调用顺序猜。

排障时按现象查看：

| 现象 | 先看哪里 | 常见原因/关联 |
|---|---|---|
| 计划解析失败 | 编译报告 `failure_reason: compile-plan-invalid`、`errors[]`（如 `articles[i].sources` 的 `input-too-large`、`source-not-found`）、`failure_detail`；运行记录 `calls` 中 `plan`/`plan:retry` 的 `response.content`、`finish_reason` | 模型抄错来源路径、单篇来源合计超过字符上限、返回不是合法 JSON；见 #199、#198 |
| 写作为空/没有可用文章 | 报告 `not_accepted[]` 的 `errors`/`attempts`；对应 `write:<slug>`（及 `:repair`）的 `response.content` 是否为空、`error`/`finish_reason` | 模型返回空内容、标题/摘要为空、输出不合法；见 #302、#356 |
| 截断 | 运行记录 `response.finish_reason`、`response.usage`，请求的 `request.max_tokens`；报告 `failure_reason`（如 `runtime-failed`、`model-input-too-large`）和 `failure_detail` | 思考占满输出上限、正文长度超上限或输入上下文超限；确认是否显式配置了输出上限，不要靠改预期或反复重跑掩盖 |
| 路径不存在/来源不存在 | 计划报告 `errors[]` 的 `source-not-found`、`source-outside-raw`；引用校验返回的 `source_not_found`；库 Git 中实际 `raw/` 路径 | 模型把来源路径写错、路径不在 raw/ 下、来源已移动或未被扫描；见 #199 |
| 引用校验失败 | 报告 `not_accepted[].errors` 或 `errors` 的引用相关项；`citations/verify` 返回的 `code`（如 `quote_not_found`、`line_range_out_of_bounds`、`content_hash_mismatch`）和 `detail` | 引用行号或原文不一致、引用超出原文范围、来源内容变化；见 #356、#302 |

#### 已核计划的重放（吸收 #272，仅用于区分 #199）

重放工具 `scripts/e2e/replay_compile.py` 和 `scripts/e2e-smoke.sh` 目前只在开放 PR #228 的分支 `minion/199-glm-25`，不在 `feature/library-on-disk`；截至编写本页时不能把它们当作本候选已存在的命令。合入后按 #228 的实际文件用法执行（以合入版本为准）；当前只能记录为未提供/未验。

计划文件的产生和登记要求：从一次真实编译失败留下的运行记录里取 `label` 为 `plan` 的原文，人工核对文章路径、slug、来源路径、单篇上限（默认 80000 字符）和 JSON 合法性后保存；登记计划文件名、SHA-256、来源 `run_id`/候选提交、核对人和核对日期。重放调用只替换规划这一步，其余写正文和发布走真实模型；生成目录保存报告和运行记录。结果只记“已核计划重放”，不得写成“真实自动规划通过”；无论成功失败都要记录候选、`run_id`、用量、模型调用次数和原始失败，失败时不得自行换模型或反复重跑直到成功。

### 3.6 备份与恢复

在隔离服务停止后备份一个库并恢复到新的空库根，验证数据完整。备份和恢复脚本在服务运行时拒绝执行：

```sh
# 停服务后执行；<库根> 和 <运行目录> 用本次隔离目录
uv run python tools/backup_library.py backup --library <库名> --to <本次归档>/<库名>-backup.tar.gz \
  --root <库根> --runtime-dir <运行目录>
uv run python tools/backup_library.py restore --from <本次归档>/<库名>-backup.tar.gz \
  --root <新库根> --runtime-dir <新运行目录>
```

记录备份文件路径、SHA-256、目标目录、恢复后的库编号、来源数、文章数、历史提交和运行记录数；确认恢复后库能被服务列出并读到同样的原文。手工整库复制的办法见 `docs/technical/start-using.md` 第 6 节。

## 4. 记录模板（复制到本次独立归档，脱敏后引用）

### A. 候选与版本

| 项 | 值 |
|---|---|
| 尝试编号与日期 | `<编号 / 日期>` |
| PR 号与源/目标分支 | `<PR号>` / `<实际源分支：feature/library-on-disk 或 feature/knowledge-network>` → `main` |
| 源 SHA / 目标 SHA | `<40 位 SHA>` / `<40 位 SHA>` |
| 临时合并提交 SHA | `<40 位 SHA>` |
| 工作区状态 | `git status --porcelain`：`<空 / 输出>` |
| 候选是否在验收期间变化 | `<否 / 是及变化>` |
| 执行环境 | `<Mac / 独立会话名 / OS 版本 / 端口>` |
| 版本 | `Python <版本>`、`uv <版本>`、`git <版本>`、Playwright `<版本>`、模型 `<模型名>`、QMD `<路径 + SHA-256>` |
| 证据归档（本地） | `<目录>`；敏感资料 `<留在本地，不列入>` |

### B. 步骤结果

状态只填 `通过` / `失败` / `没跑` / `未到达`；`没跑` 和 `未到达` 都按未验计。

| # | 步骤 | 命令与版本 | 期望 | 实际（运行编号/原始计数） | 结果 | 证据（脱敏位置） | 未验原因/第一个失败点 |
|---|---|---|---|---|---|---|---|
| 1 | 候选固定与干净工作区 | `git rev-parse`、`git status --porcelain`、`gh pr view` | 源/目标/合并 SHA 与干净状态固定 | `<SHA、状态>` |  |  |  |
| 2 | 冻结快照独立归档 | `tools/freeze_snapshot.py --output-dir` | JSON/摘要新写入未覆盖 | `<路径、SHA、数量>` |  |  |  |
| 3 | 依赖与静态检查 | `uv sync --frozen`、`ruff check .`、`ruff format --check .` | 全部通过 | `<退出码/输出>` |  |  |  |
| 4 | 本地全量入口（隔离 DB 迁移、黑盒、files 全量） | `python3 tools/local_acceptance.py` | 退出码 0，候选提交一致、工作区干净，必需项无跳过 | `<退出码、通过/没跑/失败、pytest 数>` |  |  |  |
| 5 | CI 与独立审阅 | `gh pr checks`、`gh pr view` | 检查对应固定提交且通过；独立审阅不留阻断意见 | `<运行链接、审阅人、日期、提交>` |  |  |  |
| 6 | 真机启动与配置生效 | `tools/start_local.py --check`、`tools/check_config.py` | 隔离目录、回环地址；模型、low、16384（或注明并核 32768） | `<端口、输出>` |  |  |  |
| 7 | 真实 GLM 自动规划编译与 QMD | `POST .../wiki/generate`、`GET /v1/runs/<run_id>`、`GET .../index` | 真实模型规划、文章发布、QMD 可用且最新 | `<run_id、文章数、调用数、用量、命中数>` |  |  |  |
| 8 | Playwright 七步 | `LORE_E2E_LIVE=1 ... pytest -q e2e/test_main_path.py` | 七步依次通过 | `<run_id、步骤结果、证据>` |  |  |  |
| 9 | 删除场景（页面） | `LORE_E2E_LIVE=1 ... pytest -q e2e` | 取消/缺理由不写；确认后目标 404、另一份 200、关联文章更新 | `<步骤结果、前后 Git 状态>` |  |  |  |
| 10 | 超限上传场景（页面） | `LORE_E2E_LIVE=1 ... pytest -q e2e` | 正好上限成功；超一字节拒绝且来源/附件/Git 无新增 | `<上限、请求大小、状态、前后 Git>` |  |  |  |
| 11 | 单库页面走查 | 3.2 节各页面地址 | 管理、历史、版本、归档恢复、索引及其他页面与后端一致 | `<逐页结果>` |  |  |  |
| 12 | 25 份授权样本上传 | 3.3 节上传命令 | 24 个 201，指定不支持样本 415 | `<总/201/415/其他、逐份明细>` |  |  |  |
| 13 | 至少五题答对并逐条核原文 | 真实自动规划产物 + `GET /v1/runs/<run_id>` | 至少 5 题答对，每个引用逐行核对原文 | `<题数/答对数、逐题记录>` |  |  |  |
| 14 | 已核计划重放（如执行） | #228 合入后的重放工具；计划 SHA 与登记 | 只替换规划，结果单列，不算自动规划 | `<run_id、状态、用量、失败>` |  |  |  |
| 15 | 双库 API 材料与独立客户端 | `POST /v1/ask`、`GET /v1/runs/<run_id>`、页面同库核对 | 片段/来源/有效期/替代关系准确传给模型；上传和读取不串库 | `<库/SHA/字段原文/页面结果>` |  |  |  |
| 16 | 外部应用实际接入 | 另记客户端名/版本/地址/结果 | 单独记录，不替代其他项 | `<记录位置>` |  |  |  |
| 17 | 用户在获准环境试用并确认 | 用户真实试用 | 真实流程确认，非合成结果替代 | `<日期、环境、范围、结论>` |  |  |  |
| 18 | 编译机器核对 | `GET /v1/runs/<run_id>`、Git、`citations/verify`、关系文件 | 文章/引用/发布状态/关系逐项一致 | `<文章数、引用数、关系数、失败项>` |  |  |  |
| 19 | 备份与恢复（隔离） | `tools/backup_library.py backup/restore` | 恢复后库编号、来源、文章、历史、运行记录完整 | `<SHA、数量、结果>` |  |  |  |

### C. 25 份样本与问题明细

| 项 | 记录 |
|---|---|
| 样本清单（本地脱敏编号/文件名） | `<共 25，逐份列出>` |
| 上传结果 | `<201 数、415 数、其他状态及 detail>` |
| 指定不支持样本 | `<编号、415 detail>` |
| 逐题核对（至少 5 题） | `<题号、问题、答案、run_id、引用列表、原文行核对结果、对错判定>` |

### D. 模型调用与修复配对

| 调用 | label | 模型/强度/输出上限 | finish_reason | usage（输入/输出/思考） | 结果/错误 | 配对的修复调用 |
|---|---|---|---|---|---|---|
| 1 | `<plan / plan:retry>` | `<...>` | `<...>` | `<...>` | `<...>` | `<无 / 对应行>` |
| 2 | `<write:<slug>>` | `<...>` | `<...>` | `<...>` | `<...>` | `<write:<slug>:repair / 无>` |

### E. 结论与回退

| 项 | 值 |
|---|---|
| 发布建议 | `<通过 / 不通过 / 未完成>`（只有全部必需项通过且无未验才可写通过） |
| 未验/失败项清单 | `<逐项写原因与阻断单>` |
| 发布建议位置 | `<PR 评论 / 独立归档路径>` |
| 合并授权 | 另行取得，不在本记录里视为已授权 |
| 回退办法 | `git revert <提交 SHA>`（按实际提交填写） |
| 独立复核 | `<复核会话/人、日期、提交 SHA、结论、未解决意见>` |
| Issue #288 状态 | 保持开放到最终验收和复核完成；不得自批自合 |
