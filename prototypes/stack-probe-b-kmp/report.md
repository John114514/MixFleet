# 原型 B 报告：Kotlin Multiplatform 共享模块

> 对应 issue `#03`（`.scratch/multi-platform-core/issues/03-stack-probe-b-kmp.md`）；与原型 A（Python + Chaquopy）、原型 C（Rust 核心 + 双端 FFI）使用同一组 `contracts/{cases,golden}` 竖切与指标口径。
> 状态：**桌面 JVM 竖切已实测通过；Android 侧为可构建骨架，真机指标因环境缺失未测（见 §4）**。原型只用于选型，不合并为正式实现。

## 1. 实现概要

| 层 | 位置 | 职责 |
| --- | --- | --- |
| 共享核心 | `shared/src/commonMain`（1,483 行） | 任务状态机与恢复语义、计划/渲染契约、发布端口与回执状态机、v1 存储 schema、竖切编排 `VerticalSlice` |
| 桌面适配器 | `desktopApp/src/main/kotlin`（270 行） | JVM 组合根、`FFprobe`/`FFmpeg` 子进程适配器、fake 发布引擎、JSON 状态与 JSONL 任务日志 |
| Android 适配器 | `androidApp/src/main`（219 行 Kotlin + 41 行 C++） | Compose 壳、`MediaMetadataRetriever` 探测、`FfmpegJniAdapter` + `libffmpegkit.so` JNI 桥接骨架、fake 发布引擎 |
| 契约测试 | `shared/src/commonTest`（297 行） | 直接读取仓库 `contracts/cases/*.json` 与 `contracts/golden/*.json`，不复制用例 |

`commonMain` 无 `java.*`、`android.*`、`subprocess` 依赖；唯一外部依赖为 `kotlinx-serialization-json:1.7.3`。

## 2. 契约符合性（KMP commonMain，JVM 目标实测）

`:shared:jvmTest`：**151 条断言全部通过，6 个套件全部 0 失败**（含 `render_spec.golden.json` 3 条精确匹配，滤镜图与全部 FFmpeg args 逐项一致）。

| 套件 | 通过数 | 结果 |
| --- | --- | --- |
| `plan.cases.json` | 9 | ✅ 与桌面 legacy seam 输出逐字段一致 |
| `render_spec.golden.json` | 3 | ✅ 精确一致（含 `filter_complex`、`args`、`title_text/file`） |
| `render_spec.cases.json` | 6 | ✅ |
| `task_state.cases.json` | 100 | ✅ 词表/迁移/终态/恢复/步骤键/outcome_unknown |
| `publish.cases.json` | 27 | ✅ 平台表/字段/定时/别名/失败提示 |
| `settings.cases.json` | 6 | ✅ 6 键共享设置默认值、钳制、强制与未知键忽略 |

## 3. 实测指标（桌面 JVM，Windows 11 amd64 / 16 核 / Temurin 17.0.21.1）

命令：`:desktopApp:runSlice --args="--benchmark-60s"`，原始记录见 `reports/desktop-metrics.json`。合成素材由 FFmpeg `lavfi` 生成（320×240@25fps，60 s，AAC 440Hz），渲染目标 480×854@30fps `libx264 veryfast crf 21`。

| 指标 | 候选 B（KMP）实测 | 说明 |
| --- | --- | --- |
| 冷启动（进程启动 → 竖切就绪） | **70 ms** | JVM 已热、无 UI 初始化；不含素材合成（4,604 ms）与 Gradle 启动 |
| 单分钟素材渲染耗时（60 s 源 → 成片） | **2,412 ms** | 复用现有桌面 FFmpeg 子进程适配器 |
| 竖切总耗时（导入 → 混剪 1 条 → 发布回执） | **5,304 ms** | 含 ffprobe、计划、渲染、fake 发布与 JSON/JSONL 持久化 |
| 成片大小 / 任务日志事件数 | **6,663,654 B / 7 条** | 回执 `success`，`outcome_unknown=false` |
| 2 s 快速竖切 | 渲染 414 ms / 成片 188,106 B | 冷启动口径修正前记录为 4,294 ms（含素材合成），仅作功能验证 |
| arm64-v8a APK 体积 | **未测（环境阻塞）** | 缺少 Android SDK/NDK 与 `libffmpegkit.so` |
| Android 冷启动 ms / 单分钟渲染耗时 | **未测（环境阻塞）** | 无真机/模拟器与原生 FFmpeg 库 |

> 说明：冷启动 70 ms 为同一 JVM 进程内测量，不包含 Windows 上首次拉起 110 MB `ffmpeg.exe` 的冷文件缓存效应；与 A/C 对比时须采用相同测量口径。

## 4. 环境阻塞与补齐步骤

本机状态：原仅 JDK 8 + 旧 Gradle 5.6.4 缓存，无 Android SDK / NDK / CMake / 真机；为完成桌面实测已在 `D:/mixfleet-toolchain` 安装 Temurin JDK 17 与 Gradle 8.10.2（不占用紧张的 C 盘）。

补齐 Android 真机数据所需：

1. 安装 Android SDK 35 + NDK 26+ + CMake 3.22，设置 `ANDROID_HOME`。
2. 接入 arm64-v8a 版 `libffmpegkit.so`（对应 issue `#10` 的 FFmpeg 发行版选型），放入 `androidApp/src/main/jniLibs/arm64-v8a/`。
3. 执行 `-PwithAndroid=true :androidApp:assembleArm64-v8aDebug`，记录 APK 体积。
4. 在 arm64 真机冷启动运行竖切，采集时间、渲染耗时与成片参数，与 `contracts/golden/artifact_baseline.golden.json` 的容差比对。

## 5. 桌面 JVM 组合根与现有界面壳/进程模型的集成成本

| 维度 | 评估 |
| --- | --- |
| 现有桌面壳 | Python/Go/WebView2 + `app.py` + `mixfleet/server.py`，共享核心逻辑目前在 `mixfleet/core.py` 等模块 |
| 组合根方案 | 桌面 JVM 进程作为共享核心宿主，通过本地 HTTP/IPC 暴露现有契约命令；Go launcher 负责启动与生命周期 |
| 迁移成本 | 需把 `mixfleet/core.py` 的任务队列/状态机/计划/渲染规格迁到 Kotlin（契约测试已可逐块对照），WebView2 前端可先用 HTTP 适配保持不动 |
| 额外成本 | 引入 JVM 运行时（常驻约 40–60 MB）与 Gradle/Kotlin 工具链；Windows 便携包需捆绑 JRE 或用 jlink 裁剪运行时 |
| 主要收益 | 与 Android 共享单一 `commonMain` 源码集，无 Python 解释器嵌入、无跨语言 FFI 编组 |

## 6. 双端代码共享比例

统计见 `reports/code-share.json`：`commonMain` 1,483 行；桌面适配 299 行（jvmMain 29 + desktopApp 270）；Android 适配 277 行（androidMain 17 + Kotlin 219 + C++ 41）。

- **Kotlin 口径共享比例：73.5%**（1,483 / (1,483 + 576)）
- **含 C++ JNI 桥接：72.0%**

## 7. 选型裁决输入（供 issue #05）

- **优势**：共享核心类型安全、单一源码集、无 JNI/Python 解释器桥接成本；桌面侧可直接复用现有 FFmpeg 子进程适配器与契约黄金基线；151 条契约断言已验证等价。
- **短板/风险**：桌面端从 Python 迁到 Kotlin 的组合根改造成本高于 A；Android 原生 FFmpeg 库仍需单独选型（issue #10）；APK 体积与 Android 冷启动数据尚未取得，暂不能与 A/C 做定量裁决。
