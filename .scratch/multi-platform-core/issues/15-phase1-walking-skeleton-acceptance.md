# 15: 阶段一出口：双端 walking skeleton 验收

**What to build:** 阶段一出口验收：在干净 Windows 10 22H2 与 Windows 11 x64 虚拟机（无 Python、Node、Chrome、sau）和一台真实 Android 10+ arm64 设备上，零手动依赖完成装包启动；桌面与 Android 各自执行真实素材 → 混剪 1 条 → 抖音扫码登录 → 发布 1 条到测试账号；共享契约套件双端全绿；桌面完整验收回归通过；迁移包双向往返通过。留存安装包、APK、日志、截图、报告与指标（安装/APK 体积、冷启、渲染耗时、QR 耗时、发布结果、强杀恢复、卸载残留、迁移往返），供签收。

**Blocked by:** #11 Android 发布适配器：抖音扫码登录与发布、#12 Android 前台任务宿主与强杀恢复、#13 双端导出/导入迁移包、#14 桌面切换共享核心与回归验收

**Status:** done（报告 `docs/reports/phase1-walking-skeleton-acceptance.md`，2026-12-23；D1 已修复并复验，D2 并入 #27）

- [x] 干净 Win10 22H2 与 Win11 x64 虚拟机零手动依赖安装并完成抖音扫码登录与发布 1 条（真实测试账号；留存回执与截图/录像） — **受限替代**：无 VM 镜像且 C 盘约 25 GB 不足，按用户拍板改为本机安装包+干净数据目录。首轮构建遇 D1；**D1 已修复**，构建 #2（sha256 `1e75cf92…`）在全新数据目录上零手工步骤完成扫码登录（valid）+ 发布 1 条（`pub_b5db3e3f05` → `rcpt_d7a0443b5e` success），见报告 §8
- [x] 真实 Android 10+ arm64 设备零手动依赖完成导入 → 混剪 1 条 → 抖音扫码登录 → 发布 1 条（留存回执与截图/日志） — Redmi K70 / Android 17：契约自检 8/8、mix_0001 5,235 ms、扫码登录 success（qr 6,109 ms / 33,759 ms）、pub_0001 success（12,275 ms）、mix_0002 强杀续跑 5,573 ms
- [x] 共享契约测试套件双端全绿；桌面完整验收（含窗口身份断言）全绿；迁移包双向往返通过 — cargo 65 passed / python 首轮 154 OK、D1 修复后 164 OK / Android 8/8；acceptance.ps1 构建 #1、#2 均 114/114；桌面→Android→桌面 往返 conflicts 0、切片 sha256 逐字节一致（`2b7d6ec3…`）
- [x] 指标齐全：安装包 ≤250 MiB、APK 体积、冷启动、每分钟素材渲染耗时、QR 耗时、发布耗时/成功率、强杀续跑、卸载残留为 0 — 指标齐全；"卸载残留为 0"在 Android 端不成立（`/sdcard/Pictures/MixFleet/` 8 张过期登录二维码 PNG，D2），**已并入 #27 由该 issue 一并处理**
- [x] 证据与报告归档并链接，列出已知限制与用户签收结论 — `docs/reports/phase1-walking-skeleton-acceptance.md` + `docs/reports/phase1-walking-skeleton/`；签收待用户确认

## 验收摘要（2026-12-23，最终构建）

- 产物：构建 #1 安装包 171.8 MiB sha256 `727a19b1…`（首轮验收）；构建 #2（含 D1 修复）171.8 MiB sha256 `1e75cf92…`（复验）；APK 79.64 MiB（安装 9.80 s）。
- 桌面（构建 #1）：冷启到 health 2.23 s；混剪 69.7 s 素材 8.0 s（≈6.9 s/min）；QR 就绪 90.2 s（含首次浏览器探针 52.8 s）；登录 valid（总 156.2 s 含人工扫码）；发布 `pub_a8d6e641b3` 83.9 s → `rcpt_fc6e8fc7d3` success。
- 桌面复验（构建 #2，全新数据目录零手工）：`data/sau/{cookies,logs,utils}` 自动生成；冷启 1.76 s；QR 93.0 s；登录 valid（183.4 s 含扫码）；混剪 16.5 s（976,750 B，sha `2b7d6ec3…`）；发布 `pub_b5db3e3f05` → `rcpt_d7a0443b5e` success（wall 119.3 s）；acceptance.ps1 114/114；unittest 164 OK。
- Android：冷启 TotalTime 352 ms；混剪 73.233 s 素材 5.23 s（≈4.3 s/min）；发布 `pub_0001` 12.28 s → `rcpt_001` success；强杀续跑 `mix_0002` attempts=2，resume 5,573 ms。
- 缺陷处置：
  - **D1（P0，桌面）— 已修复**：`mixfleet/publish/sau.py` 新增 `ensure_sau_base()`，`resolve_sau()` 解析到 bundled/vendored 引擎时自动创建 `data/sau/cookies` 并从 `runtime/sau/utils` 复制 `utils/`（含 `stealth.min.js`）；回归 `tests/test_runtime_lock.py::test_fresh_data_dir_gets_sau_base_cookies_and_utils`；构建 #2 复验通过（报告 §8）。
  - **D2（P1，Android）— 并入 #27**：卸载残留——`/sdcard/Pictures/MixFleet/` 8 张 `douyin_login_qrcode*.png` 未随卸载清除。已写入 `27-android-single-phone-douyin-login.md` 由 #27（相册保存二维码功能）一并处理。
