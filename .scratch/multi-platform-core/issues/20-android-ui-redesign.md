# 20: Android 端界面重塑

**What to build:** 当前 Android 界面是靠代码拼出来的「毛坯房」（`MainActivity.java` 里 1 个 ScrollView + LinearLayout、11 个 Button、6 个 TextView、1 个 ProgressBar，无 `res/`、无统一间距与配色）。本 issue 把它重塑为可用的产品界面，按顺序做四件事：①真机取证并盘点功能等价清单；②对样式底座做 ≤30 分钟 spike 并定案；③出 2~3 个信息架构草案，由用户拍板风格类偏好后推进；④实现统一样式与首屏并做前后对比验证。全部现有能力与 adb 自动化通道保持不变。范围限定在 Android 壳层（`shared-core/android`：`MainActivity.java`、新增 `res/`、`AndroidManifest.xml`、`build-apk.ps1`）

**Blocked by:** None (can start immediately；可与 #14 桌面切换共享核心与回归验收并行，#15 阶段一出口验收前需合入冻结)

**Status:** done (2026-12-23，交付记录见文末) — 提交/合入由用户决定

## 0. 先取证，再动手

- 真机采集各状态截图 + `uiautomator dump`：首屏空闲 / 混剪运行中（进度）/ 发布待人工确认（结果未知）/ 失败与错误 / 系统通知栏 / 迁移包与调试区。
- 盘点**功能等价清单**：现有 11 个按钮、6 个文本、进度条、迁移包导入导出、调试区、以及全部 adb 入口逐一写明在新界面里的归宿，作为后续验收底账。

## 1. 样式底座 spike（≤30 分钟，可实验裁决）

对比三案并给出推荐与依据：A 纯 framework `res/` XML layout + theme + vector drawable（保持 aapt2 + javac + d8 裸构建，零新依赖）；B 手合 Material Components AAR；C 其他。产出选型记录后定案，不引入 Gradle/Kotlin（除非选型 B 胜出且用户同意）。

## 2. 信息架构草案（偏好类，留给用户拍板）

出 2~3 个信息架构草案（如图/文），并请用户确认：视觉风格、品牌色、文案语气、迁移包与调试区是否收进「高级」。拍板前不进入实现。

## 3. 实现与验证

- 统一样式 token（颜色、间距、字阶）、深色模式、大字号兼容、edge-to-edge 安全区、触控目标 ≥48dp。
- 首屏直出「当前状态 + 主操作」：空闲时显示上次结果与「开始混剪」；运行中显示进度与「取消」；有待人工确认的发布时置顶提示并提供入口。
- 保留全部 adb 通道不变（`host_action`、`run_mix`、`run_publish`、`cancel`、`resume`、`status`、`autorun=export_pkg|import_pkg`），行为与返回保持原样。

## 边界（不做什么）

- 不改 `src/*.rs` / `tests/*.rs`；若发现必须动核心，先拆独立 issue 对齐。
- 不改功能语义、存储格式与共享契约；不碰桌面侧文件。
- 不把调试/迁移能力删掉，只做收纳与降噪。

## 验收

- [x] 真机各状态取证完成，功能等价清单逐项有归宿（11 按钮 / 6 文本 / 进度条 / 迁移包 / 调试区 / adb 入口）
- [x] 样式底座 spike 有记录与推荐并定案（A 纯 framework res / B 手合 Material AAR / C 其他）
- [x] 信息架构 2~3 草案产出，且风格、品牌色、文案语气、迁移包与调试区去留已由用户拍板
- [x] 实现统一样式 token、深色模式、大字号、安全区、≥48dp，首屏直出状态与主操作
- [x] 全部 adb 通道（`host_action` / `run_mix` / `run_publish` / `cancel` / `resume` / `status` / `autorun=export_pkg|import_pkg`）行为不变；真机回归与 `cargo test` 19 例全过
- [x] 交付 `docs/reports/android-ui-redesign.md` 与 `docs/reports/android-ui-redesign/`（前后截图、uiautomator 断言、对比度与 48dp 检查表、`am start -W` 冷启动对比、APK 体积增量、gfxinfo/logcat、回归记录）
- [x] 重建主 APK 并同步 `shared-core/README.md`
## 交付记录（2026-12-23）

- 报告：`docs/reports/android-ui-redesign.md`；子目录 `docs/reports/android-ui-redesign/`（`00-inventory.md`、`01-style-spike.md`、`02-ia-drafts.md`、`03-verification.md`、`before/`、`after/` 含 `metrics.json` + `touch-targets.md`、`ia/`）。
- 拍板：B 三步流水线（步骤条可直接跳到发布）/ 科技蓝 #1668E3 / 直白精简文案 / 迁移包·通知权限·恢复任务·调试日志收进「高级」折叠。
- 实现：`shared-core/android/res/**` 新增；`MainActivity.java` 重写为资源版；`AndroidManifest.xml` 0.3.0(2) + `AppTheme` + `singleTop`；`build-apk.ps1`、`scripts/build-android.sh` 加 aapt2 compile `res/`。
- 主 APK：`shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`，83,392,675 B（+38,444 B），sha256 `0f0c0c8246091ca507ffddeb18e09dd637330475cc60e73db35eceabbf9cc07a`；README 已同步。
- 回归：真机 20 张截图 + uiautomator XML（`after/`）；adb 通道 `autorun=checks|slice|canceltest|export_pkg|import_pkg`、`host_action=status|run_mix|run_publish|cancel|resume` 全部 PASS；`cargo test --offline` 53 passed / 0 failed；对比度 44 组 0 失败；18 个可点控件 ≥48dp；冷启中位 153 ms（基线 125 ms）；gfxinfo 35 帧 / 1 janky / p50 5 ms。
- 回归中发现并修复：热启动 extra 丢失（`launchMode=singleTop`）、恢复任务胶囊显示（新增「恢复任务中」+ 去多余空格）、edge-to-edge 滚动穿透（`clipToPadding=true`）、运行中胶囊对比度（新增 `pill_run_text` #1257C4 / #63A4FF）、一次 Edit 截断源码（已恢复 + 备份）。
- 遗留/边界：第 3 步发布沿用旧版固定 `alias=测试号`（设备唯一账号为「主号」，点按会得到 `publish_account_missing`，旧版相同）；待人工确认无「标记已处理」入口；更高字号（1.5×/2.0×）与 SAF 选择器人工交互未自动化；设备上留有测试数据（含真实恢复产生的待人工确认 `pub_0004/rcpt_001`）与旧 `hosttest`、两个 spike 包。