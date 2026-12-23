package com.mixfleet.probe.b

import kotlinx.serialization.json.*
import kotlin.math.abs
import kotlin.math.round

/** Pure FFmpeg render-spec builder (contract v1). Produces token paths by default; no platform I/O. */
object RenderSpecBuilder {
    const val FPS = 30

    private fun fmt(value: Double, digits: Int): String {
        val p = when (digits) {
            3 -> 1000L
            4 -> 10000L
            else -> 100L
        }
        val negative = value < 0.0
        val scaled = round(abs(value) * p).toLong()
        val intPart = scaled / p
        val fracPart = scaled % p
        val sign = if (negative && scaled != 0L) "-" else ""
        return if (digits == 0) "$sign$intPart" else "$sign$intPart.${fracPart.toString().padStart(digits, '0')}"
    }

    private fun charUnits(ch: Char): Double = if (ch.code > 0x2E7F) 1.0 else 0.56

    fun wrapTitle(text: String, maxUnits: Int, maxLines: Int = 3): String {
        val cleaned = text.trim().replace(Regex("\\s+"), " ")
        if (cleaned.isEmpty()) return ""
        val limit = maxOf(4, maxUnits)
        val lines = mutableListOf<String>()
        var current = ""
        var units = 0.0
        for (ch in cleaned) {
            val w = charUnits(ch)
            if (current.isNotEmpty() && units + w > limit) {
                lines.add(current.trimEnd())
                current = ch.toString()
                units = w
            } else {
                current += ch
                units += w
            }
        }
        if (current.isNotBlank()) lines.add(current.trimEnd())
        if (lines.size > maxLines) {
            val trimmed = lines.take(maxLines).toMutableList()
            var last = trimmed.last()
            while (last.isNotEmpty() && last.sumOf { charUnits(it) } + 1 > limit) {
                last = last.dropLast(1)
            }
            trimmed[trimmed.size - 1] = last.trimEnd() + "…"
            return trimmed.joinToString("\n")
        }
        return lines.joinToString("\n")
    }

    private fun titleMetrics(mode: String, width: Int, height: Int): Triple<Int, Int, Int> {
        val base = minOf(width, height)
        return if (mode == "burn") {
            val fontSize = maxOf(26, round(base * 0.066).toInt())
            Triple(fontSize, (width * 0.86 / fontSize).toInt(), 3)
        } else {
            val fontSize = maxOf(18, round(base * 0.040).toInt())
            Triple(fontSize, (width * 0.90 / fontSize).toInt(), 2)
        }
    }

    private fun escapePathForFilter(path: String): String = path.replace("\\", "/").replace(":", "\\:")

    private fun drawtextFilter(font: String, textFile: String, mode: String, width: Int, height: Int): String {
        val (fontSize, _, _) = titleMetrics(mode, width, height)
        val yExpr = if (mode == "burn") "h*0.10" else "h-text_h-h*0.10"
        val border = maxOf(7, fontSize / 4)
        val lineSpacing = maxOf(6, fontSize / 5)
        return "drawtext=fontfile='${escapePathForFilter(font)}':textfile='$textFile':expansion=none:" +
            "fontsize=$fontSize:fontcolor=white:box=1:boxcolor=black@0.58:" +
            "boxborderw=$border:x=(w-text_w)/2:y=$yExpr:line_spacing=$lineSpacing:fix_bounds=1"
    }

    fun build(
        config: JsonObject,
        item: JsonObject,
        probes: List<Probe>,
        ffmpeg: String = "<FFMPEG>",
        assetsDir: String = "<ASSETS>",
        outDir: String = "<OUT>",
        font: String? = "<FONT>",
    ): RenderSpec {
        val segments = item["segments"] as? JsonArray
            ?: throw ContractException("该成片没有可用的素材分段。")
        val n = segments.size
        if (n == 0) throw ContractException("该成片没有可用的素材分段。")
        if (probes.size != n) throw ContractException("素材探测结果与分段数量不一致，无法生成。")

        val aspect = MixPlanner.asText(config["aspect"]) ?: "9:16"
        val resolution = MixPlanner.asText(config["resolution"]) ?: "1080p"
        val (width, height) = if (aspect == "source") {
            MixPlanner.targetSize(
                PlanOptions(
                    count = 1, aspect = aspect, resolution = resolution, transition = "none",
                    transitionDuration = 0.0, titleMode = "none", titles = emptyList(), bgm = false,
                    bgmVolume = 0.25, originalVolume = 1.0, variantMirror = false, variantColor = false,
                    variantSpeed = false, speedFactor = 1.08, namePrefix = "mix",
                ),
                probes[0].width to probes[0].height,
            )
        } else {
            MixPlanner.targetSize(
                PlanOptions(
                    count = 1, aspect = aspect, resolution = resolution, transition = "none",
                    transitionDuration = 0.0, titleMode = "none", titles = emptyList(), bgm = false,
                    bgmVolume = 0.25, originalVolume = 1.0, variantMirror = false, variantColor = false,
                    variantSpeed = false, speedFactor = 1.08, namePrefix = "mix",
                ),
            )
        }

        val transition = if (n > 1) (MixPlanner.asText(config["transition"]) ?: "none") else "none"
        val d = if (transition != "none") MixPlanner.asDouble(config["transition_duration"], 0.5, "转场时长") else 0.0
        if (transition != "none") {
            val shortest = probes.minOf { it.duration }
            if (d >= shortest - 0.05) {
                throw ContractException(
                    "素材时长过短（${fmt(shortest, 2)} 秒），放不下 ${fmt(d, 2)} 秒的转场。",
                    "请缩短转场时长，或换用更长的素材。",
                )
            }
        }

        val variant = item["variant"] as? JsonObject ?: JsonObject(emptyMap())
        val speed = MixPlanner.asDouble(variant["speed"], 1.0, "变速倍率").let { if (it == 0.0) 1.0 else it }
        val baseDuration = probes.sumOf { it.duration } - (n - 1) * d
        val totalDuration = baseDuration / speed
        if (totalDuration <= 0.1) throw ContractException("成片时长过短，请检查素材时长与转场设置。")

        val inputs = mutableListOf<String>()
        for (seg in segments) {
            val material = MixPlanner.asText(seg.jsonObject["material"])
                ?: MixPlanner.asText(seg.jsonObject["file"])
                ?: throw ContractException("素材分段缺少文件名。")
            val ref = if (material.startsWith("<") || material.contains("/") || material.contains("\\")) {
                material
            } else "$assetsDir/$material"
            inputs += listOf("-i", ref)
        }
        val bgmName = MixPlanner.asText(item["bgm"])
        val bgmIndex: Int? = if (bgmName.isNullOrEmpty()) null else {
            val ref = if (bgmName.startsWith("<") || bgmName.contains("/") || bgmName.contains("\\")) {
                bgmName
            } else "$assetsDir/$bgmName"
            inputs += listOf("-stream_loop", "-1", "-i", ref)
            n
        }

        val filters = mutableListOf<String>()
        for (i in 0 until n) {
            val probe = probes[i]
            filters.add(
                "[$i:v:0]scale=$width:$height:force_original_aspect_ratio=increase:flags=bicubic," +
                    "crop=$width:$height,fps=$FPS,setsar=1,format=yuv420p,settb=AVTB,setpts=PTS-STARTPTS[v$i]",
            )
            if (probe.hasAudio) {
                filters.add(
                    "[$i:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo," +
                        "asetpts=PTS-STARTPTS,apad,atrim=start=0:end=${fmt(probe.duration, 3)}[a$i]",
                )
            } else {
                filters.add(
                    "anullsrc=r=48000:cl=stereo,atrim=start=0:end=${fmt(probe.duration, 3)},asetpts=PTS-STARTPTS[a$i]",
                )
            }
        }

        val (videoLabel, audioLabel) = when {
            n == 1 -> "v0" to "a0"
            transition == "none" -> {
                filters.add((0 until n).joinToString("") { "[v$it]" } + "concat=n=$n:v=1:a=0[vj]")
                filters.add((0 until n).joinToString("") { "[a$it]" } + "concat=n=$n:v=0:a=1[aj]")
                "vj" to "aj"
            }
            else -> {
                var prevV = "v0"
                var offset = 0.0
                for (i in 1 until n) {
                    offset += probes[i - 1].duration - d
                    val out = "vx$i"
                    filters.add(
                        "[$prevV][v$i]xfade=transition=$transition:duration=${fmt(d, 3)}:offset=${fmt(offset, 3)}[$out]",
                    )
                    prevV = out
                }
                var prevA = "a0"
                for (i in 1 until n) {
                    val out = "ax$i"
                    filters.add("[$prevA][a$i]acrossfade=d=${fmt(d, 3)}:c1=tri:c2=tri[$out]")
                    prevA = out
                }
                prevV to prevA
            }
        }

        val vSteps = mutableListOf<String>()
        if (MixPlanner.asBool(variant["mirror"])) vSteps.add("hflip")
        if (MixPlanner.asBool(variant["color"])) vSteps.add("eq=contrast=1.06:saturation=1.16:brightness=0.015")
        if (abs(speed - 1.0) > 1e-6) vSteps.add("setpts=PTS/${fmt(speed, 4)}")

        val titleMode = MixPlanner.asText(config["title_mode"]) ?: "none"
        val rawTitle = MixPlanner.asText(item["title"])?.trim() ?: ""
        var titleText: String? = null
        var titleFile: String? = null
        if (titleMode != "none" && rawTitle.isNotEmpty()) {
            if (font == null) {
                throw ContractException(
                    "找不到可用的中文字体，无法把标题烧录进视频。",
                    "请在「设置」里指定字体文件（ttf/ttc），或把标题呈现改为「不显示标题」。",
                )
            }
            val (_, maxUnits, maxLines) = titleMetrics(titleMode, width, height)
            val wrapped = wrapTitle(rawTitle, maxUnits, maxLines)
            if (wrapped.isNotEmpty()) {
                val index = (MixPlanner.asText(item["index"]) ?: "1").toIntOrNull() ?: 1
                titleFile = "title_${index.toString().padStart(3, '0')}.txt"
                titleText = wrapped
                vSteps.add(drawtextFilter(font, titleFile!!, titleMode, width, height))
            }
        }
        if (vSteps.isEmpty()) vSteps.add("null")
        filters.add("[$videoLabel]${vSteps.joinToString(",")}[vout]")

        val origVol = MixPlanner.asDouble(config["original_volume"], 1.0, "原声音量")
        val bgmVol = MixPlanner.asDouble(config["bgm_volume"], 0.25, "配乐音量")
        val aSteps = mutableListOf<String>()
        if (abs(speed - 1.0) > 1e-6) aSteps.add("atempo=${fmt(speed, 4)}")
        aSteps.add("volume=${fmt(origVol, 3)}")
        if (bgmIndex != null) {
            filters.add("[$audioLabel]${aSteps.joinToString(",")}[aorig]")
            val fadeD = minOf(1.0, totalDuration / 4.0)
            val fadeStart = maxOf(0.0, totalDuration - fadeD)
            filters.add(
                "[$bgmIndex:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo," +
                    "asetpts=PTS-STARTPTS,atrim=start=0:end=${fmt(totalDuration, 3)},volume=${fmt(bgmVol, 3)}," +
                    "afade=t=out:st=${fmt(fadeStart, 3)}:d=${fmt(fadeD, 3)}[abgm]",
            )
            filters.add(
                "[aorig][abgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0," +
                    "alimiter=limit=0.95:level=disabled[aout]",
            )
        } else {
            filters.add("[$audioLabel]${aSteps.joinToString(",")}[aout]")
        }

        val filterComplex = filters.joinToString(";")
        val filename = MixPlanner.asText(item["filename"]) ?: "mix_001.mp4"
        val output = "$outDir/$filename"
        val args = buildList {
            add(ffmpeg)
            addAll(listOf("-y", "-hide_banner", "-loglevel", "info", "-nostats", "-progress", "pipe:1"))
            addAll(inputs)
            addAll(listOf("-filter_complex", filterComplex, "-map", "[vout]", "-map", "[aout]"))
            addAll(listOf("-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", "$FPS"))
            addAll(listOf("-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"))
            addAll(listOf("-t", fmt(totalDuration, 3), "-movflags", "+faststart"))
            if (rawTitle.isNotEmpty()) addAll(listOf("-metadata", "title=$rawTitle"))
            addAll(listOf("-f", "mp4", output))
        }

        return RenderSpec(
            width = width,
            height = height,
            fps = FPS,
            expectedDuration = round(totalDuration * 1000.0) / 1000.0,
            filterComplex = filterComplex,
            args = args,
            titleText = titleText,
            titleFile = titleFile,
        )
    }
}
