package com.mixfleet.probe.publish;

import android.app.Activity;
import android.content.ContentUris;
import android.content.ContentValues;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.util.Log;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import com.mixfleet.probe.CoreBridge;
import com.mixfleet.probe.R;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Host activity for the publish adapters (issue #11).
 *
 * It owns the WebView (via WebSession) and drives one flow per intent:
 *   action=login        抖音登录并持久化会话（本机验证码/密码/扫码；二维码保存到 files/publish/qrcode.png）
 *   action=check        校验已持久化的会话是否仍有效
 *   action=host_publish 经共享核心状态机 + 组合根适配器发布一条成片
 *   action=retry        按 task_id 重试失败回执
 *   action=settings     合并 settings patch 到 state.json
 *   action=selftest     组合根/开放接口占位适配器自检
 *   action=probe        调试：加载 URL 并抓取页面探针
 *
 * Every flow writes a result JSON under <external files>/publish/ and logs a
 * one-line summary under tag MixFleetPublish.
 */
public class PublishWebActivity extends Activity {
    public static final String TAG = "MixFleetPublish";
    public static final String DEFAULT_ALIAS = "测试号";

    private WebSession session;
    private File dataDir;
    private File artifactsDir;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private long probeStartedAt;
    private int probeTicks = 0;

    // Issue #27: single-phone login (SMS / password / QR-to-gallery) state.
    private boolean isLoginAction = false;
    private String loginMode = "sms";
    private boolean loginTabAutoApplied = false;
    private TextView loginHintView;
    private Uri savedGalleryQrUri;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        File extRoot = getExternalFilesDir(null);
        dataDir = new File(extRoot, "data");
        artifactsDir = new File(extRoot, "publish");
        dataDir.mkdirs();
        artifactsDir.mkdirs();

        String action = getIntent() != null ? getIntent().getStringExtra("action") : null;
        if (action == null || action.isEmpty()) action = "probe";
        isLoginAction = "login".equals(action);
        if (isLoginAction) {
            loginMode = normalizeLoginMode(getIntent() != null ? getIntent().getStringExtra("login_mode") : null);
        }
        Log.i(TAG, "activity_start action=" + action + " login_mode=" + loginMode + " core=" + CoreBridge.mixfleetVersion());

        if ("probe".equals(action)) {
            this.session = new WebSession(this);
            setContentView(session.view());
            runProbe();
            return;
        }

        final String route = getIntent().getStringExtra("route"); // "openapi" → override douyin slot
        startKeepAlive();
        final PublishCompositionRoot root = "openapi".equals(route)
                ? PublishCompositionRoot.withOpenApiOverride(DouyinWebAcl.PLATFORM)
                : PublishCompositionRoot.defaults();
        final PublishAdapter adapter;
        if ("openapi".equals(route)) {
            adapter = root.create(DouyinWebAcl.PLATFORM, null, artifactsDir);
        } else {
            this.session = new WebSession(this);
            if (isLoginAction) {
                // Clear any previous QR so「存二维码」never saves a stale image from an earlier run.
                File staleQr = new File(artifactsDir, "qrcode.png");
                if (staleQr.exists()) staleQr.delete();
                setContentView(buildLoginContainer());
                cleanupQrGalleryAsync("login_start");
                scheduleAutoLoginTab();
                // Test seam (same intent extra channel): trigger the「存二维码」handler at a
                // fixed delay because adb cannot inject touches on this device.
                long debugSaveAt = getIntent() != null ? getIntent().getLongExtra("debug_save_qr_at_ms", -1) : -1;
                if (debugSaveAt >= 0) {
                    Log.i(TAG, "login_debug_save_qr_scheduled at_ms=" + debugSaveAt);
                    session.postDelayed(new Runnable() {
                        @Override public void run() { saveQrToGalleryManual(); }
                    }, debugSaveAt);
                }
            } else {
                setContentView(session.view());
            }
            adapter = root.create(DouyinWebAcl.PLATFORM, session, artifactsDir);
        }
        Log.i(TAG, "activity_adapter id=" + adapter.id() + " platform=" + adapter.platform() + " route=" + route);
        final String finalAction = action;
        worker.execute(() -> {
            try {
                runAction(finalAction, root, adapter, route);
            } catch (Throwable t) {
                Log.e(TAG, "action_failed action=" + finalAction, t);
                try {
                    JSONObject err = new JSONObject();
                    err.put("action", finalAction);
                    err.put("error", String.valueOf(t));
                    writeJson(new File(artifactsDir, finalAction + "_error.json"), err);
                    appendMetric(err);
                } catch (Exception ignored) {
                }
            } finally {
                runOnUiThread(() -> finish());
            }
        });
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        worker.shutdownNow();
        if (isLoginAction) {
            // D2 (issue #15/#27): QR handed to Douyin's album scanner is transient; remove it
            // when the login page closes so an uninstall leaves no QR residue in Pictures/MixFleet.
            deleteSavedGalleryQr("activity_destroy");
            cleanupQrGalleryAsync("activity_destroy");
        }
        if (session != null) session.flushCookies();
        try {
            stopService(new android.content.Intent(this, PublishKeepAliveService.class));
        } catch (Throwable ignored) {
        }
    }

    private void startKeepAlive() {
        try {
            android.content.Intent i = new android.content.Intent(this, PublishKeepAliveService.class);
            if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
                startForegroundService(i);
            } else {
                startService(i);
            }
        } catch (Throwable t) {
            Log.w(TAG, "keepalive_start_request_failed", t);
        }
    }

    // ------------------------------------------------------------------ login single-phone UI (issue #27)

    private String normalizeLoginMode(String raw) {
        if (raw == null) return "sms";
        String m = raw.trim().toLowerCase(Locale.US);
        if ("qr".equals(m) || "password".equals(m) || "sms".equals(m)) return m;
        return "sms";
    }

    private View buildLoginContainer() {
        final float d = getResources().getDisplayMetrics().density;
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(getColor(R.color.bg));

        loginHintView = new TextView(this);
        loginHintView.setText(getString(R.string.login_single_phone_tip));
        loginHintView.setTextSize(12f);
        loginHintView.setTextColor(getColor(R.color.warn_text));
        loginHintView.setBackgroundColor(getColor(R.color.warn_bg));
        loginHintView.setLineSpacing(0f, 1.2f);
        int pad = Math.round(10 * d);
        loginHintView.setPadding(pad, Math.round(8 * d), pad, Math.round(8 * d));
        root.addView(loginHintView, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setPadding(Math.round(6 * d), Math.round(4 * d), Math.round(6 * d), Math.round(4 * d));
        row.setBackgroundColor(getColor(R.color.surface));
        addLoginTabButton(row, R.string.login_tab_sms, "验证码登录", true);
        addLoginTabButton(row, R.string.login_tab_password, "密码登录", true);
        addLoginTabButton(row, R.string.login_tab_qr, "扫码登录", false);
        addLoginSaveQrButton(row);
        root.addView(row, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        root.addView(session.view(), new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        return root;
    }

    private String loginDisplayLabel(String mode) {
        if ("password".equals(mode)) return getString(R.string.login_tab_password);
        if ("qr".equals(mode)) return getString(R.string.login_tab_qr);
        return getString(R.string.login_tab_sms);
    }

    private Button newLoginBarButton(int textRes) {
        final float d = getResources().getDisplayMetrics().density;
        Button b = new Button(this, null, 0, R.style.Widget_SecondaryButton);
        b.setText(textRes);
        b.setAllCaps(false);
        b.setTextSize(12f);
        b.setSingleLine(true);
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setMinHeight(Math.round(48 * d));
        b.setMinimumHeight(Math.round(48 * d));
        b.setPadding(Math.round(2 * d), 0, Math.round(2 * d), 0);
        b.setTextColor(getColor(R.color.text_primary));
        return b;
    }

    private void addLoginTabButton(LinearLayout row, int textRes, final String pageLabel, final boolean focusInput) {
        final float d = getResources().getDisplayMetrics().density;
        Button b = newLoginBarButton(textRes);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        lp.leftMargin = Math.round(2 * d);
        lp.rightMargin = Math.round(2 * d);
        b.setLayoutParams(lp);
        b.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                selectLoginTab(pageLabel, focusInput, "bar");
            }
        });
        row.addView(b);
    }

    private void addLoginSaveQrButton(LinearLayout row) {
        final float d = getResources().getDisplayMetrics().density;
        Button b = newLoginBarButton(R.string.login_save_qr);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        lp.leftMargin = Math.round(2 * d);
        lp.rightMargin = Math.round(2 * d);
        b.setLayoutParams(lp);
        b.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                saveQrToGalleryManual();
            }
        });
        row.addView(b);
    }

    private void updateLoginHint(final String text) {
        runOnUiThread(new Runnable() {
            @Override public void run() {
                if (loginHintView != null) loginHintView.setText(text);
            }
        });
    }

    private void selectLoginTab(final String pageLabel, final boolean focusInput, final String source) {
        if (session == null) return;
        session.eval(DouyinWebAcl.jsClickLoginTab(pageLabel), new WebSession.EvalCallback() {
            @Override public void onValue(String value) {
                final String result = value == null ? "null" : value;
                Log.i(TAG, "login_tab_clicked tab=" + pageLabel + " source=" + source + " result=" + result);
                if (result.contains("clicked")) {
                    updateLoginHint(getString(R.string.login_tab_switched_fmt, pageLabel));
                    if (focusInput) {
                        session.postDelayed(new Runnable() {
                            @Override public void run() {
                                session.eval(DouyinWebAcl.JS_FOCUS_LOGIN_INPUT, new WebSession.EvalCallback() {
                                    @Override public void onValue(String focusResult) {
                                        Log.i(TAG, "login_input_focus tab=" + pageLabel + " result=" + focusResult);
                                    }
                                });
                            }
                        }, 700);
                    }
                } else if (result.contains("not_found")) {
                    updateLoginHint(getString(R.string.login_tab_not_found_fmt, pageLabel));
                }
            }
        });
    }

    /** Auto-switch to the requested login tab once the creator login page has rendered. */
    private void scheduleAutoLoginTab() {
        if ("qr".equals(loginMode)) {
            Log.i(TAG, "login_default_tab mode=qr (no auto click)");
            return;
        }
        final String pageLabel = loginDisplayLabel(loginMode);
        final long t0 = SystemClock.elapsedRealtime();
        session.postDelayed(new Runnable() {
            @Override public void run() {
                pollAutoLoginTab(pageLabel, t0);
            }
        }, 1200);
    }

    private void pollAutoLoginTab(final String pageLabel, final long t0) {
        if (loginTabAutoApplied || isFinishing() || isDestroyed()) return;
        final long elapsed = SystemClock.elapsedRealtime() - t0;
        if (elapsed > 15000) {
            Log.i(TAG, "login_tab_auto_giveup mode=" + loginMode + " elapsed_ms=" + elapsed);
            return;
        }
        session.eval(DouyinWebAcl.PROBE_JS, new WebSession.EvalCallback() {
            @Override public void onValue(String value) {
                if (loginTabAutoApplied || isFinishing() || isDestroyed()) return;
                try {
                    JSONObject s = new JSONObject(value == null ? "{}" : value);
                    boolean loginPage = s.optBoolean("scanLogin", false)
                            || s.optBoolean("phoneLogin", false)
                            || s.optBoolean("qrContainer", false);
                    if (loginPage) {
                        loginTabAutoApplied = true;
                        Log.i(TAG, "login_default_tab mode=" + loginMode + " elapsed_ms="
                                + (SystemClock.elapsedRealtime() - t0));
                        selectLoginTab(pageLabel, true, "auto");
                        return;
                    }
                } catch (Exception ignored) {
                }
                session.postDelayed(new Runnable() {
                    @Override public void run() {
                        pollAutoLoginTab(pageLabel, t0);
                    }
                }, 700);
            }
        });
    }

    private void saveQrToGalleryManual() {
        File qr = new File(artifactsDir, "qrcode.png");
        if (!qr.exists() || qr.length() <= 0) {
            Log.i(TAG, "login_qr_save_failed reason=qr_not_ready");
            updateLoginHint(getString(R.string.login_qr_not_ready));
            Toast.makeText(getApplicationContext(), R.string.login_qr_not_ready, Toast.LENGTH_SHORT).show();
            return;
        }
        try {
            deleteSavedGalleryQr("replace_before_save");
            cleanupQrGallerySync("before_save");
            byte[] bytes = java.nio.file.Files.readAllBytes(qr.toPath());
            Uri uri;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ContentValues values = new ContentValues();
                values.put(MediaStore.Images.Media.DISPLAY_NAME, "MixFleet_QR_login.png");
                values.put(MediaStore.Images.Media.MIME_TYPE, "image/png");
                values.put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/MixFleet");
                values.put(MediaStore.Images.Media.IS_PENDING, 1);
                uri = getContentResolver().insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values);
                if (uri == null) throw new IllegalStateException("MediaStore insert returned null");
                try (java.io.OutputStream os = getContentResolver().openOutputStream(uri)) {
                    if (os == null) throw new IllegalStateException("MediaStore openOutputStream null");
                    os.write(bytes);
                }
                ContentValues done = new ContentValues();
                done.put(MediaStore.Images.Media.IS_PENDING, 0);
                getContentResolver().update(uri, done, null, null);
            } else {
                String url = MediaStore.Images.Media.insertImage(getContentResolver(), qr.getAbsolutePath(),
                        "MixFleet_QR_login", "MixFleet 登录二维码");
                if (url == null || url.isEmpty()) throw new IllegalStateException("insertImage returned null");
                uri = Uri.parse(url);
            }
            savedGalleryQrUri = uri;
            Log.i(TAG, "login_qr_saved uri=" + uri + " bytes=" + bytes.length
                    + " name=MixFleet_QR_login.png path=Pictures/MixFleet");
            updateLoginHint(getString(R.string.login_qr_saved_hint));
            Toast.makeText(getApplicationContext(), R.string.login_qr_saved_toast, Toast.LENGTH_LONG).show();
        } catch (Throwable t) {
            deleteSavedGalleryQr("save_failed_rollback");
            Log.w(TAG, "login_qr_save_failed reason=" + t);
            updateLoginHint(getString(R.string.login_qr_save_failed));
            Toast.makeText(getApplicationContext(), R.string.login_qr_save_failed, Toast.LENGTH_SHORT).show();
        }
    }

    private void deleteSavedGalleryQr(String reason) {
        if (savedGalleryQrUri == null) return;
        Uri uri = savedGalleryQrUri;
        savedGalleryQrUri = null;
        try {
            int n = getContentResolver().delete(uri, null, null);
            Log.i(TAG, "login_qr_cleanup reason=" + reason + " deleted_tracked=" + n + " uri=" + uri);
        } catch (Throwable t) {
            Log.w(TAG, "login_qr_cleanup_failed reason=" + reason + " uri=" + uri, t);
        }
    }

    private void cleanupQrGalleryAsync(final String reason) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return;
        new Thread(new Runnable() {
            @Override public void run() {
                cleanupQrGallerySync(reason);
            }
        }, "mixfleet-qr-cleanup").start();
    }

    /** Remove only MixFleet login QR files (legacy auto-saved douyin_login_qrcode* + transient MixFleet_QR_login*). */
    private void cleanupQrGallerySync(String reason) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return;
        int deleted = 0;
        try {
            String sel = MediaStore.Images.Media.RELATIVE_PATH + "=? AND ("
                    + MediaStore.Images.Media.DISPLAY_NAME + " LIKE ? OR "
                    + MediaStore.Images.Media.DISPLAY_NAME + " LIKE ?)";
            String[] args = new String[]{"Pictures/MixFleet/", "douyin_login_qrcode%", "MixFleet_QR_login%"};
            try (android.database.Cursor c = getContentResolver().query(
                    MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                    new String[]{MediaStore.Images.Media._ID}, sel, args, null)) {
                if (c != null) {
                    while (c.moveToNext()) {
                        long id = c.getLong(0);
                        Uri u = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, id);
                        try {
                            if (getContentResolver().delete(u, null, null) > 0) deleted++;
                        } catch (Throwable ignored) {
                        }
                    }
                }
            }
            Log.i(TAG, "login_qr_gallery_cleanup reason=" + reason + " deleted=" + deleted);
        } catch (Throwable t) {
            Log.w(TAG, "login_qr_gallery_cleanup_failed reason=" + reason, t);
        }
    }

    // ------------------------------------------------------------------ actions

    private void runAction(String action, PublishCompositionRoot root, PublishAdapter adapter, String route) throws Exception {
        String alias = resolveAlias();
        switch (action) {
            case "login": {
                long timeout = getIntent().getLongExtra("timeout_ms", DouyinWebPublishAdapter.LOGIN_TIMEOUT_MS);
                JSONObject ctx = new JSONObject();
                ctx.put("alias", alias);
                ctx.put("timeout_ms", timeout);
                long t0 = SystemClock.elapsedRealtime();
                JSONObject result = adapter.login(ctx);
                JSONObject record = null;
                String acctStatus = result.optString("account_status", "");
                if (!acctStatus.isEmpty()) {
                    record = recordAccount(alias, acctStatus, result.optString("message", ""));
                }
                if ("success".equals(result.optString("status", ""))) {
                    saveAlias(alias);
                }
                JSONObject out = new JSONObject();
                out.put("action", "login");
                out.put("alias", alias);
                out.put("adapter", adapter.id());
                out.put("result", result);
                out.put("core_account_record", record);
                out.put("wall_ms", SystemClock.elapsedRealtime() - t0);
                out.put("at", nowIso());
                writeJson(new File(artifactsDir, "login_result.json"), out);
                JSONObject metric = metricFrom("login", alias, adapter.id(), result, record, out);
                appendMetric(metric);
                Log.i(TAG, "login_result " + out);
                break;
            }
            case "check": {
                long timeout = getIntent().getLongExtra("timeout_ms", DouyinWebPublishAdapter.CHECK_TIMEOUT_MS);
                JSONObject ctx = new JSONObject();
                ctx.put("timeout_ms", timeout);
                long t0 = SystemClock.elapsedRealtime();
                JSONObject result = adapter.check(ctx);
                String st = result.optString("status", "error");
                String acctStatus = "valid".equals(st) ? "valid" : ("expired".equals(st) ? "expired" : "error");
                JSONObject record = recordAccount(alias, acctStatus, result.optString("message", ""));
                JSONObject out = new JSONObject();
                out.put("action", "check");
                out.put("alias", alias);
                out.put("adapter", adapter.id());
                out.put("result", result);
                out.put("core_account_record", record);
                out.put("wall_ms", SystemClock.elapsedRealtime() - t0);
                out.put("at", nowIso());
                writeJson(new File(artifactsDir, "check_result.json"), out);
                appendMetric(metricFrom("check", alias, adapter.id(), result, record, out));
                Log.i(TAG, "check_result " + out);
                break;
            }
            case "host_publish": {
                runHostPublish(alias, adapter, false);
                break;
            }
            case "retry": {
                runHostPublish(alias, adapter, true);
                break;
            }
            case "settings": {
                String patch = getIntent().getStringExtra("patch");
                String patchB64 = getIntent().getStringExtra("patch_b64");
                if (patchB64 != null && !patchB64.isEmpty()) {
                    patch = new String(android.util.Base64.decode(patchB64, android.util.Base64.NO_WRAP), "UTF-8");
                }
                if (patch == null) patch = "{}";
                String env = CoreBridge.publishUpdateSettings(dataDir.getAbsolutePath(), patch);
                JSONObject out = new JSONObject();
                out.put("action", "settings");
                out.put("patch", new JSONObject(patch));
                out.put("core_envelope", new JSONObject(env));
                out.put("at", nowIso());
                writeJson(new File(artifactsDir, "settings_result.json"), out);
                Log.i(TAG, "settings_result " + out);
                break;
            }
            case "selftest": {
                runSelftest(alias, root, adapter, route);
                break;
            }
            default:
                Log.w(TAG, "unknown_action=" + action);
        }
    }

    private void runHostPublish(String alias, PublishAdapter adapter, boolean retry) throws Exception {
        long t0 = SystemClock.elapsedRealtime();
        String env;
        String actionName;
        JSONObject payload = new JSONObject();
        // Test-only fail-fast seams (single-run file consumed by the WebView adapter).
        File seamsFile = new File(artifactsDir, "test_seams.json");
        if (seamsFile.exists()) seamsFile.delete();
        try {
        if (retry) {
            actionName = "retry";
            String taskId = getIntent().getStringExtra("task_id");
            if (taskId == null || taskId.isEmpty()) {
                JSONObject auto = readJson(new File(artifactsDir, "last_task_id.txt.json"));
                taskId = auto != null ? auto.optString("task_id", "") : "";
            }
            env = CoreBridge.publishRetryTask(dataDir.getAbsolutePath(), taskId,
                    new PublishEngineBridgeImpl(adapter));
            payload.put("task_id", taskId);
        } else {
            actionName = "host_publish";
            payload.put("platform", DouyinWebAcl.PLATFORM);
            payload.put("alias", alias);
            payload.put("video_task_id", optStringExtra("video_task_id", "mix_0001"));
            payload.put("video_index", getIntent().getIntExtra("video_index", 1));
            payload.put("video_path", optStringExtra("video_path",
                    new File(getExternalFilesDir(null), "out/mix_0001/slice_001.mp4").getAbsolutePath()));
            payload.put("title", optStringExtra("title", "MixFleet 安卓端发布测试"));
            payload.put("desc", optStringExtra("desc", "通过 Android WebView 适配器发布"));
            payload.put("tags", optStringExtra("tags", "安卓,测试"));
            long seamTimeout = getIntent().getLongExtra("timeout_ms", 0);
            String seamUploadUrl = getIntent().getStringExtra("upload_url");
            if (seamTimeout > 0 || (seamUploadUrl != null && !seamUploadUrl.isEmpty())) {
                JSONObject seams = new JSONObject();
                if (seamTimeout > 0) seams.put("timeout_ms", seamTimeout);
                if (seamUploadUrl != null && !seamUploadUrl.isEmpty()) seams.put("upload_url", seamUploadUrl);
                writeJson(seamsFile, seams);
                Log.i(TAG, "test_seams_written " + seams);
            }
            env = CoreBridge.publishRunTask(dataDir.getAbsolutePath(), payload.toString(),
                    new PublishEngineBridgeImpl(adapter));
        }
        } finally {
            if (seamsFile.exists()) seamsFile.delete();
        }
        long wall = SystemClock.elapsedRealtime() - t0;
        JSONObject envelope = new JSONObject(env);
        JSONObject out = new JSONObject();
        out.put("action", actionName);
        out.put("alias", alias);
        out.put("adapter", adapter.id());
        out.put("payload", payload);
        out.put("core_envelope", envelope);
        out.put("adapter_detail", adapter.lastDetail());
        out.put("wall_ms", wall);
        out.put("at", nowIso());
        writeJson(new File(artifactsDir, retry ? "retry_result.json" : "host_publish_result.json"), out);
        // remember the latest task id for `retry`
        try {
            JSONObject ok = envelope.optJSONObject("result");
            String taskId = ok != null ? ok.optString("task_id", "") : "";
            if (!taskId.isEmpty()) {
                JSONObject tid = new JSONObject();
                tid.put("task_id", taskId);
                writeJson(new File(artifactsDir, "last_task_id.txt.json"), tid);
            }
            JSONObject metric = new JSONObject();
            metric.put("action", actionName);
            metric.put("at", nowIso());
            metric.put("alias", alias);
            metric.put("adapter", adapter.id());
            metric.put("ok", envelope.optBoolean("ok", false));
            metric.put("wall_ms", wall);
            metric.put("payload", payload);
            metric.put("adapter_detail", adapter.lastDetail());
            if (envelope.optBoolean("ok", false) && ok != null) {
                metric.put("task_id", ok.optString("task_id", ""));
                JSONObject receipt = ok.optJSONObject("receipt");
                metric.put("receipt", receipt);
                metric.put("timings", ok.optJSONObject("timings"));
                metric.put("account_after", ok.optJSONObject("account"));
                if (receipt != null) {
                    metric.put("receipt_status", receipt.optString("status", ""));
                    metric.put("receipt_message", receipt.optString("message", ""));
                    metric.put("receipt_hint", receipt.optString("hint", ""));
                    metric.put("outcome_unknown", receipt.optBoolean("outcome_unknown", false));
                }
            } else {
                metric.put("error", envelope.optJSONObject("error"));
            }
            appendMetric(metric);
            Log.i(TAG, actionName + "_summary ok=" + metric.opt("ok")
                    + " receipt_status=" + metric.opt("receipt_status")
                    + " outcome_unknown=" + metric.opt("outcome_unknown")
                    + " wall_ms=" + wall);
        } catch (Exception e) {
            Log.w(TAG, "metric_write_failed", e);
        }
        Log.i(TAG, actionName + "_result " + out);
    }

    private void runSelftest(String alias, PublishCompositionRoot root, PublishAdapter active, String route) throws Exception {
        JSONObject out = new JSONObject();
        out.put("action", "selftest");
        out.put("at", nowIso());
        PublishCompositionRoot defaults = PublishCompositionRoot.defaults();
        PublishCompositionRoot openApi = PublishCompositionRoot.withOpenApiOverride(DouyinWebAcl.PLATFORM);
        PublishAdapter a1 = defaults.create(DouyinWebAcl.PLATFORM, null, artifactsDir);
        PublishAdapter a2 = openApi.create(DouyinWebAcl.PLATFORM, null, artifactsDir);
        out.put("defaults_describe", defaults.describe(artifactsDir));
        out.put("openapi_describe", openApi.describe(artifactsDir));
        JSONObject checks = new JSONObject();
        checks.put("default_adapter_is_webview", DouyinWebPublishAdapter.ADAPTER_ID.equals(a1.id()));
        checks.put("override_adapter_is_openapi", DouyinOpenApiPublishAdapter.ADAPTER_ID.equals(a2.id()));
        out.put("active_adapter", active.id());

        // Core-level swap proof: same publishRunTask, only the composition root differs.
        JSONObject coreSwap = new JSONObject();
        try {
            JSONObject payload = new JSONObject();
            payload.put("platform", DouyinWebAcl.PLATFORM);
            payload.put("alias", alias);
            payload.put("video_task_id", optStringExtra("video_task_id", "mix_0001"));
            payload.put("video_index", 1);
            payload.put("video_path", optStringExtra("video_path",
                    new File(getExternalFilesDir(null), "out/mix_0001/slice_001.mp4").getAbsolutePath()));
            payload.put("title", "OpenAPI 占位适配器自检");
            payload.put("desc", "验证同一核心状态机可换用开放接口适配器");
            payload.put("tags", "自检");
            String env = CoreBridge.publishRunTask(dataDir.getAbsolutePath(), payload.toString(),
                    new PublishEngineBridgeImpl(a2));
            JSONObject envelope = new JSONObject(env);
            coreSwap.put("core_envelope", envelope);
            coreSwap.put("adapter_detail", a2.lastDetail());
            JSONObject ok = envelope.optJSONObject("result");
            JSONObject receipt = ok != null ? ok.optJSONObject("receipt") : null;
            boolean swapOk = envelope.optBoolean("ok", false) && receipt != null
                    && "failed".equals(receipt.optString("status", ""))
                    && receipt.optString("message", "").contains(DouyinOpenApiPublishAdapter.CODE_NOT_CONFIGURED);
            checks.put("core_receipt_maps_openapi_not_configured", swapOk);
            logSelftestReceipt(receipt);
        } catch (Exception e) {
            coreSwap.put("error", String.valueOf(e));
            checks.put("core_receipt_maps_openapi_not_configured", false);
        }
        out.put("core_swap", coreSwap);
        out.put("checks", checks);
        boolean allOk = true;
        java.util.Iterator<String> it = checks.keys();
        while (it.hasNext()) {
            String k = it.next();
            if (!checks.optBoolean(k, false)) allOk = false;
        }
        out.put("passed", allOk);
        writeJson(new File(artifactsDir, "selftest_result.json"), out);
        Log.i(TAG, "selftest_result passed=" + allOk + " " + out);
    }

    private void logSelftestReceipt(JSONObject receipt) {
        if (receipt == null) return;
        Log.i(TAG, "selftest_receipt status=" + receipt.optString("status")
                + " hint=" + receipt.optString("hint")
                + " outcome_unknown=" + receipt.optBoolean("outcome_unknown", false));
    }

    // ------------------------------------------------------------------ core / files helpers

    private JSONObject recordAccount(String alias, String status, String message) {
        try {
            String env = CoreBridge.publishRecordAccount(dataDir.getAbsolutePath(), DouyinWebAcl.PLATFORM,
                    alias, status, message == null ? "" : message);
            JSONObject o = new JSONObject(env);
            Log.i(TAG, "account_record status=" + status + " ok=" + o.optBoolean("ok", false));
            return o;
        } catch (Exception e) {
            Log.w(TAG, "account_record_failed", e);
            return null;
        }
    }

    private JSONObject metricFrom(String action, String alias, String adapterId, JSONObject result,
                                  JSONObject record, JSONObject out) throws Exception {
        JSONObject m = new JSONObject();
        m.put("action", action);
        m.put("at", out.optString("at", nowIso()));
        m.put("alias", alias);
        m.put("adapter", adapterId);
        m.put("status", result.optString("status", ""));
        m.put("message", result.optString("message", ""));
        m.put("timings", result.optJSONObject("timings"));
        m.put("wall_ms", out.optLong("wall_ms", 0));
        if (record != null) m.put("account_ok", record.optBoolean("ok", false));
        if ("login".equals(action)) m.put("qr_refresh_count", result.optInt("qr_refresh_count", 0));
        return m;
    }

    private String resolveAlias() {
        String alias = getIntent() != null ? getIntent().getStringExtra("alias") : null;
        if (alias != null && !alias.isEmpty()) return alias;
        try {
            File f = new File(artifactsDir, "alias.txt");
            if (f.exists()) {
                String saved = new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8).trim();
                if (!saved.isEmpty()) return saved;
            }
        } catch (Exception ignored) {
        }
        return DEFAULT_ALIAS;
    }

    private void saveAlias(String alias) {
        try {
            File f = new File(artifactsDir, "alias.txt");
            try (FileOutputStream fos = new FileOutputStream(f)) {
                fos.write(alias.getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception ignored) {
        }
    }

    private String optStringExtra(String key, String fallback) {
        String v = getIntent() != null ? getIntent().getStringExtra(key) : null;
        return (v == null || v.isEmpty()) ? fallback : v;
    }

    private static String nowIso() {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US);
        return sdf.format(new Date());
    }

    private synchronized void appendMetric(JSONObject metric) {
        try {
            artifactsDir.mkdirs();
            File f = new File(artifactsDir, "metrics.jsonl");
            try (FileOutputStream fos = new FileOutputStream(f, true)) {
                fos.write((metric.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            }
        } catch (Exception e) {
            Log.w(TAG, "append_metric_failed", e);
        }
    }

    private synchronized void writeJson(File target, JSONObject value) {
        try {
            target.getParentFile().mkdirs();
            File tmp = new File(target.getParentFile(), target.getName() + ".tmp");
            try (FileOutputStream fos = new FileOutputStream(tmp)) {
                fos.write(value.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (target.exists()) target.delete();
            tmp.renameTo(target);
        } catch (Exception e) {
            Log.w(TAG, "write_json_failed path=" + target, e);
        }
    }

    private JSONObject readJson(File f) {
        try {
            if (!f.exists()) return null;
            String text = new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8);
            return new JSONObject(text);
        } catch (Exception e) {
            return null;
        }
    }

    // ------------------------------------------------------------------ probe (debug)

    private void runProbe() {
        probeStartedAt = SystemClock.elapsedRealtime();
        String url = getIntent() != null ? getIntent().getStringExtra("url") : null;
        if (url == null || url.isEmpty()) url = DouyinWebAcl.HOME_URL;
        Log.i(TAG, "probe_load url=" + url);
        session.loadUrl(url);
        session.postDelayed(new Runnable() {
            @Override
            public void run() {
                probeTicks++;
                session.eval(DouyinWebAcl.PROBE_JS, value -> {
                    Log.i(TAG, "probe#" + probeTicks + " " + value);
                    if (probeTicks >= 6) {
                        try {
                            JSONObject dump = new JSONObject();
                            dump.put("url", session.currentUrl());
                            dump.put("elapsed_ms", SystemClock.elapsedRealtime() - probeStartedAt);
                            dump.put("state", new JSONObject(value == null ? "{}" : value));
                            writeJson(new File(artifactsDir, "probe.json"), dump);
                        } catch (Exception ignored) {
                        }
                    }
                });
                if (probeTicks < 9) session.postDelayed(this, 1500);
            }
        }, 2000);
    }
}