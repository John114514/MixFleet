# 本地存储与数据 schema v1

机器可读 schema：

- 状态文档：[`contracts/schema/state.v1.schema.json`](../../contracts/schema/state.v1.schema.json)
- 设置文档：[`contracts/schema/settings.v1.schema.json`](../../contracts/schema/settings.v1.schema.json)
- 任务日志事件：[`contracts/schema/task-log-event.v1.schema.json`](../../contracts/schema/task-log-event.v1.schema.json)

参考投影与校验：`mixfleet/contracts/states.py`、`mixfleet/contracts/migration.py`、`mixfleet/contracts/schema_lite.py`、legacy seam `mixfleet/seams/settings.py` / `tasks.py`。

## 1. 存储布局（schema v1）

| 文件 / 位置 | 内容 | 格式 |
| --- | --- | --- |
| `state.json` | 混剪任务、发布任务与回执、账号元数据、模板、样例预览 | `state.v1` 单个 JSON 文档，整文件原子写 |
| `settings.json` | 共享核心设置（6 项） | `settings.v1` 单个 JSON 文档 |
| `task-log.v1.jsonl` | 追加式任务事件日志（共享核心 v1 要求） | 每行一个 `task-log-event.v1` |
| `output/<task_id>/`、`previews/`、`work/` | 成片、样例与渲染临时文件 | 平台适配器管理的媒体引用 |

**登录态与 Cookie 不在 schema v1 内**：Cookie 文件、浏览器 profile（`webview2-profile/`、`chromium-profile/`、`edge-profile/`）、二维码 PNG、登录过程日志属于各平台适配器的私有存储，不写入 `state.json` / 任务日志，也**绝不进入导出数据与迁移包**。

## 2. `state.v1` 文档

顶层（`additionalProperties: false`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | `1`（常量） | 文档版本 |
| `saved_at` | string（可选） | 最近保存时间（ISO 8601 带时区） |
| `mix_tasks[]` | `mixTask` | 混剪任务与条目 |
| `publish_tasks[]` | `publishTask` | 发布任务与回执 |
| `accounts[]` | `account` | 账号**元数据**（无 Cookie / 登录态） |
| `templates[]` | `template` | 混剪模板（归一化配置 + 摘要） |
| `previews[]` | `preview` | 最近样例记录（最多保留 10 条由实现约束） |

### 2.1 `mixTask` / `mixItem`

- `mixTask`：`id`、`name`、`created_at`、`started_at?`、`finished_at?`、`status`（任务状态枚举）、`progress` 0..1、`current_item`（int|null）、`error`、`hint`、`pause_requested`、`cancel_requested`、`config`（完整归一化配置：`hooks_dir/bodies_dir/endings_dir/bgm_dir` 为不透明的素材引用字符串 + 选项）、`summary`（计划摘要与 warnings）、`output_dir`（不透明引用）、`items[]`。
- `mixItem`：`index`、`filename`、`title`、`segments[{role, file}]`（`file` 为不透明素材引用，桌面是路径、Android 可为 URI）、`variant{mirror,color,speed}`、`bgm`（引用|null）、`combo_index`、`cycle`、`status`（条目状态枚举）、`progress`、`error`、`hint`、`output_path`、`duration?`、`width?`、`height?`、`has_audio?`、`size?`、`started_at?`、`finished_at?`、`attempts`（整数计数）。
- **不包含** `log_tail`（运行日志；只保留在桌面运行时，不进入 v1 状态与导出）。

### 2.2 `publishTask` / `receipt`

- `publishTask`：`id`、`kind`（`"publish"`）、时间戳、`status`、`pause_requested`、`cancel_requested`、`current_item`、`error`、`hint`、成片引用（`video_task_id`、`video_index`、`video_path`、`video_name`、`video_url`）、`title`、`desc`、`tags[]`、`schedule`、`items[receipt]`。
- `receipt` 字段与 `publish-receipt.v1.schema.json` 一致：`id`、`platform`、`platform_name`、`account_id`、`alias`、`status`、`message`、`hint`、`schedule`、`returncode`、`outcome_unknown`、`attempts[]`、`started_at`、`finished_at`。
- **不包含** `sau_account`（桌面适配器账号标识）与 `log_tail`。

### 2.3 `account` / `template` / `preview`

- `account`：`id`、`platform`、`alias`、`status`（`unknown|valid|expired|error`）、`status_message`、`last_checked`、`created_at`。**不包含** `cookie_present`、`cookie_file`、`login`、`sau_account`、`checking`。
- `template`：`id`、`name`、`created_at`、`config`、`summary`。
- `preview`：`id`、`status`（`queued|running|ready|failed`）、`created_at`、`filename`、`title`、`variants`、`sources`、`bgm`、`output_path`、`error`、`hint`、`progress`、`duration`、`size`（其余运行时字段如 `config`/`item` 允许存在，schema 对这些字段保持开放）。

## 3. `settings.v1`

| 键 | 类型 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `ffmpeg_path` | string | `""` | — | FFmpeg 可执行文件 / 适配器句柄覆盖（空=自动探测） |
| `ffprobe_path` | string | `""` | — | FFprobe 覆盖 |
| `font_path` | string | `""` | — | 字体文件覆盖 |
| `login_timeout_seconds` | integer | `180` | 30..1800 | 扫码登录超时 |
| `min_interval_minutes` | integer | `10` | 0..1440 | 同账号最小发布间隔（0=关闭） |
| `max_per_account_per_day` | integer | `5` | 1..100 | 同账号 24 小时尝试上限 |

- 读取时数值强制转换并钳制到范围；非法值回退默认；未知键忽略；文件损坏/缺失回退默认值。
- **桌面遗留字段**（`sau_command`、`sau_dir`、`sau_cookies_dir`）不属于共享 `settings.v1`，由桌面适配器自行保留并在 #07 迁移 / 移除；导出与迁移包只投影上表 6 项。

## 4. 任务日志 `task-log.v1.jsonl`

格式与事件见 [task-state-machine.md](./task-state-machine.md) §3。要求：

- 只追加、每行一个合法 JSON 对象；`seq` 从 1 起严格递增；单行写入后 `fsync`（实现细节）。
- `step.*` 事件必须带 `step_key`（`states.render_step_key` / `publish_step_key`）与 `attempt`；`step.failed` 对发布结果未知时带 `outcome_unknown: true`。
- 不含凭据、Cookie 路径、二维码内容、环境变量或完整命令行。

## 5. 桌面 v0 → v1 映射（legacy 投影 / 后续 #06 迁移）

桌面当前 `state.json` 是 `{"version": 1, "mix_tasks", "publish_tasks", "accounts", "templates", "previews", "login"}` 的整文件快照。投影到 `state.v1`（`LegacyStateSeam.to_v1()`）的规则：

| v0 字段 | v1 处理 |
| --- | --- |
| `version: 1`（运行时快照） | 输出 `schema_version: 1` |
| `login`（账号 id → 登录会话状态、日志尾部、二维码路径） | **删除**（适配器私有运行时状态，不入 v1） |
| `accounts[].login`、`cookie_present`、`cookie_file`、`sau_account`、`checking` | 按 `account` 白名单剔除 |
| `mix_tasks[].items[].log_tail`、`publish_tasks[].items[].log_tail` | 剔除（日志只在运行时） |
| 发布回执 | 增加 `outcome_unknown`（由 `states.receipt_outcome_unknown` 从 message/hint 推导），剔除 `sau_account`、`log_tail` |
| 其余任务 / 条目 / 模板 / 样例字段 | 字段名保持，`segments[].file` 等引用保持不透明字符串，补齐缺失的可空字段后进入 v1 |
| `settings.json` | 投影到 6 个 `settings.v1` 键；`sau_*` 留在桌面遗留文件，不导出 |

旧桌面数据（v0）的迁移（无损、可回滚）由 #06 实现并验收；本 issue 提供目标 schema、投影规则与契约测试。
