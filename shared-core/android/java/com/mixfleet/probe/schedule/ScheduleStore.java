package com.mixfleet.probe.schedule;

import android.content.Context;

import com.mixfleet.probe.CoreBridge;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;

/**
 * Read-only views over the shared-core task state for the publish card (issue #25):
 * the latest successful output, the device's real accounts, and the queued
 * scheduled (= 待发布) publish tasks. Nothing here duplicates core state — it is
 * all read through {@link CoreBridge#tasksStatus(String)} (state.json overview).
 */
public final class ScheduleStore {
    private ScheduleStore() {}

    public static JSONObject overview(Context ctx) {
        try {
            File dataDir = new File(ctx.getExternalFilesDir(null), "data");
            JSONObject env = new JSONObject(CoreBridge.tasksStatus(dataDir.getAbsolutePath()));
            if (!env.optBoolean("ok", false)) return null;
            return env.optJSONObject("result");
        } catch (Throwable t) {
            return null;
        }
    }

    public static String platformName(String platform) {
        switch (platform == null ? "" : platform) {
            case "douyin": return "抖音";
            case "xiaohongshu": return "小红书";
            case "tencent": return "视频号";
            case "kuaishou": return "快手";
            case "baijiahao": return "百家号";
            default: return platform == null ? "" : platform;
        }
    }

    /**
     * 最近一次成功成片: the last `success` item of the latest mix task in the
     * shared task state whose output file still exists. Returns
     * {task_id, index, path, name, mtime_ms} or null.
     */
    public static JSONObject latestOutput(JSONObject overview) {
        if (overview == null) return null;
        JSONArray mixTasks = overview.optJSONArray("mix_tasks");
        if (mixTasks == null) return null;
        for (int i = mixTasks.length() - 1; i >= 0; i--) {
            JSONObject task = mixTasks.optJSONObject(i);
            if (task == null) continue;
            JSONArray items = task.optJSONArray("items");
            if (items == null) continue;
            for (int j = items.length() - 1; j >= 0; j--) {
                JSONObject item = items.optJSONObject(j);
                if (item == null) continue;
                if (!"success".equals(item.optString("status", ""))) continue;
                String path = item.optString("output_path", "");
                if (path.isEmpty()) continue;
                File f = new File(path);
                if (!f.isFile() || f.length() <= 0) continue;
                try {
                    JSONObject out = new JSONObject();
                    out.put("task_id", task.optString("id", ""));
                    out.put("index", item.optInt("index", 1));
                    out.put("path", path);
                    out.put("name", f.getName());
                    out.put("mtime_ms", f.lastModified());
                    return out;
                } catch (Throwable ignored) {
                }
            }
        }
        return null;
    }

    /** Queued scheduled publish tasks (status=queued, schedule non-empty, receipt pending), earliest first. */
    public static List<JSONObject> pendingScheduled(JSONObject overview) {
        List<JSONObject> out = new ArrayList<>();
        if (overview == null) return out;
        JSONArray tasks = overview.optJSONArray("publish_tasks");
        if (tasks == null) return out;
        for (int i = 0; i < tasks.length(); i++) {
            JSONObject t = tasks.optJSONObject(i);
            if (t == null) continue;
            if (!"queued".equals(t.optString("status", ""))) continue;
            String schedule = t.optString("schedule", "");
            if (schedule.isEmpty()) continue;
            JSONArray receipts = t.optJSONArray("receipts");
            JSONObject receipt = receipts != null && receipts.length() > 0 ? receipts.optJSONObject(0) : null;
            if (receipt == null || !"pending".equals(receipt.optString("status", ""))) continue;
            try {
                JSONObject row = new JSONObject();
                row.put("task_id", t.optString("id", ""));
                row.put("schedule", schedule);
                long epoch = DebugClock.parseLocalMs(schedule);
                row.put("epoch_ms", epoch);
                row.put("alias", receipt.optString("alias", ""));
                row.put("platform", receipt.optString("platform", ""));
                String videoPath = t.optString("video_path", "");
                row.put("video_path", videoPath);
                row.put("video_name", videoPath.isEmpty() ? "" : new File(videoPath).getName());
                row.put("video_task_id", t.optString("video_task_id", ""));
                row.put("video_index", t.optInt("video_index", 1));
                out.add(row);
            } catch (Throwable ignored) {
            }
        }
        Collections.sort(out, new Comparator<JSONObject>() {
            @Override public int compare(JSONObject a, JSONObject b) {
                return Long.compare(a.optLong("epoch_ms", Long.MAX_VALUE), b.optLong("epoch_ms", Long.MAX_VALUE));
            }
        });
        return out;
    }

    public static JSONObject findPublishTask(JSONObject overview, String taskId) {
        if (overview == null || taskId == null) return null;
        JSONArray tasks = overview.optJSONArray("publish_tasks");
        if (tasks == null) return null;
        for (int i = 0; i < tasks.length(); i++) {
            JSONObject t = tasks.optJSONObject(i);
            if (t != null && taskId.equals(t.optString("id", ""))) return t;
        }
        return null;
    }

    /** Accounts with status=valid (real device accounts from state.json). */
    public static List<JSONObject> validAccounts(JSONObject overview) {
        List<JSONObject> out = new ArrayList<>();
        if (overview == null) return out;
        JSONArray accounts = overview.optJSONArray("accounts");
        if (accounts == null) return out;
        for (int i = 0; i < accounts.length(); i++) {
            JSONObject a = accounts.optJSONObject(i);
            if (a != null && "valid".equals(a.optString("status", ""))) out.add(a);
        }
        return out;
    }

    /** All device accounts (valid / expired / error / unknown) for the account manager. */
    public static List<JSONObject> allAccounts(JSONObject overview) {
        List<JSONObject> out = new ArrayList<>();
        if (overview == null) return out;
        JSONArray accounts = overview.optJSONArray("accounts");
        if (accounts == null) return out;
        for (int i = 0; i < accounts.length(); i++) {
            JSONObject a = accounts.optJSONObject(i);
            if (a != null) out.add(a);
        }
        return out;
    }

    /** First expired account alias (for the actionable "重新扫码登录" copy), or "". */
    public static String firstExpiredAlias(JSONObject overview) {
        if (overview == null) return "";
        JSONArray accounts = overview.optJSONArray("accounts");
        if (accounts == null) return "";
        for (int i = 0; i < accounts.length(); i++) {
            JSONObject a = accounts.optJSONObject(i);
            if (a != null && "expired".equals(a.optString("status", ""))) return a.optString("alias", "");
        }
        return "";
    }
}