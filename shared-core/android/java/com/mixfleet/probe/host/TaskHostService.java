package com.mixfleet.probe.host;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import com.mixfleet.probe.CoreBridge;
import com.mixfleet.probe.MainActivity;
import com.mixfleet.probe.publish.PublishAdapter;
import com.mixfleet.probe.publish.PublishCompositionRoot;
import com.mixfleet.probe.publish.PublishEngineBridgeImpl;
import com.mixfleet.probe.publish.WebSession;
import com.mixfleet.probe.schedule.DebugClock;
import com.mixfleet.probe.schedule.ScheduleNotifier;
import com.mixfleet.probe.schedule.ScheduleScheduler;
import com.mixfleet.probe.schedule.ScheduleStore;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Foreground task host (issue #12): hosts long-running render and publish
 * tasks with a persistent progress notification, a partial wake lock (plus a
 * Wi-Fi lock while publishing), a cooperative cancel action and recovery from
 * the shared task log after the process is killed.
 *
 * Actions (all arrive through {@code startForegroundService}):
 *   RUN_MIX     — create (optional task_id) + run a schema-v1 mix task
 *   RUN_PUBLISH — create + run a publish task through the on-device adapter
 *   RESUME      — recover persisted state, resume only in-flight tasks
 *   CANCEL      — cancel the active render (notification action / UI button)
 *
 * A null intent (system restart after a process kill, START_STICKY) is
 * treated as RESUME. After the last queued action finishes the service removes
 * its notification and stops itself: no orphan process or notification.
 */
public class TaskHostService extends Service {
    public static final String TAG = HostLog.TAG;

    public static final String ACTION_RUN_MIX = "com.mixfleet.probe.host.RUN_MIX";
    public static final String ACTION_RUN_PUBLISH = "com.mixfleet.probe.host.RUN_PUBLISH";
    /** Issue #25: run an already-created (scheduled) publish task, e.g. at its due time. */
    public static final String ACTION_RUN_SCHEDULED = "com.mixfleet.probe.host.RUN_SCHEDULED";
    public static final String ACTION_RESUME = "com.mixfleet.probe.host.RESUME";
    public static final String ACTION_CANCEL = "com.mixfleet.probe.host.CANCEL";

    public static final String CHANNEL_ID = "mixfleet_task_host";
    public static final int NOTIFICATION_ID = 4121;
    /** Detached WebView layout used when the host runs off-screen (device is 1200px wide). */
    private static final int OFFSCREEN_WIDTH = 1200;
    private static final int OFFSCREEN_HEIGHT = 2580;

    private static volatile boolean sRunning = false;
    private static volatile String sActiveKind = "";
    private static volatile String sActiveId = "";

    private final Handler main = new Handler(Looper.getMainLooper());
    private final AtomicInteger pendingActions = new AtomicInteger(0);

    private ExecutorService worker;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    private File extRoot;
    private File dataDir;
    private File artifactsDir;
    private File hostDir;
    private String nativeLibDir;

    private WebSession publishSession;
    private volatile String currentKind = "";
    private volatile String currentId = "";
    private volatile boolean foregroundStarted = false;
    private String lastNotifTitle = "";
    private String lastNotifText = "";
    private int lastNotifProgress = -2;
    private boolean lastNotifCancel = false;
    private Runnable progressTicker;
    private volatile boolean ticking = false;

    // ------------------------------------------------------------ static helpers

    public static boolean isRunning() {
        return sRunning;
    }

    public static String activeKind() {
        return sActiveKind;
    }

    public static String activeId() {
        return sActiveId;
    }

    /** Sends the cancel action (same path as the notification action). */
    public static void sendCancel(Context ctx) {
        Intent i = new Intent(ctx, TaskHostService.class).setAction(ACTION_CANCEL);
        try {
            ctx.startService(i);
        } catch (Throwable t) {
            Log.w(TAG, "sendCancel_failed", t);
        }
    }

    // ------------------------------------------------------------ lifecycle

    @Override
    public void onCreate() {
        super.onCreate();
        worker = Executors.newSingleThreadExecutor();
        extRoot = getExternalFilesDir(null);
        dataDir = new File(extRoot, "data");
        artifactsDir = new File(extRoot, "publish");
        hostDir = HostLog.dir(this);
        artifactsDir.mkdirs();
        nativeLibDir = getApplicationInfo().nativeLibraryDir;
        createChannel();
        HostLog.event(this, "service_created", null);
    }

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm == null) return;
            NotificationChannel ch = new NotificationChannel(CHANNEL_ID, "后台任务", NotificationManager.IMPORTANCE_LOW);
            ch.setDescription("渲染与发布任务的常驻通知（进度、取消）");
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : null;
        if (action == null) action = ACTION_RESUME;
        if (ACTION_CANCEL.equals(action)) {
            handleCancel();
            return START_NOT_STICKY;
        }
        final String workAction = action;
        final Intent workIntent = intent != null
                ? new Intent(intent)
                : new Intent(this, TaskHostService.class).setAction(ACTION_RESUME).putExtra("caller", "sticky_restart");
        pendingActions.incrementAndGet();
        sRunning = true;
        // Must enter foreground within 5s of startForegroundService().
        startForegroundWith("准备任务", "正在启动任务宿主…", -1, false, true);
        HostLog.status(this, HostLog.json("service_running", true, "pending_actions", pendingActions.get()));
        HostLog.event(this, "service_start_command", HostLog.json(
                "action", workAction,
                "notif_permission", HostLog.notificationPermission(this),
                "caller", workIntent.getStringExtra("caller")));
        worker.execute(() -> {
            try {
                if (ACTION_RUN_MIX.equals(workAction)) {
                    handleRunMix(workIntent);
                } else if (ACTION_RUN_PUBLISH.equals(workAction) || ACTION_RUN_SCHEDULED.equals(workAction)) {
                    handleRunPublish(workIntent);
                } else {
                    handleResume(workIntent);
                }
            } catch (Throwable t) {
                Log.e(TAG, "action_failed action=" + workAction, t);
                HostLog.event(this, "action_failed", HostLog.json("action", workAction, "error", String.valueOf(t)));
            } finally {
                stopTicker();
                int left = pendingActions.decrementAndGet();
                if (left <= 0) finishAndStop();
            }
        });
        return START_STICKY;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        // Swipe-away from recents. Behaviour is defined as:
        //  * active work  -> keep hosting; the foreground notification stays and
        //    the task keeps running (if MIUI still kills the process, the next
        //    launch resumes from the shared task log instead).
        //  * idle         -> nothing left to host, stop cleanly.
        boolean active = pendingActions.get() > 0;
        HostLog.event(this, "task_removed", HostLog.json("active", active, "active_kind", sActiveKind));
        if (!active) {
            stopSelf();
        }
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        HostLog.event(this, "service_destroyed", HostLog.json("active_kind", sActiveKind));
        stopTicker();
        releaseLocks();
        try {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } catch (Throwable ignored) {
        }
        sRunning = false;
        sActiveKind = "";
        sActiveId = "";
        if (worker != null) worker.shutdownNow();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void finishAndStop() {
        stopTicker();
        releaseLocks();
        sRunning = false;
        sActiveKind = "";
        sActiveId = "";
        currentKind = "";
        currentId = "";
        foregroundStarted = false;
        try {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } catch (Throwable ignored) {
        }
        try {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) nm.cancel(NOTIFICATION_ID);
        } catch (Throwable ignored) {
        }
        HostLog.status(this, HostLog.json("service_running", false, "active_kind", "", "active_id", ""));
        HostLog.event(this, "service_stopped", null);
        stopSelf();
    }

    // ------------------------------------------------------------ notification

    private PendingIntent contentIntent() {
        Intent i = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
        return PendingIntent.getActivity(this, 0, i, flags);
    }

    private PendingIntent cancelIntent() {
        Intent i = new Intent(this, TaskHostService.class).setAction(ACTION_CANCEL);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
        return PendingIntent.getService(this, 1, i, flags);
    }

    private Notification buildNotification(String title, String text, int progress, boolean showCancel, boolean indeterminate) {
        Notification.Builder b = new Notification.Builder(this, CHANNEL_ID);
        b.setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setContentIntent(contentIntent())
                .setCategory(Notification.CATEGORY_SERVICE);
        if (Build.VERSION.SDK_INT >= 31) {
            b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        }
        if (progress >= 0) {
            b.setProgress(100, progress, false);
        } else if (indeterminate) {
            b.setProgress(0, 0, true);
        }
        if (showCancel) {
            b.addAction(new Notification.Action.Builder(
                    android.R.drawable.ic_menu_close_clear_cancel, "取消", cancelIntent()).build());
        }
        return b.build();
    }

    private void startForegroundWith(String title, String text, int progress, boolean showCancel, boolean indeterminate) {
        Notification n = buildNotification(title, text, progress, showCancel, indeterminate);
        lastNotifTitle = title;
        lastNotifText = text;
        lastNotifProgress = progress;
        lastNotifCancel = showCancel;
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(NOTIFICATION_ID, n);
            }
            foregroundStarted = true;
            HostLog.event(this, "notification_posted", HostLog.json(
                    "title", title, "text", text, "progress", progress,
                    "notif_permission", HostLog.notificationPermission(this)));
        } catch (Throwable t) {
            Log.e(TAG, "start_foreground_failed", t);
            HostLog.event(this, "start_foreground_failed", HostLog.json("error", String.valueOf(t)));
        }
    }

    /** Update the ongoing notification, throttling identical updates. */
    private void updateNotification(String title, String text, int progress, boolean showCancel, boolean indeterminate) {
        int bucketed = progress >= 0 ? Math.max(0, Math.min(100, progress)) : progress;
        if (title.equals(lastNotifTitle) && text.equals(lastNotifText)
                && bucketed == lastNotifProgress && showCancel == lastNotifCancel) {
            return;
        }
        Notification n = buildNotification(title, text, bucketed, showCancel, indeterminate);
        lastNotifTitle = title;
        lastNotifText = text;
        lastNotifProgress = bucketed;
        lastNotifCancel = showCancel;
        try {
            if (!foregroundStarted) {
                if (Build.VERSION.SDK_INT >= 29) {
                    startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
                } else {
                    startForeground(NOTIFICATION_ID, n);
                }
                foregroundStarted = true;
            } else {
                NotificationManager nm = getSystemService(NotificationManager.class);
                if (nm != null) nm.notify(NOTIFICATION_ID, n);
            }
        } catch (Throwable t) {
            Log.w(TAG, "notification_update_failed", t);
        }
    }

    private void startTicker(final String taskId) {
        stopTicker();
        ticking = true;
        progressTicker = new Runnable() {
            @Override
            public void run() {
                if (!ticking) return;
                int bps = 0;
                try {
                    bps = CoreBridge.renderProgress();
                } catch (Throwable ignored) {
                }
                int pct = Math.max(0, Math.min(100, bps / 100));
                updateNotification("MixFleet 渲染中 · " + taskId, "渲染进度 " + pct + "%（可点按取消）", pct, true, false);
                main.postDelayed(this, 400);
            }
        };
        main.postDelayed(progressTicker, 300);
    }

    private void stopTicker() {
        ticking = false;
        if (progressTicker != null) {
            main.removeCallbacks(progressTicker);
            progressTicker = null;
        }
    }

    // ------------------------------------------------------------ wake / wifi locks

    private void acquireLocks(boolean wifi) {
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (wakeLock == null && pm != null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mixfleet:task-host");
                wakeLock.setReferenceCounted(false);
            }
            if (wakeLock != null && !wakeLock.isHeld()) {
                wakeLock.acquire(6 * 60 * 60 * 1000L); // 6h safety cap; released on finish
            }
            boolean wifiHeld = false;
            if (wifi) {
                if (wifiLock == null) {
                    WifiManager wm = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
                    if (wm != null) {
                        wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "mixfleet:publish-net");
                        wifiLock.setReferenceCounted(false);
                    }
                }
                if (wifiLock != null && !wifiLock.isHeld()) {
                    wifiLock.acquire();
                    wifiHeld = true;
                }
            }
            HostLog.status(this, HostLog.json("wake_lock", wakeLock != null && wakeLock.isHeld(), "wifi_lock", wifiLock != null && wifiLock.isHeld()));
            HostLog.event(this, "locks_acquired", HostLog.json("wake_lock", wakeLock != null && wakeLock.isHeld(), "wifi_lock", wifiLock != null && wifiLock.isHeld(), "wifi_requested", wifi));
            Log.i(TAG, "locks_acquired wake=" + (wakeLock != null && wakeLock.isHeld()) + " wifi=" + wifiHeld);
        } catch (Throwable t) {
            Log.w(TAG, "lock_acquire_failed", t);
            HostLog.event(this, "lock_acquire_failed", HostLog.json("error", String.valueOf(t)));
        }
    }

    private void releaseLocks() {
        try {
            if (wakeLock != null && wakeLock.isHeld()) {
                wakeLock.release();
                HostLog.event(this, "locks_released", HostLog.json("wake_lock", true));
            }
            if (wifiLock != null && wifiLock.isHeld()) {
                wifiLock.release();
            }
            HostLog.status(this, HostLog.json("wake_lock", false, "wifi_lock", false));
        } catch (Throwable t) {
            Log.w(TAG, "lock_release_failed", t);
        }
    }

    // ------------------------------------------------------------ cancel

    private void handleCancel() {
        String kind = sActiveKind;
        boolean forwarded = false;
        String reason;
        if ("mix".equals(kind)) {
            try {
                CoreBridge.cancelRender(true);
                forwarded = true;
                reason = "mix_render_cooperative";
            } catch (Throwable t) {
                reason = "cancel_call_failed: " + t;
            }
            updateNotification("MixFleet 正在取消渲染…", "等待 FFmpeg 退出并写入取消事件…", -1, false, true);
        } else if ("publish".equals(kind)) {
            // At-most-once publish: once the WebView session is submitting we do
            // NOT tear it down (that would turn an accepted submission into an
            // unrecorded success). Cancel is recorded as rejected for publish.
            reason = "publish_in_flight_not_abortable";
        } else {
            reason = "no_active_task";
        }
        HostLog.event(this, "cancel_requested", HostLog.json(
                "active_kind", kind, "active_id", sActiveId, "forwarded", forwarded, "reason", reason));
        HostLog.status(this, HostLog.json("last_cancel", reason));
    }

    // ------------------------------------------------------------ RUN_MIX

    private void handleRunMix(Intent intent) {
        currentKind = "mix";
        sActiveKind = "mix";
        try {
            String dataDirPath = dataDir.getAbsolutePath();
            String ffmpeg = opt(intent.getStringExtra("ffmpeg"), nativeLibDir + "/libffmpeg_exec.so");
            String ffprobe = opt(intent.getStringExtra("ffprobe"), nativeLibDir + "/libffprobe_exec.so");
            HostLog.event(this, "task_host.start", HostLog.json("kind", "mix", "caller", intent.getStringExtra("caller")));
            acquireLocks(false);
            String taskId = opt(intent.getStringExtra("task_id"), "");
            long t0 = SystemClock.elapsedRealtime();
            JSONObject created = null;
            if (taskId.isEmpty()) {
                JSONObject payload = new JSONObject();
                payload.put("output_root", opt(intent.getStringExtra("output_root"), new File(extRoot, "out").getAbsolutePath()));
                // Issue #24: when the UI checklist starts the mix, the service
                // receives the explicit ordered manifest (materials + optional
                // bgm). Without it, the legacy assets_dir folder scan stays.
                String manifestText = intent.getStringExtra("manifest_json");
                boolean explicitManifest = manifestText != null && !manifestText.trim().isEmpty();
                if (explicitManifest) {
                    JSONObject manifest = new JSONObject(manifestText);
                    payload.put("materials", manifest.optJSONArray("materials") != null ? manifest.getJSONArray("materials") : new JSONArray());
                    String bgm = manifest.optString("bgm", "");
                    if (!bgm.isEmpty() && !manifest.isNull("bgm")) payload.put("bgm", bgm);
                    payload.put("count", 1);
                    payload.put("aspect", "9:16");
                    payload.put("resolution", "480p");
                    payload.put("transition", "none");
                    payload.put("name_prefix", "slice");
                    if (intent.hasExtra("name")) payload.put("name", intent.getStringExtra("name"));
                } else {
                    payload.put("assets_dir", opt(intent.getStringExtra("assets_dir"), new File(extRoot, "assets").getAbsolutePath()));
                    payload.put("count", Math.max(1, intent.getIntExtra("count", 1)));
                    payload.put("aspect", opt(intent.getStringExtra("aspect"), "9:16"));
                    payload.put("resolution", opt(intent.getStringExtra("resolution"), "480p"));
                    payload.put("transition", opt(intent.getStringExtra("transition"), "none"));
                    if (intent.hasExtra("name_prefix")) payload.put("name_prefix", intent.getStringExtra("name_prefix"));
                    if (intent.hasExtra("name")) payload.put("name", intent.getStringExtra("name"));
                }
                updateNotification("MixFleet 渲染任务", "正在创建混剪任务…", -1, false, true);
                JSONObject env = new JSONObject(CoreBridge.mixCreateTask(dataDirPath, payload.toString()));
                if (!env.optBoolean("ok", false)) {
                    recordMixResult(null, env, created, SystemClock.elapsedRealtime() - t0);
                    return;
                }
                created = env.getJSONObject("result");
                taskId = created.optString("task_id", "");
                JSONObject createdEvent = HostLog.json("task_id", taskId,
                        "source", explicitManifest ? "manifest" : "assets_dir",
                        "count", payload.optInt("count", 1));
                if (explicitManifest) {
                    JSONArray mats = payload.optJSONArray("materials");
                    createdEvent.put("segments", mats != null ? mats.length() : 0);
                    createdEvent.put("bgm", payload.optString("bgm", ""));
                } else {
                    createdEvent.put("assets_dir", payload.optString("assets_dir", ""));
                }
                HostLog.event(this, "mix_task_created", createdEvent);
            }
            currentId = taskId;
            sActiveId = taskId;
            HostLog.event(this, "mix_run_begin", HostLog.json("task_id", taskId));
            startTicker(taskId);
            JSONObject env = new JSONObject(CoreBridge.mixRunTask(dataDirPath, taskId, ffmpeg, ffprobe, ""));
            stopTicker();
            recordMixResult(taskId, env, created, SystemClock.elapsedRealtime() - t0);
        } catch (Throwable t) {
            Log.e(TAG, "handleRunMix_failed", t);
            HostLog.event(this, "mix_run_failed", HostLog.json("error", String.valueOf(t)));
            try {
                recordMixResult(currentId, new JSONObject(HostLog.json("ok", false, "error", String.valueOf(t)).toString()), null, 0);
            } catch (Throwable ignored) {
            }
        }
    }

    private void recordMixResult(String taskId, JSONObject env, JSONObject created, long wallMs) {
        try {
            JSONObject out = new JSONObject();
            out.put("kind", "mix");
            out.put("task_id", taskId == null ? "" : taskId);
            out.put("core_envelope", env);
            if (created != null) out.put("created", created);
            out.put("wall_ms", wallMs);
            out.put("at", HostLog.nowIso());
            HostLog.writeAtomic(new File(hostDir, "mix_result.json"), out);
            JSONObject run = env.optBoolean("ok", false) && env.optJSONObject("result") != null
                    ? env.getJSONObject("result").optJSONObject("run") : null;
            String status = run != null ? run.optString("status", "unknown") : "error";
            JSONObject ev = HostLog.json("kind", "mix", "task_id", taskId == null ? "" : taskId,
                    "ok", env.optBoolean("ok", false), "status", status);
            ev.put("wall_ms", wallMs);
            if (!env.optBoolean("ok", false)) ev.put("error", String.valueOf(env.opt("error")));
            HostLog.event(this, "task_host.finished", ev);
            HostLog.status(this, HostLog.json("active_kind", "", "active_id", "",
                    "last_result", "mix:" + (taskId == null ? "" : taskId) + ":" + status));
        } catch (Throwable t) {
            Log.w(TAG, "record_mix_result_failed", t);
        }
    }

    // ------------------------------------------------------------ RUN_PUBLISH

    private WebSession ensurePublishSession() throws Exception {
        if (publishSession != null) return publishSession;
        final WebSession[] holder = new WebSession[1];
        final Throwable[] err = new Throwable[1];
        final CountDownLatch latch = new CountDownLatch(1);
        main.post(() -> {
            try {
                WebSession s = new WebSession(getApplicationContext());
                s.prepareOffscreen(OFFSCREEN_WIDTH, OFFSCREEN_HEIGHT);
                holder[0] = s;
            } catch (Throwable t) {
                err[0] = t;
            } finally {
                latch.countDown();
            }
        });
        if (!latch.await(20, TimeUnit.SECONDS) || holder[0] == null) {
            throw new RuntimeException("webview_init_failed: " + (err[0] != null ? String.valueOf(err[0]) : "timeout"));
        }
        publishSession = holder[0];
        HostLog.event(this, "webview_session_ready", HostLog.json("width", publishSession.view().getWidth(), "height", publishSession.view().getHeight()));
        return publishSession;
    }

    private void handleRunPublish(Intent intent) {
        currentKind = "publish";
        sActiveKind = "publish";
        File seamsFile = new File(artifactsDir, "test_seams.json");
        boolean wroteSeams = false;
        String noticeTaskId = "";
        String noticeAlias = "";
        String noticeVideo = "";
        String noticeSchedule = "";
        try {
            String dataDirPath = dataDir.getAbsolutePath();
            String platform = opt(intent.getStringExtra("platform"), "douyin");
            String alias = opt(intent.getStringExtra("alias"), "");
            String route = intent.getStringExtra("route");
            // Issue #25: a task_id means "run this already-created scheduled task"
            // — its account / output / schedule come from the shared-core state.
            String existingTaskId = opt(intent.getStringExtra("task_id"), "");
            String videoTaskId = opt(intent.getStringExtra("video_task_id"), "");
            int videoIndex = intent.getIntExtra("video_index", 1);
            String videoPath = opt(intent.getStringExtra("video_path"), "");
            String schedule = "";
            if (!existingTaskId.isEmpty()) {
                JSONObject ov = ScheduleStore.overview(this);
                JSONObject t = ScheduleStore.findPublishTask(ov, existingTaskId);
                if (t != null) {
                    JSONArray receipts = t.optJSONArray("receipts");
                    JSONObject rc = receipts != null && receipts.length() > 0 ? receipts.optJSONObject(0) : null;
                    if (rc != null) {
                        if (alias.isEmpty()) alias = rc.optString("alias", "");
                        String p = rc.optString("platform", "");
                        if (!p.isEmpty()) platform = p;
                    }
                    videoPath = t.optString("video_path", videoPath);
                    videoTaskId = t.optString("video_task_id", "");
                    videoIndex = t.optInt("video_index", 1);
                    schedule = t.optString("schedule", "");
                }
            }
            currentId = alias.isEmpty() ? existingTaskId : alias;
            sActiveId = currentId;
            noticeTaskId = existingTaskId;
            noticeAlias = alias;
            noticeVideo = videoPath;
            noticeSchedule = schedule;
            JSONObject startEv = new JSONObject();
            startEv.put("kind", "publish");
            startEv.put("platform", platform);
            startEv.put("alias", alias);
            startEv.put("route", route);
            startEv.put("task_id", existingTaskId);
            startEv.put("scheduled", !existingTaskId.isEmpty());
            HostLog.event(this, "task_host.start", startEv);
            acquireLocks(true);

            JSONObject payload = new JSONObject();
            if (!existingTaskId.isEmpty()) payload.put("task_id", existingTaskId);
            payload.put("platform", platform);
            payload.put("alias", alias);
            payload.put("video_task_id", videoTaskId);
            payload.put("video_index", videoIndex);
            payload.put("video_path", videoPath);
            // Injectable test clock (issue #25): offset 0 == wall clock.
            payload.put("now", DebugClock.nowIso(this));
            payload.put("tz_offset_minutes", DebugClock.tzOffsetMinutes(this));
            payload.put("title", opt(intent.getStringExtra("title"), "MixFleet 安卓端发布测试"));
            payload.put("desc", opt(intent.getStringExtra("desc"), "通过 Android 前台任务宿主发布"));
            payload.put("tags", opt(intent.getStringExtra("tags"), "安卓,测试"));

            long seamTimeout = intent.getLongExtra("timeout_ms", 0);
            String seamUploadUrl = intent.getStringExtra("upload_url");
            long seamHold = intent.getLongExtra("post_submit_hold_ms", 0);
            if (seamsFile.exists()) seamsFile.delete();
            if (seamTimeout > 0 || (seamUploadUrl != null && !seamUploadUrl.isEmpty()) || seamHold > 0) {
                JSONObject seams = new JSONObject();
                if (seamTimeout > 0) seams.put("timeout_ms", seamTimeout);
                if (seamUploadUrl != null && !seamUploadUrl.isEmpty()) seams.put("upload_url", seamUploadUrl);
                if (seamHold > 0) seams.put("post_submit_hold_ms", seamHold);
                HostLog.writeAtomic(seamsFile, seams);
                wroteSeams = true;
                HostLog.event(this, "test_seams_written", seams);
            }

            boolean openApi = "openapi".equals(route);
            PublishCompositionRoot root = openApi ? PublishCompositionRoot.withOpenApiOverride(platform) : PublishCompositionRoot.defaults();
            WebSession session = openApi ? null : ensurePublishSession();
            PublishAdapter adapter = root.create(platform, session, artifactsDir);
            HostLog.event(this, "publish_adapter_ready", HostLog.json("adapter", adapter.id(), "session", openApi ? "none" : "offscreen_webview"));

            updateNotification("MixFleet 发布中 · " + (alias.isEmpty() ? "账号" : alias), "WebView 发布会话运行中…", -1, false, true);
            long t0 = SystemClock.elapsedRealtime();
            JSONObject env = new JSONObject(CoreBridge.publishRunTask(dataDirPath, payload.toString(), new PublishEngineBridgeImpl(adapter)));
            long wall = SystemClock.elapsedRealtime() - t0;

            JSONObject out = new JSONObject();
            out.put("kind", "publish");
            out.put("alias", alias);
            out.put("adapter", adapter.id());
            out.put("payload", payload);
            out.put("core_envelope", env);
            try {
                out.put("adapter_detail", adapter.lastDetail());
            } catch (Throwable ignored) {
            }
            out.put("wall_ms", wall);
            out.put("at", HostLog.nowIso());
            HostLog.writeAtomic(new File(hostDir, "publish_result.json"), out);

            JSONObject result = env.optJSONObject("result");
            JSONObject receipt = result != null ? result.optJSONObject("receipt") : null;
            String resultTaskId = result != null ? result.optString("task_id", "") : "";
            if (resultTaskId.isEmpty()) resultTaskId = existingTaskId;
            JSONObject ev = HostLog.json("kind", "publish", "ok", env.optBoolean("ok", false), "alias", alias,
                    "receipt_status", receipt != null ? receipt.optString("status", "") : "");
            ev.put("outcome_unknown", receipt != null && receipt.optBoolean("outcome_unknown", false));
            ev.put("task_id", resultTaskId);
            ev.put("wall_ms", wall);
            HostLog.event(this, "task_host.finished", ev);
            HostLog.status(this, HostLog.json("active_kind", "", "active_id", "",
                    "last_result", "publish:" + alias + ":" + (receipt != null ? receipt.optString("status", "?") : "error")));
            // Issue #25: announce the publish outcome (scheduled auto-submit and
            // immediate publish alike) through a high-priority notification.
            if (!resultTaskId.isEmpty()) {
                String status = receipt != null ? receipt.optString("status", "") : "";
                String message = receipt != null ? receipt.optString("message", "") : "";
                if (!env.optBoolean("ok", false) && message.isEmpty()) {
                    message = (env.optString("message", "") + " " + env.optString("hint", "")).trim();
                }
                String displayAlias = alias.isEmpty() ? resultTaskId : alias;
                String displayName = videoPath.isEmpty() ? "" : new File(videoPath).getName();
                if (status.isEmpty() && !env.optBoolean("ok", false)) status = "failed";
                ScheduleNotifier.notifyResult(this, resultTaskId, displayAlias, displayName, schedule, status, message);
            }
        } catch (Throwable t) {
            Log.e(TAG, "handleRunPublish_failed", t);
            HostLog.event(this, "publish_run_failed", HostLog.json("error", String.valueOf(t)));
            if (!noticeTaskId.isEmpty()) {
                try {
                    String nm = noticeVideo.isEmpty() ? "" : new File(noticeVideo).getName();
                    ScheduleNotifier.notifyResult(this, noticeTaskId, noticeAlias.isEmpty() ? noticeTaskId : noticeAlias,
                            nm, noticeSchedule, "failed", String.valueOf(t));
                } catch (Throwable ignored) {
                }
            }
            try {
                JSONObject out = new JSONObject();
                out.put("kind", "publish");
                out.put("error", String.valueOf(t));
                out.put("at", HostLog.nowIso());
                HostLog.writeAtomic(new File(hostDir, "publish_result.json"), out);
            } catch (Throwable ignored) {
            }
        } finally {
            if (wroteSeams && seamsFile.exists()) seamsFile.delete();
            // Re-arm the next scheduled publish (or clear the fired alarm).
            try {
                ScheduleScheduler.sync(this, "publish_finished");
            } catch (Throwable ignored) {
            }
        }
    }

    // ------------------------------------------------------------ RESUME

    private void handleResume(Intent intent) {
        currentKind = "resume";
        sActiveKind = "resume";
        try {
            String dataDirPath = dataDir.getAbsolutePath();
            JSONObject statusEnv = new JSONObject(CoreBridge.tasksStatus(dataDirPath));
            JSONObject overview = statusEnv.optBoolean("ok", false) ? statusEnv.optJSONObject("result") : null;
            JSONArray resumable = overview != null ? overview.optJSONArray("resumable") : null;
            int count = resumable != null ? resumable.length() : 0;
            HostLog.event(this, "resume_start", HostLog.json(
                    "resumable_count", count,
                    "caller", opt(intent.getStringExtra("caller"), "unspecified"),
                    "notif_permission", HostLog.notificationPermission(this)));
            if (overview != null) {
                HostLog.writeAtomic(new File(hostDir, "overview_before_resume.json"), overview);
            }
            if (count == 0) {
                HostLog.event(this, "resume_noop", HostLog.json("manual_confirm", overview != null && overview.optJSONArray("manual_confirm") != null ? overview.getJSONArray("manual_confirm").length() : 0));
                HostLog.status(this, HostLog.json("active_kind", "", "active_id", "", "last_result", "resume:noop"));
                return;
            }
            acquireLocks(true);
            boolean hasPublish = false;
            for (int i = 0; i < resumable.length(); i++) {
                JSONObject r = resumable.optJSONObject(i);
                if (r != null && "publish".equals(r.optString("kind"))) {
                    hasPublish = true;
                    sActiveId = r.optString("id");
                    currentId = sActiveId;
                    break;
                }
            }
            WebSession session = ensurePublishSession();
            PublishCompositionRoot root = PublishCompositionRoot.defaults();
            PublishAdapter adapter = root.create("douyin", session, artifactsDir);

            updateNotification("MixFleet 恢复中断任务", "从任务日志续跑 " + count + " 项…", -1, false, true);
            JSONObject payload = new JSONObject();
            payload.put("ffmpeg", nativeLibDir + "/libffmpeg_exec.so");
            payload.put("ffprobe", nativeLibDir + "/libffprobe_exec.so");
            payload.put("font", "");
            payload.put("only_recovered", true);
            long t0 = SystemClock.elapsedRealtime();
            JSONObject env = new JSONObject(CoreBridge.tasksResume(dataDirPath, payload.toString(), new PublishEngineBridgeImpl(adapter)));
            long wall = SystemClock.elapsedRealtime() - t0;

            JSONObject out = new JSONObject();
            out.put("resumable_before", resumable);
            out.put("has_publish", hasPublish);
            out.put("core_envelope", env);
            out.put("wall_ms", wall);
            out.put("at", HostLog.nowIso());
            HostLog.writeAtomic(new File(hostDir, "resume_result.json"), out);

            JSONObject result = env.optJSONObject("result");
            JSONObject ev = HostLog.json("ok", env.optBoolean("ok", false), "resumable_before", count, "wall_ms", wall);
            if (result != null) {
                ev.put("scope", result.optString("scope", ""));
                ev.put("mix_resumed", result.optJSONObject("resumed") != null && result.getJSONObject("resumed").optJSONArray("mix_tasks") != null
                        ? result.getJSONObject("resumed").getJSONArray("mix_tasks").length() : 0);
                ev.put("publish_resumed", result.optJSONObject("resumed") != null && result.getJSONObject("resumed").optJSONArray("publish_tasks") != null
                        ? result.getJSONObject("resumed").getJSONArray("publish_tasks").length() : 0);
                ev.put("manual_confirm", result.optJSONArray("manual_confirm") != null ? result.getJSONArray("manual_confirm").length() : 0);
            }
            HostLog.event(this, "resume_finished", ev);
            HostLog.status(this, HostLog.json("active_kind", "", "active_id", "",
                    "last_result", "resume:" + (env.optBoolean("ok", false) ? "ok" : "error")));
        } catch (Throwable t) {
            Log.e(TAG, "handleResume_failed", t);
            HostLog.event(this, "resume_failed", HostLog.json("error", String.valueOf(t)));
        }
    }

    // ------------------------------------------------------------ utils

    private static String opt(String value, String fallback) {
        return value == null || value.isEmpty() ? fallback : value;
    }
}