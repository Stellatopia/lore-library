# 页面自动化（Playwright）

这里有主流程和两条写操作反例。默认测试目录是 `tests/`，单独指定 `e2e` 仍须显式打开
`LORE_E2E_LIVE=1` 才会访问服务和启动浏览器。开发阶段只检查收集。等 #250 上传边界和
#252 主流程修订通过后，独立 Mac 会话在 #288 留存真实运行证据。

## 场景

`test_main_path.py` 里的一个测试按顺序走完七步：

1. **建库**：在 `/page/libraries` 填唯一的名称和标题，点“新建库”。
2. **上传并打开来源**：在库页的文件选择器上传 `fixtures/zheron252q-stock.md`，页面上打开这份来源。
3. **编译**：回库页点“编译”，等编译结果页；超时时间单独设置，超时只核对后端状态，不自动重试。
4. **打开文章**：从编译结果页回库，在目录树里点开这次编译生成的文章。
5. **检索**：在库页的检索表单输入唯一检索词 `zheron252q`，提交。
6. **提问**：在库页的提问表单问 `zheron252q 的库存是多少罐，盘点日期是哪天，库房代号是什么？`，等答案；超时时间单独设置。
7. **点出处**：点答案引用列表里的真实链接，落在来源的对应行段。

合成资料只有几行：唯一词 `zheron252q`、已知的库存 `37 罐`、日期 `2032-04-18` 和代号
`b7`。问题明确问数量、日期和库房；答案必须写出这三项事实（`137`、单位错、日期错、库房错
都不算通过）。不含真实资料。库名和标题每次运行带随机后缀，保证不重名。

每一步之后，测试另用一个**不带 Cookie 的 httpx 客户端**读同一服务的后端（不调接口替页面
完成动作）：上传后核对来源记录和原文；编译后核对库 revision 增长、新增文章是这次
`compile` 提交发布的且引用了刚上传的来源；检索后核对处理记录、索引状态（QMD 可用、已建且
最新、集合属于本库）和命中这次新文章的 Wiki 命中（只命中原始资料或回退原文不算通过）；
提问后核对问题、答案、引用编号和证据都来自这次新文章，页面答案与后端逐项一致；点支持结论
的出处后核对页面地址的行段和页面显示的文字与后端读回的原文逐行一致。出处只有标题、引用的
行不支持对应结论、或出处来自别的库都不算成功。失败时记录第一个失败点，后面的步骤标“未到达”，
截图、Playwright 跟踪和步骤记录只写到本机临时目录（`lore-e2e-*`）。

不需要浏览器的部分（答案事实、出处支持、串库与索引状态）在 `tests/test_e2e_support.py` 里
用同一份合成样例离线核对：`uv run pytest -q tests/test_e2e_support.py`。

## 写操作反例

`test_write_guards.py` 的两个场景各建一个随机命名的新库。所有写入都通过真实页面操作，
另用无 Cookie 客户端读回，并在临时库核对 Git 提交、工作树和附件目录。

- 删除场景先上传并编译目标来源，再上传第二份来源。这样只引用目标的文章应随目标整篇删除。
  从来源列表进入确认页，依次验证取消、空理由被浏览器拦下、纯空格理由被服务拒绝（422）
  均无写入。最后确认删除，核对目标 404、另一份 200，目标和关联文章由同一次提交删除。
- 上传场景用 ReportLab 生成一页有文字的 PDF，按服务配置填充至上限，核对原件、位置表和
  内容读回。再加一字节，核对页面 413 和 `source-too-large`，来源、附件及 Git 均不变。

## 准备

需要 Python 3.12 的锁定依赖、Chromium，以及一套可用的真实模型和 QMD：

```sh
uv sync --frozen
uv run playwright install chromium
```

真实运行要设置的能力（含义见 [本地开发文档](../docs/technical/local-development.md)）：

- QMD：`LORE_LIBRARY_QMD_BIN`
- 文件版 HTTP 模型：`LORE_LIBRARY_MODEL`、`LORE_LIBRARY_LLM_BASE_URL`、
  `LORE_LIBRARY_TOKEN_COMMAND`，以及可选的 `LORE_LIBRARY_MODEL_VARIANT`、
  `LORE_LIBRARY_MODEL_OUTPUT_LIMIT`

不要把密钥写进命令行、文件或日志；`LORE_LIBRARY_TOKEN_COMMAND` 按现有授权方式提供凭据。

## 起一个隔离的本机服务

用一个全新的临时目录做库根目录和运行目录，根目录必须是空的、绝对路径、不在任何 Git 仓库
里、不经过符号链接（服务启动时会检查）。例如：

```sh
TMP="$(mktemp -d /private/tmp/lore-e2e-XXXXXX)"
mkdir -p "$TMP/libraries" "$TMP/runtime"
export LORE_LIBRARY_STORAGE=files
export LORE_LIBRARY_ROOT="$TMP/libraries"
export LORE_LIBRARY_RUNTIME_DIR="$TMP/runtime"
export LORE_LIBRARY_HOST=127.0.0.1
export LORE_LIBRARY_PORT=8765
export LORE_LIBRARY_MAX_UPLOAD_BYTES=1048576
printf '库根目录 %s\n' "$LORE_LIBRARY_ROOT"
# 再按“准备”一节设置 QMD 和模型变量
uv run python -m lore_library
```

在另一个终端填写刚打印的临时库根目录，上传上限与服务保持一致（两边都不设时为 20 MiB）。
只传给测试进程库路径、上限和测试开关，模型配置留在服务端。空服务检查在本次会话开始时
做一次，主流程先跑，各场景使用全新的浏览器上下文。使用 `-n 0` 串行执行，禁止多个测试
进程同时使用同一服务。live 模式下检测到 xdist worker 会在写入前失败。

```sh
export LORE_LIBRARY_ROOT=/private/tmp/lore-e2e-实际随机后缀/libraries
export LORE_LIBRARY_MAX_UPLOAD_BYTES=1048576
LORE_E2E_LIVE=1 LORE_E2E_BASE_URL=http://127.0.0.1:8765 uv run pytest -n 0 -q e2e
```

只收集三个场景可运行以下命令。收集成功不表示真机通过。

```sh
uv run pytest -n 0 --collect-only -q e2e
```

可选超时（秒，只对对应的一步生效）：

- `LORE_E2E_COMPILE_TIMEOUT_S`，默认 600
- `LORE_E2E_ASK_TIMEOUT_S`，默认 300

## 开跑前的确认与收尾

- `LORE_E2E_BASE_URL` 只接受 `http(s)://127.0.0.1:<端口>` 形式的服务根地址，不能带路径、
  查询或凭据。
- 写操作以前会确认：`/openapi.json` 是 `files` 存储的契约、`/page/libraries` 是可用的空库
  页面、`/v1/libraries?status=all` 里一个库都没有。确认不了就直接失败并说明，不写任何东西。
- 主流程失败时错误信息里有第一个失败点、各步骤状态（后面的步骤是“未到达”）和本机临时目录里
  `failure.png`、`trace.zip`、`steps.txt` 的位置。
- 跑完停掉服务，删除临时目录。重复跑请用新的空库根目录和新的服务进程。
