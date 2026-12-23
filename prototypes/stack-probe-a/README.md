# 技术栈竖切原型 A：Python + Chaquopy

对应议题：`.scratch/multi-platform-core/issues/02-stack-probe-a-python-chaquopy.md`。
**仅用于选型，不合并为正式实现。** 原型全部位于 `prototypes/stack-probe-a/`，未改动桌面正式代码的运行时依赖。

## 1. 结论摘要

- 双端跑通同一组契约夹具：`import 1 段本地素材 -> probe -> mix-plan -> render-spec -> render -> publish 端口回执`，契约校验（mix-plan / publish-receipt / task-log-event）全绿，桌面与 Android 均 `ok=true`。
- 共享核心零分叉：`shared/mixfleet_slice.py` 在桌面 CPython 3.13.14 与 Android Chaquopy Python 3.13 上运行同一份代码，仅通过 5 个 JSON 字符串方法的端口与平台适配层通信；一次竖切共 17 次跨界调用，请求 ~1.9 KB / 响应 ~0.95 KB。
- 代价集中在体积与生命周期：arm64-v8a debug APK **55.51 MB**（FFmpegKit full-gpl 26.44 MB + Python/Chaquopy 19.63 MB + DEX 8.55 MB）；冷启动 Python 解释器 ~0.6–1.0 s；强杀后共享状态机可正确恢复 `running -> interrupted`；但**普通 Activity 线程上的渲染在退到后台后会被系统冻结**，生产必须补前台服务 + WakeLock。
- 单分钟素材渲染耗时在桌面原生 FFmpeg 为 **2.62 s**，在 x86_64 WHPX 模拟器的 FFmpegKit 上为 **67.45 s**（同为 libx264 veryfast crf21 480x854@30）。模拟器受 CPU 虚拟化与移动版 FFmpeg 构建影响，**不能当作真机 arm64 性能**，只能作为量级上界参考。

## 2. 架构与边界

```
fixtures/slice.fixture.json (+ .60s.json)        contracts/schema/*.json
                  |                                       |
    +-------------v---------------------------------------v-------------+
    |  shared/mixfleet_slice.py  (同一份 Python 代码)                     |
    |  mixfleet.pipeline.planner / builder, publish.platforms,            |
    |  contracts.states / schema_lite  —— 从仓库直接复制，未 fork          |
    +-------------------------------------------------------------------+
         |  JSON-string adapters: importMaterial / probe / render /
         |  publish / nowIso   (仅 5 个方法，17 次/竖切)
    +----+-------------------------------+------------------------------+
    | desktop/desktop_ports.py           | android/.../AndroidAdapters.kt|
    | CPython + FFmpeg CLI + fake engine | Chaquopy + FFmpegKit JNI +    |
    |                                    | MediaMetadataRetriever + fake|
    +------------------------------------+------------------------------+
```

- Kotlin 组合根：`ProbeApplication.kt`（尽早启动 Python 并创建外部目录）、`MainActivity.kt`（Compose UI / SAF 导入 / autorun）、`ProbeController.kt`（单线程执行器 + 任务快照持久化）、`SliceRunner.kt`（Chaquopy 入口 + 强杀恢复）、`AndroidAdapters.kt`（平台端口）。
- 发布端口桥接成本：Kotlin 侧仅实现 `publish(payloadJson): String` 约 12 行，返回 `status/returncode/output`；回执状态机、字段校验、schema 与 `outcome_unknown` 全在共享 Python 核心内完成。发布示例由夹具 `publish.fake_engine` 驱动，不接真实平台。
- `importMaterial` 每次导入前清空 `imports/bodies`，保证共享 planner 枚举到的只有本轮导入的 1 段素材；`run_slice` 亦断言计划段素材名等于导入名，防止旧素材污染。

## 3. 可复现命令

### 3.1 工具链与环境依赖（本机实测版本）

| 组件 | 版本 / 位置 |
| --- | --- |
| JDK | 17.0.2 (`D:/MixFleet-android-probe/jdk-17.0.2`) |
| Gradle | 8.9 (`D:/MixFleet-android-probe/gradle-8.9`) |
| Android Gradle Plugin | 8.7.3；Kotlin 2.0.21；Compose BOM 2024.10.01 |
| Chaquopy Gradle Plugin | 17.2.0，Python 3.13（构建用 CPython 3.13.12） |
| FFmpegKit | `com.arthenica:ffmpeg-kit-full-gpl:6.0-2` |
| Android SDK | platform 35 / build-tools 35.0.0 / platform-tools / emulator / system-images `android-35;default;x86_64` |
| 构建仓库镜像 | `maven.aliyun.com/repository/{google,public,gradle-plugin}` + `mirrors.cloud.tencent.com/AndroidSDK` |
| 桌面 FFmpeg | `build/installer/stage/runtime/ffmpeg/bin/ffmpeg.exe` / `ffprobe.exe` |

工具链全部装在 D 盘 `D:/MixFleet-android-probe/`（C 盘空间紧张），配置文件为 `D:/MixFleet-android-probe/build_android.sh` 与 `dl/fetch.sh`，不污染仓库。

### 3.2 桌面竖切 + 60s 基准

```bash
cd C:/Users/84052/WorkBuddy/2026-12-22-18-02-55/MixFleet
export MIXFLEET_TEST_FFMPEG=".../build/installer/stage/runtime/ffmpeg/bin/ffmpeg.exe"
export MIXFLEET_TEST_FFPROBE=".../build/installer/stage/runtime/ffmpeg/bin/ffprobe.exe"
python prototypes/stack-probe-a/desktop/run_slice.py \
  --out prototypes/stack-probe-a/metrics/desktop-slice.json --benchmark
```

### 3.3 Android 构建、安装与运行

```bash
bash D:/MixFleet-android-probe/build_android.sh gradle :app:assembleDebug -PprobeAbi=arm64-v8a --no-daemon --console=plain
bash D:/MixFleet-android-probe/build_android.sh gradle :app:assembleDebug -PprobeAbi=x86_64 --no-daemon --console=plain
# 首次构建约 4m34s（下载 Gradle/Maven/Chaquopy 依赖），增量约 1m10s

ADB=D:/MixFleet-android-probe/sdk/platform-tools/adb.exe
export MSYS_NO_PATHCONV=1
BASE=/sdcard/Android/data/com.mixfleet.stackprobe/files
"$ADB" install -r prototypes/stack-probe-a/android/app/build/outputs/apk/debug/app-debug.apk
"$ADB" shell mkdir -p $BASE/input
"$ADB" push prototypes/stack-probe-a/work/desktop/input/body_probe_9x16_6s.mp4 $BASE/input/body_probe_9x16_6s.mp4
"$ADB" push prototypes/stack-probe-a/work/desktop/input_60s/body_probe_9x16_60s.mp4 $BASE/input/body_probe_9x16_60s.mp4
"$ADB" shell am start -n com.mixfleet.stackprobe/.MainActivity --es autorun slice    # 6s 竖切
"$ADB" shell am start -n com.mixfleet.stackprobe/.MainActivity --es autorun bench60  # 60s 基准
"$ADB" pull $BASE/slice-result.json prototypes/stack-probe-a/metrics/android-slice.json
"$ADB" pull $BASE/bench60-result.json prototypes/stack-probe-a/metrics/android-bench60.json
```

`autorun` 还支持 `long_render`（与 bench60 同夹具，用于强杀/前后台实验）。UI 提供「运行竖切（6s）」「60s 基准」「导入素材（SAF）」按钮。

### 3.4 测试

```bash
python -m unittest discover -s tests -p "test_*.py"                                    # 78 tests OK
python -m unittest discover -s prototypes/stack-probe-a/tests -p "test_*.py" -v        # 5 tests OK
```

## 4. 选型实测数据

| 指标 | 桌面 CPython + FFmpeg CLI | Android Chaquopy + FFmpegKit（x86_64 WHPX 模拟器，API 35） |
| --- | --- | --- |
| 竖切契约 | `ok=true`，17 次边界调用，2146 B / 1052 B | `ok=true`，17 次边界调用，1882 B / 946 B |
| 6s 竖切总耗时 | 626.21 ms（渲染 451.27 ms） | 13515.49 ms（导入 1213 ms、probe 931 ms、渲染 11322 ms） |
| 60s 素材单分钟渲染 | **2618.9 ms**（输出 12,388,318 B / 60.000 s） | **67449.63 ms**（输出 11,113,862 B / 60.032 s，1800 视频帧） |
| 冷启动 | 不适用 | `am start -W` TotalTime 5061–11729 ms；`Python.start()` 595–978 ms（3 次冷启），渲染场景 958–1925 ms |
| arm64-v8a APK | 不适用 | **55.51 MB**（58,202,410 B，debug）；x86_64 debug 63.49 MB，安装后 63 MB |
| 危险权限 | 无 | 无（仅 AndroidX 自动生成的动态 receiver 权限） |

_APK 体积拆解（arm64-v8a，压缩后）_：FFmpegKit native 26.44 MB（47.6%）、Python/Chaquopy native + assets 19.63 MB（35.3%）、DEX 8.55 MB（15.4%）、其他 0.59 MB。`ffmpeg-kit-full-gpl` 打包了 libavcodec 14.83 MB / libavformat 4.66 MB / libavfilter 4.59 MB 等全量编解码器；若仅保留 H.264/AAC 与必要滤镜，裁剪空间较大。Chaquopy Python 解释器与 stdlib 本身约 19.6 MB 为固定成本。

## 5. 权限、前后台与强杀行为

1. **权限**：manifest 不申请任何权限；素材经应用私有目录（`filesDir` / `getExternalFilesDir`）与 SAF `OpenDocument` 读写，无存储运行时权限弹窗。
2. **强杀（force-stop）**：60s 渲染中 `am force-stop` 后，持久化的 `probe_task_state.json` 仍为 `status=running`；重启应用时 `SliceRunner.recoverIfNeeded` 调共享 `states.recovery_rule("mix_task","running")`，写出 `recovered.json`：`status=interrupted`，`recovery={"action":"interrupt","new_status":"interrupted","step_action":"fail_retryable"}`，`terminal=false`。强杀发生在发布前，未产生任何发布回执；若强杀发生在发布中，共享规则对 `publish_task` 给出 `fail_outcome_unknown`，需人工确认后再重试。
3. **前后台限制（重要）**：`autorun=long_render` 启动后 t+8s 按 HOME 退到后台并观察 150 s，进程 CPU 采样连续 6 次为 0.0%，CPU 累计时间冻结在 `0:22.55`，渲染未推进；重新回到前台后 72 s 才完成（含冻结的渲染耗时记录为 345108 ms）。**结论：Chaquopy 解释器 + FFmpegKit 挂在 Activity 线程上无法在后台持续渲染**，正式实现需 `ForegroundService`（`mediaPlayback`/`dataSync` 类型）+ `PowerManager.PartialWakeLock`，并处理 Android 15 后台冻结与进程回收。
4. **其他限制**：Chaquopy 在 `Application.onCreate()` 同步 `Python.start()` 增加约 0.6–1.9 s 冷启动；Python 代码通过 JNI 与 Kotlin 双向 JSON 编解码，高频回调（如逐帧进度）会放大跨界开销，应批量化；debug APK 未启用 R8/资源压缩，release 体积会略小。

## 6. 风险与裁决输入

- **优势**：桌面现有 Python 共享核心可原样复用于 Android，契约/状态机/发布回执逻辑单点维护；发布端口桥接成本极低（Kotlin 侧约 12 行）。
- **主要成本**：约 55 MB 起步的 APK（其中 Python+FFmpegKit 占 82%）、约 1 s 解释器冷启动、后台渲染需要额外原生前台服务基础设施、移动端 FFmpegKit 性能与桌面原生构建有差异。
- **待对比**：原型 B（KMP 共享模块）应在同一夹具与同一设备/模拟器上采集同口径数据，重点比较 APK 体积、冷启动与双端代码共享比例后再裁决。

原始测量文件见 `metrics/`：`desktop-slice.json`、`android-slice.json`、`android-bench60.json`、`android-apk-size.json`、`android-lifecycle.json`。
