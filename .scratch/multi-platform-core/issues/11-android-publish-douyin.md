# 11: Android 发布适配器：抖音扫码登录与发布

**What to build:** Android 发布端口的本地适配器（抖音先行）：先用小原型对比可行本地自动化路线（无障碍服务 / WebView 自动化 / 其他），用真机与真实测试账号完成扫码登录并发布 1 条已渲染成片，回执映射到共享发布状态机。适配器经组合根可插拔，保留开放接口/官方 API 替换接口并把平台页面细节关进防腐层；记录二维码耗时、发布耗时、成功率与失败路径。

**Blocked by:** #06 共享核心 v1（选定技术栈）、#10 Android 渲染竖切：FFmpeg + JNI

**Status:** done（见 `docs/reports/android-publish-douyin.md`）

- [x] 真机 + 测试账号完成抖音扫码登录，会话持久化；成功发布 1 条已渲染成片并产出共享契约回执
- [x] 适配器可通过组合根替换而不改核心；预留并验证开放接口适配器接口
- [x] 路线对比记录（所需权限、能力覆盖、失效模式、Play 政策影响），给出选定路线与理由
- [x] 超时、登录失效、页面改版等失败路径返回可行动状态，不无限等待
- [x] 至少 3 次真实运行的扫码耗时、发布耗时与成功率有记录

## 实现与验证摘要

- 代码：`shared-core/src/publish.rs`（账户状态/登录失效置 expired/host 引擎编排）、`shared-core/src/jni_bridge.rs`（`JavaPublishEngine` + 4 个 JNI 入口）、`shared-core/android/java/com/mixfleet/probe/publish/*`（`DouyinWebAcl` 防腐层、`DouyinWebPublishAdapter`、`DouyinOpenApiPublishAdapter`、`PublishCompositionRoot`、`WebSession`、`PublishWebActivity`、`PublishKeepAliveService`、`PublishFileProvider`）、`shared-core/android/build-apk.ps1`、`shared-core/tests/publish_host_contract.rs`（5 个契约测试，全量 `cargo test --offline --release` 通过）。
- 真机（Redmi K70 / HyperOS，包 `com.mixfleet.probe`）：扫码登录成功并跨进程重启保持有效（`check` valid）；WebView 适配器真实发布 3 次成功（`pub_0004` / `pub_0006` / `pub_0007` 重试），内容管理页「作品 (3)」可见；组合根替换自检 `selftest.passed=true`。
- 失败路径实测：`publish_login_expired`、`check` expired、`rate_limited`、`upload_rejected`（无效成片）、`video_missing`、`publish_unfinished`（硬截止）、`page_changed`（上传入口缺失）、`openapi_not_configured`；`submit_timeout → outcome_unknown=true` 由单测覆盖。
- 原始证据：`docs/reports/android-publish-douyin/`（`metrics.jsonl`、`state.json`、`task-log.v1.jsonl`、`*_result.json`、截图）。
