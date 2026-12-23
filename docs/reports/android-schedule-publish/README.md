# #25 Android 真机发布 + 定时发布：实现与真机验证报告

- 日期：2026-12-23
- 真机：Xiaomi `23127PN0CC`（`houji`），HyperOS `OS4.0.2.0.XNCCNXM`，Android 17（SDK 37）
- 被测安装包：`shared-core/android/dist/mixfleet-probe-25e.apk`（`versionCode=3` / `versionName=0.4.0`，arm64-v8a，debug 签名，SHA-256 `DE46B8A2B5573F9FB2478E5C7885ECD07C709DB597EC70F4EA13CB7FB5207F10`；在 25c 基础上补充了账号管理入口，见 §2.1）
- 共享核心：`shared-core`，`cargo test --offline` 全部通过（含 `tests/publish_schedule.rs` 5 个新增用例）
- 说明：本报告所有结论以真机实际输出（截图 / uiautomator XML / logcat / dumpsys）为准；受自动化环境限制未能直接取证的部分在「限制与诚实说明」中逐条列出。

---

## 1. 交付内容

### 1.1 共享核心（Rust）

| 文件 | 变更 |
| --- | --- |
| `shared-core/src/platforms.rs` | `validate_schedule` 越界提示同时给出最早与最晚可设本地时间（太近：`最早可设为 …（最晚可设为 …）`；太远：`最晚可设为 …（最早可设为 …）`） |
| `shared-core/src/publish.rs` | 新增 `cancel_publish_task`（只允许 `queued`，任务/回执置 `cancelled`，写 `task.cancelled`）；新增 `remove_account`（删除账号记录；仍有 `queued/running/pending` 任务时返回 `account_in_use`） |
| `shared-core/src/tasks.rs` | overview 的 `publish_tasks[]` 新增 `video_task_id/video_index/schedule/wait_until/wait_until_epoch_seconds/rate_limit_decision/created_at`，新增只读 `accounts[]`；**待发布（`queued` + `schedule` 非空）不再计入 `in_flight` / `resumable`**，`resume_all` 也排除它（验证中发现的提前提交缺陷修复） |
| `shared-core/src/lib.rs` | 新增 op `publish.create_task`（创建时跳过当前冷却，账号不存在/已过期分别返回 `publish_account_missing` / `publish_login_expired`）、`publish.cancel_task` 与 `publish.remove_account` |
| `shared-core/src/jni_bridge.rs` | `publishRunTask` 支持 payload 携带 `task_id` 运行已有定时任务（不新建），支持注入 `now`、`tz_offset_minutes`、`rate_limit_decision/source/reason` |
| `shared-core/tests/publish_schedule.rs` | 6 个用例：定时创建跳过当前冷却并持久化、越界提示含最早/最晚时间、取消、到点运行已有任务、到点命中频率保护返回 `needs_decision`、删除账号被待发布任务拦截/取消后可删；并断言待发布不出现在 `resumable` |

### 1.2 Android（`shared-core/android`）

| 文件 | 变更 |
| --- | --- |
| `java/.../schedule/DebugClock.java` | 持久化测试时钟偏移，可注入/重置（`setLocalNow`/`nowIso`/`nowLocal`/`parseLocalMs`/`tzOffsetMinutes`） |
| `java/.../schedule/ScheduleStore.java` | 通过 `tasks.overview` 读取最近成功成片、queued 且 `schedule` 非空的待发布条目、valid 账号 |
| `java/.../schedule/ScheduleNotifier.java` | 通知通道 `mixfleet_schedule_due`（到点）与 `mixfleet_publish_result`（结果），记录 `schedule_notification_posted` / `schedule_result_notification_posted` |
| `java/.../schedule/ScheduleAlarmReceiver.java` | 处理 `com.mixfleet.probe.schedule.ALARM` 与 `BOOT_COMPLETED`，`goAsync` 线程调用调度器 |
| `java/.../schedule/ScheduleScheduler.java` | `sync`：取最早未来待发布，`setExactAndAllowWhileIdle`（无权限降级 `setAndAllowWhileIdle`）；`handleAlarm`：App 存活 → `ACTION_RUN_SCHEDULED` 自动提交，否则只发到点通知；**同一任务 15 秒防重入**（验证中修复：点按通知打开 App 时 `onResume sync()` 重复提交） |
| `java/.../host/TaskHostService.java` | 新增 `ACTION_RUN_SCHEDULED`；`handleRunPublish` 支持 `task_id` 运行已有定时任务；payload 带 `now`/`tz_offset_minutes`；移除写死的「测试号/mix_0001」；结束后 `ScheduleNotifier.notifyResult`；`finally` 同步下一次闹钟 |
| `java/.../MainActivity.java` | 第 3 步发布卡：最近成功成片 + 真实账号（0 个可行动文案并可跳转扫码登录；1 个自动选用；多个列表选择并持久化）；**「管理账号」按钮（始终显示）+ 首屏「本机状态 → 发布账号」行打开账号管理弹窗**；并列「立即发布 / 定时发布」；定时面板：系统 `DatePickerDialog` + `TimePickerDialog`、快捷按钮「今晚 20:00 / 明早 08:00」、2h～14d 校验、确认创建；待发布列表可取消；首屏「本机状态」新增待发布行；`onResume` 同步闹钟；adb 通道 `clock_set/clock_reset/ui_account/ui_schedule_panel/ui_schedule_value/ui_open_picker/publish_now/schedule_open/schedule_set/schedule_quick/schedule_pick/schedule_confirm/schedule_cancel/schedule_tap/schedule_sync/schedule_tick/account_open/account_add_open/account_login/account_check/account_delete/account_validate_alias` |
| `res/layout/activity_main.xml`、`res/values/strings.xml` | 新增账号列表、登录按钮、管理账号按钮、本机状态「发布账号」行、定时面板、待发布列表、`row_pending` 与完整中文文案 |
| `java/.../schedule/ScheduleStore.java` | 新增 `allAccounts(overview)`（账号管理列出全部账号，不止 valid） |
| `AndroidManifest.xml` | 新增 `USE_EXACT_ALARM`、`SCHEDULE_EXACT_ALARM`、`RECEIVE_BOOT_COMPLETED`，注册 `.schedule.ScheduleAlarmReceiver`，版本 0.4.0 |

### 1.3 文档与报告

- 契约：`docs/contracts/publish-and-accounts.md` §3.2 更新，新增 §5.5「定时发布」（并补充「不参与崩溃续跑」与防重入说明）。
- 本报告：`docs/reports/android-schedule-publish/README.md`。
- issue：`.scratch/multi-platform-core/issues/25-android-real-publish-and-scheduled.md` 已勾选完成项并追加实现与验证摘要。

---

## 2. 验收对照

| 验收项 | 结果 | 真机证据 |
| --- | --- | --- |
| 发布对象自动取最近成功成片，账号取设备真实账号；不再出现写死路径与「测试号」 | 通过 | `01_step3_single_account`（slice_001.mp4 + 主号自动选用）、`02/03`（多账号列表与选择）、`04`（0 账号可行动文案 + 去扫码登录）、`05`（过期账号提示重新登录 + 按钮禁用）；`24b_adb_publish_now.log` 中 `ui_publish_now` 记录 video 为设备实际成片路径、alias 为主号 |
| 第 3 步并列立即/定时；快捷按钮「今晚 20:00 / 明早 08:00」；2h–14d 越界即时提示最早/最晚时间 | 通过 | `06`（面板初态、两快捷按钮、系统选择器按钮）、`07`（今晚 20:00 校验通过）、`08`（明早 08:00 校验通过）、`09`（太近：`最早可设为 2026-12-23 19:36（最晚可设为 2027-01-06 17:36）`）、`10`（太远：`最晚可设为 2027-01-06 17:36（最早可设为 2026-12-23 19:36）`）；对应 XML 与 `15`/`16` 日志 |
| 创建定时发布生成待发布条目，发布卡与首屏「本机状态」可见、可取消、跨重启保留 | 通过 | `12`（待发布 1 条 + 首屏待发布行显示时间/账号）、`13`（`am force-stop` 重启后仍为 1 条且账号仍有效，日志 `schedule_armed pending=1`）、`14`（取消后 0 条，日志 `schedule_cancelled` + `pending=0 mode=none`） |
| 到点 App 存活自动提交并通知结果 | 通过（真实 AlarmManager 到点） | `15_due_alive.log`：`clock_set 22:04:55` 后约 5 秒真实闹钟触发 → `schedule_alarm_fired app_alive=true` → `schedule_due action=auto_submit` → `task_host.start task_id=pub_0002 scheduled=true` → `task_host.finished` → `schedule_result_notification_posted`；`15_due_auto_submit_result` 截图 |
| 到点 App 不在：先发系统通知，点按才提交 | 通过（见限制说明：通知不可见、点按用等价入口取证） | `16_due_app_dead_notify.log`：进程已 `NO_PID` 后投递闹钟广播 → `schedule_due app_alive=false action=notify_only` → `schedule_notification_posted`（title `定时发布到点 · 主号`，text `点按立即提交：「slice_001.mp4」…`）；随后 `host_action=schedule_tap` 等价点按 → `task_host.start` → `task_host.finished` → `schedule_result_notification_posted`（`17_due_tap.log`，且仅执行一次，`skip_already_submitting` 防重入生效） |
| 测试时钟可验证到点行为 | 通过 | `clock_set`/`clock_reset`/`debug_clock_set`/`debug_clock_reset` 事件；测试结束已 `clock_reset` 恢复系统时间 |
| 定时创建不被当前冷却拦 | 通过（共享核心测试） | `tests/publish_schedule.rs::scheduled_create_skips_current_cooldown_and_persists_queued_task`：立即发布命中 `rate_limited`，同账号定时创建成功；到点命中冷却返回 `needs_decision`（`due_time_hit_returns_needs_decision_not_blocked`） |
| 原型实验：SAF 单选音频/多选视频 | 完成 | `18_saf_audio_single`（`audio/*`，无 `EXTRA_ALLOW_MULTIPLE`）、`19_saf_video_multi`（`video/*` + `EXTRA_ALLOW_MULTIPLE`）与 XML；见 §4.1 |
| 原型实验：HyperOS 精确闹钟与通知点按可靠性 | 完成 | `20_package_permissions.txt`、`20_dumpsys_alarm.txt`、`20_background_and_notif.txt`、`16_dumpsys_notification.txt`；见 §4.2 |
| 真机截图 + XML 覆盖定时选择、待发布、取消、深色 | 通过（时间选择器补遗见限制） | 截图/XML `01`–`19`、`22_dark_step3_schedule_pending`（深色模式步骤 3 + 定时面板 + 待发布） |
| 既有 adb 通道回归 | 通过 | `21_adb_run_manifest.log`（run_manifest → `mix_0004 completed`，`out/mix_0004/slice_001.mp4` 存在）；`23b_adb_run_publish_with_args.log`（带显式视频/账号参数 → `task_host.finished ok=true receipt failed login_expired`）；`24b_adb_publish_now.log`（UI 发布路径 → `ui_publish_now` → 发布回执 failed login_expired）；`23a`/`24a` 记录无参数/账号已过期时的行为 |

### 2.1 账号管理入口（用户反馈补充）

用户反馈「没有看到管理账号的地方」后补充（APK `mixfleet-probe-25e.apk`）：

- **入口 1**：第 3 步发布卡「立即发布」上方始终显示「管理账号（N）」按钮（原先只有 0 账号/过期时才出现「去扫码登录」，无法查看/切换/删除已有账号）。
- **入口 2**：首屏「本机状态」卡片新增「发布账号」行（显示「主号（已登录）· 共 2 个」或「未登录 · 点此管理」），任何步骤可直接点开。
- **账号管理弹窗**：顶部「共 N 个账号 · M 个可用」；每个账号显示「别名 · 平台 · 状态」与备注/上次检查时间，并提供「检查」（`PublishWebActivity action=check`）、「重新登录」（`action=login`）、「删除」（二次确认 → 核心 `publish.remove_account`）；底部「添加账号」输入新别名（默认建议「账号1/账号2…」并由核心 `publish.validate_alias` 校验、重名拦截）后打开抖音扫码登录页，登录成功由核心 `ensure_account` 写入新账号。
- **删除保护**：账号仍有待发布/进行中任务时核心返回 `account_in_use`，弹窗提示先取消待发布或等待发布结束（真机截图 29）。
- **真机取证**：`25_account_entry_step3`（「管理账号（2）」）、`26_home_account_row`（本机状态「发布账号」行）、`27_account_manager_multi`（2 账号管理弹窗）、`28_account_deleted`（删除「小号」后剩 1 个账号）、`29_account_delete_blocked_pending`（有待发布时拒绝删除）、`30_account_login_new`（别名「账号1」打开抖音扫码登录页）、`31_account_add_dialog`（添加账号别名弹窗）；对应 XML 同名在 `dumps/`。`account_deleted`、`account_delete_result`、`account_login_launch`、`account_check_launch`、`account_manager_open` 事件见各自 logcat。
- **限制**：受无法注入触摸限制，弹窗内的「检查/重新登录/删除/添加账号」按钮点击通过等价 `host_action=account_*` 验证；真实扫码登录需要用户用抖音 App 扫码完成（已确认打开登录页与记录别名，未在自动化中完成扫码）；删除只移除本机账号记录，不清理 WebView Cookie/抖音服务端登录态。

---

## 3. 真机验证过程中发现并修复的两个问题

1. **待发布被冷启动自动续跑提前提交**（共享核心）
   - 现象：强制停止后重新打开 App，日志出现 `ui_auto_resume_detected resumable=1` → `resume_finished publish_resumed=1`，待发布任务在到点前被跑掉，账号因此被置为过期、待发布列表清空。
   - 原因：`tasks.rs` 的 `in_flight_ids` 把所有 `status=queued` 的发布任务都视为崩溃中断；`ScheduleScheduler.sync` 的 `resumable` 列表也包含它。
   - 修复：`is_waiting_schedule`（`queued` 且 `schedule` 非空）在 `in_flight_ids` 与 `resume_all` 中一律排除；`publish_schedule.rs` 增加断言。修复后 `13_pending_after_restart` 显示重启后待发布仍在、账号仍为已登录，日志无 `ui_auto_resume_detected`。
2. **点按到点通知时重复提交**（Android 调度器）
   - 现象：`schedule_tap` 冷启动 MainActivity 时，`handleHostIntent` 发起一次提交，紧接着 `onResume → ScheduleScheduler.sync()` 看到同一任务仍为 `queued` 且已到点，又发起一次，日志出现两次 `task_host.start`。
   - 修复：`ScheduleScheduler` 记录最近一次发起提交的 `taskId` 与单调时钟，15 秒内同一任务在 `submitOrNotify` 直接记录 `schedule_due action=skip_already_submitting` 并返回。修复后 `17_due_tap.log` 只有一次 `task_host.start`。

（另：真机重新初始化时用 adb shell 创建的 `files/fixtures`、`files/data` 目录属主为 `shell`，App 读取报 `EACCES`；`chmod -R 777` 后恢复，这属于测试数据注入方式问题，不是应用缺陷。）

---

## 4. 原型实验结论

### 4.1 SAF 系统文件选择器（HyperOS）

- 实际处理 `OPEN_DOCUMENT` 的组件是 `com.android.fileexplorer/.picker.PickMainNavigatorActivity`（界面标题「安全访问」），并提供系统级隐私提示「应用仅可以访问您选择的文件，无法访问其他内容」。
- 单选音频（`-t audio/* -c OPENABLE --ez android.intent.extra.LOCAL_ONLY true`，未传 `EXTRA_ALLOW_MULTIPLE`）：仍显示多选复选框与底部「预览(0/100) + 确定」（截图 `18`、XML `18_saf_audio_single.xml`）。
- 多选视频（`-t video/*` + `--ez android.intent.extra.ALLOW_MULTIPLE true`）：同样的「预览(0/100) + 确定」，条目来自「最近」，包含系统可见的视频文件（截图 `19`、XML `19_saf_video_multi.xml`）。
- 结论：HyperOS 的 SAF 选择器**不会在 UI 上区分单选/多选**（上限 100），不能依赖系统 UI 保证单选。当前 App 的槽位选择仍按 issue #24 每个槽单选，选中后需在 `onActivityResult` 侧校验返回条数/仅取首条；多选视频可作为后续批量导入的候选项，本次仅做原型记录，未改业务逻辑。
- 备注：受 `INJECT_EVENTS` 限制无法用 adb 在系统选择器里点选文件并取回结果，实验只记录选择器本身的呈现与能力。

### 4.2 HyperOS 精确闹钟 / 后台限制 / 通知

- 权限：`USE_EXACT_ALARM: granted=true`、`RECEIVE_BOOT_COMPLETED: granted=true`、`SCHEDULE_EXACT_ALARM` 已声明；`ScheduleScheduler` 记录 `can_exact=true`。
- `dumpsys alarm` 可见已登记闹钟：`tag=*walarm*:com.mixfleet.probe.schedule.ALARM`、`type=RTC_WAKEUP`、`window=0`、`exactAllowReason=policy_permission`，即精确闹钟生效（`20_dumpsys_alarm.txt`）。
- 真机到点实测：把调试时钟推进到距到点约 5 秒后，`setExactAndAllowWhileIdle` 在约 5 秒后准时触发 `ScheduleAlarmReceiver`（日志 `15_due_alive.log`），说明 HyperOS 对持有 `USE_EXACT_ALARM` 的应用未拦截精确闹钟。
- 后台限制：进程不在时，闹钟广播仍能唤醒 Receiver 并执行 `goAsync` 工作，仅发通知、不启动前台服务（`16_due_app_dead_notify.log`），规避了 Android 12+ 后台启动 FGS 的限制；进程存活时由 `ACTION_RUN_SCHEDULED` 提交，验证可行。
- 通知权限：自动化环境无法授予 `POST_NOTIFICATIONS`（`pm grant` 抛 `SecurityException`、`adb install -g` 报缺 `INSTALL_GRANT_RUNTIME_PERMISSIONS`、`appops set --uid … allow` 后仍为 denied，最终 `dumpsys` 显示 `POST_NOTIFICATIONS: granted=false`、`AppSettings importance=NONE`）。因此通道虽已注册（`mixfleet_schedule_due` / `mixfleet_publish_result` / `mixfleet_task_host`），**通知不会出现在通知栏**；事件仍记录 `notif_permission=denied`、`notifications_enabled=false`。
- 点按可靠性：由于 `input tap/keyevent` 被 `INJECT_EVENTS` 拒绝，无法模拟真实触摸通知；改用与通知 `contentIntent` 相同的业务入口 `host_action=schedule_tap`（启动 `ACTION_RUN_SCHEDULED`）验证了「点按才提交」链路并记录结果通知事件。用户在真机上授予通知权限后，通知可正常展示与点按；此限制不影响代码路径的正确性，但本次未做真人点按取证。

---

## 5. 共享核心测试

`docs/reports/android-schedule-publish/artifacts/cargo_test_25.log`（完整 `cargo test --offline`）：

- 全部测试套件 `0 failed`；其中 `tests/publish_schedule.rs` 6 passed：`scheduled_create_skips_current_cooldown_and_persists_queued_task`、`schedule_bounds_report_earliest_and_latest_local_times`、`cancel_queued_scheduled_task_marks_it_cancelled_and_logs_event`、`due_time_run_submits_the_existing_scheduled_task`、`due_time_hit_returns_needs_decision_not_blocked`、`remove_account_is_blocked_by_pending_schedule_then_succeeds_after_cancel`。

---

## 6. 证据索引（`docs/reports/android-schedule-publish/`）

### 截图（`screenshots/`，同名 XML 在 `dumps/`，`16` 无界面故无 XML）

| 文件 | 内容 |
| --- | --- |
| `01_step3_single_account.png` | 单账号自动选用 + 最近成片 + 立即/定时并列 + 本机状态待发布行 |
| `02_step3_multi_account.png` / `03_step3_multi_selected.png` | 多账号列表与选择「小号」持久化 |
| `04_step3_no_account.png` | 0 账号：可行动文案 + 「去扫码登录」 |
| `05_step3_expired_account.png` | 账号过期提示重新登录，发布按钮禁用 |
| `06_schedule_panel_empty.png` | 定时面板初态、快捷按钮、系统选择器按钮 |
| `07_schedule_quick_tonight.png` / `08_schedule_quick_tomorrow.png` | 「今晚 20:00」「明早 08:00」校验通过 |
| `09_schedule_invalid_too_soon.png` / `10_schedule_invalid_too_far.png` | 越界提示同时给出最早与最晚可设时间 |
| `11_system_date_picker.png` | 系统 `DatePickerDialog`（以当前填写的定时日期打开） |
| `12_scheduled_created_pending.png` | 创建成功：待发布 1 条 + 首屏待发布行 |
| `13_pending_after_restart.png` | 强制停止重启后待发布保留、账号有效 |
| `14_schedule_cancelled.png` | 取消后待发布清空 |
| `15_due_auto_submit_result.png` | App 存活自动提交后的结果状态 |
| `17_due_tap_result.png` | 点按等价入口提交后的结果状态 |
| `18_saf_audio_single.png` / `19_saf_video_multi.png` | SAF 单选音频 / 多选视频选择器 |
| `22_dark_step3_schedule_pending.png` | 深色模式：步骤 3 + 定时面板 + 待发布 |
| `23a/23b/24/24b_*.png` | adb 回归各场景结果页 |
| `25_account_entry_step3.png` / `26_home_account_row.png` | 账号管理入口：第 3 步「管理账号（2）」按钮 / 本机状态「发布账号」行 |
| `27_account_manager_multi.png` | 账号管理弹窗（2 个账号：检查 / 重新登录 / 删除 / 添加账号） |
| `28_account_deleted.png` | 删除「小号」后弹窗与「发布账号」行更新为 1 个 |
| `29_account_delete_blocked_pending.png` | 账号有待发布任务时拒绝删除并提示先取消 |
| `30_account_login_new.png` | 输入新别名「账号1」后打开抖音创作者中心扫码登录页 |
| `31_account_add_dialog.png` | 「添加账号（扫码登录）」别名输入弹窗 |

### 日志（`logs/`）与产物（`artifacts/`）

| 文件 | 内容 |
| --- | --- |
| `15_due_alive.log` | 真实闹钟 + App 存活自动提交完整事件链 |
| `16_due_app_dead_notify.log` | 进程不在 → `notify_only` + `schedule_notification_posted` |
| `16_dumpsys_notification.txt` | 通知权限受限（`importance=NONE`）与已注册通道 |
| `17_due_tap.log` | 等价点按提交 + 防重入（`skip_already_submitting`） |
| `20_package_permissions.txt` | 版本、`USE_EXACT_ALARM granted=true`、`POST_NOTIFICATIONS granted=false` |
| `20_dumpsys_alarm.txt` | `*walarm*:com.mixfleet.probe.schedule.ALARM`，`RTC_WAKEUP window=0 exactAllowReason=policy_permission` |
| `20_background_and_notif.txt` | `appops POST_NOTIFICATION: ignore / allow` 记录 |
| `21_adb_run_manifest.log` | `run_manifest` 回归：`mix_0004 completed` |
| `23a_adb_run_publish_no_args.log` / `23b_adb_run_publish_with_args.log` | `run_publish` 无参数（移除写死默认后的预期失败）与带显式参数（到达发布端口） |
| `24a_adb_publish_now_no_valid_account.log` / `24b_adb_publish_now.log` | `publish_now` 无有效账号拦截 / 有效账号提交 |
| `artifacts/cargo_test_25.log` | 完整 Rust 测试日志 |
| `artifacts/build25e.log` | 最终 APK（含账号管理）构建日志 |
| `artifacts/apk-25e.sha256.txt` | 最终 APK SHA-256 与字节数 |

---

## 7. 限制与诚实说明

1. **通知不可见**：自动化环境无法授予 `POST_NOTIFICATIONS`（见 §4.2），因此到点通知与结果通知在真机通知栏里看不到；取证依赖 `schedule_notification_posted` / `schedule_result_notification_posted` 事件、通道注册信息和 `dumpsys notification`。真机人工授予通知权限后的通知展示与点击未在本次自动化中验证。
2. **点按用等价入口**：`input tap/keyevent` 被 HyperOS 拒绝（`INJECT_EVENTS`），无法真实点击通知；用 `host_action=schedule_tap`（与通知 `contentIntent` 相同的 `ACTION_RUN_SCHEDULED` 路径）验证。`enable_notification` 后通知 `contentIntent` 是否携带正确 extras 仅经代码审查，未做真人点按。
3. **未做真实成功发布**：测试账号为种子数据（无真实抖音登录 Cookie），到点提交与立即发布都真实执行到 `douyin-webview` 发布端口并得到 `login_expired` 回执、账号被置为过期；这验证了「自动提交 + 结果通知 + 失败回执」链路，但没有验证真实视频上传成功。需要真实扫码登录账号后在真机上复测成功路径。
4. **进程被系统杀死的场景用 force-stop + 显式广播模拟**：`am kill` 对前台/带 Activity 的进程无效，且 `force-stop` 会取消已登记闹钟；因此在时钟推进到临点后 `force-stop`（`pidof` 确认无进程），再向 `ScheduleAlarmReceiver` 发送显式 `com.mixfleet.probe.schedule.ALARM` 广播，以同一 Receiver/`handleAlarm` 路径验证 `app_alive=false` 的 `notify_only` 分支。真实「系统低内存杀进程后闹钟到点」未单独复现，但 Receiver 入口一致。
5. **时间选择器只截到日期步骤**：`DatePickerDialog` 确认后才会弹 `TimePickerDialog`；由于无法注入点击，未能自动点「确定」进入时间步骤，`TimePickerDialog` 代码路径仅经源码审查与 `schedule_picker_open` 事件确认。
6. **SAF 无法自动点选文件**：同上输入限制，仅记录选择器的标题、路径/最近列表与多选能力（`预览(0/100)`），未验证选回结果回调；单槽单选仍是 #24 的既有逻辑。
7. **fixtures 权限**：测试数据经 adb 注入到 `Android/data/.../files` 时目录属主为 shell，需要 `chmod -R 777` 才能被 App 读取；这是自动化注入方式导致，不是应用问题。
8. **多账号选择持久化**：`publish_ui.selected_account_id` 已验证在重启后仍选中「小号」（`03` → 后续流程）；本次单账号/过期/无账号状态通过替换 `state.json` 切换，非真实扫码。
9. **账号管理交互**：账号管理弹窗内的按钮无法用 adb 点按，操作通过 `host_action=account_add_open/account_open/account_delete/account_login/account_check` 等价入口验证；`account_check` 已确认打开 `PublishWebActivity action=check` 并记录 `account_check_launch`，但其真实网络检查结果与扫码登录成功写入新账号未在自动化中完成（需要真实抖音账号扫码）；删除账号仅移除本机 `state.accounts` 记录，不清理 WebView Cookie。

---

## 8. 复现步骤（关键命令）

```powershell
# 构建（Rust 已构建可加 -SkipCargo）
pwsh -NoProfile -File shared-core\android\build-apk.ps1 -Abi arm64-v8a `
  -Out C:\Users\84052\WorkBuddy\2026-12-22-18-02-55\MixFleet\shared-core\android\dist\mixfleet-probe-25e.apk
# 安装
D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe -s 5d521be1 install -r shared-core\android\dist\mixfleet-probe-25e.apk
# 场景入口（等价于界面按钮）
adb shell am start -n com.mixfleet.probe/.MainActivity --ei ui_step 3
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action clock_set --es now_local "2026-12-23 19:59:50"
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action schedule_set --es schedule_value "2026-12-23 22:05"
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action schedule_confirm
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action schedule_cancel --es task_id pub_0002
# 到点模拟：把时钟推进到 before-due-5s；App 存活则等真实闹钟；不在则 force-stop 后发显式广播
adb shell am broadcast --include-stopped-packages -a com.mixfleet.probe.schedule.ALARM -n com.mixfleet.probe/.schedule.ScheduleAlarmReceiver
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action schedule_tap --es task_id pub_0002
# 恢复系统时钟
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action clock_reset
```