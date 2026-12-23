package com.mixfleet.probe.schedule;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import com.mixfleet.probe.host.HostLog;

/** Alarm / boot receiver for scheduled publishing (issue #25). */
public class ScheduleAlarmReceiver extends BroadcastReceiver {
    private static final String TAG = "MixFleetSchedule";
    public static final String ACTION_SCHEDULE_ALARM = "com.mixfleet.probe.schedule.ALARM";

    @Override
    public void onReceive(Context context, Intent intent) {
        final Context app = context.getApplicationContext();
        final String action = intent != null ? intent.getAction() : null;
        final boolean boot = Intent.ACTION_BOOT_COMPLETED.equals(action)
                || "android.intent.action.QUICKBOOT_POWERON".equals(action);
        final PendingResult pending = goAsync();
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    if (boot) {
                        ScheduleScheduler.sync(app, "boot");
                    } else {
                        ScheduleScheduler.handleAlarm(app, "alarm");
                    }
                } catch (Throwable t) {
                    Log.e(TAG, "alarm_receiver_failed", t);
                    HostLog.event(app, "schedule_receiver_failed", HostLog.json("error", String.valueOf(t)));
                } finally {
                    pending.finish();
                }
            }
        }, "MixFleetSchedule").start();
    }
}