# 09: 兼容性矩阵、故障注入与升级回滚

**What to build:** 把兼容性变成持续可验证的报告：对候选浏览器（内置 rev1208、系统 Chrome、系统 Edge）× 五个平台 × sau 实际启动模式做真实扫码登录探针，记录二维码出现时间、成功率、cookie 复用登录与失败原因；抖音完成真实发布闭环。做故障注入：删除内置浏览器、损坏 browsers.json / INSTALLATION_COMPLETE、屏蔽系统浏览器、制造 patchright 升版而浏览器未升的 revision 失配，验证预检在登录前拦截并给出可行动诊断。做升级/回滚演练：测试分支 bump sau/patchright 后跑矩阵，通过才原子切换，失败回退上一套仍能登录发布；建立五平台登录页 canary 检测平台改版。

**Blocked by:** #08 桌面发布浏览器兼容性体系

**Status:** implemented（真机矩阵/人工扫码项待真机执行，见「实现记录」末条）

- [ ] 产出兼容性矩阵报告：至少 3 种浏览器 × 5 平台 × 实际启动模式的二维码耗时、成功率与失败原因，并记录真实抖音发布结果（工具链与报告模板已交付；真实耗时/成功率/抖音发布需在装好 patchright 的目标机 + 人工扫码执行，一键入口：工具页「兼容性矩阵」/ `POST /api/tools/compat-matrix`，live 闭环 `run_live_login` / `run_live_publish`）
- [x] 全部故障注入场景按预期被预检识别/回退，日志能定位失败原因与所选候选（离线演练 `python packaging/compat_drill.py` 8/8 通过；`tests/test_fault_injection.py`）
- [x] revision 失配在登录前被拦截；升级/回滚演练成功，回滚后上一套运行时仍可登录与发布（`runtime_lock.preflight_lock_mismatches` + `upgrade_orchestrator` + 演练/单测）
- [x] 五平台 canary 检查可一键运行并产出通过/失败报告，失败时指出受影响的平台与页面（`POST /api/tools/canary` + 工具页「五平台 canary」按钮；`tests/test_canary.py`）
- [x] 已知无法解决的组合（如个别启动模式限制）在报告中列明影响与替代路径（`compat_matrix.KNOWN_LIMITATIONS`，随矩阵报告输出）

## 实现记录（2026-12-23）

- **矩阵核心（平台无关）**：`mixfleet/publish/compat_matrix.py` — 五平台真实启动计划（与 vendored uploader 逐条对齐：抖音/小红书/快手走 chromium channel、视频号走系统 Chrome channel、百家号走默认 chromium）、格子编排、报告渲染（JSON+MD）、`KNOWN_LIMITATIONS`（视频号×内置 / 视频号×Edge / 百家号×全离线 / 快手×无头登录 4 组，含影响与替代路径）。
- **桌面子进程探针**：`mixfleet/publish/_compat_probe.py`（已登记 `contracts/desktop-specific-allowlist.v1.json`）— 按平台真实 channel/参数启动 patchright，测登录页、二维码渲染与出现耗时、`navigator.webdriver` 指纹、Cookie 复用（storage_state → ok/invalid/missing）；patchright 缺失时输出 `runner_error`，整份矩阵标记 `degraded`（候选未验证）而非候选失败。
- **桌面 glue**：`mixfleet/publish/sau.py` 新增 `compat_candidates` / `make_compat_probe_runner` / `run_compat_matrix_desktop` / `run_platform_canary` / `run_live_login` / `run_live_publish`；每格环境经 `browser_resolver.apply_resolution` 构造（与生产路径一致）；垫片不可用的系统候选按格说明原因（视频号不受影响，因其走系统 Chrome channel）。候选缺失（未安装）也显式入表记录，不静默跳过。
- **API/UI**：`POST /api/tools/canary`、`POST /api/tools/compat-matrix`（`core.py` / `server.py`）；工具页新增「五平台 canary」「兼容性矩阵」按钮，通过/失败与受影响平台页面直接展示（`web/index.html` / `web/app.js`）。报告落 `<data>/compat-matrix/`、`<data>/canary/`。
- **故障注入**：解析器将 `INSTALLATION_COMPLETE` 纳入内置候选与缓存有效性判定（残缺安装拒绝并回退）；登录前预检在浏览器解析通过后追加锁失配拦截（含期望/实际与恢复指引），修订失配（patchright 升版而浏览器未升，或反之）在打开登录窗口前报错；`tests/test_fault_injection.py` 覆盖删内置浏览器 / 损坏 browser-resolution.json / 损坏 INSTALLATION_COMPLETE / 屏蔽系统浏览器 / revision 失配 5 类注入 + 登录前拦截 + 通过路径。
- **升级/回滚**：`mixfleet/publish/upgrade_orchestrator.py`（staging → 矩阵门禁 → 原子切换 + 锁原子替换 → 失败自动回滚 → 显式回滚后上一套仍可登录发布）；`packaging/compat_drill.py` 离线沙箱演练跑真实解析器/锁/升级代码，8 场景全通过，报告在 `docs/reports/drill-*.md`。
- **测试**：全量 `python -m unittest discover -s tests -p "test_*.py"` 138 条通过（原 106 + 新增 32：矩阵 12、canary 5、升级回滚 6、故障注入 8、解析器 INSTALLATION_COMPLETE 校验 1）。
- **待真机执行**：在交付机（内置 rev1208 + patchright）运行矩阵与 canary 记录真实二维码耗时/成功率/失败原因；人工扫码完成一次真实抖音发布并回填「抖音真实发布记录」。
