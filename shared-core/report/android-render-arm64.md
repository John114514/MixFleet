# shared-core · Android 渲染真机验证（issue 10：FFmpeg + JNI，arm64-v8a）

日期：2026-12-23。设备：Redmi K70 系列（23127PN0CC，houji），HyperOS / Android 17，arm64-v8a。
工具链：NDK r27c / SDK 35 / JDK17（`D:\mf-probe-c-toolchain`）；FFmpeg arm64 库取自预构建包 `ffmpeg-android.tar.gz`（静态编译，`--enable-libx264`，ELF64 AArch64 经 llvm-readelf 验证）。

## 1. 构建（首版只打 arm64-v8a）

产物 `report/mixfleet-core-arm64-v8a-ffmpeg.apk`，82,715,255 B，签名已验证（debug.jks）：

| 组成 | 体积 |
|---|---|
| classes.dex | 17,764 B |
| lib/arm64-v8a/libmixfleet_core.so | 1,450,504 B |
| lib/arm64-v8a/libffmpeg_exec.so | 40,700,192 B |
| lib/arm64-v8a/libffprobe_exec.so | 40,518,240 B |

交叉编译与打包链与 issue #06 相同（`scripts/build-android.sh`，ABI=arm64-v8a）。离线可渲染，不依赖系统浏览器或 sau（FFmpeg CLI 随 APK 分发）。

## 2. 渲染进度与取消（新能力）

- `MediaTools` 端口新增 `run_ffmpeg_controlled(args, expected_duration, progress, cancel)`：流式解析 `-progress pipe:1` → basis points 进度；stderr 独立线程排空防管道死锁；取消标志翻转即 kill 子进程并复位进度。
- 取消走结构化契约：`step.cancelled` + `task.cancelled` 任务日志事件（schema 枚举内）、`{"ok":false,"error":{"code":"render_cancelled"}}` 信封，不崩溃不挂死。Rust 端新增 `tests/render_control.rs`（2 例），桌面 `cargo test --offline --release` 全绿（24 项）。
- JNI 暴露 `renderProgress()`（UI 200ms 轮询）与 `cancelRender(boolean)`。

## 3. 真机验收（Android 10+ arm64）

- [x] **SAF 导入 1 段素材**：`ACTION_OPEN_DOCUMENT(video/*)`，logcat 证据 `saf_import=body1.mp4 bytes=19992`（来源 Download，content:// URI）
- [x] **渲染 1 条成片**：`竖切完成 render_ms=475 ffmpeg_ms=322 total_ms=762 receipt=success`，输出 `out/mix_0001/slice_001.mp4`
- [x] **可见进度**：30s 素材渲染时 UI 进度条与 logcat 轨迹 `0% → 20% → 50% → 80% → 完成`（渲染过快时如 2s 素材只闪过）
- [x] **可取消**：真机两路验证——autorun canceltest（渲染中途自动取消，320ms 内返回）与用户手动点「取消渲染」（body30.mp4 中途取消），均返回 `render_cancelled`，任务日志保留 `step.cancelled/task.cancelled`
- [x] **落盘可播放**：应用内「播放最新成片」经 MediaStore 注入 content:// URI 调起系统播放器，用户确认画面与声音正常
- [x] **结构化错误**：无效/取消/风控场景均返回契约信封（`render_cancelled`；重复发布触发 `rate_limited` 为发布风控的预期行为）

## 4. 与桌面黄金成片比对

同素材（fixture 确定性红色测试片 320×240@25 2.0s）+ 同计划（9:16 / 480p / transition none），桌面经 `mixfleet-cli slice` 渲染黄金成片，工具 `contracts/tools/compare_cross_platform.py`（复用 golden 的 16×16 灰度采样与 `compare_artifact` 语义，容差沿用 `artifact_baseline.golden.json`）：

- 编解码字段精确一致：480×854 / h264 / yuv420p / 30fps / aac 48000Hz 立体声 / 时长 2.000s
- **verdict: PASS**（时长差 0.0s ≤ 0.15s；帧灰度 MAD [0.0, 0.0] ≤ 10.0；离群率 0 ≤ 0.12；报告 `baseline/desktop-vs-android-compare.json`）
- 帧网格 sha256 记录留证；跨平台不要求字节级一致，以文档化灰度 MAD/离群容差为准（30s 素材复验同样 480×854@30 / 30.000s）

## 5. 性能基线（汇总到选型）

| 指标 | 数值 | 备注 |
|---|---|---|
| 冷启动（进程→核心就绪） | 16–32 ms（core_ready 0.4–3.0 ms） | 5 次冷启动区间 |
| 每分钟素材渲染耗时 | **≈3,890 ms/min**（30s 素材，ffmpeg 1,945ms） | 2s 素材口径 9,660–12,030 ms/min（短素材噪声大） |
| 对照：x86_64 模拟器（issue 06） | 184,260 ms/min | 真机约为模拟器 1/47 |
| 桌面（Windows，issue 06 契约） | 同参数对比基线 | 黄金比对 PASS |

## 6. 记录的坑

1. MIUI/HyperOS 经 adb 安装会弹「USB 安装」确认，取消一次即 `INSTALL_FAILED_USER_RESTRIRED`，需屏幕端允许后重试。
2. Android 7+ 禁止把 `file://` URI 传给其他应用，播放必须走 MediaStore（API 29+ `IS_PENDING` 语义）或 FileProvider。
3. 应用数据目录里上次发布的账号有冷却期，重复全自动验证会得到预期中的 `rate_limited`；测试前清空 `files/data` 即可。
4. assets 多素材时 autorun 按自然序取第一个（body1 < body30），做定向验证需保证目录内只有一个素材。
