package com.mixfleet.probe.b

import kotlinx.serialization.json.JsonObject

/** Platform-neutral ports (mirrors mixfleet/ports.py). Implemented by desktop JVM and Android adapters. */
interface ClockPort {
    fun nowIso(): String
    fun monotonicMs(): Long
}

interface MediaProbePort {
    fun probe(mediaRef: String, requireVideo: Boolean = true): Probe
}

data class RenderResult(
    val duration: Double,
    val width: Int,
    val height: Int,
    val hasAudio: Boolean,
    val sizeBytes: Long,
    val elapsedMs: Long,
)

interface RenderPort {
    fun render(spec: RenderSpec): RenderResult
}

interface FontLocatorPort {
    fun resolve(): String?
}

data class PublishRequest(
    val platform: String,
    val account: String,
    val videoRef: String,
    val title: String,
    val desc: String = "",
    val tags: List<String> = emptyList(),
    val schedule: String = "",
)

/** status: success | timeout | failed | cancelled */
data class PublishEngineResult(
    val status: String,
    val returncode: Int = 0,
    val output: String = "",
    val timedOut: Boolean = false,
    val cancelled: Boolean = false,
)

interface PublishEnginePort {
    fun available(): Boolean
    fun publish(request: PublishRequest): PublishEngineResult
}

interface StoragePort {
    fun loadState(): JsonObject
    fun saveState(state: JsonObject)
    fun appendTaskLog(event: JsonObject)
    fun readTaskLog(): List<JsonObject>
}

interface SettingsStorePort {
    fun load(): JsonObject
    fun save(patch: JsonObject): JsonObject
}
