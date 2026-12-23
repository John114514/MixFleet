# 共享契约（v1）

本目录是双端共享核心的**规范文档**：桌面端（Python 遗留实现经 legacy seam）与 Android 端必须产出相同的外部行为。机器可读的 schema、契约用例与黄金基线在仓库根目录的 [`contracts/`](../../contracts/README.md)。

| 文档 | 内容 | 机器可读产物 |
| --- | --- | --- |
| [task-state-machine.md](./task-state-machine.md) | 任务 / 步骤 / 回执状态机、幂等步骤键、任务日志事件、崩溃恢复语义 | `contracts/schema/task-log-event.v1.schema.json`、`contracts/cases/task_state.cases.json` |
| [mix-plan-and-render.md](./mix-plan-and-render.md) | 素材配对与混剪计划、渲染规格（滤镜图 / 编码参数 / 标题）、黄金基线容差 | `contracts/schema/mix-plan.v1.schema.json`、`render-spec.v1.schema.json`、`contracts/cases/plan.cases.json`、`render_spec.cases.json` |
| [publish-and-accounts.md](./publish-and-accounts.md) | 发布端口、回执状态机与 `outcome_unknown`、平台能力表、字段 / 定时 / 别名校验、频率保护与风控规则、失败提示分类 | `contracts/schema/publish-receipt.v1.schema.json`、`contracts/cases/publish.cases.json`、`sau.cases.json` |
| [storage-schema-v1.md](./storage-schema-v1.md) | 本地存储 schema v1（状态、设置、任务日志），明确不含登录态 / Cookie，以及 v0 → v1 映射 | `contracts/schema/state.v1.schema.json`、`settings.v1.schema.json` |
| [migration-package.md](./migration-package.md) | 迁移包清单（schema 版本、校验和）、包含内容、**cookies / 登录态排除规则**、导出投影 | `contracts/schema/migration-manifest.v1.schema.json`、`contracts/cases/migration_exclusion.cases.json` |

## 分层与版本

- **契约版本**：`CONTRACT_VERSION = 1`，`SCHEMA_VERSION = 1`（见 `mixfleet/contracts/__init__.py`）。破坏性修改必须升版本并提供迁移说明。
- **规范来源**：状态/迁移策略的参考实现位于 `mixfleet/contracts/`（纯标准库，不引用任何平台 API）；渲染与计划行为以黄金基线 + 契约用例为准。
- **桌面遗留 profile**：现有桌面实现是行为基准。它已满足的契约由 legacy seam（`mixfleet/seams/`）跑通；尚未满足的部分（追加式任务日志、自动续跑、显式 `outcome_unknown` 持久化等）记录在 [`docs/architecture/legacy-conformance.md`](../architecture/legacy-conformance.md)，由共享核心 v1（#06）补齐，不阻塞本契约作为验收依据。
- **Android 侧复用方式**：直接读取 `contracts/cases/*.json` 与 `contracts/golden/*.json`，按各文件中的 `kind` 与字段约定实现 runner（见 [`contracts/README.md`](../../contracts/README.md)）。用例只使用逻辑名称、令牌（`<ASSETS>` 等）与平台无关状态值，不含 Windows / Android 专用 API 或绝对路径。

## 核心端口（摘要）

共享核心只通过端口访问平台能力，详见 [`docs/architecture/ports-and-adapters.md`](../architecture/ports-and-adapters.md)：

- `ClockPort`、`StoragePort`、`SettingsStorePort`
- `MediaProbePort`、`RenderPort`、`FontLocatorPort`
- `PublishEnginePort`（扫码登录 / 状态检测 / 上传）
- `FolderOpenerPort`、`NotifierPort`

桌面组合根装配 `mixfleet/adapters/desktop.py` 中的桌面适配器；Android 组合根装配 JNI / SAF / 通知 / 本地发布适配器；测试与确定性契约用例使用 `mixfleet/adapters/fake.py`。

## 验收口径

- `python -m unittest discover -s tests -p "test_*.py"` 中的 `test_contract_cases.py` 用同一组 JSON 用例驱动 legacy seam；`test_golden_baseline.py` 校验黄金基线与成片可重复生成；`test_architecture_fitness.py` 证明契约 / 共享模块不含平台专用 API，且桌面专用逻辑只出现在登记过的适配器模块中。
- 契约的实际行为以 **用例 + 黄金基线** 为准；文档与实现不一致时视为缺陷。
