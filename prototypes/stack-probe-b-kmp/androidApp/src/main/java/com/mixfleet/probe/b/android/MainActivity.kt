package com.mixfleet.probe.b.android

import android.Manifest
import android.content.pm.PackageManager
import android.media.MediaMetadataRetriever
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.mixfleet.probe.b.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.*
import java.io.File
import java.time.Instant

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    ProbeScreen()
                }
            }
        }
    }

    @Composable
    private fun ProbeScreen() {
        var status by remember { mutableStateOf("就绪：点击按钮运行 KMP 共享核心竖切（导入 → 混剪 1 条 → 发布回执）") }
        var running by remember { mutableStateOf(false) }
        val scope = rememberCoroutineScope()

        Column(Modifier.fillMaxSize().padding(24.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
            Text("MixFleet · 技术栈竖切原型 B（KMP）", style = MaterialTheme.typography.headlineSmall)
            Text(
                "共享模块：commonMain（状态机 / 计划 / 渲染契约 / 发布端口 / 存储 schema）\n" +
                    "Android 适配：Compose + MediaMetadataRetriever + JNI FFmpeg 桥接",
                style = MaterialTheme.typography.bodyMedium,
            )
            Button(enabled = !running, onClick = {
                running = true
                status = "运行中…"
                scope.launch {
                    val result = withContext(Dispatchers.IO) { runVerticalSlice() }
                    status = result
                    running = false
                }
            }) { Text(if (running) "执行中…" else "运行竖切") }
            Text(status, style = MaterialTheme.typography.bodySmall)
        }
    }

    private fun runVerticalSlice(): String {
        val started = SystemClock.elapsedRealtime()
        val clock = object : ClockPort {
            override fun nowIso(): String = Instant.now().toString()
            override fun monotonicMs(): Long = SystemClock.elapsedRealtime()
        }
        val outDir = File(filesDir, "probe_b").apply { mkdirs() }
        val storage = AndroidStorage(outDir)
        val renderer = AndroidFfmpegRenderer()
        val slice = VerticalSlice(
            clock = clock,
            probe = AndroidProbe(),
            renderer = renderer,
            fontLocator = object : FontLocatorPort { override fun resolve(): String? = null },
            publishEngine = object : PublishEnginePort {
                override fun available(): Boolean = true
                override fun publish(request: PublishRequest): PublishEngineResult =
                    PublishEngineResult("success", 0, "fake publish receipt ok: ${request.videoRef}")
            },
            storage = storage,
        )

        // Import step: prefer a user-imported MP4 in filesDir/imports; otherwise synthesize via FFmpeg JNI.
        val imports = File(filesDir, "imports").apply { mkdirs() }
        val imported = imports.listFiles { f -> f.isFile && f.extension.equals("mp4", true) }?.firstOrNull()
            ?: synthesizeSample(renderer, outDir)
            ?: return "JNI FFmpeg 库尚未就绪：请在 build.gradle 接入 libffmpegkit.so 后重建（见 report.md）"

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
        val report = slice.run(
            SliceConfig(
                taskId = "mix_${System.currentTimeMillis().toString(16).takeLast(10)}",
                materialRef = imported.absolutePath,
                materialName = imported.name,
                assetsDir = outDir.absolutePath,
                outDir = outDir.absolutePath,
                ffmpegPath = "libffmpegkit.so",
                fontPath = null,
                config = config,
                platform = "douyin",
                account = "probe-fake-account",
                title = "KMP 竖切原型标题",
            ),
        )
        val totalMs = SystemClock.elapsedRealtime() - started
        return "完成：导入 ${imported.name} → 渲染 ${report.renderResult.elapsedMs} ms → " +
            "发布回执 ${report.receipt.status}（outcome_unknown=${report.receipt.outcomeUnknown}）\n" +
            "总耗时 $totalMs ms，任务日志 ${report.logEvents.size} 条"
    }

    private fun synthesizeSample(renderer: AndroidFfmpegRenderer, outDir: File): File? {
        val target = File(outDir, "sample_2s.mp4")
        if (target.isFile && target.length() > 1024) return target
        val args = listOf(
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-shortest", target.absolutePath,
        )
        return if (renderer.executeRaw(args) == 0 && target.isFile) target else null
    }
}

class AndroidProbe : MediaProbePort {
    override fun probe(mediaRef: String, requireVideo: Boolean): Probe {
        val retriever = MediaMetadataRetriever()
        retriever.setDataSource(mediaRef)
        return try {
            val duration = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
                ?.div(1000.0) ?: 0.0
            val width = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull() ?: 0
            val height = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull() ?: 0
            val hasAudio = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == "yes"
            Probe(duration, width, height, hasAudio, true, 25.0)
        } finally {
            retriever.release()
        }
    }
}

class AndroidFfmpegRenderer : RenderPort {
    fun executeRaw(args: List<String>): Int {
        val result = FfmpegJniAdapter.execute(args.toTypedArray())
        return result.substringBefore(':').toIntOrNull() ?: -1
    }

    override fun render(spec: RenderSpec): RenderResult {
        val t0 = SystemClock.elapsedRealtime()
        if (spec.titleText != null && spec.titleFile != null) {
            File(File(spec.args.last()).parentFile, spec.titleFile).writeText(spec.titleText, Charsets.UTF_8)
        }
        val rc = executeRaw(spec.args)
        if (rc != 0) throw ContractException("Android FFmpeg 渲染失败（rc=$rc）")
        val output = File(spec.args.last())
        return RenderResult(
            duration = spec.expectedDuration,
            width = spec.width,
            height = spec.height,
            hasAudio = true,
            sizeBytes = if (output.isFile) output.length() else 0L,
            elapsedMs = SystemClock.elapsedRealtime() - t0,
        )
    }
}

class AndroidStorage(private val dir: File) : StoragePort {
    private val stateFile = File(dir, "state.json")
    private val logFile = File(dir, "task-log.v1.jsonl")
    init { dir.mkdirs() }

    override fun loadState(): JsonObject =
        if (stateFile.isFile) ContractJson.default.parseToJsonElement(stateFile.readText()).jsonObject
        else JsonObject(emptyMap())

    override fun saveState(state: JsonObject) {
        stateFile.writeText(ContractJson.pretty.encodeToString(JsonObject.serializer(), state))
    }

    override fun appendTaskLog(event: JsonObject) {
        logFile.appendText(ContractJson.default.encodeToString(JsonObject.serializer(), event) + "\n")
    }

    override fun readTaskLog(): List<JsonObject> =
        if (!logFile.isFile) emptyList()
        else logFile.readLines().filter { it.isNotBlank() }
            .map { ContractJson.default.parseToJsonElement(it).jsonObject }
}
