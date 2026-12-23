# 迁移包清单与登录态排除策略（v1）

Schema：[`contracts/schema/migration-manifest.v1.schema.json`](../../contracts/schema/migration-manifest.v1.schema.json)；策略参考实现：`mixfleet/contracts/migration.py`；用例：`contracts/cases/migration_exclusion.cases.json`。

迁移包（zip）用于桌面 ↔ Android 之间搬运任务、成片、设置与发布回执。完整导出 / 导入实现见 #13；本文档定义其**清单格式与硬性排除规则**，两端实现与契约测试共用。

## 1. 包内布局

```
manifest.json                  # 符合 migration-manifest.v1 的清单（不列在 entries 内）
data/state.json                # 导出投影后的状态（schema v1：mix_tasks / publish_tasks / templates / previews / accounts 元数据）
data/settings.json             # 仅 SettingsV1 的 6 个键
data/task_log.v1.jsonl         # 追加式任务日志（可选；同样经过凭据过滤）
output/<task_id>/<filename>    # 成片（或媒体引用清单；是否内嵌视频由实现按大小决定并在 entries 中标注）
```

- 路径一律使用 `/` 分隔、相对路径；拒绝绝对路径、盘符与 `..`。
- `entries[]` 每项：`path`、`kind ∈ {state, settings, task_log, media, other}`、`size`（字节，≥0）、`sha256`（文件内容小写 64 位十六进制）。
- `totals = {"entries": len(entries), "bytes": Σsize}`，导入时必须与条目一致。
- 清单字段：`contract="mixfleet.migration-manifest"`、`version=1`、`package_id`、`created_at`（ISO 8601）、`source ∈ {desktop, android}`、`schema_version=1`、`excluded`（固定 5 类）、`entries`、`totals`。
- 构造清单时若包含任何禁止路径，`build_manifest` 直接抛错（不允许生成含凭据的包）；导入时 `validate_manifest` 返回错误并拒绝整个包。

## 2. 明确排除的数据（不进包、不进任何导出）

`excluded` 必须精确等于：

```json
["cookies", "login_state", "browser_profiles", "qr_codes", "credentials"]
```

| 类别 | 含义 | 典型路径 / 文件 | 拒绝原因码 |
| --- | --- | --- | --- |
| `cookies` | 平台 Cookie 文件 / 目录（sau、WebView、Chromium 等） | `cookies/**`、`data/sau_cookies/**`、`*cookie*`、`Cookies` | `cookie_store` |
| `login_state` | 登录会话状态、二维码登录过程文件、storage state | `login_state/**`、`*qrcode*.png`、`*login_qr*`、`storage_state*.json`、`session*.json` | `login_qr` / `login_state` |
| `browser_profiles` | 浏览器 / WebView 用户数据目录 | `webview2-profile/**`、`chromium-profile/**`、`edge-profile/**`、`*-profile/**` | `browser_profile` |
| `qr_codes` | 登录二维码图片与截图 | 文件名含 `qrcode` 或 `login_qr` / `login-qr` | `login_qr` |
| `credentials` | 账号凭据、令牌、密钥、密码文件 | `credentials.json`、`auth.json`、`token*.json`、`secrets/**`、`credential*` | `credential_file` / `credential_store` |

其它路径安全规则：绝对路径、盘符路径返回 `absolute_path`；包含 `..` 或空路径返回 `unsafe_path` / `empty_path`。

> 说明：`sau_account`（形如 `主号-ab12` 的平台账号标识）也不进入导出状态：它只在桌面适配器中有意义，且与 Cookie 文件名直接关联；共享 schema 仅保留 `account_id`、`platform`、`alias` 等非敏感元数据。

## 3. 导出投影（导出前必须执行）

`mixfleet/contracts/migration.py` 提供以下纯函数，桌面 legacy seam 与 Android 必须调用等价逻辑：

### 3.1 账号（`sanitize_account`）

只保留白名单字段：`id`、`platform`、`alias`、`status`、`status_message`、`last_checked`、`created_at`。
丢弃：`login`、`cookie_present`、`cookie_file`、`sau_account`、`checking` 以及任何未知字段。

### 3.2 状态（`sanitize_state_for_export`）

- 顶层只输出：`schema_version`（=1）、`mix_tasks`、`publish_tasks`、`accounts`、`templates`、`previews`。
- **删除**顶层 `login` 映射（账号登录态、二维码路径、日志尾部）。
- 递归剔除以下键及任何键名包含 `cookie` 的键：`login`、`cookie`、`cookies`、`cookie_file`、`cookie_present`、`qr_path`、`qr_found`、`sau_account`、`sau_cookies_dir`、`storage_state`、`log_tail`、`password`、`token`、`tokens`、`access_token`、`refresh_token`；以及以 `login_` 开头的键（`login_timeout_seconds` 除外）。
- 账号统一走 §3.1 白名单。
- 发布回执额外补充 `outcome_unknown`（运行时由状态机计算）。

### 3.3 设置（`sanitize_settings_for_export`）

只保留 `SettingsV1` 的 6 个键：`ffmpeg_path`、`ffprobe_path`、`font_path`、`login_timeout_seconds`、`min_interval_minutes`、`max_per_account_per_day`。桌面遗留的 `sau_command`、`sau_dir`、`sau_cookies_dir` 不导出。

### 3.4 任务日志

按 §3.2 同样的剔除规则清洗；日志事件本身不得包含凭据字段（schema 也不允许）。

## 4. 导入校验顺序（两端一致）

共享核心实现：`shared-core/src/package.rs`（`migration.export` / `migration.import` / `migration.inspect` 三个 op，CLI 为 `mixfleet-cli migration export|import|inspect`，Android 经 `CoreBridge.call` 调用；zip 读写见 `shared-core/src/zip.rs`）。

1. 解析 zip 结构（拒绝非 zip、截断、加密条目、ZIP64、分卷、重复条目名、非法路径）；不合法报 `package_invalid_zip`，文件不存在报 `package_not_found`。
2. 读取 `manifest.json`（缺失报 `package_manifest_missing`），按 `migration-manifest.v1` schema 与 `validate_manifest()` 校验：字段、版本、`excluded` 固定值、条目路径安全、无重复路径、`totals` 一致、每个条目 sha256 格式；清单含未声明字段、`package_id` / `created_at` / `totals` 结构不符报 `package_manifest_invalid`。
3. 版本闸门：`schema_version > 1` 报 `package_schema_too_new`，`version > 1` 报 `package_version_too_new`，错误 `hint` 提示升级应用。
4. **任何禁止路径命中即拒绝整个包**（清单声明或 zip 内实际存在），报 `package_forbidden_entry`，错误中给出路径与原因码（例如 `cookie_store`、`browser_profile`、`login_qr`）。zip 内存在清单未声明的其它条目报 `package_unexpected_entry`。
5. 逐条校验文件存在、大小、CRC-32 与 sha256 一致；不一致报 `package_corrupted` 并指出损坏条目。
6. 内容级扫描（防夹带）：JSON 条目递归检查键名（`excluded_key_reason`：`login*`、`cookie*`、凭据键等）；`settings.json` 仅允许 6 键；`task_log` 逐行检查键名；`media` 必须位于 `output/`；自由文本检查 Netscape Cookie 行等特征（`find_forbidden_text_signature`）；命中报 `package_forbidden_content`。
7. 冲突合并（见 §6），**不得静默覆盖较新的本地任务**。
8. 导入完成后再次断言目标状态中不存在被排除的键与 Cookie 字段。

成功信封 `result`：`{package_id, source, created_at, schema_version, dry_run, summary:{mix_tasks, publish_tasks, publish_receipts, accounts, templates, previews, settings, media, task_log}, conflicts, conflict_count, conflict_report_path, state_changed, warnings}`。

## 5. 契约用例（`contracts/cases/migration_exclusion.cases.json`）

- 合法条目（`state.json`、`settings.json`、`task_log.jsonl`、`output/**/*.mp4`）通过校验。
- 禁止条目逐一被 `find_forbidden_entries` 识别，原因码与上表一致。
- 含禁止条目的清单被 `validate_manifest` 拒绝；伪造 `totals` / 非法 sha256 / 重复路径 / 错误 `excluded` 被拒绝。
- 给定含 `login`、Cookie 字段、`log_tail`、`sau_*` 的旧版状态、设置与账号样本，投影结果不包含任何被排除键，且账号只剩白名单字段。

## 6. 确定性冲突处理规则（#13 实现）

导入前先把包内的 `output/<task>/<file>` 路径回基到本机 `output_dir`（原生分隔符）；导出侧对应地把输出目录前缀改写为 `output/<rel>`，包里不保留任何机器绝对路径。

| 对象 | 匹配键 | 判定 | 落盘 |
| --- | --- | --- | --- |
| `mix_tasks` / `accounts` / `templates` / `previews` | `id` | 规范化 JSON 相等 → `identical`；否则按 `(最近时间戳, 状态优先级)` 新者胜；仍相同则保留本地 | 远端胜：采用远端记录（`replaced`/`added`）；本地胜：保留本地（`kept_local`） |
| `publish_tasks` | `id`，以及其 `items[]` 回执按回执 `id` | 任务级同 `mix_tasks`；回执级按 `(finished_at/started_at, attempts 数, 状态优先级 success > failed > blocked/cancelled > running > pending)` 取新，成功回执不会被旧的 pending 回退；`status` 由合并后的回执重算 | 同上；元字段取较新者 |
| `settings` | 6 个键逐键 | 本地值等于默认值 → 应用远端值；本地为非默认值 → 保留本地并记冲突；相等 → `unchanged` | `state.settings` 存在则写回 state，否则写 `data/settings.json`（保留本机 legacy 键） |
| 媒体 `output/**` | 路径 | 本地不存在 → 写入；内容相同 → `unchanged`；本地已存在且归属任务被远端替换 → 替换并先备份本地文件；本地任务被保留 → 远端媒体不覆盖本地（或仅归档） | 覆盖前备份到 `data_dir/migration-conflicts/<package_id>/local-backup/output/<rel>`；被丢弃的远端媒体存 `.../discarded-media/output/<rel>` |
| `task-log.v1.jsonl` | 去掉 `seq` 后的事件规范化 JSON | 追加本地不存在的事件，重复跳过 | 写回时 `seq` 连续重编号 |

- 所有非 `identical` 决策都写入返回值的 `conflicts[]`（含 `kind`、`id`、`outcome`、本地/远端摘要、判定依据），并归档到 `data_dir/migration-conflicts/<package_id>.json`（`contract="mixfleet.migration-conflict-report"`, `version=1`）；`conflict_report_path` 给出该路径（无冲突时为 `null`）。
- 同一包重复导入幂等：第二次导入所有记录为 `identical`、`state_changed=false`、无新增冲突。
- `dry_run: true` 只计算合并结果与冲突，不写任何文件。
