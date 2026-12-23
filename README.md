# MixFleet

**批量混剪 × 多平台多账号发布** —— 把「素材文件夹 → 批量出多版本 → 扫码登录多账号 → 抖音 / 小红书 / 视频号定时发布」收进一条本地流水线。Windows 优先，MIT 开源，素材与登录态都只留在本机。

- **混剪**：把素材按「钩子 / 正文 / 结尾」分文件夹放好，一次组合出 N 条互不相同的成片。可选项：转场拼接（xfade）、9:16 / 16:9 / 1:1 裁切、标题字幕表（TXT 逐行，烧录或底部字幕）、BGM 混音与音量配比，以及变体开关（镜像 / 轻微调色 / 变速）。
- **发布**：界面里扫码登录，多平台、多账号别名管理，批量发布与定时，失败重试与回执记录。发布底座 [`social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）以固定 commit vendor 进本仓库（`third_party/social-auto-upload/`，不修改上游源码），由安装器统一交付并用 `publish-runtime.lock` 锁定版本。
- **形态**：Windows 桌面软件形态交付——下载 `MixFleet-<版本>-win64-setup.exe` 安装后从开始菜单 / 桌面快捷方式启动原生启动器 `MixFleet.exe`：它用系统自带的 **Microsoft Edge WebView2 运行时** 创建原生窗口（Windows 11 自带；Windows 10 缺失时默认自动回退到系统 Edge 的 `--app` 应用窗口），窗口标题、图标与任务栏身份均为 MixFleet，不再出现 Chrome for Testing 的测试横幅或 Chrome 品牌露出。仍然保留 `start.bat` 源码运行与绿色 zip。不上传素材、Cookie 或任何数据到作者服务器。没有收费、激活码或账号体系。
- **广告位**：页脚、关于页与 README 共用根目录的 [`brand.json`](./brand.json)，由作者本人替换项目名、署名 ID 与联系方式；没有启动弹窗广告，也不会往成片里加水印。

## 快速开始

### 方式 A：安装包（推荐普通用户）

1. 打开仓库的 [Releases](https://github.com/John114514/MixFleet/releases/latest) 页面，下载 `MixFleet-1.0.0-win64-setup.exe`。
2. 双击安装。默认**按当前用户安装**到 `%LOCALAPPDATA%\Programs\MixFleet`，不需要管理员权限；安装界面里也可以选择「为所有用户安装」（写入 `C:\Program Files\MixFleet`，需要管理员）。
3. 安装完成后从开始菜单或桌面快捷方式启动 `MixFleet.exe`：它会拉起本机服务，并在原生 MixFleet 窗口（系统 WebView2 运行时；缺失时回退系统 Edge 应用窗口）中打开 `http://127.0.0.1:8765/`（端口被占用时自动顺延）。
4. 界面窗口关闭后，后台 Python、发布底座与 FFmpeg 子进程会一起退出（任务对象统一回收，不留孤儿进程；WebView2 子进程会在窗口关闭后回收）。
5. 卸载在「设置 → 应用」或开始菜单的卸载快捷方式里；**默认保留用户数据**，卸载确认时可选择一并删除。

安装包内嵌 Python 3.12 运行时、FFmpeg / FFprobe 9.1、发布底座（social-auto-upload 及其完整依赖：patchright / opencv-headless / tinycss2 / segno 等）与共享核心 `mixfleet_core.dll`，**默认不再内置浏览器**：界面窗口用系统 WebView2，发布底座的 Playwright 启动由随包的 `pwshim` 转发到系统 Chrome / Edge。安装包约 172 MB（171.7 MiB，硬上限 250 MiB），安装后约 700 MB，无需安装 Python；离线自包含（内置浏览器）可加 `--bundle-chromium` 重新打包（约 330 MB 以上，需 `--allow-oversize`），见下文「桌面窗口壳与浏览器策略」。桌面端（`mixfleet`）经 `mixfleet_core.dll` 的 ctypes FFI 调用共享核心，架构见 [`docs/architecture/desktop-shared-core.md`](./docs/architecture/desktop-shared-core.md)。支持 Windows 10 / 11 64 位。

- 用户数据固定放在 `%LOCALAPPDATA%\MixFleet`（任务、设置、成片、Cookie 与 `logs\` 运行日志），不写程序目录，所以装在 `Program Files` 下也不会遇到权限问题。
- 旧绿色包的 `data\` 目录：把整个 `data` 文件夹复制到安装目录（`MixFleet.exe` 同级）后首次启动，会自动导入到 `%LOCALAPPDATA%\MixFleet`（原目录只读不改、不删除）；也可以用 `MixFleet.exe --data-dir <旧data路径>` 直接沿用。
- 单实例：重复双击只会唤出已有界面，不会再起第二份服务。

### 方式 B：绿色包（免安装 zip）

1. 在 [Releases](https://github.com/John114514/MixFleet/releases/latest) 下载 `MixFleet-1.0.0-win64.zip`。
2. 解压到任意目录（例如 `D:\MixFleet`），双击 `start.bat`。
3. 程序会启动本机界面，并在独立的应用窗口中打开 `http://127.0.0.1:8765/`（端口被占用时自动顺延）。

绿色包同样内嵌 Python 3.12 运行时、FFmpeg / FFprobe 9.1 与 Chromium，数据默认写在解压目录的 `data\`。

### 方式 C：源码运行

1. 安装 Python 3.10+（Windows 上安装时勾选 “Add python.exe to PATH”）。运行时只需标准库，没有额外 pip 依赖。
2. 准备 FFmpeg 与 FFprobe：放进 `runtime/ffmpeg/bin/ffmpeg.exe`、`runtime/ffmpeg/bin/ffprobe.exe`，或在界面「设置」里填写它们的完整路径。
3. 双击 `start.bat`，或执行：

   ```bat
   python app.py
   python app.py --port 8765 --data-dir D:\MixFleetData --no-browser
   ```

   首次启动会自动打开默认浏览器；设置了 `MIXFLEET_BROWSER` 或存在真实的 `runtime/chromium/.../chrome.exe`（非 `pwshim` 布局）时改用 Chromium 应用窗口。

## 演示录屏（约 70 秒）

[docs/demo.mp4](./docs/demo.mp4)（也在 Releases 附件中：`MixFleet-1.0.0-demo.mp4`）。

录屏内容：选择「钩子 / 正文 / 结尾 / BGM」素材文件夹 → 预览参数摘要 → 生成样例成片 → 批量混剪（真实 FFmpeg，逐条进度与日志、预览成片）→ 成片库勾选 → 发布到多平台多账号并查看回执与日志 → 新增账号、扫码登录与状态检测 → 设置与关于页。

> 录屏中的发布环节使用**记录型假 `sau`**（`tests/fake_sau.py`），不会真正上传到任何平台；界面里的二维码是假 `sau` 生成的占位图，日志为本地模拟输出。

## 使用步骤

### 1. 混剪（不需要安装发布底座）

1. 在「混剪工作台」选择 **钩子 / 正文 / 结尾** 三个素材文件夹（可选一个 BGM 音乐文件夹），以及「设置一次生成多少条」。
2. 素材按**文件名顺序**配对：钩子 × 正文 × 结尾的每一种组合循环出现，N 条互不相同；超出组合数上限时会提示。
3. 按需设置：画幅（9:16 / 16:9 / 1:1 / 源比例）、清晰度（1080p / 720p / 480p）、转场类型与时长、标题表（TXT 每行一条，可烧录进画面或作为底部字幕）、BGM 与原声 / 配乐音量，以及变体开关（镜像 / 轻微调色 / 变速）。
4. 点 **预览参数** 看组合方式与参数摘要；点 **生成样例** 先出一条样例视频确认效果，再点 **开始批量混剪**。
5. 每个任务的每条成片都有进度、成功 / 失败状态与可展开的实时日志；支持暂停、继续、停止、重试失败项，完成后可一键打开输出文件夹。常用配置可「保存为模板」。

成片输出在数据目录的 `output/<任务ID>/` 下（绿色包默认为程序目录下的 `data\output\`）。

### 2. 账号（需要发布底座）

1. 在「账号管理」选择平台（抖音 / 小红书 / 视频号，以及备用的快手 / 百家号），填写本地别名（如「主号」「小号 A」），同一平台可以有多个账号。
2. 点 **扫码登录**，界面会显示平台登录二维码；用对应 App 扫码确认，状态变为「有效」即可。登录超时（默认 180 秒）会提示重新发起。
3. 随时点 **检测** 检查登录态是否过期；登录态（Cookie）由 `sau` 保存在本机。可在账号页删除账号时选择同时删除本机 Cookie，或手动清理 `cookies` 目录。

### 3. 成片库 → 发布

1. 在「成片库」勾选一条或多条成片，点 **发布所选**。
2. 为每条成片确认或填写标题、描述、话题标签（标题默认带入标题表对应行），选择一个或多个平台下的多个账号。
3. 可选：填写定时时间 `YYYY-MM-DD HH:MM`（需在当前时间约 2 小时之后、14 天以内；平台不支持定时时界面会明确提示）。
4. 提交后在「发布任务」查看每个账号一条的回执：成功 / 失败及原因、下一步建议、可展开的 `sau` 输出日志；失败或未成功的回执可以 **重试失败**，已成功的不会重复提交。

### 4. 设置与模板

- 「设置」可指定 FFmpeg / FFprobe / 字体文件、登录超时、发布频率上限。发布底座（social-auto-upload）已随包内置并以 `publish-runtime.lock` 锁定版本，**无需也不再支持**在设置里手动填写 sau 命令 / 目录 / Cookie 目录（旧版本 settings.json 里的这三项会被自动迁移并清理，不影响启动）。
- 「关于」页展示项目、署名与风险提示；所有页面底部显示 `brand.json` 中的署名与联系方式。

## 发布底座（vendored social-auto-upload）

混剪功能完全离线可用；**扫码登录、状态检测与发布**由随包交付的发布底座完成。自 Issue 07 起，MixFleet 把 [social-auto-upload](https://github.com/dreammis/social-auto-upload)（MIT）以固定 commit **vendor 进仓库**（`third_party/social-auto-upload/`，附上游 LICENSE 与来源声明，见其 `VENDOR.md`），安装器 / 绿色包统一交付到 `runtime/sau/`，依赖锁定在 `patchright==1.58.2`。干净机器（PATH 里没有 `sau`、不做任何手动配置）装好后即可直接扫码登录并发布。

- **版本锁定**：仓库根目录的 [`publish-runtime.lock`](./publish-runtime.lock) 记录 sau commit、patchright 版本、浏览器基线（chromium revision `1208` / 版本 `145.0.7632.6`）与五平台启动方式基线；启动预检会把实际安装与锁文件比对，不一致会在「设置 → 工具检测」显示。
- **解析顺序**（`mixfleet/publish/sau.py`）：环境变量 `MIXFLEET_SAU` / `MIXFLEET_SAU_COOKIES_DIR`（仅开发与测试注入用）→ 内置布局 `runtime/python` + `runtime/sau/sau_cli.py` → 仓库内 vendored 源码 → PATH 上的 `sau`（兼容旧开发机）→ 旧 settings.json 迁移出的命令（只读兜底，保存设置时从文件清除）。
- **Cookie 保存位置**：新安装写到数据目录 `<data>/sau/cookies/`；旧绿色包的 `runtime/sau/cookies`、`runtime/python/cookies` 等位置仍在搜索范围内，升级不会丢失登录态。

调用约定（与 `sau` CLI 一致，也是锁文件中五平台基线的来源）：

| 动作 | 命令 |
| --- | --- |
| 扫码登录 | `<platform> login --account <sau账号名>` |
| 状态检测 | `<platform> check --account <sau账号名>` |
| 上传视频 | `<platform> upload-video --account <sau账号名> --file <成片路径> --title <标题> --desc <描述> --tags <逗号分隔标签> [--schedule "YYYY-MM-DD HH:MM"]` |

- `sau账号名` 为「别名-账号ID后4位」，重命名别名不会让已登录的 Cookie 失效；Cookie 文件名为 `<platform>_<sau账号名>.json`。
- 扫码登录需要 `sau` 使用的浏览器。**安装包版默认不内置浏览器**：`runtime/chromium/chromium-1208/chrome-win64/chrome.exe` 是 MixFleet 的 `pwshim`，把 patchright `channel="chromium"` 的启动（含 `--remote-debugging-pipe` 的 stdio 句柄）原样转发给本机已安装的 Chrome（优先）或 Edge，登录窗口就是系统浏览器；可用环境变量 `MIXFLEET_SYSTEM_BROWSER=<chrome.exe/msedge.exe 完整路径>` 指定具体浏览器。绿色包仍内嵌 Chromium 并把 `PLAYWRIGHT_BROWSERS_PATH` 指向 `runtime/chromium`；若安装包需要离线自包含（不依赖系统浏览器），构建时加 `--bundle-chromium` 把真实浏览器打到同一布局。
- 不同平台的定时与字段限制不一致时，界面会直接禁用或提示，而不是静默失败：

| 平台 | 角色 | 定时 | 备注 |
| --- | --- | --- | --- |
| 抖音 | 首版 | 支持 | 视频定时发布 |
| 小红书 | 首版 | 支持 | 标题最多 20 字，话题最多 10 个 |
| 视频号 | 首版 | 支持 | 入口异常时可改用快手 / 百家号 |
| 快手 | 备用 | 支持 | 备用平台 |
| 百家号 | 备用 | **不支持** | 选择定时时会在提交前明确报错 |

- **发布频率保护（默认）**：同一账号两次发布至少间隔 10 分钟、24 小时内最多 5 条（可在设置中调整）。立即发布在创建任务时拦截；定时发布在真正提交前同样检查，超出上限的回执记为已拦截（blocked），不会调用 `sau`。新账号建议从更低频率开始。

## Android 发布适配器（Issue 11，抖音先行）

Android 端不依赖 `sau`/系统浏览器，而是在 `com.mixfleet.probe` 里用 **WebView 加载抖音创作者中心**（桌面 UA + `width=1280` 视口）完成扫码登录、状态检测与发布，再经 JNI 把回执映射进共享发布状态机（`shared-core/src/publish.rs` 的 `run_publish_task`）。

- **防腐层**：所有抖音 URL、DOM 选择器、注入脚本与失败文案都在 `shared-core/android/java/com/mixfleet/probe/publish/DouyinWebAcl.java`；页面改版只需改这一个文件。
- **组合根**：`PublishCompositionRoot.defaults()` 给抖音装 `douyin-webview`；`withOpenApiOverride("douyin")` 可换成官方开放接口占位适配器 `douyin-openapi`（`DouyinOpenApiPublishAdapter`，未配置凭证时返回失败的 `openapi_not_configured` 回执）。同一核心 `publishRunTask` 只换组合根即可切换，不改核心。
- **构建**：`pwsh -NoProfile -File shared-core/android/build-apk.ps1 -Abi arm64-v8a [-SkipCargo]` → `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`，`adb install -r` 安装。
- **入口**：`am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action <login|check|host_publish|retry|settings|selftest>`，结果与指标写到 `/sdcard/Android/data/com.mixfleet.probe/files/publish/`（`*_result.json`、`metrics.jsonl`）。
- **实测与路线对比**：见 [`docs/reports/android-publish-douyin.md`](./docs/reports/android-publish-douyin.md) 与原始证据目录 [`docs/reports/android-publish-douyin/`](./docs/reports/android-publish-douyin/)（真机 3 次成功发布、扫码登录耗时、失败路径与回执样例）。

## 广告位配置（作者替换一次即可）

根目录的 [`brand.json`](./brand.json) 是唯一的广告位配置源，界面页脚、关于页与「联系」文案都读取它：

| 字段 | 用途 |
| --- | --- |
| `project_name` | 项目名（当前：MixFleet） |
| `author_id` | 署名 ID，出厂占位符 `<AUTHOR_ID>` |
| `contact` | 联系方式，出厂占位符 `<CONTACT_PLACEHOLDER>`（闲鱼 / 微信 / GitHub） |
| `contact_label` | 联系方式的说明文字 |
| `tagline` | 一句话副标题 |
| `footer_note` | 页脚补充说明 |
| `about` | 「关于」页正文（支持换行） |

把占位符替换成真实信息、重启工具即生效；发布仓库前请同步替换本 README 末尾的联系方式。绿色包重新打包时会带上修改后的 `brand.json`。

## 桌面窗口壳与浏览器策略（可改默认值）

以下取舍无法由实验替使用者决定，当前以**可改默认值**实现，并明确标注修改入口（均非写死）：

| 取舍 | 当前默认值 | 如何修改 |
| --- | --- | --- |
| ① 是否接受界面依赖系统 WebView2 / Edge 运行时；Win10 缺运行时怎么办 | 默认用原生 WebView2 窗口；缺少运行时默认**静默回退**系统 Edge `--app` 应用窗口（再缺则默认浏览器） | 运行时环境变量 `MIXFLEET_UI_SHELL=webview2\|edge\|chromium\|browser`；`MIXFLEET_WEBVIEW2_MISSING=fallback\|prompt`（`prompt` 会弹窗提示 WebView2 安装地址后再回退 Edge） |
| ② 包体大小与离线自包含哪个优先 | 默认**系统浏览器转发（system-browser-shim）**：不打包 Chromium，`runtime/chromium/chromium-1208/chrome-win64/chrome.exe` 是约 2 MB 的 `pwshim`，安装包约 **172 MB**（实测 171.7 MiB），但包含完整 sau 运行依赖与共享核心 DLL；首次扫码登录或点击「重新检测工具」时自动预检系统浏览器 | 构建时加 `--bundle-chromium`（或 `MIXFLEET_BUNDLE_CHROMIUM=1`）打入锁定的 Chromium rev1208（145.0.7632.6，与 patchright 1.58.2 基线一致）做离线自包含，安装包约 330 MB 以上，超过 250 MiB 硬校验需同时加 `--allow-oversize` 放行 |
| ③ 发布浏览器选择策略 | 默认解析顺序：**系统 Chrome → 系统 Edge**（默认布局下 `runtime/chromium/.../chrome.exe` 是 `pwshim` 转发垫片；`--bundle-chromium` 布局才走内置 Chromium rev1208），由浏览器解析器在扫码登录前自动预检（版本/指纹/扫码页探针），结果缓存于数据目录 `browser-resolution.json`，诊断日志 `browser-resolution.log`；缓存损坏会自动重建，浏览器缺失或探针全失败时给出修复提示 | `MIXFLEET_SAU_BROWSER=<chrome.exe 或 msedge.exe 完整路径>` 指定发布用浏览器；工具页「重新检测工具」强制重新预检（`POST /api/tools/recheck`） |
| ④ 新窗口壳的标题、图标与品牌文案 | 标题取自 `brand.json` 的 `project_name — tagline`（当前 `MixFleet — 批量混剪 × 多平台多账号发布`）；图标 `packaging/assets/mixfleet.ico`（`make_icon.py` 生成）；任务栏 AUMID `MixFleet.Desktop.1`；窗口类 `webview` | `MIXFLEET_WINDOW_TITLE` 覆盖标题；`MIXFLEET_APP_USER_MODEL_ID` 覆盖 AUMID；修改 `brand.json` / 替换图标后重新构建安装包 |

补充开关：`MIXFLEET_WEBVIEW2_BROWSER_ARGS`（或标准变量 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`）可给 WebView2 追加浏览器参数；自动化沙箱环境会用 `--no-sandbox`，正常桌面启动保持 WebView2 默认沙箱。`MIXFLEET_EDGE` 可指定系统 Edge 路径。

## 合规边界（请先读）

- 仅用于**自有内容**（自己拍摄、制作或已获授权）的批量生产与分发；请遵守各平台服务条款与当地法律法规。
- 本工具**不提供**去水印、去 AI 标识、「去重 / 过原创 / 过查重」或任何对抗平台检测的功能，也不写相关承诺。
- 自动化发布存在账号风险（登录态过期、二次验证、限流、封禁），并可能触发平台风控；发布频率默认保守，但后果由使用者自行承担。
- 素材、成片、Cookie 与任务记录只保存在本机数据目录，不会上传到作者服务器。

## 数据目录

- **安装包版**：固定为 `%LOCALAPPDATA%\MixFleet`，与安装位置无关，非管理员也可写。
- **绿色包 / 源码运行**：默认是程序目录下的 `data/`（可用 `--data-dir` 或 `MIXFLEET_DATA_DIR` 修改）。

目录内容：

- `state.json`：混剪任务、发布任务与回执、账号、模板、样例（原子写入，重开可读；运行中的任务在下次启动时标记为「已中断」并可重试，排队中的任务会自动继续）。
- `settings.json`：设置。
- `output/<任务ID>/`：成片；`previews/`：样例；`work/`：渲染临时文件（完成后自动清理）。
- `webview2-profile/`：原生 WebView2 窗口的用户数据（界面缓存与本地存储）。
- `chromium-profile/`、`edge-profile/`：仅在回退到随包 Chromium / 系统 Edge 应用窗口模式时创建，保存该窗口壳的浏览器资料。
- `logs/launcher.log`、`logs/app.log`：安装包版启动器与后台服务日志（超过 5 MB 自动轮转一份 `.1`）。
- `runtime.json`：安装包版运行期间记录实际端口、进程号、`ui_shell`、`window_title` 与 `app_user_model_id`，退出时删除。

启动器还支持 `MixFleet.exe --quit`（通知正在运行的实例干净退出）与 `MixFleet.exe --no-window`（只起服务不开窗口，排查/自动化用）。

## 项目结构

```
app.py                  启动器（本地 HTTP 服务 + 打开界面；--ready-file 供桌面启动器读取端口）
start.bat               Windows 一键启动（绿色包内置 Python，源码模式回退到系统 Python）
brand.json              单一广告位 / 署名配置
mixfleet/
  core.py               任务队列、混剪任务、模板、库、状态恢复
  publishing.py         发布任务、频率保护、回执与重试
  accounts.py           账号别名、扫码登录、状态检测
  ports.py              平台无关端口定义（时钟/打开目录/探测/渲染/字体/发布引擎/存储/设置/通知）
  contracts/            共享契约纯逻辑（状态机、迁移包排除策略、轻量 JSON Schema 校验器）
  adapters/             桌面适配器（desktop.py）与确定性假适配器（fake.py）
  seams/                桌面 legacy 接缝门面（混剪/发布/发布流程/sau/设置/恢复）
  publish/              平台适配器（platforms.py）、sau 调用（sau.py）与发布运行时锁预检（runtime_lock.py）
  pipeline/             配置校验与组合规划、探测、FFmpeg 参数生成与执行
  server.py             仅监听 127.0.0.1 的本地 HTTP API + 静态前端（校验 Host / Origin / Sec-Fetch-Site）
  web/                  内置界面（原生 HTML / CSS / JS，无外部资源）
contracts/              平台无关契约资产（schema/、cases/、golden/、tools/、能力矩阵、桌面逻辑白名单）
publish-runtime.lock    发布运行时锁：sau commit、patchright 版本、浏览器基线与五平台启动方式基线（启动预检比对）
third_party/            vendored 上游源码（social-auto-upload 固定 commit + VENDOR.md 来源声明，不修改上游文件）
docs/contracts/         契约说明（状态机、混剪与渲染、发布与账号、存储 schema v1、迁移包）
docs/architecture/      架构文档（能力矩阵、端口与适配器、legacy 符合性与缺口）
packaging/
  build_portable.py     绿色包构建脚本（zip）
  build_installer.py    安装包构建脚本（Go 启动器 + Inno Setup）
  launcher/             Go 桌面启动器源码（原生 WebView2 窗口壳 / 回退系统 Edge 或随包 Chromium 应用窗口、单实例激活、Job Object 回收、数据迁移）
  pwshim/               Go 浏览器转发垫片（把 social-auto-upload 的 Playwright 启动转发给系统 Chrome / Edge）
  installer/MixFleet.iss  Inno Setup 安装/卸载脚本
  assets/mixfleet.ico   应用图标（由 make_icon.py 生成）
  make_icon.py          纯标准库图标生成脚本
  acceptance.ps1        端到端验收脚本（静默安装→启动→混剪→退出→升级→卸载）
  security_probe.py     本地 API 暴露面探针（跨源 / DNS 重绑定）
docs/demo.mp4           演示录屏（约 70 秒）
tests/                  后端测试（含 HTTP 边界测试）+ 前端冒烟 + 录屏脚本
```

## 开发与测试

```bat
rem 全部后端测试（共 78 条：既有接缝 1-3 + HTTP 边界 28 条，新增契约用例/黄金基线/架构适应度/端口假适配器 50 条；不触网）
rem 需要 FFmpeg/FFprobe：可用 MIXFLEET_TEST_FFMPEG / MIXFLEET_TEST_FFPROBE 指定，或放在 runtime\ffmpeg\bin、build\installer\stage\runtime\ffmpeg\bin 或 PATH
set MIXFLEET_TEST_FFMPEG=<ffmpeg.exe 完整路径>
set MIXFLEET_TEST_FFPROBE=<ffprobe.exe 完整路径>
python -m unittest discover -s tests -p "test_*.py" -v

rem 契约与黄金基线工具（在仓库根目录执行）
python contracts\tools\render_capability_matrix.py --check   rem 校验能力矩阵 Markdown 与 JSON 同步
python contracts\tools\generate_runtime_lock.py --check      rem 校验 publish-runtime.lock 与代码/厂商标记同步
python contracts\tools\generate_golden.py --check            rem 复核计划/渲染规格/成片基线可重复生成
python contracts\tools\generate_golden.py --write            rem 重新生成 contracts\golden\*

rem 可选：前端冒烟（需 Node 与 Chrome，用假 sau 走通 混剪→成片库→发布→账号→设置→关于）
node tests/ui_smoke.mjs http://127.0.0.1:8765 9333 runtime/ui_shots <项目根目录绝对路径>

rem 可选：重录演示录屏（CDP 截屏 → runtime/demo_rec/sampled/*.jpg，再用 FFmpeg 合成 mp4）
node tests/record_demo.mjs http://127.0.0.1:8765 9333 runtime/demo_rec <项目根目录绝对路径> 10
```

- 接缝 1 `tests/test_mix_pipeline.py`：混剪入口 → 成片（数量、命名、分辨率、时长、音轨、标题位置、失败清理）。
- 接缝 2 `tests/test_publish_adapter.py`：记录型假 `sau` → 登录 / 检测 / 上传参数 / 定时 / 平台限制 / 重试 / 频率保护 / 回执持久化。
- 接缝 3 `tests/test_queue_persistence.py`：队列与状态持久化（重开可读、排队任务续跑、运行中任务中断恢复、暂停 / 停止 / 重试）。
- 边界 `tests/test_server_security.py`：HTTP 仅接受本机 Host/Origin（拒绝 DNS 重绑定与跨源请求）、非 JSON 写请求、带每会话令牌的 `/api/shutdown`。
- 契约用例 `tests/test_contract_cases.py`：经 `mixfleet/seams/*` 门面执行 `contracts/cases/*.json`（计划、渲染规格、设置、发布规则、sau 映射、状态机/恢复、迁移包排除与投影），输出再过 JSON Schema。
- 黄金基线 `tests/test_golden_baseline.py`：校验 `contracts/golden/*`（计划、渲染规格、成片 ffprobe 参数与 2 帧 16×16 灰度采样），并真实重渲染按容差比对。
- 架构适应度 `tests/test_architecture_fitness.py`：共享核心不得出现 Windows/进程/OS 平台标记（只允许白名单适配器）；契约用例/基线/JSON Schema 不含平台专用字面量；能力矩阵覆盖必选项且 Markdown 同步。
- 端口与假适配器 `tests/test_ports_and_fakes.py`：全部端口与桌面/假适配器协议一致、桌面 `sau` 引擎状态映射、注入 `FolderOpenerPort` 后 `AppCore.open_task_folder` 不再直接调用系统 API。
- 发布运行时锁 `tests/test_runtime_lock.py`：锁文件过 schema 且与代码基线/厂商 commit 一致；干净机器（PATH 无 sau、无手动配置）解析出 bundled/vendored 引擎；旧 settings.json 的 sau_* 三项无损迁移并在保存时清理；conf.py 懒生成与 Cookie 落点。
- 验收（需真机网络与人工扫码）：干净机器安装后抖音扫码登录出现二维码并持久化会话（对应 issue 07 验收项）。
- 测试素材与临时数据均建在系统临时目录，结束后清理；不会读取你的真实账号或 Cookie。

### 构建安装包（Go 启动器 + Inno Setup）

构建脚本只用 Python 标准库；需要本机有 Go 1.21+ 与 Inno Setup 6/7（以及 `goversioninfo` 用于写入 exe 版本信息/图标/manifest）：

```bat
python packaging/build_installer.py ^
  --go D:\tools\go\bin\go.exe ^
  --goversioninfo D:\tools\gobin\goversioninfo.exe ^
  --iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" ^
  --python-embed D:\build\python-3.12-embed ^
  --ffmpeg-bin D:\build\ffmpeg\bin
```

默认构建**不打包浏览器**（只编译约 2 MB 的 `pwshim` 到 `runtime/chromium/chromium-1208/chrome-win64/chrome.exe`），同时复制共享核心 `shared-core\target\release\mixfleet_core.dll` 到 `runtime\core\` 并装入 sau 完整运行依赖（`patchright`、`opencv-python-headless`、`tinycss2`、`segno` 等），产物约 172 MB（171.7 MiB，stage 约 700 MB）；需要离线自带浏览器时加 `--bundle-chromium` 并传 `--chromium-dir D:\build\chrome-win64`（或设置环境变量 `MIXFLEET_BUNDLE_CHROMIUM=1` / `MIXFLEET_CHROMIUM_DIR`，此时安装包约 330 MB 以上，需 `--allow-oversize`）。脚本支持 `--work-dir <目录>` 把 stage 与中间产物放到其他磁盘（默认 `build\installer`），`--shared-core-dll` / `MIXFLEET_CORE_DLL` 可指定共享核心 DLL 路径。

产物为 `dist\MixFleet-<version>-win64-setup.exe` 与同名 `.sha256`；脚本会先组装 stage 并跑一次无窗口冒烟（启动 → `/api/health` → 自带 FFmpeg/FFprobe → `--quit`）后再编译安装包。输入目录默认探测路径与绿色包脚本一致。

### 验收脚本（干净 Windows 沙箱）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\acceptance.ps1 -Installer dist\MixFleet-1.0.0-win64-setup.exe -ResultJson acceptance-result.json
```

脚本在没有任何 Python / FFmpeg / Chrome 的干净用户环境里按真实默认路径执行：静默按用户安装（`%LOCALAPPDATA%\Programs\MixFleet`）→ 启动并检查 `/api/health`、监听地址、自带 FFmpeg，以及**窗口身份**（WebView2 壳、窗口类 `webview`、标题/图标/AUMID、无 Chrome for Testing 子进程、WebView2 运行时进程、单实例二次启动激活、首窗截图与哈希）→ 调 API 跑一次 2 条样例混剪 → `--quit` 后确认无残留进程（含 WebView2 子进程）→ 静默覆盖安装并确认任务/成片仍在 → 静默卸载并确认程序已移除、用户数据默认保留。首启截图保存为结果 JSON 同目录的 `first_window.png`，其 SHA-256 写入结果 JSON。每步输出 `[PASS]/[FAIL]`，全部通过时退出码为 0。

> 验收会按当前用户安装/卸载（会覆盖同 AppId 的卸载注册项与同名快捷方式）。如果在已有真实安装的机器上跑，请先备份卸载注册表项和快捷方式，或改用干净测试用户/沙箱后再运行。

本地 API 暴露面可用 `python packaging\security_probe.py --root <程序目录> --out probe.json` 复测（会真实启动一次服务并用本机 Chrome 模拟 DNS 重绑定访问）。

### 重新打包绿色包

打包脚本只使用 Python 标准库，需要三样本机构建输入（均可通过参数或环境变量指定）：

```bat
python packaging/build_portable.py ^
  --python-embed D:\build\python-3.12-embed ^
  --ffmpeg-bin D:\build\ffmpeg\bin ^
  --chromium-dir D:\build\chrome-win64
```

- `--python-embed`：Python 3.12 embeddable 包解压目录（默认探测 `runtime\python-embed`、`D:\MixFleetDev\py312\embed` 等）。
- `--ffmpeg-bin`：含 `ffmpeg.exe`、`ffprobe.exe` 的目录（默认 `runtime\ffmpeg\bin`）。
- `--chromium-dir`：Chrome for Testing / Chromium 的 `chrome-win64` 目录（默认探测 `runtime\chromium-src`、`D:\MixFleetDev\chromium\chrome-win64`）。
- 产物在 `dist\MixFleet-<version>-win64\` 与同名 `.zip`；脚本会改写内嵌 Python 的 `._pth`、检查 `brand.json`，并用内嵌运行时拉起一次服务做健康检查与 FFmpeg / FFprobe 探测后才打包。

## 许可与致谢

- 本项目：MIT，见 [LICENSE](./LICENSE) 与 [NOTICE.md](./NOTICE.md)。
- 发布底座：[`social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）。
- 混剪模板思路参考：[`kk-mix`](https://github.com/jaikydota/kk-mix)（MIT）；本项目未嵌入其 Qt 界面或代码，仅按其验证过的模板思路直接生成并执行 FFmpeg / FFprobe 命令。
- 媒体处理：FFmpeg（随包附带其许可声明）；绿色包另含 Python（PSF License）与 Chromium（BSD 风格许可），详见 [NOTICE.md](./NOTICE.md)。
- 桌面窗口壳：Microsoft Edge WebView2 运行时（使用本机已安装的运行时，不随包分发）；启动器内嵌 Microsoft WebView2 SDK 的 `WebView2Loader.dll` 与 [`go-webview2`](https://github.com/jchv/go-webview2)（MIT），详见 [NOTICE.md](./NOTICE.md)。

## 定制 / 二次开发

- 联系：`<CONTACT_PLACEHOLDER>`（闲鱼 / 微信 / GitHub）
- 作者：`<AUTHOR_ID>`
