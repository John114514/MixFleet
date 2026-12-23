package com.mixfleet.probe.host;

import android.Manifest;
import android.app.NotificationManager;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * Host-side diagnostics for the foreground task service (issue #12): an
 * append-only JSONL event log plus a single latest-status JSON under
 * {@code <external files>/task-host/}. These are written for adb/device
 * verification of the foreground notification, wake locks, cancel and
 * notification-permission paths; they are not part of the shared core contract.
 */
public final class HostLog {
    public static final String TAG = "MixFleetTaskHost";

    private HostLog() {
    }

    public static File dir(Context c) {
        File ext = c.getExternalFilesDir(null);
        File d = new File(ext, "task-host");
        if (!d.exists()) d.mkdirs();
        return d;
    }

    public static String nowIso() {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ", Locale.US);
        return sdf.format(new Date());
    }

    /** "granted" | "denied" for the notification permission / app notification toggle. */
    public static String notificationPermission(Context c) {
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                return c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
                        ? "granted" : "denied";
            }
            NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
            return (nm != null && nm.areNotificationsEnabled()) ? "granted" : "denied";
        } catch (Throwable t) {
            return "unknown";
        }
    }

    public static synchronized void event(Context c, String type, JSONObject data) {
        try {
            JSONObject o = new JSONObject();
            o.put("at", nowIso());
            o.put("type", type);
            o.put("pid", android.os.Process.myPid());
            o.put("notif_permission", notificationPermission(c));
            if (data != null) o.put("data", data);
            File f = new File(dir(c), "host-log.jsonl");
            try (FileOutputStream fos = new FileOutputStream(f, true)) {
                fos.write((o.toString() + "\n").getBytes(StandardCharsets.UTF_8));
            }
            Log.i(TAG, "event " + o);
        } catch (Throwable t) {
            Log.w(TAG, "event_write_failed", t);
        }
    }

    public static synchronized void status(Context c, JSONObject patch) {
        try {
            File f = new File(dir(c), "status.json");
            JSONObject cur = new JSONObject();
            if (f.isFile()) {
                try {
                    cur = new JSONObject(new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8));
                } catch (Exception ignored) {
                }
            }
            if (patch != null) {
                java.util.Iterator<String> it = patch.keys();
                while (it.hasNext()) {
                    String k = it.next();
                    cur.put(k, patch.opt(k));
                }
            }
            cur.put("updated_at", nowIso());
            cur.put("notif_permission", notificationPermission(c));
            writeAtomic(f, cur);
        } catch (Throwable t) {
            Log.w(TAG, "status_write_failed", t);
        }
    }

    public static void writeAtomic(File target, JSONObject value) {
        try {
            if (target.getParentFile() != null) target.getParentFile().mkdirs();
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

    public static JSONObject json(String k1, Object v1) {
        JSONObject o = new JSONObject();
        try {
            o.put(k1, v1);
        } catch (Exception ignored) {
        }
        return o;
    }

    public static JSONObject json(String k1, Object v1, String k2, Object v2) {
        JSONObject o = json(k1, v1);
        try {
            o.put(k2, v2);
        } catch (Exception ignored) {
        }
        return o;
    }

    public static JSONObject json(String k1, Object v1, String k2, Object v2, String k3, Object v3) {
        JSONObject o = json(k1, v1, k2, v2);
        try {
            o.put(k3, v3);
        } catch (Exception ignored) {
        }
        return o;
    }

    public static JSONObject json(String k1, Object v1, String k2, Object v2, String k3, Object v3, String k4, Object v4) {
        JSONObject o = json(k1, v1, k2, v2, k3, v3);
        try {
            o.put(k4, v4);
        } catch (Exception ignored) {
        }
        return o;
    }
}