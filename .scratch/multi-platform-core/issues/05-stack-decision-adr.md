# 05: 技术栈选型裁决

**What to build:** 基于原型 A/B/C 的真机与实机数据作出共享核心承载方式的裁决：比较 APK/安装体积、冷启动、单分钟素材渲染耗时、打包复杂度、FFI/桥接成本与团队可维护性，记录 ADR（含淘汰理由、迁移影响与风险）；把入选原型骨架提升为后续正式实现的起点，并据此更新能力矩阵与端口契约。裁决结论以数据表呈现，不能只凭偏好。

**Blocked by:** #02 技术栈竖切原型 A：Python + Chaquopy、#03 技术栈竖切原型 B：KMP 共享模块、#04 技术栈竖切原型 C：Rust 核心 + 双端 FFI

**Status:** done（裁决见 `docs/adr/001-shared-core-stack-decision.md`，2026-12-23）

- [x] 产出一页选型 ADR：候选 A/B/C 的实测数据表、选择结论、淘汰理由与已知风险
- [x] 选定的竖切骨架可继续构建并在桌面与 Android 上运行（复验：cargo 契约测试 9/9 全绿、桌面 DLL + FFI 调用通过、arm64/x86_64 APK 产物在库）
- [x] 据此确定共享核心实现语言/运行时（Rust 核心，桌面 C ABI + Android JNI），并同步更新契约测试与项目结构说明（contracts/README.md 已加入「共享核心选定实现」）
- [x] 明确记录对现有桌面端（Python/Go/WebView2）的替换范围与渐进迁移策略（ADR §7）
