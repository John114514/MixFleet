package com.mixfleet.probe.publish;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;

/**
 * Minimal foreground service that keeps the publish/login session process alive
 * while the user briefly switches to the Douyin app to scan the QR code.
 * Started only while a publish/login flow is on screen.
 */
public class PublishKeepAliveService extends Service {
    public static final String TAG = "MixFleetPublish";
    private static final String CHANNEL_ID = "mixfleet_publish_keepalive";
    private static final int NOTIFICATION_ID = 4111;

    @Override
    public void onCreate() {
        super.onCreate();
        try {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                NotificationChannel ch = new NotificationChannel(
                        CHANNEL_ID, "发布会话保持", NotificationManager.IMPORTANCE_LOW);
                ch.setDescription("保持登录/发布流程运行");
                nm.createNotificationChannel(ch);
            }
            Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? new Notification.Builder(this, CHANNEL_ID)
                    : new Notification.Builder(this);
            b.setContentTitle("MixFleet 发布流程运行中")
                    .setContentText("请保持登录/发布会话，完成后自动结束")
                    .setSmallIcon(android.R.drawable.stat_sys_upload);
            Notification n = b.build();
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_ID, n, android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(NOTIFICATION_ID, n);
            }
            Log.i(TAG, "keepalive_service_started");
        } catch (Throwable t) {
            Log.w(TAG, "keepalive_service_start_failed", t);
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        return START_NOT_STICKY;
    }

    @Override
    public void onDestroy() {
        Log.i(TAG, "keepalive_service_stopped");
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}