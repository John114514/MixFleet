# 14: 桌面切换共享核心与回归验收

**What to build:** 桌面组合根改用共享核心 v1 与端口适配器（FFmpeg CLI、存储、内置发布引擎、通知、字体、打开目录等），保留现有 Web UI 与原生 WebView2 壳；旧行为固定测试与黄金基线全部通过，既有 API 与用户数据迁移不回归。更新完整验收脚本：加入零手动 sau 依赖、窗口身份（标题/图标/AUMID/类）、浏览器兼容性回退、导出/导入迁移包等断言，并确认安装包 ≤250 MiB、离线可装；回归全绿。

**Blocked by:** #06 共享核心 v1（选定技术栈）、#09 兼容性矩阵、故障注入与升级回滚、#13 双端导出/导入迁移包

**Status:** done（见 `docs/reports/desktop-shared-core-regression.md`，2026-12-23）

- [x] 桌面端运行在共享核心上，核心路径不再绕过端口直接读写平台资源
- [x] 现有行为固定测试、黄金成片与既有后端测试全部通过；Web UI/WebView2 窗口身份断言保持通过
- [x] 完整验收扩展并通过：零手动 sau、窗口身份、浏览器回退/诊断、迁移包导出导入、安装包体积与离线安装
- [x] 旧用户数据（任务/成片/设置/sau 旧配置）升级迁移不丢失且免手动配置
- [x] 桌面端无新增用户可见的 sau 配置入口；文档说明默认策略与可改开关

## 实现与验证摘要

- 组合根与 FFI：新增 `mixfleet/adapters/core_ffi.py`（`SharedCore` ctypes 桥、`resolve_core_dll`/`get_core`/`call_core`、`CoreCallError`/`CoreUnavailable`、`call_stats`）与 `mixfleet/composition.py`（`DesktopComposition` 端口适配器、`build_desktop_composition`、`upgrade_legacy_data_dir`、`_overlay_adapter_fields`）；`mixfleet/core.py` 注入 `composition`、新增 `core_info()` / `export_migration_package()` / `import_migration_package()` / `inspect_migration_package()` / `_reload_state_locked(overlay)`，`_recover_locked` 将 running→failed 的中断回执标 `outcome_unknown=True`；`mixfleet/config.py` 新增 `Settings.reload()`；`mixfleet/server.py` 的 `/api/health` 报 `core`，新增 `POST /api/migration/{export,import,inspect}`。
- 旧数据升级：v0 `state.json` / `settings.json` 启动时升级到 schema v1 并写 `state.v0.backup.json` / `settings.v0.backup.json`，保留 `sau_account`/`login`/旧 `sau_*` 键、旧任务/发布任务/账号/Cookie 绑定；6 键 settings 用户值保留；幂等。
- 打包：`build_installer.py`（新增 `--shared-core-dll`、`--work-dir`，复制 `runtime/core/mixfleet_core.dll`，默认 system-browser-shim，`--bundle-chromium` 为 opt-in）、`build_portable.py`（`--shared-core-dll`）、`sau_bundle.py`（内嵌 `._pth` 加 `..\sau`、`ensure_pip`、runtime 依赖补 `patchright==1.58.2` / `tinycss2==1.5.1` / `opencv-python-headless==4.10.0.84` / `segno==1.6.6` 并剔除 playwright、删 pip、`verify_staged_runtime`）、`installer/MixFleet.iss`（补 `publish-runtime.lock`）。
- 验收：`packaging/acceptance.ps1` 扩展体积硬上限（250 MiB）、离线资产（共享核心 DLL / sau / patchright / cv2 / tinycss2 / segno）、v0 旧数据预写与迁移断言、共享核心健康、零手动 sau、shim/bundled 浏览器分支（系统浏览器探针/诊断/坏缓存恢复）、迁移包导出/检查/干跑/全新目录导入；参数 `-SkipLegacySeed` / `-SkipBrowserFallback`。本机实跑 **114/114 PASS**（安装包 171.7 MiB，sha256 `4567c268…`；窗口身份 webview2/类 `webview`/标题/AUMID/图标/单实例/首窗截图全部通过；升级与卸载数据保留通过）。
- 回归：Python `unittest` **154 tests OK**（新增 `tests/test_desktop_shared_core.py` 16 例）；`cargo test --offline --release` 全绿；修复验收暴露的两处缺陷——`shared-core/src/package.rs::strip_root_prefix` 多字节路径切片 panic（转字节比较 + `is_char_boundary`，补回归例 `export_tolerates_multibyte_strings_that_share_an_ascii_prefix_with_output_root`）与安装包漏装 `publish-runtime.lock`。
- 文档：`docs/architecture/desktop-shared-core.md`、`docs/contracts/publish-and-accounts.md`（默认浏览器模式）、`docs/reports/desktop-shared-core-regression.md`、README（默认策略/实测体积约 172 MB 安装包、约 705 MB 安装后、`--bundle-chromium` / `--work-dir` / `--shared-core-dll`）。
- 说明：浏览器真机扫码登录与真实发布仍属人工/真机验收项（见 #07/#09/#15），本 issue 验收脚本使用安装包内真实 patchright 探针（selected=chrome 159.0.8154.112, unverified=false）而未执行扫码。