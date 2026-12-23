# 混剪计划与渲染契约（v1）

参考实现（桌面基准）：`mixfleet/pipeline/planner.py`、`builder.py`、`probe.py`、`runner.py`；legacy seam：`mixfleet/seams/mix.py`。
Schema：`contracts/schema/mix-plan.v1.schema.json`、`render-spec.v1.schema.json`；用例：`contracts/cases/plan.cases.json`、`render_spec.cases.json`；黄金基线：`contracts/golden/`。

## 1. 混剪计划（`mixfleet.mix-plan`）

输入：素材清单（按角色分组的**逻辑名称**列表，不含目录路径）+ 选项。计划是纯函数：只依赖素材名称与选项（自然排序后），不读取媒体内容、不调用 FFmpeg。

### 1.1 素材筛选与排序

- 视频扩展名：`.mp4 .mov .mkv .avi .webm .m4v .flv .ts .wmv .mpg .mpeg`
- 音频扩展名：`.mp3 .wav .m4a .aac .flac .ogg .wma .opus`
- 跳过以 `.` 开头的文件与非文件；按文件名**自然排序**（忽略大小写，数字段按数值比较：`clip2` < `clip10`）。
- 角色：`hook`（钩子，可空）、`body`（正文，**必填且至少 1 个视频**）、`ending`（结尾，可空）、`bgm`（可空；设置后必须至少 1 个音频）。

### 1.2 选项归一化（默认值与校验）

| 键 | 默认 | 规则 |
| --- | --- | --- |
| `count` | `1` | 整数 1..200；非整数报「生成条数必须是整数。」 |
| `aspect` | `9:16` | `9:16` `16:9` `1:1` `source` |
| `resolution` | `1080p` | `1080p` `720p` `480p`（映射：9:16→1080×1920/720×1280/480×854；16:9→1920×1080/1280×720/854×480；1:1→1080²/720²/480²） |
| `transition` | `fade`（空串视为 `none`） | `none` `fade` `dissolve` `fadeblack` `wipeleft` `slideleft` `circleopen` |
| `transition_duration` | `0.5` | 0..2 秒；`transition=none` 时强制为 0；非 none 时必须 > 0 |
| `title_mode` | `none` | `none` `burn` `subtitle`；非 none 时标题表不能为空 |
| `titles` | `[]` | 字符串数组或换行分隔文本；逐行 `strip` 并去掉 BOM，忽略空行 |
| `bgm_volume` | `0.25` | 0..1 |
| `original_volume` | `1.0` | 0..1 |
| `variant_mirror` / `variant_color` / `variant_speed` | `false` | 布尔（字符串 `1/true/yes/on` 视为真） |
| `speed_factor` | `1.08` | 0.8..1.25 且与 1.0 相差 ≥ 0.01，否则报错 |
| `name_prefix` | `mix` | 去除 `< > : " / \ | ? *` 与控制字符，去首尾空格/点，最长 30，空则 `mix` |

校验错误返回 `{message, hint}`（中文、可行动）。缺失/不存在目录、正文为空、BGM 无音频等均属校验错误。

### 1.3 配对与变体轮转（确定性）

1. 组合列表 = `hooks × bodies × endings`（外层 hook、内层 ending；空角色视为单个 `None` 占位）。
2. 启用变体按固定顺序 `[mirror, color, speed]`；`k` 为启用数量；`pattern_count = 1 if k == 0 else 2^k`。
3. 对第 `i` 条（0 起）：
   - `combo_index = i % len(combos)`，`cycle = i // len(combos)`
   - `mask = 0`（`k == 0` 或 `cycle == 0`），否则 `mask = ((cycle - 1) % (pattern_count - 1)) + 1`
   - 第 `bit` 个启用变体按 `mask & (1 << bit)` 开启；`speed` 关闭为 `1.0`，开启为 `speed_factor`
4. `filename = f"{name_prefix}_{i+1:03d}.mp4"`；`title = titles[i % len(titles)]`（无标题为空串）；`bgm = bgms[i % len(bgms)]`（无则 `null`）。
5. `segments` 顺序固定为 hook（若有）→ body → ending（若有）。

### 1.4 摘要与警告

`summary` 含 `count / distinct_max / combinations_total / variant_patterns / variants_enabled / hook_count / body_count / ending_count / bgm_count / title_count / aspect / resolution / transition / transition_duration / title_mode / warnings`。

`distinct_max = combinations_total × pattern_count`。警告文案（按顺序追加）：

- `hooks_dir` 设置但无视频：「钩子」文件夹里没有视频文件，已忽略该文件夹。
- `endings_dir` 设置但无视频：「结尾」文件夹里没有视频文件，已忽略该文件夹。
- `count > distinct_max`：素材组合与变体合计只能产生 N 条不同成片，当前 M 条中会有重复……
- 标题表非空且 `count > len(titles)`：标题表只有 N 条，超出的成片会循环使用前面的标题。
- `transition != none` 且时长 > 1.5：转场时长较长……
- 有 BGM 且 `original_volume <= 0`：原声音量为 0，成片只保留配乐。

契约视图（legacy seam 输出）中素材用 `material`（文件名）表示，不包含绝对路径。

## 2. 渲染规格（`mixfleet.render-spec`）

输入：`config` 子集（`aspect`、`resolution`、`transition`、`transition_duration`、`title_mode`、`original_volume`、`bgm_volume`）、`item`（`index`、`filename`、`title`、`segments[{role, material}]`、`variant{mirror,color,speed}`、`bgm`）、每个分段的 `probes`（`duration`、`width`、`height`、`has_audio`）、可选字体引用。路径统一用令牌：`<FFMPEG>`、`<ASSETS>`、`<OUT>`、`<FONT>`。

### 2.1 尺寸、时长与校验

- 目标尺寸：`aspect=source` 取第一段探测尺寸并向下取偶（最小 2）；否则按 §1.2 映射。
- 单段 (`n == 1`) 强制 `transition = none`、`d = 0`；否则 `d = transition_duration`。
- `d >= min(probe.duration) - 0.05` → 错误「素材时长过短（… 秒），放不下 … 秒的转场。」（文案含「素材时长过短」）。
- `speed = variant.speed`（缺省 1.0）；`base_duration = Σ probe.duration - (n-1)*d`；`total_duration = base_duration / speed`；≤ 0.1 报错。
- 输出 `fps = 30`；`expected_duration = total_duration`（契约 JSON 保留 3 位小数）。

### 2.2 滤镜图（语义，Android 需等价实现）

每个分段 `i`：

- 视频：`scale=W:H:force_original_aspect_ratio=increase:flags=bicubic,crop=W:H,fps=30,setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS`
- 音频（有音轨）：`aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS,apad,atrim=start=0:end={dur}`
- 无音轨：`anullsrc=r=48000:cl=stereo,atrim=start=0:end={dur},asetpts=PTS-STARTPTS`（静音源也必须有音轨）

拼接：

- `n == 1`：`v0` + `a0`
- `transition == none`：视频 `concat=n=N:v=1:a=0`，音频 `concat=n=N:v=0:a=1`
- 有转场：视频链 `xfade=transition={transition}:duration={d}:offset=Σ(prev_dur)-d`，音频链 `acrossfade=d={d}:c1=tri:c2=tri`

视频后处理顺序（缺席则 `null`）：`mirror → hflip`；`color → eq=contrast=1.06:saturation=1.16:brightness=0.015`；`speed != 1 → setpts=PTS/{speed:.4f}`；标题 `drawtext`（见 §2.3）。

音频后处理：`speed != 1 → atempo={speed:.4f}`；`volume={original_volume:.3f}`。有 BGM 时：

- BGM 输入：`-stream_loop -1 -i <ASSETS>/<bgm>`；滤镜 `aresample=48000,aformat=fltp stereo,asetpts=PTS-STARTPTS,atrim=start=0:end={total},volume={bgm_volume},afade=t=out:st={total-fade_d}:d={fade_d}`，`fade_d = min(1.0, total/4)`
- 混音：`amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95:level=disabled`

### 2.3 标题 / 字幕

- 无字体且需要绘制标题 → 错误「找不到可用的中文字体，无法把标题烧录进视频。」（含「找不到可用的中文字体」）。
- 换行：先压缩空白；中文等宽字符（`ord > 0x2E7F`）计 1.0、其它字符计 0.56；按 `max_units` 折行，最多 `max_lines` 行，超出截断末行并追加 `…`。
  - `burn`：`fontsize = max(26, round(min(W,H)*0.066))`，`max_units = int(W*0.86/fontsize)`，`max_lines = 3`，`y = h*0.10`
  - `subtitle`：`fontsize = max(18, round(min(W,H)*0.040))`，`max_units = int(W*0.90/fontsize)`，`max_lines = 2`，`y = h-text_h-h*0.10`
- `drawtext` 固定参数：`fontcolor=white:box=1:boxcolor=black@0.58:boxborderw=max(7,fontsize//4):x=(w-text_w)/2:line_spacing=max(6,fontsize//5):fix_bounds=1:expansion=none`；标题文本写入工作目录 `title_{index:03d}.txt`（UTF-8）。
- 仅当 `title_mode != none` 且标题非空时绘制；有标题时输出参数追加 `-metadata title={title}`。

### 2.4 输出编码参数

```
-y -hide_banner -loglevel info -nostats -progress pipe:1
[-stream_loop -1] -i <inputs...>
-filter_complex <graph>
-map [vout] -map [aout]
-c:v libx264 -preset veryfast -crf 21 -pix_fmt yuv420p -r 30
-c:a aac -b:a 160k -ar 48000 -ac 2
-t {total_duration:.3f} -movflags +faststart
[-metadata title=...]
-f mp4 <OUT>/<filename>
```

这些编码参数是与 Android 原生 FFmpeg 一致性的基线（见 #10）。

## 3. 黄金基线（`contracts/golden/`）

| 文件 | 内容 | 生成方式 |
| --- | --- | --- |
| `assets.fixture.json` | 规范素材夹具（名称、时长、尺寸、颜色、音轨） | 固定参数，见文件 |
| `mix_plan.golden.json` | 规范夹具 + 固定选项下的完整计划契约视图（素材名令牌化） | `python contracts/tools/generate_golden.py --write` |
| `render_spec.golden.json` | 2 个规范条目的完整渲染规格（`args` / `filter_complex` / 标题文件内容） | 同上 |
| `artifact_baseline.golden.json` | 2 条规范成片的 ffprobe 结构参数 + 帧采样哈希（16×16 灰度） | 同上（真实 FFmpeg 渲染） |

### 成片比对容差（文档化）

| 维度 | 桌面 → 桌面（复现） | 桌面 ↔ Android（一致性） |
| --- | --- | --- |
| 宽、高、fps、视频编码、像素格式、音频流存在性、音频编码 / 采样率 / 声道 | 精确一致 | 精确一致 |
| 时长 | ±0.15 s | ±0.15 s（建议 ±0.2 s，需在 #10 记录实测） |
| 16×16 灰度帧采样（每片 2 帧：`t=0.25T`、`t=0.60T`） | 平均绝对差 ≤ 10（0..255），离群像素（差 > 48）比例 ≤ 0.12 | 沿用同一阈值，若 FFmpeg 版本差异导致超限需在 #10 文档化新阈值 |

另记录每帧 `sha256`（解码后 16×16 灰度原始字节）用于同一工具链下的精确复现检查；跨工具链比较以灰度平均绝对差与离群比例为准。生成脚本 `--check` 会在临时目录重新渲染并与基线按上述容差比对。
