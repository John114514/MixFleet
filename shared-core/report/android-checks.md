# shared-core v1 · Android x86_64 验证记录（issue #06）

日期：2026-12-23。环境：Windows 11 + 头less emulator（android-35 default x86_64，`D:\MixFleet-android-probe\sdk`，emulator 37.4.4），NDK r27c / SDK 35 / JDK17（`D:\mf-probe-c-toolchain`）。

## 桌面（先决条件）

`cargo test --offline --release` 全绿：contract_cases 9/9、fault_injection 4/4、migration_v0 5/5、fitness 4/4。

## APK

- 交叉编译：`cargo build --offline --release --target x86_64-linux-android`，产物 `libmixfleet_core.so` 1,414,640 B。
- 打包链（pwsh 手动执行）：aapt2 link（min/target-sdk 24/35）→ javac `-source 8 -target 8 -encoding UTF-8`（需 JAVA_HOME=JDK17；GBK 乱码的 bootstrap warning 为正常噪音）→ d8（需 JAVA_HOME 且 PATH 含 `%JAVA_HOME%\bin`，否则报 LauncherHelper ClassNotFoundException）→ python 打包（classes.dex ZIP_DEFLATED；三个 .so ZIP_STORED，含 `libffmpeg_exec.so`/`libffprobe_exec.so`）→ zipalign → apksigner（debug.jks，口令 android）。
- 产物：`report/mixfleet-core-x86_64-ffmpeg.apk`，96,207,470 B（含 x86_64 FFmpeg 双库）。

## 契约自检（autorun checks）

```
version: OK
settings.defaults: OK
publish.platforms: OK
states.vocabularies: OK
plan.contract: OK        （需先推送 assets/body.mp4 真实视频，否则契约正确报 validation_error）
render.spec: OK
publish.validate_fields: OK
states.can_transition: OK
自检通过 8/8
```

核心就绪 `version=mixfleet-core 1.0.0 (jni)`，冷启动 core_ready≈17 ms / 28.5 ms（两次运行）。

## 完整竖切（autorun slice，真实 FFmpeg）

`import → plan → render → publish receipt` 全链路 OK：

- probe：2.0s / 320×240 / 15fps / has_audio（与素材一致）
- 渲染：`ffmpeg_exit=0`，`render_ms=6556`，`ffmpeg_ms=6142`，输出 `out/mix_0001/slice_001.mp4` 100,494 B，480×854@30fps（与 render-spec 期望一致）
- 发布：fake 引擎回执 `receipt=success`，任务日志 10 条事件
- `total_ms=15538`，结果落盘 `metrics-android.json`（已拉回本目录）

无效素材的行为也被验证：非视频文件得到 `{"ok":false,"error":{"code":"media_probe_error",...}}` 契约信封，进程不崩溃。

## 结论

桌面与 Android 跑同一套契约（Rust 执行器直接消费 `contracts/cases` + `contracts/golden`），两端全绿；任务日志与发布回执在设备端与桌面行为一致。issue #06 双端验收达成。
