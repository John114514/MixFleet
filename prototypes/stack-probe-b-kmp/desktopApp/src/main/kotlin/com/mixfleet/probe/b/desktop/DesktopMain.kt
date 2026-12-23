package com.mixfleet.probe.b.desktop

import com.mixfleet.probe.b.*
import kotlinx.serialization.json.*
import java.io.File
import java.lang.management.ManagementFactory
import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.util.concurrent.TimeUnit

/**
 * Desktop JVM composition root for stack probe B.
 * Reuses the existing desktop FFmpeg subprocess adapter model; shared core stays platform-neutral.
 */
object DesktopMain {
    @JvmStatic
    fun main(args: Array<String>) {
        val t0 = System.nanoTime()
        val root = findRepoRoot()
        val ffmpeg = resolveTool("MIXFLEET_FFMPEG", listOf("runtime/ffmpeg/bin/ffmpeg.exe", "build/installer/stage/runtime/ffmpeg/bin/ffmpeg.exe"), "ffmpeg")
        val ffprobe = resolveTool("MIXFLEET_FFPROBE", listOf("runtime/ffmpeg/bin/ffprobe.exe", "build/installer/stage/runtime/ffmpeg/bin/ffprobe.exe"), "ffprobe")
        val font = resolveFont()
        val outDir = File(System.getProperty("mixfleet.probe.out", File(System.getProperty("java.io.tmpdir"), "mixfleet-probe-b-out").absolutePath)).apply { mkdirs() }
        val publishOutcome = args.firstOrNull { it.startsWith("--publish-outcome=") }?.substringAfter("=") ?: "success"
        val benchmark = "--benchmark-60s" in args

        val clock = JvmClock()
        val probe = DesktopFfprobeProbe(ffprobe)
        val renderer = DesktopFfmpegRenderer()
        val publishEngine = FakePublishEngine(publishOutcome)
        val storage = DesktopJsonStorage(File(outDir, "probe-state"))
        val slice = VerticalSlice(clock, probe, renderer, DesktopFontLocator(font), publishEngine, storage)
        val coldStartMs = (System.nanoTime() - t0) / 1_000_000L

        val source = if (benchmark) {
            generateMaterial(ffmpeg, outDir, "sample_60s.mp4", 60)
        } else {
            generateMaterial(ffmpeg, outDir, "sample_2s.mp4", 2)
        }

        val config = buildJsonObject {
            put("count", 1)
            put("aspect", "9:16")
            put("resolution", "480p")
            put("transition", "none")
            put("transition_duration", 0.0)
            put("title_mode", "none")
            put("titles", buildJsonArray { })
            put("bgm_volume", 0.25)
            put("original_volume", 1.0)
            put("variant_mirror", false)
            put("variant_color", false)
            put("variant_speed", false)
            put("speed_factor", 1.08)
            put("name_prefix", "probe_b")
        }

        val materialSetupMs = (System.nanoTime() - t0) / 1_000_000L

        val report = slice.run(
            SliceConfig(
                taskId = "mix_${System.currentTimeMillis().toString(16).takeLast(10)}",
                materialRef = source.absolutePath.replace("\\", "/"),
                materialName = source.name,
                assetsDir = outDir.absolutePath.replace("\\", "/"),
                outDir = outDir.absolutePath.replace("\\", "/"),
                ffmpegPath = ffmpeg.absolutePath,
                fontPath = font,
                config = config,
                platform = "douyin",
                account = "probe-fake-account",
                title = "KMP 竖切原型标题",
            ),
        )

        val metrics = buildJsonObject {
            put("contract", "mixfleet.probe-b.desktop-metrics")
            put("version", 1)
            put("timestamp", clock.nowIso())
            put("source_duration_seconds", if (benchmark) 60 else 2)
            put("cold_start_to_slice_ready_ms", coldStartMs)
            put("material_setup_ms", materialSetupMs - coldStartMs)
            put("jvm_uptime_ms", ManagementFactory.getRuntimeMXBean().uptime)
            put("render_elapsed_ms", report.renderResult.elapsedMs)
            put("slice_elapsed_ms", report.elapsedMs)
            put("output_size_bytes", report.renderResult.sizeBytes)
            put("output_file", "${outDir.absolutePath.replace("\\", "/")}/${report.plan.items.first().filename}")
            put("receipt_status", report.receipt.status)
            put("receipt_outcome_unknown", report.receipt.outcomeUnknown)
            put("log_events", report.logEvents.size)
            put("jvm", System.getProperty("java.version"))
            put("os", "${System.getProperty("os.name")} ${System.getProperty("os.version")} ${System.getProperty("os.arch")}")
            put("cpu", Runtime.getRuntime().availableProcessors())
            put("ffmpeg", ffmpeg.name)
        }
        val metricsFile = File(root, "prototypes/stack-probe-b-kmp/reports/desktop-metrics.json")
        metricsFile.parentFile.mkdirs()
        metricsFile.writeText(ContractJson.pretty.encodeToString(JsonObject.serializer(), metrics), StandardCharsets.UTF_8)

        println("=== KMP stack probe B · desktop JVM vertical slice ===")
        println("source           : ${source.name} (${if (benchmark) 60 else 2}s)")
        println("cold start       : $coldStartMs ms (process start -> slice ready)")
        println("render           : ${report.renderResult.elapsedMs} ms (${report.renderResult.width}x${report.renderResult.height}, ${report.renderResult.sizeBytes} bytes)")
        println("publish receipt  : ${report.receipt.status} (outcome_unknown=${report.receipt.outcomeUnknown})")
        println("task log events  : ${report.logEvents.size}")
        println("metrics written  : ${metricsFile.absolutePath}")
    }

    private fun findRepoRoot(): File {
        System.getProperty("mixfleet.repo.root")?.let { return File(it) }
        var dir: File? = File(System.getProperty("user.dir")).absoluteFile
        while (dir != null) {
            if (File(dir, "runtime/ffmpeg/bin/ffmpeg.exe").isFile ||
                File(dir, "build/installer/stage/runtime/ffmpeg/bin/ffmpeg.exe").isFile
            ) return dir
            dir = dir.parentFile
        }
        return File(System.getProperty("user.dir")).absoluteFile
    }

    private fun resolveTool(env: String, candidates: List<String>, name: String): File {
        System.getenv(env)?.takeIf { it.isNotBlank() }?.let { return File(it.trim().trim('"')) }
        val root = findRepoRoot()
        for (rel in candidates) {
            val file = File(root, rel)
            if (file.isFile) return file
        }
        throw IllegalStateException("Cannot locate $name; set $env or place $name in runtime/ffmpeg/bin")
    }

    private fun resolveFont(): String? {
        System.getenv("MIXFLEET_FONT")?.takeIf { it.isNotBlank() }?.let { return it.trim().trim('"') }
        return listOf("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf")
            .firstOrNull { File(it).isFile }
    }

    /** Generate deterministic synthetic material via FFmpeg lavfi (no external assets). */
    private fun generateMaterial(ffmpeg: File, outDir: File, name: String, seconds: Int): File {
        val target = File(outDir, name)
        if (target.isFile && target.length() > 1024) return target
        val cmd = listOf(
            ffmpeg.absolutePath, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=$seconds",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=$seconds",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-shortest", target.absolutePath,
        )
        runProcess(cmd)
        return target
    }

    fun runProcess(cmd: List<String>): String {
        val pb = ProcessBuilder(cmd).redirectErrorStream(true)
        val p = pb.start()
        val output = p.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
        if (!p.waitFor(10, TimeUnit.MINUTES) || p.exitValue() != 0) {
            throw IllegalStateException("Command failed (${p.exitValue()}): ${cmd.joinToString(" ")}\n$output")
        }
        return output
    }
}

/** Desktop FFprobe subprocess adapter (mirrors mixfleet/pipeline/probe.py). */
class DesktopFfprobeProbe(private val ffprobe: File) : MediaProbePort {
    override fun probe(mediaRef: String, requireVideo: Boolean): Probe {
        val cmd = listOf(
            ffprobe.absolutePath, "-v", "error", "-show_entries",
            "format=duration:stream=width,height,codec_type,r_frame_rate",
            "-of", "json", mediaRef,
        )
        val json = ContractJson.default.parseToJsonElement(DesktopMain.runProcess(cmd)).jsonObject
        val duration = json["format"]?.jsonObject?.get("duration")?.jsonPrimitive?.doubleOrNull ?: 0.0
        var width = 0
        var height = 0
        var hasVideo = false
        var hasAudio = false
        var fps = 25.0
        for (stream in (json["streams"] as? JsonArray) ?: emptyList()) {
            val s = stream.jsonObject
            when (s["codec_type"]?.jsonPrimitive?.content) {
                "video" -> {
                    hasVideo = true
                    width = s["width"]?.jsonPrimitive?.intOrNull ?: width
                    height = s["height"]?.jsonPrimitive?.intOrNull ?: height
                    val rate = s["r_frame_rate"]?.jsonPrimitive?.content
                    if (rate != null && rate.contains("/")) {
                        val (num, den) = rate.split("/").mapNotNull { it.toDoubleOrNull() }
                        if (den != 0.0) fps = num / den
                    }
                }
                "audio" -> hasAudio = true
            }
        }
        if (requireVideo && !hasVideo) throw ContractException("素材中没有可用的视频流：$mediaRef")
        return Probe(duration, width, height, hasAudio, hasVideo, fps)
    }
}

/** Desktop FFmpeg subprocess renderer (mirrors mixfleet/pipeline/runner.py). */
class DesktopFfmpegRenderer : RenderPort {
    override fun render(spec: RenderSpec): RenderResult {
        val t0 = System.nanoTime()
        val output = File(spec.args.last())
        val workDir = output.parentFile ?: File(System.getProperty("java.io.tmpdir"))
        workDir.mkdirs()
        val titleText = spec.titleText
        val titleFile = spec.titleFile
        if (titleText != null && titleFile != null) {
            File(workDir, titleFile).writeText(titleText, StandardCharsets.UTF_8)
        }
        val pb = ProcessBuilder(spec.args).directory(workDir).redirectErrorStream(true)
        val p = pb.start()
        val log = p.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
        if (!p.waitFor(10, TimeUnit.MINUTES) || p.exitValue() != 0) {
            throw IllegalStateException("FFmpeg render failed (${p.exitValue()}):\n$log")
        }
        return RenderResult(
            duration = spec.expectedDuration,
            width = spec.width,
            height = spec.height,
            hasAudio = true,
            sizeBytes = if (output.isFile) output.length() else 0L,
            elapsedMs = (System.nanoTime() - t0) / 1_000_000L,
        )
    }
}

/** Deterministic fake publish engine for the vertical slice (no network, no cookies). */
class FakePublishEngine(private val forcedOutcome: String = "success") : PublishEnginePort {
    override fun available(): Boolean = true
    override fun publish(request: PublishRequest): PublishEngineResult = when (forcedOutcome) {
        "timeout" -> PublishEngineResult("timeout", 124, "TimeoutError: net::ERR_CONNECTION_RESET", timedOut = true)
        "failed" -> PublishEngineResult("failed", 1, "upload failed: cookie is expired")
        else -> PublishEngineResult("success", 0, "fake publish receipt ok: ${request.videoRef}")
    }
}

class DesktopFontLocator(private val font: String?) : FontLocatorPort {
    override fun resolve(): String? = font
}

/** JSON state + append-only JSONL task log adapter (desktop local filesystem). */
class DesktopJsonStorage(private val dir: File) : StoragePort {
    private val stateFile = File(dir, "state.json")
    private val logFile = File(dir, "task-log.v1.jsonl")
    init { dir.mkdirs() }

    override fun loadState(): JsonObject =
        if (stateFile.isFile) ContractJson.default.parseToJsonElement(stateFile.readText(StandardCharsets.UTF_8)).jsonObject
        else JsonObject(emptyMap())

    override fun saveState(state: JsonObject) {
        stateFile.writeText(ContractJson.pretty.encodeToString(JsonObject.serializer(), state), StandardCharsets.UTF_8)
    }

    override fun appendTaskLog(event: JsonObject) {
        Files.writeString(
            logFile.toPath(),
            ContractJson.default.encodeToString(JsonObject.serializer(), event) + "\n",
            StandardCharsets.UTF_8,
            java.nio.file.StandardOpenOption.CREATE,
            java.nio.file.StandardOpenOption.APPEND,
        )
    }

    override fun readTaskLog(): List<JsonObject> =
        if (!logFile.isFile) emptyList()
        else logFile.readLines(StandardCharsets.UTF_8).filter { it.isNotBlank() }
            .map { ContractJson.default.parseToJsonElement(it).jsonObject }
}
