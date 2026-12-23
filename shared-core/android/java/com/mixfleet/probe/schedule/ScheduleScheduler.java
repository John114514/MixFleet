package com.mixfleet.probe.schedule;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.SystemClock;
import android.util.Log;

import com.mixfleet.probe.MainActivity;
import com.mixfleet.probe.host.HostLog;
import com.mixfleet.probe.host.TaskHostService;

import org.json.JSONObject;

import java.util.List;

/**
 * Scheduler for 待发布 (scheduled publish) entries (issue #25). The persistent
 * source of truth is the shared-core state (queued publish tasks with
 * `schedule`); this class only arms one AlarmManager wake-up for the earliest
 * pending entry and reacts when it fires.
 *
 * Due-time contract:
 *  * App alive (MainActivity instance alive) → auto submit through
 *    TaskHostService.ACTION_RUN_SCHEDULED, result arrives as a notification.
 *  * App not alive → only post the system notification; tapping it submits
 *    (see ScheduleNotifier / TaskHostService).
 */
public final class ScheduleScheduler {
    private static final String TAG = "MixFleetSchedule";
    private static final int REQ_ALARM = 7101;
    private static final Object LOCK = new Object();
    // Guard against double submission: tapping the due notification starts the
    // task host AND opens MainActivity, whose onResume calls sync() — sync (or a
    // second alarm tick) must not start the same task again while the first
    // submission is still running and the task is still `queued` on disk.
    private static final long SUBMIT_GUARD_MS = 15000L;
    private static volatile String sLastSubmitTaskId = "";
    private static volatile long sLastSubmitAtMs = 0L;

    private ScheduleScheduler() {}

    public static boolean canExact(Context ctx) {
        AlarmManager am = ctx.getSystemService(AlarmManager.class);
        if (am == null) return false;
        if (Build.VERSION.SDK_INT >= 31) return am.canScheduleExactAlarms();
        return true;
    }

    private static PendingIntent alarmIntent(Context ctx, boolean create) {
        Intent i = new Intent(ctx, ScheduleAlarmReceiver.class).setAction(ScheduleAlarmReceiver.ACTION_SCHEDULE_ALARM)
                .putExtra("task_id", "");
        int flags = PendingIntent.FLAG_IMMUTABLE | (create ? (PendingIntent.FLAG_UPDATE_CURRENT) : PendingIntent.FLAG_NO_CREATE);
        return PendingIntent.getBroadcast(ctx, REQ_ALARM, i, flags);
    }

    private static void cancelAlarm(Context ctx) {
        try {
            AlarmManager am = ctx.getSystemService(AlarmManager.class);
            PendingIntent pi = alarmIntent(ctx, false);
            if (am != null && pi != null) am.cancel(pi);
            if (pi != null) pi.cancel();
        } catch (Throwable t) {
            Log.w(TAG, "cancel_alarm_failed", t);
        }
    }

    /** Re-read pending tasks and arm the alarm for the earliest future entry; submits overdue entries when app is alive. */
    public static void sync(Context ctx, String reason) {
        synchronized (LOCK) {
            JSONObject overview = ScheduleStore.overview(ctx);
            List<JSONObject> pending = ScheduleStore.pendingScheduled(overview);
            long now = DebugClock.nowMs(ctx);
            if (MainActivity.isAlive()) {
                for (JSONObject t : pending) {
                    long due = t.optLong("epoch_ms", -1);
                    if (due < 0 || due > now) continue;
                    submitOrNotify(ctx, t, "app_alive_" + reason);
                }
                overview = ScheduleStore.overview(ctx);
                pending = ScheduleStore.pendingScheduled(overview);
                now = DebugClock.nowMs(ctx);
            }
            armNext(ctx, pending, now, reason);
        }
    }

    private static void armNext(Context ctx, List<JSONObject> pending, long now, String reason) {
        cancelAlarm(ctx);
        JSONObject next = null;
        for (JSONObject t : pending) {
            long due = t.optLong("epoch_ms", -1);
            if (due > now && (next == null || due < next.optLong("epoch_ms"))) next = t;
        }
        JSONObject ev = new JSONObject();
        try {
            boolean exact = canExact(ctx);
            ev.put("reason", reason);
            ev.put("pending", pending.size());
            ev.put("can_exact", exact);
            ev.put("notif_permission", HostLog.notificationPermission(ctx));
            ev.put("test_now_local", DebugClock.nowLocal(ctx));
            ev.put("test_now_ms", now);
            if (next == null) {
                ev.put("task_id", "");
                ev.put("mode", "none");
                HostLog.event(ctx, "schedule_armed", ev);
                return;
            }
            long delayMs = Math.max(0L, next.optLong("epoch_ms") - now);
            long realTriggerMs = System.currentTimeMillis() + delayMs;
            AlarmManager am = ctx.getSystemService(AlarmManager.class);
            PendingIntent pi = alarmIntent(ctx, true);
            String mode;
            if (am == null) {
                mode = "no_alarm_manager";
            } else if (exact) {
                try {
                    am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, realTriggerMs, pi);
                    mode = "exact";
                } catch (SecurityException se) {
                    am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, realTriggerMs, pi);
                    mode = "inexact_fallback";
                }
            } else {
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, realTriggerMs, pi);
                mode = "inexact";
            }
            ev.put("task_id", next.optString("task_id"));
            ev.put("schedule", next.optString("schedule"));
            ev.put("due_epoch_ms", next.optLong("epoch_ms"));
            ev.put("delay_ms", delayMs);
            ev.put("real_trigger_ms", realTriggerMs);
            ev.put("mode", mode);
            HostLog.event(ctx, "schedule_armed", ev);
            Log.i(TAG, "arm_next task=" + next.optString("task_id") + " mode=" + mode + " delay_ms=" + delayMs);
        } catch (Throwable t) {
            Log.w(TAG, "arm_next_failed", t);
            try {
                ev.put("mode", "error");
                ev.put("error", String.valueOf(t));
                HostLog.event(ctx, "schedule_armed", ev);
            } catch (Throwable ignored) {
            }
        }
    }

    /** Alarm / adb tick entry: submit due tasks when app is alive, otherwise notify; then arm the next future entry. */
    public static void handleAlarm(Context ctx, String source) {
        synchronized (LOCK) {
            JSONObject overview = ScheduleStore.overview(ctx);
            List<JSONObject> pending = ScheduleStore.pendingScheduled(overview);
            long now = DebugClock.nowMs(ctx);
            int dueCount = 0;
            for (JSONObject t : pending) {
                long due = t.optLong("epoch_ms", -1);
                if (due < 0 || due > now) continue;
                dueCount++;
                submitOrNotify(ctx, t, source);
            }
            JSONObject ev = new JSONObject();
            try {
                ev.put("source", source);
                ev.put("due_count", dueCount);
                ev.put("pending", pending.size());
                ev.put("app_alive", MainActivity.isAlive());
                ev.put("test_now_local", DebugClock.nowLocal(ctx));
                HostLog.event(ctx, "schedule_alarm_fired", ev);
            } catch (Throwable ignored) {
            }
            overview = ScheduleStore.overview(ctx);
            pending = ScheduleStore.pendingScheduled(overview);
            armNext(ctx, pending, DebugClock.nowMs(ctx), "after_" + source);
        }
    }

    private static void submitOrNotify(Context ctx, JSONObject row, String source) {
        String taskId = row.optString("task_id");
        String alias = row.optString("alias");
        String videoName = row.optString("video_name");
        String schedule = row.optString("schedule");
        JSONObject ev = new JSONObject();
        try {
            if (!taskId.isEmpty()
                    && taskId.equals(sLastSubmitTaskId)
                    && SystemClock.elapsedRealtime() - sLastSubmitAtMs < SUBMIT_GUARD_MS) {
                ev.put("action", "skip_already_submitting");
                HostLog.event(ctx, "schedule_due", ev);
                return;
            }
            ev.put("task_id", taskId);
            ev.put("alias", alias);
            ev.put("schedule", schedule);
            ev.put("source", source);
            ev.put("app_alive", MainActivity.isAlive());
            if (MainActivity.isAlive()) {
                boolean started = startScheduledSubmission(ctx, taskId, "auto_" + source);
                ev.put("action", started ? "auto_submit" : "auto_submit_blocked_notify");
                HostLog.event(ctx, "schedule_due", ev);
                if (!started) {
                    ScheduleNotifier.notifyDue(ctx, taskId, alias, videoName, schedule);
                }
            } else {
                ev.put("action", "notify_only");
                HostLog.event(ctx, "schedule_due", ev);
                ScheduleNotifier.notifyDue(ctx, taskId, alias, videoName, schedule);
            }
        } catch (Throwable t) {
            Log.w(TAG, "submit_or_notify_failed", t);
        }
    }

    /** Start TaskHostService for an existing scheduled task; returns false when background FGS start is blocked. */
    public static boolean startScheduledSubmission(Context ctx, String taskId, String caller) {
        try {
            sLastSubmitTaskId = taskId == null ? "" : taskId;
            sLastSubmitAtMs = SystemClock.elapsedRealtime();
            Intent i = new Intent(ctx, TaskHostService.class)
                    .setAction(TaskHostService.ACTION_RUN_SCHEDULED)
                    .putExtra("task_id", taskId)
                    .putExtra("caller", caller);
            if (Build.VERSION.SDK_INT >= 26) {
                ctx.startForegroundService(i);
            } else {
                ctx.startService(i);
            }
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "start_scheduled_submission_failed", t);
            HostLog.event(ctx, "schedule_auto_start_failed", HostLog.json("task_id", taskId, "error", String.valueOf(t)));
            return false;
        }
    }
}