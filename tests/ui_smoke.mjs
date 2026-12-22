// Headless UI smoke driver for MixFleet (CDP over Chrome --remote-debugging-port).
// Usage: node tests/ui_smoke.mjs <baseUrl> <cdpPort> <shotDir> [projectRootForDevAssets]
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const BASE = process.argv[2] || "http://127.0.0.1:8790";
const CDP_PORT = Number(process.argv[3] || 9333);
const SHOT_DIR = process.argv[4] || "runtime/ui_shots";
const ASSETS = process.argv[5] || "";
const CHROME = ["C:/Program Files/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"].find((p) => existsSync(p));
mkdirSync(SHOT_DIR, { recursive: true });
if (!CHROME) { console.error("no chrome found"); process.exit(2); }

const userDir = resolve(SHOT_DIR, "chrome-profile-" + Date.now());
let chrome = null;

async function tryTarget(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const list = await (await fetch("http://127.0.0.1:" + CDP_PORT + "/json/list")).json();
      const page = list.find((t) => t.type === "page");
      if (page && page.webSocketDebuggerUrl) return page.webSocketDebuggerUrl;
    } catch (e) { /* not ready */ }
    await sleep(250);
  }
  return "";
}

async function launchChrome() {
  const existing = await tryTarget(400);
  if (existing) { console.log("reusing chrome on port", CDP_PORT); return existing; }
  chrome = spawn(CHROME, [
    "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--disable-extensions",
    "--remote-debugging-port=" + CDP_PORT, "--remote-allow-origins=*", "--user-data-dir=" + userDir,
    "--window-size=1440,1000", "about:blank",
  ], { stdio: "ignore", windowsHide: true });
  chrome.on("error", (e) => console.error("chrome spawn error:", e && e.message));
  chrome.on("exit", (code) => { if (code !== null && code !== 0) console.error("chrome exited:", code); });
  const url = await tryTarget(15000);
  if (!url) throw new Error("chrome devtools not reachable on port " + CDP_PORT);
  return url;
}

class CDP {
  constructor(url) {
    this.id = 0;
    this.pending = new Map();
    this.handlers = [];
    this.ws = new WebSocket(url);
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const p = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else p.resolve(msg.result);
      } else if (msg.method) {
        for (const h of this.handlers) h(msg);
      }
    });
    this.opened = new Promise((res, rej) => {
      this.ws.addEventListener("open", res);
      this.ws.addEventListener("error", (e) => rej(new Error("ws error")));
    });
  }
  async send(method, params) {
    await this.opened;
    return new Promise((resolve, reject) => {
      const id = ++this.id;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params: params || {} }));
    });
  }
}

const consoleErrors = [];
const pageErrors = [];
const externalRequests = [];
const badResponses = [];
const reqInfo = new Map();
let cdp;

async function evaluate(expression) {
  const res = await cdp.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true });
  if (res.exceptionDetails) {
    const d = res.exceptionDetails;
    throw new Error("evaluate failed: " + (d.exception && (d.exception.description || d.exception.value) || d.text) + " | expr=" + expression.slice(0, 160));
  }
  return res.result ? res.result.value : undefined;
}

async function waitFor(expression, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  let last;
  while (Date.now() < deadline) {
    last = await evaluate("Boolean(" + expression + ")");
    if (last) return true;
    await sleep(200);
  }
  throw new Error("waitFor timeout: " + (label || expression));
}

async function shot(name) {
  const res = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  writeFileSync(SHOT_DIR + "/" + name + ".png", Buffer.from(res.data, "base64"));
}

async function click(selector) {
  await evaluate("(function(){var el=document.querySelector(" + JSON.stringify(selector) + "); if(!el) throw new Error('missing '+ " + JSON.stringify(JSON.stringify(selector)) + "); el.click(); return true;})()");
  await sleep(250);
}

async function setInput(id, value) {
  await evaluate("(function(){var el=document.getElementById(" + JSON.stringify(id) + "); if(!el) throw new Error('missing input '+ " + JSON.stringify(id) + "); el.value=" + JSON.stringify(String(value)) + "; el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true})); return true;})()");
}

async function toastTexts() {
  return evaluate("Array.from(document.querySelectorAll('#toastRoot .toast')).map(function(t){return t.textContent;}).join(' || ')");
}

async function run() {
  const wsUrl = await launchChrome();
  cdp = new CDP(wsUrl);
  cdp.handlers.push((msg) => {
    if (msg.method === "Runtime.exceptionThrown") {
      const d = msg.params.exceptionDetails || {};
      pageErrors.push((d.exception && (d.exception.description || d.exception.value)) || d.text || "unknown exception");
    }
    if (msg.method === "Runtime.consoleAPICalled" && (msg.params.type === "error" || msg.params.type === "warning")) {
      consoleErrors.push(msg.params.type + ": " + (msg.params.args || []).map((a) => a.value || a.description || "").join(" "));
    }
    if (msg.method === "Network.requestWillBeSent") {
      const url = msg.params.request.url;
      reqInfo.set(msg.params.requestId, msg.params.request.method + " " + url);
      if (!url.startsWith(BASE) && !url.startsWith("data:") && !url.startsWith("about:")) externalRequests.push(url);
    }
    if (msg.method === "Network.responseReceived") {
      const st = msg.params.response.status;
      if (st >= 400) badResponses.push((reqInfo.get(msg.params.requestId) || msg.params.response.url) + " -> " + st);
    }
  });
  await cdp.send("Runtime.enable");
  await cdp.send("Page.enable");
  await cdp.send("Network.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", { url: BASE + "/" });
  await waitFor("document.readyState === 'complete'", 10000, "page load");
  await sleep(1800);
  // ---- 1. initial view
  await evaluate("window.scrollTo(0, 0); true");
  const brand = await evaluate("document.getElementById('brandName').textContent");
  if (brand !== "MixFleet") throw new Error("brand name unexpected: " + brand);
  const foot = await evaluate("document.getElementById('footAuthor').textContent + ' | ' + document.getElementById('footContact').textContent");
  if (!foot || foot.indexOf("署名") < 0) throw new Error("footer brand missing: " + foot);
  if (!(await evaluate("document.getElementById('draftSummary').textContent.indexOf('尚未选择素材') >= 0"))) throw new Error("draft summary should prompt for folder");
  await shot("01_mix_initial");

  // ---- 2. folder picker via /api/fs/dirs
  await click('[data-browse="bodies_dir"]');
  await waitFor("!!document.getElementById('fsBody')", 5000, "folder picker modal");
  await waitFor("document.querySelectorAll('#fsBody .fs-entry, #fsBody .fs-side button').length > 0", 6000, "folder picker data");
  await shot("02_folder_picker_root");
  await setInput("fsPathInput", ASSETS + "/runtime/dev_assets");
  await click("#fsGo");
  await waitFor("document.getElementById('fsPicked').textContent.indexOf('dev_assets') >= 0", 6000, "folder picker navigated");
  await shot("03_folder_picker_assets");
  await click("#fsChoose");
  await waitFor("document.getElementById('f-bodies_dir').value.indexOf('dev_assets') >= 0", 4000, "bodies_dir filled");
  console.log("picker ok:", await evaluate("document.getElementById('f-bodies_dir').value"));
  await sleep(400);
  // ---- 3. fill mix form
  await setInput("f-hooks_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-endings_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-bgm_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-count", "2");
  await setInput("f-name_prefix", "ui");
  await setInput("f-resolution", "480p");
  await setInput("f-transition", "fade");
  await setInput("f-transition_duration", "0.3");
  await setInput("f-title_mode", "burn");
  await setInput("f-titles_text", "第一条 UI 标题\n第二条 UI 标题");
  await click('#segAspect .segbtn[data-value="9:16"]');
  await sleep(300);
  const summary = await evaluate("document.getElementById('draftSummary').textContent");
  if (summary.indexOf("2 条") < 0 || summary.indexOf("烧录标题") < 0) throw new Error("draft summary not updated: " + summary);
  await shot("04_mix_form_filled");

  // ---- 4. plan summary
  await click("#btnPlan");
  await waitFor("!document.getElementById('planCard').hidden && document.querySelectorAll('#planBox tbody tr').length >= 2", 8000, "plan rendered");
  await shot("05_plan_summary");

  // ---- 5. preview one sample
  await click("#btnPreview");
  await waitFor("!!document.querySelector('#previewBox video') || !!document.querySelector('#previewBox .chip.failed')", 120000, "preview sample rendered");
  if (!(await evaluate("!!document.querySelector('#previewBox video')"))) {
    throw new Error("preview failed: " + await evaluate("document.getElementById('previewBox').textContent"));
  }
  await sleep(800);
  await shot("06_preview_ready");

  // ---- 6. start batch mix
  await click("#btnStartMix");
  await waitFor("document.querySelector('#mixTasks .task .task-title .chip.completed')", 150000, "mix task finished");
  await sleep(500);
  const firstMix = await evaluate("document.querySelector('#mixTasks .task').innerText.slice(0, 260)");
  console.log("mix task:", firstMix.replace(/\s+/g, " "));
  if (firstMix.indexOf("ui_001.mp4") < 0) throw new Error("new mix task not at top: " + firstMix);
  await click("#mixTasks .task [data-mix-log]");
  await waitFor("!!document.querySelector('#mixTasks .task tr.logrow')", 8000, "log row expanded");
  await sleep(900);
  await evaluate("document.getElementById('mixTasks').scrollIntoView({block:'start'}); true");
  await sleep(400);
  await shot("07_mix_done_logs");
  // ---- 7. preview video modal from mix task
  await click("#mixTasks .task button[data-video-url]");
  await waitFor("!!document.querySelector('#modalRoot .modal-mask video')", 5000, "video modal");
  await sleep(700);
  await shot("08_video_modal");
  await evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'})); true");
  await sleep(300);

  // ---- 8. library and publish composer
  await click('.tab[data-tab="library"]');
  await waitFor("document.querySelectorAll('#libTable tbody tr').length >= 2", 6000, "library rows");
  await sleep(300);
  await shot("09_library");
  await click("#libSelectAll");
  await waitFor("document.getElementById('libSelCount').textContent.indexOf('2') >= 0", 3000, "library selected");
  await click("#btnPublishSelected");
  await waitFor("!document.getElementById('publishComposer').hidden && document.querySelectorAll('#pubAccounts [data-pub-acc]').length >= 1", 5000, "composer visible");
  await setInput("pub-desc", "UI 冒烟测试描述");
  await setInput("pub-tags", "测试 demo");
  await click("#pubAccounts [data-pub-acc]");
  await waitFor("document.querySelectorAll('#pubAccounts .acc-option.checked').length >= 1", 3000, "account checked");
  await sleep(300);
  await shot("10_publish_composer");
  await click("#btnCreatePublish");
  await waitFor("!!document.querySelector('#publishTasks .chip.success')", 30000, "publish receipt success");
  await sleep(600);
  await evaluate("document.getElementById('publishTasks').scrollIntoView({block:'start'}); true");
  await sleep(300);
  await shot("11_publish_done");
  await click("#publishTasks [data-pub-log]");
  await waitFor("!!document.querySelector('#publishTasks tr.logrow')", 6000, "receipt log expanded");
  await sleep(900);
  await shot("12_publish_logs");
  // ---- 9. accounts tab
  await click('.tab[data-tab="accounts"]');
  await waitFor("document.querySelectorAll('#accountsList .acc-card').length >= 1", 5000, "account cards");
  await sleep(300);
  await shot("13_accounts");
  await setInput("acc-platform", "douyin");
  await setInput("acc-alias", "小号 A");
  await click("#btnAddAccount");
  await waitFor("document.querySelectorAll('#accountsList .acc-card').length >= 2", 5000, "second account added");
  const secondCard = "#accountsList .acc-card:nth-child(2)";
  await click(secondCard + ' [data-acc-action="login"]');
  await sleep(700);
  await shot("14_login_running");
  await waitFor("document.querySelector('" + secondCard + "').textContent.indexOf('登录有效') >= 0", 20000, "login succeeded");
  await sleep(400);
  await shot("15_login_done");
  // ---- 10. rename + delete second account
  await click(secondCard + ' [data-acc-action="rename"]');
  await waitFor("!!document.getElementById('dlg-text')", 3000, "rename dialog");
  await evaluate("document.getElementById('dlg-text').value='小号 B'; true");
  await click("#dlg-ok");
  await waitFor("document.querySelector('" + secondCard + "').textContent.indexOf('小号 B') >= 0", 5000, "renamed");
  await click(secondCard + ' [data-acc-action="delete"]');
  await waitFor("!!document.getElementById('dlg-ok')", 3000, "delete dialog");
  await evaluate("(function(){var c=document.getElementById('dlg-check'); if(c) c.checked=true; return true;})()");
  await click("#dlg-ok");
  await waitFor("document.querySelectorAll('#accountsList .acc-card').length === 1", 5000, "account deleted");
  await click("#btnCheckAll");
  await sleep(1800);
  await shot("16_accounts_after_check");

  // ---- 11. settings + about
  await click('.tab[data-tab="settings"]');
  await waitFor("document.querySelectorAll('#toolsStatus .tool').length >= 4", 4000, "tools status");
  await sleep(300);
  await shot("17_settings");
  await click('.tab[data-tab="about"]');
  await waitFor("!!document.querySelector('#aboutBox .about-hero')", 5000, "about rendered");
  await sleep(300);
  await shot("18_about");

  // ---- 12. privacy / errors
  if (externalRequests.length) throw new Error("external requests detected: " + JSON.stringify(externalRequests.slice(0, 5)));
  if (pageErrors.length) throw new Error("page errors: " + JSON.stringify(pageErrors));
  const errs = consoleErrors.filter((e) => !/favicon/i.test(e));
  if (errs.length) throw new Error("console errors: " + JSON.stringify(errs));
  console.log("toasts:", (await toastTexts()).slice(0, 300));
}

run().then(async () => {
  console.log("UI_SMOKE_OK");
  process.exit(0);
}).catch(async (err) => {
  console.error("UI_SMOKE_FAIL", err && err.message);
  try { await shot("zz_failure"); } catch (e) { /* ignore */ }
  console.log("pageErrors:", JSON.stringify(pageErrors));
  console.log("consoleErrors:", JSON.stringify(consoleErrors));
  console.log("toasts:", await toastTexts().catch(() => "n/a"));
  console.log("badResponses:", JSON.stringify(badResponses));
  process.exit(1);
}).finally(() => {
  try { chrome.kill(); } catch (e) { /* ignore */ }
});
