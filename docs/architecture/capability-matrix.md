# 双端能力矩阵（v1）

> 本文件由 `contracts/capability-matrix.v1.json` 生成，请改 JSON 后重新运行
> `python contracts/tools/render_capability_matrix.py`，不要手改本文件。

能力矩阵把「双端全功能」拆成可验收条目：每个能力逐项标注桌面 / Android 的**现状**与**目标**，
并列出受限原因与验收口径。状态取值：

- **有**（`yes`）：可用且满足验收口径
- **部分**（`partial`）：能力存在但覆盖不全或有已知缺口
- **无**（`no`）：当前未实现
- **受限**（`restricted`）：平台约束下只能以受限方式提供，或必须先获得运行时权限

更新日期：2026-12-22

## 总览

| # | 能力 | 桌面现状 | 桌面目标 | Android 现状 | Android 目标 |
| --- | --- | --- | --- | --- | --- |
| 1 | 导入素材（钩子 / 正文 / 结尾 / BGM）（`import_materials`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 2 | 探测素材（时长 / 分辨率 / 音轨）（`probe_media`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 3 | 混剪计划与参数校验（`mix_plan`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 4 | 渲染成片（转场 / 裁切 / 变体 / BGM 混音 / 标题烧录）（`render_mix`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 5 | 标题 / 字幕与字体解析（`title_font`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 6 | 样例预览（先出 1 条样片）（`preview_sample`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 7 | 账号别名管理与登录态检测（`account_manage`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 8 | 扫码登录（`qr_login`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 9 | 发布视频到平台（`publish_video`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 10 | 定时发布（`schedule_publish`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 受限（`restricted`） |
| 11 | 发布频率保护与风控规则（`rate_limit_risk`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 12 | 任务队列、暂停/停止与失败重试（`task_queue_retry`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 13 | 崩溃 / 强杀恢复（`crash_recovery`） | 部分（`partial`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 14 | 任务通知（`notification`） | 无（`no`） | 部分（`partial`） | 无（`no`） | 有（`yes`） |
| 15 | 设置与混剪模板（`settings_templates`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 16 | 打开输出 / 查看成片（`open_output`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 受限（`restricted`） |
| 17 | 运行环境 / 工具预检（`tool_preflight`） | 有（`yes`） | 有（`yes`） | 无（`no`） | 有（`yes`） |
| 18 | 双端导出 / 导入迁移包（`migration_package`） | 无（`no`） | 有（`yes`） | 无（`no`） | 有（`yes`） |

## 逐项说明

### 1. 导入素材（钩子 / 正文 / 结尾 / BGM）（`import_materials`）

- **桌面现状**：有（`yes`）— 界面填写或选择文件夹路径，按扩展名与自然顺序列出素材（planner.list_media_files）。
- **桌面目标**：有（`yes`）— 保持文件夹选择；源路径经 MaterialSourcePort 抽象，供共享核心消费素材引用列表。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 通过 SAF 文档选择器选择素材，持久化 content URI 读取权限后复制/引用到应用存储。
- **受限原因 / 约束**：
  - `android`：SAF 只返回 content URI 与显示名，没有真实文件系统路径；需要一次性申请并持久化读取权限，且必须先复制到应用私有目录才能稳定交给 FFmpeg 与发布适配器。
- **验收口径**：同一份素材清单（名称、顺序、角色）在两端由契约用例产出相同的计划输入；Android 经 SAF 选中的素材可完成 1 条渲染。

### 2. 探测素材（时长 / 分辨率 / 音轨）（`probe_media`）

- **桌面现状**：有（`yes`）— 调用随包 FFprobe 子进程（probe.probe_media），结果按文件路径缓存。
- **桌面目标**：有（`yes`）— 改为经 MediaProbePort 返回统一 ProbeResult；桌面适配器仍可为 FFprobe CLI。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 随 APK 打包的 FFmpeg/FFprobe 原生库（arm64-v8a）在进程内探测，结果字段与桌面一致。
- **受限原因 / 约束**：
  - `android`：不能依赖系统 FFmpeg 可执行文件或子进程（Android 10+ 限制执行应用可写目录中的可执行文件）；原生库按 ABI 打包，首版只打 arm64-v8a，APK 体积增加。
  - `desktop`：依赖外部 FFmpeg/FFprobe 可执行文件；缺失时需给出可读报错与配置入口。
- **验收口径**：同一素材的 ProbeResult（duration/width/height/has_audio）在两端落在同一契约容差内（时长 ±0.05s，其余精确）。

### 3. 混剪计划与参数校验（`mix_plan`）

- **桌面现状**：有（`yes`）— planner.normalize_config + build_plan 纯函数：自然排序配对、变体轮转、标题循环、警告生成。
- **桌面目标**：有（`yes`）— 逻辑原样进入共享核心；输出符合 mix-plan.v1 契约。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 直接复用共享核心计划逻辑与同一组契约用例。
- **受限原因 / 约束**：
  - `both`：计划只依赖素材名称列表与选项，不读取媒体内容；文件名排序必须使用自然排序且大小写不敏感，两端一致。
- **验收口径**：contracts/cases/plan.cases.json 在桌面（经 legacy seam）与 Android 实现上逐字段一致；contracts/golden/mix_plan.golden.json 可由脚本重复生成。

### 4. 渲染成片（转场 / 裁切 / 变体 / BGM 混音 / 标题烧录）（`render_mix`）

- **桌面现状**：有（`yes`）— builder.build_render_spec 生成 FFmpeg 滤镜图，runner 以子进程执行（libx264 veryfast crf21 + aac 160k/48k/stereo，30fps）。
- **桌面目标**：有（`yes`）— 滤镜图、编码参数与成片结构进入 render-spec.v1 契约；桌面走 RenderPort 的 FFmpeg CLI 适配器。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— NDK/JNI 嵌入 FFmpeg 原生库，使用与桌面一致的 libx264 + aac 参数和等价滤镜图；在进程内执行并上报进度/取消。
- **受限原因 / 约束**：
  - `android`：无子进程可用，需 JNI 封装；长耗时渲染必须在 Foreground Service 中运行并显示常驻通知；受 CPU/发热/电池限制，硬件编码在 #19 数据达标前不作为默认。
  - `desktop`：FFmpeg 路径随安装方式不同（内嵌/绿色包/系统 PATH），需要预检与明确降级提示。
- **验收口径**：桌面与 Android 用同一黄金素材与配置渲染的成片，在 ffprobe 结构（宽高、帧率、编码、音频流）上精确一致，时长 ±0.15s、帧灰度平均绝对差 ≤10、离群像素比例 ≤0.12；桌面黄金基线可由脚本重复生成。

### 5. 标题 / 字幕与字体解析（`title_font`）

- **桌面现状**：有（`yes`）— 标题换行后经 drawtext 烧录；字体按「设置 font_path → 环境变量 → Windows/Linux/macOS 候选路径」解析。
- **桌面目标**：有（`yes`）— 字体解析退到 FontLocatorPort 后，候选路径属于桌面适配器；契约只要求给定 fontfile 的渲染结果一致。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 随 APK 内置一份 CJK 字体资产（如思源黑体子集），渲染前释放到应用存储后传给 FFmpeg，不依赖系统字体。
- **受限原因 / 约束**：
  - `android`：Android 系统字体路径与文件名随厂商/版本变化，不能写死 /system/fonts 路径；内置字体会增加 APK 体积并需附字体许可。
  - `desktop`：Windows 字体目录（C:/Windows/Fonts）与字体文件名是平台专用知识，必须留在桌面适配器。
- **验收口径**：标题换行与绘制参数在两端由同一 render-spec 用例校验；缺少字体时返回可行动错误「找不到可用的中文字体」而不是崩溃。

### 6. 样例预览（先出 1 条样片）（`preview_sample`）

- **桌面现状**：有（`yes`）— create_preview 生成样例视频（previews/<id>/preview.mp4），界面内视频预览，保留最近 10 条。
- **桌面目标**：有（`yes`）— 复用 RenderPort 与预览任务状态机；预览产物路径经输出适配器暴露。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 生成样例到应用缓存目录并用系统播放器 SurfaceView/ExoPlayer 内嵌播放。
- **受限原因 / 约束**：
  - `android`：需要可解码 H.264/AAC 的播放组件与缓存目录清理策略；预览不是发布任务，不写入发布回执。
- **验收口径**：样例任务状态机合法（queued→running→ready/failed），失败不留下半成品文件；两端样例渲染复用同一 render-spec 契约。

### 7. 账号别名管理与登录态检测（`account_manage`）

- **桌面现状**：有（`yes`）— 账号别名唯一、sau_account 稳定（别名-随机4位）；check 调用 sau 解析 valid/invalid，Cookie 由 sau 保存在本机。
- **桌面目标**：有（`yes`）— 账号元数据进入 schema v1（不含 Cookie 字段）；登录态检测走 PublishPort 的 check 结果枚举。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 账号别名与状态存应用私有数据库，会话 Cookie 只存应用私有存储（EncryptedSharedPreferences/应用沙箱），不进迁移包。
- **受限原因 / 约束**：
  - `both`：同一平台别名唯一且不区分大小写；别名不能含路径分隔符等特殊字符；登录态可能随时过期，发布前以检测结果为准。
  - `android`：会话存储依赖具体发布适配器路线（WebView/无障碍），无论哪条路线都不得写入导出数据或日志。
- **验收口径**：同一组别名/发布字段/定时校验用例在两端返回相同错误与提示；账号对外视图永远不包含 Cookie 内容或二维码路径以外的凭据。

### 8. 扫码登录（`qr_login`）

- **桌面现状**：有（`yes`）— 调用 sau <platform> login --account X，轮询 cookies 目录中的二维码 PNG 展示到界面，默认 180 秒超时，可取消。
- **桌面目标**：有（`yes`）— 保持扫码体验；sau 封装、二维码文件约定与登录态保存全部收在桌面 PublishPort 适配器 / 防腐层后（见 #07）。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 本地发布适配器在应用内完成扫码登录（路线在 #11 以真机对比后确定），会话持久化到应用私有存储。
- **受限原因 / 约束**：
  - `desktop`：依赖外部浏览器与 sau/patchright；浏览器版本与平台登录页改版会破坏登录流程，需预检与可行动诊断（见 #08/#09）。
  - `android`：无法依赖桌面浏览器；登录页自动化受平台页面改版、WebView/无障碍能力与权限限制，必须在真机实测成功率。
  - `both`：登录态（Cookie / storage state / 二维码）属于凭据，绝不进入迁移包与导出数据。
- **验收口径**：桌面干净机器完成抖音扫码并保存会话；Android 真机完成抖音扫码；两端登录状态机（running→succeeded/failed/cancelled）与失败提示一致，二维码文件/图片不落入导出清单。

### 9. 发布视频到平台（`publish_video`）

- **桌面现状**：有（`yes`）— 经 PublishPort 封装调用 sau upload-video，提交标题/描述/话题与可选 --schedule；记录每次尝试与回执日志。
- **桌面目标**：有（`yes`）— 回执状态机与重试语义进入共享契约；sau 调用与回执解析留在桌面防腐层（见 #07）。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 本地发布适配器（抖音先行，见 #11）把发布结果映射到同一回执状态机。
- **受限原因 / 约束**：
  - `both`：只允许自有内容；不提供去水印/去 AI 标识/对抗查重；自动化发布存在账号风控与封禁风险，后果由使用者承担。
  - `android`：缺少桌面浏览器与 Playwright 生态，需要另选本地自动化路线并把平台页面细节关进防腐层。
- **验收口径**：同一组发布字段/参数映射/回执状态用例通过；桌面用记录型假 sau 验证参数与回执，Android 真机完成抖音发布 1 条并产出合法回执。

### 10. 定时发布（`schedule_publish`）

- **桌面现状**：有（`yes`）— 支持平台（抖音/小红书/视频号/快手）经 sau --schedule 提交；小红书标题≤20字、话题≤10个；百家号显式拒绝定时。
- **桌面目标**：有（`yes`）— 平台能力表与校验规则（格式 YYYY-MM-DD HH:MM、最早 now+2h、最晚 now+14d、平台不支持则报错）进入共享契约。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：受限（`restricted`）— 校验规则与桌面一致；到点提交由应用本地调度（WorkManager/AlarmManager）或平台后台定时能力承担，受 Doze/电池优化与平台支持限制。
- **受限原因 / 约束**：
  - `both`：各平台定时能力不一致（百家号不支持定时）；定时时间必须可被平台接受，不能静默丢弃定时意图。
  - `android`：系统 Doze/省电策略可能推迟本地定时任务；若目标平台创作者后台支持定时，优先提交给平台侧定时。
- **验收口径**：平台能力矩阵与定时校验用例在两端结果一致（不支持的平台返回明确错误与提示）；桌面已通过假 sau 验证 --schedule 参数透传。

### 11. 发布频率保护与风控规则（`rate_limit_risk`）

- **桌面现状**：有（`yes`）— 同一账号两次发布间隔默认≥10 分钟、24 小时≤5 条；立即发布在创建时拦截（HTTP 409 rate_limited），定时发布在提交前拦截并记为 blocked；界面展示风险提示。
- **桌面目标**：有（`yes`）— 规则（按账号+平台统计非 cancelled 尝试）进入共享核心契约，两端一致。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 与桌面共用同一频率规则与回执 blocked 语义。
- **受限原因 / 约束**：
  - `both`：频率保护只降低触发风控的概率，不保证账号安全；默认值保守且用户可调。
- **验收口径**：contracts/cases/publish.cases.json 的限频与校验用例在两端一致；桌面测试覆盖立即拦截与定时提交前 blocked 且不调用发布适配器。

### 12. 任务队列、暂停/停止与失败重试（`task_queue_retry`）

- **桌面现状**：有（`yes`）— 单机顺序队列；混剪任务与发布任务支持暂停/继续、停止、重试失败项；重试只重跑 failed/cancelled/pending，不重跑 success。
- **桌面目标**：有（`yes`）— 状态机与「幂等步骤只重跑非成功项」语义进入共享契约与任务日志。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 同状态机；单机顺序执行，避免并发驱动多个登录态触发风控。
- **受限原因 / 约束**：
  - `both`：单机低并发是风控策略的一部分；已成功的回执/成片不得被重试重复提交或覆盖。
- **验收口径**：状态迁移表与恢复规则用例通过；两端重试只重跑非成功步骤，发布回执 attempts 追加而不覆盖历史。

### 13. 崩溃 / 强杀恢复（`crash_recovery`）

- **桌面现状**：部分（`partial`）— 重启时 queued 任务自动续跑；running 任务标记 interrupted，running 的成片/发布项标记 failed（发布结果未知并提示先到平台后台确认）；需手动点「重试失败」，尚无追加式任务日志与自动续跑。
- **桌面目标**：有（`yes`）— 共享核心 v1 逐步持久化任务日志；重启后从最近幂等步骤续跑至终态；发布步骤至多一次，结果未知必须人工确认。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 前台服务承载渲染/发布，进程被杀后重开按任务日志从最近幂等步骤续跑；渲染不丢、发布不重复。
- **受限原因 / 约束**：
  - `android`：force-stop 会停止前台服务且不再接收广播，直到用户重新打开应用；切后台/锁屏/Doze 下的保活依赖前台服务与通知权限。
  - `both`：发布提交后若在收到回执前中断，平台是否受理未知：不得自动重试，必须保留「结果未知、先确认再重试」语义。
- **验收口径**：故障注入（强杀/重启）后任务不丢、渲染可续跑至终态、发布同一条成片不重复提交；桌面恢复测试与 Android 真机强杀场景均符合任务日志契约。

### 14. 任务通知（`notification`）

- **桌面现状**：无（`no`）— 仅界面内进度条、任务状态与可展开日志，无系统级通知。
- **桌面目标**：部分（`partial`）— 保持界面内状态为必需；桌面托盘/气泡通知作为可选 NotifierPort 适配器，不阻塞首版出口。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 渲染/发布前台服务常驻通知显示进度；完成/失败发通知；Android 13+ 申请 POST_NOTIFICATIONS，被拒时降级为仅应用内状态。
- **受限原因 / 约束**：
  - `android`：Android 13+ 通知需运行时权限；前台服务必须声明对应类型与通知渠道；用户划掉或强杀后通知需清理，不留残留。
  - `desktop`：桌面没有跨平台统一的通知 API，且原生窗口壳已承担进度展示，系统通知仅作可选增强。
- **验收口径**：NotifierPort 抽象存在且默认适配器可替换为记录型 fake；Android 通知权限被拒/授予两条路径有明确行为并有测试。

### 15. 设置与混剪模板（`settings_templates`）

- **桌面现状**：有（`yes`）— settings.json 读写（数值钳制、忽略未知键、坏文件回退默认值）；混剪模板增删查，模板保存归一化配置与摘要。
- **桌面目标**：有（`yes`）— 设置进入 schema v1（核心 6 项；sau_* 等桌面遗留项在 #07 移除/迁移）；模板进入 schema v1。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 按 schema v1 读写应用私有存储；模板与设置可随迁移包双向往返。
- **受限原因 / 约束**：
  - `desktop`：现有桌面设置包含仅桌面使用的 sau 配置项，属于旧版遗留字段，不出现在共享 SettingsV1 中。
- **验收口径**：settings 契约用例（默认值、部分更新、钳制、未知键、坏文件）在两端一致；v0→v1 迁移在 #06 验证不丢数据。

### 16. 打开输出 / 查看成片（`open_output`）

- **桌面现状**：有（`yes`）— open_task_folder 调用 os.startfile（Windows）/ open（macOS）/ xdg-open（Linux）打开输出文件夹；成片在界面内直接播放。
- **桌面目标**：有（`yes`）— 打开文件夹/文件退到 FolderOpenerPort 桌面适配器；共享核心只返回输出引用。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：受限（`restricted`）— Android 无「打开文件夹」语义：改为应用内播放成片，或经 FileProvider 调用系统播放器/分享单个文件。
- **受限原因 / 约束**：
  - `desktop`：os.startfile、explorer.exe、open、xdg-open 均为平台专用调用，必须隔离在桌面适配器后。
  - `android`：分区存储下应用只能通过 SAF/MediaStore/FileProvider 暴露文件，不能直接给出可浏览的目录路径。
- **验收口径**：AppCore 可通过注入的 FolderOpenerPort 替换打开目录行为（测试用记录型 fake 验证）；契约/共享核心代码不出现 os.startfile、explorer、xdg-open 等调用。

### 17. 运行环境 / 工具预检（`tool_preflight`）

- **桌面现状**：有（`yes`）— 启动与详情页检测 FFmpeg、FFprobe、字体、sau 是否可用并给出路径与修复提示；sau 支持设置/环境变量/内置/PATH 多来源解析。
- **桌面目标**：有（`yes`）— 工具解析退到各端口适配器与桌面组合根；共享核心只接收能力状态。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 启动预检原生库 ABI 可加载、内置字体可用、应用私有存储可写、通知权限状态、发布适配器可用性；不依赖系统 FFmpeg/sau/浏览器。
- **受限原因 / 约束**：
  - `desktop`：FFmpeg/FFprobe 字体与 sau 的解析依赖桌面文件系统路径、PATH、环境变量与平台可执行文件后缀（.exe/.cmd/.bat）。
  - `android`：原生库需与设备 ABI 匹配；缺少通知权限或发布适配器不可用时须结构化降级而不是崩溃。
- **验收口径**：端口能力状态可被 fake 适配器替换做确定性测试；桌面环境检测行为由既有测试/验收覆盖。

### 18. 双端导出 / 导入迁移包（`migration_package`）

- **桌面现状**：无（`no`）— 尚未实现数据导出/导入（界面无入口）。
- **桌面目标**：有（`yes`）— 导出 zip 迁移包（清单含 schema 版本与校验和，内容含任务、成片/媒体引用、设置与发布回执），导入时校验版本与完整性并做确定性冲突处理；明确不含 Cookie/登录态。
- **Android现状**：无（`no`）— 未实现（Android 端尚未开工）。
- **Android目标**：有（`yes`）— 经 SAF 选择导出位置/导入文件，使用与桌面相同的清单与校验规则。
- **受限原因 / 约束**：
  - `both`：登录态、Cookie、浏览器 profile、二维码与账号凭据被导出策略硬性排除；任何包含禁止路径的包在导入时必须拒绝；不得静默覆盖较新任务。
  - `android`：SAF 无固定文件路径，导入导出通过 content URI 流式读写；大视频的复制/校验需前台任务承载。
- **验收口径**：contracts/cases/migration_exclusion.cases.json 全部通过（禁止路径被识别、导出投影剔除 login/cookie/qr 字段与 sau_cookies_dir）；清单通过 migration-manifest.v1 schema 校验。
