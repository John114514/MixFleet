# Android 发布适配器（Issue 11）：抖音扫码登录与真机发布实测报告

> 验收项：真机 + 测试账号扫码登录并发布成片、回执映射共享状态机；适配器经组合根可插拔、预留官方 OpenAPI 替换接口、平台细节关进防腐层；记录二维码耗时、发布耗时、成功率与失败路径。
> 原始证据：`docs/reports/android-publish-douyin/`（`metrics.jsonl`、`state.json`、`task-log.v1.jsonl`、`*_result.json`、截图）。

## 1. 结论

- **选定路线：WebView 加载抖音创作者中心（`douyin-webview` 适配器）**，在真机 Redmi K70（`houji`，Android 17 / HyperOS，1200×2670，WebView 引擎 Chrome/150.0.7871.181）上用测试账号「测试号」（`acc_0001`）完成真实扫码登录、会话持久化与 **3 次真实发布成功**，创作者中心「内容管理」显示「作品 (3)」。
- 适配器经组合根 `PublishCompositionRoot` 装配：默认 `douyin-webview`；`withOpenApiOverride("douyin")` 换成官方开放接口占位适配器 `douyin-openapi`。真机 `selftest` 验证同一核心 `publishRunTask` 只换组合根即产出 `openapi_not_configured` 失败回执（`passed=true`）。
- 所有抖音页面细节（URL、选择器、注入脚本、失败文案）集中在 `DouyinWebAcl.java` 单一防腐层。
- 失败路径在真机实测 8 类（登录失效、会话过期、限流、无效成片、成片缺失、硬截止超时、页面改版、开放接口未配置），全部在有限时间内返回带 `message + hint` 的可行动回执/错误；`submit_timeout → outcome_unknown=true` 由 Rust 契约测试覆盖。

## 2. 路线对比（小原型结论）

| 路线 | 所需权限 | 能力覆盖 | 失效模式 | Play 政策影响 | 结论 |
| --- | --- | --- | --- | --- | --- |
| **WebView 加载创作者中心（选定）** | 仅 `INTERNET`（+ 可选 `ACCESS_NETWORK_STATE`、前台服务 dataSync 通知用于发布保活） | 扫码登录、Cookie 会话持久化、状态检测、上传成片、标题/描述/标签、提交并判定成功跳转（`/creator-micro/content/manage`）；不支持定时/可见性（ACL 标注 `schedule=false`、`private_visibility=false`） | 页面改版（选择器失效→`page_changed`）；会话过期（缺 `sessionid` 或登录墙→`login_expired` 并置账号 expired）；JS `input.click()` 无用户激活导致文件选择被拦截（已用合成触摸 tap 解决）；切后台被 HyperOS 杀进程（已用前台服务+相册二维码保活）；平台拒收成片（回到上传页→`upload_rejected`） | 无敏感权限、不滥用无障碍 API，属对平台网页的自动化操作；风险低于无障碍，仍需遵守平台规则且可能触发风控 | **选定**：唯一能在真机端到端自动完成扫码登录→发布→回执的本地路线 |
| 无障碍服务（AccessibilityService） | `BIND_ACCESSIBILITY_SERVICE` + 通知/悬浮窗 | 理论上可操作抖音 App，但 App 登录为一键/短信登录而非扫码，自动化登录与风控交互复杂 | 本机 HyperOS 对第三方无障碍限制严格（默认关闭/易被系统停用）；App 控件改版即失效；登录一步无法闭环 | 高：Google Play 明确限制无障碍 API 用于非辅助用途，需申报审核，存在下架风险 | 否决 |
| 分享 Intent（`ACTION_SEND` 视频到抖音） | 无需额外权限 | 只能拉起 App 并带入视频，标题/描述/发布/登录均需用户手动操作，拿不到提交结果回执 | 需要用户在抖音 App 内手动完成发布，无法判定成功/失败 | 低 | 仅可作人工兜底，不满足「自动发布 + 回执映射」 |
| 官方开放平台 OpenAPI | 企业/开发者应用凭证（`client_key`、`client_secret`、OAuth `access_token`、`scope:video.create`） | 合规稳定、可定时、可替换；但个人测试号无法取得凭证 | 凭证缺失/授权过期/接口配额 | 无（官方许可） | **保留为替换接口**：`DouyinOpenApiPublishAdapter` 占位 + 组合根覆盖，已实测核心状态机可无缝换用 |

## 3. 架构与改动清单

```
PublishWebActivity（宿主：action=login/check/host_publish/retry/settings/selftest/probe）
  └─ PublishCompositionRoot ──> PublishAdapter 端口（login / check / publish / capabilities / lastDetail）
        ├─ DouyinWebPublishAdapter（douyin-webview）
        │     └─ DouyinWebAcl（防腐层：URL/选择器/JS/失败文案/页面分类）
        │           └─ WebSession（桌面 UA、1280 视口、Cookie 持久化、file chooser 桥、合成触摸 tap）
        └─ DouyinOpenApiPublishAdapter（douyin-openapi，占位：openapi_not_configured）
  └─ PublishEngineBridgeImpl ──> CoreBridge.publishRunTask（JNI）
        └─ shared-core/src/jni_bridge.rs::JavaPublishEngine（实现 PublishEngine）
              └─ shared-core/src/publish.rs::run_publish_task（共享发布状态机、限流、receipt_view、账号状态）
```

- Rust：`shared-core/src/publish.rs` 新增 `ensure_account` / `record_account_status`（valid/expired/error/unknown）/ `looks_like_login_failure`；发布失败且输出含登录词时把账号置 `expired`（§4.2）。`shared-core/src/jni_bridge.rs` 新增 `JavaPublishEngine` 与 `Java_com_mixfleet_probe_CoreBridge_publish{RunTask,RetryTask,UpdateSettings,RecordAccount}`；`publishRunTask` 在核心侧校验账号存在且非 expired（`publish_account_missing` / `publish_login_expired`），返回 `{task_id, task, receipt, account, timings.publish_ms}`。
- Java（`shared-core/android/java/com/mixfleet/probe/publish/`）：`DouyinWebAcl`、`DouyinWebPublishAdapter`、`DouyinOpenApiPublishAdapter`、`PublishAdapter`、`PublishCompositionRoot`、`PublishEngineBridgeImpl`、`WebSession`、`PublishFileProvider`（`content://com.mixfleet.probe.publishfile/file?path=` 供 WebView 上传读 app 私有成片）、`PublishKeepAliveService`（前台保活）、`PublishWebActivity`；`CoreBridge.java` 增 `PublishEngineBridge` 与 4 个 native 声明；`AndroidManifest.xml` 增组件与 `FOREGROUND_SERVICE_DATA_SYNC`/`POST_NOTIFICATIONS` 权限。
- 构建：`shared-core/android/build-apk.ps1 -Abi arm64-v8a [-SkipCargo] [-NoFfmpeg]` → `shared-core/report/mixfleet-core-arm64-v8a-ffmpeg.apk`。
- 测试：`shared-core/tests/publish_host_contract.rs` 5 个契约测试（账号状态往返、host 引擎成功回执、登录失效置 expired + 可行动 hint、ACL 失败文案分类矩阵、receipt_view 字段稳定性）；`cargo test --offline --release` 全部通过。

### 关键真机发现（已固化为实现）

1. **文件选择需要用户激活**：WebView 中 JS 程序化 `input.click()` 触发 Chromium 告警 `File chooser dialog can only be shown with a user activation`，`onShowFileChooser` 不回调。修复：`WebSession.tap(x,y)` 向 WebView 派发合成 `ACTION_DOWN/ACTION_UP`（坐标由 ACL `JS_UPLOAD_TAP_TARGET` 计算并换算 CSS px→view px），页面真实响应后 `onShowFileChooser` 正常回调 `PublishFileProvider` URI。
2. **切后台进程被杀**：扫码需切到抖音 App，HyperOS 会杀掉后台进程导致登录流丢失。修复：`PublishKeepAliveService` 前台服务 + 二维码同时写 MediaStore 相册（`Pictures/MixFleet/douyin_login_qrcode.png`）；模拟切后台 22 秒进程存活验证通过。另 Activity 设 `FLAG_KEEP_SCREEN_ON` + `svc power stayon true`，避免 WebView 休眠暂停。
3. **登录后页面判定**：登录后上传页正文仅 ~274 字符，旧阈值 `body.length>600` 误判为未登录；修复为阈值 120 且 `check` 先看 Cookie 是否含 `sessionid`（无则直接 `expired`），并拒绝「空白加载期」误判 valid。
4. **MIUI 屏蔽 `adb shell input` 注入**：调试期点击只能靠应用内 `dispatchTouchEvent` 合成触摸（即上面第 1 条的机制）。
5. **失败文案与核心分类耦合**：核心 `publish_failure_hint` 按关键词分类（login 词→登录失效；`timeout`→结果未知 `outcome_unknown=true`；含「定时」→定时设置失败；`video|视频`→视频问题）。`publish_unfinished` 初稿文案「限定时间内」含「定时」被子串误命中为定时失败（`pub_0009`），已改为「截止前」并在 `pub_0010` 复测通过；新增 Rust 测试矩阵锁住该耦合。

## 4. 真机实测数据

设备：Redmi K70（`houji`），Android 17 / HyperOS，1200×2670；包 `com.mixfleet.probe`；外部文件目录 `/sdcard/Android/data/com.mixfleet.probe/files/`；测试账号「测试号」（`acc_0001`，platform douyin）。

### 4.1 扫码登录与会话持久化

| 运行 | 时间 | 结果 | 二维码就绪 `qr_ready_ms` | `login_total_ms` | 轮询 `polls` | 二维码刷新 | Cookie（仅名与布尔） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 首次真实扫码登录 | 03:26:51 | success / 账号 valid | **9787**（`qr_png_bytes=2177`，`qr_captured_ms=9792`） | **82411**（`wall_ms=82420`，含用户切 App 扫码确认） | 68 | 0 | 46 个，`sessionid=true`，`sessionid_ss=true` |
| 已登录直通复测 | 03:26:56 | success | — | 2800（`wall_ms=2809`） | 2 | 0 | 47 个 |
| 进程重启后 check | 03:29:41 | valid | — | `check_total_ms=4965` | 5 | — | 47 个 |
| 最终 check（全部实测后） | 03:47:32 | valid，账号仍 valid | — | `check_total_ms=5342` | 6 | — | 45 个 |

- 自动化可控的二维码就绪时间约 **9.8 秒**；登录总耗时主要花在人工扫码（82.4 秒）。
- 会话持久化：杀进程重启后 `check` 直接 valid，无需重新扫码。
- 前置探针已验证：无会话时 `check` 2 ms 返回 `expired`（「未检测到有效的登录会话（缺少 sessionid Cookie），请重新扫码登录。」）。

### 4.2 真实发布（3 次成功）

| # | 核心任务 | 适配器 | 成片 | 标题（ACL 截断 ≤30 字） | `page_load_ms` | `publish_page_ms` | `title_filled_ms` | `upload_ready_ms` | `submit_click_ms` | `submit_confirm_ms` | `total_ms` | `wall_ms` | 回执 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `pub_0004` | douyin-webview | `out/mix_0001/slice_001.mp4`（28,932 B，2s） | MixFleet | 2988 | 3097 | 6740 | 9466 | 9479 | 1197 | 10676 | 10683 | success |
| 2 | `pub_0006` | douyin-webview | 同上 | MixFleet安卓发布验证02 | 2581 | 2741 | 5950 | 8150 | 8185 | 1175 | 9360 | 9373 | success |
| 3 | `pub_0007`（第 2 次尝试，retry） | douyin-webview | 同上 | MixFleet安卓发布验证03 | 2592 | 2724 | 6014 | 8830 | 8862 | 1249 | 10111 | 10118 | success |

- 各阶段含义：`page_load` 打开上传页到出现文件输入；`publish_page` 选片到出现标题输入（编辑页就绪）；`title_filled` 标题/描述/标签写入并经探针回读一致；`upload_ready` 页面出现「重新上传」即上传完成；`submit_click` 点击「发布」；`submit_confirm` 点击到 URL 跳转 `/creator-micro/content/manage`（成功判据）。
- 3 次成功发布均值：`page_load` 2720 ms、`publish_page` 2854 ms、`title_filled` 6235 ms、`upload_ready` 8815 ms、`submit_click` 8864 ms、`submit_confirm` 1207 ms、`total_ms` 10049 ms、`wall_ms` 10058 ms。核心侧 `timings.publish_ms` 与适配器 `total_ms` 差 3–7 ms（JNI 往返）。
- 平台侧核对：03:34 首次发布成功后内容管理显示「作品 (1)」（`manage_after_pub1.png`）；全部完成后显示「作品 (3)」（`manage_after_pub3.png`）。

### 4.3 成功率

| 口径 | 成功 / 总数 | 成功率 | 说明 |
| --- | --- | --- | --- |
| WebView 适配器真实提交（含 1 次故意无效成片） | 3 / 4 | 75% | `pub_0004`✓、`pub_0005`✗（48 B 占位成片被平台退回）、`pub_0006`✓、`pub_0007` 重试✓ |
| 有效成片提交 | 3 / 3 | 100% | 同一成片 `mix_0001/slice_001.mp4` |
| 发布任务最终状态（含失败重试成功） | 3 / 4 | 75% | `pub_0007` 首次 OpenAPI 占位失败→WebView 重试成功，任务计成功 |
| 扫码登录 | 1 / 1（首次）；二次直通 1 / 1 | 100% | 有效登录运行 2 次 |

### 4.4 失败路径（均在有限时间内返回可行动状态）

| 路径 | 任务/入口 | 触发方式（真机） | 结果 | 耗时 | 核心回执 message（节选） | hint |
| --- | --- | --- | --- | --- | --- | --- |
| 登录过期（核心预检） | host_publish（未建任务） | 账号 expired 时发布 | 错误 `publish_login_expired` | 13 ms | 登录已过期，请重新扫码登录后再发布。 | 打开登录页重新扫码，登录成功后再点击发布。 |
| 会话过期（检测） | check | 无 `sessionid` Cookie | `status=expired` | 2 ms | 未检测到有效的登录会话（缺少 sessionid Cookie），请重新扫码登录。 | — |
| 限流 | host_publish（未建任务） | 恢复默认设置后 10 分钟内再发 | 错误 `rate_limited` | 6 ms | 频率保护：账号「测试号」距上次发布不足 10 分钟。 | 请约 19:53 后（约 6 分钟后）再发布该账号；可在「设置」里调整间隔。 |
| 无效成片 | `pub_0005` | 传入 48 B 占位 mp4 | 失败 `upload_rejected` | 17.3 s | 视频文件可能不符合平台要求，发布被拒绝。 upload_rejected: 选择成片后页面回到上传页，平台未受理该视频（格式/大小不符或上传失败），请检查成片后重试。 | 请检查成片格式、时长与大小是否符合平台限制，必要时重新生成后再试。 |
| 成片缺失 | `pub_0008` | `video_path` 不存在 | 失败 `video_missing`（precheck） | 11 ms | 视频文件可能不符合平台要求，发布被拒绝。 video_missing: 找不到成片文件，无法上传。 | 同上 |
| 硬截止超时（提交前） | `pub_0010` | 测试缝 `timeout_ms=4000` | 失败 `publish_unfinished`，`outcome_unknown=false` | 4.86 s | 发布失败，平台未确认受理。 publish_unfinished: 发布流程在截止前未完成（尚未提交发布），请重试。 | 展开日志查看失败原因，修正后点击「重试失败」。 |
| 页面改版/入口缺失 | `pub_0011` | 测试缝 `upload_url` 指向无上传控件的已登录页面 | 失败 `page_changed`，`outcome_unknown=false` | 60.04 s | 发布失败，平台未确认受理。 page_changed: 未找到上传入口（页面可能已改版）。 | 展开日志查看失败原因，修正后点击「重试失败」。 |
| 开放接口未配置（组合根替换） | `pub_0007` 第 1 次尝试 | `route=openapi` | 失败 `openapi_not_configured` | 11 ms | 发布失败，平台未确认受理。 openapi_not_configured: 抖音开放平台 OpenAPI 适配器尚未配置（需要开放平台应用凭证与用户授权）。请改用 WebView 适配器，或完成开放平台接入后重试。 | 展开日志查看失败原因，修正后点击「重试失败」。 |
| 提交后确认超时 | 单测（未真机触发） | `submit_timeout: 点击发布后 60s 未确认结果（timeout）…` | `outcome_unknown=true` | — | 提交超时或网络异常，结果未知。 | 请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」，避免重复发布。 |

补充说明：
- 适配器各阶段均有独立截止（`PAGE_LOAD=60s`、`TITLE_INPUT=120s`、`UPLOAD_COMPLETE=300s`、`SUBMIT=60s`）外加整流程硬截止与 watchdog，不存在无限等待；`verification_required`（短信验证）、`platform_rejected`、`publish_button_disabled`、标题写入失败等分支在适配器内同样有界，本次真机未自然触发。
- 测试缝：`timeout_ms` / `upload_url` 仅由宿主动作写入单次 `test_seams.json`，适配器在 `publish()` 开头读取，运行结束即删除；正常发布路径不带任何测试参数（见 `PublishWebActivity.runHostPublish` 与 `DouyinWebPublishAdapter.applyTestSeams`）。
- 为支持 3 次以上实测，测试窗口内曾用 `action=settings` 临时把 `min_interval_minutes=0`、`max_per_account_per_day=20`；结束后已恢复默认 `10 分钟 / 5 条`。

## 5. 回执样例（共享契约 `publish-receipt.v1` 视图，节选自 `pub_0006`）

```json
{
  "id": "rcpt_001",
  "platform": "douyin",
  "platform_name": "抖音",
  "account_id": "acc_0001",
  "alias": "测试号",
  "status": "success",
  "message": "发布成功，平台已受理。",
  "hint": "",
  "schedule": "",
  "returncode": 0,
  "outcome_unknown": false,
  "attempts": [{
    "started_at": "2026-12-22T19:39:21Z",
    "finished_at": "2026-12-22T19:39:30Z",
    "status": "success",
    "returncode": 0,
    "message": "submitted: WebView 创作者中心已跳转至作品管理页"
  }],
  "started_at": "2026-12-22T19:39:21Z",
  "finished_at": "2026-12-22T19:39:30Z"
}
```

失败回执同样带 `message + hint + outcome_unknown`（见 §4.4）；`pub_0007` 的 `attempts` 数组完整保留「第 1 次 failed(openapi_not_configured) → 第 2 次 success」两条记录，任务最终 `status=completed`。

## 6. 复现命令

```powershell
$adb = 'D:\mf-probe-c-toolchain\sdk\platform-tools\adb.exe'

# 构建与安装
pwsh -NoProfile -File shared-core\android\build-apk.ps1 -Abi arm64-v8a -SkipCargo
& $adb install -r shared-core\report\mixfleet-core-arm64-v8a-ffmpeg.apk

# 扫码登录（二维码同时写入 /sdcard/Android/data/com.mixfleet.probe/files/publish/qrcode.png 与相册 Pictures/MixFleet/）
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action login --es alias "测试号" --el timeout_ms 120000

# 检测会话
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action check --es alias "测试号" --el timeout_ms 30000

# 组合根/开放接口占位自检
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action selftest --es alias "测试号"

# 真实发布（标题等含空格时请勿用 --es 空格分隔值，或改用无空格标题）
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action host_publish --es alias "测试号" --es video_task_id mix_0001 --es video_path "/sdcard/Android/data/com.mixfleet.probe/files/out/mix_0001/slice_001.mp4" --el timeout_ms 420000 --es title "MixFleet安卓发布验证02" --es desc "端到端验证" --es tags "安卓,测试"

# 失败重试（默认组合根=WebView 适配器，复用失败任务的标题/描述/成片）
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action retry --es alias "测试号"

# 以占位 OpenAPI 适配器运行（验证组合根替换）
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action host_publish --es alias "测试号" --es route openapi --es title "MixFleet安卓发布验证03"

# 调整频率设置（patch 需 base64，避免 adb shell 吞引号）
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('{"min_interval_minutes":0,"max_per_account_per_day":20}'))
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action settings --es patch_b64 $b64

# 失败路径冒烟（测试缝：硬截止 4s / 无上传控件页面）
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action host_publish --es alias "测试号" --el timeout_ms 4000 --es title "超时封顶验证"
& $adb shell am start -n com.mixfleet.probe/.publish.PublishWebActivity --es action host_publish --es alias "测试号" --es upload_url "https://creator.douyin.com/creator-micro/content/manage" --es title "页面改版验证"

# 结果与指标
& $adb shell cat /sdcard/Android/data/com.mixfleet.probe/files/publish/host_publish_result.json
& $adb shell cat /sdcard/Android/data/com.mixfleet.probe/files/publish/metrics.jsonl
```

## 7. 已知限制与后续

- **测试账号已有 3 条测试作品**（标题：`MixFleet`、`MixFleet安卓发布验证02`、`MixFleet安卓发布验证03`，均为公开发布，未支持可见性/定时设置）；需要清理可在抖音创作者中心「内容管理」手动删除。
- **定时与可见性未实现**：`DouyinWebAcl` 能力标注 `schedule=false`、`private_visibility=false`，当前走平台默认公开发布；后续可在 ACL 增加相应控件选择器后打开能力位。
- **提交后确认超时（`outcome_unknown=true`）与短信验证码/二次确认弹窗**：分支已实现并有界，但真机未自然触发，仅由 Rust 单测与代码审阅覆盖。
- **限流提示时间格式**：核心现有 `rate_limited` hint 的「请约 HH:MM 后」按 UTC 计算（如 03:47+08 显示 19:53），属共享核心既有行为，本次未改动，建议后续统一成本地时间。
- **`pub_0009` 为文案修正前的旧记录**（`publish_unfinished` 初稿含「限定时间」被核心误判为定时设置失败），已修正为「截止前」并在 `pub_0010` 复测通过，保留旧记录作审计。
- 工作树中仍有多项前序 issue 的未提交改动，本次未做 git 提交。