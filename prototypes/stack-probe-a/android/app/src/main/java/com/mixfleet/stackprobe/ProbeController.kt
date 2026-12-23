package com.mixfleet.stackprobe

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import org.json.JSONObject
import java.io.File
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import java.util.concurrent.Executors

/** Runs the vertical slice on a worker thread and persists a minimal task snapshot. */
class ProbeController(context: Context) {
    private val appContext = context.applicationContext
    private val external = appContext.getExternalFilesDir(null) ?: appContext.filesDir
    val inputDir = File(external, "input").apply { mkdirs() }
    val workDir = File(external, "work").apply { mkdirs() }
    val stateFile = File(appContext.filesDir, "probe_task_state.json")
    private val executor = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    fun run(action: String, onDone: (String) -> Unit) {
        executor.execute {
            val started = SystemClock.uptimeMillis()
            val fixtureAsset = SliceRunner.fixtureFor(action)
            val taskId = if (action == "bench60" || action == "long_render") "probe_task_60s" else "probe_task"
            val snapshot = JSONObject()
                .put("task_id", taskId)
                .put("kind", "mix_task")
                .put("status", "running")
                .put("action", action)
                .put("fixture", fixtureAsset)
                .put("started_at", OffsetDateTime.now().format(DateTimeFormatter.ISO_OFFSET_DATE_TIME))
            stateFile.writeText(snapshot.toString(), Charsets.UTF_8)

            val resultJson = try {
                SliceRunner.runSlice(appContext, workDir, inputDir, fixtureAsset)
            } catch (e: Throwable) {
                JSONObject().put("ok", false).put("error", e.toString()).toString()
            }
            val elapsed = SystemClock.uptimeMillis() - started
            val done = JSONObject()
                .put("task_id", taskId)
                .put("kind", "mix_task")
                .put("status", "completed")
                .put("action", action)
                .put("elapsed_ms", elapsed)
            stateFile.writeText(done.toString(), Charsets.UTF_8)

            val outName = when (action) {
                "bench60" -> "bench60-result.json"
                "long_render" -> "long-render-result.json"
                else -> "slice-result.json"
            }
            val outFile = File(external, outName)
            outFile.writeText(resultJson, Charsets.UTF_8)
            val parsed = try {
                JSONObject(resultJson)
            } catch (_: Exception) {
                JSONObject()
            }
            Log.i(
                ProbeApplication.TAG,
                "PROBE_RESULT action=$action ok=${parsed.optBoolean("ok")} elapsed_ms=$elapsed file=${outFile.absolutePath}",
            )
            Log.i(ProbeApplication.TAG, "PROBE_RESULT_JSON " + resultJson.replace("\n", " "))
            main.post { onDone(resultJson) }
        }
    }

    /** SAF picker result: copy the chosen document into app-private storage (same folder importMaterial uses). */
    fun importFromUri(uri: Uri, name: String): String {
        val destDir = File(appContext.filesDir, "imports/bodies").apply { mkdirs() }
        val dest = File(destDir, name)
        appContext.contentResolver.openInputStream(uri)?.use { input ->
            dest.outputStream().use { output -> input.copyTo(output) }
        } ?: throw IllegalStateException("cannot open $uri")
        return dest.absolutePath
    }
}
