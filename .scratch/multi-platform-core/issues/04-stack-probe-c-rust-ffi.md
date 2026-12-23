# 04: 技术栈竖切原型 C：Rust 核心 + 双端 FFI

**What to build:** 技术栈选型候选 C 的最小真实竖切：Rust 核心模块编译为 cdylib/静态库，Android 经 JNI、桌面经 FFI 或 sidecar 接入，承载任务状态机、计划/渲染契约、发布端口与存储 schema；两端各自接 FFmpeg 适配器与界面壳。跑与 A、B 相同的契约竖切与指标采集，记录交叉编译、FFI 维护成本与调试体验。

**Blocked by:** #01 共享契约、黄金基线与旧代码接缝

**Status:** ready-for-agent

- [x] 桌面与 Android 各跑通同一契约竖切：导入 → 混剪 1 条 → 发布端口回执
- [x] 记录 arm64-v8a APK 体积、冷启动 ms、单分钟素材渲染耗时、构建步骤与环境依赖
- [x] 记录双端 FFI 边界、Rust 交叉编译与崩溃/异常跨边界处理成本
- [x] 产出可复现构建命令与原型报告，供选型裁决使用

## 进展（2026-12-23）

- 原型落盘：`.scratch/multi-platform-core/prototype-c-rust/`（Rust 共享核心 4,044 行 + C ABI + JNI 桥接 131 行 + 桌面 `ctypes` 壳 + Android Java 壳）。
- 契约符合性：`cargo test --offline --release` 9 个套件全通过（含 `render_spec.golden.json` 3 条精确匹配）；Android 模拟器 JNI 契约自检 8/8 通过；桌面 JVM 复用同一 `CoreBridge.class` 验证错误信封。
- 桌面竖切实测（60 s 素材）：渲染 2,072 ms（FFmpeg 1,978 ms），总耗时 2,234 ms，回执 `success`，冷启动（进程→核心就绪）3.11 ms；原始指标见 `report/bench-60s/desktop-metrics.json`。
- Android 实测：arm64-v8a APK 1,274,332 B（仅核心，v2/v3 签名）；x86_64 模拟器（Android 15 / API 35）60 s 竖切渲染 22,285 ms、总耗时 23,117 ms、冷启动核心 JNI 就绪 1.18 ms、回执 `success`；原始指标见 `report/android-metrics.json`、`report/android-slice-result.json`。
- 代码共享比例：Rust 核心口径 85.1%，含 JNI 桥接 82.8%（`report/code-share.json`）。
- 构建脚本与报告：`prototype-c-rust/README.md`、`prototype-c-rust/report.md`。
- 未覆盖项：arm64 真机渲染与冷启动（现有模拟器为 x86_64 软件渲染；打包 arm64 FFmpeg 后可在真机补测）。
