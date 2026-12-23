# 桌面端切换共享核心与回归验收（issue #14）

**结论**：桌面端（`mixfleet`）已改由 `mixfleet_core.dll`（Rust 共享核心 v1，C ABI `mf_call`，ctypes FFI）驱动，经 `DesktopComposition` 端口适配器接入 `AppCore`；保留原有 Web UI 与原生 WebView2 窗口壳。旧行为固定测试、黄金基线、既有后端测试、Rust 共享核心测试与完整安装包验收全部通过：Python `unittest` **154 例全过**、`cargo test --offline --release` **全绿**（含新增多字节路径回归例）、`packaging/acceptance.ps1` **114/114 项 PASS**（安装包 **171.7 MiB** ≤ 250 MiB，离线可装）。旧用户数据（任务/成片/设置/旧 `sau_*` 配置）首次启动自动升级并备份 v0 原件，不丢数据、免手动配置。

## 1. 实现位置

| 层 | 文件 | 内容 |
| --- | --- | --- |
| FFI 桥 | `mixfleet/adapters/core_ffi.py` | `SharedCore`（`call` / `version_text` / `info`）、`CoreCallError(code, message, hint)`、`CoreUnavailable`；`resolve_core_dll` 按 `runtime/core/mixfleet_core.dll` → 环境变量 → 仓库 `shared-core/target/{release,debug}` 定位；`get_core` / `reset_core` / `call_core` / `call_stats` |
| 组合根 | `mixfleet/composition.py` | `DesktopComposition`：渲染（共享核心 render op）、发布引擎、通知、字体、打开目录、存储等端口适配器；`build_desktop_composition(root, data_dir, settings, render_fn)`；`upgrade_legacy_data_dir(data_dir)`：v0 `state.json` / `settings.json` 升级到 schema v1，写 `state.v0.backup.json` / `settings.v0.backup.json`，保留 `sau_account` / `login` / 旧 `sau_*` 键；`_overlay_adapter_fields` 保留本地账号/登录/日志尾，且对 v0 原始字典中不存在 `outcome_unknown` 的记录丢弃升级派生值，保持既有恢复语义 |
| 应用核心 | `mixfleet/core.py` | 构造时注入 `composition`；`core_info()`、`export_migration_package(package_path=None, include_media=True)`、`import_migration_package(package_path, dry_run=False)`、`inspect_migration_package()`、`_reload_state_locked(overlay=None)`；`_recover_locked` 将 running→failed 的中断回执标为 `outcome_unknown=True`；注释渲染统一走 `self.composition.renderer.render(...)` |
| 设置 | `mixfleet/config.py` | `Settings.reload()`（导入迁移包后重载） |
| HTTP | `mixfleet/server.py` | `GET /api/health` 增加 `core`（`name/version/...`）；新增 `POST /api/migration/export`、`/api/migration/import`、`/api/migration/inspect` |
| 契约修复 | `shared-core/src/package.rs` | `strip_root_prefix` 改为先检查 `is_char_boundary` 再按字节比较前缀——修复导出迁移包时路径含多字节字符（如「成片」）且与输出根共享 ASCII 前缀时的切片 panic（`end byte index 53 is not a char boundary`） |
| 测试 | `tests/test_desktop_shared_core.py`（新增 16 例） | FFI 桥、`DesktopComposition` 端口类型、`AppCore.core_info`/调用计数、v0 旧数据升级（备份/字段保留/settings 6 键/旧 sau 键/幂等）、仅 settings 旧键升级、迁移包 export / inspect / dry-run / 真实导入（本地 `sau_account` 保留、二次启动可见）、缺失与损坏包报错、HTTP `/api/health` 与 `/api/migration/*` |

## 2. 旧数据启动迁移（v0 → v1）

- `state.json` 无 `schema_version`（v0）→ 启动时写 `state.v0.backup.json`（原件，含 `sau_account` 等旧字段），升级后的 `state.json` 为 `schema_version: 1`，旧任务（`mix_legacy`）、发布任务（`pub_legacy`）、账号（`acc_legacy` 别名 + 旧主号）、`login` 映射与 Cookie 绑定（`legacy-cookie-1`）全部保留。
- `settings.json` 含 `sau_command=python -m legacy_sau`、`sau_dir`、`sau_cookies_dir` → 写 `settings.v0.backup.json`（保留旧 `sau_*`），`settings.json` 规整为 6 键文档（`ffmpeg_path/ffprobe_path/font_path/login_timeout_seconds/min_interval_minutes/max_per_account_per_day`），用户值（`min_interval_minutes=3`、`max_per_account_per_day=6`）保留。
- 升级幂等：再次启动不重复备份、不丢字段。

## 3. 迁移包（桌面 API / 安装后内嵌运行时）

- `POST /api/migration/export`（`include_media=true`）→ `package.json` 含 `package_path/package_id/source=desktop/schema_version=1/excluded=[cookies, login_state, browser_profiles, qr_codes, credentials]`；zip 布局 `manifest.json` + `data/state.json` + `data/settings.json` + `output/<task>/acc_00N.mp4`；凭据扫描：无 cookies/login_state 条目、`state.json` 不含 `login` / `legacy-cookie-1`。
- `POST /api/migration/inspect` → `valid=true`，条目 4 个。
- `POST /api/migration/import`（`dry_run=true`）→ 同目录导入 `kept_local` + 冲突记录，`state_changed=false`。
- 安装目录内嵌 `runtime\python\python.exe` 以 `AppCore` 直接把包导入到全新数据目录：`mix_tasks = [mix_922279e599, mix_legacy]`、`publish_tasks` 含 `pub_legacy`、`conflicts=0`、`core=mixfleet-core`、`schema_version=1`。

## 4. 打包与验收

- `packaging/build_installer.py` / `build_portable.py`：新增 `--shared-core-dll`（默认 `shared-core/target/release/mixfleet_core.dll`，env `MIXFLEET_CORE_DLL`）复制到 `runtime/core/`；`verify_stage` 断言 `/api/health` 的 `core.name == "mixfleet-core"`。
- `packaging/build_installer.py` 新增 `--work-dir`（默认 `build/installer`）：stage / 启动器 / 冒烟中间产物可放到其他磁盘（本次系统盘紧张时用 `D:\MixFleetBuild\work`），`--out-dir` 指定产物目录。
- `packaging/sau_bundle.py`：内嵌 Python 的 `._pth` 追加 `Lib\site-packages` 与 `..\sau`；`ensure_pip` 在无 pip 时用 `get-pip.py`；`runtime_requirements` 读取 vendor requirements（UTF-16 LE）剔除 `playwright` 并追加 `patchright==1.58.2` 与上游漏列的 `tinycss2==1.5.1`、`opencv-python-headless==4.10.0.84`、`segno==1.6.6`；`_pip_install` 加 `--no-compile`、写 `runtime/sau/requirements.runtime.txt`、安装后删除 site-packages 里的 pip；`verify_staged_runtime` 校验 `import patchright, cv2, tinycss2, segno` 且 `sau_cli.py --help` 输出含 `douyin`。
- 默认浏览器模式改为 **system-browser-shim**（`runtime\chromium\chromium-1208\chrome-win64\chrome.exe` 为 1,990,656 B 的 `pwshim`，存在 `.mixfleet-shim`），`--bundle-chromium` 为 opt-in（体积会超过 250 MiB，需 `--allow-oversize`）。
- `packaging/installer/MixFleet.iss`：补上 `publish-runtime.lock` 到安装根目录（首次验收发现遗漏导致 `install.file:publish-runtime.lock` 与 `tools.sau_lock_ok` 失败）。
- `packaging/acceptance.ps1` 扩展：`preflight.installer_le_250mib`、离线资产（`runtime\core\mixfleet_core.dll`、`runtime\sau\{sau_cli.py,conf.py,.mixfleet-vendor.json}`、`site-packages\{patchright,cv2,tinycss2,segno}`）、1b 段 v0 旧数据预写与迁移断言（`migrate.*`）、共享核心健康断言（`api.shared_core_runtime`）、零手动 sau（`tools.sau_*`）、浏览器槽位模式自动判定 + 系统浏览器探针/缓存/损坏恢复（shim）或回退垫片（bundled）、3b 段迁移包导出/检查/干跑/全新目录导入；新参数 `-SkipLegacySeed`、`-SkipBrowserFallback`。
- README 更新默认策略与实测体积：安装包约 172 MB（171.7 MiB），安装后约 705 MB（7,466 个文件，739,322,065 B），stage 约 699 MB；默认不内置浏览器，`--bundle-chromium` 为离线自包含选项。
- `docs/architecture/desktop-shared-core.md`（新建）：组合根、FFI、op 映射、旧数据升级、HTTP 接口、默认策略与开关、构建/验收说明；`docs/contracts/publish-and-accounts.md` 浏览器默认模式条目同步。

## 5. 验收实测（2026-12-23，本机 Windows）

- 安装包：`dist/MixFleet-1.0.0-win64-setup.exe`，`180,082,175 B = 171.7 MiB`，sha256 `4567c268755eb1a9da1eade2af952fa0bc0e510a887826b581b94c25150f9158`；stage 校验 `core=mixfleet-core 1.0.0`、`runtime_lock=ok`、`browser_layout=system-browser-shim`、health 2.03 s。
- 验收命令：`pwsh -NoProfile -File packaging\acceptance.ps1 -Installer dist\MixFleet-1.0.0-win64-setup.exe -DataDir %TEMP%\mf-accept-14 -ResultJson build\acceptance-report.json`（`-DataDir` 指向临时目录，不触碰真实 `%LOCALAPPDATA%\MixFleet`）。
- 结果：**ACCEPTANCE PASSED (114/114 checks)**，exit 0。关键项：
  - 静默每用户安装 100.9 s，7,466 文件 / 739,322,065 B；离线资产齐全；`publish-runtime.lock` 就位。
  - 旧 v0 数据升级：`state.v0.backup.json` / `settings.v0.backup.json` 写入且保留旧字段；`state.json` 保留 `legacy-cookie-1`、`acc_legacy`；`mix_legacy` / `pub_legacy` / `acc_legacy` 可经 API 读到；`settings.json` 6 键且值保留；`/api/health` 报 `mixfleet-core 1.0.0 @ …\runtime\core\mixfleet_core.dll`。
  - 零手动 sau：`sau_source=bundled`、`runtime_lock=ok`、settings 无 `sau_*` 键。
  - 浏览器：shim 槽位 1,990,656 B；`selected=chrome`（159.0.8154.112）`unverified=false`；`browser-resolution.json` / `.log` 生成且 handshake / browser_version / fingerprints 均 ok；写坏缓存后复检自动恢复。
  - 窗口身份：`webview2` 壳、类 `webview`、标题 `MixFleet — 批量混剪 × 多平台多账号发布`、AUMID `MixFleet.Desktop.1`、图标嵌入、无 Chrome for Testing 子窗口、WebView2 6 进程 + profile、单实例二次启动激活、首窗截图 `build/first_window.png`（sha256 `9a1ac2e4…`）。
  - 样例混剪 2 条（`mix_922279e599`，2.99 s，输出 `acc_001.mp4` / `acc_002.mp4`）；迁移包导出 87,635 B、inspect valid、dry-run、全新目录真实导入（`mix_legacy` + 新 taskId、`pub_legacy`、`schema_version=1`、`core=mixfleet-core`）。
  - 关闭 4.4 s 无残留进程；静默覆盖升级 136.0 s 后 `state.json` sha256 不变、成片保留、卸载入口/版本保留、重启 1.35 s 健康、旧任务可读；静默卸载 42.6 s，安装目录/快捷方式/注册表项移除、用户数据默认保留、无残留进程。
- 证据文件：`build/acceptance-report.json`、`build/acceptance.log`、`build/first_window.png`（`build/` 为本地构建产物目录）。
- 回归测试：`python -X utf8 -m unittest discover -s tests -p "test_*.py"` → **154 tests OK**（含 `tests/test_desktop_shared_core.py` 16 例）；`cargo test --offline --release`（`shared-core/`）全部 suite `0 failed`，`migration_package` 新增 `export_tolerates_multibyte_strings_that_share_an_ascii_prefix_with_output_root` 回归例并通过。

## 6. 过程中修复的两处验收缺陷

1. **迁移包导出 400 / Rust panic**：`shared-core/src/package.rs::strip_root_prefix` 用 `p[..r.len()]` 按字节长度切片，路径中的多字节字符（「成片」）跨过输出根长度时 panic（线程日志 `panicked at src\package.rs:205:10`）。改为 `is_char_boundary` 检查 + 字节级忽略大小写比较，并补回归测试；重编 `mixfleet_core.dll` 后导出/导入通过。
2. **安装包缺 `publish-runtime.lock`**：`sau_bundle.py` 已把锁文件放到 stage 根，但 `MixFleet.iss` 的 `[Files]` 未收录，安装后 `tools.sau_lock_ok` 失败。补充 `Source: "{#StageDir}\publish-runtime.lock"; DestDir: "{app}"`。