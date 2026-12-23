# 阶段一出口：双端 walking skeleton 验收报告（issue #15）

日期：2026-12-23（UTC+8）
验收对象：最终构建（并行会话 #22 / #24 结束后的产物）
证据目录：`docs/reports/phase1-walking-skeleton/`

## 1. 结论

| issue #15 验收项 | 结论 | 说明 |
| --- | --- | --- |
| 干净 Win10 22H2 / Win11 x64 虚拟机零手动依赖完成抖音扫码登录 + 发布 1 条 | **受限（PASS，替代环境）** | 本机无 VM 镜像/ISO、C 盘剩余约 25 GB 不足（VM 需约 50 GB），按用户拍板改为**本机干净数据目录 + 真实设备**执行。首轮构建首登触发缺陷 D1（见 §4），**已修复并复验**：修复后的第二个安装包（sha256 `1e75cf92…`）在全新数据目录上零手工步骤完成扫码登录 + 真实发布 1 条（§8），"零手动依赖"成立；真实 VM 冷装仍留待后续。 |
| 真实 Android 10+ arm64 设备零手动依赖完成导入 → 混剪 1 条 → 抖音扫码登录 → 发布 1 条 | **PASS**（有 2 条限制说明） | Redmi K70（HyperOS，Android 17，arm64-v8a）。全新 `adb install` 后完成契约自检 8/8、真实素材混剪 `mix_0001`、抖音 WebView 扫码登录、发布 `pub_0001` 成功；另有强杀续跑 `mix_0002` 通过。卸载残留不为 0（缺陷 D2，已并入 #27 跟踪）。 |
| 共享契约套件双端全绿；桌面完整验收（含窗口身份断言）全绿；迁移包双向往返通过 | **PASS** | Rust `cargo test --offline --release` 65 passed / 0 failed；Python `unittest` 首轮 154 tests OK、D1 修复后复验 164 tests OK（含新增回归 1 例）；Android 端内契约自检 8/8；`packaging/acceptance.ps1` 两个构建均 **114/114**；迁移往返 桌面→Android→桌面 哈希逐字节一致。 |
| 指标齐全：安装包 ≤250 MiB、APK 体积、冷启动、每分钟素材渲染耗时、QR 耗时、发布耗时/成功率、强杀续跑、卸载残留为 0 | **部分 PASS** | 指标全部采集（§3）；**"卸载残留为 0" 不成立**：Android 卸载后包体/外部数据目录已清除，但 `/sdcard/Pictures/MixFleet/` 留有 8 张应用写入相册的过期登录二维码 PNG（缺陷 D2，**已并入 #27 一并处理**）。 |
| 证据与报告归档并链接，列出已知限制与用户签收结论 | **PASS** | 本报告 + `docs/reports/phase1-walking-skeleton/` 证据树；限制见 §5；签收结论见 §7（待用户签收）。 |

**一句话**：阶段一 walking skeleton 双端主链路（冷启动 → 契约自检 → 混剪 → 扫码登录 → 真实发布 → 强杀续跑 → 迁移往返 → 干净删除）已端到端跑通；但最终构建上有 **2 个缺陷需修复**（D1 桌面首登缺 `data/sau` 结构；D2 Android 相册二维码残留），另有 1 项按用户决定用替代环境执行（VM）。

## 2. 验收环境与构建产物

| 项 | 值 |
| --- | --- |
| 桌面宿主 | 本机 Windows 11 x64（热机，非 VM）；安装包自带 Python 3.12 embed / ffmpeg 9.1 / sau 运行时，装后无需系统 Python、Node、sau |
| Android 设备 | Redmi K70 `23127PN0CC` / `houji`，HyperOS，Android 17，arm64-v8a，序列号 `5d521be1`，adb `D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe` |
| 测试账号 | 抖音「阶段一验收号」（alias 同名；真机扫码由用户配合，扫码后立即切回） |
| 安装包 | **构建 #1（首轮验收用）**：180,111,073 B（171.8 MiB），sha256 `727a19b120a33a52b5390aea3bdc82d358d78b1ac527720411adf3710293d163`，构建 337.4 s。**构建 #2（含 D1 修复，复验用）**：180,107,039 B（171.8 MiB），sha256 `1e75cf92e03b67308b5795fd7623fb0cf8d707090ae4d301c134d06be6e4197c`，构建 183.9 s（`desktop/installer-build.log`、`desktop/real-flow-fixed/`） |
| APK | `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`，83,507,363 B（79.64 MiB），versionName 0.3.0 / versionCode 2 |
| 共享核心 DLL | `shared-core/target/release/mixfleet_core.dll`（16:40:10），`mixfleet-core 1.0.0 (contract v1)` |
| 源码基线 | 最后源码修改 16:38:55（`MainActivity.java`），确认无源码比上述产物新 |

## 3. 指标汇总

> 下表桌面列为**构建 #1（首轮验收）**实测；含 D1 修复的**构建 #2 复验**数字见 §8。Android 列两轮相同（同一 APK）。

| 指标 | 桌面（安装包） | Android（真机） |
| --- | --- | --- |
| 安装包 / APK 体积 | 171.8 MiB（≤250 MiB ✅） | 79.64 MiB |
| 安装耗时 | 79.1 s（验收脚本 `/VERYSILENT /CURRENTUSER`，7,466 文件 / 739,490,492 B）；升级重装 114.2 s；真实流程手动静默安装 104.3 s | 9.80 s（全新 `adb install`，9,802 ms） |
| 冷启动 | 到 `/api/health` 2.23 s（进程就绪 2.38 s）；验收脚本 health 1.75 s，窗口 38 ms 后出现；窗口身份 webview2 / 类 `webview` / 标题「MixFleet — 批量混剪 × 多平台多账号发布」/ AUMID `MixFleet.Desktop.1` / 图标哈希均断言通过 | `am start -W` TotalTime **352 ms**；`process_ready_ms=45`，`cold_start_core_ready_ms=2.9` |
| 契约自检 | `cargo test`: 65 passed / 0 failed；Python `unittest`: 154 tests OK（61.7 s） | App 内契约自检 **8/8 OK**（version / settings.defaults / publish.platforms / states.vocabularies / plan.contract / render.spec / publish.validate_fields / states.can_transition） |
| 混剪 1 条（真实素材 `docs/demo.mp4`，69.70 s，1280×800@10fps） | `mix_f58a54eb03`：wall 8,683 ms（8.0 s 完成，**≈6.9 s/分钟素材**），输出 480×854、69.7 s、has_audio=true、976,750 B，sha256 `2b7d6ec3…` | `mix_0001`（hook 3.55 s + body 69.7 s = 73.233 s 两段）：wall 5,235 ms（`timings.mix_ms=5226`，**≈4.3 s/分钟素材**），输出 480×854、73.233 s、has_audio=true、1,198,020 B |
| 扫码登录 QR 就绪 | `qr_ready_ms=90,241`（含首次一次性系统浏览器探针 52.8 s + 登录窗启动） | `qr_ready_ms=6,109`（截图抓取 `qr_captured_ms=6,115`，2,203 B） |
| 登录总耗时（含人工扫码） | 156,154 ms → status `valid`，`cookie_present=true` | 33,759 ms → `status=success`，`account_status=valid`，cookie 46 条，`has_sessionid=true`（poll 38 次） |
| 发布 1 条 | `pub_a8d6e641b3`：wall 83,876 ms；回执 `rcpt_fc6e8fc7d3` **success**「发布成功，平台已受理。」（17:55:19 → 17:56:42；sau 流程：上传→填标题→自主声明 AI 内容→发布成功→cookie 更新） | `pub_0001`：wall 12,279 ms，`timings.publish_ms=12,275`（page_load 3,482 / title_filled 7,129 / upload_ready 10,918 / submit_click 11,031 / confirm 1,237）；回执 `rcpt_001` **success**「发布成功，平台已受理。」 |
| 强杀续跑 | 未做（桌面无此机制要求） | `mix_0002`：启动 2.2 s 时 `am force-stop`（半成品 slice 262,192 B）→ 纯桌面图标重开 → 自动 `ui_auto_resume_detected` → RESUME → `recovery.applied(fail_retryable)` → attempt 2 完成；`resume_ms=5,573`（wall 5,574），成片 1,198,020 B，`attempts=2` |
| 卸载 | `unins000.exe /VERYSILENT` 39.97 s：安装目录、开始菜单/桌面快捷方式、卸载注册表项全部清除，无残留进程；按设计保留用户数据 `%LOCALAPPDATA%\MixFleet` | `adb uninstall` Success：`pm list packages` 无 com.mixfleet.probe；`/sdcard/Android/data/com.mixfleet.probe` 已消失；**残留**：`/sdcard/Pictures/MixFleet/` 8 张 `douyin_login_qrcode*.png`（缺陷 D2） |
| 迁移往返 | 见 §3.1 | 同左 |

### 3.1 迁移包双向往返（全部闭环）

| 步骤 | 结果 | 证据 |
| --- | --- | --- |
| ① 桌面 CLI 混剪 → 导出 | `mix_0001` 480×854 976,750 B sha256 `2b7d6ec39c7a6aaa4903d1f13529c3c227632723f7cc70caeaae97c49aea0f0b`；导出包 `mig-20261223T092546Z-desktop-e09f56f5`，4 条目，979,694 B，sha256 `e4ea763326626572b5316dd1d915b53a1bb5b4252bc4972ce49a25877115b1d4`，inspect valid | `migration/step1-desktop-slice.json`、`step2-desktop-export.json`、`step2-inspect.json`、`desktop-export.zip` |
| ② Android（卸载重装后的干净状态）导入 | `"ok":true`：mix_tasks added `mix_0001`、publish_tasks added `pub_0001`、accounts added `acc_0001`、media imported `output/mix_0001/slice_001.mp4`、task_log appended 10、**conflicts 0** | `migration/android-import-result.json` |
| ② 校验 | 设备内 `slice_001.mp4` 976,750 B，sha256 `2b7d6ec3…` 与桌面一致 | `android/uninstall-residual-check.txt` 同批命令输出（见 §3.1 备注） |
| ③ Android 导出 | `autorun export_pkg` → `mig-20261223T093054Z-android-466d3530`，4 条目，979,695 B，sha256 `a92a73f8278235648db18b9602a67d4969509b168e001455b8722aa55b65eb1d`，排除项 cookies/login_state/browser_profiles/qr_codes/credentials | `migration/android-export.zip`、`android-export-result.json`、`android-export-inspect.json` |
| ④ 桌面全新目录导入 | `mixfleet-cli migration import --data desktop-b\data --out desktop-b\out`：`ok:true`，added `mix_0001`/`pub_0001`/`acc_0001`，media imported，**conflicts 0**；输出 `slice_001.mp4` 976,750 B sha256 `2b7d6ec3…` 与第 ① 步逐字节一致 | `migration/desktop-b-import-result.json` |

备注：为让 shell 能拉取 App 写入的文件，`migration/desktop-export.zip` 是 adb push 进设备后（目录/文件 777）才被 App 读到的；Android 导出时特意指定 `package_out` 到 `files/export.zip`（目录组为 `ext_data_rw`）才能被 `adb pull`。这是验收取证的 adb 限制，不影响真实 UI 的 SAF 选文件流程（#13 已验）。

## 4. 发现的缺陷（需修复，建议单独开 issue）

### D1（P0，桌面）— **已修复并复验（2026-12-23 晚，构建 #2）**：干净数据目录首次抖音扫码登录失败：sau 的 `BASE_DIR` 指向 `data/sau`，但 MixFleet 从不创建/填充该目录

- 现象：全新数据目录（含正常安装后的 `%LOCALAPPDATA%\MixFleet`）首次「扫码登录」两次立即失败：
  1. `FileNotFoundError: [WinError 3] … 'data\\sau\\cookies'`（`sau_commands/arguments.py:18` 的 `account_file.parent.mkdir(exist_ok=True)` 无 `parents=True`，父目录 `data/sau` 不存在）；
  2. 手工建 `data/sau/cookies` 后：`[Errno 2] No such file or directory: '…data\\sau\\utils\\stealth.min.js'`（`utils/base_social_media.py:22` 读 `BASE_DIR/utils/stealth.min.js`，而该文件只在 `runtime/sau/utils/` 下）。
- 根因：`packaging/sau_bundle.py` 生成的 `runtime/sau/conf.py` 把 `BASE_DIR` 改为读 `MIXFLEET_SAU_BASE`（`mixfleet/publish/sau.py:439` 设为 `data_dir/sau`），但 `resolve_sau()` / 启动流程既没有 `mkdir data/sau/cookies`，也没有把 `runtime/sau/utils` 提供给 `data/sau/utils`。
- 验收中的绕过（已如实记录）：手工 `mkdir data\sau\cookies` 并从 `%LOCALAPPDATA%\Programs\MixFleet\runtime\sau\utils` 复制 `utils`（273 KB，17 文件）到 `data\sau\utils` 后，登录/发布一次成功。失败日志：`desktop/real-flow/attempt1-login-failed-sau-cookies-missing.log`、`attempt2-login-failed-sau-stealth-missing.log`。
- 影响：真实新用户首次登录必现；`#07/#09` 标注的"真机扫码待人工执行"因此一直没暴露。
- 修复方向（二选一或都做）：`resolve_sau`/启动时 `sau_base` 下补 `mkdir cookies` 并把 `runtime/sau/utils` 复制或 junction 到 `data/sau/utils`；或让 `utils/stealth.min.js` 路径不跟随 `MIXFLEET_SAU_BASE`（仅 cookies 跟随）。
- **实际修复**：`mixfleet/publish/sau.py` 新增 `ensure_sau_base(sau_base, workdir)`（带 `threading.Lock`，幂等、`OSError` 容错），在 `resolve_sau()` 解析到 bundled/vendored 引擎（`workdir is not None`）时调用：确保 `data/sau/cookies` 存在，并把 `<workdir>/utils`（含 `stealth.min.js`，273 KB / 17 文件）复制到 `data/sau/utils`；`data/sau/logs` 由 sau 自身的 `utils/log.py` 在 `BASE_DIR` 存在后自动创建。新增回归测试 `tests/test_runtime_lock.py::EngineResolutionTest::test_fresh_data_dir_gets_sau_base_cookies_and_utils`。复验见 §8。

### D2（P1，Android）— **已并入 #27 跟踪，由 #27 一并处理（2026-12-23）**：卸载残留：`/sdcard/Pictures/MixFleet/` 下 8 张登录二维码 PNG

- 现象：`adb uninstall com.mixfleet.probe` 后包、外部数据目录都清掉了，但 `/sdcard/Pictures/MixFleet/` 仍有 8 张 `douyin_login_qrcode*.png`（03:24–03:25 两张旧会话的 + 17:09–17:19 本次 6 张），是 App 把登录二维码写入相册（#11 行为）后未被系统卸载清除。文件为过期二维码、不含凭据，但违反 issue #15 "卸载残留为 0"。
- 证据：`android/uninstall-residual-check.txt`（含 before/after 列表）。
- 建议：二选一——移除写相册行为（改到 App 私有目录 / 仅通过界面展示）；或卸载说明/首次启动时清理该目录。本次验收未删除设备上这 8 张文件（保留现场），如需清理：`adb shell rm -rf /sdcard/Pictures/MixFleet`。
- **处置**：#27（`27-android-single-phone-douyin-login.md`）把「保存二维码到相册」做成显式功能，D2 已写入 #27 的 Implementation Decisions / Testing Decisions / Further Notes，由 #27 一并给出相册二维码的堆积与卸载残留处置方案；#15 不再单独跟踪 D2。

### 其他观察（非阻断）

- MIUI 重装 `adb install` 连续两次 `INSTALL_FAILED_USER_RESTRICTED: Install canceled by user`，第三次重试 `Success`；已在最终构建上完成重装 + 迁移往返 + 卸载残留检查。
- 扫码登录 Android 端两次失败后成功：第 1 次扫码后长时间停在抖音 → 后台 WebView 轮询停 + watchdog `adapter_watchdog`；第 2 次扫码后约 20 s 被 HyperOS 冻结杀进程（`umms_selfcheck frozen-foreground`）；第 3 次扫码后立即切回 → 成功。桌面端二维码 90 s 就绪（含 52.8 s 一次性浏览器探针），登录总耗时含人工扫码 156 s。**结论：扫码后需在约 15 s 内切回应用**，属 HyperOS 后台策略限制，建议写入用户提示。
- Android `host_publish` 的 `desc` 含空格被 `adb shell` 截断（桌面端 JSON 无此问题）；Android state 里 `rate_limit_decision:"reject"` 是桥未传 decision 时的默认存储值，首发布 snapshot.hit=false 实际不拦。
- `logcat-publish.txt` 为 0 字节（publish 前 `logcat -c` 后又清过），发布证据以 `host_publish_result.json` / `metrics.jsonl` 为准；`mix_result.json` 在 17:23:59 被并行会话 #24 的 `mix_0003` 覆盖，本次 `mix_0001`/`mix_0002` 证据以 `task-log.v1.jsonl`、`host-log.jsonl`、`state.json` 与成片文件为准。
- 桌面 `%LOCALAPPDATA%\MixFleet` 原开发期旧数据已改名为 `%LOCALAPPDATA%\MixFleet.bak-20261223`（验收脚本 preflight 要求干净 home），未被删除。

## 5. 已知限制

1. **VM 项未执行**：本机无 Win10 22H2 / Win11 x64 VM 镜像与 ISO，C 盘仅约 25 GB（VM 需约 50 GB）；按用户决定以**本机干净数据目录 + 安装包**替代，真实 VM 冷装（无 Python/Node/Chrome）验证留待后续。
2. 桌面真实流程的首次登录使用了 D1 的手工绕过，因此"完全零手动依赖"在桌面端尚未成立。
3. 桌面真实流程通过本地 HTTP API（`/api/health`、`/api/accounts`、`/api/accounts/{id}/login`、`/api/accounts/{id}/login-qr`、`/api/mix/tasks`、`/api/publish/tasks`）驱动已安装的 `MixFleet.exe`，未点 UI 按钮；UI 交互路径由 `acceptance.ps1`（WebView2 窗口身份、API 契约、迁移等 114 项）与截图 `desktop/first_window.png` 佐证。
4. Android 的 UI 自动化受 MIUI 禁 adb input 限制，混剪/清单装载/发布用 App 内置的等价 adb 通道（`--es host_action run_manifest` 走与「开始混剪」同一函数、`--es ui_manifest_file`、`PublishWebActivity --es action host_publish`），登录与发布页为真实 WebView 交互；截图见 `android/01..03*.png`。
5. Android 端发布只验证了抖音一个平台（其他平台属后续 issue #16–#18）。
6. 设备电源常亮 `svc power stayon true` 已设置，验收后未恢复（如需要 `adb shell svc power stayon false`）。
7. 桌面装好的 `%LOCALAPPDATA%\Programs\MixFleet` 验收后未卸载，便于复看；可自行运行 `unins000.exe` 或删除。

## 6. 证据索引（`docs/reports/phase1-walking-skeleton/`）

```
android/
  01_manifest_ready.png/.xml          清单一就绪（2 段视频，btn_start_mix enabled）
  02_login_state.png / _after.png      账号页登录前/后状态
  03_mix_done.png                     混剪完成
  04_phone_screen.png                 手机桌面（确认解锁/亮屏）
  login_qr_android*.png               4 次扫码二维码（均已过期）
  logcat-coldstart.txt                冷启动（TotalTime 352 ms / process_ready 45 ms / core_ready）
  logcat-contract-checks.txt          契约自检 8/8
  logcat-mix.txt / logcat-forcekill-before/after.txt
  uninstall-residual-check.txt        卸载前后包/目录/Pictures 残留检查
  artifacts/data/{state.json,task-log.v1.jsonl}
  artifacts/out/slice_001.mp4         mix_0001 成片（1,198,020 B）
  artifacts/publish/{metrics.jsonl,login_result.json,host_publish_result.json,qrcode.png}
  artifacts/task-host/{host-log.jsonl,status.json,overview_before_resume.json,resume_result.json,mix_result.json}
desktop/
  acceptance-report.json / acceptance.log   114/114 全量验收
  first_window.png                    首窗截图
  installer-build.log                 最终安装包构建日志（verify ok / sha256）
  real-flow/desktop-flow-result.json  真实流程结果（cold_start / qr / login / mix / publish）
  real-flow/{account-created,login-start,login-result,mix-create,mix-task,publish-create,publish-task}.json
  real-flow/final-state.json / final-settings.json / login_qr.png / flow.log
  real-flow/attempt{1,2}-login-failed-*.log   D1 两次失败日志
  real-flow/artifacts/output/p1_001.mp4
  real-flow-fixed/                   构建 #2（含 D1 修复）修复后复验（全新数据目录、零手工步骤）
    desktop-flow-result.json / flow.log / login_qr.png / final-state.json
    {account-created,login-start,login-result,mix-create,mix-task,publish-create,publish-task}.json
    artifacts/output/p1_001.mp4
contracts/
  cargo-test.log                      65 passed / 0 failed
  python-unittest.log                 154 tests OK
migration/
  step1-desktop-slice.json / step2-desktop-export.json / step2-inspect.json
  desktop-export.zip                  sha256 e4ea7633…
  android-import-result.json          导入干净 Android：conflicts 0
  android-export.zip                  sha256 a92a73f8…
  android-export-result.json / android-export-inspect.json
  desktop-b-import-result.json        桌面全新目录导入：conflicts 0
```

## 7. 签收结论

- 阶段一 walking skeleton 的核心价值（双端共享核心、契约一致、真实素材→混剪→扫码登录→真实发布、强杀续跑、迁移往返、可干净卸载）已用最终构建端到端验证。
- **建议状态：sign-off（通过）** —— D1（桌面首登 `data/sau` 目录/stealth 资源缺失，P0）已修复并在构建 #2 的全新数据目录上复验通过（§8）；D2（Android 相册二维码卸载残留，P1）已并入 #27 由该 issue 一并处理；真实 Win10/Win11 VM 冷装与真实 VM 扫码仍为替代环境下的已知限制（§5），建议后续补一次。
- 用户签收：☐ 待签收

## 8. D1 修复与复验（构建 #2，2026-12-23 晚）

**改动**：`mixfleet/publish/sau.py` 新增 `ensure_sau_base()`，`resolve_sau()` 解析到 bundled/vendored 引擎时自动准备 `data/sau/{cookies,utils}`（`utils` 从 `runtime/sau/utils` 复制，含 `stealth.min.js`）；`tests/test_runtime_lock.py` 新增回归例 1 条。

**回归**：
- `python -X utf8 -m unittest discover -s tests -p "test_*.py"` → **164 tests OK**（80.6 s）；`test_runtime_lock` 12/12 OK。
- 重建安装包：180,107,039 B（171.8 MiB），sha256 `1e75cf92e03b67308b5795fd7623fb0cf8d707090ae4d301c134d06be6e4197c`（183.9 s；`stage verify`：health ok / sau bundled / runtime_lock ok）；确认安装目录内 `mixfleet/publish/sau.py` 含 `ensure_sau_base`。
- `packaging/acceptance.ps1` → **114/114 PASS**（安装 223.3 s / 升级 168.9 s / 卸载 36.8 s；窗口身份、迁移包、零手动 sau 等全通过）。

**真实流程复验（全新数据目录 `build/phase1/desktop-real-fixed/data`，零手工预置）**：

| 指标 | 值 |
| --- | --- |
| `data/sau` 自动生成 | 启动后出现 `cookies/`、`utils/stealth.min.js`、`logs/`（由程序自行创建，未做任何手工复制） |
| 冷启动 | 到 `/api/health` 1.76 s（进程就绪 1.88 s） |
| 扫码二维码 | `qr_ready_ms=93,048`（含首次一次性系统浏览器探针）；`login_qr.png` 2,187 B |
| 登录 | 用户扫码 → `login_status=succeeded`、`status=valid`、`cookie_present=true`，`login_total_ms=183,444`（含人工扫码） |
| 混剪 1 条 | `mix_f9a69b166d` wall 16,543 ms（69.70 s 素材，480×854、976,750 B、sha256 `2b7d6ec3…`，与首轮一致；该次与系统浏览器并发，耗时高于首轮的 8.7 s） |
| 发布 1 条 | `pub_b5db3e3f05`：回执 `rcpt_d7a0443b5e` **success**「发布成功，平台已受理。」（18:26:56 → 18:28:55，wall 119,302 ms）；`final-state.json` 中 `status=completed`、回执 success |
| 结果文件 | `desktop/real-flow-fixed/desktop-flow-result.json`（`ok=true`）、`flow.log`、`artifacts/output/p1_001.mp4`、`final-state.json` |

**结论**：D1 关闭；全新数据目录 + 干净安装包 + 真实扫码发布闭环成立，"零手动依赖"在桌面端（本机替代环境）成立。