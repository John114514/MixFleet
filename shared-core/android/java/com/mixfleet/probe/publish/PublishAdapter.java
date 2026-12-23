package com.mixfleet.probe.publish;

import org.json.JSONObject;

/**
 * Platform-neutral publish adapter port (Android side of the shared core's
 * PublishEngine port). Implementations:
 *  - {@link DouyinWebPublishAdapter}: WebView automation of the creator console (default)
 *  - {@link DouyinOpenApiPublishAdapter}: reserved official OpenAPI adapter (pluggable, not configured)
 *
 * All methods are synchronous (they block until the flow ends or its hard
 * timeout fires) and must be called from a worker thread, never the UI thread.
 */
public interface PublishAdapter {
    /** Stable adapter id, e.g. "douyin-webview". */
    String id();

    /** Platform key used by the core, e.g. "douyin". */
    String platform();

    /** Structured capability description for diagnostics / composition root checks. */
    JSONObject capabilities();

    /**
     * Run the adapter's login flow.
     * ctx: {"alias":"...", "timeout_ms":120000}
     * returns: {"status":"success|timeout|failed", "account_status":"valid|expired|error|null",
     *           "message":"...", "timings":{...}}
     */
    JSONObject login(JSONObject ctx);

    /** Check the persisted session. returns {"status":"valid|expired|error","message":"...","timings":{...}} */
    JSONObject check(JSONObject ctx);

    /**
     * Execute one publish request from the core
     * ({"platform","account","video_path","title","desc","tags","schedule"}).
     * returns core engine outcome: {"status":"success|failed","returncode":int,"output":"...","message":"..."}
     * plus adapter diagnostics in lastDetail().
     */
    JSONObject publish(String requestJson);

    /** Detailed diagnostics (timings, phases) of the most recent publish call. */
    JSONObject lastDetail();
}