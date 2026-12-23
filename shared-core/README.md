# shared-core — MixFleet 共享核心 v1（Rust）

选定裁决见 `docs/adr/001-shared-core-stack-decision.md`（ADR-001：Rust 共享核心 + 双端 FFI）。本 crate 是 issue #06 交付的 v1：从 `prototype-c-rust/core` 骨架提升而来，补齐持久化任务日志、force-stop 续跑、发布幂等、v0→v1 数据迁移与架构适应度约束。

## 目录结构

```
shared-core/
├── Cargo.toml              name=mixfleet-core, version=1.0.0, feature "cli-tools"(default)
├── src/
│   ├── lib.rs              C ABI `mf_call` JSON 信封 + ops 分发表；Android JNI 走 jni_bridge
│   ├── jni_bridge.rs       Android JNI 入口（仅 android target 编译）
│   ├── ports.rs            MediaTools trait + ProbeInfo/RenderOutcome + FakeMediaTools（确定性测试端口）
│   ├── cli_tools.rs        唯一允许 spawn 进程的模块（#[cfg(feature="cli-tools")]），default_media_tools()
│   ├── planner.rs          混剪计划（mixfleet.mix-plan）
│   ├── render.rs           渲染规格（mixfleet.render-spec，令牌路径）
│   ├── slice.rs            竖切编排：run_vertical_slice_with(payload, &dyn MediaTools)
│   ├── tasks.rs            生产任务 runner：run_mix_task / resume_all / create_mix_task_from_plan
│   ├── publish.rs          发布端口、回执状态机、runtime lock
│   ├── states.rs           任务状态机（词表、迁移、崩溃恢复、幂等步骤策略）
│   ├── storage.rs          state/settings 持久化（唯一允许 fs::rename 的模块之一）
│   ├── upgrade.rs          v0→v1 迁移：upgrade_state_document / upgrade_settings_document /
│   │                       upgrade_data_dir / rollback_v0（备份不覆盖、幂等 no-op、enum 降级报告）
│   ├── settings.rs         设置 6 键 + legacy sau_* contract 视图
│   ├── platforms.rs        五平台能力行
│   ├── migration.rs        迁移包清单契约（导出投影、排除键/路径、内容凭据特征）
│   ├── zip.rs              自实现 PKZIP 读写（STORE/DEFLATE、CRC-32 校验、拒绝加密/ZIP64/分卷/非法路径）
│   ├── package.rs          迁移包 export / import / inspect：校验、回基路径、确定性冲突合并与冲突报告
│   └── error.rs            {"code","message","hint"} 错误信封
├── tests/
│   ├── contract_cases.rs   契约执行器：直接读 ../contracts/cases/*.json 与 golden/*.json
│   ├── fault_injection.rs  force-stop 续跑 / 发布幂等 / running 恢复 / resume 幂等（4 例）
│   ├── migration_v0.rs     v0→v1 迁移（5 例）
│   ├── migration_package.rs 迁移包导出/导入/冲突/篡改/夹带 cookies（13 例）
│   ├── publish_host_contract.rs 发布宿主契约（5 例）
│   ├── task_host.rs        Android 前台任务宿主 / 强杀恢复对应的核心任务日志契约（4 例）
│   └── fitness.rs          架构适应度：进程 token 只许 cli_tools.rs、JNI 只许 jni_bridge.rs、
│                           extern "C" 只许 lib.rs+jni_bridge.rs、fs::rename 只许 storage.rs+upgrade.rs+package.rs、
│                           端口必须 trait+fake、tasks/publish 必须记录 step.* 事件（4 例）
├── android/                Android 壳（CoreBridge.java、MainActivity.java、AndroidManifest、debug.jks、
│                           res/ 布局与样式 token：values{,-night}/colors|dimens|strings|themes、layout/activity_main.xml、drawable/）
├── scripts/build-android.sh  构建脚本（bash，可复现文档；本机无 bash 时按下方 pwsh 步骤执行）
└── report/                 验证产物：APK、metrics-android.json、android-checks.md
```

## 桌面（Windows）验证

```powershell
cd shared-core
cargo test --offline --release   # contract_cases 9/9、fault_injection 4/4、migration_v0 5/5、fitness 4/4
```

契约执行器直接消费仓库根 `contracts/` 的用例与黄金基线，不复制用例。

## Android x86_64 构建与模拟器自检（pwsh 步骤）

工具链位置（本仓库约定一律放 D 盘）：NDK r27c + SDK 35 + JDK17 在 `D:\mf-probe-c-toolchain`；FFmpeg 动态库 `libffmpeg_exec.so` / `libffprobe_exec.so` 在该目录根；emulator + system image（android-35 default x86_64）在 `D:\MixFleet-android-probe\sdk`。

```powershell
# 1) 交叉编译
$BIN="D:\mf-probe-c-toolchain\android-ndk-r27c\toolchains\llvm\prebuilt\windows-x86_64\bin"
$env:CARGO_TARGET_X86_64_LINUX_ANDROID_LINKER="$BIN\x86_64-linux-android34-clang.cmd"
$env:CC_x86_64_linux_android="$BIN\x86_64-linux-android34-clang.cmd"
$env:AR_x86_64_linux_android="$BIN\llvm-ar.exe"
cargo build --offline --release --target x86_64-linux-android
# 产物: target\x86_64-linux-android\release\libmixfleet_core.so (~1.38 MiB)

# 2) 打包：aapt2 link → javac(-source 8, 需 JAVA_HOME 指向 JDK17) → d8(需 JAVA_HOME 且 PATH 含其 bin)
#    → python 打包 base.apk + classes.dex + lib/<abi>/*.so(FFmpeg 两个库 STORED)
#    → zipalign -f -p 4 → apksigner sign --ks android/debug.jks --ks-pass pass:android
#    完整流程见 scripts/build-android.sh（bash 版）或 issue #06 的验证记录。

# 3) 模拟器自检（无头）
& "D:\MixFleet-android-probe\sdk\emulator\emulator.exe" -avd <avd名> -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect
adb install -r report\mixfleet-core-x86_64-ffmpeg.apk
adb push 真实测试视频 /sdcard/Android/data/com.mixfleet.probe/files/assets/body.mp4
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun checks   # 契约自检 8 项
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun slice    # 完整竖切
adb pull /sdcard/Android/data/com.mixfleet.probe/files/metrics-android.json report\
```

注意：`plan.contract` 与完整竖切需要 `assets/` 里有真实视频（`plan.create` 只检查扩展名，但渲染前会 ffprobe）；无效文件会得到契约正确的 `media_probe_error` 信封。模拟器手动创建 AVD 时需绕过 avdmanager 对 emulator package.xml 的校验（手工写 `%USERPROFILE%\.android\avd\<name>.avd\config.ini`）。

## Android arm64 真机渲染（issue #10）

见 `report/android-render-arm64.md`：`ABI=arm64-v8a` 构建、SAF 导入、进度/取消（`run_ffmpeg_controlled` + `renderProgress`/`cancelRender` JNI）、MediaStore 播放、与桌面黄金成片比对 PASS、性能基线（真机 ≈3,890 ms/min 素材，冷启动 <35ms）。比对工具 `contracts/tools/compare_cross_platform.py`。

## Android 前台任务宿主与强杀恢复（issue #12）

见 `docs/reports/android-foreground-recovery.md`：`TaskHostService` 前台服务（`dataSync`、通知 `mixfleet_task_host` / id 4121、进度 + 取消动作、`PARTIAL_WAKE_LOCK mixfleet:task-host`、发布加 WiFi 锁、`START_STICKY`、`onTaskRemoved` 活跃继续/空闲自停）承载渲染与发布；`MainActivity` 提供通知权限引导与恢复入口，正常启动发现可恢复任务自动 `ACTION_RESUME`。JNI 新增 `mixCreateTask` / `mixRunTask` / `tasksResume`（默认 `only_recovered=true`）/ `tasksStatus`，core 新增 `tasks.overview` op；发布走 `run_publish_task_with_persist`（回执 running 并在调用引擎前落盘，恢复时记 `outcome_unknown` 进 `manual_confirm`，不自动重发）。`PublishFileProvider.authorityFor(Context)` 按运行包派生 authority，可打并行 applicationId 测试包共存验证。真机覆盖：通知权限 denied/granted、切后台、deep Doze（`force-idle`）、渲染中 force-stop 续跑（已完成 item 不重做）、发布中 force-stop 不重复、取消、移除最近任务，结束无孤儿进程/通知/唤醒锁；Rust 侧 `tests/task_host.rs` 4 例。

## 双端迁移包（issue #13）

契约见 `docs/contracts/migration-package.md`（清单、排除规则、导入校验顺序、冲突合并规则）。三个 op：`migration.export` / `migration.import` / `migration.inspect`；桌面 CLI：

```powershell
mixfleet-cli migration export --data <data_dir> --out <output_dir> --package <out.zip> [--source desktop|android] [--no-media]
mixfleet-cli migration import --data <data_dir> --out <output_dir> --package <in.zip> [--dry-run]
mixfleet-cli migration inspect --package <in.zip>
```

Android 壳 `MainActivity` 增加「导出迁移包（SAF 保存 zip）」「导入迁移包（SAF 选择 zip）」两个入口（`ACTION_CREATE_DOCUMENT` / `ACTION_OPEN_DOCUMENT`），以及 adb 驱动通道 `--es autorun export_pkg [--es package_out <path>]` / `--es autorun import_pkg [--es package_path <path>]`（结果 JSON 写到 `files/migration-{export,import}-result.json`）。真机往返验证记录见 `docs/reports/android-migration-package.md`。

## Android 界面重塑 0.3.0（issue #20）

见 `docs/reports/android-ui-redesign.md`（子目录 `docs/reports/android-ui-redesign/`：`00-inventory.md` 功能等价底账、`01-style-spike.md` 样式底座 spike、`02-ia-drafts.md` 信息架构草案与用户拍板结论、`03-verification.md` 真机回归、`before|after` 截图/布局 XML/度量）。

- 壳层界面改为 **`res/` 资源驱动**（`android/res/`：`values/` + `values-night/` 颜色 token、`dimens` 间距/圆角/字阶、`strings` 全量中文文案、`themes`（`AppTheme` parent `Theme.Material.Light.NoActionBar` / 夜间 `Theme.Material.NoActionBar`）、`layout/activity_main.xml`、20 个 `drawable`（卡片/按钮/胶囊/步骤条/进度条/图标），无新依赖（纯 framework，不引 AndroidX/Material、不引 Gradle/Kotlin），APK 仅 +38,444 B）。
- 信息架构按用户拍板：**B 三步流水线**（顶部状态胶囊 + 可点击步骤条 ①选素材 ②混剪 ③发布，可直接跳到发布）→ 当前步一张卡片 + 一个主按钮 → 「本机状态」卡（后台任务/最近成片/素材）→ 底部「高级 ›」折叠（后台任务宿主 / 迁移包 / 通知权限 / 恢复任务 / 调试日志）；品牌色科技蓝 `#1668E3`；文案直白精简；待人工确认置顶橙色警示条。支持系统深色模式与 edge-to-edge 安全区。
- `MainActivity` 行为（SAF 导入、竖切/取消、播放、前台任务宿主、强杀恢复、迁移包、契约自检）与 adb 自治通道（`autorun=checks|slice|canceltest|export_pkg|import_pkg`、`host_action=cancel|resume|status|run_mix|run_publish`、`ffmpeg/ffprobe`）保持不变；`android:launchMode="singleTop"` 使热启动的 `host_action` extra 经 `onNewIntent` 生效。新增仅用于取证的 UI extra：`--ei ui_step 1|2|3`、`--ez ui_advanced true`、`--es ui_scroll bottom|<px>`。
- 构建：`build-apk.ps1` 的 `[2/6]` 先 `aapt2 compile --dir android\res` 再 `aapt2 link -R`（`scripts/build-android.sh` 已同步）；产物 `report/mixfleet-core-arm64-v8a-ffmpeg.apk`（0.3.0 / versionCode 2，83,392,675 B，sha256 `0f0c0c8246091ca507ffddeb18e09dd637330475cc60e73db35eceabbf9cc07a`）。
- 真机（Redmi K70 / Android 17）：冷启 5 次中位 153 ms（基线 125 ms）、gfxinfo 35 帧 / 1 janky / p50 5 ms / p90 24 ms、PSS 88.3 MB；对比度 44 组全部 PASS；`cargo test --offline` 53 例全部通过。

## 架构约束（fitness 测试强制）

- 核心模块（ports/planner/render/tasks/publish/states/storage/upgrade/settings/platforms/error/slice）禁止进程启动、JNI、平台专用 API。
- spawn 只能在 `cli_tools.rs`（cli-tools feature 门控）；JNI 只能在 `jni_bridge.rs`；`extern "C"` 只能在 `lib.rs` 与 `jni_bridge.rs`。
- 所有媒体能力经 `MediaTools` trait 暴露，测试用 `FakeMediaTools` 确定性替换；桌面与 Android 组合根各自装配真实适配器。
- `tasks.rs` / `publish.rs` 每个步骤必须写 `step.*` 任务日志事件并即刻 `save_state`。
