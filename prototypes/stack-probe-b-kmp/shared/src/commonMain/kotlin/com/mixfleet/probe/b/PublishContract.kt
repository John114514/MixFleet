package com.mixfleet.probe.b

import kotlinx.serialization.json.*

/** Publish platform capabilities, validation, receipt state machine and failure hints (contract v1). */
object PublishContract {
    val PLATFORMS: List<PlatformSpec> = listOf(
        PlatformSpec("douyin", "抖音", "primary", true, description = "抖音创作者中心，支持视频定时发布。"),
        PlatformSpec("xiaohongshu", "小红书", "primary", true, titleMax = 20, tagsMax = 10,
            description = "小红书创作服务平台，标题最多 20 字、话题最多 10 个。"),
        PlatformSpec("tencent", "视频号", "primary", true, description = "微信视频号，支持定时发布。"),
        PlatformSpec("kuaishou", "快手", "fallback", true, description = "快手创作者平台（备用平台），支持定时发布。"),
        PlatformSpec("baijiahao", "百家号", "fallback", false, description = "百家号（备用平台），暂不支持定时发布。"),
    )
    private val BY_KEY = PLATFORMS.associateBy { it.key }
    private val aliasBad = Regex("[\\\\/:*?\"<>|\\x00-\\x1f]")

    fun getPlatform(key: String): PlatformSpec = BY_KEY[key]
        ?: throw ContractException("不支持的平台：$key", "首版支持抖音、小红书、视频号，以及备用的快手、百家号。")

    fun platformsPublic(): List<PlatformSpec> = PLATFORMS

    fun parseTags(raw: JsonElement?): List<String> {
        if (raw == null || raw is JsonNull) return emptyList()
        val items = when (raw) {
            is JsonArray -> raw.mapNotNull { MixPlanner.asText(it) }
            else -> (MixPlanner.asText(raw) ?: "").split(Regex("[,，\\s]+"))
        }
        val result = mutableListOf<String>()
        for (item in items) {
            val tag = item.trim().dropWhile { it == '#' }.trim()
            if (tag.isNotEmpty() && tag !in result) result.add(tag)
        }
        return result
    }

    fun validateFields(spec: PlatformSpec, title: String, desc: String, tags: List<String>): Triple<String, String, List<String>> {
        val t = title.trim()
        val d = desc.trim()
        if (t.isEmpty()) {
            throw ContractException(
                "请填写发布到「${spec.name}」的标题。",
                "标题必填；可以先在混剪任务里配置标题表，成片会自动带上标题。",
            )
        }
        if (spec.titleMax != null && t.length > spec.titleMax) {
            throw ContractException(
                "「${spec.name}」标题最多 ${spec.titleMax} 个字符，当前 ${t.length} 个。",
                "请精简标题后重试（平台会截断超长标题，这里直接拦截以免发布后不一致）。",
            )
        }
        if (spec.tagsMax != null && tags.size > spec.tagsMax) {
            throw ContractException(
                "「${spec.name}」话题标签最多 ${spec.tagsMax} 个，当前 ${tags.size} 个。",
                "请删减部分话题标签后重试。",
            )
        }
        return Triple(t, d, tags)
    }

    fun validateAlias(platform: String, alias: String): String {
        getPlatform(platform) // ensure platform exists
        val a = alias.trim()
        if (a.isEmpty()) {
            throw ContractException("请填写账号别名。", "别名只保存在本机，用来区分同一平台的不同账号，例如「主号」「小号 A」。")
        }
        if (a.length > 30) throw ContractException("账号别名最多 30 个字符。")
        if (aliasBad.containsMatchIn(a) || a == "." || a == ".." || a.startsWith(".")) {
            throw ContractException(
                "账号别名不能包含 \\ / : * ? \" < > | 等特殊字符，也不能以点开头。",
                "建议使用中文、字母、数字和短横线，例如「主号-穿搭」。",
            )
        }
        return a
    }

    /** Pure civil-date → epoch minutes (Howard Hinnant algorithm), no platform date library. */
    fun epochMinutes(year: Int, month: Int, day: Int, hour: Int, minute: Int): Long {
        var y = year.toLong()
        val m = month.toLong()
        if (m <= 2) y -= 1
        val era = (if (y >= 0) y else y - 399) / 400
        val yoe = y - era * 400
        val doy = (153 * (m + (if (m > 2) -3 else 9)) + 2) / 5 + day - 1
        val doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
        val days = era * 146097 + doe - 719468
        return days * 1440 + hour * 60L + minute
    }

    fun parseScheduleText(value: String): String {
        val text = value.trim().replace("T", " ").trim()
        return if (text.length >= 16 && Regex("^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}").containsMatchIn(text)) {
            text.take(16)
        } else text
    }

    fun parseScheduleMinutes(text: String): Long? {
        val m = Regex("^(\\d{4})-(\\d{2})-(\\d{2}) (\\d{2}):(\\d{2})$").matchEntire(text) ?: return null
        val y = m.groupValues[1].toInt()
        val mo = m.groupValues[2].toInt()
        val d = m.groupValues[3].toInt()
        val h = m.groupValues[4].toInt()
        val mi = m.groupValues[5].toInt()
        if (mo !in 1..12 || d !in 1..31 || h !in 0..23 || mi !in 0..59) return null
        return epochMinutes(y, mo, d, h, mi)
    }

    fun formatEpochMinutes(minutes: Long): String {
        val z = minutes / 1440 + 719468
        val era = (if (z >= 0) z else z - 146096) / 146097
        val doe = z - era * 146097
        val yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365
        val y = yoe + era * 400
        val doy = doe - (365 * yoe + yoe / 4 - yoe / 100)
        val mp = (5 * doy + 2) / 153
        val d = doy - (153 * mp + 2) / 5 + 1
        val mo = mp + (if (mp < 10) 3 else -9)
        val year = y + (if (mo <= 2) 1 else 0)
        val tod = minutes % 1440
        return "${year.toString().padStart(4, '0')}-${mo.toString().padStart(2, '0')}-${d.toString().padStart(2, '0')} " +
            "${(tod / 60).toString().padStart(2, '0')}:${(tod % 60).toString().padStart(2, '0')}"
    }

    fun validateSchedule(spec: PlatformSpec, value: String, nowIso: String): String {
        val text = parseScheduleText(value)
        if (text.isEmpty()) return ""
        if (!spec.supportsSchedule) {
            throw ContractException(
                "「${spec.name}」暂不支持定时发布。",
                "请清空定时时间改为立即发布，或改选抖音 / 小红书 / 视频号 / 快手。",
            )
        }
        val whenMinutes = parseScheduleMinutes(text)
            ?: throw ContractException("定时时间格式不正确，应为 2026-12-22 21:30。")
        val nowMinutes = parseScheduleMinutes(nowIso.replace("T", " ").take(16))
            ?: throw ContractException("当前时间格式不正确。")
        val minDelta = (spec.scheduleMinHours * 60).toLong()
        val maxDelta = (spec.scheduleMaxDays * 1440).toLong()
        if (whenMinutes < nowMinutes + minDelta) {
            val earliest = formatEpochMinutes(nowMinutes + minDelta)
            throw ContractException(
                "「${spec.name}」定时时间太近，至少需晚于当前时间 ${spec.scheduleMinHours} 小时。",
                "最早可设为 $earliest；也可以清空定时时间改为立即发布。",
            )
        }
        if (whenMinutes > nowMinutes + maxDelta) {
            throw ContractException(
                "「${spec.name}」定时时间太远，最多提前 ${spec.scheduleMaxDays} 天。",
                "请把时间调整到两周以内。",
            )
        }
        return formatEpochMinutes(whenMinutes)
    }

    fun failureHint(output: String): Pair<String, String> {
        val lowered = output.lowercase()
        if (listOf("cookie", "login", "expired", "invalid", "扫码", "登录").any { it in lowered }) {
            return "登录状态无效或已过期，发布被平台拒绝。" to
                "请到「账号」页重新扫码登录（或先点「检测」确认状态），再回来点击「重试失败」。"
        }
        if (listOf("timeout", "timed out", "net::err", "connection", "proxy").any { it in lowered }) {
            return "提交超时或网络异常，结果未知。" to
                "请先到平台后台确认是否已发出；确认未发出后再点击「重试失败」，避免重复发布。"
        }
        if ("schedule" in lowered || "定时" in lowered) {
            return "平台的定时设置未通过。" to
                "请调整定时时间（一般需晚于当前时间数小时、且不超过两周）后重试，或清空定时改为立即发布。"
        }
        if (listOf("video", "format", "duration", "resolution", "视频").any { it in lowered }) {
            return "视频文件可能不符合平台要求，发布被拒绝。" to
                "请检查成片格式、时长与大小是否符合平台限制，必要时重新生成后再试。"
        }
        return "发布失败，平台未确认受理。" to "展开日志查看失败原因，修正后点击「重试失败」。"
    }

    /** Translate raw publish engine result into a contract receipt (at-most-once semantics). */
    fun receiptFromEngineResult(
        receiptId: String,
        platform: String,
        result: PublishEngineResult,
    ): Receipt {
        val status = when (result.status) {
            "success" -> "success"
            "timeout" -> "failed"
            "cancelled" -> "cancelled"
            else -> "failed"
        }
        val (message, hint) = if (status == "success") {
            "已提交到「${getPlatform(platform).name}」。" to ""
        } else {
            failureHint(result.output)
        }
        return Receipt(
            receiptId = receiptId,
            platform = platform,
            status = status,
            outcomeUnknown = TaskStateMachine.receiptOutcomeUnknown(status, message, hint),
            attempts = 1,
            message = message,
            hint = hint,
        )
    }

    fun transitionReceipt(receipt: Receipt, nextStatus: String): Receipt {
        if (!TaskStateMachine.canTransition("receipt", receipt.status, nextStatus)) {
            throw ContractException("回执状态不允许从 ${receipt.status} 迁移到 $nextStatus。")
        }
        return receipt.copy(
            status = nextStatus,
            outcomeUnknown = TaskStateMachine.receiptOutcomeUnknown(nextStatus, receipt.message, receipt.hint),
        )
    }
}
