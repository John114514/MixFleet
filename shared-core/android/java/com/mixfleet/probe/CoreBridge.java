package com.mixfleet.probe;

/** JNI bridge to the Rust shared core (libmixfleet_core.so).
 *
 * Every native call returns a JSON envelope string:
 *   {"ok":true,"result":...} or {"ok":false,"error":{"code","message","hint"}}
 * Rust catches panics before crossing the JNI boundary, so Java never needs to
 * handle a native abort for ordinary bad input.
 */
public final class CoreBridge {
    static {
        System.loadLibrary("mixfleet_core");
    }

    private CoreBridge() {}

    public static native String mixfleetVersion();

    public static native String call(String op, String payload);

    public static native String runSlice(
            String assetsDir,
            String dataDir,
            String outputDir,
            String ffmpeg,
            String ffprobe,
            String font,
            String platform,
            String alias,
            String title,
            String material);

    /** Render progress in basis points (0..=10000); poll while runSlice runs. */
    public static native int renderProgress();

    /** Cooperatively cancel the running render (structured render_cancelled envelope). */
    public static native void cancelRender(boolean cancel);

    // ---------------------------------------------------------------- publish (issue #11)
    // The shared core owns the publish receipt state machine and calls back into
    // the host adapter through this port; the adapter comes from PublishCompositionRoot.

    /** Host publish adapter port. Return {"status":"success|failed","returncode":int,"output":"...","message":"..."}. */
    public interface PublishEngineBridge {
        String publish(String requestJson);
    }

    /** Record a login / session-check verdict (valid|expired|error|unknown) on the account and persist state.json. */
    public static native String publishRecordAccount(
            String dataDir, String platform, String alias, String status, String message);

    /** Merge a settings patch into the persisted state (e.g. min_interval_minutes). */
    public static native String publishUpdateSettings(String dataDir, String patchJson);

    /** Create a task, run the shared publish state machine and call bridge.publish(requestJson); returns receipt view. */
    public static native String publishRunTask(
            String dataDir, String payloadJson, PublishEngineBridge bridge);

    /** Retry failed receipts of an existing task through the host adapter. */
    public static native String publishRetryTask(
            String dataDir, String taskId, PublishEngineBridge bridge);

    // ------------------------------------------------------------- task host (issue #12)
    // Foreground-service hosting: create/run schema-v1 mix tasks with a per-step
    // task log, resume in-flight tasks after a crash, and inspect task status.

    /** Create a schema-v1 mix task from an assets folder (payload: assets_dir, output_root, count, ...). */
    public static native String mixCreateTask(String dataDir, String payloadJson);

    /** Run/re-run one mix task: per-step log, idempotent skip of success items, progress + cancel. */
    public static native String mixRunTask(
            String dataDir, String taskId, String ffmpeg, String ffprobe, String font);

    /**
     * Recover persisted tasks after a crash/force-stop and resume them.
     * payload: {ffmpeg, ffprobe, font?, only_recovered?} (only_recovered defaults true).
     * bridge may be null when no publish adapter is available.
     */
    public static native String tasksResume(
            String dataDir, String payloadJson, PublishEngineBridge bridge);

    /** Read-only overview: task statuses, resumable in-flight tasks, manual-confirm receipts. */
    public static native String tasksStatus(String dataDir);

    // ------------------------------------------------------- manifest checklist (issue #24)

    /**
     * Probe one picked file for the manifest checklist (role "bgm" accepts audio-only files).
     * Returns envelope result {duration, width, height, has_audio, has_video, fps}.
     */
    public static native String mediaProbe(String ffprobe, String filePath, String role);
}
