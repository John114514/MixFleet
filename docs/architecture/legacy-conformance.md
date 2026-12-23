# 桌面 legacy 对契约的符合性与已知缺口（issue 01 基线）

本文件记录现有桌面实现（`mixfleet/`）经 legacy seam 与 `contracts/` 对照的结论。**符合**项由 `tests/test_contract_cases.py`、`tests/test_golden_baseline.py`、`tests/test_ports_and_fakes.py` 固定；**缺口**项明确归属后续 issue，不在 issue 01 中改变桌面运行时行为。

## 1. 契约用例与 legacy seam 对照

| 契约域 | 契约文件 | legacy 门面 | 用例/基线 | 结论 |
| --- | --- | --- | --- | --- |
| 混剪计划 | `mix-plan.v1.schema.json` | `LegacyMixSeam.contract_plan` | `cases/plan.cases.json`（9 例）+ `golden/mix_plan.golden.json` | 符合：自然排序、配对、变体轮转、标题清洗与警告、5 类校验错误全部锁定 |
| 渲染规格 | `render-spec.v1.schema.json` | `LegacyMixSeam.render_spec` | `cases/render_spec.cases.json`（6 例）+ `golden/render_spec.golden.json` | 符合：路径令牌化、转场/滤镜/标题/编码参数逐项相等 |
| 成片基线 | `golden-artifact.v1.schema.json` | `LegacyMixSeam.render`（FFmpeg） | `golden/artifact_baseline.golden.json`（3 条素材、2 帧 16×16 灰度采样） | 符合：可重复生成；结构字段精确、时长 ±0.15s、灰度 MAD/离群比例阈值 |
| 发布于账号规则 | `publish-receipt.v1.schema.json` | `LegacyPublishSeam`、`LegacyPublishFlowSeam` | `cases/publish.cases.json`（平台表 + 7/8/6/5 条规则用例）+ 端到端流程 | 符合：字段/定时/别名/标签/失败提示/限频/重试/回执 schema 全部通过（`outcome_unknown` 持久化与强制确认见 §2） |
| `sau` 适配层 | （适配层约定，见 `docs/contracts/publish-and-accounts.md`） | `LegacySauSeam` | `cases/sau.cases.json`（5 argv + 1 cookie 名 + 5 二维码匹配） | 符合：仅锁定桌面适配层，Android 实现发布端口语义而非 argv |
| 设置 | `settings.v1.schema.json` | `LegacySettingsSeam` | `cases/settings.cases.json`（6 例） | 符合：6 个共享键的默认值/更新/钳制/类型强制/损坏回退与 legacy 一致；`sau_*` 遗留键不进入共享契约 |
| 任务状态机与恢复 | `task-log-event.v1.schema.json` + `docs/contracts/task-state-machine.md` | `LegacyRecoverySeam`、`mixfleet.contracts.states` | `cases/task_state.cases.json`（词表 7、迁移 56、终态 13、恢复 16、步骤策略 2、结果未知 6） | 部分符合（见 §2） |
| 存储 schema | `state.v1.schema.json` | `project_state_v1` | `cases/migration_exclusion.cases.json` 投影样本 | 符合：投影结果通过 schema，无登录态/Cookie/日志尾部字段 |
| 迁移包与排除 | `migration-manifest.v1.schema.json` | `mixfleet.contracts.migration` | `cases/migration_exclusion.cases.json`（41 路径、13 清单、2 构造用例 + 投影样本） | 符合（契约层）；完整导出/导入实现见 #13 |

## 2. 状态机 / 恢复的符合项与缺口

已符合（`tests/test_contract_cases.py::RecoveryContractCases` 固定）：

- 任务状态词表与迁移表（`queued/running/paused/cancelled/completed/partial/failed/interrupted`；条目 `pending/running/success/failed/cancelled`；回执 `pending/running/success/failed/blocked/cancelled`；预览 `queued/running/ready/failed`；登录 `running/succeeded/failed/cancelled`；账号 `unknown/valid/expired/error`）。
- 启动恢复语义：`mix_task`/`publish_task` 的 `running` → `interrupted`，其中运行中的 mix 条目 → `failed`（可重试），运行中的发布回执 → `failed` 且文本含「结果未知」；`queued` 重新入队；`paused` 保持暂停并清除暂停/取消标志；`preview`/`login` 的 `queued`/`running` → `failed`；账号 `checking` 标志清除。
- 幂等步骤键与策略已由 `mixfleet.contracts.states` 定义：渲染 `mix:{task_id}:item:{index}`（at-least-once、崩溃可重试）；发布 `publish:{task_id}:receipt:{receipt_id}`（提交后 at-most-once、崩溃后人工确认）。

已知缺口（归属后续 issue，当前由契约层补齐语义）：

1. **追加式任务日志尚未由桌面运行时写入**：legacy 只原子写 `state.json` 并在内存中保留运行日志；`DesktopJsonStorage` 已实现 `task-log.v1.jsonl` 追加（带 `fsync`）与读取，但 `AppCore` 尚未产生 `task-log-event.v1` 事件。共享核心 v1 接管任务执行时统一写入（issue #06），并用 `step_key` 判定恢复/续跑。
2. **发布 `outcome_unknown` 无持久化布尔字段，且重试未强制人工确认**：legacy 回执只通过 `message`/`hint` 文本（标记：「结果未知」「是否已发出」「平台后台确认」「平台是否受理未知」）表达结果未知；`states.receipt_outcome_unknown` 是当前唯一映射，`LegacyPublishSeam.receipt_view` 与 `project_state_v1` 据此派生 `outcome_unknown`。桌面 `retry_publish_task` 仍会把所有 `failed`（包括文本上结果未知的回执）重置为 `pending` 重新提交；契约要求 `outcome_unknown=true` 时禁止自动/无确认重试（先到平台后台确认），该约束与显式持久化字段一并由共享核心 v1（issue #06）强制，本 issue 只固定契约语义与映射，不改桌面现有重试行为。
3. **自动续跑**：legacy 重启后 `queued` 任务会重新入队，但 `interrupted` 任务需人工点「重试失败」；契约恢复规则中 `interrupted` 仅允许回到 `queued`，是否自动续跑作为调度策略留给 #06。
4. **通知端口未接入**：`NotifierPort`/`DesktopNotifier` 已有实现与契约，但 `AppCore` 仍通过本地 UI 轮询状态；事件通知接线归 #06。
5. **素材来源端口**：`import_materials` 在桌面仍直接使用本地文件夹路径；Android 需要 `MaterialSourcePort`（SAF）并复制到应用私有目录，见能力矩阵与 #06/#13。

## 3. 发布与账号规则对照

| 规则 | 契约 | legacy 实现 | 状态 |
| --- | --- | --- | --- |
| 平台能力表（5 平台、定时支持、小红书标题 20/话题 10） | `docs/contracts/publish-and-accounts.md` §2 | `publish/platforms.py` `PLATFORM_LIST` | 符合 |
| 字段校验与标签解析（去重保序、去 `#`） | 同上 §3 | `validate_publish_fields` / `parse_tags` | 符合 |
| 定时窗口 `now+2h..now+14d`、格式规范化、不支持定时的平台 | 同上 §3 | `validate_schedule` | 符合 |
| 别名校验（空、≤30 字符、特殊字符、点开头） | 同上 §3 | `validate_alias` | 符合（超长/格式错误无 hint，已在用例中按实际锁定） |
| 提交前检查顺序（账号存在/平台支持/过期/无 Cookie/限频/运行中） | 同上 §4 | `create_publish_tasks` | 符合（既有测试 + 流程用例） |
| 限频（24h 窗口、最小间隔、排除 `cancelled` attempts；立即发布 409 `rate_limited`、定时发布回执 `blocked`） | 同上 §6 | `_rate_limit_locked` | 符合 |
| 失败提示分类（登录 → 网络超时 → 定时 → 视频 → 通用） | 同上 §5 | `publish_failure_hint` | 符合 |
| 扫码登录 / 二维码文件匹配 / 检测状态 | 同上 §7 | `accounts.py` + `sau.py` + `DesktopSauPublishEngine` | 符合（fake `sau` 端到端） |
| 发布引擎端口映射 | `ports.py` `PublishEnginePort` | `DesktopSauPublishEngine` 包装 `SauRuntime` | 符合（`tests/test_ports_and_fakes.py`） |

## 4. 迁移包与登录态排除对照

- 包清单构造/校验：`migration.build_manifest` / `validate_manifest`（`contracts/schema/migration-manifest.v1.schema.json`）——任何禁止路径在生成时抛错、校验时报错并拒绝整个包。
- 固定 `excluded = ["cookies","login_state","browser_profiles","qr_codes","credentials"]`。
- 路径原因码：`empty_path` / `absolute_path` / `unsafe_path` / `cookie_store` / `login_state` / `login_qr` / `browser_profile` / `credential_file` / `credential_store`（41 条路径用例）。
- 导出投影：`sanitize_account`（7 字段白名单）、`strip_excluded`（递归剔除 `login`/`cookie*`/`qr_*`/`sau_account`/`storage_state`/`log_tail`/`password`/`*token*` 及除 `login_timeout_seconds` 外的 `login_*`）、`sanitize_settings_for_export`（仅 6 键）、`sanitize_state_for_export`（仅 6 个顶层键）。投影样本通过 `state.v1` 与 `settings.v1` schema 校验，且通过递归键扫描断言不含任何被排除字段。
- 缺口：实际打包/解包、内容 sha256 校验与冲突合并策略归 #13；本 issue 只落盘清单格式、排除策略与投影函数。

## 5. 渲染行为基准

- `LegacyMixSeam.render_spec` 输出 `mixfleet.render-spec` v1：`width/height/fps=30/expected_duration/video{libx264,veryfast,crf21,yuv420p}/audio{aac,160k,48000,2}/filter_complex/args/title_text/title_file`，所有路径参数使用 `<FFMPEG>/<ASSETS>/<OUT>/<FONT>` 令牌并统一 `/` 分隔。
- 成片基线由真实 FFmpeg 渲染 fixture 素材生成，覆盖：多段 hook+body+ending + 交叉淡化 + 镜像/调色/变速 + BGM；副标题标题烧录（需要字体）；横屏无声正文的静音音轨合成路径。基线文件记录 ffprobe 编码参数与 2 帧 16×16 灰度采样；不同机器/Android 实现按 `golden/artifact_baseline.golden.json` 的 `tolerance` 比对。
- 桌面实际渲染调用（`runner.render_item`）接受宿主绝对路径；这是适配层内部细节，不进入契约。

## 6. 回归方式

```bash
MIXFLEET_TEST_FFMPEG=<ffmpeg 路径> MIXFLEET_TEST_FFPROBE=<ffprobe 路径> \
  python -m unittest discover -s tests -p "test_*.py" -v
```

既有 28 条测试（混剪流水线、发布适配器、队列持久化、本地服务安全）保持全绿；新增 4 个测试文件固定契约用例、黄金基线、桌面逻辑白名单与端口假适配器。
