# Android 界面重塑 — 功能等价清单（issue 20 §0 底账）

> 取证设备：Redmi K70（23127PN0CC / houji，HyperOS V816，Android 17 / SDK 37，1200×2670 @ 480dpi）。
> 取证对象：改造前 `com.mixfleet.probe` 0.2.0（`MainActivity.java` 纯代码拼装：1 ScrollView + 1 LinearLayout + 11 Button + 6 TextView + 1 ProgressBar，无 `res/`）。
> 取证产物：`before/01…07` 截图 + uiautomator XML 与 `before/baseline.json`。
> 「新界面归宿」列在用户拍板 IA 后回填（见本文件末尾「归宿」更新记录）。

## 一、改造前界面清单（uiautomator dump 实测）

| # | 控件（文本） | 类型 | 高度 | 现状行为（代码入口） |
|---|---|---|---|---|
| T1 | `MixFleet 渲染（arm64 · FFmpeg + JNI）` | TextView 18sp | 78px/26dp | 固定标题；因 targetSdk 35 + 未处理安全区，与状态栏时钟重叠（见 `01_idle_clean.png`） |
| T2 | `output` 日志输出（12sp） | TextView | 动态 | `append()` 的追加流：核心就绪/契约信封/自动续跑提示/任务结果/错误/SAF 导入/迁移包/契约自检全写在这里；无上限、混在一起 |
| T3 | `后台任务宿主（前台服务 · 强杀恢复）` | TextView 15sp | — | 分组标题 |
| T4 | `notifGuide` 通知权限说明 | TextView 12sp | — | `refreshHostSection()`：已开启/未授权提示，随通知权限刷新 |
| T5 | `hostStatus` 任务宿主状态 | TextView 12sp | — | `refreshHostSection()`：`任务宿主：运行中/空闲` + 混剪/发布任务计数 + 待恢复数 + **待人工确认（结果未知，不自动重发）：task/receipt 列表** |
| T6 | `迁移包（双端导出 / 导入 · SAF 选文件）` | TextView 15sp | — | 分组标题 |
| B1 | `选择素材（SAF）` | Button | 144px/48dp | `pickVideoViaSaf()` → `ACTION_OPEN_DOCUMENT video/*` → 复制到 `files/assets/<name>` → 自动 `startSliceThread(name)` |
| B2 | `运行竖切（导入→混剪1条→发布回执）` | Button | 48dp | 应用内 `startSliceThread("")`（`CoreBridge.runSlice`） |
| B3 | `取消渲染` | Button | 48dp | `CoreBridge.cancelRender(true)` + 日志「已请求取消渲染…」 |
| B4 | `播放最新成片` | Button | 48dp | `playLatestOutput()`：取 `out/` 下最新非空文件 → API 29+ 经 MediaStore 发布后 `ACTION_VIEW` |
| B5 | `授权通知权限` / `打开通知设置` | Button | 48dp | `onNotifButton()`：API 33+ 请求 `POST_NOTIFICATIONS`（持久化 `notif_asked`）；已授权/永久拒绝 → 跳系统通知设置；回调 `onRequestPermissionsResult` 写日志并刷新 |
| B6 | `后台渲染 1 条（前台服务）` | Button | 48dp | `TaskHostService.ACTION_RUN_MIX`，caller=`ui_button` |
| B7 | `后台发布成片（前台服务）` | Button | 48dp | `TaskHostService.ACTION_RUN_PUBLISH`，alias=`测试号`，video=`out/mix_0001/slice_001.mp4`，caller=`ui_button` |
| B8 | `取消后台渲染任务` | Button | 48dp | `TaskHostService.sendCancel()`（与通知栏取消同一路径） |
| B9 | `从任务日志恢复` | Button | 48dp | `TaskHostService.ACTION_RESUME`，caller=`ui_button` |
| B10 | `导出迁移包（SAF 保存 ZIP）` | Button | 48dp | `pickExportZipViaSaf()` → `ACTION_CREATE_DOCUMENT` → `exportPackageToSaf(uri)`（core `migration.export` → 写 cache → 流到 URI）→ `completeMigration` |
| B11 | `导入迁移包（SAF 选择 ZIP）` | Button | 48dp | `pickImportZipViaSaf()` → `ACTION_OPEN_DOCUMENT` → `importPackageFromSaf(uri)`（流进 cache → core `migration.import`）→ `completeMigration` |
| P1 | `renderProgress` | ProgressBar horizontal，max 10000 | 44px | `progressPoll` 每 200ms 读 `CoreBridge.renderProgress()`（bps）；每 10%/≥99% 打 `render_progress=` 日志 |

其它隐式状态：
- `maybeAutoResume()`：正常启动（无 `autorun` 且无 `host_action`）时，若 `tasks.overview.resumable` 非空 → 提示并 `startHostResume("app_open_auto")`。
- `handleHostIntent(intent)`：`onCreate` 与 `onNewIntent` 均调用；支持 `host_action=cancel|resume|status|run_mix|run_publish`，`copyHostExtras()` 透传 20 个 extra。
- `onResume()` → `refreshHostSection()`。
- 冷启动日志：`cold_start_core_ready_ms=… process_ready_ms=… version=…`（logcat tag `MixFleetProbeC`）。
- `output` 内的 `=== 契约自检 ===` 段（仅 `autorun checks` 触发；8 个 op 的结果与计数）。

## 二、adb 自动化通道（行为与返回必须原样保留）

| 通道 | 触发 | 期望行为 |
|---|---|---|
| `am start -n …/.MainActivity --es autorun checks` | `onCreate` | 后台线程 `runContractChecks()`：8 个 op 写 Logcat + 日志区，含 `自检通过 8/8` |
| `--es autorun slice` | `onCreate` | `startSliceThread("")`：竖切→写 `files/metrics-android.json`→日志 `竖切完成：render_ms=… total_ms=… receipt=… output=…` / `任务结束（code）：message` |
| `--es autorun canceltest` | `onCreate` | 启动竖切 1.5s 后 `cancelRender(true)` |
| `--es autorun export_pkg [--es package_out <path>]` | `onCreate` | `runExportPackage`：默认 `files/migration/mixfleet-export.zip`；结果写 `files/migration-export-result.json` |
| `--es autorun import_pkg [--es package_path <path>]` | `onCreate` | `runImportPackage`：默认 `files/migration/incoming.zip`；结果写 `files/migration-import-result.json` |
| `--es host_action cancel` | `onCreate`/`onNewIntent` | `sendCancel`，日志 `host_action=cancel 已发送取消请求（与通知取消动作同一路径）` |
| `--es host_action resume` | 同上 | `ACTION_RESUME` caller=`host_action` |
| `--es host_action status` | 同上 | Logcat `host_status <hostStatus 单行文本>`（含 `任务宿主：…`、计数、`待人工确认…`） |
| `--es host_action run_mix …` | 同上 | `ACTION_RUN_MIX` caller=`host_action`，透传 extras |
| `--es host_action run_publish …` | 同上 | `ACTION_RUN_PUBLISH` caller=`host_action`，透传 extras |
| 普通启动（无 extras） | `onCreate` | `maybeAutoResume()` 自动续跑 |
| `--es ffmpeg/--es ffprobe <path>` | `runSliceOnDevice` | 覆盖 ffmpeg/ffprobe 可执行路径 |

## 三、改造前实测的界面问题（作为重塑依据）

1. 无 `res/`、无统一间距/配色/字阶；18 个控件全部平铺在一列，**首屏没有「当前状态 + 主操作」**：最突出的位置是 3 行核心日志和「选择素材 / 运行竖切」两个同权重灰按钮。
2. 标题与系统状态栏重叠（edge-to-edge 未处理）。
3. 所有按钮同为系统默认灰底，主次不分；11 个按钮单列排布，首屏信息密度高但可读性差。
4. 调试/迁移/通知权限与日常主操作混在一起（T2 日志占 5 行以上，原始 JSON 直接展示，如 `契约信封：{"ok":true,...}`）。
5. 待人工确认只在底部一行 12sp 文字里出现（`04_manual_confirm.png`），没有置顶警示。
6. 正文 12sp、无卡片层次；无深色适配（`Theme.Material.Light.NoActionBar` 固定浅色）。

## 四、新界面归宿（0.3.0「草案 B + 科技蓝 + 直白精简 + 高级折叠」回填）

原则：上表每一行在新界面都有明确归宿，不删除任何能力；括号内为 `res/` 控件 id 或代码入口。

| 旧 # | 新界面位置（归宿） | 新文案 / 说明 |
|---|---|---|
| T1 标题 | 顶部 header（`title`） | `MixFleet` 28sp；已做 edge-to-edge：ScrollView 按系统栏 inset 加 padding，不再与状态栏重叠 |
| T2 `output` 日志 | 高级折叠 → 调试日志卡（`output`，12sp 等宽、可选中） | 追加内容与格式不变（核心就绪/契约信封/自动续跑/任务结果/错误/SAF 导入/迁移包/契约自检）；首屏默认不可见 |
| T3 宿主分组标题 | 高级折叠 → 「后台任务（前台服务 · 强杀恢复）」小标题 | 文案改为直白精简 |
| T4 `notifGuide` | 高级折叠 → 后台任务卡内（`notif_guide`） | 「通知权限：已开启…」/「通知权限：未开启…」 |
| T5 `hostStatus` | ① 首屏顶部**状态胶囊**（`state_pill`：空闲/混剪中/后台混剪中/后台发布中/恢复任务中/待人工确认）+ ② 首屏**待人工确认警示条**（`banner_confirm`，橙色，带「查看」→ 直达第 3 步）+ ③ 高级折叠内完整文本（`host_status`，沿用旧格式以兼容 `host_action=status` 日志） | 待人工确认从底部 12sp 一行改为置顶警示条 |
| T6 迁移包分组标题 | 高级折叠 → 「迁移包（跨设备导出 / 导入）」小标题 | — |
| B1 选择素材 | 第 1 步卡片主按钮（`btn_select_material`，蓝底 56dp） | 「选择素材」，行为不变（SAF 导入后自动 `startSliceThread(name)`） |
| B2 运行竖切 | 第 1 步次按钮（`btn_use_existing`，描边 48dp）→ 「用现有素材直接混剪」，进入第 2 步；第 2 步主按钮（`btn_mix_primary`）空闲态为「开始混剪」 | 运行中该按钮变 danger「取消混剪」 |
| B3 取消渲染 | 第 2 步主按钮运行态（`btn_mix_primary` → danger「取消混剪」）→ `CoreBridge.cancelRender(true)` | 不再单独占一行；运行时进度条 + 「混剪中 N%」见 `progress_block` |
| B4 播放最新成片 | 第 3 步次按钮（`btn_play_latest`）＋「本机状态」卡「最近成片」行（`row_latest`，整行可点） | 「播放成片」；行为不变（MediaStore 发布 + ACTION_VIEW） |
| B5 授权通知 / 打开通知设置 | 高级折叠 → 后台任务卡（`notif_button`） | 文案随权限状态切换，逻辑不变 |
| B6 后台渲染 1 条 | 高级折叠 → 后台任务卡（`host_render`） | 「后台混剪 1 条（前台服务）」，`ACTION_RUN_MIX` caller=`ui_button`；启动后首屏自动跳到第 2 步并显示「后台混剪中…」卡片 |
| B7 后台发布成片 | 第 3 步主按钮（`btn_publish_primary`，蓝底 56dp） | 「开始发布（后台运行）」，**alias=`测试号`、video=`out/mix_0001/slice_001.mp4`、caller=`ui_button` 与旧版完全一致**；发布中变 danger「取消后台任务」 |
| B8 取消后台渲染任务 | 高级折叠 → 后台任务卡（`host_cancel`）；任务运行中第 2/3 步主按钮也变「取消后台任务」 | 都走 `TaskHostService.sendCancel()`（与通知栏取消同一路径） |
| B9 从任务日志恢复 | 高级折叠 → 后台任务卡（`host_resume`） | 「从任务日志恢复」，`ACTION_RESUME` caller=`ui_button`；正常启动的 `maybeAutoResume()` 不变 |
| B10 导出迁移包 | 高级折叠 → 迁移包卡（`export_pkg`） | 「导出迁移包（保存 ZIP）」 |
| B11 导入迁移包 | 高级折叠 → 迁移包卡（`import_pkg`） | 「导入迁移包（选择 ZIP）」 |
| P1 进度条 | 第 2 步运行态（`progress_block`：`renderProgress` + `progress_text`） | 高度 8dp、圆角，主色填充；`progressPoll` 200ms 采样与日志不变 |
| 契约自检 | 高级折叠 → 调试日志卡（`btn_checks`） | 「运行契约自检」，8 op 结果写日志与 logcat（`自检通过 8/8`） |
| 新增：步骤条 | 顶部三段 `step_1/2/3`（①选素材 ②混剪 ③发布），可点击直达任意一步 | 回应「本地可能已有剪好的成片，可直接跳到发布」 |
| 新增：本机状态卡 | 首屏（`row_host_value` / `row_latest` / `row_assets_value`） | 后台任务：空闲/运行中（kind id）；最近成片：文件名 · 相对时间 ›；素材：N 条 |
| 新增：步骤 2/3 上次结果一句话 | 第 2 步 `page2_body`；第 3 步 `page3_latest` + `page3_target` | 「上次：已完成 · N 分钟前 · slice_001.mp4」/「上次：失败 · code：message」/「上次：已取消。点「开始混剪」重新来一次。」；发布对象：`out/mix_0001/slice_001.mp4 · 测试号`（文件不存在时标注「文件不存在，先混剪或选择素材」） |
| 新增：UI 冒烟 extra | `--ei ui_step 1\|2\|3`（亦接受 `--es`）、`--ez ui_advanced true`、`--es ui_scroll bottom\|<px>` | 仅用于真机取证/回归；不影响既有通道，默认启动行为不变（仍落第 1 步） |

**旧行为兼容清单（已逐项回归，详见 `03-verification.md`）**：`autorun=checks/slice/canceltest/export_pkg/import_pkg`、`host_action=cancel/resume/status/run_mix/run_publish`（含 `copyHostExtras` 透传）、`ffmpeg/ffprobe` 覆盖、普通启动自动续跑、`host_status` 日志格式、`metrics-android.json` 落盘、`migration-export-result.json` / `migration-import-result.json` 落盘、`cold_start_core_ready_ms=` 日志。

**已知边界（沿用旧版行为，未改）**：
- 第 3 步「开始发布（后台运行）」与旧 B7 一样固定 `alias=测试号`；若设备上只有其他别名（如「主号」）的账号，core 返回 `publish_account_missing`，界面会把任务宿主状态刷新回「空闲」，具体错误只在调试日志/`task-host/publish_result.json` 里。真正能跑通发布的是 core 已配置的别名（或走 `host_action run_publish --es alias 主号`）。
- 发布 10 分钟频率保护（`rate_limited`）由 core 决定，UI 不做额外倒计时提示。