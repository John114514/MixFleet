"use strict";

/* =========================================================================
 * MixFleet 前端（原生 JS，无构建步骤）
 * 所有数据来自本机 127.0.0.1 的 /api/*；页面不向任何外部地址发请求。
 * ========================================================================= */

const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function pad2(n) { return String(n).padStart(2, "0"); }

function fmtTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  if (isNaN(d.getTime())) return String(value);
  return pad2(d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
}

function fmtClock(value) {
  if (!value) return "—";
  const d = new Date(value);
  if (isNaN(d.getTime())) return String(value);
  return pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
}

function fmtBytes(n) {
  const v = Number(n);
  if (!isFinite(v) || v <= 0) return "—";
  if (v < 1024) return v + " B";
  if (v < 1024 * 1024) return (v / 1024).toFixed(1) + " KB";
  if (v < 1024 * 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + " MB";
  return (v / 1024 / 1024 / 1024).toFixed(2) + " GB";
}

function fmtDur(sec) {
  const v = Number(sec);
  if (!isFinite(v) || v <= 0) return "—";
  if (v < 60) return v.toFixed(1) + " 秒";
  const m = Math.floor(v / 60);
  return m + " 分 " + Math.round(v - m * 60) + " 秒";
}

function pct(v) { return Math.round(Math.max(0, Math.min(1, Number(v) || 0)) * 100) + "%"; }

function paras(text) {
  return esc(text).replace(/\n/g, "<br>");
}

const TASK_LABELS = {
  queued: "排队中", running: "进行中", paused: "已暂停", completed: "已完成", partial: "部分成功",
  failed: "失败", cancelled: "已停止", interrupted: "已中断", ready: "已完成", needs_decision: "待决策",
};
const ITEM_LABELS = { pending: "待处理", running: "处理中", success: "成功", failed: "失败", cancelled: "已停止" };
const RCPT_LABELS = { pending: "待发布", running: "发布中", success: "成功", failed: "失败", blocked: "已拦截", cancelled: "已停止", needs_decision: "待决策" };
const ACC_LABELS = { valid: "登录有效", expired: "登录已过期", unknown: "未检测 / 未登录", error: "检测异常" };

function chip(status, labels) {
  const text = (labels && labels[status]) || TASK_LABELS[status] || status || "未知";
  return '<span class="chip ' + esc(status || "") + '">' + esc(text) + "</span>";
}

/* ---------------- 应用状态 ---------------- */
const state = {
  tab: "mix",
  overview: null,
  about: null,
  library: [],
  templates: [],
  mixTasks: [],
  mixDetail: {},
  pubTasks: [],
  pubDetail: {},
  pubBookings: [],
  decisionShown: new Set(),
  decisionDialogOpen: false,
  accounts: [],
  fs: { path: "", parent: "", dirs: [], shortcuts: [] },
  selected: new Set(),
  composer: { open: false, titles: {}, accounts: new Set(), desc: "", tags: "", schedule: "" },
  expanded: new Set(),
  focusedMix: null,
  focusedPub: null,
  preview: null,
  qrStamp: Date.now(),
  polling: false,
  lastPollError: "",
};

const DEFAULT_FORM = {
  hooks_dir: "", bodies_dir: "", endings_dir: "", bgm_dir: "",
  count: 5, name_prefix: "mix", resolution: "720p", aspect: "9:16",
  transition: "fade", transition_duration: 0.5,
  title_mode: "none", titles_text: "",
  original_volume: 1, bgm_volume: 0.25,
  variant_mirror: false, variant_color: false, variant_speed: false, speed_factor: 1.08,
};
state.form = Object.assign({}, DEFAULT_FORM);

const FORM_KEYS = [
  "count", "name_prefix", "resolution", "transition", "transition_duration",
  "title_mode", "titles_text", "original_volume", "bgm_volume",
  "variant_mirror", "variant_color", "variant_speed", "speed_factor",
];
const FOLDER_KEYS = ["hooks_dir", "bodies_dir", "endings_dir", "bgm_dir"];

/* ---------------- 接口层 ---------------- */
async function api(path, opts) {
  opts = opts || {};
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch (e) {
    throw {
      message: "无法连接本机服务。",
      hint: "请确认 MixFleet 的运行窗口仍然打开；如果已关闭，请重新双击 start.bat 启动。",
    };
  }
  const text = await res.text();
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch (e) { data = null; } }
  if (!res.ok) {
    const err = (data && data.error) || {};
    throw {
      message: err.message || ("请求失败（HTTP " + res.status + "）"),
      hint: err.hint || "",
    };
  }
  return data;
}

async function post(path, body) { return api(path, { method: "POST", body: body === undefined ? {} : body }); }
async function patch(path, body) { return api(path, { method: "PATCH", body: body || {} }); }
async function put(path, body) { return api(path, { method: "PUT", body: body || {} }); }
async function del(path) { return api(path, { method: "DELETE" }); }

/* ---------------- 提示 / 弹窗 ---------------- */
function toast(kind, message, hint, ms) {
  const root = $("toastRoot");
  const el = document.createElement("div");
  el.className = "toast " + (kind || "");
  el.innerHTML = "<div>" + esc(message) + "</div>" + (hint ? '<div class="hint">' + esc(hint) + "</div>" : "");
  root.appendChild(el);
  const ttl = ms || (kind === "error" ? 9000 : 4200);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; setTimeout(() => el.remove(), 320); }, ttl);
}

function showError(err) {
  const message = (err && err.message) || "操作失败。";
  const hint = (err && err.hint) || "";
  toast("error", message, hint);
  console.error("[MixFleet]", message, hint, err);
}

const modalStack = [];

function showModal(opts) {
  const mask = document.createElement("div");
  mask.className = "modal-mask";
  mask.innerHTML =
    '<div class="modal ' + (opts.narrow ? "narrow" : "") + '" role="dialog" aria-modal="true">' +
      '<div class="modal-head"><span>' + esc(opts.title || "") + '</span><button class="btn tiny" type="button" data-close="1">关闭</button></div>' +
      '<div class="modal-body">' + (opts.body || "") + "</div>" +
      (opts.footer ? '<div class="modal-foot">' + opts.footer + "</div>" : "") +
    "</div>";
  const entry = {
    mask,
    close() {
      const i = modalStack.indexOf(entry);
      if (i >= 0) modalStack.splice(i, 1);
      mask.remove();
      if (opts.onClose) opts.onClose();
    },
  };
  mask.addEventListener("click", (ev) => {
    if (ev.target === mask || ev.target.closest("[data-close]")) entry.close();
  });
  $("modalRoot").appendChild(mask);
  modalStack.push(entry);
  if (opts.onMount) opts.onMount(mask, entry);
  return entry;
}

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && modalStack.length) modalStack[modalStack.length - 1].close();
});

function confirmDialog(opts) {
  return new Promise((resolve) => {
    const checkHtml = opts.checkbox
      ? '<label class="check" style="margin-right:auto"><input type="checkbox" id="dlg-check"> ' + esc(opts.checkbox) + "</label>"
      : '<span class="spacer"></span>';
    let done = false;
    const finish = (value) => { if (done) return; done = true; resolve(value); };
    const entry = showModal({
      title: opts.title || "请确认",
      narrow: true,
      body: '<p style="line-height:1.7">' + esc(opts.text || "") + "</p>",
      footer: checkHtml + '<button class="btn" type="button" data-close="1">取消</button><button class="btn ' + (opts.danger ? "danger" : "primary") + '" type="button" id="dlg-ok">' + esc(opts.okLabel || "确定") + "</button>",
      onMount(mask, ent) {
        mask.querySelector("#dlg-ok").addEventListener("click", () => {
          const checked = !!(mask.querySelector("#dlg-check") && mask.querySelector("#dlg-check").checked);
          finish({ ok: true, checked });
          ent.close();
        });
        mask.addEventListener("click", (ev) => {
          if (ev.target === mask || ev.target.closest("[data-close]")) finish({ ok: false, checked: false });
        });
      },
      onClose() { finish({ ok: false, checked: false }); },
    });
    return entry;
  });
}

function askTextDialog(opts) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => { if (done) return; done = true; resolve(value); };
    showModal({
      title: opts.title || "请输入",
      narrow: true,
      body: '<div class="field"><label for="dlg-text">' + esc(opts.label || "") + "</label>" +
            '<input id="dlg-text" type="text" maxlength="' + (opts.maxlength || 60) + '" value="' + esc(opts.value || "") + '" placeholder="' + esc(opts.placeholder || "") + '">' +
            (opts.hint ? '<p class="hint">' + esc(opts.hint) + "</p>" : "") + "</div>",
      footer: '<button class="btn" type="button" data-close="1">取消</button><button class="btn primary" type="button" id="dlg-ok">' + esc(opts.okLabel || "确定") + "</button>",
      onMount(mask, ent) {
        const input = mask.querySelector("#dlg-text");
        setTimeout(() => { try { input.focus(); input.select(); } catch (e) {} }, 30);
        const submit = () => { const v = input.value.trim(); finish(v || null); ent.close(); };
        mask.querySelector("#dlg-ok").addEventListener("click", submit);
        input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); submit(); } });
        mask.addEventListener("click", (ev) => {
          if (ev.target === mask || ev.target.closest("[data-close]")) finish(null);
        });
      },
      onClose() { finish(null); },
    });
  });
}

/* ---------------- 标签切换 ---------------- */
function setTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabpane").forEach((p) => p.classList.toggle("active", p.id === "tab-" + tab));
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  if (tab === "accounts") renderAccounts();
  if (tab === "library") renderLibrary();
  if (tab === "publish") { renderComposer(); renderPublishTasks(); }
  if (tab === "settings") fillSettingsForm();
  if (tab === "about") loadAbout();
  if (tab === "mix") { renderMixTasks(); renderPreview(); }
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function bindTabs() {
  $("tabs").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".tab");
    if (btn) setTab(btn.dataset.tab);
  });
}

/* ---------------- 全局信息渲染（品牌 / 页脚 / 提示） ---------------- */
function renderBrand() {
  const ov = state.overview;
  if (!ov) return;
  const brand = ov.brand || {};
  document.title = (brand.project_name || "MixFleet") + " · " + (brand.tagline || "批量混剪 × 多平台多账号发布");
  $("brandName").textContent = brand.project_name || "MixFleet";
  $("brandTag").textContent = brand.tagline || "";
  $("footProject").textContent = brand.project_name || "MixFleet";
  $("footAuthor").textContent = "署名：" + (brand.author_id || "<AUTHOR_ID>");
  const label = brand.contact_label || "联系";
  const contact = brand.contact || "<CONTACT_PLACEHOLDER>";
  const isUrl = /^https?:\/\//i.test(contact);
  $("footContact").innerHTML = esc(label) + "：" + (isUrl
    ? '<a href="' + esc(contact) + '" target="_blank" rel="noopener noreferrer">' + esc(contact) + "</a>"
    : "<strong>" + esc(contact) + "</strong>");
  $("footNote").textContent = brand.footer_note || "";
}

function renderWarnings() {
  const ov = state.overview;
  const bar = $("toolWarnings");
  if (!ov) { bar.classList.add("hidden"); return; }
  const t = ov.tools || {};
  const parts = [];
  if (!(t.ffmpeg && t.ffmpeg.ok)) parts.push("<span>⚠ 未找到 FFmpeg：混剪不可用。请使用绿色包，或在「设置」里指定 ffmpeg.exe 路径。</span>");
  else if (!(t.ffprobe && t.ffprobe.ok)) parts.push("<span>⚠ 未找到 FFprobe：混剪不可用。它通常与 FFmpeg 在同一目录，请在「设置」里检查。</span>");
  if (!(t.font && t.font.ok)) parts.push("<span>⚠ 未找到中文字体：标题烧录 / 字幕不可用。请在「设置」里指定字体文件（ttf / ttc）。</span>");
  if (!(t.sau && t.sau.ok)) parts.push("<span>⚠ 发布引擎未就绪：扫码登录、状态检测与发布不可用。混剪不受影响；请重新安装本工具（安装包内置发布底座）。</span>");
  bar.innerHTML = parts.join("");
  bar.classList.toggle("hidden", parts.length === 0);
}

function renderRiskBoxes() {
  const ov = state.overview;
  if (!ov) return;
  const tips = ov.risk_tips || [];
  const html = tips.map((t) => '<div class="riskitem"><b>' + esc(t.title) + "</b><span>" + esc(t.text) + "</span></div>").join("");
  ["riskBox", "riskBoxAccounts", "riskBoxAbout"].forEach((id) => { const el = $(id); if (el) el.innerHTML = html; });
}

function renderQueue() {
  const ov = state.overview;
  if (!ov) return;
  const chipEl = $("queueChip");
  const q = ov.queue || {};
  const cur = q.current;
  const waiting = q.waiting || 0;
  if (cur) {
    chipEl.textContent = "正在执行：" + (cur.label || cur.kind) + (waiting > 0 ? "（另有 " + waiting + " 项排队）" : "");
    chipEl.classList.add("busy");
  } else if (waiting > 0) {
    chipEl.textContent = "排队中：" + waiting + " 项";
    chipEl.classList.add("busy");
  } else {
    chipEl.textContent = "空闲";
    chipEl.classList.remove("busy");
  }
  const counts = ov.counts || {};
  $("badgeLibrary").textContent = String(state.library.length);
  $("badgePublish").textContent = String(counts.publish_tasks || 0);
  $("badgeAccounts").textContent = String(counts.accounts || 0);
}

/* ---------------- 设置页 ---------------- */
const SETTING_KEYS = [
  "ffmpeg_path", "ffprobe_path", "font_path",
  "login_timeout_seconds", "min_interval_minutes", "max_per_account_per_day",
];

function fillSettingsForm() {
  const ov = state.overview;
  if (!ov) return;
  const s = ov.settings || {};
  SETTING_KEYS.forEach((key) => {
    const el = $("s-" + key);
    if (!el) return;
    const v = s[key];
    el.value = Array.isArray(v) ? v.join(" ") : (v === null || v === undefined ? "" : String(v));
  });
  renderToolsStatus();
  const hint = $("settingsHint");
  if (hint && !hint.textContent) hint.textContent = "修改后点击「保存设置」生效。";
}

function renderToolsStatus() {
  const ov = state.overview;
  const box = $("toolsStatus");
  if (!ov || !box) return;
  const t = ov.tools || {};
  const row = (name, ok, detail) =>
    '<div class="tool"><b>' + (ok ? '<span class="chip success">就绪</span>' : '<span class="chip failed">未找到</span>') + " " + esc(name) + "</b><span>" + esc(detail || "—") + "</span></div>";
  const sau = t.sau || {};
  const lock = sau.lock || {};
  const lockDetail = lock.lock_found
    ? (lock.ok ? "publish-runtime.lock 校验通过" : "publish-runtime.lock 校验未通过：" + (lock.failed || []).join("、"))
    : "未找到 publish-runtime.lock（发布底座可能未随包交付）";
  const browser = sau.browser || {};
  const browserLabel = { "bundled-rev1208": "内置 Chromium (rev1208)", "chrome": "系统 Google Chrome", "msedge": "系统 Microsoft Edge" };
  const browserDetail = browser.selected
    ? (browserLabel[browser.selected] || browser.selected) + (browser.unverified ? "（未验证：探针不可用）" : "（预检通过" + (browser.cached ? "，缓存" : "，" + (browser.duration_ms || 0) + "ms") + "）") + (browser.hint ? "；" + browser.hint : "")
    : (browser.hint || "尚未执行浏览器解析");
  box.innerHTML =
    row("FFmpeg（混剪渲染）", t.ffmpeg && t.ffmpeg.ok, t.ffmpeg && t.ffmpeg.path) +
    row("FFprobe（读取素材信息）", t.ffprobe && t.ffprobe.ok, t.ffprobe && t.ffprobe.path) +
    row("中文字体（标题 / 字幕）", t.font && t.font.ok, t.font && t.font.path) +
    row("发布引擎 sau（social-auto-upload）", !!(t.sau && t.sau.ok),
      t.sau && t.sau.ok ? (Array.isArray(t.sau.command) ? t.sau.command.join(" ") : String(t.sau.command || "")) + (t.sau.source ? "（来源：" + t.sau.source + "）" : "") : "发布引擎未就绪，请重新安装本工具（安装包内置发布底座）") +
    row("发布浏览器（内置 rev1208 → Chrome → Edge）", !!browser.ok, browserDetail) +
    row("发布运行时锁（publish-runtime.lock）", !!lock.ok, lockDetail);
  if (sau.ok) {
    const dirs = (sau.cookies_dirs || []).join("；");
    box.insertAdjacentHTML("beforeend", '<div class="tool"><b>Cookie 目录</b><span>' + esc(dirs || "—") + "</span></div>");
  }
}

async function saveSettings() {
  const patch = {};
  SETTING_KEYS.forEach((key) => {
    const el = $("s-" + key);
    if (!el) return;
    if (key === "login_timeout_seconds" || key === "min_interval_minutes" || key === "max_per_account_per_day") {
      patch[key] = Number(el.value);
    } else {
      patch[key] = el.value.trim();
    }
  });
  const hint = $("settingsHint");
  try {
    const ov = await put("/api/settings", patch);
    state.overview = ov;
    renderBrand(); renderWarnings(); renderToolsStatus(); renderQueue(); renderRiskBoxes();
    if (hint) hint.textContent = "已保存（" + fmtClock(new Date().toISOString()) + "）。";
    toast("ok", "设置已保存。");
  } catch (err) {
    if (hint) hint.textContent = "";
    showError(err);
  }
}

/* ---------------- 关于页 ---------------- */
async function loadAbout() {
  try {
    const data = await api("/api/about");
    state.about = data;
    renderAbout();
  } catch (err) {
    showError(err);
  }
}

function renderAbout() {
  const data = state.about || (state.overview ? { brand: state.overview.brand, version: state.overview.version, licenses: [], local_only: true } : null);
  const box = $("aboutBox");
  if (!data || !box) return;
  const b = data.brand || {};
  const contact = b.contact || "<CONTACT_PLACEHOLDER>";
  const isUrl = /^https?:\/\//i.test(contact);
  const contactHtml = isUrl ? '<a href="' + esc(contact) + '" target="_blank" rel="noopener noreferrer">' + esc(contact) + "</a>" : "<strong>" + esc(contact) + "</strong>";
  box.innerHTML =
    '<div class="about-hero"><img src="/static/favicon.svg" alt=""><div><div class="pname">' + esc(b.project_name || "MixFleet") + '</div><div class="muted">' + esc(b.tagline || "") + "</div></div></div>" +
    '<p style="line-height:1.8">' + paras(b.about || "") + "</p>" +
    '<div class="about-grid">' +
      '<div class="kv"><b>版本</b><span>' + esc(data.version || "") + "</span></div>" +
      '<div class="kv"><b>署名 ID</b><span>' + esc(b.author_id || "<AUTHOR_ID>") + "</span></div>" +
      '<div class="kv"><b>' + esc(b.contact_label || "联系渠道") + "</b><span>" + contactHtml + "</span></div>" +
      '<div class="kv"><b>运行方式</b><span>纯本地 · 仅监听 127.0.0.1 · 素材与 Cookie 不上传</span></div>' +
    "</div>";
  const lic = $("licenseBox");
  if (lic) {
    lic.innerHTML = (data.licenses || []).map((x) =>
      '<div class="license-row"><strong>' + esc(x.name) + '</strong><span class="chip">' + esc(x.license) + "</span><span class=\"muted\">" + esc(x.note || "") + "</span></div>"
    ).join("") || '<p class="muted">—</p>';
  }
}

/* =========================================================================
 * 混剪工作台：表单绑定、草稿、摘要
 * ========================================================================= */

const DRAFT_KEY = "mixfleet.draft.v1";

function titlesList() {
  return String(state.form.titles_text || "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
}

function saveDraft() {
  try { localStorage.setItem(DRAFT_KEY, JSON.stringify(state.form)); } catch (e) { /* 忽略存储失败 */ }
}

function loadDraft() {
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    if (!raw) return;
    const data = JSON.parse(raw);
    if (data && typeof data === "object") {
      for (const key of Object.keys(DEFAULT_FORM)) {
        if (data[key] !== undefined) state.form[key] = data[key];
      }
    }
  } catch (e) { /* 忽略损坏的草稿 */ }
}

function applyFormToInputs() {
  FOLDER_KEYS.forEach((key) => { const el = $("f-" + key); if (el) el.value = state.form[key] || ""; });
  FORM_KEYS.forEach((key) => {
    const el = $("f-" + key);
    if (!el) return;
    if (el.type === "checkbox") el.checked = !!state.form[key];
    else el.value = state.form[key];
  });
  document.querySelectorAll("#segAspect .segbtn").forEach((b) => b.classList.toggle("active", b.dataset.value === state.form.aspect));
  updateVolumeOutputs();
  updateTitleCount();
  updateDraftSummary();
}

function updateVolumeOutputs() {
  const o1 = $("o-original_volume");
  const o2 = $("o-bgm_volume");
  if (o1) o1.textContent = Math.round(Number(state.form.original_volume) * 100) + "%";
  if (o2) o2.textContent = Math.round(Number(state.form.bgm_volume) * 100) + "%";
}

function updateTitleCount() {
  const el = $("titleCount");
  if (el) el.textContent = "（" + titlesList().length + " 条）";
}

function updateDraftSummary() {
  const box = $("draftSummary");
  if (!box) return;
  const f = state.form;
  if (!String(f.bodies_dir || "").trim()) {
    box.innerHTML = '<span class="k">尚未选择素材</span><br>请先选择「正文」素材文件夹（钩子、结尾、配乐可留空）。';
    return;
  }
  const variants = [];
  if (f.variant_mirror) variants.push("镜像");
  if (f.variant_color) variants.push("轻微调色");
  if (f.variant_speed) variants.push("变速 x" + f.speed_factor);
  const tmode = { none: "不显示标题", burn: "烧录标题", subtitle: "底部字幕" }[f.title_mode] || "不显示标题";
  const rows = [
    ["条数", (Number(f.count) || 1) + " 条"],
    ["画幅 / 清晰度", f.aspect + " · " + f.resolution],
    ["转场", f.transition === "none" ? "无（硬切）" : f.transition + " · " + f.transition_duration + " 秒"],
    ["标题", tmode + (f.title_mode !== "none" ? " · " + titlesList().length + " 条" : "")],
    ["配乐", String(f.bgm_dir || "").trim() ? ("开 · 原声 " + Math.round(Number(f.original_volume) * 100) + "% / 配乐 " + Math.round(Number(f.bgm_volume) * 100) + "%") : "无"],
    ["变体", variants.length ? variants.join(" / ") : "未开启"],
  ];
  box.innerHTML = rows.map((r) => '<div><span class="k">' + esc(r[0]) + "：</span>" + esc(r[1]) + "</div>").join("");
}

function syncFormFromInput(key, el) {
  if (el.type === "checkbox") state.form[key] = el.checked;
  else if (key === "count" || key === "transition_duration" || key === "original_volume" || key === "bgm_volume" || key === "speed_factor") {
    const num = Number(el.value);
    state.form[key] = isNaN(num) ? DEFAULT_FORM[key] : num;
  } else state.form[key] = el.value;
  if (key === "original_volume" || key === "bgm_volume") updateVolumeOutputs();
  if (key === "titles_text" || key === "title_mode") updateTitleCount();
  saveDraft();
  updateDraftSummary();
}

function bindMixForm() {
  FOLDER_KEYS.concat(FORM_KEYS).forEach((key) => {
    const el = $("f-" + key);
    if (!el) return;
    const handler = () => syncFormFromInput(key, el);
    el.addEventListener("input", handler);
    el.addEventListener("change", handler);
  });
  const seg = $("segAspect");
  if (seg) {
    seg.addEventListener("click", (ev) => {
      const btn = ev.target.closest(".segbtn");
      if (!btn) return;
      state.form.aspect = btn.dataset.value;
      seg.querySelectorAll(".segbtn").forEach((b) => b.classList.toggle("active", b === btn));
      saveDraft();
      updateDraftSummary();
    });
  }
  const file = $("f-titlefile");
  if (file) {
    file.addEventListener("change", () => {
      const f = file.files && file.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        let text = String(reader.result || "");
        if (text.charCodeAt(0) === 0xFEFF) text = text.slice(1);
        state.form.titles_text = text.replace(/\r\n?/g, "\n").trim();
        const area = $("f-titles_text");
        if (area) area.value = state.form.titles_text;
        if (state.form.title_mode === "none") {
          state.form.title_mode = "burn";
          const tm = $("f-title_mode");
          if (tm) tm.value = "burn";
        }
        updateTitleCount();
        saveDraft();
        updateDraftSummary();
        toast("ok", "已读取标题表：" + titlesList().length + " 条（仅在本机浏览器内读取）。");
      };
      reader.onerror = () => toast("error", "读取 TXT 文件失败。", "请确认文件是纯文本（UTF-8），或直接粘贴标题到文本框。");
      reader.readAsText(f, "utf-8");
      file.value = "";
    });
  }
}

function configPayload() {
  const f = state.form;
  return {
    hooks_dir: String(f.hooks_dir || "").trim(),
    bodies_dir: String(f.bodies_dir || "").trim(),
    endings_dir: String(f.endings_dir || "").trim(),
    bgm_dir: String(f.bgm_dir || "").trim(),
    count: Math.round(Number(f.count) || 1),
    aspect: f.aspect,
    resolution: f.resolution,
    transition: f.transition,
    transition_duration: Number(f.transition_duration),
    title_mode: f.title_mode,
    titles_text: String(f.titles_text || ""),
    original_volume: Number(f.original_volume),
    bgm_volume: Number(f.bgm_volume),
    variant_mirror: !!f.variant_mirror,
    variant_color: !!f.variant_color,
    variant_speed: !!f.variant_speed,
    speed_factor: Number(f.speed_factor),
    name_prefix: String(f.name_prefix || "mix").trim() || "mix",
  };
}

/* =========================================================================
 * 模板、参数摘要
 * ========================================================================= */

function renderTemplates() {
  const box = $("templateBox");
  if (!box) return;
  if (!state.templates.length) {
    box.innerHTML = '<p class="hint">还没有模板。调好参数后点「保存为模板」，下次可以一键套用。</p>';
    return;
  }
  box.innerHTML = state.templates.map((t) =>
    '<div class="tpl"><span class="name" title="' + esc(t.name) + '">' + esc(t.name) + "</span>" +
    '<button class="btn tiny" type="button" data-tpl-apply="' + esc(t.id) + '">套用</button>' +
    '<button class="btn tiny danger" type="button" data-tpl-del="' + esc(t.id) + '">删除</button></div>'
  ).join("");
}

function applyTemplate(tpl) {
  const c = (tpl && tpl.config) || {};
  state.form = Object.assign({}, DEFAULT_FORM, {
    hooks_dir: c.hooks_dir || "",
    bodies_dir: c.bodies_dir || "",
    endings_dir: c.endings_dir || "",
    bgm_dir: c.bgm_dir || "",
    count: Number(c.count) || 1,
    aspect: c.aspect || "9:16",
    resolution: c.resolution || "720p",
    transition: c.transition || "none",
    transition_duration: c.transition_duration === undefined ? 0.5 : Number(c.transition_duration),
    title_mode: c.title_mode || "none",
    titles_text: (c.titles || []).join("\n"),
    original_volume: c.original_volume === undefined ? 1 : Number(c.original_volume),
    bgm_volume: c.bgm_volume === undefined ? 0.25 : Number(c.bgm_volume),
    variant_mirror: !!c.variant_mirror,
    variant_color: !!c.variant_color,
    variant_speed: !!c.variant_speed,
    speed_factor: c.speed_factor === undefined ? 1.08 : Number(c.speed_factor),
    name_prefix: c.name_prefix || "mix",
  });
  applyFormToInputs();
  saveDraft();
  toast("ok", "已套用模板「" + (tpl.name || "") + "」。");
}

function renderPlan() {
  const plan = state.plan;
  const card = $("planCard");
  const box = $("planBox");
  if (!card || !box) return;
  if (!plan) { card.hidden = true; return; }
  card.hidden = false;
  const s = plan.summary || {};
  const cells = [
    ["将生成", (s.count || 0) + " 条成片"],
    ["画幅 / 清晰度", (s.aspect || "") + " · " + (s.resolution || "")],
    ["互不相同的上限", (s.distinct_max || 0) + " 条（" + (s.combinations_total || 0) + " 个组合 × " + (s.variant_patterns || 1) + " 种变体）"],
    ["各文件夹素材数", "钩子 " + (s.hook_count || 0) + " · 正文 " + (s.body_count || 0) + " · 结尾 " + (s.ending_count || 0) + " · 配乐 " + (s.bgm_count || 0)],
    ["转场", s.transition === "none" ? "无（硬切）" : s.transition + " · " + s.transition_duration + " 秒"],
    ["标题", (s.title_mode === "none" ? "不显示" : (s.title_mode === "burn" ? "烧录" : "底部字幕")) + " · 标题表 " + (s.title_count || 0) + " 条"],
    ["启用的变体", (s.variants_enabled || []).join(" / ") || "无"],
  ];
  const rows = (plan.rows || []).map((r) =>
    '<tr><td class="num">' + r.index + '</td><td class="namecell">' + esc(r.filename) + '</td><td class="titlecell">' + esc(r.title || "—") +
    "</td><td>" + esc((r.sources || []).join(" + ")) + "</td><td>" + esc((r.variants || []).join(" / ") || "—") +
    "</td><td>" + esc(r.bgm || "—") + "</td></tr>"
  ).join("");
  const more = (s.count || 0) > (plan.rows || []).length ? '<p class="hint">仅展示前 ' + (plan.rows || []).length + " 条，实际生成 " + s.count + " 条。</p>" : "";
  const warns = (s.warnings || []).length ? '<ul class="warnlist">' + s.warnings.map((w) => "<li>" + esc(w) + "</li>").join("") + "</ul>" : "";
  box.innerHTML =
    '<div class="summary-grid">' + cells.map((c) => '<div class="cell"><b>' + esc(c[1]) + "</b><span>" + esc(c[0]) + "</span></div>").join("") + "</div>" +
    warns +
    '<div class="tablewrap"><table class="grid"><thead><tr><th>#</th><th>文件名</th><th>标题</th><th>素材顺序</th><th>变体</th><th>配乐</th></tr></thead><tbody>' + rows + "</tbody></table></div>" + more;
}

async function doPlan(silent) {
  try {
    const data = await post("/api/mix/plan", configPayload());
    state.plan = data.plan;
    renderPlan();
    if (!silent) toast("ok", "已推演：" + ((data.plan.summary || {}).count || 0) + " 条成片（详见右侧参数摘要）。");
  } catch (err) {
    showError(err);
  }
}

/* ---- 样例与操作 ---- */

function previewSignature(pv) {
  if (!pv) return "";
  if (pv.status === "ready" || pv.status === "failed") return pv.id + "|" + pv.status + "|" + (pv.error || "");
  return pv.id + "|" + pv.status + "|" + Math.round((Number(pv.progress) || 0) * 50);
}

function renderPreview(force) {
  const card = $("previewCard");
  const box = $("previewBox");
  if (!card || !box) return;
  const pv = state.preview;
  if (!pv) { card.hidden = true; return; }
  card.hidden = false;
  const sig = previewSignature(pv);
  if (!force && sig === state.previewSig) return;
  state.previewSig = sig;
  if (pv.status === "queued" || pv.status === "running") {
    box.innerHTML =
      '<div class="statusline"><span class="chip ' + esc(pv.status) + '">' + (pv.status === "queued" ? "排队中" : "正在生成样例") + "</span>" +
      "<span>" + esc(pv.filename || "") + "</span><span>" + pct(pv.progress) + "</span></div>" +
      '<div class="progress"><div style="width:' + pct(pv.progress) + '"></div></div>' +
      '<p class="hint">只生成第 1 条作为样例，参数与批量生成完全一致。先看效果，再决定是否批量生成。</p>';
    return;
  }
  if (pv.status === "failed") {
    box.innerHTML =
      '<div class="statusline"><span class="chip failed">样例生成失败</span></div>' +
      '<p class="msg error">' + esc(pv.error || "未知错误") + "</p>" +
      (pv.hint ? '<p class="msg hint">下一步：' + esc(pv.hint) + "</p>" : "") +
      (pv.log_tail && pv.log_tail.length ? '<div class="logbox" style="margin-top:8px">' + pv.log_tail.map((l) => "<span>" + esc(l) + "</span>").join("\n") + "</div>" : "");
    return;
  }
  renderPreviewReady(pv, box);
}

function renderPreviewReady(pv, box) {
  const meta = [];
  if (pv.title) meta.push("标题：" + pv.title);
  meta.push("时长 " + fmtDur(pv.duration) + " · 大小 " + fmtBytes(pv.size));
  meta.push("素材：" + (pv.sources || []).join(" + "));
  meta.push("变体：" + ((pv.variants || []).join(" / ") || "无"));
  if (pv.bgm) meta.push("配乐：" + pv.bgm);
  box.innerHTML =
    '<div class="preview-stage"><video controls playsinline preload="metadata" src="' + esc(pv.video_url + "?t=" + Date.now()) + '"></video></div>' +
    '<div class="preview-meta">' + meta.map(esc).join(" ｜ ") + "</div>" +
    '<p class="hint">满意的话，直接点上方「开始批量生成」；参数已按同一份配置保存。</p>';
}

async function doPreview() {
  try {
    const data = await post("/api/mix/preview", configPayload());
    state.preview = data.preview;
    state.previewSig = "";
    renderPreview(true);
    const card = $("previewCard");
    if (card && card.scrollIntoView) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    showError(err);
  }
}

async function doStartMix() {
  if (state.starting) return;
  state.starting = true;
  const btn = $("btnStartMix");
  if (btn) btn.disabled = true;
  try {
    const data = await post("/api/mix/tasks", configPayload());
    state.focusedMix = data.task.id;
    toast("ok", "已创建混剪任务：" + (data.task.name || "") + "。");
    await pollTick();
    const el = $("mixTasks");
    if (el && el.scrollIntoView) el.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showError(err);
  } finally {
    state.starting = false;
    if (btn) btn.disabled = false;
  }
}

async function doSaveTemplate() {
  const name = await askTextDialog({
    title: "保存为模板",
    label: "模板名称",
    placeholder: "例如：9:16 口播混剪 · 10 条",
    maxlength: 40,
    hint: "模板保存当前所有混剪参数，不保存素材文件本身。",
    okLabel: "保存",
  });
  if (!name) return;
  try {
    const data = await post("/api/templates", { name: name, config: configPayload() });
    toast("ok", "模板已保存：" + data.template.name);
    await refreshTemplates();
  } catch (err) {
    showError(err);
  }
}

async function doResetForm() {
  const res = await confirmDialog({ title: "恢复默认参数", text: "会清空当前填写的文件夹、标题表和所有选项（不会删除任何文件）。", okLabel: "恢复默认" });
  if (!res.ok) return;
  state.form = Object.assign({}, DEFAULT_FORM);
  applyFormToInputs();
  saveDraft();
  toast("ok", "已恢复默认参数。");
}

function bindMixActions() {
  $("btnPlan").addEventListener("click", () => doPlan(false));
  $("btnPreview").addEventListener("click", doPreview);
  $("btnStartMix").addEventListener("click", doStartMix);
  $("btnSaveTemplate").addEventListener("click", doSaveTemplate);
  $("btnResetForm").addEventListener("click", doResetForm);
  $("btnClosePlan").addEventListener("click", () => { state.plan = null; renderPlan(); });
  $("btnClosePreview").addEventListener("click", () => { state.preview = null; renderPreview(true); });
  $("templateBox").addEventListener("click", async (ev) => {
    const applyBtn = ev.target.closest("[data-tpl-apply]");
    if (applyBtn) {
      const tpl = state.templates.find((t) => t.id === applyBtn.dataset.tplApply);
      if (tpl) applyTemplate(tpl);
      return;
    }
    const delBtn = ev.target.closest("[data-tpl-del]");
    if (delBtn) {
      const tpl = state.templates.find((t) => t.id === delBtn.dataset.tplDel);
      if (!tpl) return;
      const res = await confirmDialog({ title: "删除模板", text: "确认删除模板「" + tpl.name + "」？不会影响已生成的成片。", okLabel: "删除", danger: true });
      if (!res.ok) return;
      try {
        await del("/api/templates/" + encodeURIComponent(tpl.id));
        toast("ok", "模板已删除。");
        await refreshTemplates();
      } catch (err) { showError(err); }
    }
  });
}

/* =========================================================================
 * 文件夹选择弹窗（读取本机目录，仅用于选择素材文件夹）
 * ========================================================================= */

async function loadFs(path) {
  const q = path ? ("?path=" + encodeURIComponent(path)) : "";
  try {
    state.fs = await api("/api/fs/dirs" + q);
  } catch (err) {
    showError(err);
    return;
  }
  renderFs();
}

function renderFs() {
  const mask = state.fsMask;
  if (!mask) return;
  const body = mask.querySelector("#fsBody");
  if (!body) return;
  const fs = state.fs;
  const picked = mask.querySelector("#fsPicked");
  if (picked) picked.textContent = fs.path ? ("当前：" + fs.path) : "尚未进入文件夹";
  const shortcuts = (fs.shortcuts || []).map((s) =>
    '<button type="button" data-fs="' + esc(s.path) + '" title="' + esc(s.path) + '">' + esc(s.name) + "</button>").join("");
  let entries = "";
  if (fs.parent) entries += '<div class="fs-entry up" data-fs="' + esc(fs.parent) + '"><span class="ico">↑</span>上一级</div>';
  entries += (fs.dirs || []).map((d) =>
    '<div class="fs-entry" data-fs="' + esc(d.path) + '"><span class="ico">▸</span>' + esc(d.name) + "</div>").join("");
  if (!fs.path) entries = '<p class="muted" style="padding:8px">请从左侧快捷入口选择磁盘或目录，或在上方粘贴完整路径。</p>';
  else if (!(fs.dirs || []).length) entries += '<p class="muted" style="padding:8px">这个文件夹里没有子文件夹，可以直接点右下角「选择当前文件夹」。</p>';
  body.innerHTML =
    '<div class="pathbar"><input id="fsPathInput" type="text" value="' + esc(fs.path) + '" placeholder="粘贴文件夹路径，例如 D:\\素材\\正文"><button class="btn small" type="button" id="fsGo">前往</button></div>' +
    '<div class="fs-cols"><div class="fs-side"><h4>快捷入口</h4>' + shortcuts + '</div><div class="fs-main"><h4>文件夹</h4>' + entries + "</div></div>";
  const input = body.querySelector("#fsPathInput");
  const go = () => { const v = input.value.trim(); if (v) loadFs(v); };
  body.querySelector("#fsGo").addEventListener("click", go);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); go(); } });
}

function openFolderPicker(key) {
  const start = String(state.form[key] || "").trim();
  const entry = showModal({
    title: "选择素材文件夹",
    body: '<div id="fsBody"><p class="muted">正在读取文件夹…</p></div>',
    footer: '<span class="muted small" id="fsPicked"></span><span class="spacer"></span><button class="btn" type="button" data-close="1">取消</button><button class="btn primary" type="button" id="fsChoose">选择当前文件夹</button>',
    onMount(mask) {
      state.fsMask = mask;
      mask.querySelector("#fsChoose").addEventListener("click", () => {
        if (!state.fs.path) { toast("error", "还没有进入任何文件夹。", "请先点击左侧快捷入口，或在列表里点进一个文件夹。"); return; }
        state.form[key] = state.fs.path;
        const el = $("f-" + key);
        if (el) el.value = state.fs.path;
        saveDraft();
        updateDraftSummary();
        entry.close();
      });
      mask.querySelector("#fsBody").addEventListener("click", (ev) => {
        const t = ev.target.closest("[data-fs]");
        if (t) loadFs(t.dataset.fs || "");
      });
      loadFs(start);
    },
    onClose() { state.fsMask = null; },
  });
}

/* =========================================================================
 * 混剪任务列表与操作
 * ========================================================================= */

function variantText(variant) {
  if (!variant) return "—";
  const out = [];
  if (variant.mirror) out.push("镜像");
  if (variant.color) out.push("调色");
  const speed = Number(variant.speed);
  if (isFinite(speed) && Math.abs(speed - 1) > 0.001) out.push("变速×" + speed);
  return out.join(" / ") || "—";
}

function progressClass(status) {
  if (status === "completed") return "done";
  if (status === "failed") return "fail";
  if (status === "paused") return "paused";
  return "";
}

async function doMixAction(taskId, action) {
  const labels = { pause: "暂停", resume: "继续", cancel: "停止", retry: "重试失败", open: "打开输出文件夹" };
  if (action === "cancel") {
    const res = await confirmDialog({
      title: "停止混剪任务",
      text: "已完成的成片会保留；正在生成的这一条会中止，未生成的不会再产出。之后可以点「重试失败」继续。",
      okLabel: "停止任务",
      danger: true,
    });
    if (!res.ok) return;
  }
  try {
    if (action === "open") {
      const data = await post("/api/mix/tasks/" + encodeURIComponent(taskId) + "/open-folder", {});
      toast("ok", "已打开输出文件夹：" + data.path);
      return;
    }
    const data = await post("/api/mix/tasks/" + encodeURIComponent(taskId) + "/" + action, {});
    toast("ok", "已" + labels[action] + "：" + ((data.task && data.task.name) || ""));
    await pollTick();
  } catch (err) {
    showError(err);
  }
}

function openVideoModal(url, title) {
  showModal({
    title: title || "成片预览",
    body: '<div class="preview-stage"><video controls autoplay playsinline src="' + esc(url) + '"></video></div>',
  });
}

function mixButtons(t) {
  const st = t.status;
  const id = esc(t.id);
  const btns = [];
  const btn = (action, label, cls) => '<button class="btn small ' + (cls || "") + '" type="button" data-mix-action="' + action + '" data-mix-id="' + id + '">' + label + "</button>";
  if (st === "queued") btns.push(btn("pause", "暂停"));
  if (st === "running") btns.push('<button class="btn small" type="button" data-mix-action="pause" data-mix-id="' + id + '"' + (t.pause_requested ? " disabled" : "") + ">" + (t.pause_requested ? "正在暂停…" : "暂停") + "</button>");
  if (st === "paused") btns.push(btn("resume", "继续", "primary"));
  if (st === "queued" || st === "running" || st === "paused") btns.push(btn("cancel", "停止", "danger"));
  if (st === "partial" || st === "failed" || st === "cancelled" || st === "interrupted") btns.push(btn("retry", "重试失败"));
  if (st !== "queued" && st !== "running") btns.push(btn("open", "打开输出文件夹"));
  if (st === "running") btns.push(btn("open", "打开输出文件夹"));
  return btns.join("");
}

function mixItemRow(t, it, detail, expanded) {
  const index = it.index;
  const st = it.status || "pending";
  const logKey = "mix:" + t.id + ":" + index;
  const isOpen = expanded.has(logKey);
  const src = detail ? (detail.items || []).find((x) => x.index === index) : null;
  let result = "";
  if (st === "success") {
    result = esc((it.width || "?") + "×" + (it.height || "?") + " · " + fmtDur(it.duration) + " · " + fmtBytes(it.size));
  } else if (st === "running") {
    result = '<div class="progress" style="margin:2px 0 0"><div style="width:' + pct(it.progress) + '"></div></div><span class="muted small">' + pct(it.progress) + "</span>";
  } else if (st === "failed") {
    result = '<span class="msg error">' + esc(it.error || "生成失败") + "</span>" + (it.hint ? '<br><span class="muted small">建议：' + esc(it.hint) + "</span>" : "");
  } else if (st === "cancelled") {
    result = '<span class="muted">' + esc(it.error || "已停止") + "</span>";
  } else {
    result = '<span class="muted">等待处理</span>';
  }
  const actions = [];
  actions.push('<button class="btn tiny" type="button" data-mix-log="' + esc(t.id + ":" + index) + '">' + (isOpen ? "收起日志" : "日志") + "</button>");
  if (st === "success") {
    const url = "/api/mix/tasks/" + encodeURIComponent(t.id) + "/items/" + index + "/video";
    actions.push('<button class="btn tiny" type="button" data-video-url="' + esc(url) + '" data-video-title="' + esc(it.filename || "") + '">预览</button>');
  }
  let html =
    '<tr class="' + (isOpen ? "row-open" : "") + '"><td class="num">' + index + '</td>' +
    '<td class="namecell">' + esc(it.filename || "") + '</td>' +
    '<td class="titlecell">' + esc(it.title || "—") + "</td>" +
    "<td>" + chip(st, ITEM_LABELS) + "</td>" +
    '<td class="num">' + result + "</td>" +
    "<td>" + esc(variantText(src ? src.variant : it.variant)) + "</td>" +
    '<td class="nowrap">' + actions.join(" ") + "</td></tr>";
  if (isOpen) {
    const full = src || it;
    const segs = (full.segments || []).map((s) => ({ hook: "钩子", body: "正文", ending: "结尾" }[s.role] || s.role) + "：" + (String(s.file || "").split(/[\\/]/).pop() || "")).join(" ｜ ");
    const metaBits = [];
    if (segs) metaBits.push("素材 " + segs);
    if (full.bgm) metaBits.push("配乐 " + String(full.bgm).split(/[\\/]/).pop());
    if (full.attempts) metaBits.push("尝试 " + full.attempts + " 次");
    if (full.started_at) metaBits.push("开始 " + fmtClock(full.started_at));
    if (full.finished_at) metaBits.push("结束 " + fmtClock(full.finished_at));
    if (full.output_path) metaBits.push("输出 " + full.output_path);
    const log = (full.log_tail || []).map((l) => "<span>" + esc(l) + "</span>").join("\n");
    html += '<tr class="logrow"><td colspan="7"><div class="logmeta">' + esc(metaBits.join(" ｜ ")) + "</div>" +
      '<div class="logbox">' + (log || '<span class="muted">暂无日志输出（任务开始后这里会实时滚动显示处理日志）。</span>') + "</div></td></tr>";
  }
  return html;
}

function mixSignature() {
  const parts = state.mixTasks.map((t) => [t.id, t.status, t.progress, t.pause_requested ? 1 : 0,
    (t.items || []).map((i) => [i.index, i.status, i.progress, i.error].join(",")).join(";")].join("|"));
  const det = Object.keys(state.mixDetail).sort().map((id) => {
    const d = state.mixDetail[id] || {};
    const logs = (d.items || []).reduce((n, it) => n + (it.log_tail || []).length, 0);
    return id + ":" + (d.items || []).length + ":" + logs;
  }).join(";");
  return parts.join("||") + "#" + det + "#" + Array.from(state.expanded).sort().join(",") + "#" + (state.focusedMix || "");
}

function renderMixTasks() {
  const box = $("mixTasks");
  if (!box) return;
  const sig = mixSignature();
  if (sig === state.mixSig) return;
  state.mixSig = sig;
  const tasks = state.mixTasks || [];
  if (!tasks.length) {
    box.innerHTML = '<p class="muted">还没有混剪任务。设置好参数后点击「开始批量生成」。</p>';
    return;
  }
  box.innerHTML = tasks.map((t) => {
    const c = t.counts || {};
    const det = state.mixDetail[t.id] || null;
    const items = (det && det.items) || t.items || [];
    const head =
      '<div class="task-head"><div><div class="task-title">' + chip(t.status) + "<span>" + esc(t.name || "混剪任务") + "</span></div>" +
      '<div class="task-meta">任务 ' + esc(t.id) + " · 创建 " + fmtTime(t.created_at) + " · 成功 " + (c.success || 0) + " / 失败 " + (c.failed || 0) +
      (c.cancelled ? " / 已停止 " + c.cancelled : "") + " / 共 " + (c.total || 0) + " 条 · 总进度 " + pct(t.progress) + "</div></div>" +
      '<div class="task-actions">' + mixButtons(t) + "</div></div>";
    const bar = '<div class="progress ' + progressClass(t.status) + '"><div style="width:' + pct(t.progress) + '"></div></div>';
    const err = (t.error ? '<p class="msg error">' + esc(t.error) + "</p>" : "") + (t.hint ? '<p class="msg hint">下一步：' + esc(t.hint) + "</p>" : "");
    const note = t.status === "paused" ? '<p class="task-paused-note">任务已暂停：当前这一条完成后会停下，点「继续」从下一条接着生成。</p>' : "";
    const rows = items.map((it) => mixItemRow(t, it, det ? det : null, state.expanded)).join("");
    const table = '<div class="tablewrap"><table class="grid"><thead><tr><th>#</th><th>文件名</th><th>标题</th><th>状态</th><th>进度 / 结果</th><th>变体</th><th>操作</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
    return '<div class="task ' + (state.focusedMix === t.id ? "focus" : "") + '">' + head + bar + note + err + table + "</div>";
  }).join("");
}

function toggleExpand(key) {
  if (state.expanded.has(key)) state.expanded.delete(key);
  else state.expanded.add(key);
  state.mixSig = "";
  state.pubSig = "";
  renderMixTasks();
  renderPublishTasks();
  if (state.expanded.has(key)) pollTick();
}

function bindMixTaskList() {
  $("mixTasks").addEventListener("click", async (ev) => {
    const logBtn = ev.target.closest("[data-mix-log]");
    if (logBtn) {
      const parts = logBtn.dataset.mixLog.split(":");
      toggleExpand("mix:" + parts[0] + ":" + parts[1]);
      return;
    }
    const vidBtn = ev.target.closest("[data-video-url]");
    if (vidBtn) { openVideoModal(vidBtn.dataset.videoUrl, vidBtn.dataset.videoTitle || ""); return; }
    const actBtn = ev.target.closest("[data-mix-action]");
    if (actBtn) await doMixAction(actBtn.dataset.mixId, actBtn.dataset.mixAction);
  });
}

/* =========================================================================
 * 成片库
 * ========================================================================= */

function libSignature() {
  return state.library.map((r) => r.id + "|" + r.size).join(",") + "#" + Array.from(state.selected).sort().join(",");
}

function renderLibrary(force) {
  const box = $("libTable");
  if (!box) return;
  const ids = new Set(state.library.map((r) => r.id));
  for (const id of Array.from(state.selected)) if (!ids.has(id)) state.selected.delete(id);
  const sig = libSignature();
  if (!force && sig === state.libSig) return;
  state.libSig = sig;
  const sel = state.selected;
  const countEl = $("libSelCount");
  if (countEl) countEl.textContent = "已选 " + sel.size + " 条";
  const all = $("libSelectAll");
  if (all) {
    all.checked = state.library.length > 0 && sel.size === state.library.length;
    all.indeterminate = sel.size > 0 && sel.size < state.library.length;
  }
  if (!state.library.length) {
    box.innerHTML = '<p class="empty">成片库还是空的。去「混剪工作台」生成几条成片，成功后会自动出现在这里。</p>';
    return;
  }
  const rows = state.library.map((r) =>
    '<tr><td><input type="checkbox" data-lib-check="' + esc(r.id) + '"' + (sel.has(r.id) ? " checked" : "") + "></td>" +
    '<td><button class="lib-thumb-btn" type="button" data-video-url="' + esc(r.video_url) + '" data-video-title="' + esc(r.filename) + '">▶ 预览</button></td>' +
    '<td class="namecell">' + esc(r.filename) + '</td><td class="titlecell">' + esc(r.title || "—") + "</td>" +
    '<td class="num">' + esc((r.width || "?") + "×" + (r.height || "?")) + '</td><td class="num">' + fmtDur(r.duration) + '</td><td class="num">' + fmtBytes(r.size) + "</td>" +
    '<td class="num">' + fmtTime(r.finished_at) + "</td></tr>"
  ).join("");
  box.innerHTML = '<table class="grid"><thead><tr><th></th><th>画面</th><th>文件名</th><th>标题</th><th>分辨率</th><th>时长</th><th>大小</th><th>生成时间</th></tr></thead><tbody>' + rows + "</tbody></table>";
}

function bindLibrary() {
  $("libTable").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-video-url]");
    if (btn) openVideoModal(btn.dataset.videoUrl, btn.dataset.videoTitle || "");
  });
  $("libTable").addEventListener("change", (ev) => {
    const cb = ev.target.closest("[data-lib-check]");
    if (!cb) return;
    if (cb.checked) state.selected.add(cb.dataset.libCheck);
    else state.selected.delete(cb.dataset.libCheck);
    state.libSig = "";
    renderLibrary();
    renderComposer();
  });
  $("libSelectAll").addEventListener("change", () => {
    const on = $("libSelectAll").checked;
    state.selected = new Set(on ? state.library.map((r) => r.id) : []);
    state.libSig = "";
    renderLibrary();
    renderComposer();
  });
  $("btnRefreshLibrary").addEventListener("click", async () => {
    await pollTick();
    toast("ok", "成片库已刷新。");
  });
  $("btnPublishSelected").addEventListener("click", () => {
    if (!state.selected.size) {
      toast("error", "还没有勾选成片。", "在列表左侧勾选要发布的成片，再点「发布所选」。");
      return;
    }
    state.composer.open = true;
    state.composer.accounts = new Set();
    state.composer.titles = {};
    for (const r of state.library) {
      if (state.selected.has(r.id)) state.composer.titles[r.id] = r.title || "";
    }
    state.composer.desc = "";
    state.composer.tags = "";
    state.composer.schedule = "";
    state.pubSig = "";
    setTab("publish");
    renderComposer();
  });
  $("btnCloseComposer").addEventListener("click", () => {
    state.composer.open = false;
    renderComposer();
  });
}

function scheduleToText(v) {
  if (!v) return "";
  return String(v).replace("T", " ").slice(0, 16);
}

function selectedPublishVideos() {
  return state.library.filter((r) => state.selected.has(r.id));
}

function platformsByKey() {
  const m = {};
  ((state.overview && state.overview.platforms) || []).forEach((p) => { m[p.key] = p; });
  return m;
}

function composerSignature() {
  const vids = selectedPublishVideos().map((r) => r.id).join(",");
  const accs = state.accounts.map((a) => a.id + ":" + a.platform + ":" + a.alias).join(",");
  return (state.composer.open ? "1" : "0") + "#" + vids + "#" + accs;
}

function renderComposer(force) {
  const box = $("publishComposer");
  if (!box) return;
  const c = state.composer;
  if (!c.open) { box.hidden = true; return; }
  const videos = selectedPublishVideos();
  if (!videos.length) { c.open = false; box.hidden = true; return; }
  box.hidden = false;
  const descEl = $("pub-desc");
  if (descEl && document.activeElement !== descEl) descEl.value = c.desc || "";
  const tagsEl = $("pub-tags");
  if (tagsEl && document.activeElement !== tagsEl) tagsEl.value = c.tags || "";
  const schedEl = $("pub-schedule");
  if (schedEl && document.activeElement !== schedEl) schedEl.value = c.schedule || "";
  for (const r of videos) if (c.titles[r.id] === undefined) c.titles[r.id] = r.title || "";
  const sig = composerSignature();
  if (!force && sig === state.composerSig) { updateComposerHints(); return; }
  state.composerSig = sig;
  $("composerVideos").innerHTML =
    '<div class="muted small" style="margin-bottom:6px">已选 ' + videos.length + ' 条成片；标题默认取自生成时的标题表，可以在这里逐条修改。</div>' +
    videos.map((r) =>
      '<div class="vid-title-row"><span class="vid-name">' + esc(r.filename) + "</span>" +
      '<div class="field"><input type="text" data-pub-title="' + esc(r.id) + '" maxlength="60" value="' + esc(c.titles[r.id] || "") + '" placeholder="这条成片的发布标题（必填）"></div></div>'
    ).join("");
  renderComposerAccounts();
  updateComposerHints();
}

function renderComposerAccounts() {
  const box = $("pubAccounts");
  if (!box) return;
  const c = state.composer;
  if (!state.accounts.length) {
    box.innerHTML = '<p class="muted">还没有账号。请先到「账号管理」添加账号并扫码完成登录。</p>';
    return;
  }
  box.innerHTML = state.accounts.map((a) => {
    const checked = c.accounts.has(a.id);
    return '<label class="acc-option ' + (checked ? "checked" : "") + '">' +
      '<input type="checkbox" data-pub-acc="' + esc(a.id) + '"' + (checked ? " checked" : "") + ">" +
      "<span><b>" + esc(a.platform_name) + " · " + esc(a.alias) + "</b><small>" +
      esc(ACC_LABELS[a.status] || a.status) + (a.cookie_present ? " · Cookie 已保存" : " · 未检测到 Cookie") + "</small></span></label>";
  }).join("");
}

function updateComposerHints() {
  const c = state.composer;
  const videos = selectedPublishVideos();
  const chosen = state.accounts.filter((a) => c.accounts.has(a.id));
  const pf = platformsByKey();
  const notes = [];
  const seen = new Set();
  for (const a of chosen) {
    if (seen.has(a.platform)) continue;
    seen.add(a.platform);
    const p = pf[a.platform];
    if (p && p.description) notes.push(p.name + "：" + p.description);
  }
  let sh = "定时发布时间最早为当前时间 2 小时后、最远 14 天内；留空表示立即发布。";
  const noSched = chosen.filter((a) => { const p = pf[a.platform]; return p && !p.supports_schedule; });
  if (noSched.length) sh += " 注意：所选账号中的「" + noSched.map((a) => a.platform_name).join("、") + "」不支持定时发布，带定时提交会被拒绝。";
  const shEl = $("scheduleHint");
  if (shEl) shEl.textContent = sh;
  const notesEl = $("pubPlatformNotes");
  if (notesEl) notesEl.innerHTML = notes.map((n) => "<div>" + esc(n) + "</div>").join("");
  const sched = scheduleToText(c.schedule);
  const hintEl = $("pubSubmitHint");
  if (hintEl) {
    hintEl.textContent = videos.length && chosen.length
      ? ("将创建 " + videos.length + " 个发布任务、" + videos.length * chosen.length + " 条账号回执；" + (sched ? "定时 " + sched : "立即发布") + "。")
      : "请先勾选至少一个发布账号。";
  }
}

function bindComposer() {
  const c = state.composer;
  $("composerVideos").addEventListener("input", (ev) => {
    const inp = ev.target.closest("[data-pub-title]");
    if (inp) c.titles[inp.dataset.pubTitle] = inp.value;
  });
  $("pub-desc").addEventListener("input", (ev) => { c.desc = ev.target.value; });
  $("pub-tags").addEventListener("input", (ev) => { c.tags = ev.target.value; });
  $("pub-schedule").addEventListener("input", (ev) => { c.schedule = ev.target.value; updateComposerHints(); });
  $("pubAccounts").addEventListener("change", (ev) => {
    const cb = ev.target.closest("[data-pub-acc]");
    if (!cb) return;
    if (cb.checked) c.accounts.add(cb.dataset.pubAcc);
    else c.accounts.delete(cb.dataset.pubAcc);
    const label = cb.closest(".acc-option");
    if (label) label.classList.toggle("checked", cb.checked);
    updateComposerHints();
  });
  $("btnCreatePublish").addEventListener("click", submitPublish);
}

function rateLimitNoticeHtml(snap, opts) {
  opts = opts || {};
  const alias = snap.alias || "";
  const hms = snap.earliest_hms || "";
  const earliest = snap.earliest_at || "";
  const remain = snap.remaining_minutes || 0;
  let lead;
  if (opts.missed) {
    const orig = snap.previous_wait_until || snap.wait_until || "—";
    lead = "账号「" + esc(alias) + "」的预约原定 " + esc(orig) + "（本地时间）自动发布，但应用当时未运行。";
  } else {
    lead = "账号「" + esc(alias) + "」还在频率保护，约 " + esc(remain) + " 分钟后（" + esc(hms) + "，本地时间）可再发。";
  }
  const detail = snap.message ? '<p class="muted small">' + esc(snap.message) + "</p>" : "";
  const extra = opts.missed
    ? '<p class="hint">现在要立即发送，还是丢弃这次预约？立即发送会按「显式覆盖频率保护」正常记账，并记录一条覆盖事件。</p>'
    : '<p class="hint">「现在仍要发」会立即按显式覆盖提交，正常记账并记录覆盖事件；「到点自动发」会在 ' + esc(earliest) + "（本地时间）自动提交，预约可在下方列表中取消。</p>";
  return '<div class="rate-alert">' + lead + "</div>" + detail + extra;
}

function rateLimitDialog(snap, opts) {
  opts = opts || {};
  return new Promise((resolve) => {
    let done = false;
    const finish = (value) => { if (done) return; done = true; state.decisionDialogOpen = false; resolve(value); };
    state.decisionDialogOpen = true;
    const missed = !!opts.missed;
    const footer = missed
      ? '<button class="btn danger" type="button" data-rl-choice="discard">丢弃</button>' +
        '<button class="btn primary" type="button" data-rl-choice="send_now">立即发送</button>'
      : '<button class="btn" type="button" data-close="1">稍后再说</button>' +
        '<button class="btn danger" type="button" data-rl-choice="override">现在仍要发</button>' +
        '<button class="btn primary" type="button" data-rl-choice="wait">到点自动发</button>';
    const entry = showModal({
      title: missed ? "预约已到点，应用当时未运行" : "频率保护提醒",
      body: rateLimitNoticeHtml(snap, opts),
      footer,
      onMount(mask, ent) {
        mask.querySelectorAll("[data-rl-choice]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const choice = btn.dataset.rlChoice;
            finish(choice);
            ent.close();
          });
        });
      },
      onClose() { finish(null); },
    });
    return entry;
  });
}

async function postPublishDecision(taskId, payload) {
  return post("/api/publish/tasks/" + encodeURIComponent(taskId) + "/decision", payload);
}

async function applyDecisionChoice(task, rc, decision) {
  try {
    await postPublishDecision(task.id, { receipt_id: rc.id, decision });
    if (decision === "override") toast("ok", "已按「现在仍要发」提交。", "会记录一条显式覆盖频率保护事件。");
    else if (decision === "send_now") toast("ok", "已选择立即发送。", "会记录一条显式覆盖频率保护事件。");
    else if (decision === "wait") toast("ok", "已登记到点自动发。", "到点会自动提交，可在「到点自动发预约」中查看或取消。");
    else if (decision === "discard") toast("ok", "已丢弃这次预约。");
    await pollTick();
  } catch (err) {
    showError(err);
  }
}

async function promptTaskDecision(task, rc) {
  const rl = rc.rate_limit || {};
  const missed = !!rl.wait_missed;
  const choice = await rateLimitDialog(rl, { missed });
  if (!choice) return null;
  await applyDecisionChoice(task, rc, choice);
  return choice;
}

function decisionKey(task, rc) {
  const rl = rc.rate_limit || {};
  return [task.id, rc.id, rl.wait_missed ? "missed" : "hit", rl.earliest_at || rl.wait_missed_at || (rl.wait_booking && rl.wait_booking.wait_until) || ""].join(":");
}

function maybePromptNextDecision() {
  if (state.decisionDialogOpen || modalStack.length) return;
  let found = null;
  for (const t of state.pubTasks || []) {
    for (const rc of t.items || []) {
      if (rc.status !== "needs_decision") continue;
      const key = decisionKey(t, rc);
      if (state.decisionShown.has(key)) continue;
      found = { t, rc, key };
      break;
    }
    if (found) break;
  }
  if (!found) return;
  state.decisionShown.add(found.key);
  promptTaskDecision(found.t, found.rc);
}

async function submitPublish() {
  const c = state.composer;
  const videos = selectedPublishVideos();
  if (!videos.length) { toast("error", "没有选中的成片。"); return; }
  let targets = [];
  for (const id of c.accounts) {
    const acc = state.accounts.find((a) => a.id === id);
    if (acc) targets.push({ platform: acc.platform, account_id: acc.id });
  }
  if (!targets.length) {
    toast("error", "请至少勾选一个发布账号。", "还没有账号时，请先到「账号管理」添加并扫码登录。");
    return;
  }
  const btn = $("btnCreatePublish");
  if (btn) btn.disabled = true;
  try {
    const schedule = scheduleToText(c.schedule);
    let decidedTargets = targets.map((t) => Object.assign({}, t));
    let waitCount = 0;
    if (!schedule) {
      // Ask the shared core preflight first: limited accounts are resolved one by
      // one with a reminder dialog (form state is never cleared here); all other
      // accounts proceed normally once the limited ones are resolved.
      const pre = await post("/api/publish/preflight", { targets: decidedTargets });
      const limited = (pre.items || []).filter((x) => x && x.hit);
      let dismissed = false;
      for (const snap of limited) {
        const choice = await rateLimitDialog(snap, { missed: false });
        if (choice !== "override" && choice !== "wait") { dismissed = true; break; }
        const target = decidedTargets.find((x) => x.account_id === snap.account_id);
        if (target) target.rate_limit_decision = choice;
        if (choice === "wait") waitCount += 1;
      }
      if (dismissed) {
        toast("info", "已取消发布，表单内容已保留。", "可修改后重新点击「提交发布任务」。");
        return;
      }
    }
    const items = [];
    for (const r of videos) {
      const title = String(c.titles[r.id] === undefined ? (r.title || "") : c.titles[r.id]).trim();
      if (!title) {
        toast("error", "成片「" + r.filename + "」缺少发布标题。", "标题是平台必填项，请为每条成片填写标题。");
        const inputs = document.querySelectorAll("[data-pub-title]");
        inputs.forEach((inp) => { if (inp.dataset.pubTitle === r.id) inp.focus(); });
        return;
      }
      items.push({
        video_task_id: r.task_id, video_index: r.index, title: title,
        desc: c.desc.trim(), tags: c.tags.trim(), schedule: schedule, targets: decidedTargets,
      });
    }
    const data = await post("/api/publish/tasks", { items: items });
    if (waitCount) {
      toast("ok", "已提交 " + (data.tasks || []).length + " 个发布任务，并登记 " + waitCount + " 个到点自动发预约。", "可到「到点自动发预约」查看或取消。");
    } else {
      toast("ok", "已提交 " + (data.tasks || []).length + " 个发布任务。", "发布按队列顺序执行，可在下方查看每条回执。");
    }
    c.open = false;
    c.accounts = new Set();
    c.titles = {};
    c.desc = "";
    c.tags = "";
    c.schedule = "";
    state.selected = new Set();
    state.libSig = "";
    state.pubSig = "";
    state.composerSig = "";
    renderLibrary(true);
    renderComposer(true);
    await pollTick();
  } catch (err) {
    showError(err);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* =========================================================================
 * 发布任务列表与操作
 * ========================================================================= */

function pubButtons(t) {
  const st = t.status;
  const id = esc(t.id);
  const btns = [];
  const btn = (action, label, cls) => '<button class="btn small ' + (cls || "") + '" type="button" data-pub-action="' + action + '" data-pub-id="' + id + '">' + label + "</button>";
  if (st === "queued") { btns.push(btn("pause", "暂停")); btns.push(btn("cancel", "停止", "danger")); }
  if (st === "running") {
    btns.push('<button class="btn small" type="button" data-pub-action="pause" data-pub-id="' + id + '"' + (t.pause_requested ? " disabled" : "") + ">" + (t.pause_requested ? "正在暂停…" : "暂停") + "</button>");
    btns.push(btn("cancel", "停止", "danger"));
  }
  if (st === "paused") { btns.push(btn("resume", "继续", "primary")); btns.push(btn("cancel", "停止", "danger")); }
  const anyRetry = (t.items || []).some((r) => r.status === "failed" || r.status === "blocked" || r.status === "cancelled");
  if ((st === "partial" || st === "failed" || st === "interrupted" || st === "cancelled") && anyRetry) btns.push(btn("retry", "重试失败"));
  if (st === "needs_decision") btns.push(btn("decide", "处理提醒", "primary"));
  return btns.join("");
}

async function doPubAction(taskId, action) {
  const labels = { pause: "暂停", resume: "继续", cancel: "停止", retry: "重试失败" };
  if (action === "cancel") {
    const res = await confirmDialog({
      title: "停止发布任务",
      text: "已成功的回执会保留；正在提交的账号可能已被平台受理，请到平台后台确认。未发布的账号会标记为已停止。",
      okLabel: "停止任务",
      danger: true,
    });
    if (!res.ok) return;
  }
  if (action === "retry") {
    const res = await confirmDialog({
      title: "重试失败的发布项",
      text: "重试前请先到平台后台确认上次确实没有发出，避免同一条视频重复发布。确认继续重试？",
      okLabel: "确认重试",
    });
    if (!res.ok) return;
  }
  try {
    const data = await post("/api/publish/tasks/" + encodeURIComponent(taskId) + "/" + action, {});
    toast("ok", "已" + labels[action] + "：" + ((data.task && data.task.video_name) || "发布任务"));
    await pollTick();
  } catch (err) {
    showError(err);
  }
}

function pubItemRow(t, rc) {
  const key = "pub:" + t.id + ":" + rc.id;
  const open = state.expanded.has(key);
  const det = state.pubDetail[t.id];
  const full = det ? (det.items || []).find((x) => x.id === rc.id) : null;
  const hint = (full && full.hint) || rc.hint || "";
  const rl = rc.rate_limit || (full && full.rate_limit) || {};
  let msg = esc(rc.message || "");
  if (rc.status === "pending" && (rc.wait_until || (full && full.wait_until))) {
    const wu = rc.wait_until || full.wait_until;
    if (msg.indexOf(wu) < 0) msg += '<br><span class="muted small">预约于 ' + esc(wu) + "（本地时间）自动提交</span>";
  }
  if (rl.wait_booking && rl.wait_booking.submitted_at) {
    msg += '<br><span class="muted small">到点自动发已于 ' + fmtClock(rl.wait_booking.submitted_at) + " 提交</span>";
  }
  const idKey = esc(t.id + ":" + rc.id);
  const rowActs = ['<button class="btn tiny" type="button" data-pub-log="' + idKey + '">' + (open ? "收起日志" : "日志") + "</button>"];
  if (rc.status === "needs_decision") rowActs.push('<button class="btn tiny primary" type="button" data-pub-decide="' + idKey + '">处理提醒</button>');
  if (rc.status === "pending" && (rc.wait_until || (full && full.wait_until))) rowActs.push('<button class="btn tiny" type="button" data-pub-cancel-booking="' + idKey + '">取消预约</button>');
  let html = '<tr class="' + (open ? "row-open" : "") + '"><td>' + esc(rc.platform_name || rc.platform) + "</td><td>" + esc(rc.alias || "") + "</td><td>" + chip(rc.status, RCPT_LABELS) + "</td>" +
    "<td>" + msg +
    (rc.status !== "pending" && rc.returncode !== null && rc.returncode !== undefined ? ' <span class="muted small">（退出码 ' + esc(rc.returncode) + "）</span>" : "") +
    (hint ? '<br><span class="muted small">下一步：' + esc(hint) + "</span>" : "") + "</td>" +
    '<td class="nowrap">' + esc(rc.schedule || "立即") + "</td>" +
    '<td class="nowrap">' + (rc.finished_at ? fmtTime(rc.finished_at) : (rc.started_at ? "开始于 " + fmtClock(rc.started_at) : "—")) + "</td>" +
    "<td>" + rowActs.join(" ") + "</td></tr>";
  if (open) {
    const attempts = (full && full.attempts) || [];
    const attHtml = attempts.length
      ? attempts.map((a, i) => "第 " + (i + 1) + " 次 · " + fmtClock(a.started_at) + " → " + (a.finished_at ? fmtClock(a.finished_at) : "…") +
          " · " + esc(RCPT_LABELS[a.status] || a.status) +
          (a.returncode !== null && a.returncode !== undefined ? " · 退出码 " + esc(a.returncode) : "") +
          (a.message ? " · " + esc(a.message) : "")).join("<br>")
      : "暂无尝试记录。";
    const log = ((full && full.log_tail) || []).map((l) => "<span>" + esc(l) + "</span>").join("").split("</span><span>").join("\n");
    html += '<tr class="logrow"><td colspan="7"><div class="logmeta">' + attHtml +
      (full && full.sau_account ? " ｜ sau 账号：" + esc(full.sau_account) : "") + "</div>" +
      '<div class="logbox">' + (log || '<span class="muted">暂无日志输出（sau 命令开始执行后，这里会实时显示它的输出）。</span>') + "</div></td></tr>";
  }
  return html;
}

function pubSignature() {
  const parts = state.pubTasks.map((t) => JSON.stringify([t.id, t.status, t.pause_requested ? 1 : 0, t.hint || "", t.error || "", t.wait_until || "", t.rate_limit_override ? 1 : 0,
    (t.items || []).map((r) => [r.id, r.status, r.message || "", r.hint || "", r.returncode, r.wait_until || "",
      (r.rate_limit && r.rate_limit.decision) || "", !!(r.rate_limit && r.rate_limit.wait_missed),
      (r.rate_limit && r.rate_limit.earliest_at) || "",
      (r.rate_limit && r.rate_limit.wait_booking && r.rate_limit.wait_booking.submitted_at) || ""])]));
  const det = Object.keys(state.pubDetail).sort().map((id) => {
    const d = state.pubDetail[id] || {};
    const logs = (d.items || []).reduce((n, rc) => n + (rc.log_tail || []).length, 0);
    const atts = (d.items || []).reduce((n, rc) => n + (rc.attempts || []).length, 0);
    return id + ":" + logs + ":" + atts;
  }).join(";");
  const open = Array.from(state.expanded).filter((k) => k.indexOf("pub:") === 0).sort().join(",");
  return parts.join("||") + "#" + det + "#" + open;
}

function renderPublishTasks(force) {
  const box = $("publishTasks");
  if (!box) return;
  const sig = pubSignature();
  if (!force && sig === state.pubSig) return;
  state.pubSig = sig;
  const tasks = state.pubTasks || [];
  if (!tasks.length) {
    box.innerHTML = '<p class="muted">还没有发布任务。去「成片库」勾选成片并点击「发布所选」。</p>';
    return;
  }
  box.innerHTML = tasks.map(pubTaskCard).join("");
}

function pubTaskCard(t) {
  const c = t.counts || {};
  const items = t.items || [];
  const meta = "任务 " + esc(t.id) + " · 成片 " + esc(t.video_name || "") + " · 创建 " + fmtTime(t.created_at) +
    " · " + (t.schedule ? "定时 " + esc(t.schedule) : "立即发布") +
    " · 成功 " + (c.success || 0) + " / 失败 " + (c.failed || 0) +
    (c.blocked ? " / 已拦截 " + c.blocked : "") +
    (c.needs_decision ? " / 待决策 " + c.needs_decision : "") +
    " / 待发布 " + (c.pending || 0) +
    (c.cancelled ? " / 已停止 " + c.cancelled : "") +
    (t.wait_until ? " · 预约 " + esc(t.wait_until) : "");
  const head = '<div class="task-head"><div><div class="task-title">' + chip(t.status) + "<span>" + esc(t.title || t.video_name || "发布任务") + "</span></div>" +
    '<div class="task-meta">' + meta + "</div></div>" + '<div class="task-actions">' + pubButtons(t) + "</div></div>";
  const err = (t.error ? '<p class="msg error">' + esc(t.error) + "</p>" : "") + (t.hint ? '<p class="msg hint">下一步：' + esc(t.hint) + "</p>" : "");
  const rows = items.map((rc) => pubItemRow(t, rc)).join("");
  const table = '<div class="tablewrap"><table class="grid"><thead><tr><th>平台</th><th>账号</th><th>状态</th><th>回执信息</th><th>定时</th><th>时间</th><th>操作</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
  return '<div class="task">' + head + err + table + "</div>";
}

function bookingStateChip(b) {
  const map = {
    waiting: ["queued", "等待到点"],
    due: ["running", "即将自动提交"],
    missed: ["needs_decision", "已错过 · 待选择"],
    due_hit: ["needs_decision", "到点再命中 · 待提醒"],
    needs_decision: ["needs_decision", "待决策"],
  };
  const pair = map[b.state] || ["", b.state || "—"];
  return '<span class="chip ' + esc(pair[0]) + '">' + esc(pair[1]) + "</span>";
}

function bookingRow(b) {
  const acts = [];
  const id = esc(b.id);
  if (b.state === "waiting" || b.state === "due") {
    acts.push('<button class="btn tiny" type="button" data-booking-action="discard" data-booking-id="' + id + '">取消预约</button>');
  } else if (b.state === "missed") {
    acts.push('<button class="btn tiny" type="button" data-booking-action="send_now" data-booking-id="' + id + '">立即发送</button>');
    acts.push('<button class="btn tiny danger" type="button" data-booking-action="discard" data-booking-id="' + id + '">丢弃</button>');
  } else {
    acts.push('<button class="btn tiny primary" type="button" data-booking-action="decide" data-booking-id="' + id + '">处理提醒</button>');
  }
  return "<tr><td>" + esc(b.platform_name || b.platform || "") + "</td><td>" + esc(b.alias || "") + "</td><td>" + esc(b.title || b.video_name || "") + "</td>" +
    '<td class="nowrap">' + esc(b.wait_until || "—") + '</td><td>' + bookingStateChip(b) + '<br><span class="muted small">' + esc(b.message || b.hint || "") + "</span></td>" +
    "<td>" + acts.join(" ") + "</td></tr>";
}

function renderBookings(force) {
  const card = $("publishBookingsCard");
  const box = $("publishBookings");
  if (!card || !box) return;
  const list = state.pubBookings || [];
  card.hidden = !list.length;
  if (!list.length) { box.innerHTML = ""; state.bookingsSig = ""; return; }
  const sig = JSON.stringify(list.map((b) => [b.id, b.state, b.wait_until, b.message, b.hint]));
  if (!force && sig === state.bookingsSig) return;
  state.bookingsSig = sig;
  box.innerHTML = '<div class="tablewrap"><table class="grid"><thead><tr><th>平台</th><th>账号</th><th>成片/标题</th><th>预约提交时间（本地）</th><th>状态</th><th>操作</th></tr></thead><tbody>' +
    list.map(bookingRow).join("") + "</tbody></table></div>";
}

function notifyBookingResults() {
  let seen = [];
  try { seen = JSON.parse(localStorage.getItem("mixfleet_booking_notified") || "[]"); } catch (e) { seen = []; }
  const seenSet = new Set(seen);
  let changed = false;
  for (const t of state.pubTasks || []) {
    for (const rc of t.items || []) {
      const wb = rc.rate_limit && rc.rate_limit.wait_booking;
      if (!wb || !wb.submitted_at) continue;
      if (rc.status !== "success" && rc.status !== "failed") continue;
      const key = t.id + ":" + rc.id + ":" + wb.submitted_at + ":" + rc.status;
      if (seenSet.has(key)) continue;
      seenSet.add(key); changed = true;
      const who = (rc.platform_name || rc.platform || "") + " · " + (rc.alias || "");
      if (rc.status === "success") {
        toast("ok", "到点自动发已完成：" + who, "预约 " + (wb.wait_until || "") + "（本地时间）已自动提交成功" + (t.title ? "：《" + t.title + "》" : "") + "。", 7000);
      } else {
        toast("error", "到点自动发提交失败：" + who, (rc.message || "") + (rc.hint ? "；" + rc.hint : ""), 9000);
      }
    }
  }
  if (changed) {
    try { localStorage.setItem("mixfleet_booking_notified", JSON.stringify(Array.from(seenSet).slice(-200))); } catch (e) {}
  }
}

function bindPublishList() {
  $("publishTasks").addEventListener("click", async (ev) => {
    const logBtn = ev.target.closest("[data-pub-log]");
    if (logBtn) {
      const parts = logBtn.dataset.pubLog.split(":");
      toggleExpand("pub:" + parts[0] + ":" + parts[1]);
      return;
    }
    const decBtn = ev.target.closest("[data-pub-decide]");
    if (decBtn) {
      const parts = decBtn.dataset.pubDecide.split(":");
      const task = state.pubTasks.find((t) => t.id === parts[0]);
      const rc = task && (task.items || []).find((r) => r.id === parts[1]);
      if (task && rc) promptTaskDecision(task, rc);
      return;
    }
    const cancelBtn = ev.target.closest("[data-pub-cancel-booking]");
    if (cancelBtn) {
      const parts = cancelBtn.dataset.pubCancelBooking.split(":");
      const res = await confirmDialog({
        title: "取消到点自动发预约",
        text: "取消后不会再自动提交这条发布；已成功的其它回执不受影响。",
        okLabel: "取消预约",
        danger: true,
      });
      if (!res.ok) return;
      await applyDecisionChoice({ id: parts[0] }, { id: parts[1] }, "discard");
      return;
    }
    const actBtn = ev.target.closest("[data-pub-action]");
    if (!actBtn) return;
    if (actBtn.dataset.pubAction === "decide") {
      const task = state.pubTasks.find((t) => t.id === actBtn.dataset.pubId);
      const rc = task && (task.items || []).find((r) => r.status === "needs_decision");
      if (task && rc) promptTaskDecision(task, rc);
      return;
    }
    await doPubAction(actBtn.dataset.pubId, actBtn.dataset.pubAction);
  });
  const bookingsBox = $("publishBookings");
  if (bookingsBox) {
    bookingsBox.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-booking-action]");
      if (!btn) return;
      const booking = (state.pubBookings || []).find((b) => b.id === btn.dataset.bookingId);
      if (!booking) return;
      const action = btn.dataset.bookingAction;
      if (action === "decide") {
        const task = state.pubTasks.find((t) => t.id === booking.task_id);
        const rc = task && (task.items || []).find((r) => r.id === booking.receipt_id);
        if (task && rc) promptTaskDecision(task, rc);
        else toast("error", "发布任务不存在或已被删除。");
        return;
      }
      if (action === "discard") {
        const res = await confirmDialog({
          title: booking.state === "missed" ? "丢弃错过的预约" : "取消到点自动发预约",
          text: "丢弃/取消后不会再自动提交这条发布；需要时可以在发布表单重新提交。",
          okLabel: booking.state === "missed" ? "丢弃预约" : "取消预约",
          danger: true,
        });
        if (!res.ok) return;
      }
      await applyDecisionChoice({ id: booking.task_id }, { id: booking.receipt_id }, action);
    });
  }
}

/* =========================================================================
 * 账号管理
 * ========================================================================= */

function accountLoginHtml(a) {
  const login = a.login;
  if (!login) return "";
  const st = login.status;
  const tail = (login.log_tail || []).length
    ? '<div class="logbox" style="max-height:120px;margin-top:8px">' + login.log_tail.map((l) => "<span>" + esc(l) + "</span>").join("<br>") + "</div>"
    : "";
  if (st === "running") {
    const qr = login.qr_found
      ? '<img src="/api/accounts/' + encodeURIComponent(a.id) + "/login-qr?t=" + state.qrStamp + '" alt="登录二维码">'
      : "正在启动浏览器并获取二维码…";
    return '<div class="login-box"><div class="qrwrap"><div class="qr">' + qr + "</div>" +
      '<div class="qrtext"><p class="msg">' + esc(login.message || "") + "</p>" +
      '<p class="hint">请用「' + esc(a.platform_name) + "」App 扫码并在手机上确认登录。二维码只在本机显示，登录态只保存在本机。</p>" + tail + "</div></div></div>";
  }
  if (st === "failed") {
    return '<div class="login-box"><p class="msg error">' + esc(login.message || "登录失败") + "</p>" +
      (login.hint ? '<p class="msg hint">下一步：' + esc(login.hint) + "</p>" : "") + tail + "</div>";
  }
  if (st === "succeeded") return '<div class="login-box"><p class="msg ok">' + esc(login.message || "登录成功") + "</p></div>";
  if (st === "cancelled") return '<div class="login-box"><p class="muted small">' + esc(login.message || "已取消登录") + "</p></div>";
  return "";
}

function accountCard(a) {
  const login = a.login || null;
  const busy = !!(login && login.status === "running");
  const head = '<div class="acc-head"><span class="chip">' + esc(a.platform_name) + '</span><span class="alias">' + esc(a.alias) + "</span>" +
    chip(a.status, ACC_LABELS) + (a.checking ? '<span class="chip running">检测中…</span>' : "") + "</div>";
  const sub = "sau 账号：" + esc(a.sau_account) + " · Cookie：" + (a.cookie_present ? "已保存" + (a.cookie_file ? "（" + esc(a.cookie_file) + "）" : "") : "未找到") +
    " · 最近检测：" + (a.last_checked ? fmtTime(a.last_checked) : "从未") + (a.status_message ? "<br>" + esc(a.status_message) : "");
  const id = esc(a.id);
  const btn = (action, label, cls) => '<button class="btn small ' + (cls || "") + '" type="button" data-acc-action="' + action + '" data-acc-id="' + id + '">' + label + "</button>";
  const acts = (busy ? btn("login-cancel", "取消登录", "danger") : btn("login", "扫码登录", "primary")) +
    btn("check", "检测状态") + btn("rename", "重命名") + btn("delete", "删除", "danger");
  return '<div class="acc-card ' + (busy ? "busy" : "") + '">' + head + '<div class="acc-sub">' + sub + '</div><div class="acc-actions">' + acts + "</div>" + accountLoginHtml(a) + "</div>";
}

function accSignature() {
  const busy = state.accounts.some((a) => a.login && a.login.status === "running");
  return JSON.stringify(state.accounts) + (busy ? "#" + state.qrStamp : "");
}

function renderAccounts(force) {
  const box = $("accountsList");
  if (!box) return;
  const sig = accSignature();
  if (!force && sig === state.accSig) return;
  state.accSig = sig;
  const list = state.accounts || [];
  const panel = $("loginPanel");
  if (!list.length) {
    box.innerHTML = '<p class="muted">还没有账号。先在上方选择一个平台并填写本地别名。</p>';
    if (panel) panel.innerHTML = "";
    return;
  }
  box.innerHTML = list.map(accountCard).join("");
  const running = list.filter((a) => a.login && a.login.status === "running");
  if (panel) {
    panel.innerHTML = running.length
      ? '<div class="riskitem" style="margin-bottom:10px"><b>正在等待扫码登录：' + running.map((a) => esc(a.platform_name + " · " + a.alias)).join("、") +
        "</b><span>二维码显示在对应账号卡片中，请打开手机 App 扫码。扫码成功后账号状态会变为「登录有效」。</span></div>"
      : "";
  }
}

function renderPlatformSelect() {
  const sel = $("acc-platform");
  if (!sel) return;
  const plats = (state.overview && state.overview.platforms) || [];
  const cur = sel.value;
  sel.innerHTML = plats.map((p) =>
    '<option value="' + esc(p.key) + '">' + esc(p.name) + "（" + (p.role === "primary" ? "首版支持" : "降级支持") + "）</option>").join("");
  if (cur && plats.some((p) => p.key === cur)) sel.value = cur;
  updatePlatformDesc();
}

function updatePlatformDesc() {
  const sel = $("acc-platform");
  if (!sel) return;
  const plats = (state.overview && state.overview.platforms) || [];
  const p = plats.find((x) => x.key === sel.value);
  const el = $("platformDesc");
  if (el) el.textContent = p ? p.name + "：" + (p.description || "") + "（sau 平台标识：" + p.sau + "）" : "";
}

async function handleAccountAction(action, id) {
  const acc = state.accounts.find((a) => a.id === id);
  if (!acc) { toast("error", "账号不存在或已被删除。"); return; }
  const base = "/api/accounts/" + encodeURIComponent(id);
  try {
    if (action === "login") {
      await post(base + "/login", {});
      toast("ok", "正在启动「" + acc.platform_name + " · " + acc.alias + "」的扫码登录…", "浏览器和二维码准备好需要几秒钟，二维码会显示在账号卡片里。");
      state.qrStamp = Date.now();
      await pollTick();
      return;
    }
    if (action === "login-cancel") {
      await post(base + "/login/cancel", {});
      toast("ok", "已请求取消登录。");
      await pollTick();
      return;
    }
    if (action === "check") {
      await post(base + "/check", {});
      toast("ok", "已开始检测「" + acc.alias + "」的登录状态。");
      await pollTick();
      return;
    }
    if (action === "rename") { await renameAccountFlow(acc); return; }
    if (action === "delete") { await deleteAccountFlow(acc); return; }
  } catch (err) {
    showError(err);
  }
}

async function renameAccountFlow(acc) {
  const name = await askTextDialog({
    title: "重命名账号",
    label: "新的本地别名（" + acc.platform_name + "）",
    value: acc.alias,
    maxlength: 30,
    hint: "只改本工具里的显示别名，不会影响已保存的登录态（Cookie）。",
    okLabel: "保存",
  });
  if (!name || name === acc.alias) return;
  try {
    await patch("/api/accounts/" + encodeURIComponent(acc.id), { alias: name });
    toast("ok", "已重命名为「" + name + "」。");
    await pollTick();
  } catch (err) {
    showError(err);
  }
}

async function deleteAccountFlow(acc) {
  const res = await confirmDialog({
    title: "删除账号",
    text: "确认删除「" + acc.platform_name + " · " + acc.alias + "」？只会移除本工具里的账号记录。",
    okLabel: "删除账号",
    danger: true,
    checkbox: "同时删除本机保存的 Cookie（登录态）",
  });
  if (!res.ok) return;
  try {
    const data = await del("/api/accounts/" + encodeURIComponent(acc.id) + (res.checked ? "?delete_cookie=1" : ""));
    toast("ok", "已删除账号「" + acc.alias + "」。" + (data.cookie_removed ? "本机 Cookie 也已删除。" : (data.cookie_file ? "本机 Cookie 仍保留。" : "")));
    await pollTick();
  } catch (err) {
    showError(err);
  }
}

function bindAccounts() {
  $("acc-platform").addEventListener("change", updatePlatformDesc);
  $("acc-alias").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { ev.preventDefault(); $("btnAddAccount").click(); }
  });
  $("btnAddAccount").addEventListener("click", async () => {
    const platform = $("acc-platform").value;
    const aliasEl = $("acc-alias");
    const alias = aliasEl.value.trim();
    if (!alias) {
      toast("error", "请填写本地别名。", "例如「主号」「小号 A」，用来区分同一平台的不同账号。");
      aliasEl.focus();
      return;
    }
    try {
      const data = await post("/api/accounts", { platform: platform, alias: alias });
      aliasEl.value = "";
      toast("ok", "已添加账号：" + data.account.platform_name + " · " + data.account.alias + "。", "接着点账号卡片上的「扫码登录」。");
      await pollTick();
    } catch (err) {
      showError(err);
    }
  });
  $("accountsList").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("[data-acc-action]");
    if (btn) await handleAccountAction(btn.dataset.accAction, btn.dataset.accId);
  });
  $("btnCheckAll").addEventListener("click", async () => {
    try {
      await post("/api/accounts/check", {});
      toast("ok", "已开始检测全部账号的登录状态。");
      await pollTick();
    } catch (err) { showError(err); }
  });
  $("btnRefreshAccounts").addEventListener("click", async () => {
    await pollTick();
    toast("ok", "账号列表已刷新。");
  });
}

/* =========================================================================
 * 轮询与启动
 * ========================================================================= */

async function refreshTemplates() {
  try {
    const data = await api("/api/templates");
    state.templates = data.templates || [];
    renderTemplates();
  } catch (err) {
    showError(err);
  }
}

function syncOverviewUI() {
  const ov = state.overview;
  if (!ov) return;
  renderBrand();
  renderWarnings();
  renderRiskBoxes();
  renderQueue();
  const psig = (ov.platforms || []).map((p) => p.key + ":" + p.name + ":" + p.description).join("|");
  if (psig !== state.platformSig) {
    state.platformSig = psig;
    renderPlatformSelect();
  }
}

async function collectDetails() {
  const mixNeed = new Set();
  for (const t of state.mixTasks) if (t.id === state.focusedMix || t.status === "running") mixNeed.add(t.id);
  for (const key of state.expanded) if (key.indexOf("mix:") === 0) mixNeed.add(key.split(":")[1]);
  const pubNeed = new Set();
  for (const key of state.expanded) if (key.indexOf("pub:") === 0) pubNeed.add(key.split(":")[1]);
  const jobs = [];
  mixNeed.forEach((id) => jobs.push(api("/api/mix/tasks/" + encodeURIComponent(id)).then((d) => { state.mixDetail[id] = d.task; }).catch(() => {})));
  pubNeed.forEach((id) => jobs.push(api("/api/publish/tasks/" + encodeURIComponent(id)).then((d) => { state.pubDetail[id] = d.task; }).catch(() => {})));
  if (state.preview && (state.preview.status === "queued" || state.preview.status === "running")) {
    const pvId = state.preview.id;
    jobs.push(api("/api/previews/" + encodeURIComponent(pvId)).then((d) => {
      if (state.preview && state.preview.id === pvId) state.preview = d.preview;
    }).catch((err) => {
      if (state.preview && state.preview.id === pvId) {
        state.preview = Object.assign({}, state.preview, { status: "failed", error: err.message || "读取样例状态失败" });
      }
    }));
  }
  await Promise.all(jobs);
  const mixIds = new Set(state.mixTasks.map((t) => t.id));
  Object.keys(state.mixDetail).forEach((id) => { if (!mixIds.has(id)) delete state.mixDetail[id]; });
  const pubIds = new Set(state.pubTasks.map((t) => t.id));
  Object.keys(state.pubDetail).forEach((id) => { if (!pubIds.has(id)) delete state.pubDetail[id]; });
}

async function pollTick() {
  if (state.polling) return;
  state.polling = true;
  try {
    const [ov, lib, mt, pt, bk] = await Promise.all([
      api("/api/overview"), api("/api/library"), api("/api/mix/tasks"), api("/api/publish/tasks"), api("/api/publish/bookings"),
    ]);
    state.overview = ov;
    state.accounts = ov.accounts || [];
    state.library = lib.items || [];
    state.mixTasks = mt.tasks || [];
    state.pubTasks = pt.tasks || [];
    state.pubBookings = bk.bookings || [];
    state.qrStamp = Math.floor(Date.now() / 2500);
    state.lastPollError = "";
    await collectDetails();
    syncOverviewUI();
    renderMixTasks();
    renderPreview();
    renderLibrary();
    renderBookings();
    renderPublishTasks();
    renderComposer();
    renderAccounts();
    if (state.tab === "settings") renderToolsStatus();
    notifyBookingResults();
    maybePromptNextDecision();
  } catch (err) {
    const msg = (err && err.message) || "轮询失败";
    if (state.lastPollError !== msg) {
      state.lastPollError = msg;
      showError(err);
    }
  } finally {
    state.polling = false;
  }
}

function bindGlobalActions() {
  $("btnSaveSettings").addEventListener("click", saveSettings);
  $("btnReloadSettings").addEventListener("click", () => {
    fillSettingsForm();
    const hint = $("settingsHint");
    if (hint) hint.textContent = "已重新载入当前保存的设置。";
    toast("ok", "已重新载入设置。");
  });
  $("btnCanaryTools").addEventListener("click", async () => {
    const hint = $("compatHint");
    try {
      if (hint) {
        hint.hidden = false;
        hint.textContent = "正在逐平台检查登录页与二维码渲染（约 1–3 分钟，会弹出浏览器窗口）…";
      }
      const result = await api("/api/tools/canary", { method: "POST" });
      const report = result.report || {};
      const rows = report.results || [];
      const failed = rows.filter((r) => !r.ok).map((r) => r.name + "（" + r.page + "）");
      if (hint) {
        if (result.degraded) {
          hint.textContent = "canary 降级：探针基础设施不可用（缺少 patchright），结果不可信。";
        } else if (result.ok) {
          hint.textContent = "canary 通过：五个平台登录页与二维码渲染正常。报告已写入数据目录 canary/。";
        } else {
          hint.textContent = "canary 失败，受影响平台：" + failed.join("、");
        }
      }
      toast(result.ok ? "ok" : "error", result.ok ? "五平台 canary 通过。" : "五平台 canary 失败" + (result.degraded ? "（降级）" : "，详见报告。"));
    } catch (err) {
      if (hint) {
        hint.hidden = false;
        hint.textContent = "canary 失败：" + (err && err.message ? err.message : "") + (err && err.hint ? "（" + err.hint + "）" : "");
      }
      toast("error", err && err.message ? err.message : "五平台 canary 失败。");
    }
  });

  $("btnMatrixTools").addEventListener("click", async () => {
    const hint = $("compatHint");
    try {
      if (hint) {
        hint.hidden = false;
        hint.textContent = "正在运行兼容性矩阵（候选浏览器 × 五平台，逐格真实启动，可能需要 10 分钟以上）…";
      }
      const result = await api("/api/tools/compat-matrix", { method: "POST" });
      if (hint) {
        hint.textContent =
          (result.ok ? "兼容性矩阵通过。" : "兼容性矩阵未通过。") +
          (result.degraded ? "（探针降级，候选未验证）" : "") +
          " 报告已写入数据目录 compat-matrix/（report.json + report.md），含各格二维码耗时与失败原因、已知不可解决组合与替代路径。";
      }
      toast(result.ok ? "ok" : "error", result.ok ? "兼容性矩阵通过，报告已生成。" : "兼容性矩阵未通过，详见报告。");
    } catch (err) {
      if (hint) {
        hint.hidden = false;
        hint.textContent = "矩阵失败：" + (err && err.message ? err.message : "") + (err && err.hint ? "（" + err.hint + "）" : "");
      }
      toast("error", err && err.message ? err.message : "兼容性矩阵失败。");
    }
  });

  $("btnRecheckTools").addEventListener("click", async () => {
    try {
      const result = await api("/api/tools/recheck", { method: "POST" });
      state.overview = null;
      await pollTick();
      renderToolsStatus();
      const browser = (result.browser || {});
      toast("ok", "已重新检测工具状态。发布浏览器：" + (browser.selected || "—") + (browser.unverified ? "（未验证）" : "（预检通过）"));
    } catch (err) {
      await pollTick();
      renderToolsStatus();
      toast("error", err && err.message ? err.message : "浏览器预检失败。");
    }
  });
}

async function boot() {
  bindTabs();
  loadDraft();
  applyFormToInputs();
  bindMixForm();
  bindMixActions();
  bindMixTaskList();
  bindLibrary();
  bindComposer();
  bindPublishList();
  bindAccounts();
  bindGlobalActions();
  document.querySelectorAll("[data-browse]").forEach((b) => {
    b.addEventListener("click", () => openFolderPicker(b.dataset.browse));
  });
  await pollTick();
  await refreshTemplates();
  setTab("mix");
  setInterval(() => { pollTick(); }, 1200);
}

document.addEventListener("DOMContentLoaded", boot);

