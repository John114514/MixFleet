package com.mixfleet.stackprobe

import android.content.Context
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.util.Log
import com.arthenica.ffmpegkit.FFmpegKit
import com.arthenica.ffmpegkit.ReturnCode
import org.json.JSONObject
import java.io.File
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter

/**
 * Kotlin adapters implementing the JSON-string boundary consumed by the Python
 * shared core (`mixfleet_slice.run_slice`). Passed straight into Chaquopy.
 */
class AndroidAdapters(
    private val context: Context,
    private val fakeStatus: String,
    private val fakeReturnCode: Int,
    private val fakeOutput: String,
    private val sourceDir: File,
) {
    val callLog = ArrayList<String>()

    fun importMaterial(name: String): String {
        callLog.add("importMaterial")
        val src = File(sourceDir, name)
        if (!src.isFile) throw IllegalStateException("material not found: ${src.absolutePath}")
        val destDir = File(context.filesDir, "imports/bodies")
        // The slice imports exactly one local material: keep the bodies directory
        // scoped to that import so a previous run's material cannot leak into the
        // shared core's planner (which enumerates bodies_dir).
        if (destDir.isDirectory) {
            destDir.listFiles()?.forEach { it.delete() }
        }
        destDir.mkdirs()
        val dest = File(destDir, name)
        if (!dest.isFile || dest.length() != src.length()) {
            src.inputStream().use { input -> dest.outputStream().use { output -> input.copyTo(output) } }
        }
        return JSONObject()
            .put("path", dest.absolutePath)
            .put("bytes", dest.length())
            .put("source", "file://${src.absolutePath}")
            .toString()
    }

    fun probe(mediaPath: String): String {
        callLog.add("probe")
        val mmr = MediaMetadataRetriever()
        try {
            mmr.setDataSource(mediaPath)
            val durationMs = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0L
            val width = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull() ?: 0
            val height = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull() ?: 0
            val hasVideo = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO) == "yes"
            val hasAudio = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == "yes"
            return JSONObject()
                .put("duration", durationMs / 1000.0)
                .put("width", width)
                .put("height", height)
                .put("has_audio", hasAudio)
                .put("has_video", hasVideo)
                .put("fps", readFps(mediaPath))
                .toString()
        } finally {
            mmr.release()
        }
    }

    private fun readFps(path: String): Double {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(path)
            for (i in 0 until extractor.trackCount) {
                val format = extractor.getTrackFormat(i)
                val mime = format.getString(MediaFormat.KEY_MIME) ?: continue
                if (mime.startsWith("video/") && format.containsKey(MediaFormat.KEY_FRAME_RATE)) {
                    return format.getInteger(MediaFormat.KEY_FRAME_RATE).toDouble()
                }
            }
        } catch (_: Exception) {
        } finally {
            extractor.release()
        }
        return 0.0
    }

    fun render(specJson: String, outputPath: String, workdir: String): String {
        callLog.add("render")
        val spec = JSONObject(specJson)
        val args = spec.getJSONArray("args")
        val parts = ArrayList<String>()
        for (i in 1 until args.length()) parts.add(args.getString(i))
        val command = parts.joinToString(" ")
        Log.i(ProbeApplication.TAG, "PROBE_FFMPEG_ARGS_COUNT=${args.length() - 1}")
        val session = FFmpegKit.execute(command)
        val rc = session.returnCode
        if (!ReturnCode.isSuccess(rc)) {
            val fail = session.failStackTrace ?: session.output ?: ""
            throw RuntimeException("ffmpeg-kit failed rc=$rc: ${fail.take(600)}")
        }
        val info = JSONObject(probe(outputPath))
        return JSONObject()
            .put("duration", info.getDouble("duration"))
            .put("width", info.getInt("width"))
            .put("height", info.getInt("height"))
            .put("has_audio", info.getBoolean("has_audio"))
            .put("size", File(outputPath).length())
            .put("engine", "android-ffmpeg-kit-full-gpl-6.0-2")
            .toString()
    }

    fun publish(payloadJson: String): String {
        callLog.add("publish")
        val payload = JSONObject(payloadJson)
        Log.i(
            ProbeApplication.TAG,
            "PROBE_FAKE_PUBLISH platform=${payload.optString("platform")} account=${payload.optString("account")} video=${File(payload.optString("video_ref")).name}"
        )
        return JSONObject()
            .put("status", fakeStatus)
            .put("returncode", fakeReturnCode)
            .put("output", fakeOutput)
            .toString()
    }

    fun nowIso(): String {
        callLog.add("nowIso")
        val iso = OffsetDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME)
        return JSONObject.quote(iso)
    }
}
