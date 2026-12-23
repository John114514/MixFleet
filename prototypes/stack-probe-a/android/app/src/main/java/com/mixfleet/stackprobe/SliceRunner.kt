package com.mixfleet.stackprobe

import android.content.Context
import android.util.Log
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File

/** Thin Kotlin → Chaquopy entry points around the shared Python slice module. */
object SliceRunner {
    private const val TAG = ProbeApplication.TAG
    private val SCHEMA_NAMES = listOf(
        "mix-plan.v1.schema.json",
        "publish-receipt.v1.schema.json",
        "task-log-event.v1.schema.json",
    )

    fun assetText(context: Context, name: String): String =
        context.assets.open(name).bufferedReader(Charsets.UTF_8).use { it.readText() }

    fun schemasJson(context: Context): String {
        val root = JSONObject()
        for (name in SCHEMA_NAMES) root.put(name, JSONObject(assetText(context, name)))
        return root.toString()
    }

    fun fixtureFor(action: String): String =
        if (action == "bench60" || action == "long_render") "slice.fixture.60s.json" else "slice.fixture.json"

    fun runSlice(context: Context, workdir: File, sourceDir: File, fixtureAsset: String): String {
        val fixture = assetText(context, fixtureAsset)
        val fake = JSONObject(fixture).getJSONObject("publish").getJSONObject("fake_engine")
        val adapters = AndroidAdapters(
            context,
            fake.optString("status", "success"),
            fake.optInt("returncode", 0),
            fake.optString("output", ""),
            sourceDir,
        )
        workdir.mkdirs()
        val mod = Python.getInstance().getModule("mixfleet_slice")
        val result = mod.callAttr(
            "run_slice_json",
            fixture,
            adapters,
            workdir.absolutePath,
            schemasJson(context),
        ).toString()
        Log.i(TAG, "PROBE_BRIDGE_CALLS=" + adapters.callLog.joinToString(","))
        return result
    }

    /**
     * Force-stop recovery: if the persisted snapshot still says `running`, ask the
     * Python shared core (`states.recovery_rule`) what to do with it.
     */
    fun recoverIfNeeded(context: Context, stateFile: File): String? {
        if (!stateFile.isFile) return null
        val persisted = stateFile.readText(Charsets.UTF_8)
        val obj = try {
            JSONObject(persisted)
        } catch (_: Exception) {
            return null
        }
        if (obj.optString("status") != "running") return null
        val mod = Python.getInstance().getModule("mixfleet_slice")
        val recovered = mod.callAttr("recover_persisted_task_json", persisted).toString()
        val out = File(stateFile.parentFile, "recovered.json")
        out.writeText(recovered, Charsets.UTF_8)
        Log.i(TAG, "PROBE_RECOVERY=" + recovered.replace("\n", " "))
        return recovered
    }
}
