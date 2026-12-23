package com.mixfleet.probe.b.android

/**
 * JNI boundary to the bundled Android FFmpeg library (issue #10 will select the concrete build).
 * The native side resolves `libffmpegkit.so` via dlopen/dlsym so this probe has no hard link
 * dependency on a specific vendor ABI while still measuring real JNI call overhead.
 */
object FfmpegJniAdapter {
    init {
        System.loadLibrary("mixfleet_ffmpeg_bridge")
    }

    /** Returns 0 on success, non-zero on failure; stderr/status is returned as a string. */
    external fun execute(argv: Array<String>): String
}
