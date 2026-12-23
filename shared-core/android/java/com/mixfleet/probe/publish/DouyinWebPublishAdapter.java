package com.mixfleet.probe.publish;

import android.util.Base64;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Douyin publish adapter backed by an on-device WebView of the creator console
 * (https://creator.douyin.com). It owns only orchestration + timeouts; every
 * Douyin-specific selector/URL/text is delegated to {@link DouyinWebAcl}.
 *
 * All public methods block the calling worker thread until the flow completes
 * or its hard deadline fires (never an unbounded wait) and must not be called
 * on the UI thread.
 */
public final class DouyinWebPublishAdapter implements PublishAdapter {
    public static final String TAG = "MixFleetPublish";
    public static final String ADAPTER_ID = "douyin-webview";

    public static final long LOGIN_TIMEOUT_MS = 120_000L;
    public static final long CHECK_TIMEOUT_MS = 35_000L;
    public static final long PAGE_LOAD_TIMEOUT_MS = 60_000L;
    public static final long TITLE_INPUT_TIMEOUT_MS = 120_000L;
    public static final long UPLOAD_COMPLETE_TIMEOUT_MS = 300_000L;
    public static final long SUBMIT_TIMEOUT_MS = 60_000L;
    private static final long POLL_MS = 600L;

    // publish phase order (numbers so pollers can compare progress)
    private static final int PHASE_LOAD = 0;
    private static final int PHASE_OPEN_PUBLISH = 1;
    private static final int PHASE_FILL = 2;
    private static final int PHASE_WAIT_UPLOAD = 3;
    private static final int PHASE_SUBMIT_RETRY = 4;
    private static final int PHASE_VERIFY = 5;

    private static final String[] PHASE_NAMES = {
            "load_upload_page", "click_upload_input", "fill_title_desc",
            "wait_upload_complete", "wait_publish_button", "confirm_publish_result",
    };

    private final WebSession session;
    private final File artifactsDir;
    private volatile JSONObject lastDetail = new JSONObject();

    public DouyinWebPublishAdapter(WebSession session, File artifactsDir) {
        this.session = session;
        this.artifactsDir = artifactsDir;
        if (artifactsDir != null) artifactsDir.mkdirs();
    }

    @Override
    public String id() {
        return ADAPTER_ID;
    }

    @Override
    public String platform() {
        return DouyinWebAcl.PLATFORM;
    }

    @Override
    public JSONObject capabilities() {
        JSONObject c = new JSONObject();
        try {
            c.put("platform", DouyinWebAcl.PLATFORM);
            c.put("adapter", ADAPTER_ID);
            c.put("route", "webview");
            c.put("login", "qrcode");
            c.put("session", "webview_cookie_store+flush");
            JSONObject supports = new JSONObject();
            supports.put("video", true);
            supports.put("title", true);
            supports.put("description", true);
            supports.put("tags", true);
            supports.put("schedule", false);
            supports.put("private_visibility", false);
            c.put("supports", supports);
            JSONArray perms = new JSONArray();
            perms.put("android.permission.INTERNET");
            c.put("permissions", perms);
            c.put("acl", "DouyinWebAcl");
            c.put("user_agent", "desktop-chrome");
        } catch (Exception ignored) {
        }
        return c;
    }

    @Override
    public JSONObject lastDetail() {
        return lastDetail;
    }

    // ------------------------------------------------------------------ flow plumbing

    private static final class Flow {
        final CountDownLatch latch = new CountDownLatch(1);
        private JSONObject result;
        private boolean finished;

        synchronized boolean finish(JSONObject r) {
            if (finished) return false;
            finished = true;
            result = r;
            latch.countDown();
            return true;
        }

        synchronized boolean isFinished() {
            return finished;
        }

        JSONObject await(long ms, String fallbackOutput) {
            try {
                if (!latch.await(ms, TimeUnit.MILLISECONDS)) {
                    JSONObject r = new JSONObject();
                    try {
                        r.put("status", "failed");
                        r.put("returncode", -1);
                        r.put("output", fallbackOutput);
                        r.put("message", "adapter_watchdog");
                    } catch (Exception ignored) {
                    }
                    return r;
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            synchronized (this) {
                return result;
            }
        }
    }

    private static JSONObject parseJson(String s) {
        if (s == null) return null;
        try {
            return new JSONObject(s);
        } catch (Exception e) {
            return null;
        }
    }

    private static void put(JSONObject o, String key, Object value) {
        try {
            o.put(key, value);
        } catch (Exception ignored) {
        }
    }

    private static JSONObject baseResult(String status) {
        JSONObject r = new JSONObject();
        put(r, "status", status);
        return r;
    }

    // ------------------------------------------------------------------ login (QR)

    private static final class LoginState {
        long t0;
        long deadline;
        String alias = "主号";
        String lastQrSig = "";
        boolean qrReady = false;
        String qrPng = "";
        long lastRefreshAt = 0;
        int refreshCount = 0;
        int polls = 0;
        int loggedInSeen = 0;
    }

    @Override
    public synchronized JSONObject login(JSONObject ctx) {
        final Flow flow = new Flow();
        final LoginState st = new LoginState();
        final JSONObject timings = new JSONObject();
        st.alias = ctx != null ? ctx.optString("alias", "主号") : "主号";
        long timeoutMs = ctx != null ? ctx.optLong("timeout_ms", LOGIN_TIMEOUT_MS) : LOGIN_TIMEOUT_MS;
        if (timeoutMs <= 0) timeoutMs = LOGIN_TIMEOUT_MS;
        st.t0 = WebSession.mono();
        st.deadline = st.t0 + timeoutMs;
        Log.i(TAG, "login_start alias=" + st.alias + " timeout_ms=" + timeoutMs);

        session.loadUrl(DouyinWebAcl.HOME_URL);
        // hard watchdog, independent from polling (guards against stalled JS callbacks)
        session.postDelayed(() -> finishLogin(flow, st, timings, "timeout", null,
                "login_timeout: 等待登录超时，请重试。"), timeoutMs + 1500);
        session.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (flow.isFinished()) return;
                if (WebSession.mono() >= st.deadline) {
                    finishLogin(flow, st, timings, "timeout", null, "login_timeout: 等待登录超时，请重试。");
                    return;
                }
                session.eval(DouyinWebAcl.PROBE_JS, value -> {
                    if (flow.isFinished()) return;
                    JSONObject s = parseJson(value);
                    long now = WebSession.mono();
                    if (s != null && !s.has("error")) {
                        st.polls++;
                        String sig = s.optString("qrSig", "");
                        if (!sig.isEmpty() && !sig.equals(st.lastQrSig)) {
                            st.lastQrSig = sig;
                            if (!st.qrReady) {
                                st.qrReady = true;
                                put(timings, "qr_ready_ms", now - st.t0);
                                Log.i(TAG, "login_qr_ready ms=" + (now - st.t0) + " polls=" + st.polls
                                        + " href=" + s.optString("href", ""));
                            }
                            captureQr(flow, st, timings);
                        }
                        if (s.optBoolean("qrExpired", false) && now - st.lastRefreshAt > 4000) {
                            st.lastRefreshAt = now;
                            st.refreshCount++;
                            session.eval(DouyinWebAcl.JS_REFRESH_QR, null);
                            Log.i(TAG, "login_qr_expired_refresh#" + st.refreshCount);
                        }
                        if (s.optBoolean("loggedIn", false)) {
                            st.loggedInSeen++;
                            boolean hasSession = session.cookieDiagnostics().optBoolean("has_sessionid", false);
                            if (st.loggedInSeen >= 2 && (hasSession || st.loggedInSeen >= 10)) {
                                finishLogin(flow, st, timings, "success", "valid", "登录成功");
                                return;
                            }
                        } else {
                            st.loggedInSeen = 0;
                        }
                    } else if (session.mainFrameFailed()) {
                        finishLogin(flow, st, timings, "failed", "error", "login_network_error: 登录页加载失败，请检查网络后重试。");
                        return;
                    }
                    if (WebSession.mono() >= st.deadline) {
                        finishLogin(flow, st, timings, "timeout", null, "login_timeout: 等待登录超时，请重试。");
                        return;
                    }
                    session.postDelayed(this, POLL_MS);
                });
            }
        }, 1800);

        JSONObject result = flow.await(timeoutMs + 25_000L, "adapter_watchdog: 登录流程未在限定时间内返回（watchdog）");
        Log.i(TAG, "login_end " + result);
        return result;
    }

    private void captureQr(Flow flow, LoginState st, JSONObject timings) {
        session.eval(DouyinWebAcl.JS_FETCH_QR, src -> {
            if (src == null || !src.startsWith("data:image/")) {
                Log.w(TAG, "qr_fetch_not_dataurl len=" + (src == null ? -1 : src.length()));
                return;
            }
            try {
                int comma = src.indexOf(',');
                String meta = src.substring(0, comma);
                String b64 = src.substring(comma + 1);
                byte[] bytes = Base64.decode(b64, Base64.DEFAULT);
                File out = new File(artifactsDir, "qrcode.png");
                File tmp = new File(artifactsDir, "qrcode.png.tmp");
                try (FileOutputStream fos = new FileOutputStream(tmp)) {
                    fos.write(bytes);
                }
                if (out.exists()) out.delete();
                tmp.renameTo(out);
                st.qrPng = out.getAbsolutePath();
                put(timings, "qr_png_bytes", bytes.length);
                put(timings, "qr_captured_ms", WebSession.mono() - st.t0);
                Log.i(TAG, "qr_saved path=" + out.getAbsolutePath() + " bytes=" + bytes.length
                        + " meta=" + meta.substring(0, Math.min(30, meta.length())));
                // preserve every QR so evidence survives re-logins
                File copy = new File(artifactsDir, "qrcode_" + System.currentTimeMillis() + ".png");
                try (FileOutputStream fos = new FileOutputStream(copy)) {
                    fos.write(bytes);
                }
            } catch (Exception e) {
                Log.w(TAG, "qr_save_failed", e);
            }
        });
    }

    private void finishLogin(Flow flow, LoginState st, JSONObject timings, String status, String accountStatus, String message) {
        if (flow.isFinished()) return;
        JSONObject r = baseResult(status);
        try {
            if (accountStatus != null) r.put("account_status", accountStatus);
            r.put("message", message);
            put(timings, "login_total_ms", WebSession.mono() - st.t0);
            r.put("timings", timings);
            if (!st.qrPng.isEmpty()) r.put("qr_png", st.qrPng);
            r.put("polls", st.polls);
            r.put("qr_refresh_count", st.refreshCount);
            if ("success".equals(status)) {
                session.flushCookies();
                r.put("session", session.cookieDiagnostics());
            }
        } catch (Exception ignored) {
        }
        flow.finish(r);
    }

    // ------------------------------------------------------------------ check (session validity)

    @Override
    public synchronized JSONObject check(JSONObject ctx) {
        final Flow flow = new Flow();
        final JSONObject timings = new JSONObject();
        final long t0 = WebSession.mono();
        long timeoutMs = ctx != null ? ctx.optLong("timeout_ms", CHECK_TIMEOUT_MS) : CHECK_TIMEOUT_MS;
        if (timeoutMs <= 0) timeoutMs = CHECK_TIMEOUT_MS;
        final long deadline = t0 + timeoutMs;
        Log.i(TAG, "check_start timeout_ms=" + timeoutMs);

        // Fast path: a persisted session must carry the sessionid cookie; without it the page check would
        // race the SPA boot and mis-report blank creator pages as logged in.
        if (!session.cookieDiagnostics().optBoolean("has_sessionid", false)) {
            JSONObject r = baseResult("expired");
            try {
                r.put("message", "未检测到有效的登录会话（缺少 sessionid Cookie），请重新登录。");
                put(timings, "check_total_ms", WebSession.mono() - t0);
                r.put("timings", timings);
                r.put("session", session.cookieDiagnostics());
            } catch (Exception ignored) {
            }
            Log.i(TAG, "check_end " + r);
            return r;
        }

        session.loadUrl(DouyinWebAcl.UPLOAD_URL);
        session.postDelayed(() -> finishCheck(flow, timings, t0, "error", "check_timeout: 未能确认登录状态，请检查网络后重试。"),
                timeoutMs + 1500);
        session.postDelayed(new Runnable() {
            int seenLoggedIn = 0;
            int polls = 0;
            @Override
            public void run() {
                if (flow.isFinished()) return;
                session.eval(DouyinWebAcl.PROBE_JS, value -> {
                    if (flow.isFinished()) return;
                    JSONObject s = parseJson(value);
                    long now = WebSession.mono();
                    polls++;
                    if (s != null && !s.has("error")) {
                        if (DouyinWebAcl.looksLikeLoginWall(s)) {
                            finishCheck(flow, timings, t0, "expired", "登录已过期，请重新登录。");
                            return;
                        }
                        boolean loggedIn = s.optBoolean("loggedIn", false) && DouyinWebAcl.isLoggedInUrl(s.optString("href", ""));
                        if (loggedIn) {
                            seenLoggedIn++;
                            if (seenLoggedIn >= 2 && now - t0 >= 1800) {
                                put(timings, "polls", polls);
                                finishCheck(flow, timings, t0, "valid", "登录状态有效。");
                                return;
                            }
                        } else {
                            seenLoggedIn = 0;
                        }
                    }
                    if (now >= deadline) {
                        finishCheck(flow, timings, t0, "error", "check_timeout: 未能确认登录状态，请检查网络后重试。");
                        return;
                    }
                    session.postDelayed(this, 700L);
                });
            }
        }, 1500);

        JSONObject result = flow.await(timeoutMs + 20_000L, "adapter_watchdog: 检查登录状态未在限定时间内返回（watchdog）");
        Log.i(TAG, "check_end " + result);
        return result;
    }

    private void finishCheck(Flow flow, JSONObject timings, long t0, String status, String message) {
        if (flow.isFinished()) return;
        JSONObject r = baseResult(status);
        try {
            r.put("message", message);
            put(timings, "check_total_ms", WebSession.mono() - t0);
            r.put("timings", timings);
            if ("valid".equals(status)) {
                r.put("session", session.cookieDiagnostics());
            }
        } catch (Exception ignored) {
        }
        flow.finish(r);
    }

    // ------------------------------------------------------------------ publish

    private static final class PublishState {
        JSONObject req;
        long t0;
        long hardDeadline;
        JSONObject timings = new JSONObject();
        File video;
        String title = "";
        String desc = "";
        String[] tags = new String[0];
        String uploadUrl = DouyinWebAcl.UPLOAD_URL;
        int phase = PHASE_LOAD;
        long phaseStart;
        long uploadClickAt;
        long submitClickedAt;
        long lastFillAt;
        int fillAttempts = 0;
        boolean fillInFlight = false;
        boolean clickInFlight = false;
        int uploadClickCount = 1;
        boolean submitClicked = false;
        // Test-only seam (issue #12): hold the receipt outcome for N ms AFTER the
        // platform accepted the submission (success URL observed) so a force-stop
        // can be injected in the submit window to verify no duplicate publish.
        long postSubmitHoldMs = 0;
        boolean submitHeld = false;
    }

    @Override
    public synchronized JSONObject publish(String requestJson) {
        final Flow flow = new Flow();
        final PublishState st = new PublishState();
        try {
            st.req = new JSONObject(requestJson == null ? "{}" : requestJson);
        } catch (Exception e) {
            return immediateFailure(st, "bad_request", "bad_request: 发布请求不是合法 JSON。", -1);
        }
        st.t0 = WebSession.mono();
        st.phaseStart = st.t0;
        // hard deadline = sum of all phase deadlines + slack; every phase also has its own deadline
        st.hardDeadline = st.t0 + PAGE_LOAD_TIMEOUT_MS + TITLE_INPUT_TIMEOUT_MS + UPLOAD_COMPLETE_TIMEOUT_MS
                + SUBMIT_TIMEOUT_MS + 60_000L;
        applyTestSeams(st);
        st.video = new File(st.req.optString("video_path", ""));
        st.title = normalizeTitle(st.req.optString("title", ""));
        st.desc = st.req.optString("desc", "");
        st.tags = parseTags(st.req.opt("tags"));

        Log.i(TAG, "publish_start title=" + st.title + " video=" + st.video.getAbsolutePath()
                + " exists=" + st.video.exists() + " size=" + st.video.length());

        if (!st.video.exists() || !st.video.isFile() || st.video.length() <= 0) {
            return immediateFailure(st, "video_missing", DouyinWebAcl.OUT_VIDEO_MISSING, -1);
        }

        session.loadUrl(st.uploadUrl);
        session.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (flow.isFinished()) return;
                if (WebSession.mono() >= st.hardDeadline) {
                    failPublish(flow, st, "unfinished", DouyinWebAcl.OUT_UNFINISHED, -1);
                    return;
                }
                session.eval(DouyinWebAcl.PROBE_JS, value -> {
                    if (flow.isFinished()) return;
                    JSONObject s = parseJson(value);
                    stepPublish(flow, st, s, WebSession.mono());
                });
            }
        }, 1600);

        JSONObject outcome = flow.await((st.hardDeadline - st.t0) + 25_000L,
                "adapter_watchdog: 发布流程未在限定时间内返回（watchdog）");
        Log.i(TAG, "publish_end " + outcome);
        return outcome;
    }

    /**
     * Test-only seams used to smoke-test the fail-fast paths on device without touching
     * the core contract: the host activity writes {@code test_seams.json} next to the
     * artifacts for a single run and deletes it right after. Absent in normal runs.
     */
    private void applyTestSeams(PublishState st) {
        if (artifactsDir == null) return;
        File seamsFile = new File(artifactsDir, "test_seams.json");
        if (!seamsFile.isFile()) return;
        try {
            JSONObject seams = new JSONObject(new String(java.nio.file.Files.readAllBytes(seamsFile.toPath()),
                    StandardCharsets.UTF_8));
            long cap = seams.optLong("timeout_ms", 0);
            if (cap > 0) st.hardDeadline = Math.min(st.hardDeadline, st.t0 + Math.max(500L, cap));
            String uploadOverride = seams.optString("upload_url", "");
            if (!uploadOverride.isEmpty()) st.uploadUrl = uploadOverride;
            st.postSubmitHoldMs = Math.max(0L, seams.optLong("post_submit_hold_ms", 0));
            Log.i(TAG, "test_seams_applied timeout_ms=" + cap + " upload_url=" + st.uploadUrl
                    + " post_submit_hold_ms=" + st.postSubmitHoldMs);
        } catch (Throwable e) {
            Log.w(TAG, "test_seams_read_failed", e);
        }
    }

    private void stepPublish(final Flow flow, final PublishState st, final JSONObject s, final long t) {
        if (flow.isFinished()) return;
        try {
            if (s != null) {
                stepPublishInner(flow, st, s, t);
            }
        } catch (Throwable e) {
            Log.w(TAG, "publish_step_error", e);
            failPublish(flow, st, "adapter_error", "adapter_error: " + e, -1);
            return;
        }
        if (!flow.isFinished()) {
            session.postDelayed(new Runnable() {
                @Override
                public void run() {
                    if (flow.isFinished()) return;
                    if (WebSession.mono() >= st.hardDeadline) {
                        failPublish(flow, st, "unfinished", DouyinWebAcl.OUT_UNFINISHED, -1);
                        return;
                    }
                    session.eval(DouyinWebAcl.PROBE_JS, value -> {
                        if (flow.isFinished()) return;
                        stepPublish(flow, st, parseJson(value), WebSession.mono());
                    });
                }
            }, POLL_MS);
        }
    }

    private void stepPublishInner(final Flow flow, final PublishState st, final JSONObject s, final long t) {
        String href = s.optString("href", "");
        if (st.phase < PHASE_FILL && DouyinWebAcl.looksLikeLoginWall(s)) {
            failPublish(flow, st, "login_expired", DouyinWebAcl.OUT_LOGIN_EXPIRED, 2);
            return;
        }
        switch (st.phase) {
            case PHASE_LOAD: {
                if (s.optBoolean("hasUploadInput", false)) {
                    put(st.timings, "page_load_ms", t - st.t0);
                    st.uploadClickAt = t;
                    st.phase = PHASE_OPEN_PUBLISH;
                    st.phaseStart = t;
                    st.clickInFlight = true;
                    session.setPendingUploadFile(st.video);
                    session.eval(DouyinWebAcl.JS_CLICK_UPLOAD_INPUT, v -> {
                        st.clickInFlight = false;
                        Log.i(TAG, "upload_input_click=" + v + " ms=" + (WebSession.mono() - st.t0));
                        if (v == null || "not_found".equals(v) || v.startsWith("err")) {
                            failPublish(flow, st, "page_changed", DouyinWebAcl.OUT_NO_UPLOAD_ENTRY, -1);
                        }
                    });
                    // JS click lacks user activation -> Chromium blocks the file chooser.
                    // Follow up with a synthesized touch tap on the visible upload entry.
                    session.postDelayed(new Runnable() {
                        @Override
                        public void run() {
                            if (flow.isFinished() || st.phase != PHASE_OPEN_PUBLISH) return;
                            if (session.lastFileChooserAt() > 0) return;
                            tapUploadTarget(st, "after_js_click");
                        }
                    }, 1400);
                } else if (t - st.phaseStart >= PAGE_LOAD_TIMEOUT_MS) {
                    if (s.optBoolean("loggedIn", false)) {
                        // Console is logged in and rendered, yet the upload widget never appeared: page changed.
                        failPublish(flow, st, "page_changed", DouyinWebAcl.OUT_NO_UPLOAD_ENTRY, -1);
                    } else {
                        failPublish(flow, st, "page_load_failed", DouyinWebAcl.OUT_PAGE_LOAD_FAILED, -1);
                    }
                }
                break;
            }
            case PHASE_OPEN_PUBLISH: {
                if (s.optBoolean("uploadFailed", false)) {
                    failPublish(flow, st, "video_upload_failed", DouyinWebAcl.OUT_UPLOAD_FAILED, -1);
                } else if (s.optBoolean("hasTitleInput", false)) {
                    put(st.timings, "publish_page_ms", t - st.uploadClickAt);
                    Log.i(TAG, "publish_page_ready ms=" + (t - st.t0));
                    st.phase = PHASE_FILL;
                    st.phaseStart = t;
                    doFill(st);
                } else if (session.lastFileChooserAt() > 0 && s.optBoolean("hasUploadInput", false)
                        && t - session.lastFileChooserAt() >= 12_000) {
                    // File was handed to the page, yet it settled back on the upload entry:
                    // the platform rejected the video before opening the edit page.
                    failPublish(flow, st, "upload_rejected", DouyinWebAcl.OUT_UPLOAD_REJECTED, -1);
                } else if (!st.clickInFlight && session.lastFileChooserAt() == 0 && t - st.uploadClickAt > 6000) {
                    if (st.uploadClickCount < 10) {
                        st.uploadClickCount++;
                        session.setPendingUploadFile(st.video);
                        tapUploadTarget(st, "reclick#" + st.uploadClickCount);
                    } else if (t - st.phaseStart >= TITLE_INPUT_TIMEOUT_MS) {
                        failPublish(flow, st, "file_chooser_not_opened", DouyinWebAcl.OUT_FILE_CHOOSER_NOT_OPENED, -1);
                    }
                } else if (t - st.phaseStart >= TITLE_INPUT_TIMEOUT_MS) {
                    String out;
                    if (session.lastFileChooserAt() == 0) {
                        out = DouyinWebAcl.OUT_FILE_CHOOSER_NOT_OPENED;
                    } else if (s.optBoolean("hasUploadInput", false)) {
                        out = DouyinWebAcl.OUT_UPLOAD_REJECTED;
                    } else {
                        out = DouyinWebAcl.OUT_PUBLISH_PAGE_NOT_REACHED;
                    }
                    failPublish(flow, st, "page_changed", out, -1);
                }
                break;
            }
            case PHASE_FILL: {
                if (s.optBoolean("hasTitleInput", false) && st.title.equals(s.optString("titleValue", ""))) {
                    put(st.timings, "title_filled_ms", t - st.t0);
                    Log.i(TAG, "title_desc_filled ms=" + (t - st.t0) + " value_len=" + st.title.length());
                    st.phase = PHASE_WAIT_UPLOAD;
                    st.phaseStart = t;
                } else if (!st.fillInFlight && st.fillAttempts < 5 && t - st.lastFillAt >= 800) {
                    doFill(st);
                } else if (t - st.phaseStart >= 20_000) {
                    failPublish(flow, st, "page_changed", DouyinWebAcl.OUT_TITLE_FILL_FAILED, -1);
                }
                break;
            }
            case PHASE_WAIT_UPLOAD: {
                if (s.optBoolean("uploadFailed", false)) {
                    failPublish(flow, st, "video_upload_failed", DouyinWebAcl.OUT_UPLOAD_FAILED, -1);
                } else if (s.optBoolean("reupload", false)) {
                    put(st.timings, "upload_ready_ms", t - st.t0);
                    Log.i(TAG, "upload_complete ms=" + (t - st.t0));
                    if (!st.clickInFlight) {
                        st.clickInFlight = true;
                        session.eval(DouyinWebAcl.JS_CLICK_PUBLISH, v -> {
                            st.clickInFlight = false;
                            long now = WebSession.mono();
                            Log.i(TAG, "publish_click=" + v + " ms=" + (now - st.t0));
                            if ("clicked".equals(v)) {
                                st.submitClicked = true;
                                st.submitClickedAt = now;
                                st.phase = PHASE_VERIFY;
                                st.phaseStart = now;
                                put(st.timings, "submit_click_ms", now - st.t0);
                            } else if ("disabled".equals(v)) {
                                st.phase = PHASE_SUBMIT_RETRY;
                                st.phaseStart = now;
                            } else {
                                failPublish(flow, st, "page_changed", DouyinWebAcl.OUT_PUBLISH_BTN_MISSING, -1);
                            }
                        });
                    }
                } else if (t - st.phaseStart >= UPLOAD_COMPLETE_TIMEOUT_MS) {
                    failPublish(flow, st, "upload_incomplete", DouyinWebAcl.OUT_UPLOAD_INCOMPLETE, -1);
                }
                break;
            }
            case PHASE_SUBMIT_RETRY: {
                if (t - st.phaseStart >= 20_000) {
                    failPublish(flow, st, "publish_button_disabled", DouyinWebAcl.OUT_PUBLISH_BTN_DISABLED, -1);
                } else if (!st.clickInFlight) {
                    st.clickInFlight = true;
                    session.eval(DouyinWebAcl.JS_CLICK_PUBLISH, v -> {
                        st.clickInFlight = false;
                        long now = WebSession.mono();
                        Log.i(TAG, "publish_click_retry=" + v + " ms=" + (now - st.t0));
                        if ("clicked".equals(v)) {
                            st.submitClicked = true;
                            st.submitClickedAt = now;
                            st.phase = PHASE_VERIFY;
                            st.phaseStart = now;
                            put(st.timings, "submit_click_ms", now - st.t0);
                        } else if ("not_found".equals(v)) {
                            failPublish(flow, st, "page_changed", DouyinWebAcl.OUT_PUBLISH_BTN_MISSING, -1);
                        }
                    });
                }
                break;
            }
            case PHASE_VERIFY: {
                if (DouyinWebAcl.isPublishSuccessUrl(href)) {
                    succeedPublish(flow, st, t);
                } else if (s.optBoolean("verifyPrompt", false)) {
                    failPublish(flow, st, "verification_required", DouyinWebAcl.OUT_VERIFICATION_REQUIRED, -1);
                } else if (s.optBoolean("rejected", false)) {
                    failPublish(flow, st, "platform_rejected", DouyinWebAcl.OUT_PLATFORM_REJECTED, -1);
                } else if (t - st.submitClickedAt >= SUBMIT_TIMEOUT_MS) {
                    failPublish(flow, st, "submit_timeout", DouyinWebAcl.OUT_SUBMIT_TIMEOUT, -1);
                }
                break;
            }
            default:
                break;
        }
    }

    /** Ask the ACL where the visible upload entry is, then synthesize a touch tap there. */
    private void tapUploadTarget(final PublishState st, final String tag) {
        session.eval(DouyinWebAcl.JS_UPLOAD_TAP_TARGET, v -> {
            JSONObject o = parseJson(v);
            if (o == null || !o.optBoolean("ok", false)) {
                Log.i(TAG, "upload_tap_target " + tag + " not_found raw=" + v);
                return;
            }
            double x = o.optDouble("x", -1);
            double y = o.optDouble("y", -1);
            double innerW = o.optDouble("innerW", 0);
            if (innerW <= 0 || x < 0 || y < 0) {
                Log.i(TAG, "upload_tap_target " + tag + " bad_coords " + v);
                return;
            }
            int w = session.view().getWidth();
            if (w <= 0) {
                Log.i(TAG, "upload_tap_target " + tag + " view_not_laid_out");
                return;
            }
            float k = (float) (w / innerW);
            float px = (float) (x * k);
            float py = (float) (y * k);
            Log.i(TAG, "upload_tap " + tag + " kind=" + o.optString("kind") + " css=" + x + "," + y
                    + " px=" + px + "," + py + " viewW=" + w + " innerW=" + innerW);
            session.tap(px, py);
        });
    }

    private void doFill(final PublishState st) {
        if (st.fillInFlight) return;
        st.fillInFlight = true;
        st.fillAttempts++;
        st.lastFillAt = WebSession.mono();
        session.eval(DouyinWebAcl.jsFillFields(st.title, st.desc, st.tags), v -> {
            st.fillInFlight = false;
            Log.i(TAG, "fill_fields#" + st.fillAttempts + "=" + v);
        });
    }

    private void succeedPublish(Flow flow, PublishState st, long t) {
        if (flow.isFinished()) return;
        put(st.timings, "surface_ms", t - st.t0);
        put(st.timings, "submit_confirm_ms", t - st.submitClickedAt);
        put(st.timings, "total_ms", t - st.t0);
        JSONObject outcome = new JSONObject();
        put(outcome, "status", "success");
        put(outcome, "returncode", 0);
        put(outcome, "output", DouyinWebAcl.OUT_SUCCESS);
        put(outcome, "message", "发布成功");
        JSONObject detail = buildDetail(st, outcome, "success", "");
        lastDetail = detail;
        if (st.postSubmitHoldMs > 0 && !st.submitHeld) {
            // Platform already accepted; hold the outcome to give a force-stop
            // test a deterministic window in which the receipt is not yet saved.
            st.submitHeld = true;
            Log.i(TAG, "post_submit_hold ms=" + st.postSubmitHoldMs + " platform_accepted=true");
            session.postDelayed(() -> {
                Log.i(TAG, "post_submit_hold_release");
                flow.finish(outcome);
            }, st.postSubmitHoldMs);
            return;
        }
        flow.finish(outcome);
    }

    private void failPublish(Flow flow, PublishState st, String code, String output, int returncode) {
        if (flow.isFinished()) return;
        long now = WebSession.mono();
        put(st.timings, "total_ms", now - st.t0);
        JSONObject outcome = new JSONObject();
        put(outcome, "status", "failed");
        put(outcome, "returncode", returncode);
        put(outcome, "output", output);
        put(outcome, "message", code);
        JSONObject detail = buildDetail(st, outcome, code, PHASE_NAMES[Math.min(st.phase, PHASE_NAMES.length - 1)]);
        lastDetail = detail;
        Log.i(TAG, "publish_failed code=" + code + " output=" + output + " ms=" + (now - st.t0));
        flow.finish(outcome);
    }

    private JSONObject immediateFailure(PublishState st, String code, String output, int returncode) {
        JSONObject outcome = new JSONObject();
        put(outcome, "status", "failed");
        put(outcome, "returncode", returncode);
        put(outcome, "output", output);
        put(outcome, "message", code);
        put(st.timings, "total_ms", WebSession.mono() - st.t0);
        lastDetail = buildDetail(st, outcome, code, "precheck");
        Log.i(TAG, "publish_failed_immediate code=" + code);
        return outcome;
    }

    private JSONObject buildDetail(PublishState st, JSONObject outcome, String code, String phaseName) {
        JSONObject detail = new JSONObject();
        try {
            detail.put("adapter", ADAPTER_ID);
            detail.put("platform", DouyinWebAcl.PLATFORM);
            detail.put("account", st.req != null ? st.req.optString("account", "") : "");
            detail.put("title", st.title);
            detail.put("video_path", st.video != null ? st.video.getAbsolutePath() : "");
            detail.put("video_bytes", st.video != null ? st.video.length() : 0);
            detail.put("code", code);
            detail.put("phase", phaseName);
            detail.put("outcome", outcome);
            detail.put("timings", st.timings);
            detail.put("wall_clock_ms", System.currentTimeMillis());
        } catch (Exception ignored) {
        }
        return detail;
    }

    private static String normalizeTitle(String raw) {
        String t = raw == null ? "" : raw.trim();
        if (t.length() > 30) t = t.substring(0, 30);
        return t;
    }

    private static String[] parseTags(Object tags) {
        List<String> out = new ArrayList<>();
        if (tags instanceof JSONArray) {
            JSONArray arr = (JSONArray) tags;
            for (int i = 0; i < arr.length(); i++) {
                String v = arr.optString(i, "").trim();
                if (!v.isEmpty()) out.add(v.replaceFirst("^#+", ""));
            }
        } else if (tags instanceof String) {
            for (String part : ((String) tags).split("[,，\\s]+")) {
                String v = part.trim().replaceFirst("^#+", "");
                if (!v.isEmpty()) out.add(v);
            }
        }
        return out.toArray(new String[0]);
    }
}