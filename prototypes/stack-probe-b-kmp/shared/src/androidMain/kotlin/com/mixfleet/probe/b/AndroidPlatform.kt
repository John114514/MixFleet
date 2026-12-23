package com.mixfleet.probe.b

import android.content.Context
import android.os.SystemClock
import java.time.Instant

/** Android clock used by the Compose composition root. */
class AndroidClock : ClockPort {
    override fun nowIso(): String = Instant.now().toString()
    override fun monotonicMs(): Long = SystemClock.elapsedRealtime()
}

/** Reads the platform-neutral contract fixtures bundled in androidApp/src/main/assets/contracts. */
class AndroidContractAssets(private val context: Context) {
    fun readJson(relative: String): String =
        context.assets.open("contracts/$relative").bufferedReader(Charsets.UTF_8).use { it.readText() }
}
