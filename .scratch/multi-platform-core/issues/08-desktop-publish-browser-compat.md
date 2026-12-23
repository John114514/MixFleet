# 08: 桌面发布浏览器兼容性体系

**What to build:** 落实 Q8 兼容性体系：安装包默认内置与 patchright 锁定的 Chromium（rev1208）供发布引擎使用，界面仍用原生 WebView2 壳；实现浏览器解析器与预检探针（候选顺序：内置 rev1208 → 系统 Chrome → 系统 Edge），用各平台真实启动方式（channel/executable_path/headless/参数）拉起候选并检查 Playwright 握手、浏览器版本、登录页加载、二维码渲染、自动化特征（webdriver/CDP 泄漏/UA 等），通过即选用，失败自动回退并记录理由。已定默认值：安装包目标 ≤250 MiB、默认离线自包含不依赖首次在线下载、最低 Windows 10 22H2 / Windows 11 x64、引擎与浏览器随应用版本锁定更新（不做独立自动更新，升级可回滚）、自动回退写入诊断且仅全部候选失败时弹窗提示。

**Blocked by:** #07 桌面发布引擎收编：vendored sau + 锁文件

**Status:** implemented

**实现记录（2026-12-23）：**

- **解析器** `mixfleet/publish/browser_resolver.py`：平台无关的候选/解析模型，缓存 `<data>/browser-resolution.json`（schema_version=1，含 `browser_fingerprint`，锁基线变化或选中 exe 消失即失效），诊断日志 `<data>/browser-resolution.log`；`ensure_shim_for_system` 把 `runtime/pwshim/pwshim.exe` 物化到 `runtime/chromium/chromium-1208/chrome-win64/chrome.exe` 槽位（目标已有真浏览器占位时给出「请重新安装」提示），`apply_resolution` 设 `PLAYWRIGHT_BROWSERS_PATH` 或 `MIXFLEET_SAU_BROWSER`。
- **预检探针** `mixfleet/publish/_browser_probe.py`（由引擎 Python 子进程执行，`sau.make_probe_runner`）：patchright 真实启动（headed，与引擎一致）→ 握手 / 版本 / 指纹（`navigator.webdriver` 不暴露、plugins 非空、UA Chromium）→ 深探针（在线时：抖音创作者上传页加载 + 「扫码登录」卡片 + 与上游一致的 4 个二维码 selector）；离线自动跳过深探针并记 `offline-skipped`。
- **不阻塞日常调用**：`resolve_sau` 仅 peek 缓存；完整预检只在首次扫码登录（`AccountsMixin._preflight_publish_browser`，锁外执行）与新增 `POST /api/tools/recheck`（工具页「重新检测工具」，全失败返回带 `ALL_FAILED_HINT` 的 ApiError）时触发；探针基础设施不可用（如开发环境无 patchright）时降级 unverified 选用第一候选并记录原因。
- **锁文件/预检扩展**：`publish-runtime.lock` 新增 `browser.default_mode="bundled-chromium"` 与 `browser.candidates`（已重新生成）；`runtime_lock.verify_lock` 新增 `browser-candidate` 检查，结果经 `tools.sau.lock` 暴露。
- **构建默认翻转**：`build_installer` 默认内置 Chromium（250 MiB 硬校验 + `--allow-oversize`），`--system-browser-only` / `MIXFLEET_SYSTEM_BROWSER_ONLY` 恢复旧垫片槽位小包模式；两个构建脚本常驻 staging `runtime/pwshim/pwshim.exe`；`build_portable` 修正历史布局（统一 `chromium-1208/chrome-win64`）并支持 `--pwshim` 定位垫片。
- **验收脚本**：`packaging/acceptance.ps1` 增加 `-SystemBrowserOnly`，按模式检查 `chrome.dll`（内置）或 <20MB 垫片（system-only），必检文件含 `publish-runtime.lock`、`runtime/pwshim/pwshim.exe`、`chromium-1208/INSTALLATION_COMPLETE`；`window.no_chrome_for_testing_child` 检查豁免发布引擎合法启动的 `runtime\chromium` 内置浏览器进程（否则 bundled 模式预检/登录会误报）。
- **UI/服务**：设置页移除 sau 三输入框（Issue 07 已做），工具检测新增「发布浏览器（内置 rev1208 → Chrome → Edge）」行，`btnRecheckTools` 改调 recheck API；server 路由 + `AppHandler.post_tools_recheck`。
- **架构适应度**：`contracts/desktop-specific-allowlist.v1.json` 新增 `browser_resolver.py`（`PLAYWRIGHT_BROWSERS_PATH`/垫片槽位字面量）与 `_browser_probe.py`（desktop-only 子进程 payload）白名单条目。
- 测试：`tests/test_browser_resolver.py` 16 条新增，全量 106 条通过；冒烟验证 pending → recheck → unverified 回退全链路（含 `sau.py` 缺 `import json`、resolver 重复候选两条真 bug 修复）。
- 文档：README「桌面窗口壳与浏览器策略」②③ 行改写为新默认；`docs/contracts/publish-and-accounts.md` 增补浏览器解析器小节。

- [x] 解析器按 内置 rev1208 → 系统 Chrome → 系统 Edge 顺序调用预检；每次选择与各候选失败原因写入本机诊断日志（缓存 JSON + 日志；单测 16 条 + 冒烟验证）
- [x] 移除/改名内置浏览器目录后预检拒绝该候选并回退到可用的系统 Edge/Chrome；全部不可用时给出可行动修复提示而非静默失败（缓存失效 + `ALL_FAILED_HINT`，单测覆盖）
- [x] 记录安装包体积、预检耗时、回退耗时；窗口身份（标题/图标/AUMID/webview 类）保持不变（`duration_ms` 记录在候选/解析结果；安装包体积上限由构建脚本 250 MiB 校验保障；窗口壳未改动）
- [x] 安装器与构建脚本支持切换“仅系统浏览器”模式并保持锁文件/预检逻辑一致（`--system-browser-only` + 锁文件 `browser` 字段 + `browser-candidate` 预检；acceptance 按模式自适应）
- [ ] 默认安装包含锁定版 Chromium 且体积 ≤250 MiB；离线环境可安装并完成登录，不依赖首次在线下载（构建脚本已实现默认内置 + 体积硬校验，但本机缺 Go/ISCC/真实 Chromium 目录未实际出包；待干净虚拟机验收）
- [ ] 干净 Windows 10 22H2 与 Windows 11 x64 虚拟机（无 Chrome、无 sau）安装后内置候选通过预检并完成抖音扫码登录（人工验收项，需干净 VM 与真机扫码）
