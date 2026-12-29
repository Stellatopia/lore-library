# 开始真用：本机 files 模式操作说明

这份文档写给 Kover 自己照着做：用 `files` 存储在本机起 LoreLibrary，建自己的库，上传、编译、提问，确认编译配置生效，备份和恢复，停服务。所有例子和命令都用合成资料和隔离目录；真实资料只放在你自己指定的位置，不进公开仓库。

## 1. 准备

需要 Python 3.12 和 `uv`。在仓库根目录装锁定依赖：

```sh
uv sync --frozen
```

### 模型、QMD 和凭据

编译和提问要调模型；检索、索引和提问还要 QMD。密钥不写进文件、命令行或仓库，只通过读取密钥的命令交给服务进程。运行前把这些变量放进环境（值按你本机的配置给，不要写进文档或提交）：

| 变量 | 作用 |
|---|---|
| `LORE_LIBRARY_MODEL` | 模型，`provider/model` 形式，例如 `zhipuai-coding-plan/glm-5.4` |
| `LORE_LIBRARY_LLM_BASE_URL` | 模型接口的 http/https 地址 |
| `LORE_LIBRARY_TOKEN_COMMAND` | 读密钥的命令，输出就是密钥 |
| `LORE_LIBRARY_QMD_BIN` | QMD 可执行文件路径（索引、检索、提问要用） |
| `LORE_LIBRARY_MODEL_VARIANT` | 可选；设了就只能是 `low`。编译正文的请求本身固定用 `low`，不设这个变量也不影响 |
| `LORE_LIBRARY_MODEL_OUTPUT_LIMIT` | 可选；输出上限，默认 `16384`，只有模型支持时才显式配到 `32768` |

例子里的模型名是占位写法；不要把密钥写进命令、文件或日志。

## 2. 默认目录和端口

启动脚本 `tools/start_local.py` 用下面这些默认值，都可用同名环境变量覆盖：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `LORE_LIBRARY_STORAGE` | `files`（脚本固定用这个） | files 模式，一个库一个 Git 仓库，不连数据库 |
| `LORE_LIBRARY_HOST` | `127.0.0.1` | 只绑回环地址 |
| `LORE_LIBRARY_PORT` | `8000` | 服务端口 |
| `LORE_LIBRARY_ROOT` | `~/.local/share/stellatopia/libraries` | 库根目录，放库的登记和各个库 |
| `LORE_LIBRARY_RUNTIME_DIR` | `~/.local/share/stellatopia/runtime` | 运行目录，放锁、运行记录、QMD 索引和模型运行状态 |
| `LORE_LIBRARY_API_URL` | `http://127.0.0.1:<端口>` | 服务告诉模型工具的地址；端口改了要跟着对 |
| `LORE_LIBRARY_MAX_UPLOAD_BYTES` | `20971520`（20 MiB） | PDF 上传上限；文本上限固定 1 MiB |

库根和运行目录必须写绝对路径，不要写 `~`；脚本会按原样使用。库根不能在 Git 仓库里，路径上不能有符号链接，目录要已经可写（不存在时脚本会创建）。

### 数据落在哪里

- **库的 Git 目录**：`<LORE_LIBRARY_ROOT>/topics/<库名>/`，每个库自己是一个 Git 仓库。
  - `raw/`：文本来源和 PDF 抽出的正文（带 front matter 的 `.md`）。
  - `lore/originals/`：上传的 PDF 原件字节；`lore/sources/`：PDF 页和正文行的对应表。
  - `wiki/`：编译出的文章；`log.md`：这个库的操作记录；`config.md`：库的标题、描述和 `wiki_id`。
  - `.lore/`：写到一半时的临时状态，不提交，不用手工管。
- **库根的登记文件**：`<LORE_LIBRARY_ROOT>/wikis.json`（库名、编号、路径、描述）、`_index.md`、`log.md`。恢复整库时要连这三个文件和 `topics/` 一起恢复。
- **运行记录**：`<LORE_LIBRARY_RUNTIME_DIR>/runs/`，每次编译、检索、提问、重建索引一个 JSON 文件，文件名如 `compile-<run_id>.json`。
- **其他运行目录内容**：`locks/` 是服务进程锁；`qmd/` 是检索索引（可以从 Wiki 重建）；`opencode/` 是模型运行状态。这些不随单个库的备份打包。

## 3. 起服务、停服务

先做启动前检查（不启动服务）：

```sh
uv run python tools/start_local.py --check
```

检查通过会打印地址、库根目录、运行目录和模型；不通过会在标准错误打一行“启动检查未通过：……”并以非零状态退出。检查的内容有：存储是 `files`、只绑回环地址、端口可用、库根目录不在 Git 仓库里且路径无符号链接、库根目录（以及已登记的在用库目录和它们的 `.git`）可写、运行目录可写。

启动（前台运行）：

```sh
uv run python tools/start_local.py
```

看到“本地服务配置”几行后服务就在运行了；服务自己的日志继续打在同一个终端。浏览器打开：

- 页面：<http://127.0.0.1:8000/page/libraries>
- 接口文档：<http://127.0.0.1:8000/docs>

**停服务**：在这个终端按 `Ctrl-C`。服务停止接收新请求，最多等 30 秒把正在处理的请求做完再退出。如果服务是放到后台的（例如在命令末尾加 `&` 并记下进程号），用 `kill <进程号>` 发 TERM 信号，等它退出；不要直接 `kill -9`。停完可以确认端口不再响应：

```sh
curl -sS -o /dev/null http://127.0.0.1:8000/openapi.json
```

连接失败（非 0 退出码）就说明停了。停服务以后库根目录的锁才会释放；备份和恢复脚本也会检查这个锁，服务还在跑时拒绝执行。

## 4. 建库、上传、编译、检索、提问

下面的例子用隔离的临时目录 `/tmp/lore-demo`（macOS 上 `/tmp` 是符号链接，起服务时库根不要放在它下面；默认的库根在 `~/.local/share/stellatopia/libraries`）和合成资料；你可以点页面，也可以用接口。只用页面时从 `/page/libraries` 点“新建库”，进库页上传、点“编译”、在检索和提问表单里提交即可。

先准备一份合成资料（唯一词 `zheron252q`，库存 `37 罐`）：

```sh
mkdir -p /tmp/lore-demo
cat > /tmp/lore-demo/zheron252q-stock.md <<'EOF'
---
title: "Zheron 252q 库存"
---

zheron252q 当前库存是 37 罐，记录日期 2032-04-18，代号 b7。
EOF
```

### 建库

页面上在“知识库”页填名字和标题，点“新建库”；接口方式：

```sh
curl -sS -X POST http://127.0.0.1:8000/v1/libraries \
  -H 'Content-Type: application/json' \
  -d '{"name":"demo-stock","title":"合成资料库","description":"合成数据"}'
```

返回里有库编号 `id`。后面把它记在 `LIB` 里：

```sh
LIB=$(curl -sS 'http://127.0.0.1:8000/v1/libraries' | \
  python3 -c 'import json,sys; print(next(i["id"] for i in json.load(sys.stdin)["items"] if i["name"]=="demo-stock"))')
```

库名只能用小写字母、数字和连字符，字母开头，最长 40 个字符，不能叫 `hub`。

### 上传

页面上在库页选文件上传；接口方式：

```sh
curl -sS -X POST "http://127.0.0.1:8000/v1/libraries/$LIB/sources?filename=zheron252q-stock.md" \
  -H 'Content-Type: application/octet-stream' \
  --data-binary @/tmp/lore-demo/zheron252q-stock.md
```

PDF 用 `.pdf` 文件名上传（会放进 `raw/papers/`，可选 `type=papers`），其余格式按扩展名放进 `raw/articles/`、`raw/data/` 等。同一份字节重复上传返回 200，不会新增来源。上传成功后文件在库目录的 `raw/` 下，PDF 原件另存 `lore/originals/`。

### 编译

页面上在库页点“编译”；接口方式：

```sh
curl -sS -X POST "http://127.0.0.1:8000/v1/libraries/$LIB/wiki/generate" \
  -H 'Content-Type: application/json' -d '{}'
```

这是一次同步调用，返回编译报告：成功的 `status` 是 `completed`、`published` 是 `true`，`articles` 列出新文章路径，`run_id` 是这次的处理记录编号；失败时 `status` 是 `failed`，`failure_reason` 和 `failure_detail` 说明原因，不会发布失败的文章。第一次编译可能花几分钟；这期间不要重复点编译。编译同时刷新检索索引（需要 `LORE_LIBRARY_QMD_BIN`）。

查看文章：页面在库页目录里点开，或接口：

```sh
curl -sS "http://127.0.0.1:8000/v1/libraries/$LIB/wiki"
```

### 检索和提问

页面上在库页的检索和提问表单里提交；接口方式：

```sh
curl -sS -X POST "http://127.0.0.1:8000/v1/libraries/$LIB/search" \
  -H 'Content-Type: application/json' \
  -d '{"query":"zheron252q","top_k":5}'

curl -sS -X POST "http://127.0.0.1:8000/v1/libraries/$LIB/ask" \
  -H 'Content-Type: application/json' \
  -d '{"question":"zheron252q 的库存是多少罐？"}'
```

提问答案里的 `references` 带来源编号、路径和行号；页面上点出处会落在来源的对应行段。检索和提问在编译发布之后进行；如果模型或 QMD 没配好，会返回明确的失败原因（`runtime-unavailable` 等），不会编一个答案。

## 5. 确认编译配置生效（low、16384）

服务运行的时候，在另一个终端跑只读检查命令：

```sh
uv run python tools/check_config.py
```

它会按端口（默认 `8000` 或 `LORE_LIBRARY_PORT`，也可加 `--port`）找到正在监听的服务进程，读这个进程的环境变量，再用服务自己的配置校验，打印模型、编译正文的思考强度和输出上限。输出大致是：

```text
服务进程：12345（http://127.0.0.1:8000）
模型：zhipuai-coding-plan/glm-5.4
编译正文思考强度：low（编译正文请求固定为 low；LORE_LIBRARY_MODEL_VARIANT 未设置）
输出上限：16384 tokens（默认值）
检查通过：模型 zhipuai-coding-plan/glm-5.4，编译正文思考强度 low，输出上限 16384
```

退出码 0 表示就是定下的那套：模型已配置，编译正文写文章用 `low`，输出上限是 `16384`。如果不一致，命令以非零退出并说明差在哪：
- 模型变量不全或不对：分别写明哪个变量有问题，例如 `LORE_LIBRARY_MODEL must be provider/model`。
- 输出上限不是 16384：写明实际值和期望值；确实有意配成 32768 时，用 `--expect-output-limit 32768` 核对。
- 找不到进程或地址没响应：提示服务没在运行，或者用 `--pid <服务进程号>` 指定（同端口有多个进程时也要指定）。

这个命令只读，不调模型、不改文件、不发请求给模型。它读的是运行中进程的环境，所以不用在检查的终端里重复设一遍模型变量。

想再看**实际发给模型的值**，用编译报告里的 `run_id` 读处理记录：

```sh
curl -sS "http://127.0.0.1:8000/v1/runs/<run_id>"
```

在 `calls` 里找 `label` 以 `write:` 开头的那次（写正文或修复），它的 `request.model` 是模型名，`request.reasoning_effort` 是 `low`，`request.max_tokens` 是 `16384`（显式配了 32768 时是 `32768`）。`plan` 那一次是列计划，上限保持 16000，不归 N1 管。

## 6. 备份和恢复

备份和恢复都要在**服务停止时**跑；脚本会检查库根目录的锁，服务还在跑就报“服务正在使用库根目录”并退出。

### 用脚本备份一个库

脚本默认只作用于 `--library` 显式指定的那一个库：

```sh
uv run python tools/backup_library.py backup \
  --library demo-stock \
  --to /tmp/lore-demo/demo-stock-backup.tar.gz
```

库根和运行目录默认用第 2 节的路径，要换就加 `--root <库根>`、`--runtime-dir <运行目录>`。备份文件是一个 tar.gz，里面有：

- `manifest.json`：库名、库编号、描述、创建时间，是否带独立原始资料目录；
- `library/`：这个库的整个 Git 目录，包含 `raw/` 和 `lore/originals/`，所以文字和 PDF 原件都在里面；`.git/` 历史也完整保留；
- `runs/`：`<运行目录>/runs/` 里 `library_id` 是这个库的处理记录；别的库的记录不打包；
- `originals/`：只有显式给了 `--source-root`（或设了 `LORE_LIBRARY_SOURCE_ROOT`）时才打包，是这个库在独立原始资料目录下的 `<库编号>/` 子树。files 模式原始资料就在库目录里，通常不需要这一项。

目标文件已存在时不覆盖；库名不存在、库目录不是 Git 仓库、已归档的库、原始资料目录不对、目标目录不可写，都会报一行错误并退出非零。

### 用脚本恢复

同一个库根丢了一个库的目录时（`wikis.json` 还在）：

```sh
uv run python tools/backup_library.py restore \
  --from /tmp/lore-demo/demo-stock-backup.tar.gz
```

恢复到另一个空的库根（换机器或重建时）：

```sh
uv run python tools/backup_library.py restore \
  --from /tmp/lore-demo/demo-stock-backup.tar.gz \
  --root /path/to/new-libraries \
  --runtime-dir /path/to/new-runtime
```

恢复时会先校验备份内容再动手：清单格式、库编号和 `config.md` 的 `wiki_id` 必须一致；目标库根里已有同名但不同编号的库、或者目标位置 `topics/<库名>` 已存在，都拒绝覆盖；处理记录或原始资料目标位置已有不同内容也会拒绝。恢复到空库根时会把库放回 `topics/<库名>` 并登记进 `wikis.json`，库编号和 Git 历史保持不变。备份带 `originals/` 时要给 `--source-root`（而且该目录要存在且可写），否则报错说明。

### 直接复制目录的备份方式

不想用脚本时，也可以手工复制；同样先停服务：

- **整个库根**：复制 `<LORE_LIBRARY_ROOT>` 整个目录，也就是 `~/.local/share/stellatopia/libraries`。这里面有 `wikis.json`、`_index.md`、`log.md` 和 `topics/`（所有库的 Git 目录、`raw/`、`lore/originals/`、`wiki/`）。只备份 `topics/<库名>` 而漏掉库根的三个文件，恢复到新库根时服务不会自动认识这个库；要登记它得用 `POST /v1/libraries/adopt`（库名对应的目录已在 `topics/` 下时）或者用上面的恢复脚本。
- **运行记录（可选）**：复制 `<LORE_LIBRARY_RUNTIME_DIR>/runs/`。`qmd/` 索引和 `opencode/` 模型状态是派生的，丢了会自动重建，不必备份。
- **独立原始资料目录**：如果你在用 `LORE_LIBRARY_SOURCE_ROOT`（不是 files 模式的常规用法），连它一起复制。
- **恢复**：停服务，把备份的库根目录整份放回原位（或放到新位置后用 `LORE_LIBRARY_ROOT` 指过去），运行记录目录放回 `<LORE_LIBRARY_RUNTIME_DIR>/runs/`；确认文件和目录属主正确、可写。然后启动服务检查库列表和来源。

备份前的检查清单：服务已经停（端口不再响应）；库目录没有未提交的手工改动（服务每次写入前会把手工改动提交一次，正常停服务后工作区是干净的）；目标盘空间够放整个库根和运行记录。

## 7. 常见报错

| 现象 | 原因和处理 |
|---|---|
| `启动检查未通过：端口 127.0.0.1:8000 已被占用` | 已有进程占用端口；先停掉它，或设 `LORE_LIBRARY_PORT` 换端口 |
| `启动检查未通过：库根目录 不可写` / `运行目录 不可写` | 检查目录权限和属主；库根下的在用库目录和它们的 `.git` 也要可写 |
| `启动检查未通过：库根目录 不能在 Git 仓库里` | 库根不要放在任何代码仓库的工作区或 `.git` 里；换到仓库外的目录 |
| `启动检查未通过：库根目录的路径上有符号链接` | 路径的某一级是符号链接；用真实路径 |
| `启动检查未通过：库根目录不是空目录，也不是库根目录` | 目录里有别的东西，且缺少 `wikis.json`、`_index.md`、`log.md` 或 `topics/`；换空目录，或恢复整份库根 |
| `错误：库根里没有名为 'xxx' 的库` | 备份的库名写错或库不在这个库根；报错里列出已登记的库名 |
| `错误：服务正在使用库根目录（锁 … 被占用）` | 服务还没停；先停服务再备份或恢复 |
| `检查失败：LORE_LIBRARY_MODEL must be provider/model` | 服务进程的模型环境变量不全或格式不对；按第 1 节改好后重启服务 |
| `检查失败：输出上限是 32768，期望 16384` | 确实有意配成 32768 时加 `--expect-output-limit 32768`；否则去掉 `LORE_LIBRARY_MODEL_OUTPUT_LIMIT` 重启 |
| 编译报告 `failed` | 看报告里的 `failure_reason` 和 `failure_detail`；模型或 QMD 未配置、模型返回不合法、来源路径抄错等都会写明，不会发布半篇文章 |
| 提问/检索 `503 runtime-unavailable` | 模型环境变量或 `LORE_LIBRARY_QMD_BIN` 没配好，或索引还没生成；先编译 |
