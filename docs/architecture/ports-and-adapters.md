# 端口、适配器与桌面专用逻辑隔离（v1）

> 对应验收项：桌面专用逻辑被明确列出并隔离在适配器之后；同一组契约用例可供 Android 侧直接使用。
> 机器校验：`contracts/desktop-specific-allowlist.v1.json`、`tests/test_architecture_fitness.py`、`tests/test_ports_and_fakes.py`。

## 1. 分层

```
+----------------------------- 共享核心（平台无关，Android 复用） -----------------------------+
|  mixfleet/contracts/*        状态机 / 迁移包清单与排除策略 / 轻量 JSON Schema 校验           |
|  contracts/schema/*.json     v1 JSON Schema（settings / mix-plan / render-spec / state /     |
|                              task-log-event / publish-receipt / migration-manifest / golden）  |
|  contracts/cases/*.json      平台无关契约用例（桌面与 Android 共用同一组输入/期望）            |
|  contracts/golden/*.json     黄金基线（计划、渲染规格、成片 ffprobe 参数与灰度帧采样）          |
|  mixfleet/ports.py           Protocol 端口定义（时钟、文件夹打开、探测、渲染、字体、发布引擎、  |
|                              存储、设置、通知）                                              |
|  mixfleet/adapters/fake.py   确定性内存假适配器（契约测试用，无任何平台 API）                  |
|  mixfleet/seams/*            桌面 legacy 门面（strangler fig 旧侧接缝，只依赖端口/契约）        |
+---------------------------------------------------------------------------------------------+
            | 端口实现（桌面）                                  | 端口实现（Android，后续 issue）
            v                                                   v
+--------------------------------------+              +--------------------------------------+
|  mixfleet/adapters/desktop.py        |              |  Android 适配器（JNI FFmpeg、SAF、  |
|  mixfleet/config.py（遗留工具/字体解析）|              |  MediaStore、系统通知、原生发布引擎）  |
|  mixfleet/pipeline/{runner,probe}.py |              |  实现 mixfleet/ports.py 中同名协议    |
|  mixfleet/publish/sau.py             |              +--------------------------------------+
|  mixfleet/server.py / __main__.py / app.py（桌面启动与本地 UI 壳）                            |
+--------------------------------------+
```

`mixfleet/core.py`、`mixfleet/publishing.py`、`mixfleet/accounts.py`、`mixfleet/pipeline/{planner,builder}.py`、`mixfleet/publish/platforms.py`、`mixfleet/util.py` 属于共享核心：不出现进程/OS/Windows 分支；打开输出目录已改为注入 `FolderOpenerPort`（默认 `DesktopFolderOpener`）。

## 2. 端口（`mixfleet/ports.py`）

| 端口 | 职责 | 桌面适配器 | 确定性假适配器 |
| --- | --- | --- | --- |
| `ClockPort` | `now()` / `monotonic()` | `DesktopClock` | `FakeClock`（可 `advance`） |
| `FolderOpenerPort` | 在系统文件管理器中打开输出目录 | `DesktopFolderOpener` | `FakeFolderOpener`（记录 `opened`，可注入异常） |
| `MediaProbePort` | 读取素材时长/分辨率/音视频流 | `DesktopFfprobeProbe`（FFprobe 子进程） | `FakeProbe`（按路径返回预设） |
| `RenderPort` | 渲染单条成片 | `DesktopFfmpegRenderer`（FFmpeg 子进程） | `FakeRenderer`（可写占位成片/抛错） |
| `FontLocatorPort` | 解析中文字体路径 | `DesktopFontLocator`（设置 → 环境变量 → 平台字体候选） | `FakeFontLocator` |
| `PublishEnginePort` | `available()` / `login()` / `check()` / `publish()` | `DesktopSauPublishEngine`（`sau` CLI） | `FakePublishEngine`（可脚本化每个动作结果与可用性） |
| `StoragePort` | 读写 `state.json`、追加/读取任务日志 | `DesktopJsonStorage`（原子写 + JSONL `fsync`） | `MemoryStorage` |
| `SettingsStorePort` | 读写共享设置 | `DesktopSettingsStore` | `MemorySettingsStore` |
| `NotifierPort` | 任务状态通知 | `DesktopNotifier`（内存记录，由本地 UI 呈现） | `RecordingNotifier` |

`PublishEnginePort` 返回载荷约定：`{status, returncode, output, qr_path, timed_out, cancelled}`，`check` 额外带 `last_line`。`status` 取值：login → `succeeded|failed|cancelled`；check → `valid|expired|error|cancelled`；publish → `success|timeout|failed|cancelled`。

## 3. Legacy seam（`mixfleet/seams/`）

strangler fig 迁移期间，现有桌面实现作为行为基准通过门面暴露，测试只对门面断言，后续共享核心 v1 接管时替换门面内部实现即可。

| seam | 包装的旧实现 | 用途 |
| --- | --- | --- |
| `LegacyMixSeam` | `pipeline/planner.py`、`builder.py`、`probe.py`、`runner.py` | `normalize_config` / `build_plan` / `contract_plan`（`mix-plan.v1` 视图）/ `render_spec`（令牌化 `render-spec.v1`）/ `probe` / `render` |
| `LegacyPublishSeam` | `publish/platforms.py`、`publishing.publish_failure_hint` | 字段/定时/别名校验、标签解析、平台表、失败提示分类、`receipt_view`（`publish-receipt.v1` 视图，含 `outcome_unknown` 推导） |
| `LegacyPublishFlowSeam` | `AppCore`（账号/登录/发布队列） | 端到端流程：加账号 → 扫码登录 →（fake sau）发布 → 回执视图 → 重试 |
| `LegacySauSeam` | `publish/platforms.py` + `publish/sau.py` | `sau` 参数映射、cookie 文件名、二维码 PNG 匹配 |
| `LegacySettingsSeam` | `config.Settings` | 读写 `settings.json` 并投影到共享 6 键 `settings.v1` |
| `LegacyRecoverySeam` | `AppCore._recover_locked` + `project_state_v1` | 启动恢复语义与 legacy → `state.v1` 投影 |

`project_state_v1()` 同时被迁移包排除用例（`contracts/cases/migration_exclusion.cases.json`）驱动：剔除 `login` 映射、cookie 字段、`log_tail`、`sau_account`，账号仅剩白名单字段，回执补 `outcome_unknown`。

## 4. 桌面专用逻辑清单（白名单）

扫描规则（`tests/test_architecture_fitness.py`）：对 `mixfleet/**/*.py` 与 `app.py` 做 AST 扫描，禁止出现以下标记——导入 `subprocess` / `sys` / `ctypes` / `winreg`，属性 `os.name` / `os.startfile` / `sys.platform`，以及字符串字面量中的平台专用片段（`C:/Windows`、`msyh`、`PingFang`、`CREATE_NO_WINDOW`、`PLAYWRIGHT_BROWSERS_PATH`、`chrome.exe`、`chrome-win`、`sau.exe`、`sau.cmd`、`sau.bat`、`xdg-open`、`ffmpeg.exe`、`ffprobe.exe`、`.cmd`、`.bat`）。命中只允许出现在白名单模块中，且白名单条目不得失效。

| 桌面专用逻辑 | 具体位置 | 端口 / 隔离方式 |
| --- | --- | --- |
| Windows / Linux / macOS 字体候选路径（`C:/Windows/Fonts/msyhbd.ttc` 等） | `mixfleet/adapters/desktop.py` → `FONT_CANDIDATES`、`DesktopFontLocator` | `FontLocatorPort`；`config.resolve_font` 通过 `DesktopFontLocator.candidates()` 读取 |
| FFmpeg/FFprobe 可执行文件名（Windows 下 `.exe`） | `adapters/desktop.py` → `media_tool_filename()` | `config.resolve_ffmpeg/resolve_ffprobe` 委托适配器 |
| FFmpeg / FFprobe 子进程（含进度解析、原始帧提取） | `mixfleet/pipeline/runner.py`、`probe.py`（legacy 实现），由 `DesktopFfmpegRenderer` / `DesktopFfprobeProbe` 暴露 | `RenderPort` / `MediaProbePort`；共享核心只通过端口调用 |
| Windows 隐藏子进程控制台（`CREATE_NO_WINDOW`） | `adapters/desktop.py` → `hidden_process_kwargs()`；`util.hidden_process_kwargs()` 仅惰性转调 | 端口实现内部细节 |
| 打开资源管理器 / Finder / xdg-open（`os.startfile` / `open` / `xdg-open`） | `adapters/desktop.py` → `open_folder_on_desktop()`、`DesktopFolderOpener` | `FolderOpenerPort`；`AppCore(folder_opener=...)` 可注入 |
| `sau` CLI 调用（`.exe/.cmd/.bat` 候选、`cmd /c` 包装、cookie 目录、`PLAYWRIGHT_BROWSERS_PATH`/内嵌 Chromium 布局） | `mixfleet/publish/sau.py`（legacy 运行时），由 `DesktopSauPublishEngine` 映射为发布引擎 | `PublishEnginePort`；Android 使用原生适配器实现同一协议，不调用 `sau` |
| 本地 HTTP 服务与默认浏览器打开、Windows 盘符根目录 | `mixfleet/server.py` | 桌面壳，共享核心不依赖 |
| 桌面进程入口与参数 | `mixfleet/__main__.py` | 桌面壳 |
| 便携包启动器（定位内嵌 Chromium `chrome.exe`、`creationflags`、桌面数据目录） | `app.py` | 桌面壳 |
| 设置文件 / 状态文件 / 任务日志的本地文件系统位置 | `adapters/desktop.py` → `DesktopJsonStorage`、`DesktopSettingsStore` | `StoragePort` / `SettingsStorePort`；Android 端替换为应用私有目录 + SAF/数据库实现 |
| 测试辅助（FFmpeg 二进制定位与合成素材、fake `sau` CLI） | `tests/helpers.py`、`tests/fake_sau.py` | 仅测试支持，列入 `test_support` |

白名单文件：`contracts/desktop-specific-allowlist.v1.json`（`allowed[]` 为桌面专用模块；`shared_core[]` 为禁止出现标记的核心模块；`platform_free_dirs[]` 为需通过字面量扫描的契约/基线目录）。

## 5. Android 复用方式

- 直接读取 `contracts/cases/*.json` 与 `contracts/golden/*.json`，用 Kotlin/JVM 测试按 `contract` 字段分派执行；输入/期望均为 JSON，无平台路径（路径一律为 `<FFMPEG>/<ASSETS>/<OUT>/<FONT>/<MEDIA>` 令牌或逻辑素材名）。
- 状态机、恢复语义、迁移包白名单/原因码以 `contracts/cases/task_state.cases.json`、`migration_exclusion.cases.json` 为准；不要求复用 Python 代码。
- 渲染侧按 `contracts/golden/render_spec.golden.json` 生成等价 FFmpeg（或 MediaCodec/FFmpeg JNI）参数，成片用 `contracts/golden/artifact_baseline.golden.json` 的容差（时长 ±0.15s、16×16 灰度帧 MAD ≤ 10、离群像素比例 ≤ 0.12）比对。
- 发布侧实现 `PublishEnginePort` 语义（字段校验、定时窗口、限频、回执状态机、`outcome_unknown`），而不必复刻 `sau` 的 argv 细节（`sau.cases.json` 仅锁定桌面适配层）。

## 6. 验证命令

```bash
python contracts/tools/render_capability_matrix.py --check
python contracts/tools/generate_golden.py --check
python -m unittest discover -s tests -p "test_*.py" -v
```

（FFmpeg/FFprobe 可通过环境变量 `MIXFLEET_TEST_FFMPEG` / `MIXFLEET_TEST_FFPROBE`、仓库 `runtime/ffmpeg/bin`、`build/installer/stage/runtime/ffmpeg/bin` 或 PATH 提供；标题渲染用例需要中文字体，可用 `MIXFLEET_FONT` 指定。）
