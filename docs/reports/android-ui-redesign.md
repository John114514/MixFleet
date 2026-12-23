# Android 端界面重塑（issue #20）交付报告

**结论**：MixFleet Android 壳层已从「代码拼装毛坯房」重塑为 `res/` 资源驱动的产品界面——按用户拍板的 **B 三步流水线（步骤条可点击直达发布）+ 科技蓝 #1668E3 + 直白精简文案 + 高级折叠** 实现，支持深色模式、edge-to-edge 安全区、1.25× 系统字号与 ≥48dp 触控目标；全部既有能力与 adb 自治通道行为不变，真机回归通过，主 APK 已重建（`shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`，0.3.0，83,392,675 B）。

子报告（同目录 `android-ui-redesign/`）：

| 文件 | 内容 |
|---|---|
| `00-inventory.md` | §0 真机取证 + 功能等价清单（11 按钮 / 6 文本 / 进度条 / 迁移包 / 调试区 / adb 通道 → 新界面归宿逐项映射，含已知边界） |
| `01-style-spike.md` | §1 样式底座 spike：A 纯 framework `res/` / B 手合 Material AAR / C Gradle+Compose 三案实测对比与定案（选 A） |
| `02-ia-drafts.md` | §2 三份信息架构草案（A/B/C）+ 品牌色候选 + 用户拍板结论（B + 可跳发布 / 科技蓝 / 直白精简 / 高级折叠） |
| `03-verification.md` | §3 真机回归矩阵（18 种状态截图 + 全部 adb 通道）、回归中修复的 5 个问题、度量对比、对比度明细、未覆盖项 |
| `before/` | 改造前 7 态截图 + uiautomator XML + `baseline.json`（0.2.0） |
| `after/` | 改造后 20 张截图 + XML + `metrics.json` + `touch-targets.md` |
| `ia/` | 草案 A/B/C 与配色板 HTML/PNG |

---

## 1. 四阶段执行摘要

### §0 先取证，再动手（→ `00-inventory.md`、`before/`）

- 真机（Redmi K70 / HyperOS V816 / Android 17 / 1200×2670@480dpi）采集 7 个状态：空闲、后台任务运行、通知栏、待人工确认（`com.mixfleet.probe.hosttest` 旧壳的真实 `pub_0001/rcpt_001`）、竖切进度、失败错误、调试自检 8/8；基线：versionName 0.2.0、APK 83,354,231 B、冷启中位 125 ms、gfxinfo 99 帧 / 1 janky / p50 5 ms。
- 盘点出 11 个 Button、6 个 TextView、1 个 ProgressBar、全部 adb 通道，并逐项写明**新界面归宿**（回到 `00-inventory.md` 第四节）。
- 设备限制（已验证做不通，不再重试）：`input tap/keyevent`、`wm size`、`settings put`、`pm grant`、`monkey`、`UiDevice.click`、`UiAutomation.injectInputEvent`、`uiautomator runtest`；可用：`am start`（含 extras）、`uiautomator dump`、`screencap`、`cmd statusbar expand-notifications`、`am force-stop`、`dumpsys gfxinfo/meminfo/notification`、`logcat`。因此 UI 状态靠启动 extra 驱动取证。
- 顺便修正了外置数据目录归属（此前被 shell 拥有导致 core `Operation not permitted (os error 1)`）——重置后由应用自建，备份在 `%TEMP%\probe_files_backup_20261223\`。

### §1 样式底座 spike ≤30 分钟（→ `01-style-spike.md`）

| 案 | 做法 | 结果 | 判定 |
|---|---|---|---|
| **A** | 纯 framework `res/` + aapt2 compile/link | 构建 7.0 s；base.apk 5,080 B；冷启中位 120 ms；`values-night` 生效；**APK 仅 +38 KB**（落到正式包 +38,444 B） | **定案** |
| B | 手合 Material Components 1.12.0（143 个传递依赖手工裁决版本冲突） | 3 dex 12.07 MB，APK 5.69 MB（+5.7 MB），构建 ≈35 s，需 25 个 `--extra-packages` 生成 R，属未受支持用法 | 否 |
| C | Gradle + Compose | 违反 issue 边界（不引 Gradle/Kotlin）且需整仓改造 | 否 |

### §2 信息架构草案（→ `02-ia-drafts.md`、`ia/`）

- 用同一组真实数据绘制 A 状态优先单屏工作台 / B 三步流水线 / C 任务流三稿 + 4 个品牌色候选，并请用户拍板 4 个问题。
- 过程记录（如实）：第一次提问超时（120 s）后我按推荐默认先动了手，用户明确批评并要求「有选项等待久一点、超时不要按默认推进、要重发」；已道歉、停手、重发并写入长期记忆。第二次用户拍板：**B 三步流水线（但可直接跳到「发布」）/ 科技蓝 #1668E3 / 直白精简 / 迁移包·通知权限·恢复任务·调试日志收进「高级」折叠**。实现完全按此执行。

### §3 实现与验证（→ `03-verification.md`、`after/`）

- 新增 `shared-core/android/res/`（`values{,-night}/colors|dimens|strings|themes`、`layout/activity_main.xml`、20 个 `drawable`），`MainActivity.java` 整体重写为资源版，改 `AndroidManifest.xml`（versionCode 2 / versionName 0.3.0、`label=MixFleet`、`theme=@style/AppTheme`、`launchMode=singleTop`）、`build-apk.ps1` 与 `scripts/build-android.sh`（aapt2 compile `res/` → link `-R --auto-add-overlay`）。
- 真机回归：首屏/步骤 2/步骤 3 直达发布、本地竖切（进行中·完成·取消·失败）、后台混剪、后台发布、**待人工确认警示条（真实中断恢复产生 pub_0004/rcpt_001）**、高级折叠（顶部/中部/底部）、深色模式、契约自检 8/8、强杀自动恢复；`autorun=checks|slice|canceltest|export_pkg|import_pkg`、`host_action=status|run_mix|run_publish|cancel|resume` 全部 PASS。
- 回归中修掉 5 个问题（详见 `03-verification.md` §3）：热启动 extra 丢失（`singleTop`）、恢复任务胶囊错显「后台发布中」（新增「恢复任务中」）、edge-to-edge 滚动穿透（`clipToPadding=true`）、运行中胶囊对比度 4.22→5.46（新增 `pill_run_text`）、一次 Edit 截断源码（已完整恢复并留备份）。

---

## 2. 实现要点

### 2.1 界面结构（`res/layout/activity_main.xml`，单 Activity、纯 View 体系）

```
ScrollView(id=scroll) ── LinearLayout(id=root, padding 16/8/16/24 + 系统栏 inset)
├─ header：title「MixFleet」28sp ＋ state_pill（空闲绿 / 混剪中·后台混剪中·后台发布中·恢复任务中蓝 / 待人工确认橙）
├─ 步骤条：step_1 ①选素材 ─ step_2 ②混剪 ─ step_3 ③发布（三格均可点击直达，选中=品牌色圆+白字）
├─ banner_confirm：橙色警示条（! 图标 +「N 条发布待人工确认」+「task/receipt · 结果未知，不会自动重发」+「查看」→ 第 3 步）
├─ page_select ：第 1 步卡片（选择素材[主 56dp] / 用现有素材直接混剪[次 48dp] / 素材目录：N 条（名…））
├─ page_mix    ：第 2 步卡片（空闲=上次结果一句话+「开始混剪」；slicing=「正在混剪…」+进度条+「混剪中 N%」+「取消混剪」；
│                后台混剪=「后台混剪中… · 任务 id · 进度见通知栏」+「取消后台任务」）
├─ page_publish：第 3 步卡片（最近成片 / 发布对象 out/mix_0001/slice_001.mp4 · 测试号[或提示文件不存在] /
│                「开始发布（后台运行）」（发布中→「取消后台任务」）+「播放成片」）
├─ 本机状态卡：后台任务（空闲 / 运行中（kind id））/ 最近成片（名字 · 相对时间 ›，可点播放）/ 素材（N 条）
└─ 高级 ›（默认折叠）：后台任务（通知权限说明+授权/设置按钮+task-host 状态文本+后台混剪/取消后台任务/从任务日志恢复）
                       迁移包（导出/导入 ZIP）· 调试日志（运行契约自检 + 等宽可选中 output）
```

- **唯一状态派生点** `renderState()`：由 `hostRunning/hostKind/hostId`、`slicing`、`manualCount`、`lastSliceOutcome` 等推导胶囊、警示条、三张卡片、本机状态与步骤条高亮，避免多处各写一套。
- **文案**（`strings.xml` 81 条）全部直白精简：「选择素材 / 用现有素材直接混剪 / 开始混剪 / 取消混剪 / 取消后台任务 / 开始发布（后台运行）/ 播放成片 / 上次：已完成 · N 分钟前 · slice_001.mp4 / 上次：已取消。点「开始混剪」重新来一次。/ 上次：失败 · code：message」。

### 2.2 样式 token（`values/` + `values-night/`，各 27 个颜色）

| 语义 | 浅色 | 深色 |
|---|---|---|
| bg / surface / surface_alt | #F4F6F9 / #FFFFFF / #EEF1F5 | #101114 / #1B1D22 / #262A31 |
| text_primary / secondary / muted | #17181C / #5B606B / #7A808C | #EDEFF3 / #A9AFBA / #8D94A1 |
| brand / on_brand / brand_soft / pill_run_text | #1668E3 / #FFFFFF / #E0EAFF / #1257C4 | #63A4FF / #0B1B36 / #1E2B44 / #63A4FF |
| ok / ok_soft | #15803D / #DCFCE7 | #6EE7A8 / #12351F |
| warn_text / warn_sub / warn_bg / warn_border | #9A3412 / #B45309 / #FFF4E5 / #FED7AA | #FFD2A8 / #FFB77A / #3A2412 / #7A4A1C |
| danger / outline / divider / track | #B3261E / #D5DAE3 / #E7EAEF / #E3E7EE | #FF8A80 / #3A3F48 / #2A2E36 / #2B3038 |

- 尺寸 token（`dimens.xml`）：间距 2/4/6/8/10/12/16/20/24；圆角 卡片 20 / 控件 16 / 小 14 / 更小 12；触控最小 48、主按钮高 56、次按钮 48；进度条高 8；字阶 28/18/14/13/12/17/15/12sp（全部 `sp`，随系统字号缩放）。
- 主题：`AppTheme`（浅色 parent `Theme.Material.Light.NoActionBar`，`windowLightStatusBar=true`）/ 夜间 `Theme.Material.NoActionBar`；素材/按钮/卡片/胶囊/步骤/进度条/图标全部为 `drawable` XML（含 ripple）。
- Edge-to-edge：API ≥ 30 `setDecorFitsSystemWindows(false)` + 透明状态/导航栏 + `WindowInsetsController` 明暗图标 + ScrollView 按 `systemBars|displayCutout` inset 设 padding；API 24–29 状态栏着 `bg` 色。
- 深色模式：`values-night/colors.xml` 全量覆盖 + 状态栏图标自动切浅色（已在真机 `cmd uimode night yes` 验证，测完复原）。

### 2.3 改动文件清单

| 路径 | 变更 |
|---|---|
| `shared-core/android/res/values/{colors,dimens,strings,themes}.xml` | 新增（浅色 token / 尺寸 / 81 条文案 / AppTheme+样式） |
| `shared-core/android/res/values-night/{colors,themes}.xml` | 新增（深色 token / 夜间 AppTheme） |
| `shared-core/android/res/layout/activity_main.xml` | 新增（单屏首屏布局） |
| `shared-core/android/res/drawable/*.xml`（20 个） | 新增 |
| `shared-core/android/java/com/mixfleet/probe/MainActivity.java` | 重写为资源版（字段/绑定/状态渲染/步骤条/高级折叠/edge-to-edge/UI extra），全部旧逻辑保留 |
| `shared-core/android/AndroidManifest.xml` | versionCode 1→2、versionName 0.2.0→0.3.0、label `MixFleet`、theme `@style/AppTheme`、`launchMode="singleTop"` |
| `shared-core/android/build-apk.ps1` | `[2/6]` aapt2 compile `android\res` → link 加 `-R --auto-add-overlay`，新建 `flat/` |
| `shared-core/scripts/build-android.sh` | 同步 res 编译（bash 版，未在本机 bash 实跑，仅与 ps1 同步） |
| `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk` | 重建 0.3.0（83,392,675 B，sha256 `0f0c0c82…cc07a`） |
| `shared-core/README.md` | 目录注释补 `res/`；新增「Android 界面重塑 0.3.0（issue #20）」小节 |
| `docs/reports/android-ui-redesign.md`、`docs/reports/android-ui-redesign/**` | 本报告及子报告/截图/度量 |
| `.scratch/multi-platform-core/issues/20-android-ui-redesign.md` | 状态与验收勾选 |

未触碰：`shared-core/src/*.rs`、`shared-core/tests/*.rs`、桌面侧（`mixfleet/`、`app.py` 等）、`TaskHostService`、`PublishWebActivity`、`CoreBridge`。未引入 Gradle/Kotlin/AndroidX/Material 依赖。

### 2.4 新增的 UI 取证 extra（不影响既有通道）

| extra | 作用 |
|---|---|
| `--ei ui_step 1\|2\|3`（`--es` 亦可） | 启动后直接落在指定步骤（默认 1），用于截「第 2 步 / 直接跳到发布」 |
| `--ez ui_advanced true` | 启动即展开「高级」 |
| `--es ui_scroll bottom\|<px>` | 启动 500 ms 后滚到底 / 指定像素（截高级折叠底部、日志区） |

---

## 3. 验收对照（issue #20 验收项）

| 验收项 | 状态 | 证据 |
|---|---|---|
| 真机各状态取证完成，功能等价清单逐项有归宿 | ✅ | `00-inventory.md` §一~§四（T1–T6/B1–B11/P1/隐式状态/12 条 adb 通道逐项映射到新控件 id 或代码入口） |
| 样式底座 spike 有记录与推荐并定案 | ✅ | `01-style-spike.md`（A/B 实测 + C 说明；定案 A） |
| 信息架构 2~3 草案产出，且 4 项偏好已由用户拍板 | ✅ | `02-ia-drafts.md` + `ia/*.png` + 拍板结论表 |
| 统一样式 token、深色模式、大字号、安全区、≥48dp；首屏直出状态与主操作 | ✅ | token 见 §2.2；深色 `after/12–14_dark_*.png`；设备系统字号 1.25× 下全部截图无截断；`after/touch-targets.md` 18/18 ≥48dp；安全区见 `01_idle_step1.png`（标题不再压状态栏）与 `11_advanced_bottom.png`（裁切在下沿）；首屏见 `01/02/03/04/08/09/10_*.png` |
| 全部 adb 通道行为不变；真机回归与 `cargo test` 全过 | ✅ | `03-verification.md` §2 全 PASS（含修复 singleTop 后热投递）；`cargo test --offline` **53 passed / 0 failed**（12 target；当前仓库测试总数已比 issue 所写 19 例增长） |
| 交付 `docs/reports/android-ui-redesign.md` 与子目录（前后截图、uiautomator 断言、对比度与 48dp 检查表、冷启对比、APK 体积增量、gfxinfo/logcat、回归记录） | ✅ | 本文件 + `before/` `after/`（PNG+XML+`metrics.json`+`touch-targets.md`；对比度 44 组 0 失败在 `ui-spike/contrast-results.txt`） |
| 重建主 APK 并同步 `shared-core/README.md` | ✅ | `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`（0.3.0，83,392,675 B，+38,444 B）；README 新增小节 |

## 4. 度量速览

| 指标 | 0.2.0 | 0.3.0 | 变化 |
|---|---|---|---|
| APK 体积 | 83,354,231 B | 83,392,675 B | **+38,444 B（+0.05%）** |
| 冷启 `am start -W` TotalTime（5 次中位） | 125 ms | 153 ms | +28 ms |
| gfxinfo（启动后采样） | 99 帧 / 1 janky / p50 5 / p90 5 / p99 23 ms | 35 帧 / 1 janky（2.86%）/ p50 5 / p90 24 / p95 38 / p99 38 ms | 单帧尖峰，无持续掉帧 |
| 内存 PSS | — | 88,267 KB（≈86.2 MiB） | 同量级 |
| 对比度 | — | 44 组全部 PASS | 文字 ≥4.5:1、非文字 ≥3:1 |
| 触控目标 | 48dp（单一按钮） | 18 个可点控件全部 ≥48dp（主按钮 56dp） | PASS |
| 可读字阶 | 正文 12sp / 标题 18sp | 标题 28sp / 小节 18sp / 正文 14sp / 状态 13sp | 1.25× 系统字号下可读 |
| Rust 测试 | — | 53 passed / 0 failed | 核心未改 |

## 5. 已知限制与后续建议

1. **第 3 步「开始发布（后台运行）」固定 `alias=测试号`**：与旧 B7 完全一致，但当前设备的唯一账号别名是「主号」，直接点会得到 core 的 `publish_account_missing`（旧版同样；且发布有 10 分钟频率保护）。建议后续开 issue：发布目标从 `accounts` 读取别名（或提供选择器）并在第 3 步卡片直接展示 core 错误文案。
2. **待人工确认没有「标记已处理」入口**：警示条「查看」只跳到第 3 步；与旧版一致，未新增解决路径（属于功能变更，不在本次范围）。
3. **真机点击无法自动化**：MIUI 注入被拒，点击类分支靠代码走查 + 同入口 adb 通道验证（详见 `03-verification.md` §6）。
4. **更高字号（1.5×/2.0×）** 未验证（`settings put system font_scale` 被拒；当前 1.25× 已覆盖）。
5. 设备上保留了测试痕迹：`com.mixfleet.probe` 数据里有 `mix_0001..0008` / `pub_0001..0004` 与一条真实恢复产生的待人工确认 `pub_0004/rcpt_001`；`com.mixfleet.probe.hosttest`（旧壳）未卸载；两个 spike 包（`com.mixfleet.spike.material/framework`）未卸载可随时卸。
6. 未做 git commit（仓库工作区还有大量本任务之外的未提交改动，由用户决定提交时机）。
7. `scripts/build-android.sh`（bash 版）已同步但本机无 bash 未实跑；以 `build-apk.ps1` 为准。

## 6. 复现命令

```powershell
# 构建（复用已有 .so；去掉 -SkipCargo 则连 Rust 一起编）
pwsh -NoProfile -File shared-core\android\build-apk.ps1 -SkipCargo
# 产物：shared-core\report\mixfleet-core-arm64-v8a-ffmpeg.apk

# 测试
cd shared-core; cargo test --offline

# 真机（adb = D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe）
adb install -r shared-core\report\mixfleet-core-arm64-v8a-ffmpeg.apk
adb shell am start -S -n com.mixfleet.probe/.MainActivity                       # 首屏 第 1 步
adb shell am start -S -n com.mixfleet.probe/.MainActivity --ei ui_step 3        # 直达发布
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun slice    # 竖切（刷新「开始混剪」状态）
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun canceltest
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun checks --ez ui_advanced true --es ui_scroll bottom
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun export_pkg
adb shell am start -S -n com.mixfleet.probe/.MainActivity --es autorun import_pkg --es package_path /sdcard/Android/data/com.mixfleet.probe/files/migration/incoming.zip
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action run_mix --ei count 4 --es caller adb   # 热启动 onNewIntent 生效
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action cancel
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action status  # logcat: host_status …
adb shell am start -n com.mixfleet.probe/.MainActivity --es host_action run_publish --es alias 主号
adb shell cmd uimode night yes   # 深色；测完 night no
```