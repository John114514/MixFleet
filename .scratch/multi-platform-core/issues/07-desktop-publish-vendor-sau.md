# 07: 桌面发布引擎收编：vendored sau + 锁文件

**What to build:** 把 social-auto-upload 以固定 commit vendor 进仓库（含 patchright 1.58.2 与许可声明），由安装器统一交付，移除设置与界面中用户手动配置的 sau_command / sau_dir / sau_cookies_dir（旧配置自动迁移且不影响启动）。建立发布运行时锁文件 publish-runtime.lock，记录 sau commit、patchright 版本、浏览器 revision/版本（chromium 1208 / 145.0.7632.6）与五平台启动方式基线。以防腐层把我们的发布契约翻译为 sau 的 CLI、cookie/二维码文件约定与回执解析；干净机器（PATH 无 sau、无需任何手动配置）上抖音扫码登录可生成二维码并保存会话。

**Blocked by:** #01 共享契约、黄金基线与旧代码接缝

**Status:** implemented（代码/测试/文档完成；#4、#5 的真机扫码验收待人工执行）

- [x] sau 源码与 patchright 依赖已固定版本 vendor 进仓库，附带许可/声明，构建可离线复现
- [x] publish-runtime.lock 记录 sau commit、patchright 版本、浏览器 revision 与五平台启动方式基线；预检能校验实际安装与锁文件一致
- [x] 设置界面与 API 不再暴露 sau_command/sau_dir/sau_cookies_dir；既有用户配置可无损迁移且不影响启动
- [ ] 干净机器（PATH 无 sau、无手动配置）安装后完成抖音扫码登录：二维码出现且会话持久化
- [ ] 防腐层契约测试覆盖五平台的发布命令/回执映射（fake 引擎），真实抖音登录成功
- [x] 仓库文档与 NOTICE 说明收编来源、版本锁定与更新方式

## 实现记录（2026-12-23）

- Vendor：上游 `dreammis/social-auto-upload` @ `ea113097bd14956975129f0008ecccd221d02218`（HEAD，`pyproject.toml` 固定 `patchright==1.58.2`）整体复制到 `third_party/social-auto-upload/`（剔除 `.git`/`__pycache__`，不改上游文件），附 `VENDOR.md`（来源/更新流程）与 `.mixfleet-vendor.json`（机器可读标记）。
- 锁文件：`publish-runtime.lock`（仓库根，生成器 `contracts/tools/generate_runtime_lock.py --check` 可复核），schema `contracts/schema/publish-runtime-lock.v1.schema.json`；预检 `mixfleet/publish/runtime_lock.py`（平台无关，无子进程），引擎事实探测（patchright 版本 / 浏览器 revision）在 `mixfleet/publish/sau.py`，结果经 `tools.sau.lock` 暴露到工具检测 UI。
- 配置移除：`config.py` DEFAULT_SETTINGS 去掉三个 sau 键；旧 `settings.json` 三项捕获到 `Settings.legacy` 作只读解析兜底，保存时从文件清除；UI（index.html/app.js）与设置 API 同步移除；`MIXFLEET_SAU`/`MIXFLEET_SAU_COOKIES_DIR` 环境变量保留为开发/测试注入（`FakeSau` 已切换）。
- 解析顺序：env → bundled（`runtime/python` + `runtime/sau/sau_cli.py`）→ vendored（仓库内源码，懒生成 `conf.py`，`BASE_DIR` 经 `MIXFLEET_SAU_BASE` 落到数据目录）→ PATH（兼容旧开发机）→ legacy。Cookie 兼容旧绿色包 `runtime/sau/cookies`、`runtime/python/cookies` 等位置。
- 打包：`packaging/sau_bundle.py`（stage vendored 源码 + 生成 conf.py + 依赖安装 + 锁文件/浏览器版本标记 + 校验），`build_installer.py` / `build_portable.py` 接入并新增 `--sau-wheelhouse`（离线 wheel 安装，构建可离线复现）；两者 smoke verify 现在同时断言引擎可用与锁预检通过。
- 测试：`tests/test_runtime_lock.py`（锁 schema/基线/预检、干净机器解析 bundled/vendored、旧配置迁移与清理、conf 懒生成）；`contracts/cases/sau.cases.json` 扩到五平台 argv + 引擎回执映射 10 例（fake 引擎经 `DesktopSauPublishEngine` 执行）。全量 90 条测试通过。
- 待人工验收：#4 / #5 中「干净机器安装后抖音扫码登录、二维码出现且会话持久化」需要真机网络与人工扫码（可用 `packaging/build_portable.py` 或 `build_installer.py --sau-wheelhouse <wheels>` 出包后在干净环境验证）。
