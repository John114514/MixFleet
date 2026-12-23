# 桌面端组合根：共享核心 v1 + 端口适配器（Issue 14）

> 对应验收项：桌面端运行在共享核心上；核心路径不绕过端口直接读写平台资源；旧用户数据启动迁移不丢失；桌面端无新增用户可见的 sau 配置入口。
> 机器校验：`tests/test_desktop_shared_core.py`、`tests/test_ports_and_fakes.py`、`tests/test_architecture_fitness.py`、`tests/test_contract_cases.py`、`tests/test_golden_baseline.py`、`packaging/acceptance.ps1`。

## 1. 组合根

`AppCore` 不再自己拼装平台能力，而是在 `__init__` 里先完成旧数据升级，再通过 `mixfleet/composition.py` 的 `build_desktop_composition()` 拿到一个 `DesktopComposition`：

```
AppCore(data_dir)
  ├─ upgrade_legacy_data_dir(data_dir)      # 见 §4：一次性 v0→v1 升级（幂等）
  ├─ Settings(data_dir/settings.json)       # settings.coerce / settings.update / settings.contract（共享核心）
  └─ DesktopComposition
       ├─ core            = mixfleet.adapters.core_ffi.SharedCore   # mixfleet_core.dll（ctypes FFI，JSON in/out）
       ├─ clock           = DesktopClock               (ClockPort)
       ├─ storage         = DesktopJsonStorage         (StoragePort)    → state.json 原子写 + task-log JSONL
       ├─ settings_store  = DesktopSettingsStore       (SettingsStorePort)
       ├─ folder_opener   = DesktopFolderOpener        (FolderOpenerPort)
       ├─ notifier        = DesktopNotifier            (NotifierPort)
       ├─ font_locator    = DesktopFontLocator         (FontLocatorPort)
       ├─ renderer        = DesktopFfmpegRenderer      (RenderPort)     → FFmpeg 子进程（render.build 出的参数）
       └─ publish_engine() = DesktopSauPublishEngine   (PublishEnginePort) → 随包内置的 sau（runtime/sau）
```

Web UI（`mixfleet/web/`）与原生 WebView2 壳（`packaging/launcher`）不在组合根内改动，窗口标题 / 图标 / AUMID / 窗口类等身份断言保持原样。

## 2. FFI 桥（`mixfleet/adapters/core_ffi.py`）

C ABI（`shared-core/src/lib.rs`）：

| 符号 | 说明 |
| --- | --- |
| `mf_call(op, payload_json) -> char*` | 统一信封：成功 `{"ok":true,"result":...}`，失败 `{"ok":false,"error":{"code","message","hint"}}` |
| `mf_version() -> char*` | 版本文本 |
| `mf_free_string(ptr)` | 释放返回字符串 |

- DLL 解析顺序（`core_dll_candidates`）：环境变量 `MIXFLEET_CORE_DLL` → `<app root>/runtime/core/mixfleet_core.dll`（安装/绿色包布局）→ `<app root>/mixfleet_core.dll` → `shared-core/target/{release,debug}/mixfleet_core.dll`（仓库开发布局）。
- 进程内按路径缓存一个 `SharedCore`（`get_core()`，线程安全，统计每个 op 调用次数 `call_stats`），`reset_core()` 供测试。
- 错误 `CoreCallError(code, message, hint)` 由调用方翻译回既有领域错误：`MixValidationError` / `PublishValidationError` / `RenderError` / `ApiError`，旧 HTTP/API 线格式不变。

### 走共享核心的路径

| 领域 | Python 入口 | 核心 op |
| --- | --- | --- |
| 混剪计划 | `pipeline/planner.py`、`seams/mix.py` | `plan.contract` / `plan.normalize` / `plan.build` / `plan.summary` |
| 渲染规格 | `pipeline/builder.py`、`seams/mix.py` | `render.spec` / `render.build`（参数、滤镜图、标题文件） |
| 发布平台与校验 | `publish/platforms.py`、`seams/publish.py` | `publish.platforms` / `platform` / `validate_fields` / `validate_schedule` / `validate_alias` / `parse_tags` |
| 失败提示与回执视图 | `publishing.py`、`seams/publish.py` | `publish.failure_hint` / `publish.receipt_view` |
| 发布频率保护预检（#22 核心单一来源；#23 桌面已接入 `POST /api/publish/preflight` + 提醒 / 决策接口 `POST /api/publish/tasks/{id}/decision` + 预约调度） | `PublishingMixin._rate_limit_preflight_locked`、`preflight_publish_targets`、`decide_publish_rate_limit`、`list_publish_bookings`、`_tick_publish_bookings` | `publish.rate_limit_preflight` |
| 状态机 / 恢复规则 | `contracts/states.py`、`seams/tasks.py`、`AppCore._recover_locked` | `states.can_transition` / `is_terminal` / `recovery_rule` / `outcome_unknown` / `step_policy` |
| 设置 | `config.Settings` | `settings.defaults` / `coerce` / `update` / `contract` / `load_text` |
| 旧数据升级 | `composition.upgrade_legacy_data_dir` | `migration.upgrade_state_document` / `upgrade_settings_document` |
| 迁移包 | `AppCore.export/import/inspect_migration_package`、HTTP `/api/migration/*` | `migration.export` / `import` / `inspect` |

平台资源（FFmpeg/FFprobe 子进程、`sau` CLI、文件系统读写、打开目录、系统字体候选、系统浏览器查找）仍只在白名单适配器里出现（`contracts/desktop-specific-allowlist.v1.json`，新增项 `mixfleet/adapters/core_ffi.py`：唯一允许 `ctypes` 的模块；`mixfleet/composition.py` 属于共享核心，零平台标记）。

## 3. 启动时的旧数据升级（`upgrade_legacy_data_dir`）

在 `AppCore.__init__` 里、任何读写状态/设置之前执行，幂等：

| 旧文件 | 判定 | 动作 | 备份 |
| --- | --- | --- | --- |
| `state.json` | 顶层无 `schema_version: 1` | `migration.upgrade_state_document` 得到 v1 文档，再用 `_overlay_adapter_fields` 把桌面私有字段按 `id`/`index` 对齐叠回（`login` 映射、账号 `sau_account`、回执 `sau_account`/`log_tail`、`checking` 等），写回 `schema_version: 1` | `state.v0.backup.json`（仅首次；原样未改） |
| `settings.json` | 含 `sau_command`/`sau_dir`/`sau_cookies_dir` 或非 6 键 | `migration.upgrade_settings_document` 得到 6 键 SettingsV1 文档覆盖写入；`legacy` 三项写进备份 | `settings.v0.backup.json`（仅首次；原样未改） |

- 新目录或已升级目录：不产生备份、不改写文件（`migration_report["upgraded"] == False`）。
- `Settings` 读 `settings.json` 后若不含 `legacy`，会从同目录 `settings.v0.backup.json` 只读恢复 `Settings.legacy`，旧 `sau_command` / `sau_cookies_dir` 仍参与“旧 cookie 目录搜索”（`publish/sau.py::resolve_sau`），用户无需重新配置即可沿用原有登录态。
- 升级过程中的异常只记入 `migration_report["warnings"]` 并保持原文件不动，不阻塞启动。
- 迁移包导入（`AppCore.import_migration_package`）：核心 `migration.import` 合并状态后，`_reload_state_locked(overlay=...)` 重新载入并把本机记录的桌面私有字段（`sau_account`、`login`、`log_tail`）叠回，同时 `Settings.reload()` 刷新设置；任务运行中拒绝导入。

HTTP 接口（只绑定 127.0.0.1，沿用既有本机校验）：

| 方法 | 路径 | 请求体 | 返回 |
| --- | --- | --- | --- |
| GET | `/api/health` | — | `{ok, version, core:{name, version, contract_version, boundary, text, path}}`（`core.name == "mixfleet-core"` 表示运行在共享核心上） |
| POST | `/api/migration/export` | `{package_path?, include_media?}` | `{package: <migration.export 结果>}`，默认写到 `<data>/exports/MixFleet-migration-<时间戳>.zip` |
| POST | `/api/migration/inspect` | `{package_path}` | `{inspect: {valid, package_id, entries, excluded, ...}}` |
| POST | `/api/migration/import` | `{package_path, dry_run?}` | `{import: {summary, conflicts, state_changed, ...}}` |

迁移包永远不含 `cookies` / `login_state` / `browser_profiles` / `qr_codes` / `credentials`（`excluded` 字段声明，排除落盘由核心 `migration` 保证）。

## 4. 发布策略默认值、可改开关与“无用户可见 sau 配置入口”

**默认策略（Issue 07/08/14）**

1. 发布引擎：随包内置 vendored `social-auto-upload`（`runtime/sau/`，固定 commit `ea11309`），依赖由构建脚本安装进内嵌 Python：上游 `requirements.txt` + 锁文件钉住的 `patchright==1.58.2` + 上游漏列但 `sau_cli` 导入期必需的 `tinycss2` / `opencv-python-headless` / `segno`（`packaging/sau_bundle.py::runtime_requirements`）。上游 `requirements.txt` 里的 `playwright==1.52.0` 被排除在 `requirements.runtime.txt` 之外（以锁定的分叉 `patchright` 为准；pip 仍会按 `patchright` 的依赖元数据拉取其 `playwright` 包，属正常解析结果）。构建末尾用内嵌 Python 跑 `sau_cli.py --help` 与依赖导入校验（`patchright` / `cv2` / `tinycss2` / `segno`）。锁文件 `publish-runtime.lock` 仍记录浏览器基线 chromium rev `1208` / `145.0.7632.6`；启动预检 `overview.tools.sau.lock.ok` 必须为真。
2. 发布浏览器：解析顺序 `bundled-rev1208 → 系统 Chrome → 系统 Edge`，由 `<data>` 下的 `browser-resolution.json` 缓存与 `browser-resolution.log` 诊断记录；探针通过内嵌 Python 的 patchright 真实启动候选。**默认安装包是系统浏览器垫片（shim）构建**：`runtime/chromium/chromium-1208/chrome-win64/chrome.exe` 是 `pwshim`（约 2 MB），把 patchright `channel="chromium"` 的启动转发给系统 Chrome（优先）或 Edge；完整 vendored 发布运行时（patchright + opencv + 依赖约 350 MiB 解包）已占满 250 MiB 预算，内置真实 Chromium 会使安装包超限。需要不依赖系统浏览器的离线机器时用 `--bundle-chromium --allow-oversize` 构建（约 330 MiB）；在 `--bundle-chromium` 构建里若内置浏览器目录消失/探针失败，解析器会把 `runtime/pwshim/pwshim.exe` 物化到 `chromium-1208` 槽位并回退系统浏览器。
3. 界面与 settings.json：桌面端**没有** sau 配置入口；`settings.json` 只保留 6 键（`ffmpeg_path`、`ffprobe_path`、`font_path`、`login_timeout_seconds`、`min_interval_minutes`、`max_per_account_per_day`）。旧 `sau_command` / `sau_dir` / `sau_cookies_dir` 启动时自动迁移进 `settings.v0.backup.json` 并从 `settings.json` 清除，仅以只读兜底方式参与旧引擎命令与旧 Cookie 目录搜索。

**构建期开关（打包脚本）**

| 开关 | 作用 |
| --- | --- |
| `--shared-core-dll <path>` / `MIXFLEET_CORE_DLL` | 指定打进 `runtime/core/mixfleet_core.dll` 的共享核心库（默认 `shared-core/target/release/mixfleet_core.dll`，需先 `cargo build --offline --release`） |
| `--system-browser-only` / `MIXFLEET_SYSTEM_BROWSER_ONLY=1` | 强制不内置 Chromium 的垫片包（Issue 14 起的默认）：`chromium-1208` 槽位放 `pwshim`，登录直接转发系统 Chrome/Edge |
| `--bundle-chromium` / `MIXFLEET_BUNDLE_CHROMIUM=1` | 可选：把真实 Chromium rev1208 打进安装包（离线自包含，约 330 MiB，需配合 `--allow-oversize`） |
| `--allow-oversize` | 解除 250 MiB 安装包体积守卫（默认超限即构建失败） |
| `--sau-wheelhouse <dir>` | 离线安装运行依赖（默认构建机联网 pip；内嵌 Python 无 pip 时由 `get-pip.py` 引导，装完把 pip 移出运行包） |
| `--chromium-dir <dir>` | `--bundle-chromium` 时可指定 Chromium 源目录（默认探测 `D:/MixFleetDev/chromium/chrome-win64` / `runtime/chromium-src`） |

**运行时环境变量（面向用户/运维）**

| 变量 | 作用 |
| --- | --- |
| `MIXFLEET_CORE_DLL` | 覆盖共享核心库路径（诊断/灰度） |
| `MIXFLEET_SYSTEM_BROWSER` | 指定回退时使用的系统浏览器可执行文件（`chrome.exe` / `msedge.exe` 完整路径） |
| `MIXFLEET_DATA_DIR` | 覆盖数据目录（验收/多配置） |

**仅开发与测试注入**：`MIXFLEET_SAU`、`MIXFLEET_SAU_COOKIES_DIR`（`tests/fake_sau.py` 记录型假引擎）、`MIXFLEET_FFMPEG` / `MIXFLEET_FFPROBE` / `MIXFLEET_FONT`、`MIXFLEET_TEST_FFMPEG` / `MIXFLEET_TEST_FFPROBE`。这些变量在界面中不暴露，也不写入 `settings.json`。

## 5. 打包与验收

- `packaging/build_installer.py` / `build_portable.py` 增加 `--shared-core-dll`，把 DLL 落到 `runtime/core/mixfleet_core.dll`；`verify_stage` / `verify_binary` 断言 `/api/health` 的 `core.name == "mixfleet-core"`、`tools.sau.ok` 与 `lock.ok`。`build_installer.py` 另支持 `--work-dir <目录>`（默认 `build/installer`，可把 stage 与中间产物放到空间充足的其他磁盘）和 `--out-dir`。`packaging/installer/MixFleet.iss` 的 `[Files]` 必须包含 `publish-runtime.lock` 到安装根目录，否则 `tools.sau_lock_ok` 失败。
- `packaging/sau_bundle.py` 新增 `prepare_embedded_python()`：打开内嵌 Python 的 `import site` + `Lib\site-packages`，缺 pip 时用 `get-pip.py` 引导后再安装 `requirements.txt`，使安装包装好即离线可用。
- `packaging/acceptance.ps1` 扩展断言：安装包 ≤250 MiB、离线自包含资产（DLL / sau / site-packages / pwshim）、共享核心 health、零手动 sau（bundled 来源 + lock ok + 设置无 `sau_*`）、旧 v0 数据种子启动升级（备份 + 任务/账号/cookie 绑定/旧设置保留）、浏览器预检与“移走内置 Chromium → 系统浏览器回退 → 恢复”诊断、迁移包导出/校验/干跑/在新数据目录真实导入。实测结果见 [`docs/reports/desktop-shared-core-regression.md`](../reports/desktop-shared-core-regression.md)。