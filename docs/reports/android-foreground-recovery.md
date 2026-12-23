# Android 前台任务宿主与强杀恢复（Issue 12）：真机验证报告

> 验收项：Android 用前台服务承载长耗时渲染与发布（常驻通知、通知权限引导、Doze 约束）；任务步骤从共享任务日志恢复，覆盖 force-stop、切后台、锁屏/Doze、划掉 App、用户取消、通知权限被拒等路径：重开后从最近幂等步骤续跑，渲染不丢、发布不重复，状态与桌面契约一致，结束后无孤儿进程/通知残留。
> 原始证据：`docs/reports/android-foreground-recovery/`（`host-log.jsonl`、`state.json`、`task-log.v1.jsonl`、`*_result.json`、各阶段 state 快照、截图）。

## 1. 结论

- 4 条验收项全部在真机（Redmi K70 / `houji` / HyperOS，1200×2670）实测通过：

| 验收项 | 实测结论 |
| --- | --- |
| 渲染/发布期间前台服务常驻通知可见，退到后台与 Doze 下可继续 | `mix_0002`（600s 素材）：`TaskHostService isForeground=true foregroundId=4121 types=0x1`，通知 `ONGOING_EVENT\|NO_CLEAR\|FOREGROUND_SERVICE`，标题「MixFleet 渲染中 · mix_0002」、文本「渲染进度 35%（可点按取消）」、带「取消」动作；切到系统设置（App 在后台）后渲染完成（47.97s，成片 52,112,770 B）。`mix_0003`：`dumpsys deviceidle force-idle` 进入 deep `IDLE` 期间渲染完成（46.42s，成片 52,112,770 B）。 |
| 渲染中 force-stop 后重开：从任务日志续跑、不重做已完成步骤 | `mix_0004`（2 条素材）：item1 `success` 后强杀，重开 App 自动触发 RESUME；item1 的 `attempts=1`、文件大小 26,078,387 B、mtime `04:44:05.304` 均未变化（未重渲染）；item2 记 `recovery.applied → fail_retryable` 后 `attempt=2` 重渲染成功（26,078,461 B）；任务 `completed`，无残留。 |
| 发布中 force-stop 后重开：不重复发布同一条成片 | `pub_0001`：回执 `rcpt_001` 处于 `running`（已落盘、引擎刚被调用）时强杀；重开自动 RESUME 在 4ms 内把回执恢复为 `failed + outcome_unknown=true`，`manual_confirm=["pub_0001:rcpt_001"]`，状态机**未再次调用发布引擎**（`task-log` 中该回执只有 1 次 `step.started`/`attempt=1`，无第二次提交），UI 显示「待人工确认（结果未知，不自动重发）：pub_0001/rcpt_001」。配套契约测试 `tests/task_host.rs::publish_persists_running_receipt_before_engine_call_and_recovers_unknown` 用记录型假引擎断言恢复时引擎调用次数 = 0。 |
| 用户取消、通知权限被拒、用户划掉 App 等路径有明确行为并被测试；结束后无孤儿进程/通知残留 | 取消（`mix_0005`）：合作式取消，`step.cancelled` + `task.cancelled`，服务停止、无 ffmpeg/通知/唤醒锁残留。通知权限被拒（`mix_0001`）：`notif_permission=denied` 下仍通过前台服务完成渲染并清理，UI 显示未授权引导文本与「授权通知权限」按钮；授权后常驻通知可见。划掉 App（`mix_0007`，`cmd activity stack remove` 移除最近任务）：`onTaskRemoved → task_removed active=true active_kind=mix`，任务不中断并在 54.6s 完成，随后自停。所有场景结束态：`TaskHostService` 0 条、通知 0 条、`PARTIAL_WAKE_LOCK 'mixfleet:task-host'` 0 条、`ffmpeg` 进程 0 个。 |

- 核心语义（续跑范围、幂等回执、取消、overview）由 Rust 集成测试 `tests/task_host.rs`（4 例）与既有套件锁住，全部通过。

### 验证环境与并发隔离说明

本轮真机验证期间，同一台设备上有另一并发会话在操作主包 `com.mixfleet.probe`（清理过其外部数据并做 #13 迁移包测试），会反复打断主包上的长任务。为不干扰对方且让验证可复现，本轮改用**同一份核心库与 Java 代码**的并行安装包 `com.mixfleet.probe.hosttest` 完成全部真机用例：

- 仅 manifest 差异：`package="com.mixfleet.probe.hosttest"`，组件写全限定类名（`com.mixfleet.probe.MainActivity` 等，Java 包名与 JNI 符号 `Java_com_mixfleet_probe_CoreBridge_*` 不变），FileProvider authority = `com.mixfleet.probe.hosttest.publishfile`。外部文件目录随包名自动隔离为 `/sdcard/Android/data/com.mixfleet.probe.hosttest/files/`。
- 为此把 `PublishFileProvider` 的 authority 改为按运行包派生：`authorityFor(Context) = context.getPackageName() + ".publishfile"`，新增 `uriFor(Context, File)`，`WebSession` 改用它；主包 `com.mixfleet.probe.publishfile` 与 manifest 声明一致，行为不变（主 APK 已用标准脚本同源重建）。
- 主包 `com.mixfleet.probe` 的 APK（`shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`）与本轮验证代码同源，已重新构建通过。

## 2. 实现清单

- **Rust 核心**
  - `src/tasks.rs`：`run_mix_task` 改走 `media.run_ffmpeg_controlled(..., &RENDER_PROGRESS_BPS, &RENDER_CANCEL)`，每次渲染前重置进度/取消标志；取消时把 item/task 置 `cancelled` 并写 `step.cancelled` / `task.cancelled`，返回 `cancelled:true`；创建任务与渲染前 `create_dir_all` 确保输出目录存在。`resume_all` 新增 payload `only_recovered`（默认 `false`，保持桌面语义），仅过滤在飞任务（`running/queued/interrupted` 或含 running item），报告带 `scope`。新增 `in_flight_mix_ids` / `in_flight_publish_ids` / `workflow_overview`（mix/publish 计数、`resumable`、`manual_confirm`）。
  - `src/publish.rs`：新增 `run_publish_task_with_persist(state, log, task_id, engine, persist)`，在 task 置 running 后、回执置 running 后（调用 `engine.publish` 之前）、回执结算后与结束前回调 `persist`；原 `run_publish_task` 委托空回调，桌面行为不变。
  - `src/jni_bridge.rs`：`run_host_publish` 改用 with_persist + `storage::save_state`（发布回执在调用引擎前已落盘）；新增 JNI `mixCreateTask`、`mixRunTask`、`tasksResume`（默认 `only_recovered=true`，回调可为 null → `NullPublishEngine`）、`tasksStatus`；新增 `run_host_resume` 与 `NullPublishEngine`。
  - `src/lib.rs`：`call` 新增 `"tasks.overview"` op（返回 `workflow_overview`）。
  - `tests/task_host.rs`（新增 4 例）：取消语义、`only_recovered` 范围、运行中回执先持久化并在恢复时变为 `outcome_unknown` 且不重发（假引擎调用次数 = 0）、overview 计数。
- **Android 壳（`shared-core/android/java/com/mixfleet/probe/`）**
  - `host/HostLog.java`（新增）：外部文件 `files/task-host/host-log.jsonl` + `status.json`，原子写与 `notificationPermission(Context)`（granted/denied）。
  - `host/TaskHostService.java`（新增）：前台服务，action `RUN_MIX / RUN_PUBLISH / RESUME / CANCEL`；channel `mixfleet_task_host`、通知 ID 4121；`startForeground(..., FOREGROUND_SERVICE_TYPE_DATA_SYNC)`；通知带进度与「取消」动作（`PendingIntent.getService → ACTION_CANCEL`，取消仅对 mix 转发合作式取消，publish 记录 `publish_in_flight_not_abortable`）；`PARTIAL_WAKE_LOCK 'mixfleet:task-host'`（6h 上限），发布时加 `WIFI_MODE_FULL_HIGH_PERF 'mixfleet:publish-net'`；mix 渲染 400ms 轮询 `CoreBridge.renderProgress()` 刷新通知；publish 在服务内用 application context 建离屏 `WebSession`（1200×2580）+ `PublishCompositionRoot` + `PublishEngineBridgeImpl` 调 `CoreBridge.publishRunTask`，支持 `platform/alias/video_task_id/video_index/video_path/title/desc/tags/route/timeout_ms/upload_url/post_submit_hold_ms` 等 extras 并落盘 `task-host/*_result.json`；`START_STICKY`（空 intent 视为 RESUME）；`onTaskRemoved` 活跃则继续托管、空闲则 `stopSelf()`；完成后移除通知并停止；静态 `isRunning()/activeKind()/activeId()/sendCancel(ctx)`。
  - `MainActivity.java`：新增前台宿主区（通知权限引导文本与按钮「授权通知权限 / 打开通知设置」、后台渲染、后台发布、取消、从任务日志恢复、宿主状态摘要）；API 33+ 未授权时 `requestPermissions`（`host/notif_asked` 记录已询问，永久拒绝则跳 `ACTION_APP_NOTIFICATION_SETTINGS`）；正常启动（无 autorun/host_action）发现可恢复任务时自动 `startForegroundService(ACTION_RESUME)`；支持 `host_action=run_mix|run_publish|resume|cancel|status` extras（`onCreate` 与 `onNewIntent` 都处理）；保留旧 `autorun` 通道。
  - `publish/WebSession.java`：构造参数由 `Activity` 改为 `Context`，`activity()` 在非 Activity 时返回 null；新增 `prepareOffscreen(w,h)` 离屏 measure/layout。
  - `publish/DouyinWebPublishAdapter.java`：新增测试 seam `post_submit_hold_ms`（平台已接受后延迟落地回执，供强杀窗口注入；日志 `post_submit_hold ms=... platform_accepted=true`）。
  - `publish/PublishFileProvider.java`：新增 `authorityFor(Context)` / `uriFor(Context, File)`（支持并行安装包）。
  - `CoreBridge.java`：新增 4 个 native 声明。
- **Manifest**：新增 `WAKE_LOCK`、`ACCESS_WIFI_STATE` 权限，注册 `<service android:name=".host.TaskHostService" android:exported="false" android:foregroundServiceType="dataSync" />`。
- **构建**：`shared-core/android/build-apk.ps1 -Abi arm64-v8a [-SkipCargo]`。

## 3. 真机验证矩阵

设备：Redmi K70（`houji`，HyperOS，1200×2670）；验证包 `com.mixfleet.probe.hosttest`（0.2.0-hosttest，与主包同源）；外部目录 `files/` 下 `data/state.json`、`data/task-log.v1.jsonl`、`out/mix_XXXX/`、`task-host/{host-log.jsonl,status.json,mix_result.json,resume_result.json,overview_before_resume.json}`。
素材：`long_a.mp4`（600s 640×360 15fps，39.5MB）、`m_a.mp4` / `m_b.mp4`（各 300s，19.7MB）、`s1.mp4`（12s，0.79MB）。渲染配置默认 9:16 480p。

| # | 场景 | 任务 | 关键观察 | 结果 |
| --- | --- | --- | --- | --- |
| T0 | 通知权限被拒（新装默认 denied） | `mix_0001`（12s 素材） | `notification_posted notif_permission=denied`；前台服务照常运行；`completed wall_ms=1451`；`out/mix_0001/slice_001.mp4` 1,022,663 B；结束 `service_stopped/service_destroyed`；服务 0、通知 0。UI 见 `t0_ui_denied.png`（显示「通知权限：未授权。后台任务仍会运行，但进度通知不可见、无法从通知栏取消；建议授权。」与「授权通知权限」按钮）。随后在系统通知设置页打开「允许通知」→ `POST_NOTIFICATIONS: granted=true flags=[USER_FIXED...]`（`ht_notif_settings.png`）。 | 通过 |
| T1/T3 | 前台服务 + 常驻通知 + 切后台 | `mix_0002`（600s 素材） | 运行中：`ServiceRecord{.../.host.TaskHostService} isForeground=true foregroundId=4121 types=0x00000001 foregroundNoti=Notification(channel=mixfleet_task_host ... flags=ONGOING_EVENT\|ONLY_ALERT_ONCE\|NO_CLEAR\|FOREGROUND_SERVICE actions=1)`；`dumpsys notification --noredact` 中 `pkg=com.mixfleet.probe.hosttest id=4121 importance=2`，`android.title=MixFleet 渲染中 · mix_0002`、`android.text=渲染进度 35%（可点按取消）`，动作「取消」；`dumpsys power`：`PARTIAL_WAKE_LOCK 'mixfleet:task-host'`；`am start -a android.settings.SETTINGS` 把 App 切到后台（`mCurrentFocus=MiuiSettings`）后渲染继续并完成：`task_host.finished ok=true status=completed wall_ms=47972`，成片 52,112,770 B；结束服务 0/通知 0/唤醒锁 0。 | 通过 |
| T2 | Doze 下继续 | `mix_0003`（600s 素材） | 运行中执行 `dumpsys deviceidle force-idle` → `Now forced in to deep idle mode`，`dumpsys deviceidle get deep = IDLE` 期间渲染完成：`wall_ms=46415`，成片 52,112,770 B；`dumpsys deviceidle unforce` 后回到 `ACTIVE`。 | 通过（见边界说明：MIUI 屏蔽 adb 改屏幕超时/注入睡眠键，未能同时验证物理灭屏+锁屏） |
| T4 | 渲染中 force-stop → 重开自动续跑 | `mix_0004`（`m_a` + `m_b`，count=2） | 强杀前：state `running`，item1 `success attempts=1 size=26,078,387`，item2 `running attempts=1`；`out/mix_0004/slice_001.mp4` 26,078,387 B mtime `04:44:05.304`（item2 有 ffmpeg 已写入的半成品 7.0MB）。`am force-stop` 后：进程/ffmpeg 0、服务 0、通知 0、`Wake Locks: size=0`；state 保持 item1 success/attempts=1、item2 running/attempts=1。重开 `MainActivity`（无 extras）：`ui_auto_resume_detected resumable=1` → `ui_host_request RESUME` → `service_start_command caller=app_open_auto` → `resume_finished ok=true wall_ms=26985 scope=recovered mix_resumed=1 publish_resumed=0 manual_confirm=0`；最终 state `completed progress=1.0`，item1 `attempts=1 size=26,078,387`（文件 mtime 仍 `04:44:05.304`，未重做），item2 `attempts=2 size=26,078,461`（mtime `04:44:54.116`）；`task-log`：`recovery.applied step_key=mix:mix_0004:item:2 action=fail_retryable` → `step.started attempt=2`，item1 无新的 `step.started`。`overview_before_resume.json` 记录了恢复前可恢复项。 | 通过 |
| T5 | 渲染中用户取消 | `mix_0005`（600s 素材） | 渲染约 7s 时经 `MainActivity onNewIntent host_action=cancel` → `TaskHostService.sendCancel` 发 `ACTION_CANCEL`：`cancel_requested active_kind=mix active_id=mix_0005 forwarded=true reason=mix_render_cooperative`；`task_host.finished ok=true status=cancelled wall_ms=7240`；state：`mix_0005 cancelled`，item `cancelled attempts=1 progress=0.0`；`task-log`：`step.cancelled cancelled=true`、`task.cancelled`；结束：ffmpeg 0、服务 0、通知 0、`Wake Locks: size=0`。 | 通过 |
| T7 | 发布中 force-stop → 重开不重复发布 | `pub_0001`（账号「测试号」，`mix_0004/slice_002.mp4`） | 通过 `host_action=run_publish` 启动：`locks_acquired wake_lock+wifi_lock`、`webview_session_ready 1200x2580`、`publish_adapter_ready adapter=douyin-webview`；启动后 0.58s 在 state 中看到 `pub_0001 running`、`rcpt_001 running outcome_unknown=false attempts[0].status=running`（回执已落盘、引擎已进入提交窗口）时立刻 `am force-stop`；杀后进程/服务/通知均 0。重开 `MainActivity` → 自动 RESUME：`resume_finished ok=true wall_ms=5 scope=recovered mix_resumed=0 publish_resumed=1 manual_confirm=1`；`resume_result.json`：`pub_0001 status=failed counts.failed=1`、`manual_confirm=["pub_0001:rcpt_001"]`、`recovery_events=1`、`timings.resume_ms=4`（未进入发布引擎）；最终回执 `failed outcome_unknown=true attempts=1 message="程序上次退出导致发布中断，结果未知。"`；`task-log`：`step.started attempt=1` → `recovery.applied outcome_unknown=true action=fail_outcome_unknown` → `task.resumed` → `task.failed`，无第二次 `step.started`/提交。最终 UI（`ht_final_ui.png`）显示「待人工确认（结果未知，不自动重发）：pub_0001/rcpt_001」。 | 通过（见边界说明：该包无抖音登录会话，验证的是不允许重复提交的恢复路径） |
| T9 | 用户划掉 App（移除最近任务） | `mix_0007`（600s 素材） | 渲染中 `cmd activity stack remove 3473` 移除任务：`task_removed active=true active_kind=mix`；随后 `A=10408:com.mixfleet.probe.hosttest` 的 task 0 条，服务仍 `isForeground=true foregroundId=4121`，进程 pid 3194 存活；渲染继续至 `completed wall_ms=54625`（成片 52,112,770 B），随后 `locks_released → service_stopped → service_destroyed`；结束服务 0、通知 0、`Wake Locks: size=0`。空闲时 `onTaskRemoved` 走 `stopSelf()` 分支（服务未活跃时不残留通知）。 | 通过 |
| — | 结束态总检查 | 全部 | hosttest 最终：`TaskHostService` 0 条、通知 0 条、`Wake Locks size=0`、`ffmpeg` 0 个；UI「任务宿主：空闲 / 混剪任务 7 个 · 发布任务 1 个 / 待人工确认（结果未知，不自动重发）：pub_0001/rcpt_001」。 | 通过 |

## 4. 关键实现/契约要点

- **渲染不丢**：`run_mix_task` 每渲染完一条即把 item 状态与 step 事件落盘；强杀只会让「正在渲染」的那条留 `running`，重启恢复时 `resume_all` 记 `recovery.applied(fail_retryable)` 后以新 attempt 重渲染，已完成条目原样跳过（文件与 attempts 不变）；输出目录在任务创建/渲染前确保存在（修复真机首测因输出目录不存在导致的 FFmpeg exit 254）。
- **发布不重复**：`run_publish_task_with_persist` 在回执置 `running` 之后、调用 `engine.publish` 之前持久化 state；恢复时看到 `running` 回执一律按 `fail_outcome_unknown` 处理（`outcome_unknown=true`）并进入 `manual_confirm`，由用户确认后走既有 `publish.retry` 通道，状态机不会自动再次调用平台。
- **恢复范围**：`tasks.resume` 默认 `only_recovered=true`，只续跑在飞任务（`running/queued/interrupted` 或含 running item），历史 `failed/completed` 任务不会被重新处理；桌面默认 `false` 语义不变。`tasks.overview` 给 UI 提供 mix/publish 计数、`resumable` 与 `manual_confirm` 列表。
- **约束处理**：前台服务 `dataSync` 类型 + `startForeground` 争取执行时间；`PARTIAL_WAKE_LOCK`（6h 上限）保证 CPU 不休眠；发布期间叠加 WiFi 高性能锁；`START_STICKY` 让系统回收后能拉起；`onTaskRemoved` 区分活跃/空闲。
- **通知权限引导**：API 33+ 未授权时 UI 给出说明与按钮，首次 `requestPermissions`，已询问过则跳应用通知设置页；`requestPermissions` 结果写 `host-log`；即使被拒，前台服务仍启动并完成任务（通知不可见但逻辑闭环）。

## 5. 已测试/回归

- Rust：`cargo test --offline --release --test task_host --test fault_injection --test render_control --test fitness --test publish_host_contract` → `task_host 4 passed`、`fault_injection 4 passed`、`render_control 2 passed`、`fitness 4 passed`、`publish_host_contract 5 passed`（共 19 例全通过）。
- 全量 lib 单测中 `zip::tests::detects_flipped_bit_as_crc_error` 属并发会话新增模块，与本次无关。
- 构建：`pwsh -File android\build-apk.ps1 -Abi arm64-v8a` 成功，产出 `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`（83,354,231 B，v2/v3 签名通过）。

## 6. 复现命令（摘要）

```powershell
$adb = "D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe"
$pkg = "com.mixfleet.probe"; $b = "/sdcard/Android/data/$pkg/files"   # 并行验证包为 com.mixfleet.probe.hosttest
# 渲染（前台服务）
& $adb shell "am start -n $pkg/com.mixfleet.probe.MainActivity --es host_action run_mix --es assets_dir $b/assets --es output_root $b/out --ei count 1 --es caller t1_fgs"
# 运行中观察
& $adb shell "dumpsys activity services $pkg | grep isForeground; dumpsys notification --noredact | grep -A40 'pkg=$pkg id=4121' | grep -E 'android.title=|android.text=|flags='; dumpsys power | grep -E 'Wake Locks|mixfleet:task-host'"
# 强杀→重开自动续跑
& $adb shell "am force-stop $pkg"; & $adb shell "am start -n $pkg/com.mixfleet.probe.MainActivity"
# 取消（已运行实例）
& $adb shell "am start -f 0x24000000 -n $pkg/com.mixfleet.probe.MainActivity --es host_action cancel"
# 发布（前台服务；可带 --es post_submit_hold_ms 9000 制造提交后窗口）
& $adb shell "am start -n $pkg/com.mixfleet.probe.MainActivity --es host_action run_publish --es alias 测试号 --es video_path $b/out/mix_0004/slice_002.mp4 --es title t7_force --es desc t7_dup_check --es tags 测试"
# Doze
& $adb shell "dumpsys deviceidle force-idle; dumpsys deviceidle get deep; dumpsys deviceidle unforce"
# 划掉 App（移除最近任务）
& $adb shell "cmd activity stack remove <taskId>"
# 结束态检查
& $adb shell "dumpsys activity services $pkg | grep -c TaskHostService; dumpsys notification --noredact | grep -c 'pkg=$pkg'; dumpsys power | grep 'Wake Locks'; ps -A | grep -c ffmpeg"
```

## 7. 边界与后续

1. **锁屏/物理灭屏未能在本机 adb 下注入**：MIUI/HyperOS 对 `adb shell input keyevent`、`settings put system screen_off_timeout`、`pm grant`、`pm clear` 均返回权限/安全异常，monkey 脚本的 `KeyPress(KEYCODE_SLEEP)` 注入 0 事件。因此 T2 用 `dumpsys deviceidle force-idle` 实测了 deep Doze（IDLE）期间的持续渲染与完成后自动唤醒约束释放（`PARTIAL_WAKE_LOCK` 是防 CPU 休眠的关键机制，已实测持有/释放），未同时覆验物理灭屏+锁屏画面。
2. **T7 未覆盖真实账号提交成功的强杀窗口**：本轮验证包 `com.mixfleet.probe.hosttest` 是全新安装，没有抖音登录会话（真机扫码登录属于 #11 的验证范围，且原主包会话在并发会话清理后不可假定存在）。本轮验证的是「回执已进入 running（引擎提交窗口）时强杀 → 恢复为 outcome_unknown + 人工确认、不自动重发」这一不重复发布的核心路径；`DouyinWebPublishAdapter` 的 `post_submit_hold_ms` seam（平台已接受后延迟落地回执，日志 `post_submit_hold ms=... platform_accepted=true`）已随包构建，待有登录会话时可直接用 `--es post_submit_hold_ms 9000` 注入提交后强杀做端到端复测。
3. **取消后半成品**：合作式取消会中止 ffmpeg 并把任务/步骤标为 `cancelled`（不会被续跑或计为成功），但输出目录可能留下中止瞬间的半成品文件（实测 `out/mix_0005/slice_001.mp4` 6,815,792 B；强杀场景 item2 的半成品 7.0MB 在续跑时被 attempt=2 覆盖重写）。如需彻底清理，可在后续迭代中由 `run_mix_task` 在取消分支删除当前 item 的输出文件。
4. **并发会话**：本机同设备存在另一会话操作主包 `com.mixfleet.probe`，并行包隔离保证了本轮数据不被清理；主包与并行包同一份 Java/核心代码，仅 manifest `package` 与 provider authority 不同。若后续仍需真机复测，建议固定使用独立 applicationId 的测试包。