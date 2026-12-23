package com.mixfleet.probe.b

import java.io.File
import java.time.Instant

/** JVM clock used by the desktop composition root. */
class JvmClock : ClockPort {
    override fun nowIso(): String = Instant.now().toString()
    override fun monotonicMs(): Long = System.nanoTime() / 1_000_000L
}

/** Locate the repo's platform-neutral contracts/ directory from any Gradle working dir. */
object JvmContractRoot {
    fun find(start: File = File(System.getProperty("user.dir"))): File {
        System.getProperty("mixfleet.contracts.dir")?.let { override ->
            val explicit = File(override)
            if (explicit.isDirectory) return explicit
        }
        var dir: File? = start.absoluteFile
        while (dir != null) {
            val candidate = File(dir, "contracts/cases/plan.cases.json")
            if (candidate.isFile) return File(dir, "contracts")
            dir = dir.parentFile
        }
        throw IllegalStateException("Cannot locate contracts/cases/plan.cases.json above ${start.absolutePath}")
    }

    fun readJson(relative: String): String = File(find(), relative).readText(Charsets.UTF_8)
}
