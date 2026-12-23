# 发布端口、回执状态机与账号 / 风控规则（v1）

参考实现（桌面基准）：`mixfleet/publish/platforms.py`、`mixfleet/publishing.py`、`mixfleet/accounts.py`、`mixfleet/publish/sau.py`。
Schema：`contracts/schema/publish-receipt.v1.schema.json`；用例：`contracts/cases/publish.cases.json`、`contracts/cases/sau.cases.json`；legacy seam：`mixfleet/seams/publish.py`、`sau.py`。

## 1. 发布端口（`PublishEnginePort`）

共享核心不直接调用 `sau` 或任何浏览器自动化；所有平台交互经发布端口完成：

| 操作 | 输入 | 返回（契约字段） |
| --- | --- | --- |
| `login` | `platform`、`account_ref`（平台账号标识）、`timeout_seconds`、`on_qr` 回调、`on_log`、`cancel` | `status ∈ {succeeded, failed, cancelled}`、`qr_ref`（可选，仅内存/受控路径传递，不进入状态与导出）、`message`、`hint`、`returncode` |
| `check` | `platform`、`account_ref` | `status ∈ {valid, expired, error}`、`message` |
| `publish` | `platform`、`account_ref`、`video_ref`（成片引用/路径）、`title`、`desc`、`tags`、`schedule`（空串=立即）、`on_log`、`cancel` | `outcome ∈ {success, failed, cancelled, timeout}`、`returncode`、`output`（诊断文本，不持久化全文） |

- 发布端口适配器负责把平台实现细节（CLI / 浏览器 / 页面）关进防腐层；回执状态机、校验与限频在共享核心。
- 登录会话（Cookie / storage state）由适配器保存在平台私有存储，**永不进入共享状态、任务日志、导出数据或迁移包**。
- 桌面实现：`SauRuntime`（`sau` CLI）经 legacy seam 暴露；`login` 轮询 Cookie 目录中的二维码 PNG，`check` 解析 stdout 最后一行 `valid` / `invalid`。
- 自 Issue 07 起发布底座为 **vendored social-auto-upload**（固定 commit，`third_party/social-auto-upload/`），安装器交付到 `runtime/sau/`；设置不再包含 `sau_command` / `sau_dir` / `sau_cookies_dir`（旧 settings.json 三项只读迁移，保存时清理）。解析顺序与 Cookie 落点见 README「发布底座」一节。
- 发布运行时锁：`publish-runtime.lock`（schema `contracts/schema/publish-runtime-lock.v1.schema.json`，由 `contracts/tools/generate_runtime_lock.py` 生成）记录 sau commit、`patchright==1.58.2`、浏览器基线（chromium `1208` / `145.0.7632.6`）与五平台启动方式基线；启动预检 `mixfleet/publish/runtime_lock.py` 把实际安装与锁文件比对，结果经 `tools.sau.lock` 暴露给「工具检测」。
- 自 Issue 08 起发布浏览器由 **浏览器解析器**（`mixfleet/publish/browser_resolver.py`）统一管理，候选顺序为 **内置 Chromium rev1208 → 系统 Chrome → 系统 Edge**（`MIXFLEET_SAU_BROWSER` 可强制指定）：

  - 预检探针（`mixfleet/publish/_browser_probe.py`，由发布引擎的 Python 子进程执行）在扫码登录前验证候选：patchright 真实启动（headed，与引擎一致）、版本回读、指纹检查（`navigator.webdriver` 不得暴露、plugins 非空、UA 为 Chromium），在线时追加抖音创作者扫码页探针（与引擎相同的 URL 与二维码 selector）。
  - 探针不阻塞日常调用：`resolve_sau` 只读缓存（`<data>/browser-resolution.json`，含浏览器指纹，锁基线变化即失效）；完整预检仅在**首次扫码登录**或 `POST /api/tools/recheck`（工具页「重新检测工具」）时执行，全部候选失败会返回带修复提示的错误，不静默降级为不可用。
  - 探针基础设施不可用（如开发环境无 patchright）时降级为 **unverified**：选用第一个候选继续运行，候选结果与原因记录在诊断日志 `<data>/browser-resolution.log`。
  - 系统浏览器回退依赖 `pwshim` 转发垫片（安装到 `runtime/chromium/chromium-1208/chrome-win64/chrome.exe` 槽位）；垫片缺失或创建失败会在候选 `hint` 中说明，不阻断内置浏览器模式。
  - 构建默认是**系统浏览器垫片**模式（Issue 14 起）：`chromium-1208` 槽位只放 `pwshim`，解析器按 `chrome → msedge` 顺序预检并回退，安装包在 250 MiB 预算内；内置 Chromium 改为可选（`--bundle-chromium`，离线自包含机器使用，约 330 MiB，需 `--allow-oversize`），`--system-browser-only`（或 `MIXFLEET_SYSTEM_BROWSER_ONLY=1`）仍可显式强制垫片模式。
- 自 Issue 09 起，**兼容性矩阵 / 五平台 canary / 升级回滚演练**成为发布浏览器的持续验证手段：

  - **兼容性矩阵**（`mixfleet/publish/compat_matrix.py`，平台无关核心；桌面子进程探针 `mixfleet/publish/_compat_probe.py`）：候选浏览器（内置 rev1208 / 系统 Chrome / 系统 Edge，缺失候选显式记录）× 五平台 × 各自真实启动模式（与 vendored uploader 一致：抖音/小红书/快手走 chromium channel、视频号走系统 Chrome channel、百家号走默认 chromium）。每格记录登录页加载、二维码渲染与出现耗时（`qr_ms`）、Cookie 复用状态、失败原因；报告写入 `<data>/compat-matrix/`（`report.json` + `report.md`），并携带「已知不可解决组合与替代路径」。工具页「兼容性矩阵」或 `POST /api/tools/compat-matrix` 运行；探针基础设施不可用时整份报告标记 `degraded`（候选未验证）。
  - **真实登录 / 发布闭环**：`mixfleet/publish/sau.py` 提供 `run_live_login` / `run_live_publish`（真实扫码登录记录二维码出现耗时与 Cookie 落盘；真实发布回填矩阵报告的「抖音真实发布记录」），需人工扫码。
  - **五平台 canary**（`mixfleet/publish/canary.py` + `POST /api/tools/canary`）：用当前选中浏览器逐平台检查登录页 + 二维码渲染（平台改版即失败），一键运行并产出通过/失败报告（`<data>/canary/`），失败时明确指出受影响平台与页面。
  - **故障注入**：删内置浏览器 → 缓存失效回退并记录原因；损坏 `browser-resolution.json` → 忽略缓存重新探针；损坏 `INSTALLATION_COMPLETE` → 内置候选按残缺安装拒绝；屏蔽系统浏览器 → 全部失败返回可行动提示；patchright 升版而浏览器未升 → 登录前被锁预检拦截（`runtime_lock.preflight_lock_mismatches`，含期望/实际）。离线演练：`python packaging/compat_drill.py`（沙箱内跑真实解析器/锁/升级代码）。
  - **升级 / 回滚**（`mixfleet/publish/upgrade_orchestrator.py`）：候选 runtime 先 staging → 跑矩阵门禁 → 通过才原子切换（备份旧 runtime、锁文件原子替换）→ 失败自动回滚；回滚后上一套运行时仍可登录发布。内置于 `packaging/compat_drill.py` 演练与 `tests/test_upgrade_orchestrator.py`。
  - 登录预检（`accounts._preflight_publish_browser`）在浏览器解析通过后追加锁失配拦截：`patchright-version` / `browser-revision` 任一失配即在打开登录窗口前报错，提示恢复与锁匹配的 patchright / 内置浏览器。

## 2. 平台能力表

| key | 名称 | 角色 | 支持定时 | 标题上限 | 话题上限 | 定时窗口（最早 / 最晚） |
| --- | --- | --- | --- | --- | --- | --- |
| `douyin` | 抖音 | primary | 是 | 无 | 无 | now+2h / now+14d |
| `xiaohongshu` | 小红书 | primary | 是 | 20 字 | 10 个 | now+2h / now+14d |
| `tencent` | 视频号 | primary | 是 | 无 | 无 | now+2h / now+14d |
| `kuaishou` | 快手 | fallback | 是 | 无 | 无 | now+2h / now+14d |
| `baijiahao` | 百家号 | fallback | **否** | 无 | 无 | —（提交定时直接报错） |

平台 key 即 `sau` 子命令前缀（`<key> login|check|upload-video ...`）。`sau` 映射（`contracts/cases/sau.cases.json`）：

- 登录：`<platform> login --account <account_ref>`
- 检测：`<platform> check --account <account_ref>`
- 上传：`<platform> upload-video --account <account_ref> --file <video_ref> --title <title> --desc <desc> --tags <tag1,tag2,...> [--schedule "YYYY-MM-DD HH:MM"]`
- 账号 cookie 文件名：`<platform>_<account_ref>.json`；二维码文件：文件名以 `<platform>_<account_ref>_` 开头、包含 `qrcode`、扩展名 `.png`，取 mtime 最新者。
- 桌面账号标识 `sau_account = "<alias>-<账号ID后4位>"`；重命名别名不改变它（Cookie 不失效）。账号 ID 形如 `acc_<10 hex>`。

## 3. 字段、定时与别名校验

### 3.1 发布字段（`validate_publish_fields`）

- `title`：`strip()` 后必填（空 → 「请填写发布到「平台」的标题。」）；平台有上限时 `len(title) > title_max` 报错（提示含上限数字）。
- `desc`：`strip()`；可空。
- `tags`：字符串按 `[,，\s]+` 分割，逐项 `strip()` 并去掉前导 `#`，去空、保序去重；平台有上限时数量超限报错。
- 所有错误返回 `{message, hint}`，hint 非空且可行动。

### 3.2 定时（`validate_schedule`）

1. 空值 → `""`（立即发布）。
2. 规范化：`strip()` → `T` 替换为空格 → 若长度 ≥16 且匹配 `^\d{4}-\d{2}-\d{2} \d{2}:\d{2}` 则截取前 16 位。输出格式固定 `YYYY-MM-DD HH:MM`。
3. 平台不支持定时 → 报错「「平台」暂不支持定时发布。」+ 提示改选平台或清空定时。
4. 解析失败 → 「定时时间格式不正确，应为 2026-12-22 21:30。」
5. `now` 去掉时区后比较：早于 `now + 2h` → 「定时时间太近…」+ 提示同时给出最早可设时间与最晚可设时间；晚于 `now + 14d` → 「定时时间太远…」+ 提示同时给出最晚可设时间与最早可设时间（issue #25）。

### 3.3 账号别名（`validate_alias`）

- `strip()` 后非空，长度 ≤ 30；不能包含 `\ / : * ? " < > |` 或控制字符（`\x00-\x1f`）；不能是 `.`、`..` 或以 `.` 开头。
- 同一平台内别名忽略大小写唯一；不同平台可同名。

## 4. 回执状态机与重试

状态与迁移见 [task-state-machine.md](./task-state-machine.md)。回执契约字段（`publish-receipt.v1`）：`id`、`platform`、`platform_name`、`account_id`、`alias`、`status`、`message`、`hint`、`schedule`、`returncode`、`outcome_unknown`、`attempts[]`、`started_at`、`finished_at`。存储与导出**不含** `sau_account` 与 `log_tail`。

### 4.1 提交前检查（`pending` 起，按顺序）

| 顺序 | 条件 | 结果 |
| --- | --- | --- |
| 1 | 账号已删除 | `failed`：账号已被删除，无法发布。 |
| 2 | 平台不受支持 | `failed`：平台不受支持。 |
| 3 | 账号状态 `expired` | `failed`：登录已过期，请重新扫码登录后再发布。 |
| 4 | 找不到会话文件且账号状态不是 `valid` | `failed`：该账号尚未登录，无法发布。 |
| 5 | 频率保护命中（共享核心预检） | 见 §5.1：立即发布默认 `blocked`（不调用发布端口，不产生 attempt）；定时发布 `needs_decision`（需用户决策，不调用发布端口）；`override` 跳过本次拦截正常提交并记 `rate_limit.overridden` 事件；`wait` 未到点登记预约（保持 `pending`，不调用端口） |
| 6 | 通过 | `running`，追加 attempt（`status=running`），调用 `PublishEnginePort.publish` |

### 4.2 完成映射（`running` → 终态）

| 端口结果 / 异常 | 回执状态 | `outcome_unknown` | 说明 |
| --- | --- | --- | --- |
| `success` | `success` | `false` | 有定时文案「平台已受理，已按定时时间提交。」，否则「发布成功，平台已受理。」 |
| `failed`（非登录 / 定时 / 视频类） | `failed` | `false` | `message = 发布失败：<输出最后一行有效内容>` |
| `failed` 且输出含登录类词 | `failed` | `false` | 提示重新扫码，并把账号状态置为 `expired`（`status_message` 记录） |
| `timeout`（提交超时） | `failed` | **`true`** | 提示「请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」。」 |
| `cancelled` | `cancelled` | **`true`** | 提示若平台已收到提交需到后台确认，避免重复发布 |
| 端口不可用 / 启动异常 | `failed` | `false` | 未进入平台提交，可安全重试 |

`outcome_unknown=true` 的回执：禁止自动重试；桌面必须由用户确认后手动点重试，Android 目标同样需要显式确认。`success` 的回执处于终态。

### 4.3 失败提示分类（`publish_failure_hint(output, schedule)`，按顺序匹配，全部小写）

| 顺序 | 输出包含 | message | hint 要点 |
| --- | --- | --- | --- |
| 1 | `cookie` / `login` / `expired` / `invalid` / `扫码` / `登录` | 登录状态无效或已过期，发布被平台拒绝。 | 重新扫码登录，或先检测；再重试 |
| 2 | `timeout` / `timed out` / `net::err` / `connection` / `proxy` | 提交超时或网络异常，结果未知。 | 先到平台后台确认是否已发出；确认未发出再重试 |
| 3 | `schedule` / `定时` | 平台的定时设置未通过。 | 调整定时时间或改立即发布 |
| 4 | `video` / `format` / `duration` / `resolution` / `视频` | 视频文件可能不符合平台要求，发布被拒绝。 | 检查格式、时长与大小 |
| 5 | 其它 | 发布失败，平台未确认受理。 | 展开日志查看原因后重试 |

### 4.4 重试规则

- 只有 `failed` / `blocked` / `cancelled` / `needs_decision` 的回执会被重置为 `pending` 并重新入队（同时清空 `wait_until` 预约字段）；`success` 永不重跑；`attempts` 追加记录。桌面端 `needs_decision` 回执走专用决策接口（`POST /api/publish/tasks/{id}/decision`，见 §5.2），`retry_publish_task` 只重置 `failed` / `blocked` / `cancelled`；核心 `run_publish_task_with_options` 的 retry + 决策参数组合仍按本节通用规则可用。
- 重试整个任务时不重置历史 attempts，不改写 `started_at` 之外的已完成回执。
- 任务级状态：全部 `success` → `completed`；任一回执 `needs_decision` → `needs_decision`（优先于 `partial`）；否则有 `pending`（`wait` 预约等待中）→ 保持 `queued`；部分 `success` → `partial`；无 `success` → `failed`。

## 5. 账号与风控规则

### 5.1 频率保护（共享核心单一来源，issue #22）

参考实现：`shared-core/src/publish.rs`（`rate_limit_preflight` / `rate_limit_snapshot`）；宿主（桌面、Android）只调用核心预检与决策接口，不再各自维护一份判断。

设账号 `acc`（`account_id` + `platform`），统计其所有发布回执的 `attempts` 中 `status != "cancelled"` 且 `started_at` 可解析的**绝对时刻**（按 ISO 时区换算为 UTC 秒，兼容 `Z` 与 `±HH:MM`）集合 `starts`：

- `min_interval_minutes`（默认 10，0 表示关闭）：若 `now < max(starts) + min_interval_minutes` → 命中 `interval`；最早可发时刻 `= max(starts) + min_interval_minutes`。
- `max_per_account_per_day`（默认 5）：统计 `now - 24h < s <= now + 1min` 的数量 `n`，`n >= 上限` → 命中 `daily_limit`；最早可发时刻 `= starts[n - 上限] + 24h`（最老的 `n - 上限 + 1` 条滑出 24h 窗口时恢复）。
- 同时命中时 `reason = "interval"`，`blocking_reasons = ["interval", "daily_limit"]`，最早可发时刻取两者较晚者。
- **本地时间语义**：`remaining_minutes = ceil((最早可发时刻 - now) / 60)`（向上取整到整分钟，最小 1）；`earliest_at`（`YYYY-MM-DD HH:MM`）、`earliest_hms`（`HH:MM`）、`hint`、`decision_hint` 全部按本地时区输出。本地时区优先取显式 `tz_offset_minutes`（`now` 带 `±HH:MM` 时也可直接取 `now` 的偏移），否则按 UTC。核心写入的 attempt 时间戳为 UTC `Z`，展示前必须换算成本地时间（修复旧版 hint 直接打印 UTC 的问题）。
- 默认值保守；界面/设置可调，范围：`min_interval_minutes 0..1440`、`max_per_account_per_day 1..100`。

**只读预检接口**：`publish::rate_limit_preflight(state, settings, lookup, now, tz_offset_minutes)` / FFI op `publish.rate_limit_preflight`，输入账号（`account_id` 或 `platform`+`alias`）与目标时间 `now`（可注入时钟），输出字段：

| 字段 | 含义 |
| --- | --- |
| `hit` | 是否命中频率保护 |
| `reason` | `interval` / `daily_limit` / 空串 |
| `blocking_reasons` | 命中的全部规则 |
| `remaining_minutes` | 距最早可发时刻的剩余分钟（向上取整；未命中为 0） |
| `earliest_at` / `earliest_hms` | 本地时间的最早可发时刻（含日期 / 仅 `HH:MM`） |
| `interval_hit` / `interval_remaining_minutes` / `daily_hit` / `daily_count` / `daily_limit` / `daily_remaining_minutes` | 分项命中信息 |
| `message` / `hint` / `decision_hint` / `options` | 提示文案；命中时 `options = ["override","wait"]` |
| `now_local` / `tz_offset_minutes` | 本地时间基准 |

**决策参数**（创建任务 payload 的 `rate_limit_decision` 或 `rate_limit.decision`；提交任务用 `PublishRunOptions.decision`；可选元数据 `rate_limit_source` / `rate_limit_reason`）：

| 决策 | 立即发布创建时命中 | 提交前命中 |
| --- | --- | --- |
| `reject`（默认） | 拒绝创建，`code=rate_limited`（409），文案与旧版一致 | 立即发布：回执 `blocked`（旧语义，不调用端口、不写 attempt）；定时发布：回执 `needs_decision`（见下） |
| `override`（「现在仍要发」） | 允许创建并在任务上记录 `rate_limit_override` | 跳过本次拦截，正常写 attempt（计入 24 小时次数并重置冷却），日志追加 `rate_limit.overridden` 事件（`data.reason = "用户显式覆盖频率保护"`、`action = explicit_override`、原命中原因 / 剩余分钟 / 最早可发时刻 / 来源 / 用户原因） |
| `wait`（「到点自动发」） | 允许创建并登记预约：任务与回执写 `wait_until`（本地时间）与 `wait_until_epoch_seconds`，回执保持 `pending`，任务保持 `queued` | 未到 `wait_until`：保持预约、不写 attempt、不调用端口，日志 `rate_limit.wait_registered`；到点且预检通过：正常提交；到点仍命中：转 `needs_decision` 重新提醒（不静默顺延，也不置 `blocked`） |

**定时发布语义**（修正）：

- 带 `schedule` 创建任务时**跳过当前冷却检查**（无论决策为何）。
- 真正提交前再次预检；命中时不置 `blocked`，而是回执 `needs_decision`、任务 `needs_decision`，写 `rate_limit.needs_decision` / `task.needs_decision` 事件，不写 attempt、不调用发布端口。回执 `hint` 含本地最早可发时刻与「现在仍要发 / 到点自动发」两个选项，`rate_limit` 字段携带完整预检快照。
- 用户选择「现在仍要发」：`retry_publish_task` 后以 `decision=override` 提交；选择「到点自动发」：`retry_publish_task` 后以 `decision=wait` 提交即登记新预约。
- 旧调用方式（不带决策参数）与默认行为不变：立即发布默认 `reject` 仍返回 409 `rate_limited` / 回执 `blocked`。

### 5.2 桌面端接入：提醒与选择（issue #23）

参考实现：`mixfleet/publishing.py`（`_rate_limit_preflight_locked` / `preflight_publish_targets` / `decide_publish_rate_limit` / `list_publish_bookings` / `_tick_publish_bookings`）、`mixfleet/server.py`、`mixfleet/web/app.js`。旧 `_rate_limit_locked` 已删除，桌面不再保留任何独立频率判断；所有计算都调用共享核心 FFI op `publish.rate_limit_preflight`（传入当前 `state`、`settings`、`account_id` + `platform`、`now` 与 `tz_offset_minutes`）。

**立即发布（创建前预检 + 提醒，不出现 409）**

- 前端先调 `POST /api/publish/preflight`（`targets: [{platform, account_id}]`）逐账号预检；未命中的账号照常提交，不连坐。
- 命中账号弹出「频率保护提醒」对话框：展示本地时间 `HH:MM` + 剩余分钟（如「账号「主号」还在频率保护，约 11 分钟后（17:34，本地时间）可再发。」）、原命中原因与下一步说明；按钮为「现在仍要发」（`override`）、「到点自动发」（`wait`）、「稍后再说」（关闭）。
- 弹窗期间发布表单（标题、描述、标签、账号勾选、定时）保持原样；关闭后无残留弹窗、表单输入全部保留且取消本次提交。
- 用户做出选择后，前端把 `rate_limit_decision` 写入对应目标的创建 payload（`create_publish_tasks` 支持 payload / item / target 三级决策与 `rate_limit_source` / `rate_limit_reason`，非法值 400）。
- 旧 API 调用方不传决策参数时仍是默认 `reject`：立即发布命中返回 409 `rate_limited`，行为兼容不变。
- 选择 `wait` 的账号在创建时直接登记预约（回执保持 `pending` 并写 `wait_until` / `wait_until_epoch_seconds` / `rate_limit.wait_booking`，任务保持 `queued`），不调用发布端口；同一任务的其它账号正常提交，全部完成后任务仍保持 `queued` 等待预约到点。
- 定时发布（`schedule` 非空）在创建时跳过预检，直接创建；真正进入提交前检查时命中转 `needs_decision`（不再静默 `blocked`）。

**提交前命中与到点再命中（`needs_decision` + 决策接口）**

- 提交前（定时任务、或 `wait` 预约到点）预检命中：回执 `status = needs_decision`、任务 `status = needs_decision`；不写 attempt、不调用发布端口；回执 `message` 为频率保护说明、`hint` 含本地最早可发时刻与「现在仍要发 / 到点自动发」选项，`rate_limit` 保存完整预检快照（`wait` 到点再命中额外带 `wait_due_hit = true` 与 `previous_wait_until`）。任务 `error = "需要用户决策：发布频率保护命中。"`。
- 前端轮询发现未提示过的 `needs_decision` 回执会自动弹出同一提醒框（`state.decisionShown` 按 `task + receipt + 最早可发时刻` 去重，关闭后不反复弹；仍可从任务卡片「处理提醒」、回执行「处理提醒」或预约列表再次打开）。
- `POST /api/publish/tasks/{id}/decision`（body：`receipt_id?`、`decision: override | send_now | wait | discard`、可选 `rate_limit_source` / `rate_limit_reason`）：
  - `override`（「现在仍要发」）：回执回 `pending` 并立即入队提交；实际提交时按显式覆盖放行，正常写 attempt（计入 24 小时次数并重置冷却）。任务 `rate_limit_override` 追加审计事件（`at / action=explicit_override / decision=override / source / user_reason / message=用户显式覆盖频率保护 / account_id / alias / receipt_id / rate_limit_reason / remaining_minutes / earliest_at / hit`），回执 `rate_limit.override_event` 同步保存，并在回执 `log_tail` 追加 `[频率保护] 用户显式覆盖频率保护：…` 一行。
  - `wait`（「到点自动发」）：再次调用核心预检；仍命中则按新的 `earliest_at` / `earliest_epoch_seconds`（本地时间）登记新预约并更新 `rate_limit.wait_booking`，任务回到 `queued`；若已不再命中则立即提交。前端 toast 提示预约成功，任务与预约列表即时可见。
  - `send_now`（错过预约后「立即发送」）：显式覆盖，动作记为 `missed_booking_send_now`；同样写 attempt、24 小时计数与覆盖事件。
  - `discard`（「丢弃」或「取消预约」）：回执转 `cancelled`（`message = 已丢弃这次预约。`），清空预约字段；若任务没有其它可继续项，任务转 `cancelled`（`error = 预约已丢弃。`）；不影响同任务其它账号。

**预约（`wait` 到点自动发）**

- 预约表示：任务 `queued` 且回执 `pending`、带 `wait_until` / `wait_until_epoch_seconds`；回执 `rate_limit.wait_booking = {registered_at, wait_until, wait_until_epoch_seconds, auto: true}`，提交后追加 `submitted_at`。
- 可见可取消：`GET /api/publish/bookings` 返回所有等待中 / 到点 / 错过 / 到点再命中的预约（平台、账号、成片标题、本地预约时间、状态、可执行动作）；发布页「到点自动发预约」卡片展示列表并提供「取消预约」；发布任务的回执行也显示「取消预约」/「处理提醒」。
- 跨重启保留：预约直接持久化在 `state.publish_tasks` 的回执中，重启不丢；未到点的预约在启动恢复时保持 `queued` / `pending`，由 worker 轮询调度器到点入队，只执行一次（`_booking_enqueued` 去重；再次预约 / 重试时清除对应去重键）。
- 到点自动提交成功：前端轮询对比 `rate_limit.wait_booking.submitted_at` 与回执终态，首次看到成功 / 失败时以 toast 通知（`localStorage` 按 `task:receipt:submitted_at:status` 去重），并在回执行显示「到点自动发已于 HH:MM 提交」。
- 到点再次命中：不静默失败、不自动顺延；回执 / 任务转 `needs_decision`（`wait_due_hit = true`），重新弹出提醒；用户可再次选择「到点自动发」登记新的最早可发时刻，或「现在仍要发」显式覆盖。
- 应用未运行时到点：下次启动恢复时，对 `queued` 任务中已过 `wait_until_epoch_seconds` 的 `pending` 预约转 `needs_decision`，保留原预约时间并置 `rate_limit.wait_missed = true` / `wait_missed_at` / `previous_wait_until`，回执 `message = 预约已到点（…，本地时间），应用当时未运行。`、`hint = 请选择「立即发送」或「丢弃」`，任务 `status = needs_decision`、`error = 有预约已到点，应用当时未运行。`，不自动提交；启动后首轮轮询弹出「预约已到点，应用当时未运行」提醒框，按钮为「立即发送 / 丢弃」（预约卡片与回执行同样保留这两个操作）。
- 若应用在任务运行期间退出：正在提交的回执按旧规则置 `failed`（结果未知），同任务中未来到点的 `pending` 预约置 `cancelled` 并说明原因（不会留在不可调度的状态）。

**状态与契约复用**：桌面沿用 #22 已加入共享契约的 `needs_decision` 状态与 `rate_limit*` / `wait_until*` 字段（任务与回执 schema 已允许）；未新增任务 / 回执状态。桌面回执的 `rate_limit` 内部扩展字段：`decision`、`source`、`reason`、`override_intent`、`override_event`、`wait_booking`、`wait_due_hit`、`previous_wait_until`、`wait_missed`、`wait_missed_at`。

### 5.3 风险提示（界面必须展示）

1. **仅发布自有内容**：只使用自己拍摄、制作或已获授权的内容；不提供去水印、去 AI 标识或对抗查重功能。
2. **控制发布频率**：展示当前 `min_interval_minutes` / `max_per_account_per_day` 默认值；新账号建议更低频率。
3. **账号风险自负**：自动化发布可能触发二次验证、限流或封禁；登录态过期属正常现象，需重新扫码。

### 5.4 账号状态

- `unknown`（初始）→ 检测 / 登录结果更新为 `valid` / `expired` / `error`。
- 登录成功 → `valid`；检测返回 `invalid` → `expired`；发布失败且输出含登录类词 → 账号置 `expired`。
- 账号对外视图可包含 `cookie_present` / `cookie_file` 等桌面诊断字段（仅本地界面），但 schema v1、迁移包与导出数据只保留非敏感元数据（见 [storage-schema-v1.md](./storage-schema-v1.md)、[migration-package.md](./migration-package.md)）。

### 5.5 定时发布（共享核心，issue #25）

- **创建**：`publish.create_task`（payload：`data_dir`、`platform`、`alias`、`video_task_id`、`video_index`、`video_path`、`title`、`desc`、`tags`、`schedule`、`now`、`tz_offset_minutes`）。内部走 `publish::create_publish_task`：`schedule` 非空时**跳过当前冷却检查**（仍校验 2h～14d），生成 `status=queued`、`schedule=YYYY-MM-DD HH:MM`、回执 `pending` 的任务并写入 `task.created`；不调用发布端口。
- **待发布视图**：`tasks.overview` 的 `publish_tasks[]` 暴露 `schedule`、`wait_until`、`rate_limit_decision`、`created_at`、`video_task_id`、`video_index`；同时暴露只读 `accounts[]`（`id/platform/alias/status/status_message/last_checked`，不含敏感字段）供宿主界面选用真实账号。
- **取消**：`publish.cancel_task`（`data_dir`、`task_id`）只允许 `status=queued` 的任务：任务 `queued → cancelled`、回执 `pending → cancelled`（`message=用户已取消定时发布。`），写 `task.cancelled` 事件（`reason/schedule/at`）；已运行/已结束任务报错拒绝。
- **到点提交**：`publishRunTask` payload 携带 `task_id` 时不再新建任务，直接对已存在的定时任务运行 `run_publish_task_with_persist_and_options`（`now` / `tz_offset_minutes` / `rate_limit_decision` 可注入）；提交前命中频率保护返回 `needs_decision`（不置 `blocked`，交互由 #26 接入）。
- **Android 调度**：创建后在 `AlarmManager.setExactAndAllowWhileIdle` 设最近一条待发布的到点唤醒（无精确闹钟权限时降级 `setAndAllowWhileIdle`）；App 存活则自动经 `TaskHostService` 提交并通知结果，App 不在则只发系统通知、点按才提交；待发布条目来自共享状态，跨重启保留。
- **不参与崩溃续跑**：`status=queued` 且 `schedule` 非空的待发布任务不属于 `in_flight` / `resumable`（`tasks.overview` 与 `resume_all` 均排除），App 冷启动的自动续跑不会提前提交它；只有到点闹钟或用户点按通知才会运行该任务。同一任务 15 秒内只允许发起一次定时提交（`ScheduleScheduler` 防重入），避免点按通知打开 App 时 `onResume sync()` 重复提交。
- **账号管理与删除**：`publish.remove_account`（`data_dir`、`account_id`）从 `state.accounts` 移除设备账号记录；若仍有针对该账号的 `queued/running/pending` 发布任务则返回 `account_in_use`（先取消/等待结束再删）。Android 端第 3 步「管理账号」按钮与首屏「本机状态 → 发布账号」行打开账号管理：列出全部账号（别名、平台、状态、最近检查），支持「检查」（`PublishWebActivity action=check`）、「重新登录」（`action=login`）、「删除」，以及「添加账号」：输入新别名 → `publish.validate_alias` 校验 → `PublishWebActivity action=login` 扫码登录成功后由 `ensure_account` 写入新账号。

## 6. 桌面遗留映射（现状）

| 契约 | 桌面实现 | 状态 |
| --- | --- | --- |
| 平台能力表、字段/定时/别名校验、标签解析、失败提示分类 | `platforms.py` / `publishing.py` | 一致（legacy seam 契约用例） |
| 回执提交前检查、完成映射、重试、持久化 | `PublishingMixin` + `AppCore` | 一致（含假 `sau` 端到端测试）；#23 已接入共享核心频率预检 / 决策 / 预约调度，旧 `_rate_limit_locked` 已删除 |
| 频率保护（间隔 / 24 小时上限 / 本地时间提示 / 决策参数 / 预约） | `PublishingMixin._rate_limit_preflight_locked` → `publish.rate_limit_preflight`；决策接口 `decide_publish_rate_limit`；预约列表 `list_publish_bookings` + worker `_tick_publish_bookings` | 共享核心为唯一判断来源（#22）；桌面提醒 / 取消 / 到点 / 跨重启 / 错过提醒已按 §5.2 接入（#23） |
| 发布端口 | `SauRuntime`（CLI 子进程、cookie 文件、二维码 PNG） | 已隔离在 `mixfleet/publish/sau.py`；#07 已收编：vendored sau（固定 commit）+ `publish-runtime.lock` 预检 + 防腐层契约测试 |
| `outcome_unknown` | 通过 message / hint 文本表达 | legacy seam 推导；#06 显式持久化 |
