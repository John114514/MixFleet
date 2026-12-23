# 25: Android 发布对象/账号真实化 + 定时发布

**What to build:** 手机端第 3 步不再写死旧成片和「测试号」：发布对象指向最近一次成功成片，账号取设备真实账号（唯一有效账号自动选用，多个则让用户选，没有账号给出可行动文案）。发布卡片并列提供「立即发布」和「定时发布」；定时发布用系统日期 + 时间选择器（精确到分钟）并带「今晚 20:00」「明早 08:00」两个快捷按钮，时间沿用本地格式 `YYYY-MM-DD HH:MM` 与 2 小时～14 天校验，越界提示最早/最晚可设时间。创建定时发布后生成「待发布」条目（时间、账号、成片），在发布卡片与首屏「本机状态」可见、可取消、跨重启保留；首版不支持原地改时间。到点执行：App 存活则自动提交并通知结果；App 不在则到点发系统通知，点一下才提交（先做原型实验确认 HyperOS 精确闹钟与后台限制，不可靠则退化为到点通知提醒）。定时发布创建时不检查当前冷却（依赖 #22 的核心语义），到点提交前命中频率保护的交互在 #26 接入。

**Blocked by:** #22 频率保护收编进共享核心（唯一一份逻辑）、#24 Android 端真混剪（最多 3 个视频 + 1 个配乐）

**Status:** done

- [x] 发布对象自动取最新成片，账号取设备真实账号；不再出现写死路径与「测试号」
- [x] 第 3 步可随时选立即发布或定时发布；定时选择器带「今晚 20:00」「明早 08:00」快捷按钮，2h–14d 越界即时提示最早/最晚可设时间
- [x] 创建定时发布生成待发布条目，发布卡片与首页「本机状态」可见可取消，跨重启保留
- [x] 到点 App 存活自动提交并通知；App 不在时到点发系统通知、点按提交；测试时钟可验证到点行为
- [x] 原型实验记录：SAF 单选音频/多选视频、HyperOS 精确闹钟与通知点按可靠性
- [x] 定时创建不被当前冷却拦；真机截图 + uiautomator XML 覆盖定时选择、待发布、取消、深色；既有 adb 通道回归通过

## 实现与验证摘要（2026-12-23）

**共享核心（`shared-core/`）**
- `publish.create_task` / `publish.cancel_task` 两个 op；`validate_schedule` 越界提示同时包含最早与最晚可设本地时间；overview 暴露 `schedule/wait_until/rate_limit_decision/video_*` 和只读 `accounts[]`；`publishRunTask` 支持用 `task_id` 运行已创建定时任务并注入测试时钟/频率决策；新增 `tests/publish_schedule.rs` 5 个用例。
- 修复验证中发现的缺陷：`queued` 且 `schedule` 非空的待发布任务此前被 `in_flight_ids` / `resume_all` 当成崩溃中断任务，冷启动会自动提前提交；现已在 `tasks.rs` 排除并加单测断言。

**Android（`shared-core/android/`，0.4.0 / versionCode 3，APK `dist/mixfleet-probe-25c.apk`）**
- 发布卡改为最近成功成片 + 真实账号（0/1/多账号三态，多账号选择持久化），并列「立即发布 / 定时发布」；定时面板含系统 `DatePickerDialog`+`TimePickerDialog`、快捷按钮、2h–14d 校验；待发布列表可取消并跨重启保留；首屏「本机状态」新增待发布行。
- `schedule/` 新增 `DebugClock`、`ScheduleStore`、`ScheduleNotifier`、`ScheduleAlarmReceiver`、`ScheduleScheduler`；`TaskHostService` 新增 `ACTION_RUN_SCHEDULED` 与结果通知；`ScheduleScheduler` 增加同一任务 15 秒防重入，修复点按通知打开 App 时 `onResume sync()` 重复提交。

**真机验证（Xiaomi 23127PN0CC / HyperOS OS4.0.2.0.XNCCNXM / Android 17）**
- 截图 + XML：单/多/无/过期账号、定时面板、快捷时间、越界提示（最早/最晚）、系统日期选择器、待发布创建/重启保留/取消、App 存活自动提交结果、点按等价入口结果、SAF 单选音频/多选视频、深色模式、adb 回归结果。
- 到点：真实 `AlarmManager` 精确闹钟（`exactAllowReason=policy_permission`）约 5 秒后触发；App 存活 → `auto_submit` → 发布端口 → 结果通知事件；进程不在 → `notify_only` → `schedule_notification_posted`，等价点按后才提交。测试时钟用 `clock_set/clock_reset`。
- SAF 原型：HyperOS 文件选择器对单选音频（无 `EXTRA_ALLOW_MULTIPLE`）与多选视频都显示「预览(0/100)」，系统 UI 不强制单选，需应用侧校验返回条数；当前槽位仍按 #24 单选。
- 限制（如实记录）：自动化环境无法授予 `POST_NOTIFICATIONS`（`pm grant` 被 SecurityException、`appops` 无效），通知栏不可见，故以事件/通道 dumpsys 取证；`input tap/keyevent` 被 `INJECT_EVENTS` 拒绝，点按用等价 `host_action=schedule_tap`；无真实登录 Cookie，到点与立即发布均得到 `login_expired` 失败回执，未验证真实上传成功；日期选择器仅截到日期步骤，时间步骤因无法注入点击未自动截图。
- 既有 adb 通道回归：`run_manifest` 混剪完成（`mix_0004`，产出 `out/mix_0004/slice_001.mp4`）；`run_publish` 在带显式视频/账号参数时到达发布端口（无参数因移除写死默认而预期失败）；`publish_now` 有效账号时提交、账号已过期时 `no_valid_account` 拦截。
- 完整报告与证据索引：`docs/reports/android-schedule-publish/README.md`（截图 `screenshots/`、XML `dumps/`、日志 `logs/`、构建/测试产物 `artifacts/`）。

**补充（用户反馈「没有看到管理账号的地方」）**
- Android 补充账号管理入口与弹窗（APK `dist/mixfleet-probe-25e.apk`）：第 3 步发布卡始终显示「管理账号（N）」按钮，首屏「本机状态」新增「发布账号」行；弹窗列出全部账号（别名/平台/状态/备注/上次检查），支持「检查」「重新登录」「删除」和「添加账号」（输入新别名 → 核心 `publish.validate_alias` → 打开抖音扫码登录页，成功后写入新账号）。
- 共享核心新增 `publish.remove_account`（账号仍有 `queued/running/pending` 任务时返回 `account_in_use` 拒绝删除）；`tests/publish_schedule.rs` 增至 6 个用例并全部通过。
- 真机截图+XML：`25_account_entry_step3`、`26_home_account_row`、`27_account_manager_multi`、`28_account_deleted`、`29_account_delete_blocked_pending`、`30_account_login_new`、`31_account_add_dialog`；限制：弹窗按钮通过等价 `host_action=account_*` 验证，未完成真实扫码登录写入，删除只移除本机账号记录不清 WebView Cookie。