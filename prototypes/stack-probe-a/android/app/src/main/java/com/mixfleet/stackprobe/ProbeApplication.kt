package com.mixfleet.stackprobe

import android.app.Application
import android.os.SystemClock
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform

class ProbeApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        // Create the probe's external dirs before any UI so adb-pushed materials land in app-owned folders.
        val external = getExternalFilesDir(null) ?: filesDir
        java.io.File(external, "input").mkdirs()
        java.io.File(external, "work").mkdirs()
        val t0 = SystemClock.uptimeMillis()
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        pythonStartMs = SystemClock.uptimeMillis() - t0
        Log.i(TAG, "PROBE_PYTHON_START_MS=$pythonStartMs")
    }

    companion object {
        const val TAG = "MixFleetProbe"

        @Volatile
        var pythonStartMs: Long = -1
    }
}
