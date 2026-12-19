# LoreLibrary 开发约定

个人知识库引擎。目前对外只有 HTTP 接口，存储用 PostgreSQL。目标是库以文件为准、每个库一个 Git 仓库，旧的 PostgreSQL 实现保留为可选，见 #124、#125。

## 开始之前

读 [README](README.md)、[架构概览](docs/technical/architecture/overview.md)和指派的 Issue。发现 Issue 未覆盖的设计问题时记录现象并交回。

## 写代码

工程规范见 [DomainBricks 的工程规范](https://github.com/Stellatopia/domain-bricks/blob/main/docs/standards/README.md)，按任务只读相关的条目。
一个 Issue 对应一个分支，每个分支只有一个写入人。
先跑通主路径，再验证边界。保留已有测试与断言。
Python 3.12，使用 `uv sync --frozen` 安装锁定依赖。按[本地开发文档](docs/technical/local-development.md)运行 Ruff 和 pytest。

## 验证

运行适用的格式检查、静态检查和测试，记录命令、结果、跳过项及原因。合并前确认 CI 的 `verify` 通过。缺少检查时在 PR 中说明。

## 不要做

不直写 `main`，不强推，不提交凭据，不改无关仓库。合并须由维护者明确授权，由实现者之外的人执行。
