# 13: 双端导出/导入迁移包

**What to build:** 定义并实现双端迁移包（zip）：清单含 schema 版本、校验和，内容含任务、成片/媒体或引用、设置与发布回执，明确不含 cookies/登录态/账号凭据；桌面与 Android 都能导出与导入（Android 经 SAF 选文件），导入时校验版本与完整性并做确定性冲突处理（不静默覆盖较新任务）。演示桌面导出 → Android 导入 → 再导出回桌面的往返；局域网直传留待后续。

**Blocked by:** #06 共享核心 v1（选定技术栈）、#10 Android 渲染竖切：FFmpeg + JNI、#11 Android 发布适配器：抖音扫码登录与发布

**Status:** done（见 `docs/reports/android-migration-package.md`）

- [x] 导出包含带 schema 版本与校验和的清单，包含任务、成片、设置与发布回执，确认不含 cookies 与登录态
- [x] 双端导入均校验版本与完整性，冲突按文档化规则处理且不静默覆盖较新任务
- [x] 桌面 → Android → 桌面往返后任务、成片可播放、设置与发布回执保持一致
- [x] 篡改、损坏、夹带 cookies 的包被拒绝并给出明确错误

## 实现与验证摘要

- 共享核心（Rust）：`shared-core/src/zip.rs`（自实现 PKZIP 读写：STORE/DEFLATE、CRC-32 校验、拒绝加密/ZIP64/分卷/重复名/非法路径，3 个单测）、`shared-core/src/package.rs`（`export` / `import` / `inspect`：导出投影 + 输出路径回基为 `output/<task>/<file>`、清单 sha256/大小/CRC 校验、内容级凭据扫描、确定性冲突合并、冲突报告归档 `data_dir/migration-conflicts/<package_id>.json`）、`shared-core/src/migration.rs`（新增 `excluded_key_reason` / `COOKIE_CONTENT_SIGNATURES` / `find_forbidden_text_signature`）、`shared-core/src/lib.rs`（新增 `migration.export` / `migration.import` / `migration.inspect` op）、`shared-core/src/bin/mixfleet-cli.rs`（桌面 CLI `migration export|import|inspect`）。依赖新增 `sha2` / `crc32fast` / `flate2(rust_backend)`（离线可用）。
- 契约与规则：`docs/contracts/migration-package.md` 补充 §4 导入校验顺序（zip → manifest → 版本闸门 → 禁止路径 → 严格清单 → 条目集 → 大小/CRC/sha256 → 内容扫描 → 合并）与 §6 冲突规则（记录按 id，`(时间戳, 状态优先级)` 新者胜、平局保留本地；回执按回执 id 合并且不回退 success；设置逐键只用默认值填充，非默认本地值保留并记冲突；媒体仅在归属任务被远端替换时覆盖；任务日志去重追加并重排 `seq`；所有非 identical 决策写入 `conflicts[]` 与冲突报告）。
- 测试：`shared-core/tests/migration_package.rs` 13 例（投影/排除、往返+幂等、本地较新保留、远端较新替换+备份、平局保留本地、设置默认填充、回执不回退、字节篡改、垃圾/截断/缺清单、totals/禁止条目/额外条目/夹带 cookies 路径/额外字段/schema 2、内容级夹带 cookies、跳过禁止媒体、no-media/state_missing）；`cargo test --offline --release` 全绿（lib 3、contract_cases 9、fault_injection 4、fitness 4、migration_package 13、migration_v0 5、publish_host_contract 5、render_control 2、task_host 4）。
- Android 壳：`MainActivity` 增加「导出迁移包（SAF 保存 zip）」`ACTION_CREATE_DOCUMENT` 与「导入迁移包（SAF 选择 zip）」`ACTION_OPEN_DOCUMENT`（选中 URI 经 `ContentResolver` 流拷贝到缓存 zip 后调 core），以及 adb 驱动通道 `--es autorun export_pkg|import_pkg`（结果写 `files/migration-{export,import}-result.json`）。
- 真机（Redmi K70 / Android 17 / `com.mixfleet.probe` v0.2.0）：桌面 `step1-desktop-export.zip`（38,956 B，`mig-20261222T202447Z-desktop-331ae3b9`）→ 真机导入 `ok=true` 564 ms、conflicts=0、成片 sha256 `9da9d519…` 一致、路径回基到 `/storage/emulated/0/…/files/out/mix_0001/slice_001.mp4`、回执 success → 真机 `export_pkg` 得 `mixfleet-export.zip`（38,957 B，`mig-20261222T203614Z-android-4cddadc3`，4 条目 sha256 与桌面导出一致）→ 桌面新目录导入 `ok=true`、conflicts=0、回执 success、成片 sha256 一致；真机再导入自身导出 `state_changed=false`；真机拒绝篡改（`package_corrupted`）、cookies 路径（`package_forbidden_entry`）、夹带 `sessionid`（`package_forbidden_content`）、schema 2（`package_schema_too_new`）且状态不变。
- 冲突场景（CLI）：本地较新 → `kept_local / local_newer`；远端较新 → `replaced_local_with_remote / remote_newer` 且旧记录归档 `discarded_local`；14 个对抗包 14/14 按预期错误码拒绝、目标目录零写入。
- 原始证据：`shared-core/report/migration-package/`（导出/导入 zip、`device/` 真机拉取结果、`negatives/`、`device_roundtrip.ps1`、`device-roundtrip.log`）。
- 说明：SAF 选择器可被按钮拉起（activity 栈观察 requestCode 51/52），但 MIUI 屏蔽 `adb shell input` 且选择器 Activity 堆叠，真机往返改用与 SAF 按钮共用同一 core 调用的 autorun 通道驱动；局域网直传留待 #19，桌面 Python 应用接入共享核心属 #14。