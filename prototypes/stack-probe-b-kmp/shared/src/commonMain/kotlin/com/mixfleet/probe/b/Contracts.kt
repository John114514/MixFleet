package com.mixfleet.probe.b

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.*

/** Platform-neutral JSON codec shared by desktop JVM and Android. */
object ContractJson {
    val default: Json = Json {
        encodeDefaults = true
        explicitNulls = true
        ignoreUnknownKeys = true
        isLenient = true
        prettyPrint = false
    }
    val pretty: Json = Json {
        encodeDefaults = true
        explicitNulls = true
        ignoreUnknownKeys = true
        prettyPrint = true
    }

    inline fun <reified T> parse(text: String): T = default.decodeFromString(text)
    inline fun <reified T> stringify(value: T): String = default.encodeToString(value)
    fun toElement(value: JsonElement): String = default.encodeToString(value)
}

/** Contract validation error carrying actionable Chinese message + hint (mirrors desktop MixValidationError). */
class ContractException(
    val messageText: String,
    val hintText: String = "",
) : Exception(messageText) {
    fun toJson(): JsonElement = buildJsonObject {
        put("message", messageText)
        put("hint", hintText)
    }
}

@Serializable
data class SegmentSpec(
    val role: String,
    val material: String,
)

@Serializable
data class VariantSpec(
    val mirror: Boolean = false,
    val color: Boolean = false,
    val speed: Double = 1.0,
)

@Serializable
data class PlanItem(
    val index: Int,
    val filename: String,
    val title: String,
    val segments: List<SegmentSpec>,
    val variant: VariantSpec,
    val bgm: String? = null,
    @SerialName("combo_index") val comboIndex: Int,
    val cycle: Int,
)

@Serializable
data class PlanOptions(
    val count: Int,
    val aspect: String,
    val resolution: String,
    val transition: String,
    @SerialName("transition_duration") val transitionDuration: Double,
    @SerialName("title_mode") val titleMode: String,
    val titles: List<String>,
    val bgm: Boolean,
    @SerialName("bgm_volume") val bgmVolume: Double,
    @SerialName("original_volume") val originalVolume: Double,
    @SerialName("variant_mirror") val variantMirror: Boolean,
    @SerialName("variant_color") val variantColor: Boolean,
    @SerialName("variant_speed") val variantSpeed: Boolean,
    @SerialName("speed_factor") val speedFactor: Double,
    @SerialName("name_prefix") val namePrefix: String,
)

@Serializable
data class PlanSummary(
    val count: Int,
    @SerialName("distinct_max") val distinctMax: Int,
    @SerialName("combinations_total") val combinationsTotal: Int,
    @SerialName("variant_patterns") val variantPatterns: Int,
    @SerialName("variants_enabled") val variantsEnabled: List<String>,
    @SerialName("hook_count") val hookCount: Int,
    @SerialName("body_count") val bodyCount: Int,
    @SerialName("ending_count") val endingCount: Int,
    @SerialName("bgm_count") val bgmCount: Int,
    @SerialName("title_count") val titleCount: Int,
    val aspect: String,
    val resolution: String,
    val transition: String,
    @SerialName("transition_duration") val transitionDuration: Double,
    @SerialName("title_mode") val titleMode: String,
    val warnings: List<String>,
)

@Serializable
data class MixPlan(
    val contract: String = "mixfleet.mix-plan",
    val version: Int = 1,
    val options: PlanOptions,
    val items: List<PlanItem>,
    val summary: PlanSummary,
)

@Serializable
data class Probe(
    val duration: Double,
    val width: Int,
    val height: Int,
    @SerialName("has_audio") val hasAudio: Boolean,
    @SerialName("has_video") val hasVideo: Boolean = true,
    val fps: Double = 25.0,
)

@Serializable
data class CodecVideo(
    val codec: String = "libx264",
    val preset: String = "veryfast",
    val crf: Int = 21,
    @SerialName("pix_fmt") val pixFmt: String = "yuv420p",
)

@Serializable
data class CodecAudio(
    val codec: String = "aac",
    val bitrate: String = "160k",
    @SerialName("sample_rate") val sampleRate: Int = 48000,
    val channels: Int = 2,
)

@Serializable
data class RenderSpec(
    val contract: String = "mixfleet.render-spec",
    val version: Int = 1,
    val width: Int,
    val height: Int,
    val fps: Int = 30,
    @SerialName("expected_duration") val expectedDuration: Double,
    val video: CodecVideo = CodecVideo(),
    val audio: CodecAudio = CodecAudio(),
    @SerialName("filter_complex") val filterComplex: String,
    val args: List<String>,
    @SerialName("title_text") val titleText: String? = null,
    @SerialName("title_file") val titleFile: String? = null,
)

@Serializable
data class PlatformSpec(
    val key: String,
    val name: String,
    val role: String,
    @SerialName("supports_schedule") val supportsSchedule: Boolean,
    @SerialName("title_max") val titleMax: Int? = null,
    @SerialName("tags_max") val tagsMax: Int? = null,
    @SerialName("schedule_min_hours") val scheduleMinHours: Double = 2.0,
    @SerialName("schedule_max_days") val scheduleMaxDays: Double = 14.0,
    val description: String = "",
)

@Serializable
data class Receipt(
    @SerialName("receipt_id") val receiptId: String,
    val platform: String,
    val status: String,
    @SerialName("outcome_unknown") val outcomeUnknown: Boolean = false,
    val attempts: Int = 0,
    val message: String = "",
    val hint: String = "",
)

/** Deterministic JSON equality with numeric tolerance (for contract/golden assertions). */
object JsonAssert {
    fun assertEqual(expected: JsonElement, actual: JsonElement, path: String = "$", eps: Double = 1e-6) {
        if (expected.javaClass != actual.javaClass) {
            fail(path, "type mismatch", expected.toString(), actual.toString())
        }
        when (expected) {
            is kotlinx.serialization.json.JsonObject -> {
                val a = actual as kotlinx.serialization.json.JsonObject
                val expectedKeys = expected.keys.sorted()
                val actualKeys = a.keys.sorted()
                if (expectedKeys != actualKeys) fail(path, "keys", expectedKeys.toString(), actualKeys.toString())
                for (key in expectedKeys) {
                    assertEqual(expected.getValue(key), a.getValue(key), "$path.$key", eps)
                }
            }
            is kotlinx.serialization.json.JsonArray -> {
                val a = actual as kotlinx.serialization.json.JsonArray
                if (expected.size != a.size) fail(path, "array size", expected.size.toString(), a.size.toString())
                for (i in expected.indices) assertEqual(expected[i], a[i], "$path[$i]", eps)
            }
            is kotlinx.serialization.json.JsonPrimitive -> {
                val a = actual as kotlinx.serialization.json.JsonPrimitive
                val eNum = expected.content.toDoubleOrNull()
                val aNum = a.content.toDoubleOrNull()
                if (eNum != null && aNum != null) {
                    if (kotlin.math.abs(eNum - aNum) > eps) fail(path, "number", expected.toString(), actual.toString())
                } else if (expected.content != a.content) {
                    fail(path, "value", expected.toString(), actual.toString())
                }
            }
        }
    }

    private fun fail(path: String, what: String, expected: String, actual: String): Nothing {
        throw AssertionError("JSON mismatch at $path ($what): expected=$expected actual=$actual")
    }
}
