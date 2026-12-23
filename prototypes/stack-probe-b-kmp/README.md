# 技术栈竖切原型 B：KMP 共享模块

对应 issue `#03`（`.scratch/multi-platform-core/issues/03-stack-probe-b-kmp.md`）。
本原型**只用于选型**；不合并为正式实现。

## 结构

```
prototypes/stack-probe-b-kmp/
├── shared/                      Kotlin Multiplatform 共享核心（commonMain，零平台 API）
│   ├── Contracts.kt             v1 JSON 契约 DTO + 严格 JSON 比较器
│   ├── Ports.kt                 平台无关端口（Clock/Probe/Render/Font/Publish/Storage/Settings）
│   ├── TaskStateMachine.kt      状态词表、迁移表、幂等步骤键、崩溃恢复规则
│   ├── MixPlanner.kt            自然排序、选项归一化、配对与变体轮转、警告
│   ├── RenderSpecBuilder.kt     令牌化 FFmpeg 滤镜图与参数（等价桌面 builder.py）
│   ├── PublishContract.kt       平台能力、字段/定时/别名校验、回执状态与失败提示
│   ├── StorageSchema.kt         settings v1 / state.json / task-log.v1.jsonl
│   ├── VerticalSlice.kt         导入 → 混剪 1 条 → 发布端口回执 的统一编排
│   ├── jvmMain/                 JvmClock + 契约目录定位
│   ├── androidMain/             AndroidClock + assets 契约读取
│   └── commonTest/              直接读取 ../../contracts/{cases,golden} 的契约测试
├── desktopApp/                  桌面 JVM 组合根 + FFmpeg/FFprobe 子进程适配器 + fake 发布引擎
├── androidApp/                  Compose 壳 + MediaMetadataRetriever + JNI FFmpeg 桥接骨架
└── reports/                     实测指标输出
```

## 环境依赖

- JDK 17+（本次实测：Temurin 17.0.21.1，安装在 `D:/mixfleet-toolchain/jdk/jdk-17.0.21.1+2`）
- Gradle 8.10.2（本次实测：`D:/mixfleet-toolchain/gradle-8.10.2`）
- FFmpeg / FFprobe：仓库自带 `runtime/ffmpeg/bin/ffmpeg.exe`、`ffprobe.exe`（或 `MIXFLEET_FFMPEG` / `MIXFLEET_FFPROBE`）
- Android 目标（可选，需补装）：Android SDK 35 + NDK 26+ + CMake 3.22 + `libffmpegkit.so`（arm64-v8a）

## 可复现命令（桌面 JVM：无需 Android SDK）

```bash
export JAVA_HOME="D:/mixfleet-toolchain/jdk/jdk-17.0.21.1+2"
export PATH="$JAVA_HOME/bin:$PATH"
GRADLE="/d/mixfleet-toolchain/gradle/gradle-8.10.2/bin/gradle"
REPO="C:/Users/84052/WorkBuddy/2026-12-22-18-02-55/MixFleet"
PROBE="$REPO/prototypes/stack-probe-b-kmp"

# 1) 共享核心契约测试（直接跑仓库 contracts/cases 与 contracts/golden）
"$GRADLE" -p "$PROBE" :shared:jvmTest --console=plain

# 2) 桌面竖切（2 秒素材，快速验证导入 → 混剪 → 发布回执）
"$GRADLE" -p "$PROBE" :desktopApp:runSlice --console=plain

# 3) 桌面竖切（60 秒素材，采集单分钟素材渲染耗时与冷启动）
"$GRADLE" -p "$PROBE" :desktopApp:runSlice --args="--benchmark-60s" --console=plain
```

指标写入 `reports/desktop-metrics.json`；任务日志与成片写入系统临时目录的 `mixfleet-probe-b-out/`（可用 `-Dmixfleet.probe.out=<dir>` 覆盖）。

## Android arm64-v8a 构建（需 SDK/NDK/FFmpeg 原生库）

```bash
export ANDROID_HOME="<Android SDK 路径>"
"$GRADLE" -p "$PROBE" -PwithAndroid=true :androidApp:assembleArm64-v8aDebug --console=plain
# APK 输出：androidApp/build/outputs/apk/arm64-v8a/debug/androidApp-arm64-v8a-debug.apk
```

`androidApp/src/main/cpp/ffmpeg_bridge.cpp` 通过 `dlopen("libffmpegkit.so")` + `dlsym("ffmpegkit_execute")` 接入原生 FFmpeg；issue `#10` 将决定最终 Android FFmpeg 发行版与硬链接方式。
