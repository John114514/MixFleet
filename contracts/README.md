# MixFleet 契约与基线目录（contracts/）

本目录是桌面与 Android 共享的**平台无关**契约资产：JSON Schema、契约用例与黄金基线。目录内所有文件都必须保持平台无关（`tests/test_architecture_fitness.py` 会扫描 `contracts/cases`、`contracts/golden`、`contracts/schema` 中的 Windows/Android 专用字面量，如 `C:/Windows`、`.exe`、`os.name`、`sys.platform`、`android.`、`content://`、`SAF` 等）。

相关文档：

- 契约索引与验收口径：`docs/contracts/README.md`
- 任务状态机与持久化日志：`docs/contracts/task-state-machine.md`
- 混剪计划与渲染：`docs/contracts/mix-plan-and-render.md`
- 发布端口与回执状态机：`docs/contracts/publish-and-accounts.md`
- 本地存储与 schema v1：`docs/contracts/storage-schema-v1.md`
- 迁移包与登录态排除：`docs/contracts/migration-package.md`
- 双端能力矩阵：`docs/architecture/capability-matrix.md`（由 `contracts/capability-matrix.v1.json` 生成）
- 端口、适配器与桌面专用逻辑隔离：`docs/architecture/ports-and-adapters.md`
- 桌面 legacy 符合性与缺口：`docs/architecture/legacy-conformance.md`
- 共享核心技术栈裁决：`docs/adr/001-shared-core-stack-decision.md`

## 共享核心选定实现

`docs/adr/001-shared-core-stack-decision.md`（2026-12-23）裁决：共享核心由 **Rust** 实现（桌面 C ABI + Android JNI，JSON 信封边界），以 `.scratch/multi-platform-core/prototype-c-rust/` 骨架为 issue #06 的起点。契约用例与黄金基线继续是唯一行为基准：

- Rust 侧执行器为 `shared-core/tests/contract_cases.rs`（v1，issue #06 已交付；原型骨架 `.scratch/multi-platform-core/prototype-c-rust/core` 仅作历史参考），直接读取本目录 `cases/*.json` 与 `golden/*.json`，不复制用例；此模式定为正式约定。
- 桌面 Python legacy seam（`tests/test_contract_cases.py` 经 `mixfleet/seams/*`）降级为行为基准，仍须保持全绿。
- 新增/修改契约用例时，两端执行器必须同步支持并保持全绿，黄金基线变更需双端确认。

## 目录结构

```
contracts/
├── capability-matrix.v1.json        双端能力矩阵（19 项能力 × 桌面/Android × 现状/目标 + 约束 + 验收）
├── desktop-specific-allowlist.v1.json  桌面专用逻辑白名单（架构适应度测试读取）
├── README.md
├── schema/                          v1 JSON Schema（draft-07 子集，由 schema_lite 校验）
│   ├── settings.v1.schema.json
│   ├── mix-plan.v1.schema.json
│   ├── render-spec.v1.schema.json
│   ├── state.v1.schema.json
│   ├── task-log-event.v1.schema.json
│   ├── publish-receipt.v1.schema.json
│   ├── migration-manifest.v1.schema.json
│   ├── publish-runtime-lock.v1.schema.json
│   └── golden-artifact.v1.schema.json
├── cases/                           契约用例（两端共用输入/期望）
│   ├── plan.cases.json
│   ├── render_spec.cases.json
│   ├── settings.cases.json
│   ├── publish.cases.json
│   ├── sau.cases.json
│   ├── task_state.cases.json
│   └── migration_exclusion.cases.json
├── golden/                          黄金基线
│   ├── assets.fixture.json          确定性合成素材定义
│   ├── mix_plan.golden.json         计划完整输出（mix-plan.v1）
│   ├── render_spec.golden.json      渲染规格完整输出（render-spec.v1，令牌路径）
│   └── artifact_baseline.golden.json  成片 ffprobe 参数 + 2 帧 16×16 灰度采样 + 容差
└── tools/
    ├── render_capability_matrix.py  生成/校验 docs/architecture/capability-matrix.md
    ├── generate_runtime_lock.py     生成/校验仓库根目录 publish-runtime.lock（sau commit、patchright、浏览器与五平台基线）
    └── generate_golden.py           生成/校验 contracts/golden/*
```

`publish-runtime.lock` 生成在仓库根目录（由 `contracts/tools/generate_runtime_lock.py` 从 `mixfleet/publish/platforms.py` 与 `third_party/social-auto-upload/.mixfleet-vendor.json` 派生），随安装器/绿色包交付到应用根目录；启动预检（`mixfleet/publish/runtime_lock.py`）会用实时代码基线与实际安装比对该文件。

## 用例约定

- 每个 `cases/*.json` 顶层：`contract`（`mixfleet.contract-cases.<name>`）、`version`（1）、`kind`、`notes`，以及按域划分的用例数组。
- 用例输入只使用**逻辑值**：素材文件名（不含目录）、路径令牌（`<FFMPEG>`、`<FFPROBE>`、`<ASSETS>`、`<OUT>`、`<FONT>`、`<MEDIA>`、`<BUNDLED>`、`<SAU>` 等）、平台键、纯文本字段。运行器负责把这些逻辑值映射到自身环境的真实路径。
- 断言约定：
  - `expect` 为结构化期望（对象/值完全相等）；
  - `expect_error` 形如 `{"message_contains": "...", "hint_required": true|false}`，要求错误消息包含该子串，且当 `hint_required` 为真时错误提示非空；
  - 异常对象通过 `.message` / `.hint` 暴露用户可读文案（桌面 `MixValidationError` / `PublishValidationError` / `RenderError` / `ApiError` 同构）。
- 桌面执行器：`tests/test_contract_cases.py` 通过 `mixfleet/seams/*` 门面执行全部用例，并把输出再过一遍对应 JSON Schema。Android 侧按 `kind` 实现同等断言即可（状态机与迁移包为纯函数，直接查表/调用等价逻辑）。

各文件要点：

| 文件 | 内容 |
| --- | --- |
| `plan.cases.json` | 4 个成功用例（自然排序配对、变体轮转与标题循环、单正文 + BGM 轮转、标题清洗）+ 5 个校验错误用例；输入为 `materials{分组: 文件名}`、可选 `empty_dirs`、`options` |
| `render_spec.cases.json` | 4 个规格用例（单无声正文横屏、全滤镜 + xfade + 变速 + BGM + 标题、source 宽高取偶、副标题底部样式）+ 2 个错误用例（转场过长、缺字体）；输入 `config/item/probes`，断言 `args_contains`/`filter_contains` |
| `settings.cases.json` | 默认值、部分更新保留其他键、数值钳制、字符串数字强制与未知键忽略、损坏 JSON 回退、初始脏类型回退 |
| `publish.cases.json` | 5 平台能力行、字段校验 7 例、定时校验 8 例、别名 6 例、失败提示分类 5 例 |
| `sau.cases.json` | `sau` 适配层 argv 映射（覆盖五平台登录/检测/上传，含定时与百家号定时拒绝）、cookie 文件名、二维码 PNG 匹配、防腐层引擎回执映射 10 例（fake 引擎：成功/失败/超时/登录/检测 valid·invalid·error） |
| `task_state.cases.json` | 7 类状态词表、56 条迁移、13 条终态、16 条崩溃恢复规则、2 条幂等步骤策略、6 条 `outcome_unknown` 文本映射 |
| `migration_exclusion.cases.json` | 41 条路径原因码、13 个清单校验用例、2 个清单构造用例、投影样本与排除键/字段规范 |

## 黄金基线

- 素材定义见 `golden/assets.fixture.json`：`hooks/hook1.mp4`(1.2s 蓝)、`hooks/hook2.mp4`(1.0s 青)、`bodies/body1.mp4`(2.0s 红，有声)、`bodies/body2.mp4`(1.2s 橙，无声)、`endings/ending1.mp4`(0.8s 绿)、`bgm/bgm1.mp3`(2.0s 330Hz)。全部用 FFmpeg `lavfi` 合成（320×240@25fps、libx264 ultrafast yuv420p、AAC 64k；音频 330Hz MP3 96k），不依赖任何外部素材。
- `mix_plan.golden.json`：输入 6 条、hook×body×ending 组合、三变体全开（speed 1.1）、2 条标题、BGM 音量 0.3/原声 0.8；期望是完整 `mixfleet.mix-plan` 文档。
- `render_spec.golden.json`：3 个用例（`complex-xfade-variants-bgm`、`subtitle-title`、`silent-landscape-color`），记录 `clean_probe` 后的素材探测值与完整 `mixfleet.render-spec`（令牌路径）。
- `artifact_baseline.golden.json`：对应 3 个用例的真实成片基线；每条记录 `width/height/fps/duration/video_codec/pix_fmt/has_audio/audio_codec/audio_sample_rate/audio_channels` 以及 `t=0.25T`、`t=0.60T` 两帧的 16×16 灰度采样（256 个 0..255 数值 + sha256）。`tolerance`：时长差 ≤ `duration_seconds`（0.15s），结构/编码字段精确，灰度平均绝对差 ≤ `frame_mad_max`（10.0），单像素差 > `frame_outlier_pixel_delta`（48）的比例 ≤ `frame_outlier_ratio_max`（0.12）。
- 生成/复核（在仓库根目录执行）：

```bash
python contracts/tools/generate_golden.py --write   # 重新生成 contracts/golden/*
python contracts/tools/generate_golden.py --check   # 复核已存基线可重复生成且通过 schema
```

工具定位 FFmpeg 的顺序：环境变量 `MIXFLEET_TEST_FFMPEG`/`MIXFLEET_TEST_FFPROBE`（或 `MIXFLEET_FFMPEG`/`MIXFLEET_FFPROBE`）→ `runtime/ffmpeg/bin` → `build/installer/stage/runtime/ffmpeg/bin` → `PATH`。字体：`MIXFLEET_TEST_FONT`/`MIXFLEET_FONT` → 桌面字体候选（`mixfleet.adapters.desktop.DesktopFontLocator`）。副标题标题用例需要中文字体；无字体时该用例无法渲染。

## 能力矩阵

`capability-matrix.v1.json` 由 `contracts/tools/render_capability_matrix.py` 渲染为 `docs/architecture/capability-matrix.md`。修改 JSON 后需重新运行生成脚本，`--check` 模式在 `tests/test_architecture_fitness.py` 中强制校验同步。

## 版本

- `CONTRACT_VERSION = 1`、`SCHEMA_VERSION = 1`（`mixfleet/contracts/__init__.py`）。
- 破坏性变更必须提升版本并保留旧 schema 文件；迁移包导入方遇到更高 `schema_version` 必须拒绝并提示升级。
