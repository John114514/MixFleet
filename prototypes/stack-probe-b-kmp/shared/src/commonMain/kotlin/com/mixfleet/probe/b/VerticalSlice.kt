package com.mixfleet.probe.b

import kotlinx.serialization.json.*

/** Configuration for one vertical-slice run (import -> mix 1 -> publish receipt). */
data class SliceConfig(
    val taskId: String,
    val materialRef: String,
    val materialName: String,
    val assetsDir: String,
    val outDir: String,
    val ffmpegPath: String,
    val fontPath: String?,
    val config: JsonObject,
    val platform: String,
    val account: String,
    val title: String,
)

data class SliceReport(
    val taskId: String,
    val plan: MixPlan,
    val renderSpec: RenderSpec,
    val renderResult: RenderResult,
    val receipt: Receipt,
    val logEvents: List<JsonObject>,
    val elapsedMs: Long,
)

/**
 * The single shared orchestration flow executed unmodified on desktop JVM and Android.
 * All host-specific work is behind ports; no platform imports.
 */
class VerticalSlice(
    private val clock: ClockPort,
    private val probe: MediaProbePort,
    private val renderer: RenderPort,
    private val fontLocator: FontLocatorPort,
    private val publishEngine: PublishEnginePort,
    private val storage: StoragePort,
) {
    fun run(cfg: SliceConfig): SliceReport {
        val started = clock.monotonicMs()
        val events = mutableListOf<JsonObject>()
        var seq = (storage.readTaskLog().maxOfOrNull { it["seq"]?.jsonPrimitive?.intOrNull ?: 0 } ?: 0)

        fun log(event: String, stepKey: String? = null, attempt: Int? = null, data: JsonObject? = null) {
            seq += 1
            val entry = StorageSchema.taskLogEvent(
                seq = seq, at = clock.nowIso(), taskId = cfg.taskId, taskKind = "mix",
                event = event, stepKey = stepKey, attempt = attempt, data = data,
            )
            storage.appendTaskLog(entry)
            events.add(entry)
        }

        // 1) Import: normalize probe of the single imported local material.
        val imported = probe.probe(cfg.materialRef, requireVideo = true)
        log("task.created", data = buildJsonObject { put("material", cfg.materialName) })
        log("task.started")

        // 2) Plan: deterministic single-item plan from the imported material.
        val planInput = buildJsonObject {
            put("materials", buildJsonObject {
                put("bodies", buildJsonArray { add(cfg.materialName) })
            })
            put("options", cfg.config)
        }
        val plan = MixPlanner.planContract(planInput)
        val item = plan.items.first()

        // 3) Render: build contract render spec from real paths + probe, then execute via RenderPort.
        val renderSpec = RenderSpecBuilder.build(
            config = buildJsonObject {
                for (key in listOf("aspect", "resolution", "transition", "transition_duration", "title_mode", "original_volume", "bgm_volume")) {
                    cfg.config[key]?.let { put(key, it) }
                }
            },
            item = buildJsonObject {
                put("index", item.index)
                put("filename", item.filename)
                put("title", item.title)
                put("segments", buildJsonArray {
                    for (seg in item.segments) {
                        add(buildJsonObject {
                            put("role", seg.role)
                            put("material", cfg.materialRef)
                        })
                    }
                })
                put("variant", buildJsonObject {
                    put("mirror", item.variant.mirror)
                    put("color", item.variant.color)
                    put("speed", item.variant.speed)
                })
                if (item.bgm != null) put("bgm", item.bgm)
            },
            probes = listOf(imported),
            ffmpeg = cfg.ffmpegPath,
            assetsDir = cfg.assetsDir,
            outDir = cfg.outDir,
            font = if (item.title.isNotEmpty() && (MixPlanner.asText(cfg.config["title_mode"]) ?: "none") != "none") {
                cfg.fontPath ?: fontLocator.resolve()
            } else null,
        )

        val renderStepKey = TaskStateMachine.renderStepKey(cfg.taskId, item.index)
        log("step.started", stepKey = renderStepKey, attempt = 1)
        val renderResult = renderer.render(renderSpec)
        log("step.succeeded", stepKey = renderStepKey, attempt = 1, data = buildJsonObject {
            put("duration", renderResult.duration)
            put("size_bytes", renderResult.sizeBytes)
        })

        // 4) Publish: validation + at-most-once submission through PublishEnginePort.
        val spec = PublishContract.getPlatform(cfg.platform)
        val (title, desc, tags) = PublishContract.validateFields(spec, cfg.title, "", emptyList())
        val receiptId = "rcpt_${cfg.taskId.takeLast(10)}"
        val publishStepKey = TaskStateMachine.publishStepKey(cfg.taskId, receiptId)
        var receipt = Receipt(receiptId, cfg.platform, "pending")
        receipt = PublishContract.transitionReceipt(receipt, "running")
        log("step.started", stepKey = publishStepKey, attempt = 1)

        val engineResult = if (publishEngine.available()) {
            publishEngine.publish(
                PublishRequest(cfg.platform, cfg.account, "${cfg.outDir}/${item.filename}", title, desc, tags),
            )
        } else {
            PublishEngineResult("failed", 1, "publish engine unavailable")
        }
        receipt = PublishContract.receiptFromEngineResult(receiptId, cfg.platform, engineResult)
        if (receipt.status == "success") {
            log("step.succeeded", stepKey = publishStepKey, attempt = 1)
        } else {
            log("step.failed", stepKey = publishStepKey, attempt = 1)
        }

        val taskStatus = if (receipt.status == "success") "completed" else "failed"
        log(taskStatus)
        storage.saveState(StorageSchema.stateDocument(cfg.taskId, taskStatus, renderResult, receipt, clock.nowIso()))

        return SliceReport(
            taskId = cfg.taskId,
            plan = plan,
            renderSpec = renderSpec,
            renderResult = renderResult,
            receipt = receipt,
            logEvents = events,
            elapsedMs = clock.monotonicMs() - started,
        )
    }
}
