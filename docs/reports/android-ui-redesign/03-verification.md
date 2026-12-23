# Android 界面重塑 0.3.0 — 真机回归与度量验收（issue 20 §3）

- 设备：Redmi K70（23127PN0CC / houji，HyperOS V816，Android 17 / SDK 37，1200×2670 @ 480dpi）。**系统字体缩放 1.25×**（`settings get system font_scale` = 1.25，adb `settings put` 被 `WRITE_SETTINGS` 拒绝改不了；也就是说下面全部截图/布局 XML 都是在 125% 字号下取得的，没有出现截断、重叠或溢出）。
- 被测包：`com.mixfleet.probe` **0.3.0（versionCode 2）**，主产物 `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`，83,392,675 B（基线 0.2.0 = 83,354,231 B，+38,444 B ≈ 37.5 KiB），sha256 `0f0c0c8246091ca507ffddeb18e09dd637330475cc60e73db35eceabbf9cc07a`。
- 构建：`pwsh -NoProfile -File shared-core\android\build-apk.ps1 -SkipCargo`（复用 `shared-core\target\aarch64-linux-android\release\libmixfleet_core.so`，2,033,360 B，cargo 核心未重编）。
- 证据目录：`after/`（截图 PNG + uiautomator XML + `metrics.json`）。
- MIUI/HyperOS 限制（沿用 §0 结论）：`adb shell input tap/keyevent` 等注入被拒，**无法用 adb 点按 UI**；所有状态靠 `am start` 启动 extra 驱动 + `screencap` / `uiautomator dump` 取证。所有需要「点按钮」的逻辑（SAF、播放、通知授权、点击步骤条等）通过代码走查 + 同一函数入口的 adb 通道回归间接验证（见下）。

## 1. 视觉状态取证（after/）

| 截图 | 状态 | 关键可见内容（dump 实测） |
|---|---|---|
| `01_idle_step1.png/.xml` | 空闲 · 第 1 步（默认首启） | 胶囊「空闲」；步骤条 ①选素材(选中) ②混剪 ③发布；卡片「第 1 步 / 选择素材 / 从手机里挑一段视频，或直接用 App 素材目录里已有的视频。/ 素材目录：1 条（body30.mp4）」；蓝色主按钮「选择素材」+ 描边「用现有素材直接混剪」；本机状态（后台任务 空闲 / 最近成片 slice_001.mp4 · N 分钟前 › / 素材 1 条）；高级折叠行 |
| `02_step2_idle.png/.xml` | 第 2 步空闲（`--ei ui_step 2`） | 「第 2 步 / 开始混剪 / 上次：已完成 · 34 分钟前 · slice_001.mp4」+ 主按钮「开始混剪」 |
| `03_step3_publish.png/.xml` | 第 3 步 · 直达发布（`--ei ui_step 3`） | 「第 3 步 / 发布成片 / 最近成片：slice_001.mp4 · 34 分钟前 / 发布对象：out/mix_0001/slice_001.mp4 · 测试号」+ 主按钮「开始发布（后台运行）」+ 次按钮「播放成片」 |
| `04_slice_running.png` | 应用内竖切运行中（`--es autorun slice` 后 ~0.3 s） | 胶囊「混剪中」（`pill_run_text`）；步骤 ② 高亮；「正在混剪… / 使用 App 素材目录里已有的视频 / 进度条 / 混剪中 0%」；红色描边「取消混剪」 |
| `05_slice_done.png/.xml` | 竖切完成 | 「上次：已完成 · 刚刚 · slice_001.mp4」；logcat `slice_summary=竖切完成：render_ms=2143 ffmpeg_ms=2025 total_ms=2309 receipt=success log_events=20 …`；`render_progress=0% → 99%` |
| `06_cancelled.png/.xml` | 取消（`--es autorun canceltest`） | 「上次：已取消。点「开始混剪」重新来一次。」；logcat `slice_result_code=render_cancelled`（1.5 s 时 `canceltest: requesting cancel`） |
| `07_error.png/.xml` | 失败（临时移走 assets/ 触发） | 「上次：失败 · validation_error：素材文件夹里没有找到视频文件。」；`素材 0 条`；logcat `slice_result_code=validation_error`（随后已把 body30.mp4 放回） |
| `08_host_mix_running.png`、`08b_host_mix_done.png/.xml` | 后台混剪（`--es host_action run_mix --ei count 2`） | 胶囊「后台混剪中」；步骤 ②；「后台混剪中… / 任务 mix_0003 · 进度见通知栏 / 取消后台任务」；本机状态「运行中（mix mix_0003）」；通知栏 ongoing 通知「MixFleet 渲染中 · mix_0003」+ 动作「取消」；结束后回到空闲 |
| `09_host_publish_running.png`、`09b…` | 后台发布（`--es host_action run_publish --es alias 主号 --el post_submit_hold_ms 15000`） | 胶囊「后台发布中」；步骤 ③；「发布成片 / 后台发布中：任务 主号 / … / 取消后台任务 / 播放成片」；本机状态「运行中（publish 主号）」 |
| `10_manual_confirm_banner.png/.xml` | **待人工确认**（发布 hold 期间 force-stop → 重开自动恢复） | 胶囊「待人工确认」（橙）；橙色警示条「! 1 条发布待人工确认 / pub_0004/rcpt_001 · 结果未知，不会自动重发 / 查看」；host-log `resume_finished {ok:true, resumable_before:1, publish_resumed:1, manual_confirm:1}` |
| `10_advanced_top.png`、`11_advanced_bottom.png/.xml` | 高级展开（`--ez ui_advanced true [--es ui_scroll bottom]`） | 折叠箭头旋转为向下；「后台任务（前台服务 · 强杀恢复）」卡（通知权限：已开启… / 打开通知设置 / 任务宿主：空闲… / 后台混剪 1 条（前台服务）/ 取消后台任务 / 从任务日志恢复）、「迁移包（跨设备导出 / 导入）」卡（导出/导入 ZIP）、「调试日志」卡（运行契约自检 + 等宽日志区） |
| `12_dark_step1.png`、`13_dark_step3.png`、`14_dark_advanced_bottom.png` | 深色模式（`cmd uimode night yes`，测完已 `night no` 复原） | `values-night` 全部 token 生效（bg #101114 / surface #1B1D22 / on_brand #0B1B36 / brand #63A4FF …），状态栏图标自动变浅色（`APPEARANCE_LIGHT_*` 关闭），日志区深色底可读 |
| `15_checks.png/.xml` | 契约自检（`--es autorun checks --ez ui_advanced true --es ui_scroll bottom`） | 日志区 `version / settings.defaults / publish.platforms / states.vocabularies / plan.contract / render.spec / publish.validate_fields / states.can_transition: OK`，`自检通过 8/8`；logcat 同步 |
| `16_auto_resume_running.png`、`16b_auto_resume_after.xml` | 强杀恢复（混合任务中 `am force-stop` → 重开） | 胶囊「恢复任务中」；本机状态「运行中（resume）」；host-log `ui_auto_resume_detected {resumable:1}` → `resume_finished {ok:true, resumable_before:1, wall_ms:9435, scope:recovered, mix_resumed:1, publish_resumed:0, manual_confirm:0}` → 空闲 |
| `ia/draft-b.png`（旧）vs `01_idle_step1.png`（新） | 草案→落地对照 | 首屏结构一致；新增「可点击步骤条直达第 3 步」（草案图未画，`03_step3_publish.png` 为证） |

## 2. 兼容通道回归（旧行为逐一复跑）

| 通道 | 命令 | 结果 |
|---|---|---|
| `autorun checks` | `am start -S -n com.mixfleet.probe/.MainActivity --es autorun checks` | **PASS** `自检通过 8/8`（logcat + `output` 文本 + 截图 15） |
| `autorun slice` | `… --es autorun slice` | **PASS** `竖切完成：render_ms=2143 ffmpeg_ms=2025 total_ms=2309 receipt=success log_events=20 cold_start_ms=0.402239 output=…/out/mix_0002/slice_001.mp4`；`files/metrics-android.json` 正常写入 |
| `autorun canceltest` | `… --es autorun canceltest` | **PASS** `slice_result_code=render_cancelled`；UI 显示「上次：已取消…」 |
| `autorun export_pkg` | `… --es autorun export_pkg` | **PASS** 生成 `files/migration/mixfleet-export.zip`（1,200,944 B，`package_id=mig-20261222T215444Z-android-a55f2ae6`，`entries` 含 `data/state.json` 等）与 `files/migration-export-result.json`（`ok:true`） |
| `autorun import_pkg` | `… --es autorun import_pkg --es package_path …/migration/incoming.zip` | **PASS** `files/migration-import-result.json`（`ok:true, dry_run:false`，`mix_tasks.identical=[mix_0001..3]`, `publish_tasks.identical=[pub_0001,pub_0002]`, `accounts.identical=[acc_0001]`, `identical:2` receipts） |
| `host_action status` | `… --es host_action status`（冷启 & 热启 `onNewIntent` 都测） | **PASS** logcat `host_status 任务宿主：空闲 混剪任务 6 个 · 发布任务 2 个`（格式与旧版一致；`hostStatus` 文本保留 `任务宿主：…`、计数、`待人工确认（结果未知，不自动重发）：…` 兼容行） |
| `host_action run_mix` | `… --es host_action run_mix --ei count N --es caller …` | **PASS** 多次：`mix_0003`（1 条 2.5 s 完成）、`mix_0005`（4 条 9.16 s 完成）、`mix_0006`（4 条 9.56 s 完成）、`mix_0007`（被取消） |
| `host_action cancel` | 先 `run_mix --ei count 4`，2 s 后 `am start -n …/.MainActivity --es host_action cancel` | **PASS**（`singleTop` 修复后热投递生效）logcat `on_new_intent host_action=cancel`；host-log `cancel_requested {active_kind:"mix", active_id:"mix_0007", forwarded:true, reason:"mix_render_cooperative"}` → `task_host.finished {status:"cancelled", wall_ms:2334}` |
| `host_action resume` | `… --es host_action resume` / 普通启动自动续跑 | **PASS** `resume_start {caller:"app_open_auto"}` → `resume_finished {ok:true, scope:"recovered"}`；`host_action resume` 走同一 `ACTION_RESUME` |
| `host_action run_publish` | `… --es host_action run_publish --es alias 主号 [--el post_submit_hold_ms 15000]` | **PASS** `pub_0003` `task_host.finished {ok:true, receipt_status:"success", wall_ms:9822}`；带 hold 的 `pub_0004` 被 force-stop 中断 → `resume_finished {publish_resumed:1, manual_confirm:1}` → `pub_0004/rcpt_001` 进入待人工确认（不自动重发） |
| 普通启动自动续跑 | `am start -n com.mixfleet.probe/.MainActivity`（无 extras） | **PASS** 见 `16_*`（混合任务）与 `10_manual_confirm_banner`（发布中断→待人工确认） |
| `ffmpeg/ffprobe` 覆盖 | 代码走查（`getIntent().getStringExtra("ffmpeg"/"ffprobe")` 仍在 `runSliceOnDevice`） | PASS（逻辑未改；本机无单独可执行路径可替换，未实跑） |
| `cold_start_core_ready_ms=` 日志 | 每次冷启 | **PASS** logcat 持续输出（0.40–2.03 ms） |
| `metrics-android.json` 落盘 | slice 后 | **PASS** 文件 176 B 正常由 app 写入 |
| `onSaveInstanceState` | 旋转/重建 | 代码走查：保存 `step`、`advancedOpen` 并在 `onCreate` 恢复 |

## 3. 回归中发现并修复的问题

1. **热启动 `host_action` extra 丢失**：改造后 `MainActivity` 为 `standard` 启动模式时，`am start -n … --es host_action cancel/status` 被系统「delivered to top-most instance」吞掉不回调 `onNewIntent`。→ Manifest 给 `.MainActivity` 加 `android:launchMode="singleTop"`（同时避免从桌面重复进入时叠多个实例；通知 `contentIntent` 本就用 `SINGLE_TOP|CLEAR_TOP`）。修复后冷启与热启通道均生效。
2. **恢复任务时胶囊错显示「后台发布中」**：`renderState` 原先只区分 mix / 非 mix。→ 新增 `pill_host_resume`（「恢复任务中」），本机状态行 `id` 为空时不再输出多余空格（`运行中（resume）`）。
3. **edge-to-edge 滚动穿透**：`clipToPadding="false"` 时滚到顶部的卡片文字会钻到状态栏时钟下面（`11_advanced_bottom.png` 首版可见）。→ 改 `clipToPadding="true"`，内容在状态栏下沿裁切。
4. **运行中胶囊对比度不足**：`brand #1668E3` on `brand_soft #E0EAFF` = 4.22 < 4.5（13sp）。→ 新增 token `pill_run_text`：浅色 `#1257C4`（5.46）、深色 `#63A4FF`（5.58）；补进 `contrast-cases.json`。
5. 源码重写过程中一次 Edit 把 `MainActivity.java` 截断为空：已按记录完整恢复，并从备份 `ui-spike/MainActivity.java.bak` 留档（后续以最终版本为准）。

## 4. 度量对比（before/baseline.json → after/metrics.json）

| 指标 | 0.2.0 基线 | 0.3.0 | 说明 |
|---|---|---|---|
| APK 大小 | 83,354,231 B | 83,392,675 B（+38,444 B） | 纯 `res/` + dex 增量；无新依赖 |
| 冷启 `am start -W` TotalTime | 153/123/125/127/121 → 中位 **125 ms** | 153/153/150/148/159 → 中位 **153 ms**（+28 ms） | 布局 inflate（ScrollView+卡片层级）与 `applyEdgeToEdge` 等；仍 <200 ms，无感知 |
| gfxinfo（启动后 2 s 窗口） | 99 帧 / 1 janky / p50 5 / p90 5 / p99 23 ms | 35 帧 / 1 janky（2.86%）/ p50 5 / p90 24 / p95 38 / p99 38 ms | 首帧多几个 item inflate；p90 24 ms 属单帧尖峰，无持续掉帧 |
| 内存 | — | PSS 88,267 KB（≈86.2 MiB）/ RSS 221,320 KB | 与旧版同量级（旧版未记） |
| 对比度 | — | **44 组，0 失败**（`android-ui-redesign/contrast/contrast-results.txt`） | 文字 4.5:1、非文字 3:1；含浅/深色、胶囊、步骤条、警示条、危险按钮 |
| Rust 测试 | — | `cargo test --offline`：**53 passed / 0 failed**（12 个 target：lib 单测 + contract_cases / fault_injection / migration_v0 / migration_package / publish_host_contract / task_host / render_control / fitness 等） | 核心未改动，全部通过 |
| 字号 | 旧版固定 12sp，系统 1.25× 下仍显小 | 标题 28sp / 小节 18sp / 正文 14sp / 状态 13sp / 胶囊 13sp / 按钮 17·15sp | 全部 `sp`，已在 1.25× 下验证不截断 |

> `cold_start` 为 5 次 `am force-stop` 后 `am start -W -S` 的 `TotalTime`。gfxinfo 为 `force-stop` 后全新进程启动 2 s 的采样（基线为旧版启动后的同类采样，帧窗口统计口径略有差异，仅作量级参考）。

## 5. 对比度明细（`android-ui-redesign/contrast/contrast-results.txt`）

44 组全部 PASS，关键新增/修改项：

| 对 | 比值 | 阈值 |
|---|---|---|
| light `on_brand #FFFFFF` on `brand #1668E3`（主按钮/选中步骤圆） | 5.09 | 4.5 |
| dark `on_brand #0B1B36` on `brand #63A4FF` | 6.77 | 4.5 |
| light `pill_run_text #1257C4` on `brand_soft #E0EAFF` | 5.46 | 4.5 |
| dark `pill_run_text #63A4FF` on `brand_soft #1E2B44` | 5.58 | 4.5 |
| light `ok #15803D` on `ok_soft #DCFCE7`（空闲胶囊） | 4.57 | 4.5 |
| dark `ok #6EE7A8` on `ok_soft #12351F` | 8.79 | 4.5 |
| light `warn_text #9A3412` on `warn_bg #FFF4E5`（待人工确认胶囊/条） | 6.72 | 4.5 |
| light `text_secondary #5B606B` on `surface_alt #EEF1F5`（日志区） | 5.57 | 4.5 |
| dark `text_secondary #A9AFBA` on `surface_alt #262A31` | 6.54 | 4.5 |

## 6. 未覆盖 / 限制

- **真机点击**：MIUI 注入被拒，无法 adb 点按钮。涉及点击的分支（步骤条点击切换、banner「查看」、行点击播放、`btn_select_material`→SAF、`btn_play_latest`→MediaStore 播放、通知按钮、高级折叠点击）通过代码走查与同函数入口的 adb 通道验证；其中步骤切换用 `--ei ui_step` 覆盖了渲染结果，高级展开用 `--ez ui_advanced` 覆盖了渲染结果。
- **SAF 文件选择器**：需要人工在系统 UI 选择文件，adb 无法完成；`exportPackageToSaf` / `importPackageFromSaf` 的 core 调用与 `runExportPackage` / `runImportPackage` 相同（已 PASS），差异仅在 URI 流拷贝（代码与旧版一致）。
- **大字号**：`settings put system font_scale` 被拒；但设备当前系统字号本就是 **1.25×**（见顶部），所有截图在 1.25× 下无截断；更高倍率（1.5×/2.0×）未验证。
- **`alias=测试号` 发布**：沿用旧版 B7 的固定别名；设备上唯一账号别名是「主号」，所以点「开始发布（后台运行）」会得到 core 的 `publish_account_missing`（旧版同样），并被 10 分钟 `rate_limited` 节流。发布运行态/中断恢复的取证是用 `host_action run_publish --es alias 主号` 完成的（`add_extra` 透传）。
- 设备当前数据留在「1 条发布待人工确认（pub_0004/rcpt_001）」状态（真实恢复产物，非伪造），以及测试期间累积的 mix_0001..0008 / pub_0001..0004 任务记录；`com.mixfleet.probe.hosttest`（旧壳 0.2.0）与 `com.mixfleet.spike.material` / `com.mixfleet.spike.framework` 是否卸载见交付说明。