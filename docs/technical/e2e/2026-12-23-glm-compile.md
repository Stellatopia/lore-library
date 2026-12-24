# 2026-12-23 GLM 编译冒烟（Issue #199）

本机用 GLM 对测试来源建库、上传、编译、提问的记录。结论先说：

**编译 3 次都失败，没有发布文章，所以提问没有跑。** 三次各停在不同的地方，原因和数字见下面每一节。三次里没有一次是程序报错或堆栈，都是模型没有满足编译的某一条规则，或是输出被截断。

- 第 1 次：列计划时 3 篇文章的来源加起来超过 80000 字符。提示词没告诉模型这条规则 → 本记录所在的 PR 小修了提示词。
- 第 2 次：计划通过（16 篇），写第 1 篇时默认的思考强度把 16000 的输出上限全部用来思考，正文 0 字，被截断。
- 第 3 次（思考强度 low）：列计划时模型把一份来源的路径抄错了（差几个字符），计划被拒。

第 2、3 次的两个问题不是提示词的问题，是模型配置和“模型抄路径不准”的问题，都留给别的单，见「留给别的单的事」。

## 环境

| 项 | 值 |
|---|---|
| 机器 | Kover 的 Mac |
| 模型 | `glm-5.4`（环境文件里配的；三次报告的 `model` 字段都是它） |
| 服务 | `~/.local/share/stellatopia/e2e/start-local.sh` 同样的做法起的，端口 8000，隔离的试玩库 |
| 库 | `e2e-glm`，`config.md` 的 `## Scope` 手写成两类材料的说明（财报分析、AI agent 运行框架），在库目录提交了一次（`config: scope`） |
| 思考强度 | 第 1、2 次没配（模型的默认值）；第 3 次 `LORE_LIBRARY_MODEL_VARIANT=low`，只加在启动的命令里，环境文件没有改 |
| 输出上限 | 三次都是程序默认的 16000 |

提交号：

| 次数 | 服务跑的提交 | 说明 |
|---|---|---|
| 1 | `04084ee` | `origin/feature/library-on-disk` 当时的最新提交（`start-local.sh status` 打印的） |
| 2、3 | `33dddd7` | 本 PR 的分支，含提示词小修，已并入 `04084ee` |

第 2、3 次按 Issue 里「要在改了提示词的代码上重跑」的做法：停掉启动脚本起的服务，在启动用的检出里检出本分支的提交，`uv sync`，照启动脚本 `load_env` 的做法加载环境文件（不打印任何变量）后 `uv run python -m lore_library`。

## 上传

逐个走接口上传，25 份：**23 个 201，2 个 415**。Issue 预期的是 24 个 201、1 个 415，多出来的一个在下面。

| 编号 | 文件 | 状态码 |
|---|---|---|
| F01 | 财政部-企业会计准则第30号-财务报表列报-2014.md | 201 |
| F02 | 财政部-企业会计准则第30号-财务报表列报-2026.md | 201 |
| F03 | 财政部-企业会计准则第31号-现金流量表.md | 201 |
| F04 | 财政部-企业会计准则-基本准则.md | 201 |
| F05 | 证监会-年度报告的内容与格式准则第2号-2021.pdf | 201 |
| F06 | 证监会-年度报告的内容与格式准则第2号-2025.pdf | 201 |
| F07 | SEC-Beginners-Guide-to-Financial-Statements.md | 201 |
| F08 | OpenStax-Principles-of-Finance-6-6-Profitability-Ratios-and-DuPont.md | 201 |
| F09 | OpenStax-Principles-of-Finance-6-3-Liquidity-Ratios.md | 201 |
| F10 | OpenStax-Principles-of-Finance-6-2-Operating-Efficiency-Ratios.md | 201 |
| F12 | 证监会-年度报告准则第2号-2025年修订说明.pdf | 415 |
| F13 | FASB-CON8-Chapter-8-Notes-to-Financial-Statements.pdf | 415 |
| H01 | Anthropic-Building-Effective-Agents.md | 201 |
| H02 | Anthropic-Effective-Context-Engineering-for-AI-Agents.md | 201 |
| H03 | Claude-Code-Docs-How-Claude-Code-Works.md | 201 |
| H04 | Claude-Code-Docs-Sub-Agents.md | 201 |
| H05 | Claude-Code-Docs-Permissions.md | 201 |
| H06 | OpenAI-A-Practical-Guide-to-Building-Agents.pdf | 201 |
| H07 | OpenAI-Agents-SDK-Docs-Tracing.md | 201 |
| H08 | MCP-Specification-2025-06-18-Server-Tools.md | 201 |
| H09 | ReAct-Yao-2022-arXiv-2210.03629.pdf | 201 |
| H10 | Wang-2023-A-Survey-on-LLM-based-Autonomous-Agents-arXiv-2308.11432.pdf | 201 |
| H11 | LLMLingua-Jiang-2023-arXiv-2310.05736.pdf | 201 |
| H12 | Greshake-2023-Indirect-Prompt-Injection-arXiv-2302.12173.pdf | 201 |
| H13 | Wang-2023-A-Survey-LLM-Agents-Evaluation-section-arXiv-2308.11432.pdf | 201 |

两个 415 的回答原文：

- F12（语料里故意留的扫描件）：拒绝，预期之内。
- F13（**预期之外**）：`"detail":"no-text-layer: pages without any text: 4, 6"`。这份 PDF 只有两页没有文字层，其余页有字，程序按“整份没有文字层”拒了。`expected.md` 的 20 个问题都不以 F13 为依据，不影响提问。

`GET /v1/libraries/<库编号>/sources?limit=100`：200，`items` 是 23 份。

## 汇总

| 次数 | 思考强度 | 状态 | 耗时（秒） | 调模型（次） | 输入 token | 输出 token | 其中思考 | 失败原因 |
|---|---|---|---|---|---|---|---|---|
| 1 | 默认 | `failed` | 118.9 | 1 | 2575 | 11682 | 9442 | `compile-plan-invalid` |
| 2 | 默认 | `failed` | 196.8 | 2 | 2746（报告里）／14226（实际，见下） | 6304（报告里）／22304（实际） | 4333／20332 | `runtime-failed` |
| 3 | low | `failed` | 16.5 | 1 | 2746 | 1645 | 220 | `compile-plan-invalid` |

三次合计：约 332 秒，实际输入 19547、输出 35631 个 token。

**报告里的 `usage` 不含失败的那一次调用。** 第 2 次报告的 `usage` 只有列计划那一次（2746／6304）；写文章那一次失败调用的 11480／16000 只在 `GET /v1/runs/<run_id>` 的 `calls` 里有。上表两个数都写了。

## 第 1 次：列计划，3 篇的来源太长（提交 `04084ee`，默认强度）

- `failure_reason`：`compile-plan-invalid`
- `failure_detail` 原文：

```
articles[8].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“Agent 循环：从 ReAct 到工程实现”。
articles[12].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“上下文管理：压缩、笔记与子代理隔离”。
articles[13].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“提示词注入及其防护”。
```

- `errors`：`articles[8].sources` 88304 characters；`articles[12].sources` 93017 characters；`articles[13].sources` 112414 characters（上限 80000）。

**是哪一种：提示词的措辞。** 程序规定一篇文章的来源加起来不超过 80000 个字符（`LORE_LIBRARY_COMPILE_INPUT_CHARS`，默认 80000），核对里也有这一条；但列计划的提示词从没说过这条规则，来源清单里只有行数、没有字符数，模型没法遵守。第 1 次是模型第一次排这 23 份来源，就排出了 3 篇超限的。

**改了什么（提交 `33dddd7`，只动提示词的文字）：**

改前，来源清单每一行是：

```
- raw/articles/2026-12-23-h09-react-yao-2022-arxiv-2210-03629.md，<标题>，paper，N 行，current
```

改后，多一项字符数（算法和核对用的完全一样）：

```
- raw/articles/2026-12-23-h09-react-yao-2022-arxiv-2210-03629.md，<标题>，paper，N 行，M 个字符，current
```

任务说明里改前没有这句，改后在「每一份未覆盖的来源要么在某篇文章的 sources 里，要么在 not_covered 里。」后面加了一句：

```
一篇文章的 sources 加起来不超过 80000 个字符，按上面每个来源后面写的字符数相加；超了就把其中一些分给别的文章，分不出去的放进 not_covered。
```

核对（`_check_plan`）、上限的数值、编译的步骤都没有动。为了把字符数写进提示词，「算每份来源多长」这两行挪到了列计划之前（原来是列计划之后才算）。

**改前改后各一次的报告：** 改前是这一次；改后是第 2 次的列计划那一步——计划 16 篇、`not_covered` 1 份，没有 `input-too-large`，计划通过。模型把 H12 放进了 `not_covered`，理由是这份单篇 88877 字符、超过一篇 80000 的上限。第 3 次（low）的计划同样没有超限的。

## 第 2 次：写第 1 篇文章，输出被截断（提交 `33dddd7`，默认强度）

- `failure_reason`：`runtime-failed`
- `failure_detail` 原文：`finish_reason is 'length'`
- `errors`：空

两次调用：

| 调用 | 结果 | 耗时（毫秒） | 输入 token | 输出 token | 思考 token | 思考字符数 | `finish_reason` | 提示词字符数 |
|---|---|---|---|---|---|---|---|---|
| `plan` | ok | 59149 | 2746 | 6304 | 4333 | 14133 | stop | 8358 |
| `write:cas-30-financial-statement-presentation` | failed | 137552 | 11480 | 16000 | 15999 | 31835 | length | 22332 |

写第 1 篇（来源 F01、F02）时，模型把 16000 的输出上限全部用来思考，正文是空的，被截断。失败发生时这次编译已经花了 196.8 秒、输入 14226、输出 22304 个 token，一篇都没写出来。

**是哪一种：不是提示词，是模型配置。** 环境文件里没有配思考强度（`LORE_LIBRARY_MODEL_VARIANT`），也没有配输出上限（`LORE_LIBRARY_MODEL_OUTPUT_LIMIT`，最高 32000）。按默认强度，写一篇 2 万多字符提示词的文章，思考就超过了 16000。真实使用时要配思考强度或配更大的输出上限——**这是待定的配置问题，不由 Issue #199 决定，本 PR 也没有替 Kover 改环境文件。**

## 第 3 次：列计划，路径抄错（提交 `33dddd7`，思考强度 low）

- `failure_reason`：`compile-plan-invalid`
- `failure_detail` 原文：

```
articles[2].sources source-not-found：sources 里的路径要在上面给出的来源清单里，这篇给的标题是“企业会计准则第31号：现金流量表”。
not_covered uncovered-source-missing：这份未覆盖的来源没有被任何文章的 sources 列出，也没有放进 not_covered；把它写进某篇的 sources 或 not_covered。
```

- `errors`：`{"path": "articles[2].sources", "code": "source-not-found", "detail": "raw/articles/2026-12-23-f03-3549.md"}`；`{"path": "not_covered", "code": "uncovered-source-missing", "detail": "raw/articles/2026-12-23-f03-31.md"}`

清单里给的路径是 `raw/articles/2026-12-23-f03-31.md`，模型在「现金流量表」那一篇的 `sources` 里写成了 `raw/articles/2026-12-23-f03-3549.md`。其余 22 份的路径都对；计划 16 篇，没有超限的。

**是哪一种：模型的失误，程序按设计拒绝了。** low 强度下这一次只思考了 220 个 token、16 秒。提示词里的要求（路径要在清单里）是写清楚的。编译对计划的规则是“不合规就停，不让模型改计划”（Issue 的约束），所以没有第二次机会。

## 没有做的

- **提问没有跑**：没有发布文章，`ask` 没有依据，所以 5 到 8 个问题的核对没有做。
- **`scripts/e2e-smoke.sh` 没有实际跑过。** `sh -n` 通过。上传这一次是照脚本里同样的接口逐个发的（为了先看 25 份的状态码再决定编译），没有调用脚本本身；脚本的编译和提问两步因为没有成功的编译也没有跑到。
- 关系和索引的两个数没有记（没有发布）。

## 留给别的单的事

1. **思考强度和输出上限怎么配**（第 2 次）。默认强度下写文章会超 16000。配置问题，待定。
2. **计划里的路径抄错**（第 3 次）。清单里的路径带日期和序号（`2026-12-23-f03-31.md`），模型要原样抄。可能的办法有：清单里给每份来源一个短编号让模型写编号；或者 `source-not-found` 时允许模型改一次计划。两个都改编译的核心逻辑，Issue #199 不动。
3. **F13 被整份拒绝**。Issue #213 要解决的是同一种情况。
4. **报告的 `usage` 不含失败的调用**（见「汇总」）。要看一次编译实际花了多少，得再去 `GET /v1/runs/<run_id>` 加。
5. **提示词里没说上限**这件事本 PR 修了，但 `tests/files` 里的假模型不会犯这种错，所以以前没暴露。

## 这一次跑的检查

- `start-local.sh status`：第 1 次之前显示在跑，提交 `04084ee`。第 2、3 次不是启动脚本起的，`status` 不适用。
- `sh -n scripts/e2e-smoke.sh`：没有输出。
- `GET …/sources?limit=100`：200，`items` 23 份。
- `uv run pytest tests/files -q -x`：625 passed, 6 skipped（跑了 1 次）。其中 `tests/files/test_wiki_generate.py` 在写提示词小修时单独跑了 1 次：54 passed。
- `uv run ruff check .`、`uv run ruff format --check .`：通过。
- 要 PostgreSQL 的那一块（CI 的 `verify`）没有在本机跑，以 CI 为准。

## 三次编译的报告（整份）

JSON 里的路径是库内路径，`commit` 是试玩库的提交号。

### 第 1 次

```json
{
 "run_id": "4dd4d8cb-b2d2-4908-a59e-f1b5be97ee02",
 "library_id": "877f9395-6558-4900-9262-2992b1c49ed5",
 "status": "failed",
 "published": false,
 "scope": "incremental",
 "survey": {
  "uncovered": 23,
  "flagged": 0,
  "stale": 0
 },
 "planned_count": 0,
 "articles": [],
 "not_accepted": [],
 "skipped": [],
 "dropped": [],
 "not_covered": [],
 "vocabulary_deviations": [],
 "notes": [],
 "model": "glm-5.4",
 "model_calls": 1,
 "usage": {
  "input_tokens": 2575,
  "output_tokens": 11682,
  "reasoning_tokens": 9442,
  "cached_tokens": 0,
  "source": "provider"
 },
 "duration_s": 118.9,
 "failure_reason": "compile-plan-invalid",
 "failure_detail": "articles[8].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“Agent 循环：从 ReAct 到工程实现”。\narticles[12].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“上下文管理：压缩、笔记与子代理隔离”。\narticles[13].sources input-too-large：这一篇的来源加起来太长；把其中一些分给别的文章或放进 not_covered，这篇给的标题是“提示词注入及其防护”。",
 "errors": [
  {
   "path": "articles[8].sources",
   "code": "input-too-large",
   "detail": "agent-loop: 88304 characters"
  },
  {
   "path": "articles[12].sources",
   "code": "input-too-large",
   "detail": "context-engineering: 93017 characters"
  },
  {
   "path": "articles[13].sources",
   "code": "input-too-large",
   "detail": "prompt-injection-defense: 112414 characters"
  }
 ],
 "index_error": null,
 "revision": 25,
 "commit": "4e1efb37022a9421594c2c2070fecf5ed628fc8d"
}
```

### 第 2 次

```json
{
 "run_id": "5ec6aa41-5d12-4b53-9943-fdc9b78f90aa",
 "library_id": "877f9395-6558-4900-9262-2992b1c49ed5",
 "status": "failed",
 "published": false,
 "scope": "incremental",
 "survey": {
  "uncovered": 23,
  "flagged": 0,
  "stale": 0
 },
 "planned_count": 16,
 "articles": [],
 "not_accepted": [],
 "skipped": [],
 "dropped": [],
 "not_covered": [
  {
   "path": "raw/papers/2026-12-23-h12-greshake-2023-indirect-prompt-injection-ar.md",
   "reason": "单个来源 88877 字符，超过单篇文章 80000 字符的来源上限，无法拆分给任何文章，暂不纳入本次计划。"
  }
 ],
 "vocabulary_deviations": [],
 "notes": [],
 "model": "glm-5.4",
 "model_calls": 2,
 "usage": {
  "input_tokens": 2746,
  "output_tokens": 6304,
  "reasoning_tokens": 4333,
  "cached_tokens": 0,
  "source": "provider"
 },
 "duration_s": 196.8,
 "failure_reason": "runtime-failed",
 "failure_detail": "finish_reason is 'length'",
 "errors": [],
 "index_error": null,
 "revision": 25,
 "commit": "4e1efb37022a9421594c2c2070fecf5ed628fc8d"
}
```

### 第 3 次

```json
{
 "run_id": "768a5763-ed91-462d-ab66-f78629d0444b",
 "library_id": "877f9395-6558-4900-9262-2992b1c49ed5",
 "status": "failed",
 "published": false,
 "scope": "incremental",
 "survey": {
  "uncovered": 23,
  "flagged": 0,
  "stale": 0
 },
 "planned_count": 0,
 "articles": [],
 "not_accepted": [],
 "skipped": [],
 "dropped": [],
 "not_covered": [],
 "vocabulary_deviations": [],
 "notes": [],
 "model": "glm-5.4",
 "model_calls": 1,
 "usage": {
  "input_tokens": 2746,
  "output_tokens": 1645,
  "reasoning_tokens": 220,
  "cached_tokens": 0,
  "source": "provider"
 },
 "duration_s": 16.5,
 "failure_reason": "compile-plan-invalid",
 "failure_detail": "articles[2].sources source-not-found：sources 里的路径要在上面给出的来源清单里，这篇给的标题是“企业会计准则第31号：现金流量表”。\nnot_covered uncovered-source-missing：这份未覆盖的来源没有被任何文章的 sources 列出，也没有放进 not_covered；把它写进某篇的 sources 或 not_covered。",
 "errors": [
  {
   "path": "articles[2].sources",
   "code": "source-not-found",
   "detail": "raw/articles/2026-12-23-f03-3549.md"
  },
  {
   "path": "not_covered",
   "code": "uncovered-source-missing",
   "detail": "raw/articles/2026-12-23-f03-31.md"
  }
 ],
 "index_error": null,
 "revision": 25,
 "commit": "4e1efb37022a9421594c2c2070fecf5ed628fc8d"
}
```
