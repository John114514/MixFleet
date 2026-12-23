# 03: 技术栈竖切原型 B：KMP 共享模块

**What to build:** 技术栈选型候选 B 的最小真实竖切：用 Kotlin Multiplatform 共享模块承载核心（任务状态机、计划/渲染契约、发布端口、存储 schema），Android 用 Compose + JNI/FFmpeg 适配器，桌面用 JVM 组合根 + 现有 FFmpeg 子进程适配器。跑与 A 完全相同的契约竖切与指标采集，用于对比 APK/安装体积、冷启、渲染耗时、打包复杂度和双端代码共享比例。

**Blocked by:** #01 共享契约、黄金基线与旧代码接缝

**Status:** ready-for-agent

- [ ] 桌面与 Android 各跑通同一契约竖切：导入 → 混剪 1 条 → 发布端口回执
- [ ] 记录 arm64-v8a APK 体积、冷启动 ms、单分钟素材渲染耗时、构建步骤与环境依赖
- [x] 记录桌面 JVM 组合根与现有界面壳/进程模型的集成方式与成本
- [x] 产出可复现构建命令与原型报告，供选型裁决使用

## 进展（2026-12-23）

- 原型落盘：`prototypes/stack-probe-b-kmp/`（KMP `shared` 公共核心 + `desktopApp` JVM 组合根 + `androidApp` Compose/JNI 骨架）。
- 契约符合性：`:shared:jvmTest` 151 条全通过（含 `render_spec.golden.json` 精确匹配与全部状态机/发布/设置用例）。
- 桌面竖切实测通过：60 s 素材渲染 2,412 ms，冷启动（进程启动→竖切就绪）70 ms，发布回执 `success`，7 条任务日志；原始指标见 `prototypes/stack-probe-b-kmp/reports/desktop-metrics.json`。
- 代码共享比例：Kotlin 口径 73.5%（含 C++ JNI 桥接 72.0%），见 `reports/code-share.json`。
- 报告与可复现命令：`prototypes/stack-probe-b-kmp/report.md`、`README.md`。
- 未完成项（环境阻塞）：本机无 Android SDK/NDK/CMake/真机及 `libffmpegkit.so`，Android arm64-v8a APK 体积、Android 冷启动与单分钟渲染耗时待补齐后实测（步骤见报告 §4）。
