package com.mixfleet.probe.publish;

import android.app.Activity;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONTokener;

import java.io.File;

/**
 * Thin, platform-agnostic WebView host used by the publish adapters: load/eval
 * helpers, desktop UA, cookie persistence and the file-chooser bridge. No
 * Douyin knowledge lives here (that is {@link DouyinWebAcl}'s job).
 */
public final class WebSession {
    private static final String TAG = "MixFleetPublish";

    public interface EvalCallback {
        void onValue(String value);
    }

    private final Context context;
    private final WebView web;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private volatile File pendingUploadFile;
    private volatile long lastFileChooserAt = 0;
    private volatile String lastMainFrameUrl = "";
    private volatile int mainFrameHttpError = 0;
    private volatile boolean mainFrameFailed = false;

    /**
     * Works with an Activity (login/check UI) or any Context (issue #12: the
     * foreground task host runs the publish adapter off-screen inside a
     * Service without an Activity window).
     */
    public WebSession(Context context) {
        this.context = context;
        this.web = new WebView(context);
        WebView.setWebContentsDebuggingEnabled(true);
        configure(web);
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> filePathCallback,
                                             FileChooserParams params) {
                File file = pendingUploadFile;
                if (file == null || !file.exists()) {
                    Log.w(TAG, "file_chooser_no_pending_file");
                    return false;
                }
                lastFileChooserAt = SystemClock.elapsedRealtime();
                Uri uri = PublishFileProvider.uriFor(context, file);
                Log.i(TAG, "file_chooser_served path=" + file.getAbsolutePath()
                        + " size=" + file.length() + " uri=" + uri);
                filePathCallback.onReceiveValue(new Uri[]{uri});
                return true;
            }

            @Override
            public boolean onConsoleMessage(android.webkit.ConsoleMessage msg) {
                // Keep the native log volume low: only warnings/errors plus page console errors.
                if (msg.messageLevel() != android.webkit.ConsoleMessage.MessageLevel.LOG) {
                    Log.i(TAG, "webconsole[" + msg.messageLevel() + "] " + msg.message()
                            + " @" + msg.sourceId() + ":" + msg.lineNumber());
                }
                return true;
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                lastMainFrameUrl = url == null ? "" : url;
                mainFrameFailed = false;
                mainFrameHttpError = 0;
                Log.i(TAG, "page_start url=" + url);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                lastMainFrameUrl = url == null ? "" : url;
                Log.i(TAG, "page_finished url=" + url);
                view.evaluateJavascript(DouyinWebAcl.JS_DESKTOP_VIEWPORT, null);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req != null && req.isForMainFrame()) {
                    mainFrameFailed = true;
                    Log.w(TAG, "main_frame_error url=" + req.getUrl() + " code=" + err.getErrorCode()
                            + " desc=" + err.getDescription());
                }
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest req, WebResourceResponse resp) {
                if (req != null && req.isForMainFrame() && resp != null && resp.getStatusCode() >= 400) {
                    mainFrameHttpError = resp.getStatusCode();
                    Log.w(TAG, "main_frame_http_error status=" + resp.getStatusCode() + " url=" + req.getUrl());
                }
            }
        });
    }

    private void configure(WebView w) {
        WebSettings s = w.getSettings();
        String ua = DouyinWebAcl.desktopUserAgent(s.getUserAgentString());
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        // Issue #27: login page is desktop-width (1280 CSS px); pinch zoom is required
        // for a single-phone user to read and tap the built-in SMS/password login form.
        s.setSupportZoom(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUserAgentString(ua);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        cm.setAcceptThirdPartyCookies(w, true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            w.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
        }
        Log.i(TAG, "web_session_ua=" + ua);
    }

    public WebView view() {
        return web;
    }

    public Context context() {
        return context;
    }

    public Activity activity() {
        return context instanceof Activity ? (Activity) context : null;
    }

    /**
     * Detached layout pass for the off-screen foreground-service host: gives
     * the WebView a real size (viewport + tap coordinate mapping) without
     * attaching it to an Activity window. Must run on the UI thread.
     */
    public void prepareOffscreen(final int widthPx, final int heightPx) {
        Runnable layout = () -> {
            try {
                web.setVisibility(android.view.View.VISIBLE);
                web.measure(
                        android.view.View.MeasureSpec.makeMeasureSpec(widthPx, android.view.View.MeasureSpec.EXACTLY),
                        android.view.View.MeasureSpec.makeMeasureSpec(heightPx, android.view.View.MeasureSpec.EXACTLY));
                web.layout(0, 0, widthPx, heightPx);
                Log.i(TAG, "web_offscreen_layout w=" + web.getWidth() + " h=" + web.getHeight());
            } catch (Throwable t) {
                Log.w(TAG, "web_offscreen_layout_failed", t);
            }
        };
        if (Looper.myLooper() == Looper.getMainLooper()) {
            layout.run();
        } else {
            ui.post(layout);
        }
    }

    public void loadUrl(String url) {
        ui.post(() -> web.loadUrl(url));
    }

    public String currentUrl() {
        String u = web.getUrl();
        return u == null ? "" : u;
    }

    public String lastMainFrameUrl() {
        return lastMainFrameUrl;
    }

    public boolean mainFrameFailed() {
        return mainFrameFailed;
    }

    public int mainFrameHttpError() {
        return mainFrameHttpError;
    }

    public void setPendingUploadFile(File file) {
        pendingUploadFile = file;
        lastFileChooserAt = 0;
    }

    public long lastFileChooserAt() {
        return lastFileChooserAt;
    }

    public void clearPendingUploadFile() {
        pendingUploadFile = null;
    }

    public void eval(final String js, final EvalCallback cb) {
        ui.post(() -> web.evaluateJavascript(js, raw -> {
            String decoded = decodeEval(raw);
            if (cb != null) cb.onValue(decoded);
        }));
    }

    /**
     * Synthesize a real touch tap on the WebView (view-local px). Needed for page
     * controls that require transient user activation (e.g. opening the file chooser):
     * a JS-initiated {@code input.click()} has no user gesture, a dispatched
     * ACTION_DOWN/ACTION_UP pair is processed by the renderer as a genuine tap.
     */
    public void tap(final float x, final float y) {
        ui.post(() -> {
            try {
                long now = SystemClock.uptimeMillis();
                android.view.MotionEvent down = android.view.MotionEvent.obtain(now, now,
                        android.view.MotionEvent.ACTION_DOWN, x, y, 0);
                android.view.MotionEvent up = android.view.MotionEvent.obtain(now, now + 70,
                        android.view.MotionEvent.ACTION_UP, x, y, 0);
                boolean d = web.dispatchTouchEvent(down);
                boolean u = web.dispatchTouchEvent(up);
                down.recycle();
                up.recycle();
                Log.i(TAG, "tap_dispatched x=" + x + " y=" + y + " down=" + d + " up=" + u);
            } catch (Throwable t) {
                Log.w(TAG, "tap_failed", t);
            }
        });
    }

    public void postUi(Runnable r) {
        ui.post(r);
    }

    public void postDelayed(Runnable r, long delayMs) {
        ui.postDelayed(r, delayMs);
    }

    public void removeCallbacks(Runnable r) {
        ui.removeCallbacks(r);
    }

    public static long mono() {
        return SystemClock.elapsedRealtime();
    }

    /** Decode the JSON-encoded result string that evaluateJavascript delivers. */
    public static String decodeEval(String raw) {
        if (raw == null) return null;
        String t = raw.trim();
        if (t.isEmpty() || t.equals("null") || t.equals("undefined")) return null;
        if (t.startsWith("\"")) {
            try {
                Object v = new JSONTokener(t).nextValue();
                return v == null ? null : String.valueOf(v);
            } catch (Exception e) {
                return raw;
            }
        }
        return raw;
    }

    /** Flush WebView cookies to disk so the login session survives app restarts. */
    public void flushCookies() {
        try {
            CookieManager.getInstance().flush();
        } catch (Throwable t) {
            Log.w(TAG, "cookie_flush_failed", t);
        }
    }

    /** Diagnostics only: cookie names/flags, never raw cookie values. */
    public org.json.JSONObject cookieDiagnostics() {
        org.json.JSONObject diag = new org.json.JSONObject();
        try {
            String cookie = CookieManager.getInstance().getCookie(DouyinWebAcl.COOKIE_URL);
            int count = 0;
            boolean hasSession = false;
            boolean hasSessionSso = false;
            if (cookie != null && !cookie.isEmpty()) {
                for (String part : cookie.split(";")) {
                    String name = part.trim();
                    int eq = name.indexOf('=');
                    if (eq > 0) {
                        name = name.substring(0, eq);
                        count++;
                        if ("sessionid".equals(name)) hasSession = true;
                        if ("sessionid_ss".equals(name)) hasSessionSso = true;
                    }
                }
            }
            diag.put("cookie_count", count);
            diag.put("has_sessionid", hasSession);
            diag.put("has_sessionid_ss", hasSessionSso);
        } catch (Throwable t) {
            try {
                diag.put("error", String.valueOf(t));
            } catch (Exception ignored) {
            }
        }
        return diag;
    }
}