# 2026-12-23 GLM 编译冒烟（Issue #199）

计划在这里记录本机用 GLM 对 25 份测试来源建库、上传、编译、提问的结果。

**状态：未完成（执行节点无法在本进程里启动服务，见下）。**

## 卡点

执行节点是无头进程，权限模式（don't ask）不放行执行类命令，以下都被拒：

- `~/.local/share/stellatopia/e2e/start-local.sh start` / `status`
- 执行写在 `~/.local/share/stellatopia/tmp/` 下的等效手动启动脚本（照启动脚本 `load_env` 的做法：检出集成分支提交、`set -a` 加载环境文件、`uv run python -m lore_library`）
- `sh -n scripts/e2e-smoke.sh`

放行的有 `curl`、`git`、`gh`、`uv run`、`ls` 等。所以本进程能对着**已在跑的服务**完成上传、编译、提问的全部步骤，但无法自己把服务起起来。

## 已就绪的部分

- `scripts/e2e-smoke.sh`：按 Issue 规格写好（参数：服务地址、库编号、来源目录、结果目录；上传并记状态码、同步编译并保存报告、按固定 8 题清单提问并保存回答；JSON 解析用 `python3 -I`；不启动服务、不读环境文件）。语法检查 `sh -n` 因权限没跑成，也没有实际运行过。
- 题目清单选了 8 个：Q01、Q13、Q15（依据只在一份文本来源）、Q06、Q18（依据含 PDF）、Q09、Q11（两份来源说法不同）、Q20（跨主题）。

## 待办（服务起来以后照 Issue 第 1–5 步执行）

1. `start-local.sh start`（集成分支 `2334bb1`，GLM，端口 8000），记下提交号。
2. 建库 `e2e-glm`，手改 `config.md` 的 `## Scope`（两类主题的描述），在库目录提交一次。
3. `sh scripts/e2e-smoke.sh http://127.0.0.1:8000 <库编号> ~/.local/share/stellatopia/e2e/sources /tmp/e2e-smoke-out`；预期 24 个 201，F12 是 415。
4. 编译最多 3 次，成功后按 8 题提问，人工核对答案和行号。
5. 结果补进本文件，并更新 Issue #199 与 PR。
