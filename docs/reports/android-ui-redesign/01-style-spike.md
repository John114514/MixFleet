# Android 界面重塑 — 样式底座 spike 记录（issue 20 §1）

> 时间盒 ≤30 分钟；所有数字均为本机 Redmi K70 真机 + 仓库现有工具链（`D:\mf-probe-c-toolchain`：aapt2/javac/d8 35.0.0 + JDK17）实测。
> spike 产物在 `.scratch/multi-platform-core/ui-spike/`（`a-framework/`、`b-material/`、`uiautomator-clicker/`、`results/`）。

## 结论（推荐 A，已定案）

**选 A：纯 framework `res/`（XML layout + theme + vector/ripple drawable），继续 aapt2 + javac + d8 裸构建，零新依赖，不引入 Gradle/Kotlin。**

| 维度 | A 纯 framework res | B 手合 Material Components 1.12.0 | C 其他（Gradle/Compose/Kotlin） |
|---|---|---|---|
| 构建链路 | 现有 `aapt2 compile → link → javac → d8` 各加一步，无新工具 | 需自写「依赖解析 + 版本冲突 + 多 dex 合并」构建器（等于重写一个迷你 Gradle） | 需引入 Gradle 8.9 + Kotlin + Compose，重构 `shared-core/android` 为 Gradle 工程 |
| 首次接入成本 | 0 下载；改写约 30 行构建脚本 | 143 个传递依赖 / 33.4 MiB / 下载 115 s；去重后仍需 61 个产物 | 工具链在 `D:\MixFleet-android-probe`（gradle-8.9 + compose 缓存），但与裸构建并存的整仓改造远超本 issue |
| 干净构建耗时 | **7.0 s**（compile 0.19 / link 0.65 / javac 1.97 / d8 2.23 / 打包签名 1.91） | **≈35 s**（解包 2.3 / compile 2.4 / link 1.8 / javac 7.1 / d8 21 / 打包签名 ≈1）；且依赖 resolver 未含 Gradle module metadata | 未实测（按 ADR-001，KMP 原型 Android 侧未测通） |
| APK 体积增量（同一基线） | +17,006 B（base.apk 5,080 B + dex 3,340 B，含 1 个 vector + 1 个 ripple + 明暗两套 theme/colors） | **+5,689,948 B**（base.apk 1,473,306 B + 3 个 dex 共 12,074,132 B）；相对基线 APK 83.4 MB 净增 ≈5.7 MB、dex 由 10.9 KB → 12.1 MB | Compose runtime/material3 等 >15 MiB（缓存内 AAR 体积），且需 Kotlin 运行时 |
| 冷启动 `am start -W`（5 次） | 248/120/116/138/120 → 中位 **120 ms** | 147/113/109/147/112 → 中位 **113 ms**（差异在噪声内） | — |
| 深色模式 | `values-night/` 覆盖 theme/colors（parent 换 `Theme.Material.NoActionBar`），实测 `cmd uimode night yes` 生效 | `Theme.Material3.DayNight.NoActionBar` 可用 | Compose `isSystemInDarkTheme` |
| 与现有壳层兼容 | 保留 `Activity` + 现有 `Theme.Material.Light.NoActionBar` 语义，不触碰 `TaskHostService`/`PublishWebActivity`/FileProvider | 需 `AppCompatActivity` 语义才完整（Material 组件按 AppCompat 主题编写），会改动现有 Activity 继承与主题体系；spike 里 `MaterialButton` 在纯 `Activity` 下能显示，但属未受支持用法 | 需重写所有 Activity/Section |
| 风险 | 无（仅 framework API，minSdk 24 全部可用） | 版本冲突需人工裁决（见下）；每次升级都要重新手合 | 违反 issue 约束「不引入 Gradle/Kotlin（除非 B 胜出且用户同意）」 |

## B 的实测过程（为什么不可取）

1. `resolve.py` 从 Google Maven / Maven Central 拉取 `com.google.android.material:material:1.12.0` 的 POM 传递闭包：**143 个产物、33.4 MiB、115.4 s**。
2. 首次 `merge_build.py` 直接合并全部 143 个产物：aapt2 compile 50/50 成功、aapt2 link 成功（需给 25 个带 res 的库包逐个 `--extra-packages` 生成 R）、javac 成功；**d8 失败**：`androidx.activity.Cancellable is defined multiple times`（POM 不表达「取最高版本」的冲突裁决）。
3. 手写「同 group:artifact 取最高版本」后保留 61 个产物，d8 再次失败：`kotlin-stdlib-1.8.22.jar` 与 `kotlin-stdlib-jdk7-1.6.21.jar` 重复类 —— 这类冲突 Gradle 靠 module metadata 的 capability 解决，POM 里看不出来；只能再特判剔除 `kotlin-stdlib-jdk7/jdk8`。
4. 剔除后 d8 成功：3 个 dex、12,074,132 B，d8 耗时 21 s。打包（base.apk + classes*.dex）签名得 5,689,948 B APK；真机安装、`am start -W` 启动正常（见 `results/spike_b_light.png`）。
5. 结论：B 在「裸构建」下能跑通，但每一步都依赖人工裁决版本冲突、且随库升级随时破；等价于维护一个私有 Gradle。**不推荐**。

## A 的实测

- 原型：`a-framework/`（`res/values{,-night}/{colors,themes}.xml` + `dimens.xml` + `layout/activity_spike.xml` + `drawable/{bg_button_primary,ic_play}.xml` + 1 个 Activity）。
- 构建：`build.ps1` 在现有 `build-apk.ps1` 流程上加 `aapt2 compile --dir res -o res.zip` 与 `link -R res.zip --auto-add-overlay` 两步，7.0 s 完成；APK 17,006 B。
- 真机：`am start -W -S` 冷启 5 次中位 120 ms；`cmd uimode night yes` 后重进 Activity 自动切换深色（`results/spike_a_dark.png`）。
- 已知事项：targetSdk 35 在 Android 15+ 强制 edge-to-edge，原型里标题与状态栏重叠 —— 正式实现用 `setOnApplyWindowInsetsListener` 给根容器加 `systemBars` inset（并保留 `fitsSystemWindows` 之外的显式处理），A 方案下同样零依赖可行。

## 附：设备取证辅助工具（spike 副产品）

- MIUI/HyperOS 拒绝了 `adb shell input tap` 与 uiautomator `UiDevice.click` 的输入注入（`INJECT_EVENTS` SecurityException），且 Android 17 移除了 `android.test.RepetitiveTest`，导致系统自带 `uiautomator runtest` 直接崩。
- `uiautomator-clicker/` 用 stub `android.test.RepetitiveTest` + 反射取 `UiAutomation` 做了个可用的 `uiautomator runtest` 工具（`tester`/`acc` 两种模式），仅用于 spike，不进入交付。