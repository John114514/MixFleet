package com.mixfleet.probe;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DatePickerDialog;
import android.app.TimePickerDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.OpenableColumns;
import android.provider.MediaStore;
import android.provider.Settings;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;
import com.mixfleet.probe.host.HostLog;
import com.mixfleet.probe.host.TaskHostService;
import com.mixfleet.probe.publish.PublishWebActivity;
import com.mixfleet.probe.schedule.DebugClock;
import com.mixfleet.probe.schedule.ScheduleNotifier;
import com.mixfleet.probe.schedule.ScheduleScheduler;
import com.mixfleet.probe.schedule.ScheduleStore;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;

/**
 * Android shell (issue 10 + issue 20 UI redesign + issue 24 manifest checklist).
 *
 * UI: 草案 B「三步流水线」— 顶部状态胶囊 + 可点击步骤条（1 选素材 → 2 混剪 → 3 发布，
 * 可直接跳到「发布」），下方「本机状态」与「高级」折叠区（后台任务宿主 / 迁移包 /
 * 通知权限 / 调试日志）。布局全部来自 res/layout/activity_main.xml，样式 token 在
 * res/values{,-night}/。
 *
 * Issue #24: 第 1 步是显式有序素材清单（钩子 / 正文 / 结尾 + 可选配乐）。选完只进清单，
 * 展示文件名 / 时长 / 有无音轨，可移除或替换，清单跨启动保留；校验走共享核心
 * `plan.contract`（缺正文 / 超量时直白提示并禁用「开始混剪」）；点「开始混剪」才经
 * 前台任务宿主（TaskHostService）按清单渲染。首屏不再有单素材竖切 UI 入口，原
 * 目录扫描兼容通道只保留在 adb（host_action=run_mix）。
 */
public class MainActivity extends Activity {
    public static final String TAG = "MixFleetProbeC";
    private static final int REQUEST_SAF_VIDEO = 41;
    private static final int REQUEST_SAF_AUDIO = 42;
    private static final int REQUEST_NOTIF = 43;
    private static final int REQUEST_SAF_EXPORT_ZIP = 51;
    private static final int REQUEST_SAF_IMPORT_ZIP = 52;
    private static final String PREFS_HOST = "host";
    private static final String PREFS_MANIFEST = "mix_manifest";
    private static final String PREFS_PUBLISH = "publish_ui";
    private static final String KEY_SELECTED_ACCOUNT = "selected_account_id";
    private static final String KEY_SLOTS = "slots_v1";
    /** 清单槽位顺序固定：钩子 → 正文 → 结尾 → 配乐。 */
    private static final String[] ROLES = {"hook", "body", "ending", "bgm"};
    private static final long PROCESS_START_NS = System.nanoTime();
    /** Process/UI alive flag read by the scheduler: alive → auto submit, not alive → notification only. */
    private static volatile boolean sAlive = false;

    public static boolean isAlive() {
        return sAlive;
    }

    private static String opt(String value, String fallback) {
        return value == null ? fallback : value;
    }

    // ---- views (bound from res/layout/activity_main.xml) ----
    private ScrollView scrollView;
    private TextView output;
    private TextView notifGuide;
    private TextView hostStatus;
    private TextView statePill;
    private TextView bannerTitle;
    private TextView bannerDetail;
    private View bannerConfirm;
    private Button notifButton;
    private Button btnMixPrimary;
    private Button btnPublishPrimary;
    private Button btnPublishSchedule;
    private Button btnPlayLatest;
    private Button btnStartMix;
    private ProgressBar renderProgress;
    private TextView progressText;
    private TextView manifestHint;
    private LinearLayout pageSelect;
    private LinearLayout pageMix;
    private LinearLayout pagePublish;
    private LinearLayout progressBlock;
    private TextView page2Headline;
    private TextView page2Body;
    private TextView page3Latest;
    private TextView page3Target;
    private TextView page3AccountHint;
    private LinearLayout page3AccountList;
    private Button btnAccountLogin;
    private Button btnAccountManage;
    private TextView rowAccountValue;
    private View rowAccount;
    private View schedulePanel;
    private TextView scheduleValueText;
    private TextView scheduleHint;
    private Button btnScheduleTonight;
    private Button btnScheduleTomorrow;
    private Button btnSchedulePick;
    private Button btnScheduleConfirm;
    private Button btnScheduleClose;
    private TextView pendingTitle;
    private TextView pendingEmpty;
    private LinearLayout pendingList;
    private TextView rowHostValue;
    private TextView rowLatestValue;
    private TextView rowPendingValue;
    private TextView rowAssetsValue;
    private View rowLatest;
    private View rowPending;
    private View step1;
    private View step2;
    private View step3;
    private TextView step1Num;
    private TextView step2Num;
    private TextView step3Num;
    private TextView step1Label;
    private TextView step2Label;
    private TextView step3Label;
    private View advancedToggle;
    private View advancedContainer;
    private View advancedChevron;

    // ---- ui state ----
    private int step = 1;
    private boolean advancedOpen = false;

    // ---- manifest checklist state (issue #24) ----
    /** role → {path, name, duration, has_audio}; persisted across restarts in SharedPreferences. */
    private final JSONObject slots = new JSONObject();
    private final TextView[] slotInfo = new TextView[ROLES.length];
    private final Button[] slotPick = new Button[ROLES.length];
    private final Button[] slotRemove = new Button[ROLES.length];
    private String pendingRole = "";
    private boolean manifestValid = false;
    private String manifestError = "";
    private String manifestSummary = "";
    private String manifestNotice = "";
    /** Non-zero when an incoming manifest listed more than 3 videos (issue #24 over-quota guard). */
    private int manifestOverQuota = 0;

    // ---- publish card / scheduled publish state (issue #25), refreshed from the core overview ----
    private JSONObject overviewCache;
    private JSONObject latestOutput;                 // {task_id, index, path, name, mtime_ms}
    private final List<JSONObject> validAccountsList = new ArrayList<>();
    private final List<JSONObject> allAccountsList = new ArrayList<>();
    private JSONObject selectedAccount;
    private final List<JSONObject> pendingEntries = new ArrayList<>();
    private boolean schedulePanelOpen = false;
    private String scheduleValue = "";
    private String scheduleNormalized = "";
    private String scheduleError = "";

    // ---- engine state ----
    private volatile boolean slicing = false;
    private volatile boolean migrating = false;
    private volatile String lastSliceResult = "";
    private volatile String lastMigrationResult = "";
    private final Handler ui = new Handler(Looper.getMainLooper());
    private volatile int lastLoggedPct = -1;
    private volatile String currentMaterial = "";
    private volatile String lastSliceOutcome = "";      // "" | ok | error | cancel
    private volatile String lastSliceErrorCode = "";
    private volatile String lastSliceErrorMessage = "";
    private volatile String lastSliceOutputName = "";
    private volatile long lastSliceAtMs = 0L;

    // ---- task-host snapshot (filled by refreshHostSection) ----
    private volatile boolean hostRunning = false;
    private volatile String hostKind = "";
    private volatile String hostId = "";
    private volatile int hostMixCount = 0;
    private volatile int hostPubCount = 0;
    private volatile int hostResumable = 0;
    private volatile int manualCount = 0;
    private volatile String manualSummary = "";

    private final Runnable progressPoll = new Runnable() {
        @Override public void run() {
            if (!slicing) return;
            int bps = CoreBridge.renderProgress();
            renderProgress.setProgress(bps);
            int pct = bps / 100;
            if (progressText != null) progressText.setText(getString(R.string.progress_text, pct));
            if (pct != lastLoggedPct && (pct % 10 == 0 || bps >= 9900)) {
                lastLoggedPct = pct;
                Log.i(TAG, "render_progress=" + pct + "%");
            }
            ui.postDelayed(this, 200);
        }
    };

    private final Runnable hostPollTick = new Runnable() {
        @Override public void run() { refreshHostSection(); }
    };

    private double coreReadyMs = -1;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        sAlive = true;
        setContentView(R.layout.activity_main);
        bindViews();
        applyEdgeToEdge();
        if (savedInstanceState != null) {
            step = savedInstanceState.getInt("step", 1);
            advancedOpen = savedInstanceState.getBoolean("advancedOpen", false);
        }
        // Optional launch extras for UI-state verification / deep links:
        // --es ui_step 1|2|3, --es ui_advanced true, --es ui_scroll bottom|<px>.
        if (getIntent() != null) {
            // --ei ui_step N (or --es ui_step N, tolerated for convenience)
            int wantedStep = getIntent().getIntExtra("ui_step", 0);
            if (wantedStep == 0 && getIntent().getStringExtra("ui_step") != null) {
                try { wantedStep = Integer.parseInt(getIntent().getStringExtra("ui_step").trim()); } catch (Throwable ignored) { }
            }
            if (wantedStep >= 1 && wantedStep <= 3) step = wantedStep;
            if (getIntent().getBooleanExtra("ui_advanced", false)) advancedOpen = true;
            if (getIntent().getBooleanExtra("ui_account_manager", false)) {
                ui.postDelayed(this::showAccountManagerDialog, 800);
            }
            final String uiScroll = getIntent().getStringExtra("ui_scroll");
            if (uiScroll != null) {
                ui.postDelayed(() -> {
                    if (scrollView == null) return;
                    if ("bottom".equals(uiScroll)) scrollView.fullScroll(View.FOCUS_DOWN);
                    else {
                        try { scrollView.scrollTo(0, Integer.parseInt(uiScroll)); } catch (Throwable ignored) { }
                    }
                }, 500);
            }
        }
        wireListeners();
        setAdvancedOpen(advancedOpen);
        setStep(step);

        // Create app-owned directories so adb-pushed fixtures are readable by the app UID.
        new java.io.File(getExternalFilesDir(null), "assets").mkdirs();
        new java.io.File(getExternalFilesDir(null), "data").mkdirs();
        new java.io.File(getExternalFilesDir(null), "out").mkdirs();
        new java.io.File(getExternalFilesDir(null), "migration").mkdirs();
        for (String role : ROLES) {
            new java.io.File(new java.io.File(getExternalFilesDir(null), "picked"), role).mkdirs();
        }

        long t0 = System.nanoTime();
        String version = CoreBridge.mixfleetVersion();
        String envelope = CoreBridge.call("version", "{}");
        coreReadyMs = (System.nanoTime() - t0) / 1_000_000.0;
        long processReadyMs = (System.nanoTime() - PROCESS_START_NS) / 1_000_000L;
        Log.i(TAG, "cold_start_core_ready_ms=" + coreReadyMs + " process_ready_ms=" + processReadyMs + " version=" + version);
        append("核心就绪：" + version + "（JNI 调用 " + coreReadyMs + " ms）\n");
        append("进程启动→核心就绪：" + processReadyMs + " ms\n");
        append("契约信封：" + envelope + "\n");

        // Issue #24: restore the manifest checklist (persists across restarts);
        // --es ui_manifest_file <path> seeds it from a JSON file for adb verification.
        loadManifestFromPrefs();
        final String uiManifestFile = getIntent() != null ? getIntent().getStringExtra("ui_manifest_file") : null;
        if (uiManifestFile != null && !uiManifestFile.isEmpty()) {
            loadManifestFromFile(uiManifestFile, false);
        } else {
            revalidateManifest();
            renderManifestState();
        }

        String autorun = getIntent() != null ? getIntent().getStringExtra("autorun") : null;
        if ("checks".equals(autorun)) {
            new Thread(() -> runContractChecks()).start();
        } else if ("slice".equals(autorun)) {
            startSliceThread("");
        } else if ("canceltest".equals(autorun)) {
            // Start a render, cancel it mid-flight, record the structured result.
            startSliceThread("");
            ui.postDelayed(() -> {
                Log.i(TAG, "canceltest: requesting cancel");
                CoreBridge.cancelRender(true);
            }, 1500);
        } else if ("export_pkg".equals(autorun)) {
            // adb-driven migration export (same core call as the SAF button; plain file path instead of a picked URI).
            String target = getIntent().getStringExtra("package_out");
            if (target == null || target.isEmpty()) {
                target = new java.io.File(new java.io.File(getExternalFilesDir(null), "migration"), "mixfleet-export.zip").getAbsolutePath();
            }
            runExportPackage(target);
        } else if ("import_pkg".equals(autorun)) {
            String source = getIntent().getStringExtra("package_path");
            if (source == null || source.isEmpty()) {
                source = new java.io.File(new java.io.File(getExternalFilesDir(null), "migration"), "incoming.zip").getAbsolutePath();
            }
            runImportPackage(source);
        }

        refreshHostSection();
        applyUiExtras(getIntent());
        handleHostIntent(getIntent());
        if (autorun == null && getIntent() != null && getIntent().getStringExtra("host_action") == null) {
            // Issue #12: a normal launch (including re-opening after force-stop)
            // resumes in-flight tasks from the shared task log via the foreground host.
            maybeAutoResume();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        sAlive = true;
        Log.i(TAG, "on_new_intent host_action=" + (intent != null ? intent.getStringExtra("host_action") : null));
        refreshHostSection();
        applyUiExtras(intent);
        handleHostIntent(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refreshHostSection();
        try {
            ScheduleScheduler.sync(this, "resume");
        } catch (Throwable t) {
            Log.w(TAG, "schedule_sync_resume_failed", t);
        }
    }

    @Override
    protected void onDestroy() {
        sAlive = false;
        super.onDestroy();
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        outState.putInt("step", step);
        outState.putBoolean("advancedOpen", advancedOpen);
    }

    private void append(final String text) {
        runOnUiThread(() -> output.append(text));
    }

    // ------------------------------------------------------------------ view binding (issue #20)

    private int color(int colorRes) {
        return getResources().getColor(colorRes, getTheme());
    }

    private void bindViews() {
        scrollView = findViewById(R.id.scroll);
        output = findViewById(R.id.output);
        notifGuide = findViewById(R.id.notif_guide);
        hostStatus = findViewById(R.id.host_status);
        statePill = findViewById(R.id.state_pill);
        bannerConfirm = findViewById(R.id.banner_confirm);
        bannerTitle = findViewById(R.id.banner_title);
        bannerDetail = findViewById(R.id.banner_detail);
        notifButton = findViewById(R.id.notif_button);
        btnMixPrimary = findViewById(R.id.btn_mix_primary);
        btnPublishPrimary = findViewById(R.id.btn_publish_primary);
        btnPublishSchedule = findViewById(R.id.btn_publish_schedule);
        page3AccountHint = findViewById(R.id.page3_account_hint);
        page3AccountList = findViewById(R.id.page3_account_list);
        btnAccountLogin = findViewById(R.id.btn_account_login);
        btnAccountManage = findViewById(R.id.btn_account_manage);
        schedulePanel = findViewById(R.id.schedule_panel);
        scheduleValueText = findViewById(R.id.schedule_value_text);
        scheduleHint = findViewById(R.id.schedule_hint);
        btnScheduleTonight = findViewById(R.id.btn_schedule_tonight);
        btnScheduleTomorrow = findViewById(R.id.btn_schedule_tomorrow);
        btnSchedulePick = findViewById(R.id.btn_schedule_pick);
        btnScheduleConfirm = findViewById(R.id.btn_schedule_confirm);
        btnScheduleClose = findViewById(R.id.btn_schedule_close);
        pendingTitle = findViewById(R.id.pending_title);
        pendingEmpty = findViewById(R.id.pending_empty);
        pendingList = findViewById(R.id.pending_list);
        btnPlayLatest = findViewById(R.id.btn_play_latest);
        btnStartMix = findViewById(R.id.btn_start_mix);
        manifestHint = findViewById(R.id.manifest_hint);
        renderProgress = findViewById(R.id.renderProgress);
        progressText = findViewById(R.id.progress_text);
        pageSelect = findViewById(R.id.page_select);
        pageMix = findViewById(R.id.page_mix);
        pagePublish = findViewById(R.id.page_publish);
        progressBlock = findViewById(R.id.progress_block);
        page2Headline = findViewById(R.id.page2_headline);
        page2Body = findViewById(R.id.page2_body);
        page3Latest = findViewById(R.id.page3_latest);
        page3Target = findViewById(R.id.page3_target);
        rowHostValue = findViewById(R.id.row_host_value);
        rowLatestValue = findViewById(R.id.row_latest_value);
        rowPendingValue = findViewById(R.id.row_pending_value);
        rowAccountValue = findViewById(R.id.row_account_value);
        rowAccount = findViewById(R.id.row_account);
        rowAssetsValue = findViewById(R.id.row_assets_value);
        rowLatest = findViewById(R.id.row_latest);
        rowPending = findViewById(R.id.row_pending);
        step1 = findViewById(R.id.step_1);
        step2 = findViewById(R.id.step_2);
        step3 = findViewById(R.id.step_3);
        step1Num = findViewById(R.id.step_1_num);
        step2Num = findViewById(R.id.step_2_num);
        step3Num = findViewById(R.id.step_3_num);
        step1Label = findViewById(R.id.step_1_label);
        step2Label = findViewById(R.id.step_2_label);
        step3Label = findViewById(R.id.step_3_label);
        advancedToggle = findViewById(R.id.advanced_toggle);
        advancedContainer = findViewById(R.id.advanced_container);
        advancedChevron = findViewById(R.id.advanced_chevron);

        // Manifest slot rows (issue #24): 钩子 / 正文 / 结尾 / 配乐.
        int[] infoIds = {R.id.slot_hook_info, R.id.slot_body_info, R.id.slot_ending_info, R.id.slot_bgm_info};
        int[] pickIds = {R.id.slot_hook_pick, R.id.slot_body_pick, R.id.slot_ending_pick, R.id.slot_bgm_pick};
        int[] removeIds = {R.id.slot_hook_remove, R.id.slot_body_remove, R.id.slot_ending_remove, R.id.slot_bgm_remove};
        for (int i = 0; i < ROLES.length; i++) {
            slotInfo[i] = findViewById(infoIds[i]);
            slotPick[i] = findViewById(pickIds[i]);
            slotRemove[i] = findViewById(removeIds[i]);
        }
    }

    private void wireListeners() {
        btnStartMix.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { startManifestMix("ui_button"); }
        });
        for (int i = 0; i < ROLES.length; i++) {
            final String role = ROLES[i];
            slotPick[i].setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { pickSlotViaSaf(role); }
            });
            slotRemove[i].setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { removeSlot(role); }
            });
        }
        btnMixPrimary.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onMixPrimary(); }
        });
        btnPublishPrimary.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onPublishPrimary(); }
        });
        btnPublishSchedule.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (hostRunning && "publish".equals(hostKind)) return;
                schedulePanelOpen = true;
                scheduleError = "";
                HostLog.event(MainActivity.this, "schedule_panel_opened", HostLog.json("source", "ui_button"));
                renderState();
            }
        });
        btnAccountLogin.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { launchLoginFlow(); }
        });
        btnAccountManage.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showAccountManagerDialog(); }
        });
        rowAccount.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showAccountManagerDialog(); }
        });
        btnScheduleTonight.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setQuickSchedule("tonight"); }
        });
        btnScheduleTomorrow.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setQuickSchedule("tomorrow"); }
        });
        btnSchedulePick.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { openSchedulePicker(); }
        });
        btnScheduleConfirm.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { confirmScheduledPublish(); }
        });
        btnScheduleClose.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { schedulePanelOpen = false; renderState(); }
        });
        rowPending.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setStep(3); }
        });
        btnPlayLatest.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { playLatestOutput(); }
        });
        rowLatest.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { playLatestOutput(); }
        });
        bannerConfirm.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setStep(3); }
        });
        step1.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setStep(1); }
        });
        step2.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setStep(2); }
        });
        step3.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setStep(3); }
        });
        advancedToggle.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { setAdvancedOpen(!advancedOpen); }
        });
        notifButton.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onNotifButton(); }
        });
        findViewById(R.id.host_cancel).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                TaskHostService.sendCancel(MainActivity.this);
                append("已发送取消请求（与通知栏取消动作同一路径）\n");
            }
        });
        findViewById(R.id.host_resume).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { startHostResume("ui_button"); }
        });
        findViewById(R.id.export_pkg).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { pickExportZipViaSaf(); }
        });
        findViewById(R.id.import_pkg).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { pickImportZipViaSaf(); }
        });
        findViewById(R.id.btn_checks).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { new Thread(() -> runContractChecks()).start(); }
        });
    }

    /** Edge-to-edge on API 30+ (Android 15+ forces it anyway): draw behind the
     * system bars, pad the ScrollView by the bar insets, and pick light/dark bar icons. */
    private void applyEdgeToEdge() {
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            getWindow().setStatusBarColor(Color.TRANSPARENT);
            getWindow().setNavigationBarColor(Color.TRANSPARENT);
            boolean night = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(night ? 0 : mask, mask);
            }
            final ScrollView scroll = scrollView;
            scroll.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return insets;
            });
        } else {
            // API 24–29: content stays below the system bars; paint the status bar with our bg token.
            getWindow().setStatusBarColor(color(R.color.bg));
        }
    }

    // ------------------------------------------------------------------ step / state rendering

    private void setStep(int newStep) {
        step = Math.max(1, Math.min(3, newStep));
        pageSelect.setVisibility(step == 1 ? View.VISIBLE : View.GONE);
        pageMix.setVisibility(step == 2 ? View.VISIBLE : View.GONE);
        pagePublish.setVisibility(step == 3 ? View.VISIBLE : View.GONE);
        applyStepper();
    }

    private void applyStepper() {
        styleStep(step1Num, step1Label, step == 1);
        styleStep(step2Num, step2Label, step == 2);
        styleStep(step3Num, step3Label, step == 3);
    }

    private void styleStep(TextView num, TextView label, boolean selected) {
        num.setBackgroundResource(selected ? R.drawable.bg_step_selected : R.drawable.bg_step_idle);
        num.setTextColor(color(selected ? R.color.on_brand : R.color.text_secondary));
        label.setTextColor(color(selected ? R.color.text_primary : R.color.text_secondary));
    }

    private void setAdvancedOpen(boolean open) {
        advancedOpen = open;
        advancedContainer.setVisibility(open ? View.VISIBLE : View.GONE);
        advancedChevron.animate().rotation(open ? 90f : 0f).setDuration(150).start();
        advancedToggle.setContentDescription(getString(open ? R.string.cd_advanced_collapse : R.string.cd_advanced_expand));
    }

    private void setPill(int textRes, int bgRes, int colorRes) {
        statePill.setText(textRes);
        statePill.setBackgroundResource(bgRes);
        statePill.setTextColor(color(colorRes));
    }

    private void stylePrimary(Button b, boolean danger, int textRes, boolean playIcon) {
        b.setBackgroundResource(danger ? R.drawable.bg_button_danger : R.drawable.bg_button_primary);
        b.setTextColor(color(danger ? R.color.danger : R.color.on_brand));
        b.setText(textRes);
        if (playIcon) {
            b.setCompoundDrawablesWithIntrinsicBounds(R.drawable.ic_play, 0, 0, 0);
            b.setCompoundDrawablePadding(Math.round(8 * getResources().getDisplayMetrics().density));
        } else {
            b.setCompoundDrawablesWithIntrinsicBounds(0, 0, 0, 0);
            b.setCompoundDrawablePadding(0);
        }
    }

    private String ago(long thenMs) {
        long diff = System.currentTimeMillis() - thenMs;
        if (diff < 0) diff = 0;
        long s = diff / 1000;
        if (s < 5) return getString(R.string.ago_just_now);
        if (s < 60) return getString(R.string.ago_seconds, (int) s);
        long m = s / 60;
        if (m < 60) return getString(R.string.ago_minutes, (int) m);
        long h = m / 60;
        if (h < 24) return getString(R.string.ago_hours, (int) h);
        return getString(R.string.ago_days, (int) (h / 24));
    }

    private List<File> listAssets() {
        List<File> out = new ArrayList<>();
        File assets = new File(getExternalFilesDir(null), "assets");
        File[] files = assets.listFiles();
        if (files != null) {
            for (File f : files) {
                if (f.isFile() && f.length() > 0) out.add(f);
            }
        }
        java.util.Collections.sort(out, (a, b) -> a.getName().compareToIgnoreCase(b.getName()));
        return out;
    }

    private String mixLastLine(File latest) {
        if (lastSliceOutcome.isEmpty()) {
            String hostLine = lastHostMixLine(latest);
            if (hostLine != null) return hostLine;
        }
        if ("ok".equals(lastSliceOutcome)) {
            String name = lastSliceOutputName.isEmpty() ? (latest != null ? latest.getName() : "") : lastSliceOutputName;
            long at = lastSliceAtMs > 0 ? lastSliceAtMs : System.currentTimeMillis();
            return getString(R.string.page2_last_done, ago(at), name);
        }
        if ("error".equals(lastSliceOutcome)) {
            String msg = lastSliceErrorMessage == null ? "" : lastSliceErrorMessage;
            if (msg.length() > 96) msg = msg.substring(0, 96) + "…";
            return getString(R.string.page2_last_failed, lastSliceErrorCode == null ? "?" : lastSliceErrorCode, msg);
        }
        if ("cancel".equals(lastSliceOutcome)) {
            return getString(R.string.page2_last_cancelled);
        }
        if (latest != null) {
            return getString(R.string.page2_last_done, ago(latest.lastModified()), latest.getName());
        }
        return getString(R.string.page2_last_none);
    }

    /** Single place that derives the first-screen state (pill, banner, three step cards, local status pane). */
    private void renderState() {
        if (output == null || statePill == null) return;
        final boolean hostMix = hostRunning && "mix".equals(hostKind);
        final boolean hostPublish = hostRunning && "publish".equals(hostKind);

        // top state pill
        if (manualCount > 0) {
            setPill(R.string.pill_pending, R.drawable.bg_pill_pending, R.color.warn_text);
        } else if (slicing) {
            setPill(R.string.pill_slicing, R.drawable.bg_pill_run, R.color.pill_run_text);
        } else if (hostRunning) {
            int pillRes = hostMix ? R.string.pill_host_mix
                    : (hostPublish ? R.string.pill_host_publish : R.string.pill_host_resume);
            setPill(pillRes, R.drawable.bg_pill_run, R.color.pill_run_text);
        } else {
            setPill(R.string.pill_idle, R.drawable.bg_pill_ok, R.color.ok);
        }

        // pending-confirm banner
        if (manualCount > 0) {
            bannerConfirm.setVisibility(View.VISIBLE);
            bannerTitle.setText(getString(R.string.banner_manual_title, manualCount));
            bannerDetail.setText(getString(R.string.banner_manual_detail, manualSummary));
        } else {
            bannerConfirm.setVisibility(View.GONE);
        }

        // local status pane
        rowHostValue.setText(hostRunning
                ? getString(R.string.row_host_running_fmt, hostId == null || hostId.isEmpty() ? hostKind : hostKind + " " + hostId).trim()
                : getString(R.string.row_host_idle));
        final File latest = findLatestOutput();
        if (latest != null) {
            rowLatestValue.setText(getString(R.string.row_latest_fmt, latest.getName(), ago(latest.lastModified())));
        } else {
            rowLatestValue.setText(R.string.row_latest_none);
        }
        rowLatest.setAlpha(latest != null ? 1f : 0.45f);
        final List<File> assets = listAssets();
        rowAssetsValue.setText(getString(R.string.row_assets_fmt, assets.size()));
        renderManifestState();

        // step 2 — mix card
        if (slicing) {
            page2Headline.setText(R.string.page2_headline_running);
            page2Body.setText(currentMaterial.isEmpty()
                    ? getString(R.string.page2_running_default)
                    : getString(R.string.page2_running_material, currentMaterial));
            progressBlock.setVisibility(View.VISIBLE);
            stylePrimary(btnMixPrimary, true, R.string.action_cancel_mix, false);
        } else if (hostMix) {
            page2Headline.setText(R.string.page2_headline_host);
            page2Body.setText(getString(R.string.page2_running_host_fmt, hostId));
            progressBlock.setVisibility(View.GONE);
            stylePrimary(btnMixPrimary, true, R.string.action_cancel_host, false);
        } else {
            page2Headline.setText(R.string.page2_headline_idle);
            page2Body.setText(mixLastLine(latest));
            progressBlock.setVisibility(View.GONE);
            stylePrimary(btnMixPrimary, false, R.string.action_start_mix, true);
        }

        // step 3 — publish card (issue #25: real latest output + real device accounts + schedule)
        renderPublishCard(hostPublish);

        applyStepper();
    }

    /** Step 3 card: latest successful output, real device account(s), 立即发布 / 定时发布, schedule panel, 待发布 list. */
    private void renderPublishCard(boolean hostPublish) {
        final boolean hasOutput = latestOutput != null;
        final String outputName = hasOutput ? latestOutput.optString("name", "") : "";
        final long outputMtime = hasOutput ? latestOutput.optLong("mtime_ms", 0L) : 0L;
        final float d = getResources().getDisplayMetrics().density;
        if (hostPublish) {
            page3Latest.setText(getString(R.string.page3_publish_running_fmt, hostId));
        } else {
            page3Latest.setText(hasOutput
                    ? getString(R.string.page3_latest_fmt, outputName, ago(outputMtime))
                    : getString(R.string.page3_latest_none));
        }

        // ---- account block: 0 → actionable copy, 1 → auto-selected, >1 → user chooses
        page3AccountList.removeAllViews();
        final int validCount = validAccountsList.size();
        if (validCount == 0) {
            selectedAccount = null;
            page3AccountHint.setVisibility(View.VISIBLE);
            page3AccountHint.setTextColor(color(R.color.danger));
            String expired = ScheduleStore.firstExpiredAlias(overviewCache);
            page3AccountHint.setText(expired.isEmpty()
                    ? getString(R.string.page3_account_empty)
                    : getString(R.string.page3_account_expired_fmt, expired));
            btnAccountLogin.setVisibility(View.VISIBLE);
            btnAccountLogin.setEnabled(true);
        } else if (validCount == 1) {
            selectedAccount = validAccountsList.get(0);
            getSharedPreferences(PREFS_PUBLISH, MODE_PRIVATE).edit()
                    .putString(KEY_SELECTED_ACCOUNT, selectedAccount.optString("id", "")).apply();
            page3AccountHint.setVisibility(View.VISIBLE);
            page3AccountHint.setTextColor(color(R.color.text_secondary));
            page3AccountHint.setText(getString(R.string.page3_account_single_fmt,
                    selectedAccount.optString("alias", ""),
                    ScheduleStore.platformName(selectedAccount.optString("platform", ""))));
            btnAccountLogin.setVisibility(View.GONE);
        } else {
            btnAccountLogin.setVisibility(View.GONE);
            String selId = selectedAccount != null ? selectedAccount.optString("id", "") : "";
            selectedAccount = null;
            for (JSONObject a : validAccountsList) {
                if (a.optString("id", "").equals(selId)) selectedAccount = a;
            }
            page3AccountHint.setVisibility(View.VISIBLE);
            page3AccountHint.setTextColor(color(R.color.text_secondary));
            page3AccountHint.setText(getString(R.string.page3_account_multi_fmt, validCount));
            for (final JSONObject a : validAccountsList) {
                boolean chosen = selectedAccount != null && a == selectedAccount;
                Button row = new Button(this, null, 0, R.style.Widget_SecondaryButton);
                String label = getString(R.string.page3_account_row_fmt,
                        a.optString("alias", ""), ScheduleStore.platformName(a.optString("platform", "")));
                row.setText(chosen ? getString(R.string.page3_account_row_selected_fmt, label) : label);
                row.setAllCaps(false);
                row.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
                lp.topMargin = Math.round(8 * d);
                row.setLayoutParams(lp);
                if (chosen) {
                    row.setTextColor(color(R.color.brand));
                    row.setBackgroundResource(R.drawable.bg_row);
                }
                row.setOnClickListener(new View.OnClickListener() {
                    @Override public void onClick(View v) { selectAccount(a.optString("id", ""), "ui_button"); }
                });
                page3AccountList.addView(row);
            }
        }

        // ---- target line
        String accountLabel;
        if (selectedAccount != null) accountLabel = selectedAccount.optString("alias", "");
        else if (validCount > 1) accountLabel = getString(R.string.page3_account_not_chosen);
        else accountLabel = getString(R.string.page3_account_none);
        if (hasOutput) {
            page3Target.setText(getString(R.string.page3_target_fmt, outputName, accountLabel));
        } else {
            page3Target.setText(R.string.page3_target_no_output);
        }

        // ---- actions: 立即发布 / 定时发布 side by side
        final boolean canPublish = hasOutput && selectedAccount != null && !hostRunning && !slicing;
        if (hostPublish) {
            stylePrimary(btnPublishPrimary, true, R.string.action_cancel_host, false);
            btnPublishPrimary.setEnabled(true);
            btnPublishPrimary.setAlpha(1f);
            btnPublishSchedule.setEnabled(false);
            btnPublishSchedule.setAlpha(0.38f);
        } else {
            stylePrimary(btnPublishPrimary, false, R.string.action_publish_now, false);
            btnPublishPrimary.setEnabled(canPublish);
            btnPublishPrimary.setAlpha(canPublish ? 1f : 0.38f);
            btnPublishSchedule.setEnabled(canPublish);
            btnPublishSchedule.setAlpha(canPublish ? 1f : 0.38f);
        }

        // ---- schedule panel
        schedulePanel.setVisibility(schedulePanelOpen ? View.VISIBLE : View.GONE);
        scheduleValueText.setText(scheduleValue.isEmpty() ? getString(R.string.schedule_value_empty) : scheduleValue);
        if (!scheduleError.isEmpty()) {
            scheduleHint.setTextColor(color(R.color.danger));
            scheduleHint.setText(scheduleError);
        } else if (!scheduleNormalized.isEmpty() && selectedAccount != null && hasOutput) {
            scheduleHint.setTextColor(color(R.color.ok));
            scheduleHint.setText(getString(R.string.schedule_hint_ok_fmt, scheduleNormalized,
                    selectedAccount.optString("alias", ""), outputName));
        } else {
            scheduleHint.setTextColor(color(R.color.text_secondary));
            scheduleHint.setText(R.string.schedule_hint_empty);
        }
        final boolean canConfirm = schedulePanelOpen && !scheduleNormalized.isEmpty()
                && selectedAccount != null && hasOutput && !hostRunning && !slicing;
        btnScheduleConfirm.setEnabled(canConfirm);
        btnScheduleConfirm.setAlpha(canConfirm ? 1f : 0.38f);

        renderPendingList();
    }

    private void renderPendingList() {
        if (pendingList == null) return;
        pendingList.removeAllViews();
        final float d = getResources().getDisplayMetrics().density;
        final int n = pendingEntries.size();
        pendingTitle.setText(getString(R.string.pending_title_fmt, n));
        pendingEmpty.setVisibility(n == 0 ? View.VISIBLE : View.GONE);
        final long now = DebugClock.nowMs(this);
        for (final JSONObject e : pendingEntries) {
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.setMinimumHeight(Math.round(48 * d));
            LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            rlp.topMargin = Math.round(8 * d);
            row.setLayoutParams(rlp);
            TextView tv = new TextView(this, null, 0, R.style.Text_RowTitle);
            String alias = e.optString("alias", "");
            String head = e.optString("schedule", "") + " · " + (alias.isEmpty() ? "账号" : alias);
            String video = e.optString("video_name", "");
            boolean overdue = e.optLong("epoch_ms", Long.MAX_VALUE) <= now;
            String text = head + "\n" + (video.isEmpty() ? "成片" : video)
                    + (overdue ? "\n" + getString(R.string.pending_due_now) : "");
            tv.setText(text);
            tv.setLineSpacing(0f, 1.15f);
            tv.setLayoutParams(new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            row.addView(tv);
            Button cancel = new Button(this, null, 0, R.style.Widget_SecondaryButton);
            cancel.setText(R.string.pending_cancel);
            cancel.setAllCaps(false);
            cancel.setMinimumHeight(Math.round(48 * d));
            cancel.setMinHeight(Math.round(48 * d));
            cancel.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { cancelPending(e.optString("task_id", ""), "ui_button"); }
            });
            row.addView(cancel);
            pendingList.addView(row);
        }
        if (rowPendingValue != null) {
            if (n == 0) {
                rowPendingValue.setText(R.string.row_pending_none);
            } else {
                JSONObject first = pendingEntries.get(0);
                rowPendingValue.setText(getString(R.string.pending_row_value_fmt, n,
                        first.optString("schedule", ""), first.optString("alias", "")));
            }
        }
        // ---- account management entry (visible on every step through 本机状态 + always in step 3)
        if (btnAccountManage != null) {
            btnAccountManage.setText(getString(R.string.action_account_manage) + "（" + allAccountsList.size() + "）");
        }
        if (rowAccountValue != null) {
            if (allAccountsList.isEmpty()) {
                rowAccountValue.setText(R.string.row_account_none);
            } else {
                JSONObject primary = selectedAccount != null ? selectedAccount : allAccountsList.get(0);
                rowAccountValue.setText(getString(R.string.row_account_fmt,
                        primary.optString("alias", ""),
                        accountStatusLabel(primary.optString("status", "unknown")),
                        allAccountsList.size()));
            }
        }
    }

    private String accountStatusLabel(String status) {
        if ("valid".equals(status)) return getString(R.string.account_status_valid);
        if ("expired".equals(status)) return getString(R.string.account_status_expired);
        if ("error".equals(status)) return getString(R.string.account_status_error);
        return getString(R.string.account_status_unknown);
    }

    private String errorText(JSONObject env) {
        JSONObject err = env != null ? env.optJSONObject("error") : null;
        if (err == null) return getString(R.string.action_ok);
        String m = err.optString("message", "");
        String h = err.optString("hint", "");
        if (m.isEmpty()) m = "操作失败";
        return h.isEmpty() ? m : m + "\n" + h;
    }

    private void showMessageDialog(String title, String message) {
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setMessage(message)
                .setPositiveButton(R.string.action_ok, null)
                .show();
    }

    private void selectAccount(String accountId, String caller) {
        JSONObject found = null;
        for (JSONObject a : validAccountsList) {
            if (a.optString("id", "").equals(accountId)) found = a;
        }
        if (found == null) return;
        selectedAccount = found;
        getSharedPreferences(PREFS_PUBLISH, MODE_PRIVATE).edit()
                .putString(KEY_SELECTED_ACCOUNT, accountId).apply();
        HostLog.event(this, "publish_account_selected", HostLog.json(
                "caller", caller, "account_id", accountId, "alias", found.optString("alias", "")));
        append("已选择发布账号：" + found.optString("alias", "") + "\n");
        renderState();
    }

    private void selectAccountByAlias(String alias, String caller) {
        for (JSONObject a : validAccountsList) {
            if (a.optString("alias", "").equals(alias)) {
                selectAccount(a.optString("id", ""), caller);
                return;
            }
        }
    }

    /** 0 valid accounts → open the Douyin QR login page (PublishWebActivity action=login). */
    private void launchLoginFlow() {
        String expired = ScheduleStore.firstExpiredAlias(overviewCache);
        String alias = expired.isEmpty() ? "主号" : expired;
        launchLoginFlowWithAlias(alias);
    }

    private void launchLoginFlowWithAlias(String alias) {
        launchLoginFlowWithAlias(alias, "sms");
    }

    private void launchLoginFlowWithAlias(String alias, String loginMode) {
        if (loginMode == null || loginMode.isEmpty()) loginMode = "sms";
        HostLog.event(this, "account_login_launch", HostLog.json("alias", alias, "login_mode", loginMode));
        append(getString(R.string.account_manager_login_launch_fmt, alias) + "\n");
        Intent i = new Intent(this, PublishWebActivity.class)
                .putExtra("action", "login")
                .putExtra("alias", alias)
                .putExtra("login_mode", loginMode);
        try {
            startActivity(i);
        } catch (Throwable t) {
            append("打开登录页失败：" + t + "\n");
        }
    }

    private void launchCheckFlow(String alias) {
        HostLog.event(this, "account_check_launch", HostLog.json("alias", alias));
        append(getString(R.string.account_manager_check_launch_fmt, alias) + "\n");
        Intent i = new Intent(this, PublishWebActivity.class)
                .putExtra("action", "check")
                .putExtra("alias", alias);
        try {
            startActivity(i);
        } catch (Throwable t) {
            append("打开检查页失败：" + t + "\n");
        }
    }

    // ------------------------------------------------- account manager (issue #25 follow-up)

    private String suggestedNewAlias() {
        for (int n = 1; n < 100; n++) {
            String cand = getString(R.string.account_add_default_fmt, n);
            boolean exists = false;
            for (JSONObject a : allAccountsList) {
                if (cand.equals(a.optString("alias", ""))) { exists = true; break; }
            }
            if (!exists) return cand;
        }
        return "账号" + (System.currentTimeMillis() % 1000);
    }

    private void showAccountManagerDialog() {
        final LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        final float d = getResources().getDisplayMetrics().density;
        int pad = Math.round(20 * d);
        box.setPadding(pad, Math.round(8 * d), pad, 0);
        final ScrollView scroll = new ScrollView(this);
        scroll.addView(box);
        final AlertDialog dlg = new AlertDialog.Builder(this)
                .setTitle(R.string.account_manager_title)
                .setView(scroll)
                .setPositiveButton(R.string.account_add, null)
                .setNegativeButton(R.string.account_close, null)
                .create();
        dlg.show();
        // "添加账号" keeps the manager open so the user can keep managing after cancel.
        dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showAddAccountDialog(); }
        });
        rebuildAccountManagerRows(box, dlg);
        HostLog.event(this, "account_manager_open", HostLog.json("accounts", allAccountsList.size()));
    }

    private void showAddAccountDialog() {
        final EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setText(suggestedNewAlias());
        input.selectAll();
        final float d = getResources().getDisplayMetrics().density;
        FrameLayout wrap = new FrameLayout(this);
        int pad = Math.round(20 * d);
        wrap.setPadding(pad, Math.round(4 * d), pad, 0);
        wrap.addView(input);
        new AlertDialog.Builder(this)
                .setTitle(R.string.account_add_title)
                .setMessage(R.string.account_add_hint)
                .setView(wrap)
                .setPositiveButton(R.string.account_add_confirm, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        String alias = input.getText().toString().trim();
                        if (alias.isEmpty()) {
                            showMessageDialog(getString(R.string.account_add_title), getString(R.string.account_add_hint));
                            return;
                        }
                        for (JSONObject a : allAccountsList) {
                            if (alias.equals(a.optString("alias", ""))) {
                                showMessageDialog(getString(R.string.account_add_title),
                                        getString(R.string.account_add_exists_fmt, alias));
                                return;
                            }
                        }
                        try {
                            JSONObject payload = new JSONObject();
                            payload.put("platform", "douyin");
                            payload.put("alias", alias);
                            JSONObject env = new JSONObject(CoreBridge.call("publish.validate_alias", payload.toString()));
                            if (!env.optBoolean("ok", false)) {
                                showMessageDialog(getString(R.string.account_add_title), errorText(env));
                                return;
                            }
                        } catch (Throwable t) {
                            showMessageDialog(getString(R.string.account_add_title), String.valueOf(t));
                            return;
                        }
                        HostLog.event(MainActivity.this, "account_add_launch", HostLog.json("alias", alias));
                        launchLoginFlowWithAlias(alias);
                    }
                })
                .setNegativeButton(R.string.account_add_cancel, null)
                .show();
    }

    private void rebuildAccountManagerRows(final LinearLayout box, final AlertDialog dlg) {
        box.removeAllViews();
        final float d = getResources().getDisplayMetrics().density;
        int valid = 0;
        for (JSONObject a : allAccountsList) {
            if ("valid".equals(a.optString("status", ""))) valid++;
        }
        TextView summary = new TextView(this);
        summary.setText(getString(R.string.account_manager_summary_fmt, allAccountsList.size(), valid));
        summary.setTextColor(color(R.color.text_secondary));
        summary.setPadding(0, 0, 0, Math.round(8 * d));
        box.addView(summary);
        if (allAccountsList.isEmpty()) {
            TextView empty = new TextView(this);
            empty.setText(R.string.account_manager_empty);
            empty.setLineSpacing(0f, 1.2f);
            empty.setPadding(0, Math.round(8 * d), 0, Math.round(8 * d));
            box.addView(empty);
            return;
        }
        for (final JSONObject a : allAccountsList) {
            final String alias = a.optString("alias", "");
            final String status = a.optString("status", "unknown");
            String platform = ScheduleStore.platformName(a.optString("platform", ""));
            TextView title = new TextView(this, null, 0, R.style.Text_RowTitle);
            title.setText(getString(R.string.account_row_fmt, alias, platform) + " · " + accountStatusLabel(status));
            if ("expired".equals(status) || "error".equals(status)) title.setTextColor(color(R.color.danger));
            title.setPadding(0, Math.round(8 * d), 0, 0);
            box.addView(title);

            String msg = a.optString("status_message", "");
            String checked = a.optString("last_checked", "");
            if (!msg.isEmpty() || !checked.isEmpty()) {
                TextView meta = new TextView(this, null, 0, R.style.Text_Caption);
                StringBuilder mb = new StringBuilder();
                if (!msg.isEmpty()) mb.append(msg);
                if (!checked.isEmpty()) {
                    if (mb.length() > 0) mb.append(" · ");
                    mb.append("上次检查 ").append(checked);
                }
                meta.setText(mb.toString());
                box.addView(meta);
            }

            LinearLayout actions = new LinearLayout(this);
            actions.setOrientation(LinearLayout.HORIZONTAL);
            LinearLayout.LayoutParams alp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            alp.topMargin = Math.round(6 * d);
            actions.setLayoutParams(alp);

            Button check = new Button(this, null, 0, R.style.Widget_SecondaryButton);
            check.setText(R.string.action_account_check);
            check.setAllCaps(false);
            check.setMinimumHeight(Math.round(48 * d));
            check.setMinHeight(Math.round(48 * d));
            check.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { dlg.dismiss(); launchCheckFlow(alias); }
            });
            LinearLayout.LayoutParams b1 = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            check.setLayoutParams(b1);
            actions.addView(check);

            Button relogin = new Button(this, null, 0, R.style.Widget_SecondaryButton);
            relogin.setText(R.string.action_account_relogin);
            relogin.setAllCaps(false);
            relogin.setMinimumHeight(Math.round(48 * d));
            relogin.setMinHeight(Math.round(48 * d));
            LinearLayout.LayoutParams b2 = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            b2.leftMargin = Math.round(8 * d);
            relogin.setLayoutParams(b2);
            relogin.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { dlg.dismiss(); launchLoginFlowWithAlias(alias); }
            });
            actions.addView(relogin);

            Button del = new Button(this, null, 0, R.style.Widget_SecondaryButton);
            del.setText(R.string.action_account_delete);
            del.setAllCaps(false);
            del.setTextColor(color(R.color.danger));
            del.setMinimumHeight(Math.round(48 * d));
            del.setMinHeight(Math.round(48 * d));
            LinearLayout.LayoutParams b3 = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
            b3.leftMargin = Math.round(8 * d);
            del.setLayoutParams(b3);
            del.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { confirmDeleteAccount(a, box, dlg); }
            });
            actions.addView(del);
            box.addView(actions);

            View divider = new View(this);
            LinearLayout.LayoutParams dlp = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, Math.max(1, Math.round(d)));
            dlp.topMargin = Math.round(8 * d);
            divider.setLayoutParams(dlp);
            divider.setBackgroundColor(color(R.color.divider));
            box.addView(divider);
        }
    }

    private void confirmDeleteAccount(final JSONObject a, final LinearLayout box, final AlertDialog dlg) {
        final String alias = a.optString("alias", "");
        new AlertDialog.Builder(this)
                .setTitle(R.string.account_delete_title)
                .setMessage(getString(R.string.account_delete_msg_fmt, alias))
                .setPositiveButton(R.string.account_delete_confirm, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        deleteAccount(a, box, dlg);
                    }
                })
                .setNegativeButton(R.string.account_delete_cancel, null)
                .show();
    }

    /** Deletes one account record via shared core; returns true on success. */
    private boolean deleteAccount(JSONObject a, LinearLayout box, AlertDialog dlg) {
        String id = a.optString("id", "");
        String alias = a.optString("alias", "");
        try {
            JSONObject payload = new JSONObject();
            payload.put("data_dir", hostDataDir().getAbsolutePath());
            payload.put("account_id", id);
            JSONObject env = new JSONObject(CoreBridge.call("publish.remove_account", payload.toString()));
            if (!env.optBoolean("ok", false)) {
                showMessageDialog(getString(R.string.account_delete_title), errorText(env));
                return false;
            }
        } catch (Throwable t) {
            showMessageDialog(getString(R.string.account_delete_title), String.valueOf(t));
            return false;
        }
        HostLog.event(this, "account_deleted", HostLog.json("account_id", id, "alias", alias));
        append(getString(R.string.account_deleted_fmt, alias) + "\n");
        SharedPreferences sp = getSharedPreferences(PREFS_PUBLISH, MODE_PRIVATE);
        if (id.equals(sp.getString(KEY_SELECTED_ACCOUNT, ""))) sp.edit().remove(KEY_SELECTED_ACCOUNT).apply();
        for (int i = 0; i < allAccountsList.size(); i++) {
            if (id.equals(allAccountsList.get(i).optString("id", ""))) { allAccountsList.remove(i); break; }
        }
        for (int i = 0; i < validAccountsList.size(); i++) {
            if (id.equals(validAccountsList.get(i).optString("id", ""))) { validAccountsList.remove(i); break; }
        }
        if (selectedAccount != null && id.equals(selectedAccount.optString("id", ""))) selectedAccount = null;
        refreshHostSection();
        if (box != null && dlg != null && dlg.isShowing()) rebuildAccountManagerRows(box, dlg);
        renderState();
        return true;
    }

    // ------------------------------------------------- scheduled publish (issue #25)

    private void setQuickSchedule(String which) {
        Calendar c = Calendar.getInstance(TimeZone.getDefault());
        c.setTimeInMillis(DebugClock.nowMs(this));
        if ("tonight".equals(which)) {
            c.set(Calendar.HOUR_OF_DAY, 20);
            c.set(Calendar.MINUTE, 0);
            c.set(Calendar.SECOND, 0);
            c.set(Calendar.MILLISECOND, 0);
        } else {
            c.add(Calendar.DAY_OF_MONTH, 1);
            c.set(Calendar.HOUR_OF_DAY, 8);
            c.set(Calendar.MINUTE, 0);
            c.set(Calendar.SECOND, 0);
            c.set(Calendar.MILLISECOND, 0);
        }
        String value = DebugClock.format(this, c.getTimeInMillis(), "yyyy-MM-dd HH:mm");
        schedulePanelOpen = true;
        setScheduleValue(value, "quick_" + which);
    }

    /** System DatePicker + TimePicker (minute precision); picking ends in the same setScheduleValue path. */
    private void openSchedulePicker() {
        long base = DebugClock.nowMs(this) + 2 * 3600_000L;
        if (!scheduleValue.isEmpty()) {
            long parsed = DebugClock.parseLocalMs(scheduleValue);
            if (parsed > 0) base = parsed;
        }
        Calendar c = Calendar.getInstance(TimeZone.getDefault());
        c.setTimeInMillis(base);
        final int hour = c.get(Calendar.HOUR_OF_DAY);
        final int minute = c.get(Calendar.MINUTE);
        HostLog.event(this, "schedule_picker_open", HostLog.json("source", "system_picker"));
        DatePickerDialog datePicker = new DatePickerDialog(this, new DatePickerDialog.OnDateSetListener() {
            @Override public void onDateSet(android.widget.DatePicker view, final int year, final int month, final int day) {
                TimePickerDialog timePicker = new TimePickerDialog(MainActivity.this, new TimePickerDialog.OnTimeSetListener() {
                    @Override public void onTimeSet(android.widget.TimePicker view, int hourOfDay, int minuteOfHour) {
                        String value = String.format(Locale.US, "%04d-%02d-%02d %02d:%02d",
                                year, month + 1, day, hourOfDay, minuteOfHour);
                        schedulePanelOpen = true;
                        setScheduleValue(value, "system_picker");
                    }
                }, hour, minute, true);
                timePicker.show();
            }
        }, c.get(Calendar.YEAR), c.get(Calendar.MONTH), c.get(Calendar.DAY_OF_MONTH));
        datePicker.show();
    }

    /** Local `YYYY-MM-DD HH:MM` value → core `publish.validate_schedule` (2h～14d, earliest/latest hint). */
    private void setScheduleValue(String value, String source) {
        scheduleValue = value == null ? "" : value.trim();
        scheduleNormalized = "";
        scheduleError = "";
        if (scheduleValue.isEmpty()) {
            renderState();
            return;
        }
        String platform = selectedAccount != null ? selectedAccount.optString("platform", "douyin") : "douyin";
        JSONObject payload = new JSONObject();
        try {
            payload.put("platform", platform);
            payload.put("value", scheduleValue);
            payload.put("now", DebugClock.nowIso(this));
        } catch (Throwable ignored) {
        }
        JSONObject env = parseEnvelope(CoreBridge.call("publish.validate_schedule", payload.toString()));
        if (env.optBoolean("ok", false)) {
            scheduleNormalized = env.optString("result", "");
            HostLog.event(this, "schedule_validated", HostLog.json(
                    "source", source, "value", scheduleValue, "normalized", scheduleNormalized));
        } else {
            JSONObject err = env.optJSONObject("error");
            String msg = err == null ? "定时时间不可用" : err.optString("message", "定时时间不可用");
            String hint = err == null ? "" : err.optString("hint", "");
            scheduleError = hint.isEmpty() ? msg : msg + " " + hint;
            HostLog.event(this, "schedule_invalid", HostLog.json(
                    "source", source, "value", scheduleValue, "error", scheduleError));
            append("定时时间不可用：" + scheduleError + "\n");
        }
        Log.i(TAG, "schedule_value source=" + source + " value=" + scheduleValue
                + " normalized=" + scheduleNormalized + " error=" + scheduleError);
        renderState();
    }

    /** Create the queued scheduled publish task in the shared core, then arm the alarm. */
    private void confirmScheduledPublish() {
        setStep(3);
        schedulePanelOpen = true;
        if (latestOutput == null) {
            scheduleError = "还没有可发布的成片：先去第 1 步混剪一条。";
            renderState();
            return;
        }
        if (selectedAccount == null) {
            scheduleError = validAccountsList.size() > 1
                    ? "请先选择要发布的账号。"
                    : "还没有可用账号：请先完成抖音登录。";
            renderState();
            return;
        }
        if (scheduleNormalized.isEmpty()) {
            if (scheduleError.isEmpty()) scheduleError = "请先选择定时时间。";
            renderState();
            return;
        }
        JSONObject payload = new JSONObject();
        try {
            payload.put("data_dir", hostDataDir().getAbsolutePath());
            payload.put("platform", selectedAccount.optString("platform", "douyin"));
            payload.put("alias", selectedAccount.optString("alias", ""));
            payload.put("video_task_id", latestOutput.optString("task_id", ""));
            payload.put("video_index", latestOutput.optInt("index", 1));
            payload.put("video_path", latestOutput.optString("path", ""));
            payload.put("title", "MixFleet 安卓端发布测试");
            payload.put("desc", "通过 Android 前台任务宿主发布");
            payload.put("tags", "安卓,测试");
            payload.put("schedule", scheduleNormalized);
            payload.put("now", DebugClock.nowIso(this));
            payload.put("tz_offset_minutes", DebugClock.tzOffsetMinutes(this));
        } catch (Throwable ignored) {
        }
        JSONObject env = parseEnvelope(CoreBridge.call("publish.create_task", payload.toString()));
        if (env.optBoolean("ok", false)) {
            JSONObject result = env.optJSONObject("result");
            String taskId = result != null ? result.optString("task_id", "") : "";
            HostLog.event(this, "schedule_created", HostLog.json(
                    "task_id", taskId, "schedule", scheduleNormalized,
                    "alias", selectedAccount.optString("alias", ""),
                    "video", latestOutput.optString("name", "")));
            append("已创建定时发布：" + scheduleNormalized + " · " + selectedAccount.optString("alias", "")
                    + " · " + latestOutput.optString("name", "") + "（" + taskId + "）\n");
            schedulePanelOpen = false;
            scheduleValue = "";
            scheduleNormalized = "";
            scheduleError = "";
            ScheduleScheduler.sync(this, "schedule_created");
            refreshHostSection();
        } else {
            JSONObject err = env.optJSONObject("error");
            String msg = err == null ? "创建定时发布失败" : err.optString("message", "创建定时发布失败");
            String hint = err == null ? "" : err.optString("hint", "");
            scheduleError = hint.isEmpty() ? msg : msg + " " + hint;
            HostLog.event(this, "schedule_create_failed", HostLog.json("error", scheduleError));
            append("创建定时发布失败：" + scheduleError + "\n");
            renderState();
        }
    }

    private void cancelPending(String taskId, String caller) {
        if (taskId == null || taskId.isEmpty()) return;
        JSONObject payload = new JSONObject();
        try {
            payload.put("data_dir", hostDataDir().getAbsolutePath());
            payload.put("task_id", taskId);
        } catch (Throwable ignored) {
        }
        JSONObject env = parseEnvelope(CoreBridge.call("publish.cancel_task", payload.toString()));
        if (env.optBoolean("ok", false)) {
            HostLog.event(this, "schedule_cancelled", HostLog.json("task_id", taskId, "caller", caller));
            append("已取消待发布任务：" + taskId + "\n");
            ScheduleNotifier.cancelDue(this, taskId);
            ScheduleScheduler.sync(this, "schedule_cancelled");
            refreshHostSection();
        } else {
            JSONObject err = env.optJSONObject("error");
            String msg = err == null ? "取消失败" : err.optString("message", "取消失败");
            HostLog.event(this, "schedule_cancel_failed", HostLog.json("task_id", taskId, "error", msg));
            append("取消失败：" + msg + "\n");
        }
    }

    /** Launch/`onNewIntent` UI extras (issue #25): test clock, account selection, schedule panel prefill, system picker. */
    private void applyUiExtras(Intent intent) {
        if (intent == null) return;
        boolean clockChanged = false;
        String clockNow = intent.getStringExtra("clock_now_local");
        if (clockNow != null && !clockNow.trim().isEmpty()) {
            long at = DebugClock.setLocalNow(this, clockNow.trim());
            HostLog.event(this, "debug_clock_set", HostLog.json("now_local", clockNow.trim(), "now_ms", at));
            append("测试时钟：" + DebugClock.nowLocal(this) + "\n");
            clockChanged = true;
        }
        if (intent.getBooleanExtra("clock_reset", false)) {
            DebugClock.reset(this);
            HostLog.event(this, "debug_clock_reset", HostLog.json("now_local", DebugClock.nowLocal(this)));
            append("测试时钟已重置为系统时间\n");
            clockChanged = true;
        }
        if (clockChanged) {
            refreshHostSection();
            ScheduleScheduler.sync(this, "debug_clock");
        }
        String uiAccount = intent.getStringExtra("ui_account");
        if (uiAccount != null && !uiAccount.trim().isEmpty()) {
            refreshHostSection();
            selectAccountByAlias(uiAccount.trim(), "ui_extra");
        }
        if (intent.getBooleanExtra("ui_schedule_panel", false)) {
            schedulePanelOpen = true;
            renderState();
        }
        String uiSchedule = intent.getStringExtra("ui_schedule_value");
        if (uiSchedule != null && !uiSchedule.trim().isEmpty()) {
            schedulePanelOpen = true;
            setScheduleValue(uiSchedule.trim(), "ui_extra");
        }
        if (intent.getBooleanExtra("ui_open_picker", false)) {
            ui.postDelayed(this::openSchedulePicker, 900);
        }
    }

    private void onMixPrimary() {
        if (slicing) {
            CoreBridge.cancelRender(true);
            append("已请求取消渲染…\n");
            return;
        }
        if (hostRunning && "mix".equals(hostKind)) {
            TaskHostService.sendCancel(this);
            append("已发送取消请求（与通知栏取消动作同一路径）\n");
            return;
        }
        // Issue #24: the only UI path into rendering is the validated manifest.
        startManifestMix("ui_button");
    }

    private void onPublishPrimary() {
        if (hostRunning && "publish".equals(hostKind)) {
            TaskHostService.sendCancel(this);
            append("已发送取消请求（与通知栏取消动作同一路径）\n");
            return;
        }
        startHostPublishFromUi();
    }

    // ------------------------------------------------------------------ foreground task host (issue #12)

    private boolean notifGranted() {
        return "granted".equals(HostLog.notificationPermission(this));
    }

    private void onNotifButton() {
        if (notifGranted()) {
            openNotificationSettings();
            return;
        }
        if (Build.VERSION.SDK_INT >= 33) {
            SharedPreferences prefs = getSharedPreferences(PREFS_HOST, MODE_PRIVATE);
            boolean askedBefore = prefs.getBoolean("notif_asked", false);
            boolean rationale = shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS);
            if (!askedBefore || rationale) {
                prefs.edit().putBoolean("notif_asked", true).apply();
                HostLog.event(this, "notif_permission_request", HostLog.json("asked_before", askedBefore, "rationale", rationale));
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_NOTIF);
            } else {
                // Permanently denied: system dialog no longer shows; guide to settings.
                openNotificationSettings();
            }
        } else {
            openNotificationSettings();
        }
    }

    private void openNotificationSettings() {
        try {
            Intent i = new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
            i.putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName());
            startActivity(i);
        } catch (Throwable t) {
            try {
                Intent i = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName()));
                startActivity(i);
            } catch (Throwable ignored) {
                append("无法打开通知设置：" + t + "\n");
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQUEST_NOTIF) {
            boolean granted = grantResults.length > 0 && grantResults[0] == PackageManager.PERMISSION_GRANTED;
            HostLog.event(this, "notif_permission_result", HostLog.json(
                    "granted", granted, "state", HostLog.notificationPermission(this)));
            append("通知权限申请结果：" + (granted ? "已授权" : "被拒绝（后台任务仍会运行，但通知不可见）") + "\n");
            refreshHostSection();
        }
    }

    private File hostDataDir() {
        return new File(getExternalFilesDir(null), "data");
    }

    private File hostExtRoot() {
        return getExternalFilesDir(null);
    }

    private void refreshHostSection() {
        runOnUiThread(() -> {
            if (notifGuide == null) return;
            boolean granted = notifGranted();
            notifGuide.setText(granted ? getString(R.string.notif_granted) : getString(R.string.notif_denied));
            notifButton.setText(granted ? R.string.action_open_notif_settings : R.string.action_grant_notif);
            if (hostStatus == null) return;
            hostRunning = TaskHostService.isRunning();
            hostKind = hostRunning ? String.valueOf(TaskHostService.activeKind()) : "";
            hostId = hostRunning ? String.valueOf(TaskHostService.activeId()) : "";
            StringBuilder sb = new StringBuilder();
            sb.append("任务宿主：").append(hostRunning
                    ? "运行中（" + hostKind + " " + hostId + "）" : "空闲").append("\n");
            try {
                JSONObject obj = new JSONObject(CoreBridge.tasksStatus(hostDataDir().getAbsolutePath()));
                if (obj.optBoolean("ok", false)) {
                    JSONObject r = obj.getJSONObject("result");
                    JSONArray mixTasks = r.optJSONArray("mix_tasks");
                    JSONArray pubTasks = r.optJSONArray("publish_tasks");
                    JSONArray resumable = r.optJSONArray("resumable");
                    JSONArray manual = r.optJSONArray("manual_confirm");
                    hostMixCount = mixTasks != null ? mixTasks.length() : 0;
                    hostPubCount = pubTasks != null ? pubTasks.length() : 0;
                    hostResumable = resumable != null ? resumable.length() : 0;
                    manualCount = manual != null ? manual.length() : 0;
                    manualSummary = "";
                    // Issue #25: derive the publish card from the shared overview.
                    overviewCache = r;
                    latestOutput = ScheduleStore.latestOutput(r);
                    validAccountsList.clear();
                    validAccountsList.addAll(ScheduleStore.validAccounts(r));
                    allAccountsList.clear();
                    allAccountsList.addAll(ScheduleStore.allAccounts(r));
                    String savedAccountId = getSharedPreferences(PREFS_PUBLISH, MODE_PRIVATE)
                            .getString(KEY_SELECTED_ACCOUNT, "");
                    selectedAccount = null;
                    for (JSONObject a : validAccountsList) {
                        if (a.optString("id", "").equals(savedAccountId)) selectedAccount = a;
                    }
                    if (validAccountsList.size() == 1) selectedAccount = validAccountsList.get(0);
                    pendingEntries.clear();
                    pendingEntries.addAll(ScheduleStore.pendingScheduled(r));
                    sb.append("混剪任务 ").append(hostMixCount).append(" 个 · 发布任务 ").append(hostPubCount).append(" 个");
                    if (hostResumable > 0) sb.append(" · 待恢复 ").append(hostResumable);
                    sb.append("\n");
                    if (manualCount > 0) {
                        StringBuilder ms = new StringBuilder();
                        sb.append("待人工确认（结果未知，不自动重发）：");
                        for (int k = 0; k < manualCount; k++) {
                            JSONObject m = manual.optJSONObject(k);
                            if (m != null) {
                                String pair = m.optString("task_id") + "/" + m.optString("receipt_id");
                                sb.append(pair).append(" ");
                                if (ms.length() > 0) ms.append("、");
                                ms.append(pair);
                            }
                        }
                        manualSummary = ms.toString();
                        sb.append("\n");
                    }
                } else {
                    manualCount = 0;
                    manualSummary = "";
                    overviewCache = null;
                    latestOutput = null;
                    validAccountsList.clear();
                    allAccountsList.clear();
                    selectedAccount = null;
                    pendingEntries.clear();
                    sb.append("任务状态读取失败\n");
                }
            } catch (Throwable t) {
                manualCount = 0;
                manualSummary = "";
                overviewCache = null;
                latestOutput = null;
                validAccountsList.clear();
                allAccountsList.clear();
                selectedAccount = null;
                pendingEntries.clear();
                sb.append("任务状态读取异常：").append(t).append("\n");
            }
            hostStatus.setText(sb.toString());
            renderState();
            ui.removeCallbacks(hostPollTick);
            if (hostRunning) ui.postDelayed(hostPollTick, 1000);
        });
    }

    // ------------------------------------------------- manifest checklist (issue #24)

    private String roleLabel(String role) {
        switch (role) {
            case "hook": return "钩子";
            case "body": return "正文";
            case "ending": return "结尾";
            case "bgm": return "配乐";
            default: return role;
        }
    }

    private String ffprobePath() {
        String nativeDir = getApplicationInfo().nativeLibraryDir;
        String ffprobe = nativeDir + "/libffprobe_exec.so";
        if (getIntent() != null && getIntent().getStringExtra("ffprobe") != null) ffprobe = getIntent().getStringExtra("ffprobe");
        return ffprobe;
    }

    private String fmtDuration(double seconds) {
        return String.format(Locale.US, "%.1f", Math.max(0.0, seconds));
    }

    private String joinNames(List<String> names) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < names.size(); i++) {
            if (i > 0) sb.append("、");
            sb.append(names.get(i));
        }
        return sb.toString();
    }

    private String readTextFile(File f) throws java.io.IOException {
        try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
            java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[1 << 14];
            int n;
            while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
            return new String(bos.toByteArray(), "UTF-8");
        }
    }

    private void slotsClear() {
        synchronized (slots) {
            List<String> keys = new ArrayList<>();
            java.util.Iterator<String> it = slots.keys();
            while (it.hasNext()) keys.add(it.next());
            for (String k : keys) slots.remove(k);
        }
    }

    private JSONArray manifestMaterials() {
        JSONArray arr = new JSONArray();
        for (String role : new String[]{"hook", "body", "ending"}) {
            synchronized (slots) {
                JSONObject s = slots.optJSONObject(role);
                if (s == null) continue;
                String path = s.optString("path", "");
                if (path.isEmpty()) continue;
                try {
                    JSONObject m = new JSONObject();
                    m.put("role", role);
                    m.put("file", path);
                    arr.put(m);
                } catch (Throwable ignored) {
                }
            }
        }
        return arr;
    }

    private int manifestVideoCount() {
        int n = 0;
        for (String role : new String[]{"hook", "body", "ending"}) {
            JSONObject s = slots.optJSONObject(role);
            if (s != null && !s.optString("path", "").isEmpty()) n++;
        }
        return n;
    }

    private JSONObject manifestPayload() {
        JSONObject payload = new JSONObject();
        try {
            payload.put("materials", manifestMaterials());
            JSONObject bgm = slots.optJSONObject("bgm");
            if (bgm != null && !bgm.optString("path", "").isEmpty()) payload.put("bgm", bgm.optString("path"));
            payload.put("count", 1);
            payload.put("aspect", "9:16");
            payload.put("resolution", "480p");
            payload.put("transition", "none");
            payload.put("title_mode", "none");
            payload.put("name_prefix", "slice");
        } catch (Throwable ignored) {
        }
        return payload;
    }

    /** Validation lives in the shared core (plan.contract): missing body / over quota / bad file. */
    private void revalidateManifest() {
        manifestValid = false;
        manifestError = "";
        manifestSummary = "";
        if (manifestOverQuota > 0) {
            manifestError = "视频最多选 3 个（钩子、正文、结尾各 1 个）。 请先移除多余的视频再开始混剪。";
            Log.i(TAG, "manifest_revalidated valid=false over_quota=" + manifestOverQuota + " error=" + manifestError);
            return;
        }
        int videos = manifestVideoCount();
        boolean hasBgm = slots.optJSONObject("bgm") != null && !slots.optJSONObject("bgm").optString("path", "").isEmpty();
        if (videos == 0 && !hasBgm) {
            manifestError = getString(R.string.manifest_hint_empty);
            Log.i(TAG, "manifest_revalidated valid=false error=" + manifestError);
            return;
        }
        JSONObject env = parseEnvelope(CoreBridge.call("plan.contract", manifestPayload().toString()));
        if (env.optBoolean("ok", false)) {
            manifestValid = true;
            manifestSummary = getString(R.string.manifest_hint_ready_fmt, videos,
                    hasBgm ? getString(R.string.manifest_hint_bgm_suffix) : getString(R.string.manifest_hint_no_bgm));
        } else {
            JSONObject err = env.optJSONObject("error");
            String msg = err == null ? "清单校验失败" : err.optString("message", "清单校验失败");
            String hint = err == null ? "" : err.optString("hint", "");
            manifestError = hint.isEmpty() ? msg : msg + " " + hint;
        }
        Log.i(TAG, "manifest_revalidated valid=" + manifestValid + " error=" + manifestError + " summary=" + manifestSummary);
    }

    private void renderManifestState() {
        if (slotInfo[0] == null || btnStartMix == null) return;
        for (int i = 0; i < ROLES.length; i++) {
            String role = ROLES[i];
            JSONObject slot;
            synchronized (slots) { slot = slots.optJSONObject(role); }
            boolean set = slot != null && !slot.optString("path", "").isEmpty();
            boolean optional = !"body".equals(role);
            if (set) {
                String name = slot.optString("name", new File(slot.optString("path")).getName());
                double dur = slot.optDouble("duration", 0.0);
                boolean hasAudio = slot.optBoolean("has_audio", false);
                String meta;
                if ("bgm".equals(role)) {
                    meta = getString(R.string.slot_meta_audio_fmt, fmtDuration(dur));
                } else {
                    meta = getString(R.string.slot_meta_video_fmt, fmtDuration(dur),
                            getString(hasAudio ? R.string.audio_has : R.string.audio_none));
                }
                slotInfo[i].setText(name + "\n" + meta);
                slotInfo[i].setTextColor(color(R.color.text_primary));
                slotPick[i].setText(R.string.action_slot_replace);
                slotRemove[i].setVisibility(View.VISIBLE);
            } else {
                slotInfo[i].setText(optional ? R.string.slot_empty_optional : R.string.slot_empty_required);
                slotInfo[i].setTextColor(color(R.color.text_secondary));
                slotPick[i].setText(R.string.action_slot_pick);
                slotRemove[i].setVisibility(View.GONE);
            }
        }
        boolean busy = (hostRunning && "mix".equals(hostKind))
                || (TaskHostService.isRunning() && "mix".equals(TaskHostService.activeKind()));
        boolean canStart = manifestValid && !busy;
        btnStartMix.setEnabled(canStart);
        btnStartMix.setAlpha(canStart ? 1f : 0.38f);
        if (manifestValid && manifestNotice.isEmpty()) {
            manifestHint.setText(manifestSummary);
            manifestHint.setTextColor(color(R.color.ok));
        } else if (manifestValid) {
            manifestHint.setText(manifestNotice);
            manifestHint.setTextColor(color(R.color.danger));
        } else {
            manifestHint.setText(manifestError.isEmpty() ? getString(R.string.manifest_hint_empty) : manifestError);
            manifestHint.setTextColor(color(R.color.danger));
        }
    }

    private void saveManifest() {
        String json;
        synchronized (slots) { json = slots.toString(); }
        getSharedPreferences(PREFS_MANIFEST, MODE_PRIVATE).edit().putString(KEY_SLOTS, json).apply();
        Log.i(TAG, "manifest_saved=" + json);
    }

    private void loadManifestFromPrefs() {
        slotsClear();
        SharedPreferences prefs = getSharedPreferences(PREFS_MANIFEST, MODE_PRIVATE);
        String raw = prefs.getString(KEY_SLOTS, "");
        if (raw == null || raw.isEmpty()) return;
        try {
            JSONObject saved = new JSONObject(raw);
            List<String> dropped = new ArrayList<>();
            for (String role : ROLES) {
                JSONObject s = saved.optJSONObject(role);
                if (s == null) continue;
                String path = s.optString("path", "");
                File f = new File(path);
                if (path.isEmpty() || !f.isFile() || f.length() <= 0) {
                    dropped.add(s.optString("name", path));
                    continue;
                }
                synchronized (slots) { slots.put(role, s); }
            }
            Log.i(TAG, "manifest_restored slots=" + slots.length() + " dropped=" + dropped.size() + " raw=" + raw);
            if (!dropped.isEmpty()) {
                manifestNotice = "已移除失效素材：" + joinNames(dropped) + "（文件不见了，请重新选择）";
                saveManifest();
            }
        } catch (Throwable t) {
            Log.w(TAG, "manifest_restore_failed", t);
            slotsClear();
        }
    }

    private void removeSlot(final String role) {
        JSONObject prev;
        synchronized (slots) {
            prev = slots.optJSONObject(role);
            slots.remove(role);
        }
        if (prev == null) return;
        String path = prev.optString("path", "");
        String name = prev.optString("name", new File(path).getName());
        try {
            File f = new File(path);
            File pickedRoot = new File(getExternalFilesDir(null), "picked");
            if (f.isFile() && f.getCanonicalPath().startsWith(pickedRoot.getCanonicalPath())) {
                // Only the app's own copied file is deleted; never the user's original.
                if (f.delete()) Log.i(TAG, "manifest_removed_file=" + path);
            }
        } catch (Throwable ignored) {
        }
        manifestNotice = "";
        manifestOverQuota = 0;
        append("已从清单移除「" + roleLabel(role) + "」：" + name + "\n");
        Log.i(TAG, "manifest_slot_removed role=" + role + " name=" + name);
        saveManifest();
        revalidateManifest();
        renderManifestState();
    }

    private void probeAndSetSlot(final String role, final File file,
                                 final java.util.concurrent.atomic.AtomicInteger remaining,
                                 final Runnable onAllDone) {
        final String ffprobe = ffprobePath();
        new Thread(() -> {
            try {
                if (!file.isFile() || file.length() <= 0) {
                    manifestNotice = "「" + roleLabel(role) + "」文件不存在或为空：" + file.getName();
                    append(manifestNotice + "\n");
                } else {
                    JSONObject env = new JSONObject(CoreBridge.mediaProbe(ffprobe, file.getAbsolutePath(), role));
                    if (env.optBoolean("ok", false)) {
                        JSONObject info = env.getJSONObject("result");
                        JSONObject slot = new JSONObject();
                        slot.put("path", file.getAbsolutePath());
                        slot.put("name", file.getName());
                        slot.put("duration", info.optDouble("duration", 0.0));
                        slot.put("has_audio", info.optBoolean("has_audio", false));
                        synchronized (slots) { slots.put(role, slot); }
                        manifestNotice = "";
                        boolean hasAudio = info.optBoolean("has_audio", false);
                        append("已加入清单「" + roleLabel(role) + "」：" + file.getName()
                                + " · 时长 " + fmtDuration(info.optDouble("duration", 0.0)) + " 秒 · "
                                + getString(hasAudio ? R.string.audio_has : R.string.audio_none) + "\n");
                        Log.i(TAG, "manifest_slot_set role=" + role + " file=" + file.getAbsolutePath()
                                + " duration=" + info.optDouble("duration", 0.0) + " has_audio=" + hasAudio);
                    } else {
                        JSONObject err = env.optJSONObject("error");
                        String msg = err == null ? "无法读取素材" : err.optString("message", "无法读取素材");
                        String hint = err == null ? "" : err.optString("hint", "");
                        manifestNotice = "「" + roleLabel(role) + "」文件不可用：" + msg + (hint.isEmpty() ? "" : " " + hint);
                        append(manifestNotice + "\n");
                        Log.i(TAG, "manifest_slot_rejected role=" + role + " file=" + file.getAbsolutePath() + " error=" + manifestNotice);
                    }
                }
            } catch (Throwable t) {
                manifestNotice = "「" + roleLabel(role) + "」读取失败：" + t;
                append(manifestNotice + "\n");
                Log.w(TAG, "manifest_probe_failed", t);
            }
            if (remaining != null) {
                if (remaining.decrementAndGet() <= 0) {
                    ui.post(() -> {
                        saveManifest();
                        revalidateManifest();
                        renderManifestState();
                        if (onAllDone != null) onAllDone.run();
                    });
                }
            } else {
                ui.post(() -> {
                    saveManifest();
                    revalidateManifest();
                    renderManifestState();
                    if (onAllDone != null) onAllDone.run();
                });
            }
        }).start();
    }

    /**
     * adb verification seed: JSON array [{role, file}] or {materials:[...], bgm}.
     * Relative paths resolve against the app external files dir.
     */
    private void loadManifestFromFile(final String path, final boolean startAfter) {
        List<String[]> entries = new ArrayList<>();
        List<String> ignored = new ArrayList<>();
        try {
            String text = readTextFile(new File(path)).trim();
            JSONArray arr;
            JSONObject root = null;
            if (text.startsWith("[")) {
                arr = new JSONArray(text);
            } else {
                root = new JSONObject(text);
                arr = root.optJSONArray("materials");
            }
            if (arr != null) {
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject o = arr.optJSONObject(i);
                    if (o == null) continue;
                    String role = o.optString("role", "").trim().toLowerCase(Locale.ROOT);
                    String file = o.optString("file", o.optString("path", "")).trim();
                    if (file.isEmpty()) continue;
                    boolean known = false;
                    for (String r : ROLES) if (r.equals(role)) known = true;
                    if (!known) { ignored.add(role.isEmpty() ? "（空角色）" : role); continue; }
                    entries.add(new String[]{role, file});
                }
            }
            if (root != null) {
                String bgm = root.optString("bgm", "").trim();
                if (!bgm.isEmpty() && !"null".equals(bgm)) entries.add(new String[]{"bgm", bgm});
            }
        } catch (Throwable t) {
            manifestNotice = "清单文件读取失败：" + t;
            append(manifestNotice + "\n");
            Log.w(TAG, "manifest_file_failed path=" + path, t);
            ui.post(() -> { revalidateManifest(); renderManifestState(); });
            return;
        }
        slotsClear();
        manifestOverQuota = 0;
        int videoEntries = 0;
        for (String[] e : entries) if (!"bgm".equals(e[0])) videoEntries++;
        if (videoEntries > 3) manifestOverQuota = videoEntries - 3;
        manifestNotice = ignored.isEmpty() ? "" : "已忽略未知素材角色：" + joinNames(ignored);
        if (!ignored.isEmpty()) append(manifestNotice + "\n");
        Log.i(TAG, "manifest_file_loaded path=" + path + " entries=" + entries.size());
        if (entries.isEmpty()) {
            saveManifest();
            revalidateManifest();
            renderManifestState();
            if (startAfter) startManifestMix("host_action");
            return;
        }
        final java.util.concurrent.atomic.AtomicInteger remaining = new java.util.concurrent.atomic.AtomicInteger(entries.size());
        final Runnable done = startAfter ? () -> startManifestMix("host_action") : null;
        for (String[] e : entries) {
            File f = new File(e[1]);
            if (!f.isAbsolute()) f = new File(getExternalFilesDir(null), e[1]);
            probeAndSetSlot(e[0], f, remaining, done);
        }
    }

    /** The one path used by both the「开始混剪」button and adb host_action=run_manifest. */
    private void startManifestMix(String caller) {
        if (slicing || TaskHostService.isRunning()) {
            append("已有后台任务在运行，请先等待或取消。\n");
            return;
        }
        revalidateManifest();
        renderManifestState();
        if (!manifestValid) {
            append("清单还没就绪：" + manifestError + "\n");
            ui.post(this::refreshHostSection);
            return;
        }
        JSONObject manifest = new JSONObject();
        try {
            manifest.put("materials", manifestMaterials());
            JSONObject bgmSlot = slots.optJSONObject("bgm");
            if (bgmSlot != null && !bgmSlot.optString("path", "").isEmpty()) manifest.put("bgm", bgmSlot.optString("path"));
        } catch (Throwable t) {
            append("清单序列化失败：" + t + "\n");
            return;
        }
        boolean hasBgm = slots.optJSONObject("bgm") != null && !slots.optJSONObject("bgm").optString("path", "").isEmpty();
        HostLog.event(this, "ui_manifest_start", HostLog.json(
                "caller", caller, "videos", manifestVideoCount(), "bgm", hasBgm));
        append("开始混剪：清单 " + manifestVideoCount() + " 段视频" + (hasBgm ? " + 1 个配乐" : "（无配乐）") + "，提交前台任务宿主…\n");
        Log.i(TAG, "manifest_start caller=" + caller + " payload=" + manifest);
        setStep(2);
        Intent i = new Intent(this, TaskHostService.class).setAction(TaskHostService.ACTION_RUN_MIX)
                .putExtra("caller", caller)
                .putExtra("manifest_json", manifest.toString())
                .putExtra("name", "Android 真混剪");
        startHost(i);
    }

    /** Human-readable outcome of the latest manifest/host mix (mix_result.json). */
    private String lastHostMixLine(File latest) {
        try {
            File f = new File(new File(getExternalFilesDir(null), "task-host"), "mix_result.json");
            if (!f.isFile()) return null;
            JSONObject r = new JSONObject(readTextFile(f));
            JSONObject env = r.optJSONObject("core_envelope");
            if (env == null) return null;
            if (!env.optBoolean("ok", false)) {
                JSONObject e = env.optJSONObject("error");
                String msg = e == null ? "混剪失败" : e.optString("message", "混剪失败");
                return getString(R.string.page2_last_failed, "manifest", msg);
            }
            JSONObject res = env.optJSONObject("result");
            JSONObject run = res == null ? null : res.optJSONObject("run");
            String status = run == null ? "" : run.optString("status", "");
            JSONObject task = res == null ? null : res.optJSONObject("task");
            JSONArray items = task == null ? null : task.optJSONArray("items");
            JSONObject item = items != null && items.length() > 0 ? items.optJSONObject(0) : null;
            if ("completed".equals(status)) {
                String fn = item != null ? item.optString("filename", "") : "";
                if (fn.isEmpty() && latest != null) fn = latest.getName();
                return getString(R.string.page2_last_done, "刚刚", fn.isEmpty() ? "成片已生成" : fn);
            }
            if ("cancelled".equals(status)) return getString(R.string.page2_last_cancelled);
            String msg = item != null ? item.optString("error", "") : "";
            String hint = item != null ? item.optString("hint", "") : "";
            if (msg.isEmpty()) msg = "渲染没有完成";
            if (!hint.isEmpty()) msg = msg + "（" + hint + "）";
            return getString(R.string.page2_last_failed, "mix", msg);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private void startHostPublishFromUi() {
        startHostPublishFromUi("ui_button");
    }

    /** 立即发布: latest successful output + the device's real selected account (no hardcoded path / alias). */
    private void startHostPublishFromUi(String caller) {
        setStep(3);
        if (latestOutput == null) {
            append("还没有可发布的成片：先去第 1 步混剪一条。\n");
            HostLog.event(this, "ui_publish_now_blocked", HostLog.json("reason", "no_output", "caller", caller));
            renderState();
            return;
        }
        if (selectedAccount == null) {
            String reason = validAccountsList.size() > 1 ? "no_account_selected" : "no_valid_account";
            append("还没有可用账号：请先完成抖音登录。\n");
            HostLog.event(this, "ui_publish_now_blocked", HostLog.json("reason", reason, "caller", caller));
            renderState();
            return;
        }
        String platform = selectedAccount.optString("platform", "douyin");
        String alias = selectedAccount.optString("alias", "");
        String videoPath = latestOutput.optString("path", "");
        String videoTaskId = latestOutput.optString("task_id", "");
        int videoIndex = latestOutput.optInt("index", 1);
        HostLog.event(this, "ui_publish_now", HostLog.json(
                "caller", caller, "platform", platform, "alias", alias, "video", videoPath));
        append("立即发布：" + new File(videoPath).getName() + " · 账号 " + alias
                + "（" + ScheduleStore.platformName(platform) + "）\n");
        Intent i = new Intent(this, TaskHostService.class).setAction(TaskHostService.ACTION_RUN_PUBLISH)
                .putExtra("caller", caller)
                .putExtra("platform", platform)
                .putExtra("alias", alias)
                .putExtra("video_task_id", videoTaskId)
                .putExtra("video_index", videoIndex)
                .putExtra("video_path", videoPath);
        startHost(i);
    }

    private void startHostResume(String caller) {
        Intent i = new Intent(this, TaskHostService.class).setAction(TaskHostService.ACTION_RESUME)
                .putExtra("caller", caller);
        startHost(i);
    }

    private void startHost(Intent i) {
        try {
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(i); else startService(i);
            HostLog.event(this, "ui_host_request", HostLog.json(
                    "action", i.getAction(), "notif_permission", HostLog.notificationPermission(this)));
            append("已请求前台任务宿主：" + i.getAction() + "\n");
            ui.postDelayed(this::refreshHostSection, 300);
        } catch (Throwable t) {
            append("启动任务宿主失败：" + t + "\n");
            Log.e(TAG, "startHost_failed", t);
        }
    }

    private void maybeAutoResume() {
        if (TaskHostService.isRunning()) return;
        try {
            JSONObject obj = new JSONObject(CoreBridge.tasksStatus(hostDataDir().getAbsolutePath()));
            if (!obj.optBoolean("ok", false)) return;
            JSONArray resumable = obj.getJSONObject("result").optJSONArray("resumable");
            if (resumable != null && resumable.length() > 0) {
                append("检测到 " + resumable.length() + " 项中断任务，启动前台服务从任务日志续跑…\n");
                HostLog.event(this, "ui_auto_resume_detected", HostLog.json("resumable", resumable.length()));
                startHostResume("app_open_auto");
            }
        } catch (Throwable t) {
            Log.w(TAG, "auto_resume_check_failed", t);
        }
    }

    private void handleHostIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getStringExtra("host_action");
        if (action == null) return;
        if ("cancel".equals(action)) {
            TaskHostService.sendCancel(this);
            append("host_action=cancel 已发送取消请求（与通知取消动作同一路径）\n");
            refreshHostSection();
            return;
        }
        if ("resume".equals(action)) {
            startHostResume("host_action");
            return;
        }
        if ("status".equals(action)) {
            Log.i(TAG, "host_status " + hostStatus.getText().toString().replace('\n', ' '));
            return;
        }
        if ("run_mix".equals(action)) {
            setStep(2);
            Intent i = new Intent(this, TaskHostService.class).setAction(TaskHostService.ACTION_RUN_MIX).putExtra("caller", "host_action");
            copyHostExtras(intent, i);
            startHost(i);
            return;
        }
        if ("run_manifest".equals(action)) {
            // adb channel into the same manifest path as the「开始混剪」button:
            // --es host_action run_manifest [--es manifest_file <json>]
            String manifestFile = intent.getStringExtra("manifest_file");
            if (manifestFile == null || manifestFile.trim().isEmpty()) manifestFile = intent.getStringExtra("ui_manifest_file");
            if (manifestFile != null && !manifestFile.trim().isEmpty()) {
                loadManifestFromFile(manifestFile.trim(), true);
            } else {
                startManifestMix("host_action");
            }
            return;
        }
        if ("run_publish".equals(action)) {
            setStep(3);
            Intent i = new Intent(this, TaskHostService.class).setAction(TaskHostService.ACTION_RUN_PUBLISH).putExtra("caller", "host_action");
            copyHostExtras(intent, i);
            startHost(i);
            return;
        }
        // ---- issue #25 adb channels into the same code paths as the UI buttons
        if ("publish_now".equals(action)) {
            startHostPublishFromUi("host_action");
            return;
        }
        if ("schedule_open".equals(action)) {
            setStep(3);
            schedulePanelOpen = true;
            renderState();
            return;
        }
        if ("schedule_set".equals(action)) {
            setStep(3);
            schedulePanelOpen = true;
            setScheduleValue(opt(intent.getStringExtra("schedule_value"), ""), "host_action");
            return;
        }
        if ("account_open".equals(action)) {
            // Opens the account manager dialog (adb channel; same as「管理账号」/本机状态「发布账号」).
            setStep(3);
            refreshHostSection();
            renderState();
            ui.postDelayed(this::showAccountManagerDialog, 450);
            return;
        }
        if ("account_add_open".equals(action)) {
            // Opens the「添加账号（扫码登录）」alias dialog (same as 账号管理 →「添加账号」).
            setStep(3);
            renderState();
            ui.postDelayed(this::showAddAccountDialog, 350);
            return;
        }
        if ("account_validate_alias".equals(action)) {
            String alias = opt(intent.getStringExtra("alias"), "");
            try {
                JSONObject payload = new JSONObject();
                payload.put("platform", "douyin");
                payload.put("alias", alias);
                JSONObject env = new JSONObject(CoreBridge.call("publish.validate_alias", payload.toString()));
                HostLog.event(this, "account_alias_validated", HostLog.json(
                        "alias", alias, "ok", env.optBoolean("ok", false), "error", errorText(env)));
            } catch (Throwable t) {
                Log.w(TAG, "account_validate_alias_failed", t);
            }
            return;
        }
        if ("account_login".equals(action)) {
            String alias = opt(intent.getStringExtra("alias"), "").trim();
            if (alias.isEmpty()) alias = suggestedNewAlias();
            String mode = opt(intent.getStringExtra("login_mode"), "sms");
            launchLoginFlowWithAlias(alias, mode);
            return;
        }
        if ("account_check".equals(action)) {
            String alias = opt(intent.getStringExtra("alias"), "").trim();
            if (!alias.isEmpty()) launchCheckFlow(alias);
            return;
        }
        if ("account_delete".equals(action)) {
            String id = opt(intent.getStringExtra("account_id"), "");
            String alias = opt(intent.getStringExtra("alias"), "");
            JSONObject target = null;
            for (JSONObject a : allAccountsList) {
                boolean match = !id.isEmpty()
                        ? id.equals(a.optString("id", ""))
                        : (!alias.isEmpty() && alias.equals(a.optString("alias", "")));
                if (match) { target = a; break; }
            }
            if (target == null) {
                HostLog.event(this, "account_delete_result", HostLog.json("ok", false, "reason", "not_found", "account_id", id, "alias", alias));
                return;
            }
            boolean ok = deleteAccount(target, null, null);
            HostLog.event(this, "account_delete_result", HostLog.json("ok", ok,
                    "account_id", target.optString("id", ""), "alias", target.optString("alias", "")));
            return;
        }
        if ("schedule_quick".equals(action)) {
            setStep(3);
            setQuickSchedule(opt(intent.getStringExtra("which"), "tonight"));
            return;
        }
        if ("schedule_pick".equals(action)) {
            setStep(3);
            schedulePanelOpen = true;
            renderState();
            ui.postDelayed(this::openSchedulePicker, 500);
            return;
        }
        if ("schedule_confirm".equals(action)) {
            confirmScheduledPublish();
            return;
        }
        if ("schedule_cancel".equals(action)) {
            cancelPending(intent.getStringExtra("task_id"), "host_action");
            return;
        }
        if ("schedule_tap".equals(action)) {
            // Same TaskHostService action the due notification's contentIntent uses.
            String tid = opt(intent.getStringExtra("task_id"), "");
            if (!tid.isEmpty()) ScheduleScheduler.startScheduledSubmission(this, tid, "host_action_schedule_tap");
            return;
        }
        if ("schedule_sync".equals(action)) {
            ScheduleScheduler.sync(this, "host_action");
            refreshHostSection();
            return;
        }
        if ("schedule_tick".equals(action)) {
            ScheduleScheduler.handleAlarm(this, "host_action_tick");
            refreshHostSection();
            return;
        }
        if ("clock_set".equals(action)) {
            String nowLocal = opt(intent.getStringExtra("now_local"), "");
            long at = DebugClock.setLocalNow(this, nowLocal);
            HostLog.event(this, "debug_clock_set", HostLog.json("now_local", nowLocal, "now_ms", at));
            append("测试时钟：" + DebugClock.nowLocal(this) + "\n");
            refreshHostSection();
            ScheduleScheduler.sync(this, "host_action_clock");
            if (!scheduleValue.isEmpty()) setScheduleValue(scheduleValue, "clock_set");
            return;
        }
        if ("clock_reset".equals(action)) {
            DebugClock.reset(this);
            HostLog.event(this, "debug_clock_reset", HostLog.json("now_local", DebugClock.nowLocal(this)));
            refreshHostSection();
            ScheduleScheduler.sync(this, "host_action_clock_reset");
            if (!scheduleValue.isEmpty()) setScheduleValue(scheduleValue, "clock_reset");
            return;
        }
    }

    private void copyHostExtras(Intent src, Intent dst) {
        String[] strKeys = {"task_id", "assets_dir", "output_root", "name", "aspect", "resolution", "transition", "name_prefix",
                "manifest_file", "manifest_json",
                "platform", "alias", "video_task_id", "video_path", "title", "desc", "tags", "route", "upload_url"};
        for (String k : strKeys) {
            if (src.hasExtra(k)) dst.putExtra(k, src.getStringExtra(k));
        }
        if (src.hasExtra("count")) dst.putExtra("count", src.getIntExtra("count", 1));
        if (src.hasExtra("video_index")) dst.putExtra("video_index", src.getIntExtra("video_index", 1));
        if (src.hasExtra("timeout_ms")) dst.putExtra("timeout_ms", src.getLongExtra("timeout_ms", 0));
        if (src.hasExtra("post_submit_hold_ms")) dst.putExtra("post_submit_hold_ms", src.getLongExtra("post_submit_hold_ms", 0));
    }

    // ------------------------------------------------------------------ SAF

    /** Issue #24: picking a slot file only copies it and adds it to the checklist — never auto-starts. */
    private void pickSlotViaSaf(String role) {
        pendingRole = role == null ? "" : role;
        boolean audio = "bgm".equals(pendingRole);
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType(audio ? "audio/*" : "video/*");
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY, true);
        startActivityForResult(intent, audio ? REQUEST_SAF_AUDIO : REQUEST_SAF_VIDEO);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        // ---- migration package SAF pickers (issue #13)
        if (requestCode == REQUEST_SAF_EXPORT_ZIP || requestCode == REQUEST_SAF_IMPORT_ZIP) {
            if (resultCode != RESULT_OK || data == null || data.getData() == null) {
                append("SAF 选择已取消。\n");
                return;
            }
            final Uri uri = data.getData();
            if (requestCode == REQUEST_SAF_EXPORT_ZIP) {
                exportPackageToSaf(uri);
            } else {
                importPackageFromSaf(uri);
            }
            return;
        }
        // ---- manifest slot pickers (issue #24): video roles / bgm audio
        if (requestCode == REQUEST_SAF_VIDEO || requestCode == REQUEST_SAF_AUDIO) {
            String role = pendingRole == null ? "" : pendingRole;
            pendingRole = "";
            if (resultCode != RESULT_OK || data == null || data.getData() == null) {
                append("SAF 选择已取消。\n");
                return;
            }
            if (role.isEmpty()) role = requestCode == REQUEST_SAF_AUDIO ? "bgm" : "body";
            final String pickedRole = role;
            Uri uri = data.getData();
            String name = queryDisplayName(uri);
            if (name == null || name.trim().isEmpty()) name = "bgm".equals(pickedRole) ? "saf_import.mp3" : "saf_import.mp4";
            name = new File(name).getName();
            java.io.File dir = new java.io.File(new java.io.File(getExternalFilesDir(null), "picked"), pickedRole);
            dir.mkdirs();
            java.io.File target = new java.io.File(dir, name);
            try (java.io.InputStream in = getContentResolver().openInputStream(uri);
                 java.io.FileOutputStream fos = new java.io.FileOutputStream(target)) {
                if (in == null) throw new IllegalStateException("openInputStream 返回空");
                byte[] buf = new byte[1 << 16];
                int n;
                long total = 0;
                while ((n = in.read(buf)) > 0) { fos.write(buf, 0, n); total += n; }
                fos.flush();
                append("已选入「" + roleLabel(pickedRole) + "」：" + name + "（" + total + " 字节），只进清单，不自动渲染\n");
                Log.i(TAG, "saf_slot_pick role=" + pickedRole + " name=" + name + " bytes=" + total + " uri=" + uri);
                manifestNotice = "";
                probeAndSetSlot(pickedRole, target, null, null);
            } catch (Exception e) {
                append("SAF 导入失败：" + e + "\n");
                Log.w(TAG, "saf_slot_import_failed", e);
            }
            return;
        }
    }

    private String queryDisplayName(Uri uri) {
        try (Cursor c = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst()) return c.getString(0);
        } catch (Exception ignored) {
        }
        return null;
    }

    // ------------------------------------------------------------ migration package (issue #13)

    private void pickExportZipViaSaf() {
        Intent intent = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("application/zip");
        String stamp = new java.text.SimpleDateFormat("yyyyMMdd-HHmmss", java.util.Locale.US).format(new java.util.Date());
        intent.putExtra(Intent.EXTRA_TITLE, "mixfleet-migration-" + stamp + ".zip");
        startActivityForResult(intent, REQUEST_SAF_EXPORT_ZIP);
    }

    private void pickImportZipViaSaf() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"application/zip", "application/x-zip-compressed", "application/octet-stream"});
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY, true);
        startActivityForResult(intent, REQUEST_SAF_IMPORT_ZIP);
    }

    private JSONObject parseEnvelope(String raw) {
        try {
            return new JSONObject(raw);
        } catch (Throwable t) {
            JSONObject fallback = new JSONObject();
            try {
                fallback.put("ok", false);
                JSONObject error = new JSONObject();
                error.put("code", "bad_json");
                error.put("message", String.valueOf(raw));
                error.put("hint", "");
                fallback.put("error", error);
            } catch (Throwable ignored) {
            }
            return fallback;
        }
    }

    private String migrationErrorEnvelope(String code, String message) {
        JSONObject env = new JSONObject();
        try {
            env.put("ok", false);
            JSONObject error = new JSONObject();
            error.put("code", code);
            error.put("message", message);
            error.put("hint", "");
            env.put("error", error);
        } catch (Throwable ignored) {
        }
        return env.toString();
    }

    private String callMigrationExport(String packagePath) {
        try {
            File base = getExternalFilesDir(null);
            String payload = new JSONObject()
                    .put("data_dir", new java.io.File(base, "data").getAbsolutePath())
                    .put("output_dir", new java.io.File(base, "out").getAbsolutePath())
                    .put("package_path", packagePath)
                    .put("source", "android")
                    .toString();
            return CoreBridge.call("migration.export", payload);
        } catch (Throwable t) {
            return migrationErrorEnvelope("migration_export_failed", t.toString());
        }
    }

    private String callMigrationImport(String packagePath) {
        try {
            File base = getExternalFilesDir(null);
            String payload = new JSONObject()
                    .put("data_dir", new java.io.File(base, "data").getAbsolutePath())
                    .put("output_dir", new java.io.File(base, "out").getAbsolutePath())
                    .put("package_path", packagePath)
                    .toString();
            return CoreBridge.call("migration.import", payload);
        } catch (Throwable t) {
            return migrationErrorEnvelope("migration_import_failed", t.toString());
        }
    }

    /** adb autorun path: export straight to a file path inside app storage. */
    private void runExportPackage(final String targetPath) {
        if (migrating) { append("已有迁移操作在进行。\n"); return; }
        migrating = true;
        new Thread(() -> {
            long t0 = System.nanoTime();
            File target = new File(targetPath);
            if (target.getParentFile() != null) target.getParentFile().mkdirs();
            String raw = callMigrationExport(target.getAbsolutePath());
            completeMigration("migration-export-result.json", raw, (System.nanoTime() - t0) / 1_000_000L, "导出");
        }).start();
    }

    /** adb autorun path: import straight from a file path inside app storage. */
    private void runImportPackage(final String sourcePath) {
        if (migrating) { append("已有迁移操作在进行。\n"); return; }
        migrating = true;
        new Thread(() -> {
            long t0 = System.nanoTime();
            String raw = callMigrationImport(sourcePath);
            completeMigration("migration-import-result.json", raw, (System.nanoTime() - t0) / 1_000_000L, "导入");
        }).start();
    }

    /** SAF export: core writes a cache zip, then the bytes are streamed into the picked document URI. */
    private void exportPackageToSaf(final Uri uri) {
        if (migrating) { append("已有迁移操作在进行。\n"); return; }
        migrating = true;
        new Thread(() -> {
            long t0 = System.nanoTime();
            File cache = new File(getCacheDir(), "migration-export.zip");
            if (cache.exists()) cache.delete();
            String raw = callMigrationExport(cache.getAbsolutePath());
            JSONObject env = parseEnvelope(raw);
            if (env.optBoolean("ok", false)) {
                try (java.io.OutputStream os = getContentResolver().openOutputStream(uri)) {
                    if (os == null) throw new IllegalStateException("openOutputStream 返回空");
                    long total = 0;
                    try (java.io.FileInputStream in = new java.io.FileInputStream(cache)) {
                        byte[] buf = new byte[1 << 16];
                        int n;
                        while ((n = in.read(buf)) > 0) { os.write(buf, 0, n); total += n; }
                    }
                    os.flush();
                    append("迁移包已保存到所选位置（" + total + " 字节）\n");
                    Log.i(TAG, "migration_saf_export_bytes=" + total);
                } catch (Throwable t) {
                    append("写入所选位置失败：" + t + "\n");
                    Log.w(TAG, "migration_saf_export_write_failed", t);
                }
            }
            cache.delete();
            completeMigration("migration-export-result.json", raw, (System.nanoTime() - t0) / 1_000_000L, "导出");
        }).start();
    }

    /** SAF import: stream the picked document URI into a cache zip, then hand the path to the core. */
    private void importPackageFromSaf(final Uri uri) {
        if (migrating) { append("已有迁移操作在进行。\n"); return; }
        migrating = true;
        new Thread(() -> {
            long t0 = System.nanoTime();
            File cache = new File(getCacheDir(), "migration-import.zip");
            String raw;
            try (java.io.InputStream in = getContentResolver().openInputStream(uri);
                 java.io.FileOutputStream fos = new java.io.FileOutputStream(cache)) {
                if (in == null) throw new IllegalStateException("openInputStream 返回空");
                byte[] buf = new byte[1 << 16];
                int n;
                long total = 0;
                while ((n = in.read(buf)) > 0) { fos.write(buf, 0, n); total += n; }
                fos.flush();
                append("已读取迁移包（" + total + " 字节），开始校验与合并…\n");
                raw = callMigrationImport(cache.getAbsolutePath());
            } catch (Throwable t) {
                append("读取所选文件失败：" + t + "\n");
                Log.w(TAG, "migration_saf_import_read_failed", t);
                raw = migrationErrorEnvelope("package_not_found", t.toString());
            }
            cache.delete();
            completeMigration("migration-import-result.json", raw, (System.nanoTime() - t0) / 1_000_000L, "导入");
        }).start();
    }

    private void completeMigration(String resultFile, String raw, long elapsedMs, String label) {
        migrating = false;
        lastMigrationResult = raw;
        try {
            File out = new File(getExternalFilesDir(null), resultFile);
            try (java.io.FileOutputStream fos = new java.io.FileOutputStream(out)) {
                fos.write(raw.getBytes("UTF-8"));
            }
        } catch (Throwable t) {
            Log.w(TAG, "write_migration_result_failed", t);
        }
        JSONObject env = parseEnvelope(raw);
        if (env.optBoolean("ok", false)) {
            JSONObject result = env.optJSONObject("result");
            String summary = result == null ? "{}" : result.toString();
            append("迁移包" + label + "完成（" + elapsedMs + " ms）：" + summary + "\n");
            Log.i(TAG, "migration_" + label + "_result=" + summary);
        } else {
            JSONObject error = env.optJSONObject("error");
            String code = error == null ? "?" : error.optString("code");
            String message = error == null ? raw : error.optString("message");
            String hint = error == null ? "" : error.optString("hint");
            append("迁移包" + label + "失败（" + code + "）：" + message + (hint.isEmpty() ? "" : " 建议：" + hint) + "\n");
            Log.i(TAG, "migration_" + label + "_error=" + code + " " + message);
        }
        ui.post(this::refreshHostSection);
    }

    // ---------------------------------------------------------------- slice

    private void startSliceThread(final String material) {
        if (slicing) {
            append("已有渲染任务在运行。\n");
            return;
        }
        currentMaterial = material == null ? "" : material;
        slicing = true;
        lastLoggedPct = -1;
        setStep(2);
        renderState();
        new Thread(() -> runSliceOnDevice(material)).start();
    }

    private void runSliceOnDevice(String material) {
        slicing = true;
        runOnUiThread(() -> {
            renderProgress.setProgress(0);
            progressText.setText(getString(R.string.progress_text, 0));
            renderState();
        });
        ui.post(progressPoll);
        String base = getExternalFilesDir(null).getAbsolutePath();
        String assets = base + "/assets";
        String data = base + "/data";
        String out = base + "/out";
        String nativeDir = getApplicationInfo().nativeLibraryDir;
        String ffmpeg = nativeDir + "/libffmpeg_exec.so";
        String ffprobe = nativeDir + "/libffprobe_exec.so";
        if (getIntent() != null) {
            if (getIntent().getStringExtra("ffmpeg") != null) ffmpeg = getIntent().getStringExtra("ffmpeg");
            if (getIntent().getStringExtra("ffprobe") != null) ffprobe = getIntent().getStringExtra("ffprobe");
        }
        String raw = CoreBridge.runSlice(assets, data, out, ffmpeg, ffprobe, "", "douyin", "主号", "Android 竖切标题", material == null ? "" : material);
        slicing = false;
        lastSliceResult = raw;
        lastSliceAtMs = System.currentTimeMillis();
        try {
            java.io.File resultFile = new java.io.File(getExternalFilesDir(null), "metrics-android.json");
            java.io.FileOutputStream fos = new java.io.FileOutputStream(resultFile);
            fos.write(raw.getBytes("UTF-8"));
            fos.close();
        } catch (Exception e) {
            Log.w(TAG, "write_result_failed: " + e);
        }
        try {
            JSONObject envelope = new JSONObject(raw);
            if (!envelope.optBoolean("ok", false)) {
                JSONObject error = envelope.optJSONObject("error");
                String code = error == null ? "?" : error.optString("code");
                String message = error == null ? raw : error.optString("message");
                lastSliceOutcome = code != null && code.toLowerCase(Locale.ROOT).contains("cancel") ? "cancel" : "error";
                lastSliceErrorCode = code;
                lastSliceErrorMessage = message;
                append("任务结束（" + code + "）：" + message + "\n");
                Log.i(TAG, "slice_result_code=" + code);
                ui.post(this::refreshHostSection);
                return;
            }
            JSONObject result = envelope.getJSONObject("result");
            JSONObject timings = result.getJSONObject("timings");
            JSONArray events = result.getJSONArray("task_log");
            JSONObject receipt = result.getJSONObject("publish").getJSONObject("receipt");
            JSONObject renderInfo = result.getJSONObject("render").getJSONObject("output");
            String outPath = renderInfo.optString("path");
            lastSliceOutcome = "ok";
            lastSliceErrorCode = "";
            lastSliceErrorMessage = "";
            lastSliceOutputName = outPath == null || outPath.isEmpty() ? "" : new File(outPath).getName();
            String summary = "竖切完成：render_ms=" + timings.get("render_ms")
                    + " ffmpeg_ms=" + timings.get("ffmpeg_ms")
                    + " total_ms=" + timings.get("total_ms")
                    + " receipt=" + receipt.optString("status")
                    + " log_events=" + events.length()
                    + " cold_start_ms=" + coreReadyMs
                    + " output=" + outPath + "\n";
            Log.i(TAG, "slice_summary=" + summary.trim());
            append(summary);
            ui.post(this::refreshHostSection);
        } catch (Exception e) {
            lastSliceOutcome = "error";
            lastSliceErrorCode = "parse_error";
            lastSliceErrorMessage = String.valueOf(e);
            append("竖切结果解析失败：" + e + "\n");
            ui.post(this::refreshHostSection);
        }
    }

    // ------------------------------------------------------------------ play

    private File findLatestOutput() {
        java.io.File outDir = new java.io.File(getExternalFilesDir(null), "out");
        java.io.File latest = null;
        java.io.File[] taskDirs = outDir.listFiles();
        if (taskDirs != null) {
            for (java.io.File dir : taskDirs) {
                java.io.File[] files = dir.listFiles();
                if (files != null) {
                    for (java.io.File f : files) {
                        if (f.isFile() && f.length() > 0 && (latest == null || f.lastModified() > latest.lastModified())) {
                            latest = f;
                        }
                    }
                }
            }
        }
        return latest;
    }

    private void playLatestOutput() {
        java.io.File latest = findLatestOutput();
        if (latest == null) {
            append("还没有成片文件。\n");
            return;
        }
        final java.io.File chosen = latest;
        append("播放：" + chosen.getAbsolutePath() + "\n");
        Log.i(TAG, "play=" + chosen.getAbsolutePath());
        try {
            Uri playUri;
            if (android.os.Build.VERSION.SDK_INT >= 29) {
                // Android 10+: publish the file into MediaStore, then play the
                // content:// URI (file:// URIs are prohibited across apps).
                android.content.ContentValues values = new android.content.ContentValues();
                values.put(MediaStore.Video.Media.DISPLAY_NAME, chosen.getName());
                values.put(MediaStore.Video.Media.MIME_TYPE, "video/mp4");
                Uri collection = MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
                Uri itemUri = getContentResolver().insert(collection, values);
                if (itemUri == null) throw new IllegalStateException("MediaStore 插入失败");
                try (java.io.InputStream in = new java.io.FileInputStream(chosen);
                     java.io.OutputStream os = getContentResolver().openOutputStream(itemUri)) {
                    byte[] buf = new byte[1 << 16];
                    int n;
                    while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
                    os.flush();
                }
                playUri = itemUri;
            } else {
                playUri = Uri.fromFile(chosen);
            }
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(playUri, "video/mp4");
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            startActivity(intent);
            append("已调用播放器：" + chosen.getName() + "\n");
        } catch (Exception e) {
            append("播放失败：" + e + "\n");
            Log.w(TAG, "play_failed: " + e);
        }
    }

    // --------------------------------------------------------------- checks

    private void runContractChecks() {
        StringBuilder sb = new StringBuilder("\n=== 契约自检 ===\n");
        String[] ops = {
            "version", "settings.defaults", "publish.platforms", "states.vocabularies"
        };
        String[] payloads = {
            "{}", "{}", "{}", "{}"
        };
        String[] moreOps = {
            "plan.contract", "render.spec", "publish.validate_fields", "states.can_transition"
        };
        String[] morePayloads = {
            "{\"bodies_dir\":\"" + getExternalFilesDir(null).getAbsolutePath() + "/assets\",\"count\":1,\"aspect\":\"9:16\",\"resolution\":\"480p\",\"transition\":\"none\"}",
            "{\"config\":{\"aspect\":\"9:16\",\"resolution\":\"480p\",\"transition\":\"none\",\"title_mode\":\"none\",\"original_volume\":1.0,\"bgm_volume\":0.25,\"transition_duration\":0.0},\"item\":{\"index\":1,\"filename\":\"slice_001.mp4\",\"title\":\"\",\"segments\":[{\"role\":\"body\",\"material\":\"body.mp4\"}],\"variant\":{\"mirror\":false,\"color\":false,\"speed\":1.0},\"bgm\":null},\"probes\":[{\"duration\":1.2,\"width\":320,\"height\":240,\"has_audio\":true}]}",
            "{\"platform\":\"douyin\",\"title\":\"契约自检\",\"desc\":\"\",\"tags\":\"#probe\"}",
            "{\"kind\":\"mix_task\",\"from\":\"queued\",\"to\":\"running\"}"
        };
        String[] allOps = new String[ops.length + moreOps.length];
        String[] allPayloads = new String[payloads.length + morePayloads.length];
        System.arraycopy(ops, 0, allOps, 0, ops.length);
        System.arraycopy(payloads, 0, allPayloads, 0, payloads.length);
        System.arraycopy(moreOps, 0, allOps, ops.length, moreOps.length);
        System.arraycopy(morePayloads, 0, allPayloads, payloads.length, morePayloads.length);
        int passed = 0;
        for (int i = 0; i < allOps.length; i++) {
            String raw = CoreBridge.call(allOps[i], allPayloads[i]);
            try {
                boolean ok = new JSONObject(raw).optBoolean("ok", false);
                if (ok) passed++;
                sb.append(allOps[i]).append(": ").append(ok ? "OK" : raw).append("\n");
            } catch (Exception e) {
                sb.append(allOps[i]).append(": BAD_JSON\n");
            }
        }
        sb.append("自检通过 ").append(passed).append("/").append(allOps.length).append("\n");
        Log.i(TAG, sb.toString());
        append(sb.toString());
    }
}