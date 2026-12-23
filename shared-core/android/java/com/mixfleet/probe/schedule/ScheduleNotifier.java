package com.mixfleet.probe.schedule;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import com.mixfleet.probe.MainActivity;
import com.mixfleet.probe.host.HostLog;
import com.mixfleet.probe.host.TaskHostService;

import org.json.JSONObject;

/**
 * System notifications for scheduled publishing (issue #25):
 *  * `mixfleet_schedule_due` (HIGH): fired at the due time when the app is not
 *    alive — tapping it submits the pending scheduled task (never submits by
 *    itself).
 *  * `mixfleet_publish_result` (HIGH): the submission outcome (success /
 *    failure / needs_decision) posted by the task host once the publish run
 *    settles.
 */
public final class ScheduleNotifier {
    private static final String TAG = "MixFleetSchedule";
    public static final String CHANNEL_DUE = "mixfleet_schedule_due";
    public static final String CHANNEL_RESULT = "mixfleet_publish_result";
    private static final int DUE_BASE = 5200;
    private static final int RESULT_BASE = 6200;

    private ScheduleNotifier() {}

    public static void ensureChannels(Context ctx) {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm == null) return;
        NotificationChannel due = new NotificationChannel(CHANNEL_DUE, "定时发布提醒", NotificationManager.IMPORTANCE_HIGH);
        due.setDescription("定时发布到点时提醒你点按提交");
        due.enableVibration(true);
        nm.createNotificationChannel(due);
        NotificationChannel result = new NotificationChannel(CHANNEL_RESULT, "发布结果", NotificationManager.IMPORTANCE_HIGH);
        result.setDescription("发布成功、失败等结果通知");
        nm.createNotificationChannel(result);
    }

    private static int flags() {
        return PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;
    }

    private static PendingIntent submitIntent(Context ctx, String taskId) {
        Intent i = new Intent(ctx, TaskHostService.class)
                .setAction(TaskHostService.ACTION_RUN_SCHEDULED)
                .putExtra("task_id", taskId)
                .putExtra("caller", "schedule_notification_tap");
        if (android.os.Build.VERSION.SDK_INT >= 26) {
            return PendingIntent.getForegroundService(ctx, ("submit:" + taskId).hashCode() & 0x7fffffff, i, flags());
        }
        return PendingIntent.getService(ctx, ("submit:" + taskId).hashCode() & 0x7fffffff, i, flags());
    }

    private static PendingIntent openAppIntent(Context ctx) {
        Intent i = new Intent(ctx, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        return PendingIntent.getActivity(ctx, 0, i, flags());
    }

    private static int hashId(String taskId) {
        if (taskId == null) return 0;
        return Math.abs(taskId.hashCode());
    }

    private static int dueId(String taskId) {
        return DUE_BASE + (hashId(taskId) % 700);
    }

    private static int resultId(String taskId) {
        return RESULT_BASE + (hashId(taskId) % 700);
    }

    /** Due-time reminder; tapping submits the task via TaskHostService.ACTION_RUN_SCHEDULED. */
    public static void notifyDue(Context ctx, String taskId, String alias, String videoName, String schedule) {
        ensureChannels(ctx);
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm == null) return;
        PendingIntent pi = submitIntent(ctx, taskId);
        String text = "点按立即提交：「" + (videoName == null || videoName.isEmpty() ? "成片" : videoName) + "」"
                + (schedule == null || schedule.isEmpty() ? "" : "（定时 " + schedule + "）");
        Notification.Builder b = new Notification.Builder(ctx, CHANNEL_DUE)
                .setContentTitle("定时发布到点 · " + (alias.isEmpty() ? "账号" : alias))
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setAutoCancel(true)
                .setOnlyAlertOnce(false)
                .setCategory(Notification.CATEGORY_REMINDER)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setContentIntent(pi)
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_menu_send, "立即提交", pi).build());
        try {
            nm.notify(dueId(taskId), b.build());
            JSONObject ev = new JSONObject();
            ev.put("kind", "due");
            ev.put("task_id", taskId);
            ev.put("alias", alias);
            ev.put("schedule", schedule == null ? "" : schedule);
            ev.put("title", "定时发布到点 · " + (alias.isEmpty() ? "账号" : alias));
            ev.put("text", text);
            ev.put("notif_permission", HostLog.notificationPermission(ctx));
            ev.put("notifications_enabled", nm.areNotificationsEnabled());
            HostLog.event(ctx, "schedule_notification_posted", ev);
            Log.i(TAG, "notify_due task=" + taskId + " alias=" + alias);
        } catch (Throwable t) {
            Log.w(TAG, "notify_due_failed", t);
            HostLog.event(ctx, "schedule_notification_failed", HostLog.json("kind", "due", "task_id", taskId, "error", String.valueOf(t)));
        }
    }

    /** Result of a scheduled/immediate publish run: success / failure / needs decision. */
    public static void notifyResult(Context ctx, String taskId, String alias, String videoName, String schedule,
                                    String status, String message) {
        ensureChannels(ctx);
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm == null) return;
        boolean success = "success".equals(status);
        boolean decision = "needs_decision".equals(status) || "blocked".equals(status);
        String title;
        String text;
        if (success) {
            title = "定时发布成功 · " + alias;
            text = "「" + (videoName.isEmpty() ? "成片" : videoName) + "」已提交成功"
                    + (schedule.isEmpty() ? "。" : "（定时 " + schedule + "）。");
        } else if (decision) {
            title = "定时发布需处理 · " + alias;
            text = "命中发布频率保护，请打开 App 决定立即发布或等待。" + (message.isEmpty() ? "" : " " + trim(message));
        } else {
            title = "定时发布失败 · " + alias;
            text = "「" + (videoName.isEmpty() ? "成片" : videoName) + "」未发布成功：" + (message.isEmpty() ? "未知原因" : trim(message));
        }
        Notification.Builder b = new Notification.Builder(ctx, CHANNEL_RESULT)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setSmallIcon(success ? android.R.drawable.stat_sys_upload_done : android.R.drawable.stat_notify_error)
                .setAutoCancel(true)
                .setCategory(Notification.CATEGORY_STATUS)
                .setContentIntent(openAppIntent(ctx));
        try {
            nm.notify(resultId(taskId), b.build());
            JSONObject ev = new JSONObject();
            ev.put("kind", "result");
            ev.put("task_id", taskId);
            ev.put("alias", alias);
            ev.put("status", status);
            ev.put("title", title);
            ev.put("text", text);
            ev.put("notif_permission", HostLog.notificationPermission(ctx));
            ev.put("notifications_enabled", nm.areNotificationsEnabled());
            HostLog.event(ctx, "schedule_result_notification_posted", ev);
            Log.i(TAG, "notify_result task=" + taskId + " status=" + status);
        } catch (Throwable t) {
            Log.w(TAG, "notify_result_failed", t);
            HostLog.event(ctx, "schedule_notification_failed", HostLog.json("kind", "result", "task_id", taskId, "error", String.valueOf(t)));
        }
    }

    public static void cancelDue(Context ctx, String taskId) {
        try {
            NotificationManager nm = ctx.getSystemService(NotificationManager.class);
            if (nm != null) nm.cancel(dueId(taskId));
        } catch (Throwable ignored) {
        }
    }

    private static String trim(String text) {
        String t = text == null ? "" : text.trim();
        return t.length() > 110 ? t.substring(0, 110) + "…" : t;
    }
}