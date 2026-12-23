# ADR-001：共享核心承载技术栈裁决

- **状态**：已接受（Accepted）
- **日期**：2026-12-23
- **对应议题**：`.scratch/multi-platform-core/issues/05-stack-decision-adr.md`（依赖 #02 / #03 / #04 三个竖切原型）
- **裁决**：**选定候选 C —— Rust 共享核心 + 双端 FFI（桌面 C ABI、Android JNI）**，作为 issue #06「共享核心 v1」及后续所有双端工作的实现基础。

## 1. 背景

MixFleet 需要一个桌面（Windows）与 Android 共享的核心，承载任务状态机与持久化任务日志、混剪计划与渲染契约、发布端口与回执状态机、存储 schema v1、迁移包清单（#01 已落盘于 `contracts/`）。三个候选各做了最小真实竖切，跑同一组 `contracts/{cases,golden}` 用例并采集指标：

| 候选 | 原型位置 | 报告 |
| --- | --- | --- |
| A：Python + Chaquopy | `prototypes/stack-probe-a/` | `prototypes/stack-probe-a/README.md` |
| B：KMP 共享模块 | `prototypes/stack-probe-b-kmp/` | `prototypes/stack-probe-b-kmp/report.md` |
| C：Rust 核心 + 双端 FFI | `.scratch/multi-platform-core/prototype-c-rust/` | `prototype-c-rust/report.md` |

原型只用于选型，不合并为正式实现。

## 2. 实测数据表（裁决依据）

### 2.1 桌面（Windows 11 amd64 / 16 核 / Temurin 17 / 60 s 合成素材，libx264 veryfast crf21 → 480×854@30）

| 指标 | A（Python + Chaquopy） | B（KMP） | C（Rust FFI） |
| --- | --- | --- | --- |
| 冷启动（进程启动 → 核心就绪） | —（Android 侧解释器 0.6–1.9 s） | 70 ms（JVM 已热，同进程口径） | **3.11 ms** |
| 单分钟素材渲染耗时 | 2,618.9 ms | 2,412 ms | **2,072 ms**（同一 FFmpeg 可执行文件与参数，差异来自宿主开销） |
| 竖切总耗时 | 626.21 ms（6 s 素材口径） | 5,304 ms（60 s） | **2,234 ms**（60 s） |
| 成片大小 | 12,388,318 B | 6,663,654 B | 6,669,968 B |
| 契约测试 | 契约校验全绿 + 78+5 单测 | 151 条断言 / 6 套件全绿（仅 JVM 目标） | **9/9 套件全绿**（含 3 条黄金渲染规格逐项精确匹配） |
| 共享核心形态 | Python 解释器 | JVM 组合根（常驻约 40–60 MB） | `mixfleet_core.dll` 981,504 B |

> B 的 70 ms 与 C 的 3.11 ms 口径不同（同进程 vs 进程级），但都在「毫秒级、远小于解释器冷启」量级；A 的解释器启动为百毫秒级固定成本。

### 2.2 Android（arm64-v8a APK 体积 + x86_64 模拟器运行时；均非 ARM 真机数据）

| 指标 | A | B | C |
| --- | --- | --- | --- |
| arm64-v8a APK 体积（不含 FFmpeg 口径不存在，A 为含 FFmpegKit 的 debug 包） | **55.51 MB**（FFmpegKit 26.44 MB + Python/Chaquopy 19.63 MB + DEX 8.55 MB） | 未测（环境阻塞） | **1.22 MiB**（仅 `libmixfleet_core.so` + DEX；含 FFmpeg 8.1.3 的 x86_64 包为 96 MB） |
| Android 冷启动 | `am start -W` TotalTime 5,061–11,729 ms；`Python.start()` 595–978 ms | 未测 | 核心 JNI 就绪 **1.18 ms**（进程启动 → 核心就绪 51 ms） |
| Android 60 s 素材渲染 | 67,449.63 ms（x86_64 WHPX 模拟器） | 未测 | **22,285 ms**（x86_64 模拟器 + swiftshader 软渲染，预热后） |
| 契约自检 | `ok=true`，17 次边界调用 | Android 侧未运行 | JNI 契约自检 **8/8 通过** |
| 后台渲染行为 | Activity 线程退后台被冻结，需前台服务 + WakeLock | 未测 | 未测（强杀恢复规则由共享状态机保证，与端无关） |

> A/C 的 Android 运行时数据均来自 x86_64 模拟器，只能作量级参考；三者在 Android 侧的 FFmpeg 打包瓶颈相同（≈96 MB，归 issue #10 解决），不构成候选间差异。

### 2.3 打包复杂度、桥接成本与共享比例

| 维度 | A | B | C |
| --- | --- | --- | --- |
| 桥接成本 | Kotlin↔Python 双向 JSON 编解码，17 次跨界调用/竖切；发布端口桥接约 12 行 | 无跨语言桥（commonMain 单源码集）；Android 需 41 行 C++ JNI 骨架接 FFmpeg | C ABI + JNI 两套 ABI 符号与 JSON 编组（JNI 桥 131 行）；单次调用 5.6–16.8 µs；`catch_unwind` 兜底跨边界 panic |
| 打包/工具链 | Gradle + Chaquopy 插件 + FFmpegKit Maven | Gradle/KMP 工具链；桌面需捆绑 JRE 或 jlink 裁剪 | cargo 交叉编译 + NDK + aapt2/d8 手工打包脚本；桌面仅需 Python 壳 + 动态库 |
| 双端代码共享比例 | 同一份 Python 代码（口径不可比） | 73.5%（含 C++ JNI 72.0%） | **85.1%**（含 JNI 桥 82.8%） |
| 桌面迁移改造成本 | 最低（现有 Python 核心原样复用） | 最高（`mixfleet/core.py` 全量迁 Kotlin） | 中（核心按端口重写，壳与适配器保留） |

## 3. 裁决结论与理由

**选定 C：Rust 共享核心，编译为 cdylib/staticlib，桌面经 C ABI（`ctypes`），Android 经 JNI，统一 JSON 信封边界。**

决定性数据：

1. **共享比例最高**：85.1%，任务状态机、计划/渲染契约、发布回执、存储 schema、竖切编排全部单点维护；契约测试 9/9 套件 + Android JNI 8/8 全绿，且黄金渲染规格逐项精确匹配。
2. **体积差距为数量级**：核心 APK 1.22 MiB，无解释器/JVM 固定成本；A 仅 Python 解释器就是 19.6 MB 固定成本，B 需桌面捆绑 JRE（40–60 MB 常驻）。
3. **冷启动与渲染不劣于两者**：桌面冷启动 3.11 ms、单分钟渲染 2,072 ms 均为三者最优或持平；Android 核心 JNI 就绪 1.18 ms。
4. **无解释器/运行时生命周期约束**：A 的「Activity 线程退后台渲染被冻结」风险对 C 不适用（核心是进程内原生库，宿主模型由端组合根决定）。

## 4. 淘汰理由

- **A（Python + Chaquopy）—— 淘汰（保留为行为参照）**：APK 55.51 MB 起步（Python + FFmpegKit 占 82%）；解释器冷启 0.6–1.9 s；后台渲染冻结需额外原生前台服务基础设施；移动端 FFmpegKit 性能与桌面差距大（模拟器口径 67.4 s/分钟）。Python 共享核心零分叉与 12 行发布桥接的优势被体积与生命周期成本抵消。其已验证的契约行为与强杀恢复语义继续作为 Rust 实现的行为基准。
- **B（KMP）—— 淘汰**：桌面迁移成本最高（Python 核心全量重写为 Kotlin + 桌面捆绑 JRE）；Android 侧数据缺失（SDK/NDK 环境阻塞），APK 体积与冷启动无法定量对比，裁决只能依据未实测假设；共享比例 73.5% 低于 C。若未来 Rust 工具链成为长期瓶颈，可重新评估。

## 5. 已知风险与缓解

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 双 ABI（C ABI + JNI）与 JSON 编组需长期维护 | 每加一个 op 需同步两端符号与文档 | 统一 JSON 信封与错误码（已定型）；op 表集中在一处注册；JNI 桥保持 131 行量级 |
| 跨边界 panic 不可见 | 调试体验差、崩溃难定位 | `catch_unwind` → `{"ok":false,"error":{"code":"panic"}}` 已落地；逐步补充结构化日志事件 |
| Android FFmpeg 打包 ≈96 MB | 三候选共有，非 C 特有 | 归 issue #10：FFmpeg 原生库裁编解码器/只打 arm64-v8a；`extractNativeLibs`、可执行权限与 SELinux 上下文需专门处理 |
| 现有运行时数据均来自 x86_64 模拟器 | 不能代表 ARM 真机耗时 | issue #10/12 接入 arm64 FFmpeg 后在真机复测，回填本 ADR 数据表 |
| Rust 交叉编译 / NDK / 进程模型工程化 | 构建链复杂度高于 Gradle | 原型 `scripts/build-android.sh` 已可一键打包 arm64/x86_64；正式化为 CI 缓存与构建脚本 |
| Python 核心与 Rust 核心并存期双实现漂移 | 行为不一致 | 以 `contracts/{cases,golden}` 为唯一行为基准，两端跑同一用例（Rust 已全绿），黄金基线变更需双端同步确认 |

## 6. 骨架提升与项目结构更新

- **入选骨架**：`.scratch/multi-platform-core/prototype-c-rust/`（`core/` 4,044 行 12 模块 + `desktop/` 507 行 + `android/` 203 行 + `scripts/build-android.sh`）作为 **issue #06「共享核心 v1」的正式起点**：`core/` 迁入仓库正式路径并改名（建议 `shared-core/`），桌面壳/Android 壳按各自组合根重构；原型目录在迁移完成前保持可构建（复验记录见 §8）。
- **契约测试**：`core/tests/contract_cases.rs` 直接读取仓库 `contracts/cases/*.json` 与 `contracts/golden/*`，不复制用例——此模式定为正式约定；`contracts/README.md` 已增加「共享核心选定实现」说明。
- **端口契约不变**：`contracts/schema/*.v1.schema.json` 与用例集继续是唯一契约；Rust 核心是第一个非 Python 参照实现，Python legacy seam 降级为行为基准。

## 7. 现有桌面端替换范围与渐进迁移策略（strangler fig）

**替换范围**：

- 替换：`mixfleet/core.py` 等模块中的任务队列/状态机、混剪计划与渲染规格构造、发布回执状态机、存储 schema、迁移包逻辑 → Rust 共享核心。
- 保留：WebView2 界面壳与 Web UI、Go launcher（进程生命周期）、FFmpeg/ffprobe 子进程适配器、随包 FFmpeg 运行时。
- 不动：social-auto-upload 发布引擎（Python + patchright，#07 vendored），经防腐层以子进程方式被 Rust 核心的发布端口调用——它属于发布引擎实现，不属于共享核心。

**渐进策略**：

1. **阶段 1（#06）**：Rust 核心 v1 实现全部端口，桌面与 Android 跑同一套契约测试全绿；故障注入（force-stop）验证任务不丢、发布不重复。
2. **阶段 2（#14）**：桌面组合根切到 Rust 核心，保留 Web UI/WebView2 与窗口身份；旧行为固定测试与黄金基线全绿后，Python 核心代码转为只读对照。
3. **阶段 3**：删除 Python 共享核心代码（sau 发布引擎与其依赖保留）；Android 端按 #10–#12 补齐渲染/发布/前台恢复。

任一阶段回退点：桌面组合根可切回 Python seam（契约黄金基线一致），不丢用户数据。

## 8. 复验记录（2026-12-23）

- `cargo test --offline --release`（prototype-c-rust/core）：**9 个契约套件全部通过**。
- 桌面骨架运行验证：`python desktop/app.py --bench-ffi --iterations 200` 加载 `mixfleet_core.dll`（981,504 B）成功，FFI 调用 9.8–15.4 µs/次。
- Android 产物核对：`report/probe-c-arm64-v8a.apk`（1.22 MiB）、`report/probe-c-x86_64-ffmpeg.apk`（96 MB，含 FFmpeg）在库。
