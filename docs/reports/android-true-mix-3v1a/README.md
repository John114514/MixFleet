# Android 端真混剪（Issue 24）：真机验证与跨端一致性报告

> 验收项：手机端把「选 1 个素材就自动竖切」换成和桌面端等价的真混剪：最多 3 个视频（钩子 / 正文 / 结尾，正文必填）+ 1 个配乐（选填）；选完只进清单，展示文件名、时长、有无音轨，可移除/替换，清单跨启动保留；点「开始混剪」才经前台任务宿主运行；混剪只用本次清单里的素材；配乐沿用桌面默认音量（原声 100% + 配乐 25%）；一次出 1 条成片（9:16 · 480p · 无转场）；同素材下桌面端与 Android 端 ffprobe 指纹与任务日志段顺序一致。
> 原始证据：`docs/reports/android-true-mix-3v1a/`（`screenshots/`、`dumps/`、`logs/`、`artifacts/`、`tools/`）。

## 1. 结论

| 验收项 | 实测结论 |
| --- | --- |
| 核心 JNI 混剪创建入口支持显式有序素材清单（含角色）+ 可选配乐，保留原目录扫描兼容路径 | 共享核心 `planner.rs` 新增 `normalize_materials`（角色校验、正文必填、最多 3 个视频、去重、可选 bgm），`normalize_config` 命中 `materials` 走清单模式、否则仍扫描目录；JNI `mixCreateTask` 检测 `materials` 走清单、否则走 `assets_dir`；新增 `mediaProbe(ffprobe, file, role)`。`cargo test --offline` 全绿（含新增 `tests/explicit_manifest.rs` 5 例 + 既有目录扫描回归）。 |
| 手机端可按槽位选择最多 3 视频 + 1 音频，选完展示清单不自动开始；可移除/替换，缺正文或超量时给出直白提示并禁用开始 | 第 1 步改为 钩子/正文/结尾/配乐 4 个槽位行（选择/替换、移除、文件名 + 时长 + 有无音轨）。SAF 选完只复制到 `files/picked/<role>/` 并 probe 入清单，不触发渲染。缺正文：`缺少正文视频：请至少选择 1 个正文视频。 正文是成片的主体，必须选择。` 且「开始混剪」`enabled=false`；超量（4 个视频条目）：`视频最多选 3 个（钩子、正文、结尾各 1 个）。 请先移除多余的视频再开始混剪。` 且 `enabled=false`。 |
| 点「开始混剪」后经前台任务宿主执行，进度/取消/强杀恢复可用；失败槽位给出人能看懂的原因 | 「开始混剪」→ `startManifestMix()` → `TaskHostService ACTION_RUN_MIX`（携带 `manifest_json`）→ 共享核心 `mixCreateTask`（`source=manifest`）。宿主日志按 `ui_manifest_start → ui_host_request → service_created → service_start_command → task_host.start → locks_acquired → mix_task_created → mix_run_begin → task_host.finished → service_stopped` 走完，`wall_ms=1370`，结束后 `service_running=false`。前台通知/进度/取消/强杀恢复沿用 Issue 12 已验证的同一套宿主代码（本轮未改动），`run_mix` 目录扫描兼容通道原样保留。 |
| 清单跨启动保留，混剪只使用清单内素材；输出为最新成片，沿用默认参数与音量 | `SharedPreferences` 持久化 `slots_v1`；force-stop 后冷启动日志 `manifest_restored slots=4 dropped=0`，截图与重启前一致（3 视频 + 1 配乐）。`m_3plus1.json` 任务 `config`：`count=1, aspect=9:16, resolution=480p, transition=none, title_mode=none, bgm_volume=0.25, original_volume=1.0, name_prefix=slice`，`segments=hook.mp4 → body.mp4 → ending.mp4`，`bgm=bgm.mp3`；输出 `files/out/mix_0001/slice_001.mp4`；第 2 步与「最近成片」展示 `slice_001.mp4`。 |
| 同素材（3 视频 + 1 音频）下桌面端与 Android 端成片 ffprobe（时长、流数量、分辨率在容差内）与任务日志段顺序一致 | 两端成片均为 `7.5s / 2 streams (video+audio) / 480×854 / h264 yuv420p 30fps / aac 48kHz stereo`；`compare_cross_platform.py` 判定 `PASS`（`duration_diff=0.0s`，`frame_mad=[0.0, 0.0]` ≤ 10.0，`errors=[]`）；段顺序 `[{hook,hook.mp4},{body,body.mp4},{ending,ending.mp4}]` 在桌面 `plan`、Android `task-log` 的 `task.created.data.segments` 与 `state.json` 三处完全一致；配置项逐字段一致（见 `artifacts/consistency_24.json`）。 |
| 首屏不再出现单素材竖切 UI；既有 `autorun=slice|canceltest` 等 adb 通道行为不变 | 布局删除了 `btn_select_material` / `btn_use_existing` / `page1_assets` / `host_render`；全部 uiautomator dump 均不含这些旧 id。`MainActivity` 仍保留 `autorun=slice / canceltest / checks / export_pkg / import_pkg` 分支与 `host_action=run_mix` 目录扫描通道。 |
| 真机截图 + uiautomator XML 覆盖 3+1、2、仅 1、无音频等边界；`cargo test --offline` 全绿 | 见 §3 表：01–08 共 9 张截图 + 对应 XML；`cargo test --offline` 全部 ok（日志 `logs/cargo_test_24.log`）。 |

> 本轮另按用户要求删除了第 1 步标题下那段说明（原 `page1_body`：「最多 3 个视频：钩子 / 正文 / 结尾（正文必填），配乐 1 个（选填）…」），槽位标签与错误提示已自解释。

### 验证环境

- 真机：Redmi K70 / `23127PN0CC`（`houji`，HyperOS，Android 17），序列号 `5d521be1`，1200×2670，density 480，arm64-v8a。
- APK：`shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`（83,507,363 B，versionName 0.3.0），`pm install -r -d --user 0` 覆盖安装。
- 桌面：Windows + `mixfleet.seams.LegacyMixSeam`（共享核心 FFI DLL `shared-core/target/release/mixfleet_core.dll`），FFmpeg/FFprobe 9.1 essentials。
- 素材（`.scratch/multi-platform-core/fixtures24/`）：`hook.mp4`（2.0s 红，有音轨）、`body.mp4`（3.0s 绿，有音轨）、`ending.mp4`（2.5s 蓝，有音轨）、`body_noaudio.mp4`（3.0s 橙，无音轨）、`bgm.mp3`（4.0s 48k 128k）。
- adb 种子/抓证脚本：`.scratch/multi-platform-core/ui_capture.ps1`（通过 `--es ui_manifest_file` / `--es host_action` 驱动，`screencap` + `uiautomator dump`）。

## 2. 实现清单

### 共享核心（`shared-core/`）

- `src/planner.rs`：新增 `MATERIAL_ROLES`、`MAX_EXPLICIT_VIDEOS`、`normalize_materials()`（角色白名单 hook/body/ending、文件存在、视频/音频扩展名校验、正文必填、视频最多 3 个、去重、可选 `bgm`、规范顺序 hook→body→ending）、`has_explicit_materials()`、`has_bgm()`；`normalize_config` 拆为 `normalize_config` + `normalize_common`；清单模式不扫描目录；`build_plan` 显式分支只用清单；`options_view` / `config_summary` 的 `bgm` 用 `has_bgm`。
- `src/ports.rs`：`MediaTools::probe_audio()` 默认回落 `probe_media`。
- `src/cli_tools.rs`：`probe_impl(ffprobe, path, require_video)`；`probe_media` 要求视频，`probe_audio` 允许纯音频。
- `src/jni_bridge.rs`：`mixCreateTask` 检测 `materials` 数组走显式配置（透传 `bgm` / `bgm_volume` / `original_volume`），否则走原 `assets_dir`；`task.created` 日志新增 `source`（`manifest` / `assets_dir`）、`segments:[{role, material}]`、`bgm`；新增 JNI `Java_com_mixfleet_probe_CoreBridge_mediaProbe`（`role=="bgm"` 走 `probe_audio`，否则 `probe_media`）。
- `tests/explicit_manifest.rs`（新增 5 例）：规范排序 + 配乐、可选钩子/结尾/无配乐、缺正文/超量/重复角色/缺文件/坏扩展名/无效角色/坏配乐、显式清单不扫目录、目录扫描兼容回归。

### Android 壳（`shared-core/android/`）

- `java/com/mixfleet/probe/CoreBridge.java`：新增 `native String mediaProbe(String ffprobe, String filePath, String role)`。
- `java/com/mixfleet/probe/host/TaskHostService.java`：`handleRunMix` 若 intent 带非空 `manifest_json`，则 payload 改为 `{"materials":[...],"bgm":...}` 并固定 `count=1 / 9:16 / 480p / none / 无标题 / name_prefix=slice`；否则仍走 `assets_dir` 目录扫描与原有参数；`mix_task_created` 日志增加 `source`、`segments`（数量）、`bgm`。
- `res/layout/activity_main.xml`：第 1 步改为 4 个槽位行（`slot_{hook,body,ending,bgm}_{info,pick,remove}`）+ `manifest_hint` + `btn_start_mix`；删除 `btn_select_material`、`btn_use_existing`、`page1_assets`、`host_render`；按用户要求删除标题下的 `page1_body` 说明段。
- `res/values/strings.xml`：新增槽位与清单文案（`slot_*`、`manifest_hint_empty`、`manifest_hint_ready_fmt`、`manifest_hint_bgm_suffix`、`manifest_hint_no_bgm`、`slot_meta_video_fmt`、`slot_meta_audio_fmt`、`audio_has`、`audio_none`），删除旧竖切相关文案；`page2_running_default` 改为「按清单顺序渲染：钩子 → 正文 → 结尾」。
- `java/com/mixfleet/probe/MainActivity.java`：
  - 槽位 SAF 选择（视频请求码 41、音频 42）：复制到 `files/picked/<role>/<name>`，用 `CoreBridge.mediaProbe` 取时长/音轨并写入清单，不自动渲染；
  - 移除只删 `files/picked/` 内副本，不碰用户原文件；替换即覆盖同角色槽位；
  - `revalidateManifest()` 调共享核心 `plan.contract` 校验，超量（`manifestOverQuota`）直接显示固定提示；`renderManifestState` 统一控制按钮文案、移除按钮显隐、开始按钮可用态与提示颜色；
  - `saveManifest` / `loadManifestFromPrefs`（`SharedPreferences` `mix_manifest/slots_v1`，文件失效自动剔除并提示）；
  - `startManifestMix(caller)`：校验 → 组装 `{"materials":[...],"bgm":...}` → `setStep(2)` → `startForegroundService` 携 `manifest_json` 与 `name="Android 真混剪"`；
  - `host_action=run_manifest`（取 `manifest_file` 或 `ui_manifest_file`，由 `loadManifestFromFile(path, true)` 入清单后调用同一个 `startManifestMix("host_action")`）作为 adb 驱动通道；`run_mix` 原样保留；
  - `lastHostMixLine` 读取 `files/task-host/mix_result.json` 在「上次」行显示最近结果。
- 构建：`shared-core/android/build-apk.ps1 -Abi arm64-v8a -SkipCargo` 成功，APK 与 SO 均为最新（SO 2,131,832 B；APK 83,507,363 B）。

## 3. 真机 UI 证据（边界状态）

所有截图位于 `screenshots/`，对应 uiautomator XML 位于 `dumps/`。注入种子 JSON 位于 `artifacts/../` 之外的本机 `.scratch/multi-platform-core/fixtures24/`，推入设备 `files/migration/`（app 属主目录，adb 可读）。

| 序号 | 文件 | 场景 | 关键 UI 文本（XML 实测） | 开始按钮 |
| --- | --- | --- | --- | --- |
| 01 | `01_manifest_3v1.png/.xml` | 3+1 清单 | 钩子 `hook.mp4 · 时长 2.0 秒 · 有音轨`；正文 `body.mp4 · 3.0 秒 · 有音轨`；结尾 `ending.mp4 · 2.5 秒 · 有音轨`；配乐 `bgm.mp3 · 时长 4.0 秒`；提示 `清单已就绪：3 段视频 + 1 个配乐，点「开始混剪」生成 1 条成片（9:16 · 480p · 无转场）。` | enabled=true |
| 02 | `02_manifest_two.png/.xml` | 2 段视频（钩子 + 正文，无配乐） | `清单已就绪：2 段视频 · 无配乐，点「开始混剪」生成 1 条成片（9:16 · 480p · 无转场）。`；结尾/配乐显示 `未选择（选填）` | enabled=true |
| 03 | `03_manifest_one.png/.xml` | 仅 1 段（仅正文） | `清单已就绪：1 段视频 · 无配乐，…`；只有正文槽位有内容 | enabled=true |
| 04 | `04_manifest_noaudio.png/.xml` | 正文无音轨 | 正文 `body_noaudio.mp4 · 时长 3.0 秒 · 无音轨`；提示 `1 段视频 · 无配乐` | enabled=true |
| 05 | `05_manifest_missing_body.png/.xml` | 缺正文（钩子 + 结尾） | 红色提示 `缺少正文视频：请至少选择 1 个正文视频。 正文是成片的主体，必须选择。`；正文槽位 `未选择（必填）` | enabled=false |
| 06 | `06_manifest_over_quota.png/.xml` | 超量（清单含 4 个视频条目） | 红色提示 `视频最多选 3 个（钩子、正文、结尾各 1 个）。 请先移除多余的视频再开始混剪。` | enabled=false |
| 07a | `07a_manifest_3v1_before_restart.png/.xml` | 重启前（3+1） | 与 01 相同 | enabled=true |
| 07 | `07_manifest_restored.png/.xml` | force-stop 后冷启动恢复 | 4 个槽位、文件名、时长、音轨信息与重启前一致；日志 `manifest_restored slots=4 dropped=0` | enabled=true |
| 08 | `08_mix_done.png/.xml` | 真机混剪完成后的第 2 步 | 第 2 步「上次：已完成 · 刚刚 · slice_001.mp4」；本机状态「最近成片 slice_001.mp4 · 刚刚」 | — |

补充说明：

- 用户点选槽位走 SAF 系统选择器；真机本轮通过 `ui_manifest_file` 种子等价注入清单（App 同样执行 `mediaProbe` 逐槽位探测并渲染，日志 `manifest_slot_set` 4 条）。移除/替换按钮文案与显隐在 3+1 截图中可见（已选槽位显示「替换 + 移除」，未选槽位只显示「选择」）。
- 「超量」边界由 4 条视频条目的清单种子注入触发（UI 槽位结构本身最多只能放 3 个视频，正常点选不会超量；该守卫用于校验入口与导入清单）。验证中发现并修复：批量装载时为每个槽位 probe 会把 `manifestOverQuota` 清零，现改为只在显式移除/新选单槽时清零，超量状态在装载后保持并禁用开始。
- 验证期间的设备侧踩坑（不影响产品行为）：卸载重装后若由 adb shell 在 `files/` 下新建 `picked/`、`manifests/` 目录（属主 shell），App 读这些目录会 `EACCES`；改由 App 自建目录后把种子文件推入其可读目录（`files/migration/`、`files/picked/<role>/`）即正常。

## 4. 真机混剪执行与任务日志

- 触发：`am start -n com.mixfleet.probe/.MainActivity --es host_action run_manifest --es manifest_file …/files/migration/m_3plus1.json` → `onNewIntent` → `loadManifestFromFile(path, true)` → `startManifestMix("host_action")`（与「开始混剪」按钮调用的同一个函数；MIUI 在本轮禁用了 adb `input keyevent/tap` 注入——`INJECT_EVENTS` SecurityException——故用该 adb 通道驱动同一条路径）。
- 日志证据（`logs/ui_manifest_host_logcat.txt`、`artifacts/android_task_host/host-log.jsonl`）：
  - `manifest_start caller=host_action payload={"materials":[hook,body,ending],"bgm":…bgm.mp3}`
  - `mix_task_created {task_id: mix_0001, source: manifest, count: 1, segments: 3, bgm: …/bgm.mp3}`
  - `task_host.finished {kind: mix, task_id: mix_0001, ok: true, status: completed, wall_ms: 1370}`
  - `status.json`：`service_running=false`，`last_result=mix:mix_0001:completed`。
- `artifacts/android_data/task-log.v1.jsonl` 的 `task.created`：
  - `config`: `count=1, aspect=9:16, resolution=480p, transition=none, transition_duration=0, title_mode=none, titles=[], bgm=true, bgm_volume=0.25, original_volume=1.0, variant_*=false, speed_factor=1.08, name_prefix=slice`
  - `source="manifest"`，`segments=[{hook,hook.mp4},{body,body.mp4},{ending,ending.mp4}]`，`bgm="bgm.mp3"`。
  - 后续事件：`task.started → step.started(mix:mix_0001:item:1) → step.succeeded(render_ms=780) → task.completed`。
- 成片：`artifacts/android_out/mix_0001/slice_001.mp4`（166,568 B），`state.json` 中 `items[0]` 段顺序与 `task-log` 一致，`duration=7.5, width=480, height=854, has_audio=true`。
- 「进度/取消/强杀恢复」：本轮未改动 `TaskHostService` 的进度轮询、`ACTION_CANCEL`、`START_STICKY`/`RESUME` 与恢复逻辑；该机 1.37s 即完成，且通知权限为 denied（`notif_permission=denied` 下仍由前台服务完成，与 Issue 12 报告一致）。相关行为由既有 Rust `tests/task_host.rs` 与 `docs/reports/android-foreground-recovery.md` 覆盖，本轮回归通过。

## 5. 跨端一致性比对（同素材 3 视频 + 1 音频）

桌面参考成片由 `tools/desktop_render_24.py` 生成：桌面端走现有目录扫描兼容路径（`hooks/bodies/endings/bgm` 各放 1 个同素材文件），经共享核心 `plan.contract` 与 `render` 渲染，输出 `.scratch/multi-platform-core/desktop24/out/slice_001.mp4`（已复制到 `artifacts/desktop_out/slice_001.mp4`）。Android 成片为 `artifacts/android_out/mix_0001/slice_001.mp4`。

### ffprobe 指纹（`artifacts/consistency_24.json`）

| 字段 | 桌面端 | Android 端 | 容差/判定 |
| --- | --- | --- | --- |
| 时长（s） | 7.5 | 7.5 | 差 0.0 ≤ 0.15 PASS |
| 流数量 | 2（video + audio） | 2（video + audio） | 一致 |
| 分辨率 | 480×854 | 480×854 | 一致 |
| 视频编码 / 像素格式 / 帧率 | h264 / yuv420p / 30fps | h264 / yuv420p / 30fps | 一致 |
| 音频 | aac 48000Hz 2ch | aac 48000Hz 2ch | 一致 |
| 文件大小（B） | 162,711 | 166,568 | 字节级不要求一致 |
| 抽帧比对（0.25T / 0.60T） | — | — | `frame_mad=[0.0, 0.0]` ≤ 10.0，`errors=[]` |

`contracts/tools/compare_cross_platform.py --desktop artifacts/desktop_out/slice_001.mp4 --android artifacts/android_out/mix_0001/slice_001.mp4 --write-report artifacts/cross_platform_compare.json` 结论：**PASS**（`duration_diff_seconds=0.0`，`frame_mad=[0.0,0.0]`，`errors=[]`）。由于素材为纯色块测试片，两端 16×16 灰度抽帧一致，MAD 为 0。

### 任务日志段顺序与配置一致性

| 项 | 桌面端（`plan.items[0]`） | Android（`task-log` `task.created.data`） | 一致 |
| --- | --- | --- | --- |
| 段顺序 | `hook(hook.mp4) → body(body.mp4) → ending(ending.mp4)` | `hook(hook.mp4) → body(body.mp4) → ending(ending.mp4)`（`state.json` `items[0].segments` 同） | ✅ |
| 配乐 | `bgm.mp3` | `bgm.mp3` | ✅ |
| 配置 | count=1 · 9:16 · 480p · none · 无标题 · bgm_volume=0.25 · original_volume=1.0 · name_prefix=slice | 逐字段相同（`bgm=true`） | ✅ |

## 6. 自动化测试

- `cargo test --offline`（`shared-core/`，日志 `logs/cargo_test_24.log`）全部通过，共 13 个测试目标：`3 / 0 / 9 / 4 / 5 / 4 / 4 / 14 / 5 / 5 / 2 / 4 / 0` 全部 ok、0 failed；其中新增 `tests/explicit_manifest.rs` 5 例（含目录扫描兼容回归与 `fitness` 4 例）。
- `cargo build --release --offline` 生成桌面 FFI DLL 供 §5 使用；`build-apk.ps1 -Abi arm64-v8a -SkipCargo` 生成真机 APK。
- 既有 adb 通道（`autorun=slice|canceltest|checks|export_pkg|import_pkg`、`host_action=run_mix`）代码路径未改动，共享核心新增的目录扫描回归测试证明 `assets_dir` 兼容模式计划与原先一致。

## 7. 证据文件索引

```
docs/reports/android-true-mix-3v1a/
├── README.md                              # 本报告
├── screenshots/                           # 01–08 真机截图（9 张）
├── dumps/                                 # 对应 uiautomator XML
├── logs/
│   ├── cargo_test_24.log                  # cargo test --offline 全量输出
│   └── ui_manifest_host_logcat.txt        # logcat（MixFleetProbeC / MixFleetTaskHost）
├── artifacts/
│   ├── android_out/mix_0001/slice_001.mp4 # Android 成片
│   ├── android_data/{state.json,task-log.v1.jsonl}
│   ├── android_task_host/{host-log.jsonl,mix_result.json,status.json}
│   ├── desktop_out/slice_001.mp4          # 桌面端参考成片
│   ├── desktop_plan_24.json               # 桌面 plan + 渲染入参
│   ├── cross_platform_compare.json        # compare_cross_platform.py 报告（PASS）
│   └── consistency_24.json                # ffprobe 指纹 + 段顺序/配置一致性摘要
└── tools/desktop_render_24.py             # 桌面参考成片生成脚本
```

## 8. 变更文件清单（本次 issue 相关）

- `shared-core/src/planner.rs`、`ports.rs`、`cli_tools.rs`、`jni_bridge.rs`
- `shared-core/tests/explicit_manifest.rs`（新增）
- `shared-core/android/java/com/mixfleet/probe/CoreBridge.java`
- `shared-core/android/java/com/mixfleet/probe/host/TaskHostService.java`
- `shared-core/android/java/com/mixfleet/probe/MainActivity.java`
- `shared-core/android/res/layout/activity_main.xml`、`res/values/strings.xml`
- `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`（重建产物，未入库则忽略）
- `docs/reports/android-true-mix-3v1a/`（本报告与全部证据）