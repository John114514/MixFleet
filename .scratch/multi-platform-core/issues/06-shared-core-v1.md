# 06: 共享核心 v1（选定技术栈）

**What to build:** 把选定的共享核心做成 v1：实现持久化任务日志与幂等步骤（渲染、发布各步骤可恢复、终态明确）、混剪计划与渲染契约、发布回执状态机、账号与风控规则校验、数据 schema v1 与迁移；平台差异全部退到端口后的适配器（渲染、存储、发布、通知、时钟、字体等）。桌面与 Android 跑同一套契约测试且全绿；通过故障注入（强杀/重启）验证任务不丢、不重复发布。

**Blocked by:** #01 共享契约、黄金基线与旧代码接缝、#05 技术栈选型裁决

**Status:** done（交付物在仓库根 `shared-core/`，验证记录见 `shared-core/report/android-checks.md`，2026-12-23）

- [x] 契约测试套件在桌面与 Android 两端全绿，黄金计划/渲染规格与成片基线与 01 的基线一致或在文档化容差内（桌面 cargo contract_cases 9/9 直接消费 `contracts/cases`+`golden`；Android x86_64 模拟器 JNI 契约自检 8/8，完整竖切真实 FFmpeg 渲染 exit 0，输出 480×854@30 与 render-spec 一致）
- [x] 任务日志逐步持久化；渲染中或发布中 force-stop 后重开能续跑并到达终态，发布步骤幂等不重复（`src/tasks.rs`：每步 `log.append`+`save_state`；`tests/fault_injection.rs` 4/4——渲染中强杀续跑不重跑已完成条目、发布中强杀 unknown 回执不重发+手动确认后恰好发一次、running 恢复、resume 幂等）
- [x] 旧桌面数据（v0 的 state/settings/任务/成片）迁移到 schema v1 不丢数据、可回滚（`src/upgrade.rs`：备份不覆盖、先转换后写、幂等 no-op、enum 词表外降级并写入报告、login 键排除并报告、五平台词表外拒绝静默迁移；`tests/migration_v0.rs` 5/5；`rollback_v0` 按备份字节恢复）
- [x] 架构适应度测试证明核心不引用平台专用 API，所有端口可用 fake 适配器替换做确定性测试（`tests/fitness.rs` 4/4：进程 token 只许 `cli_tools.rs`、JNI 只许 `jni_bridge.rs`、`extern "C"` 只许 `lib.rs`+`jni_bridge.rs`、`fs::rename` 只许 `storage.rs`+`upgrade.rs`、端口必须 trait+fake、tasks/publish 必须记录 `step.*` 事件）
- [x] 核心只通过端口暴露能力，桌面与 Android 组合根各自负责装配适配器（`ports.rs` 定义 `MediaTools` trait + FakeMediaTools；`cli_tools.rs` 为唯一 spawn 点且 feature 门控；Android 组合根 `android/java/com/mixfleet/probe/CoreBridge.java` 装配 JNI + 设备端 FFmpeg 库，桌面组合根装配 `default_media_tools()`）
