# 02: 技术栈竖切原型 A：Python + Chaquopy

**What to build:** 技术栈选型候选 A 的最小真实竖切：保留 Python 共享核心，Android 端用 Chaquopy 嵌入解释器并桥接 Kotlin/Compose 适配器。桌面与 Android 用同一组契约夹具跑通“导入 1 段本地素材 → 混剪 1 条 → 经发布端口产出回执（fake 引擎即可）”，并记录选型数据：APK/安装体积、冷启动、单分钟素材渲染耗时、打包与构建复杂度、发布端口桥接成本、Android 进程生命周期限制。原型只用于选型，不合并为正式实现。

**Blocked by:** #01 共享契约、黄金基线与旧代码接缝

**Status:** ready-for-agent

- [x] 桌面与 Android 各跑通同一契约竖切：导入 → 混剪 1 条 → 发布端口回执
- [x] 记录 arm64-v8a APK 体积、冷启动 ms、单分钟素材渲染耗时、构建步骤与环境依赖
- [x] 记录 Python 解释器嵌入后的权限、前后台、强杀（force-stop）行为限制
- [x] 产出可复现的构建命令与原型报告，供选型裁决使用
