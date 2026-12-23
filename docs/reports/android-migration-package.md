# 双端迁移包（issue #13）实现与真机往返验证

**结论**：迁移包在共享核心（Rust）实现，桌面（CLI）与 Android（JNI，经 SAF 选文件）共用同一套导出 / 导入 / 校验 / 冲突合并逻辑。真机往返（桌面导出 → Redmi K70 Android 导入 → Android 再导出 → 桌面新目录导入）后：任务、账号、发布回执（`success`）与 6 项设置一致，成片逐字节相同（sha256 `9da9d519…` 一致），冲突数为 0，重复导入 `state_changed=false`；篡改 / 损坏 / 夹带 cookies / 版本过新的包在两端均被拒绝并返回明确错误码。

## 1. 实现位置

| 层 | 文件 | 内容 |
| --- | --- | --- |
| 包格式 | `shared-core/src/zip.rs` | 自实现 PKZIP 读写：manifest 与 `data/*` 用 DEFLATE，成片用 STORE（逐字节保存）；固定 DOS 时间、UTF-8 文件名标志；读时校验 CRC-32 与大小；拒绝加密 / ZIP64 / 分卷 / 重复名 / 非法路径（3 个单测） |
| 迁移包 | `shared-core/src/package.rs` | `export` / `import` / `inspect`：导出投影、输出路径回基为 `output/<task>/<file>`、清单 sha256 校验、内容级凭据扫描、确定性冲突合并、冲突报告落盘（`data_dir/migration-conflicts/<package_id>.json`）、同目录 `.<name>.tmp-<pid>` + rename 原子落盘 |
| 清单契约 | `shared-core/src/migration.rs` | 新增 `excluded_key_reason`（`login*` / 含 `cookie` / 凭据键）、`COOKIE_CONTENT_SIGNATURES`、`find_forbidden_text_signature`；`strip_excluded` 复用 |
| 分发 | `shared-core/src/lib.rs` | `migration.export` / `migration.import` / `migration.inspect` 三个 op（C ABI `mf_call` 与 Android JNI `CoreBridge.call` 共用分发表） |
| 桌面入口 | `shared-core/src/bin/mixfleet-cli.rs` | `mixfleet-cli migration export --data <dir> --out <dir> --package <zip> [--source desktop\|android] [--no-media]`、`migration import … [--dry-run]`、`migration inspect --package <zip>` |
| Android 入口 | `shared-core/android/java/com/mixfleet/probe/MainActivity.java` | 按钮「导出迁移包（SAF 保存 zip）」→ `ACTION_CREATE_DOCUMENT`（`application/zip`）；「导入迁移包（SAF 选择 zip）」→ `ACTION_OPEN_DOCUMENT`；导出时 core 写缓存 zip 后 `ContentResolver.openOutputStream(uri)` 流拷贝，导入时先读 `openInputStream(uri)` 到缓存 zip 再调 `migration.import`；结果写入 `files/migration-{export,import}-result.json` 并在界面/Logcat 显示。adb 驱动通道 `--es autorun export_pkg [--es package_out <path>]` / `--es autorun import_pkg [--es package_path <path>]` 与 SAF 按钮走同一个 core 调用与结果处理 |
| 测试 | `shared-core/tests/migration_package.rs` | 13 例：导出投影与排除、往返 + 幂等、本地较新保留并归档、远端较新替换并备份、平局保留本地、设置默认填充 / 不覆盖非默认、回执合并不回退 `success`、字节篡改、垃圾 / 截断 / 缺 manifest、totals / 禁止条目 / 额外条目 / 夹带 cookies 路径 / 额外字段 / schema 2、内容级夹带（state 字段 / notes.txt Netscape Cookie / settings `sau_cookies_dir` / task_log `cookie_file`）、导出跳过禁止路径媒体、`--no-media` 与 `state_missing` |
| 文档 | `docs/contracts/migration-package.md` | 补充 §4 导入校验顺序（与实现一致的 8 步与错误码）与 §6 确定性冲突处理规则 |

`cargo test --offline --release`（当前树，含 #12 改动）：lib 3、contract_cases 9、fault_injection 4、fitness 4、migration_package 13、migration_v0 5、publish_host_contract 5、render_control 2、task_host 4，全部通过。

## 2. 包内容（实测桌面导出）

`step1-desktop-export.zip`（38,956 B，sha256 `b4ee3bd877072328e0409d1ce8e8ab995bd570f34ba25d057e6e51698b22f16c`，`package_id=mig-20261222T202447Z-desktop-331ae3b9`）：

```
manifest.json                 1,113 B  DEFLATE   清单（contract/version/package_id/created_at/source/schema_version/excluded/entries/totals）
data/state.json               4,003 B  DEFLATE   去掉 saved_at/settings/login 的导出投影；输出路径已回基为 output/mix_0001…
data/settings.json              159 B  DEFLATE   仅 6 键：ffmpeg_path/ffprobe_path/font_path/login_timeout_seconds(180)/min_interval_minutes(10)/max_per_account_per_day(5)
data/task-log.v1.jsonl        2,390 B  DEFLATE   10 条事件，凭据键剔除
output/mix_0001/slice_001.mp4 36,095 B  STORE     成片原字节（sha256 9da9d519292ac0752a0d3e9dfff08e62828d50a933b42b76d6d59ccfeb3a0437）
totals = {entries: 4, bytes: 42647}；excluded 固定 ["cookies","login_state","browser_profiles","qr_codes","credentials"]
```

清单 `entries` 不含任何 `cookies/`、`login_state/`、`*-profile/`、`*qrcode*`、`credentials*` 路径；导出侧另有内容级兜底（`migration::excluded_key_reason` / `COOKIE_CONTENT_SIGNATURES`）。

## 3. 真机往返（桌面 → Android → 桌面）

设备：Redmi K70（`23127PN0CC` / `houji`），Android 17，`com.mixfleet.probe` v0.2.0（`build-apk.ps1 -Abi arm64-v8a` 打包，`.so` 含 `migration.export/import/inspect`，dex 含 SAF 按钮；`lastUpdateTime 2026-12-23 04:28:12`）。脚本：`shared-core/report/migration-package/device_roundtrip.ps1`，运行日志 `device-roundtrip.log`。

| 步骤 | 动作 | 结果 |
| --- | --- | --- |
| 1 | 桌面 `mixfleet-cli migration export`（基线 fixture `desktop-data` + `desktop-out`） | `ok=true`，4 条目，36,095 B 成片 STORE |
| 2 | `adb push` 包到 `files/migration/desktop-export.zip`，`am start -n com.mixfleet.probe/.MainActivity --es autorun import_pkg --es package_path …` | `ok=true`，墙钟 564 ms（含冷启动）；`mix_tasks.added=[mix_0001]`、`publish_tasks.added=[pub_0001]`、`accounts.added=[acc_0001]`、`media.imported=[output/mix_0001/slice_001.mp4]`、`task_log.appended=10`、`conflicts=0`、`warnings=[]` |
| 2a | 校验真机落盘 | `out/mix_0001/slice_001.mp4` sha256 = `9da9d519…`（与桌面成片一致）；`state.json` 中 `output_path` / `video_path` 已回基为 `/storage/emulated/0/Android/data/com.mixfleet.probe/files/out/mix_0001/slice_001.mp4`；回执 `status=success` |
| 3 | `am start … --es autorun export_pkg` | `ok=true`，996 ms；`package_id=mig-20261222T203614Z-android-4cddadc3`，`source=android`，`media_included=1`，`warnings=[]`；`mixfleet-export.zip` 38,957 B，sha256 `03df4f169b7725e4aae68e414dffbd088800d790f2d46d9f760c8808b4bef417` |
| 3a | `migration inspect` 检查 Android 导出的包 | `valid=true`；4 条目：`data/state.json` (4003, `587f03b5…`)、`data/settings.json` (159, `08b2881a…`)、`data/task-log.v1.jsonl` (2390, `a65edbcc…`)、`output/mix_0001/slice_001.mp4` (36095, `9da9d519…`) — 与桌面导出的对应条目 sha256 完全相同 |
| 4 | 桌面 `migration import` 到全新目录（`desktop-after-android/{data,out}`） | `ok=true`，`conflicts=0`，`added mix_0001/pub_0001/acc_0001`，`media.imported` 1 个，`task_log.appended=10`；成片 sha256 `9da9d519…` 一致；`output_path` 回基到 `…\desktop-after-android\out\mix_0001\slice_001.mp4`；回执 `success` |
| 5 | 幂等：真机再导入自己的导出包 | `ok=true`，`conflicts=0`，`state_changed=false`，`mix_tasks.identical=[mix_0001]` |
| 6 | 异常包（真机上逐个导入） | `tampered-media.zip` → `package_corrupted`（指出 `output/mix_0001/slice_001.mp4`）；`cookies-entry.zip` → `package_forbidden_entry`（列出 `cookies/network/cookies.sqlite`，原因 `cookie_store`）；`smuggled-state-login.zip` → `package_forbidden_content`（`accounts[0].sessionid`，`cookie_field`）；`schema-v2.zip` → `package_schema_too_new`；拒绝后 `data/state.json` sha256 不变 |

说明：真机测试前备份了设备 `files/`，测试完成后原样恢复（含 `assets_*`、`data`、`out`、`task-host`，47 个文件）。
SAF 选择器：按钮调起系统选择器（`ACTION_CREATE_DOCUMENT`/`ACTION_OPEN_DOCUMENT`）可在 activity 栈中观察到（`resultTo … MainActivity`，requestCode 51/52），但 MIUI 屏蔽 `adb shell input` 且系统文件选择器以堆叠 Activity 形式驻留，无法脚本化完成选择器内点选；因此真机往返通过 `autorun import_pkg/export_pkg` 驱动（与 SAF 按钮共用同一 core op、参数与结果处理，差别只在文件字节通过 `ContentResolver` 流拷贝而不是直接路径）。

## 4. 桌面侧校验（CLI）

| 场景 | 结果 |
| --- | --- |
| 桌面导出 → 空目录导入 | `ok=true`，`conflicts=0`，`state_changed=true`，`settings.unchanged` 6 键，成片 sha256 一致，路径回基到目标 `out` |
| 再次导入同一包 | `ok=true`，`state_changed=false`，`conflicts=0`，`task_log.duplicates_skipped=10` |
| 本地 `mix_0001` 较新（`finished_at 2026-12-23T01:00:00Z`） | `mix_tasks.kept_local=[mix_0001]`，`conflicts[0]`：`kind=mix_task, decision=kept_local, reason=local_newer, local_timestamp=2026-12-23T01:00:00Z, remote_timestamp=2026-12-22T18:39:55Z`；本地名称保留为「本地较新版本」；冲突报告写入 `data/migration-conflicts/mig-20261222T202447Z-desktop-331ae3b9.json` |
| 本地 `mix_0001` 较旧（`finished_at 2026-12-20T00:00:00Z`） | `mix_tasks.replaced=[mix_0001]`，`conflicts[0]`：`decision=replaced_local_with_remote, reason=remote_newer`；冲突报告中 `discarded_local.mix_tasks[0].name="旧本地版本"` 留档，状态更新为远端版本 |
| 14 个对抗包（`negatives/`，`expectations.json`） | 14/14 返回预期错误码且目标目录无任何写入：`package_corrupted`（篡改媒体）、`package_forbidden_entry`（声明/未声明 cookies 路径）、`package_unexpected_entry`（额外条目）、`package_forbidden_content`（settings 夹带 `sau_cookies_dir`、state 夹带 `login` + `sessionid`、任务文本夹带 Netscape Cookie 行）、`package_schema_too_new`、`package_version_too_new`、`package_manifest_invalid`（额外字段 / totals 不符）、`package_invalid_zip`（截断 / 非 zip）、`package_manifest_missing` |

## 5. 证据目录（`shared-core/report/migration-package/`）

- `step1-desktop-export.zip`：桌面导出包；`desktop-restore/`：桌面空目录恢复结果；`desktop-after-android/`：桌面重新导入 Android 导出包的结果（`import-result.json`、`data/state.json`、`out/mix_0001/slice_001.mp4`）。
- `conflict-local-newer/`、`conflict-remote-newer/`：冲突场景结果与归档报告（`data/migration-conflicts/*.json`）。
- `negatives/`：`make_negatives.py` 生成的 14 个对抗包 + `*.result.json`（CLI 结果）+ `expectations.json`。
- `device/`：真机拉回的 `step3-android-export.zip`、`device-import-result.json`、`device-export-result.json`、`device-reimport-result.json`、`device-neg-*.json`、`state.json`、`task-log.v1.jsonl`、`slice_001.mp4`、`inspect-android-export.json`。
- `device_roundtrip.ps1` + `device-roundtrip.log`：可复跑的真机往返脚本与原文日志。

## 6. 未包含 / 后续

- 局域网直传不在本 issue 范围（留待 #19）。
- 桌面 Python 应用（`mixfleet/`）尚未接入共享核心（#14），当前桌面宿主入口是 `mixfleet-cli migration …`；契约 `docs/contracts/migration-package.md` 与 Python 参考实现 `mixfleet/contracts/migration.py` 未改动。
- SAF 选择器内点选未自动化（见 §3 说明）；两端 SAF 与 autorun 共用 core 调用，后续可在桌面/模拟器 UI 测试里补一条点击级用例。