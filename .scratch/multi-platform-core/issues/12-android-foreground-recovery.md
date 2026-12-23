# 12: Android 前台任务宿主与强杀恢复

**What to build:** Android 端用前台服务承载长耗时的渲染与发布：常驻通知、通知权限引导、后台/Doze 约束处理；任务步骤从共享任务日志恢复。覆盖 App 被强杀（force-stop）、切后台、锁屏、用户划掉等场景：重开后从最近幂等步骤续跑，渲染不丢、发布不重复，状态与桌面契约一致。

**Blocked by:** #06 共享核心 v1（选定技术栈）、#10 Android 渲染竖切：FFmpeg + JNI、#11 Android 发布适配器：抖音扫码登录与发布

**Status:** done（见 `docs/reports/android-foreground-recovery.md`）

- [x] 渲染/发布期间前台服务常驻通知可见，退到后台与锁屏/Doze 下代表性任务可继续
- [x] 渲染中 force-stop 后重开：从任务日志续跑直至产出成片，不从头重做已完成步骤（或按幂等语义安全重做）
- [x] 发布中 force-stop 后重开：不重复发布同一条成片（用幂等回执或测试账号验证）
- [x] 用户取消、通知权限被拒、用户划掉 App 等路径有明确行为并被测试；结束后无孤儿进程/通知残留

## 实现与验证摘要

- 代码：`shared-core/src/tasks.rs`（受控渲染 + 合作式取消、输出目录 `create_dir_all`、`resume_all only_recovered`、`workflow_overview/in_flight_*`）、`src/publish.rs`（`run_publish_task_with_persist`，回执 running 并在调用引擎前持久化）、`src/jni_bridge.rs`（`mixCreateTask/mixRunTask/tasksResume/tasksStatus` + 恢复编排 `run_host_resume`、`NullPublishEngine`）、`src/lib.rs`（`tasks.overview`）、`android/java/com/mixfleet/probe/host/{HostLog,TaskHostService}.java`、`MainActivity.java`（宿主区、通知权限引导、自动恢复、`host_action` 通道）、`publish/WebSession.java`（`Context` 构造 + `prepareOffscreen`）、`publish/DouyinWebPublishAdapter.java`（`post_submit_hold_ms` seam）、`publish/PublishFileProvider.java`（按运行包派生 authority，支持并行安装包验证）、`android/AndroidManifest.xml`（`WAKE_LOCK`/`ACCESS_WIFI_STATE` + `TaskHostService` 声明）、`shared-core/tests/task_host.rs`（4 例，全通过）。
- 真机（Redmi K70 / HyperOS，1200×2670；因同设备有并发会话操作主包，验证用同源并行包 `com.mixfleet.probe.hosttest`，主 APK 同源重建）：
  - 前台服务常驻通知可见（`id=4121`，`isForeground=true`，`ONGOING_EVENT|NO_CLEAR|FOREGROUND_SERVICE`，进度文本 + 取消动作 + `mixfleet:task-host` 唤醒锁）；切后台后 600s 素材渲染完成（`mix_0002`，47.97s）；`dumpsys deviceidle force-idle` 进入 deep `IDLE` 期间完成（`mix_0003`，46.42s）。
  - 渲染中 `am force-stop` 后重开自动 RESUME 续跑（`mix_0004`）：已完成 item1 `attempts=1` 且文件 mtime/大小不变，item2 `recovery.applied(fail_retryable)` → `attempt=2` 重渲染成功；`mix_0005` 取消：`step.cancelled`+`task.cancelled`、服务/通知/唤醒锁/ffmpeg 无残留；`mix_0007` 移除最近任务：`task_removed active=true` 继续托管至完成。
  - 发布中 force-stop（`pub_0001`，回执 running 时强杀）→ 重开恢复 `outcome_unknown=true`、`manual_confirm=["pub_0001:rcpt_001"]`、4ms 内完成且未再次调用发布引擎（task-log 仅 1 次 `step.started/attempt=1`），不重复提交；`tests/task_host.rs` 以假引擎断言恢复时调用次数=0。
  - 通知权限被拒（新装默认 denied）下前台服务照常完成渲染并清理（`mix_0001`），UI 显示未授权引导与「授权通知权限」按钮，授权后通知可见。
- 原始证据：`docs/reports/android-foreground-recovery/`（`host-log.jsonl`、`state.json`、`task-log.v1.jsonl`、`overview_before_resume.json`、`resume_result.json`、各阶段 state 快照、截图）。
