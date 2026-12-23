package com.mixfleet.probe.schedule;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Log;

import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;

/**
 * Debug-only test clock (issue #25): a persisted offset added on top of the wall
 * clock so scheduled publish due-time behaviour can be verified deterministically
 * on a real device (`am start ... --es clock_now_local "2026-12-23 10:00:00"`).
 *
 * With offset 0 (the default) {@link #nowMs(Context)} is plain wall-clock time.
 */
public final class DebugClock {
    private static final String TAG = "MixFleetSchedule";
    private static final String PREFS = "debug_clock";
    private static final String KEY_OFFSET_MS = "offset_ms";
    private static volatile Long sOffsetMs = null;

    private DebugClock() {}

    private static SharedPreferences prefs(Context ctx) {
        return ctx.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    public static long offsetMs(Context ctx) {
        Long cached = sOffsetMs;
        if (cached != null) return cached;
        long v = prefs(ctx).getLong(KEY_OFFSET_MS, 0L);
        sOffsetMs = v;
        return v;
    }

    public static long nowMs(Context ctx) {
        return System.currentTimeMillis() + offsetMs(ctx);
    }

    public static void setOffsetMs(Context ctx, long offset) {
        sOffsetMs = offset;
        prefs(ctx).edit().putLong(KEY_OFFSET_MS, offset).apply();
        Log.i(TAG, "debug_clock_set offset_ms=" + offset + " now_local=" + nowLocal(ctx));
    }

    public static void reset(Context ctx) {
        setOffsetMs(ctx, 0L);
    }

    /** Set the test clock to a local wall-clock time ("yyyy-MM-dd HH:mm[:ss]"); returns epoch ms or -1. */
    public static long setLocalNow(Context ctx, String local) {
        long target = parseLocalMs(local);
        if (target < 0) return -1;
        setOffsetMs(ctx, target - System.currentTimeMillis());
        return target;
    }

    public static String nowLocal(Context ctx) {
        return format(ctx, nowMs(ctx), "yyyy-MM-dd HH:mm:ss");
    }

    public static String nowScheduleMinute(Context ctx) {
        return format(ctx, nowMs(ctx), "yyyy-MM-dd HH:mm");
    }

    /** Local ISO-8601 timestamp with offset, e.g. {@code 2026-12-23T10:00:00+08:00}. */
    public static String nowIso(Context ctx) {
        return format(ctx, nowMs(ctx), "yyyy-MM-dd'T'HH:mm:ssXXX");
    }

    public static int tzOffsetMinutes(Context ctx) {
        TimeZone tz = TimeZone.getDefault();
        return tz.getOffset(nowMs(ctx)) / 60000;
    }

    public static String format(Context ctx, long epochMs, String pattern) {
        SimpleDateFormat f = new SimpleDateFormat(pattern, Locale.US);
        f.setTimeZone(TimeZone.getDefault());
        return f.format(new Date(epochMs));
    }

    /** Parse local "yyyy-MM-dd HH:mm" (optionally ":ss", T tolerated) into epoch ms; -1 when invalid. */
    public static long parseLocalMs(String value) {
        if (value == null) return -1;
        String text = value.trim().replace('T', ' ');
        if (text.endsWith("Z")) text = text.substring(0, text.length() - 1).trim();
        String[] patterns = {"yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm"};
        for (String pattern : patterns) {
            try {
                SimpleDateFormat f = new SimpleDateFormat(pattern, Locale.US);
                f.setLenient(false);
                f.setTimeZone(TimeZone.getDefault());
                Date d = f.parse(text);
                if (d != null) return d.getTime();
            } catch (ParseException ignored) {
            }
        }
        return -1;
    }
}