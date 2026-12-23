package com.mixfleet.probe.b

import kotlinx.serialization.json.*

/** Storage schema v1 helpers: shared settings, state.json and append-only task-log.v1.jsonl. */
object StorageSchema {
    const val SETTINGS_CONTRACT = "mixfleet.settings"
    const val STATE_CONTRACT = "mixfleet.state"
    const val LOG_CONTRACT = "mixfleet.task-log-event"
    val SETTINGS_KEYS = listOf(
        "ffmpeg_path", "ffprobe_path", "font_path",
        "login_timeout_seconds", "min_interval_minutes", "max_per_account_per_day",
    )
    private val DEFAULT_SETTINGS: JsonObject = buildJsonObject {
        put("ffmpeg_path", "")
        put("ffprobe_path", "")
        put("font_path", "")
        put("login_timeout_seconds", 180)
        put("min_interval_minutes", 10)
        put("max_per_account_per_day", 5)
    }
    private val SETTINGS_LIMITS = mapOf(
        "login_timeout_seconds" to (30 to 1800),
        "min_interval_minutes" to (0 to 1440),
        "max_per_account_per_day" to (1 to 100),
    )

    fun defaultSettings(): JsonObject = DEFAULT_SETTINGS

    fun coerceSettings(raw: JsonObject): JsonObject = buildJsonObject {
        for (key in SETTINGS_KEYS) {
            val base = DEFAULT_SETTINGS.getValue(key)
            val text = MixPlanner.asText(raw[key])
            if (base is JsonPrimitive && base.intOrNull != null) {
                val (lo, hi) = SETTINGS_LIMITS.getValue(key)
                val parsed = text?.toIntOrNull() ?: base.int
                put(key, parsed.coerceIn(lo, hi))
            } else {
                put(key, (text ?: "").trim())
            }
        }
    }

    fun mergeSettings(current: JsonObject, patch: JsonObject): JsonObject {
        val merged = current.toMap().toMutableMap()
        for (key in SETTINGS_KEYS) {
            if (key in patch) merged[key] = patch.getValue(key)
        }
        return coerceSettings(JsonObject(merged))
    }

    fun taskLogEvent(
        seq: Int,
        at: String,
        taskId: String,
        taskKind: String,
        event: String,
        stepKey: String? = null,
        attempt: Int? = null,
        outcomeUnknown: Boolean? = null,
        data: JsonObject? = null,
    ): JsonObject = buildJsonObject {
        put("contract", LOG_CONTRACT)
        put("version", 1)
        put("seq", seq)
        put("at", at)
        put("task_id", taskId)
        put("task_kind", taskKind)
        put("event", event)
        if (stepKey != null) put("step_key", stepKey)
        if (attempt != null) put("attempt", attempt)
        if (outcomeUnknown != null) put("outcome_unknown", outcomeUnknown)
        if (data != null) put("data", data)
    }

    fun stateDocument(
        taskId: String,
        taskStatus: String,
        render: RenderResult,
        receipt: Receipt,
        at: String,
    ): JsonObject = buildJsonObject {
        put("contract", STATE_CONTRACT)
        put("version", 1)
        put("task_id", taskId)
        put("task_status", taskStatus)
        put("updated_at", at)
        put("render", buildJsonObject {
            put("duration", render.duration)
            put("width", render.width)
            put("height", render.height)
            put("has_audio", render.hasAudio)
            put("size_bytes", render.sizeBytes)
            put("elapsed_ms", render.elapsedMs)
        })
        put("receipt", buildJsonObject {
            put("receipt_id", receipt.receiptId)
            put("platform", receipt.platform)
            put("status", receipt.status)
            put("outcome_unknown", receipt.outcomeUnknown)
            put("attempts", receipt.attempts)
            put("message", receipt.message)
            put("hint", receipt.hint)
        })
    }
}
