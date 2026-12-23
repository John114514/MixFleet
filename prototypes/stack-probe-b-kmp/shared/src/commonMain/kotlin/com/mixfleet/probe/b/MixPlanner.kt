package com.mixfleet.probe.b

import kotlinx.serialization.json.*
import kotlin.math.abs
import kotlin.math.round

/** Pure deterministic mix planner over logical material names (contract v1). */
object MixPlanner {
    val VIDEO_EXTS = setOf(".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".ts", ".wmv", ".mpg", ".mpeg")
    val AUDIO_EXTS = setOf(".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".wma", ".opus")
    val ASPECT_CHOICES = listOf("9:16", "16:9", "1:1", "source")
    val RESOLUTIONS = mapOf(
        "1080p" to mapOf("9:16" to (1080 to 1920), "16:9" to (1920 to 1080), "1:1" to (1080 to 1080)),
        "720p" to mapOf("9:16" to (720 to 1280), "16:9" to (1280 to 720), "1:1" to (720 to 720)),
        "480p" to mapOf("9:16" to (480 to 854), "16:9" to (854 to 480), "1:1" to (480 to 480)),
    )
    val TRANSITIONS = listOf("none", "fade", "dissolve", "fadeblack", "wipeleft", "slideleft", "circleopen")
    val TITLE_MODES = listOf("none", "burn", "subtitle")
    val VARIANTS = listOf("mirror", "color", "speed")
    const val MAX_COUNT = 200

    /** Matches Python's natural_key: digit runs compare numerically, others case-insensitively. */
    fun naturalCompare(a: String, b: String): Int {
        val ta = naturalTokens(a)
        val tb = naturalTokens(b)
        val n = minOf(ta.size, tb.size)
        for (i in 0 until n) {
            val na = ta[i].toBigIntegerOrNull()
            val nb = tb[i].toBigIntegerOrNull()
            val cmp = when {
                na != null && nb != null -> na.compareTo(nb)
                na != null -> -1
                nb != null -> 1
                else -> ta[i].compareTo(tb[i])
            }
            if (cmp != 0) return cmp
        }
        return ta.size.compareTo(tb.size)
    }

    private fun naturalTokens(text: String): List<String> {
        val lower = text.lowercase()
        val tokens = mutableListOf<String>()
        var i = 0
        while (i < lower.length) {
            val start = i
            val digitRun = lower[i].isDigit()
            while (i < lower.length && lower[i].isDigit() == digitRun) i++
            tokens.add(lower.substring(start, i))
        }
        return tokens
    }

    fun filterAndSort(names: List<String>, exts: Set<String>): List<String> =
        names.filter { name -> !name.startsWith(".") && exts.contains(extensionOf(name)) }
            .sortedWith { a, b -> naturalCompare(a, b) }

    private fun extensionOf(name: String): String {
        val idx = name.lastIndexOf('.')
        return if (idx < 0) "" else name.substring(idx).lowercase()
    }

    private fun roundTo(value: Double, digits: Int): Double {
        val p = pow10(digits)
        return round(value * p) / p
    }

    private fun pow10(n: Int): Double {
        var v = 1.0
        repeat(n) { v *= 10.0 }
        return v
    }

    fun asText(element: JsonElement?): String? = when (element) {
        null, JsonNull -> null
        is JsonPrimitive -> element.contentOrNull
        else -> element.toString()
    }

    fun asDouble(element: JsonElement?, default: Double, name: String): Double {
        val text = asText(element)?.trim()
        if (text.isNullOrEmpty()) return default
        val value = text.toDoubleOrNull()
            ?: throw ContractException("$name 必须是数字。", "请填写有效的数值。")
        return value
    }

    fun asBool(element: JsonElement?): Boolean {
        val primitive = element as? JsonPrimitive ?: return false
        val text = primitive.contentOrNull?.trim()?.lowercase() ?: return false
        return when (text) {
            "true", "1", "yes", "on" -> true
            "false", "0", "no", "off" -> false
            else -> text.toDoubleOrNull()?.let { it != 0.0 } ?: false
        }
    }

    fun parseTitles(raw: JsonElement?, rawText: JsonElement? = null): List<String> {
        val lines = when (raw) {
            is JsonArray -> raw.mapNotNull { asText(it) }
            is JsonPrimitive -> raw.contentOrNull?.lineSequence()?.toList() ?: emptyList()
            else -> rawText?.let { asText(it)?.lineSequence()?.toList() } ?: emptyList()
        }
        return lines.map { it.trim().removePrefix("\uFEFF").trim() }.filter { it.isNotEmpty() }
    }

    private fun safePrefix(value: JsonElement?): String {
        var prefix = (asText(value) ?: "mix").trim().ifEmpty { "mix" }
        val bad = setOf('<', '>', ':', '"', '/', '\\', '|', '?', '*')
        prefix = prefix.filter { it !in bad && it.code >= 32 }.trim().trim('.', ' ')
        return prefix.take(30).ifEmpty { "mix" }
    }

    fun normalizeOptions(raw: JsonObject): PlanOptions {
        val countElement = raw["count"]
        val count = countElement?.let { asText(it)?.toIntOrNull() } ?: if (countElement == null) 1 else
            throw ContractException("生成条数必须是整数。", "请输入 1 到 200 之间的整数。")
        if (count < 1 || count > MAX_COUNT) {
            throw ContractException(
                "生成条数需在 1 到 $MAX_COUNT 之间。",
                "一次生成太多会占用大量磁盘和时间，建议分批。",
            )
        }

        val aspect = asText(raw["aspect"]) ?: "9:16"
        if (aspect !in ASPECT_CHOICES) {
            throw ContractException("画幅选项无效。", "可选：${ASPECT_CHOICES.joinToString(" / ")}")
        }
        val resolution = asText(raw["resolution"]) ?: "1080p"
        if (resolution !in RESOLUTIONS) {
            throw ContractException("清晰度选项无效。", "可选：${RESOLUTIONS.keys.joinToString(" / ")}")
        }
        val transition = asText(raw["transition"])?.ifEmpty { "none" } ?: "fade"
        if (transition !in TRANSITIONS) {
            throw ContractException("转场类型无效。", "可选：${TRANSITIONS.joinToString(" / ")}")
        }
        var td = asDouble(raw["transition_duration"], 0.5, "转场时长")
        if (td < 0.0 || td > 2.0) throw ContractException("转场时长需在 0 到 2 秒之间。")
        if (transition == "none") {
            td = 0.0
        } else if (td <= 0.0) {
            throw ContractException(
                "已选择转场效果，转场时长必须大于 0 秒。",
                "不想使用转场时，请把转场类型改为「无」。",
            )
        }

        val titleMode = asText(raw["title_mode"])?.ifEmpty { "none" } ?: "none"
        if (titleMode !in TITLE_MODES) {
            throw ContractException("标题呈现方式无效。", "可选：${TITLE_MODES.joinToString(" / ")}")
        }
        val titles = parseTitles(raw["titles"], raw["titles_text"])
        if (titleMode != "none" && titles.isEmpty()) {
            throw ContractException(
                "已选择标题呈现方式，但标题表是空的。",
                "请粘贴至少一行标题，或导入 TXT 标题表；不需要标题时请选择「不显示标题」。",
            )
        }

        val bgmVolume = asDouble(raw["bgm_volume"], 0.25, "配乐音量")
        val originalVolume = asDouble(raw["original_volume"], 1.0, "原声音量")
        if (bgmVolume !in 0.0..1.0 || originalVolume !in 0.0..1.0) {
            throw ContractException("音量需在 0% 到 100% 之间。")
        }
        val speedFactor = asDouble(raw["speed_factor"], 1.08, "变速倍率")
        if (speedFactor !in 0.8..1.25 || abs(speedFactor - 1.0) < 0.01) {
            throw ContractException(
                "变速倍率需在 0.8 到 1.25 之间，且不能等于 1.0。",
                "轻微变速即可，过大容易影响观感和音频音调。",
            )
        }

        return PlanOptions(
            count = count,
            aspect = aspect,
            resolution = resolution,
            transition = transition,
            transitionDuration = roundTo(td, 2),
            titleMode = titleMode,
            titles = titles,
            bgm = false, // filled from material listing
            bgmVolume = roundTo(bgmVolume, 3),
            originalVolume = roundTo(originalVolume, 3),
            variantMirror = asBool(raw["variant_mirror"]),
            variantColor = asBool(raw["variant_color"]),
            variantSpeed = asBool(raw["variant_speed"]),
            speedFactor = roundTo(speedFactor, 3),
            namePrefix = safePrefix(raw["name_prefix"]),
        )
    }

    fun targetSize(options: PlanOptions, firstSize: Pair<Int, Int>? = null): Pair<Int, Int> {
        if (options.aspect == "source") {
            val (w, h) = firstSize ?: return 1080 to 1920
            return maxOf(2, w - w % 2) to maxOf(2, h - h % 2)
        }
        return RESOLUTIONS.getValue(options.resolution).getValue(options.aspect)
    }

    /**
     * Contract entry point: consumes the logical case input
     * {materials: {group: [filename]}, empty_dirs: [...], options: {...}}.
     */
    fun planContract(input: JsonObject): MixPlan {
        val materials = input["materials"] as? JsonObject ?: JsonObject(emptyMap())
        val emptyDirs = (input["empty_dirs"] as? JsonArray)?.mapNotNull { asText(it) }?.toSet() ?: emptySet()
        val options = normalizeOptions(input["options"] as? JsonObject ?: JsonObject(emptyMap()))

        fun groupNames(key: String, exts: Set<String>): List<String> {
            val arr = materials[key] as? JsonArray
                ?: if (key in emptyDirs) return emptyList()
                else if (key == "bodies") {
                    throw ContractException("文件夹不存在：bodies", "请检查路径是否填写正确，或重新选择文件夹。")
                } else return emptyList()
            return filterAndSort(arr.mapNotNull { asText(it) }, exts)
        }

        val hooks = groupNames("hooks", VIDEO_EXTS)
        val bodies = groupNames("bodies", VIDEO_EXTS)
        val endings = groupNames("endings", VIDEO_EXTS)
        val bgms = groupNames("bgm", AUDIO_EXTS)
        if (bodies.isEmpty()) {
            throw ContractException("「正文」文件夹里没有找到视频文件。", "支持的格式：${VIDEO_EXTS.sorted().joinToString(", ")}")
        }
        if ("bgm" in materials && bgms.isEmpty()) {
            throw ContractException("BGM 文件夹里没有找到音频文件。", "支持的格式：${AUDIO_EXTS.sorted().joinToString(", ")}")
        }

        val hookChoices: List<String?> = if (hooks.isEmpty()) listOf(null) else hooks
        val endingChoices: List<String?> = if (endings.isEmpty()) listOf(null) else endings
        val combos = mutableListOf<Triple<String?, String, String?>>()
        for (h in hookChoices) for (b in bodies) for (e in endingChoices) combos.add(Triple(h, b, e))

        val enabled = VARIANTS.filter {
            when (it) {
                "mirror" -> options.variantMirror
                "color" -> options.variantColor
                else -> options.variantSpeed
            }
        }
        val k = enabled.size
        val patternCount = if (k == 0) 1 else 1 shl k
        val distinctMax = combos.size * patternCount

        val warnings = mutableListOf<String>()
        if ("hooks" in emptyDirs) warnings.add("「钩子」文件夹里没有视频文件，已忽略该文件夹。")
        if ("endings" in emptyDirs) warnings.add("「结尾」文件夹里没有视频文件，已忽略该文件夹。")
        if (options.count > distinctMax) {
            warnings.add(
                "素材组合与变体合计只能产生 $distinctMax 条不同成片，当前 ${options.count} 条中会有重复。" +
                    "建议增加素材，或开启更多变体开关。",
            )
        }
        if (options.titles.isNotEmpty() && options.count > options.titles.size) {
            warnings.add("标题表只有 ${options.titles.size} 条，超出的成片会循环使用前面的标题。")
        }
        if (options.transition != "none" && options.transitionDuration > 1.5) {
            warnings.add("转场时长较长，单条成片节奏会明显变慢。")
        }
        if (bgms.isNotEmpty() && options.originalVolume <= 0.0) {
            warnings.add("原声音量为 0，成片只保留配乐。")
        }

        val items = (0 until options.count).map { i ->
            val comboIndex = i % combos.size
            val cycle = i / combos.size
            val (h, b, e) = combos[comboIndex]
            val mask = if (k == 0 || cycle == 0) 0 else ((cycle - 1) % (patternCount - 1)) + 1
            var mirror = false
            var color = false
            var speed = 1.0
            enabled.forEachIndexed { bit, name ->
                val on = mask and (1 shl bit) != 0
                when (name) {
                    "mirror" -> mirror = on
                    "color" -> color = on
                    "speed" -> speed = if (on) options.speedFactor else 1.0
                }
            }
            val segments = buildList {
                if (h != null) add(SegmentSpec("hook", h))
                add(SegmentSpec("body", b))
                if (e != null) add(SegmentSpec("ending", e))
            }
            PlanItem(
                index = i + 1,
                filename = "${options.namePrefix}_${(i + 1).toString().padStart(3, '0')}.mp4",
                title = if (options.titles.isEmpty()) "" else options.titles[i % options.titles.size],
                segments = segments,
                variant = VariantSpec(mirror, color, speed),
                bgm = if (bgms.isEmpty()) null else bgms[i % bgms.size],
                comboIndex = comboIndex,
                cycle = cycle,
            )
        }

        return MixPlan(
            options = options.copy(bgm = bgms.isNotEmpty()),
            items = items,
            summary = PlanSummary(
                count = items.size,
                distinctMax = distinctMax,
                combinationsTotal = combos.size,
                variantPatterns = patternCount,
                variantsEnabled = enabled,
                hookCount = hooks.size,
                bodyCount = bodies.size,
                endingCount = endings.size,
                bgmCount = bgms.size,
                titleCount = options.titles.size,
                aspect = options.aspect,
                resolution = options.resolution,
                transition = options.transition,
                transitionDuration = options.transitionDuration,
                titleMode = options.titleMode,
                warnings = warnings,
            ),
        )
    }
}
