// Demo recorder for MixFleet: drives the real UI in headless Chrome and records the screen
// through CDP Page.startScreencast. Produces raw JPEG frames + timestamps in <outDir>/frames.
// Usage: node tests/record_demo.mjs <baseUrl> <cdpPort> <outDir> <projectRoot> [fps]
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync, existsSync, readFileSync, copyFileSync } from "node:fs";
import { resolve } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const BASE = process.argv[2] || "http://127.0.0.1:8799";
const CDP_PORT = Number(process.argv[3] || 9339);
const OUT_DIR = resolve(process.argv[4] || "runtime/demo");
const ASSETS = process.argv[5] || "";
const FPS = Number(process.argv[6] || 10);
const FRAMES_DIR = resolve(OUT_DIR, "frames");
const CHROME = ["C:/Program Files/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"].find((p) => existsSync(p));
if (!CHROME) { console.error("no chrome found"); process.exit(2); }
for (const dir of [OUT_DIR, FRAMES_DIR]) mkdirSync(dir, { recursive: true });

const userDir = resolve(OUT_DIR, "chrome-profile-" + Date.now());
let chrome = null;
let cdp = null;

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
  chrome = spawn(CHROME, [
    "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--disable-extensions",
    "--hide-scrollbars", "--force-device-scale-factor=1",
    "--remote-debugging-port=" + CDP_PORT, "--remote-allow-origins=*", "--user-data-dir=" + userDir,
    "--window-size=1440,900", "about:blank",
  ], { stdio: "ignore", windowsHide: true });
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
      this.ws.addEventListener("error", () => rej(new Error("ws error")));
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
  while (Date.now() < deadline) {
    if (await evaluate("Boolean(" + expression + ")")) return true;
    await sleep(200);
  }
  throw new Error("waitFor timeout: " + (label || expression));
}

async function click(selector) {
  await evaluate("(function(){var el=document.querySelector(" + JSON.stringify(selector) + "); if(!el) throw new Error('missing " + selector.replace(/'/g, "") + "'); el.click(); return true;})()");
  await sleep(260);
}

async function setInput(id, value) {
  await evaluate("(function(){var el=document.getElementById(" + JSON.stringify(id) + "); if(!el) throw new Error('missing input " + id + "'); el.value=" + JSON.stringify(String(value)) + "; el.dispatchEvent(new Event('input',{bubbles:true})); el.dispatchEvent(new Event('change',{bubbles:true})); return true;})()");
}

async function caption(text) {
  await evaluate("(function(){var el=document.getElementById('demo-caption'); if(!el){el=document.createElement('div'); el.id='demo-caption'; document.body.appendChild(el);} el.textContent=" + JSON.stringify(text) + "; return true;})()");
}

async function scrollTo(selector) {
  await evaluate("(function(){var el=document.querySelector(" + JSON.stringify(selector) + "); if(el) el.scrollIntoView({block:'start', behavior:'smooth'}); return true;})()");
}

let frameNo = 0;
const times = [];
let frameW = 0;
let frameH = 0;

async function run() {
  const wsUrl = await launchChrome();
  cdp = new CDP(wsUrl);
  cdp.handlers.push((msg) => {
    if (msg.method === "Page.screencastFrame") {
      const p = msg.params;
      frameNo += 1;
      const name = "raw_" + String(frameNo).padStart(5, "0") + ".jpg";
      writeFileSync(resolve(FRAMES_DIR, name), Buffer.from(p.data, "base64"));
      times.push({ t: Date.now(), f: name });
      frameW = (p.metadata && p.metadata.deviceWidth) || frameW;
      frameH = (p.metadata && p.metadata.deviceHeight) || frameH;
      cdp.send("Page.screencastFrameAck", { sessionId: p.sessionId }).catch(() => {});
    }
  });
  await cdp.send("Runtime.enable");
  await cdp.send("Page.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", { url: BASE + "/" });
  await waitFor("document.readyState === 'complete'", 10000, "page load");
  await sleep(1200);
  await evaluate("(function(){var s=document.createElement('style'); s.textContent='#demo-caption{position:fixed;left:24px;bottom:22px;z-index:2147483647;background:rgba(15,23,42,.88);color:#fff;font:600 17px/1.4 \"Microsoft YaHei\",\"PingFang SC\",system-ui,sans-serif;padding:12px 20px;border-radius:12px;box-shadow:0 8px 24px rgba(0,0,0,.28);max-width:900px;pointer-events:none;}'; document.head.appendChild(s); return true;})()");
  await cdp.send("Page.startScreencast", { format: "jpeg", quality: 86, maxWidth: 1280, maxHeight: 800, everyNthFrame: 1 });
  await sleep(700);

  // ---- 1. folder picker
  await caption("1/7 选择素材文件夹：钩子 / 正文 / 结尾 / BGM");
  await click('[data-browse="bodies_dir"]');
  await waitFor("!!document.getElementById('fsBody')", 5000, "folder picker modal");
  await waitFor("document.querySelectorAll('#fsBody .fs-entry, #fsBody .fs-side button').length > 0", 6000, "folder picker data");
  await sleep(900);
  await setInput("fsPathInput", ASSETS + "/runtime/dev_assets");
  await click("#fsGo");
  await waitFor("document.getElementById('fsPicked').textContent.indexOf('dev_assets') >= 0", 6000, "picker navigated");
  await sleep(900);
  await click("#fsChoose");
  await waitFor("document.getElementById('f-bodies_dir').value.indexOf('dev_assets') >= 0", 4000, "bodies_dir filled");

  // ---- 2. fill form
  await caption("2/7 设置生成条数、画幅、转场与 TXT 标题表");
  await setInput("f-hooks_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-endings_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-bgm_dir", ASSETS + "/runtime/dev_assets");
  await setInput("f-count", "3");
  await setInput("f-name_prefix", "demo");
  await setInput("f-resolution", "480p");
  await setInput("f-transition", "fade");
  await setInput("f-transition_duration", "0.3");
  await setInput("f-title_mode", "burn");
  await setInput("f-titles_text", "第一条演示标题\n第二条演示标题\n第三条演示标题");
  await click('#segAspect .segbtn[data-value="9:16"]');
  await sleep(900);
  await scrollTo("#btnPlan");
  await evaluate("window.scrollBy(0, -260); true");
  await sleep(1100);

  // ---- 3. plan summary
  await caption("3/7 预览参数摘要与风险提示，确认后再批量生成");
  await click("#btnPlan");
  await waitFor("!document.getElementById('planCard').hidden && document.querySelectorAll('#planBox tbody tr').length >= 3", 8000, "plan rendered");
  await sleep(700);
  await scrollTo("#planCard");
  await sleep(2000);

  // ---- 4. sample preview
  await caption("4/7 先生成一条样例成片，确认画面与标题效果");
  await click("#btnPreview");
  await waitFor("!!document.querySelector('#previewBox video') || !!document.querySelector('#previewBox .chip.failed')", 120000, "preview ready");
  await sleep(600);
  await scrollTo("#previewCard");
  await sleep(2500);

  // ---- 5. batch mix
  await caption("5/7 开始批量混剪：逐条进度、可展开实时日志、可暂停 / 停止 / 重试");
  await click("#btnStartMix");
  await sleep(900);
  await scrollTo("#mixTasks");
  await waitFor("document.querySelector('#mixTasks .task .task-title .chip.completed')", 150000, "mix finished");
  await sleep(700);
  await click("#mixTasks .task [data-mix-log]");
  await waitFor("!!document.querySelector('#mixTasks .task tr.logrow')", 8000, "mix log row");
  await sleep(1000);
  await scrollTo("#mixTasks");
  await sleep(1600);
  await click("#mixTasks .task button[data-video-url]");
  await waitFor("!!document.querySelector('#modalRoot .modal-mask video')", 5000, "video modal");
  await sleep(1500);
  await evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'})); true");
  await sleep(400);

  // ---- 6. library -> publish
  await caption("6/7 成片库：勾选成片，一键发布到多平台多账号");
  await click('.tab[data-tab="library"]');
  await waitFor("document.querySelectorAll('#libTable tbody tr').length >= 3", 8000, "library rows");
  await sleep(1200);
  await click("#libSelectAll");
  await waitFor("document.getElementById('libSelCount').textContent.indexOf('3') >= 0", 3000, "library selected");
  await sleep(500);
  await click("#btnPublishSelected");
  await waitFor("!document.getElementById('publishComposer').hidden && document.querySelectorAll('#pubAccounts [data-pub-acc]').length >= 1", 5000, "composer visible");
  await sleep(600);
  await setInput("pub-desc", "演示：本地混剪后直接发布");
  await setInput("pub-tags", "演示 demo 本地工具");
  await click("#pubAccounts [data-pub-acc]");
  await waitFor("document.querySelectorAll('#pubAccounts .acc-option.checked').length >= 1", 3000, "account checked");
  await sleep(1200);
  await caption("填写描述 / 标签、勾选账号后提交；回执与日志逐条记录");
  await click("#btnCreatePublish");
  await waitFor("!!document.querySelector('#publishTasks .chip.success')", 30000, "publish success");
  await sleep(700);
  await scrollTo("#publishTasks");
  await sleep(800);
  await click("#publishTasks [data-pub-log]");
  await waitFor("!!document.querySelector('#publishTasks tr.logrow')", 6000, "receipt log row");
  await sleep(1600);

  // ---- 7. accounts
  await caption("7/7 账号管理：多账号别名、扫码登录、状态检测、本地 Cookie");
  await click('.tab[data-tab="accounts"]');
  await waitFor("document.querySelectorAll('#accountsList .acc-card').length >= 1", 5000, "account cards");
  await sleep(900);
  await setInput("acc-platform", "douyin");
  await setInput("acc-alias", "小号 A");
  await click("#btnAddAccount");
  await waitFor("document.querySelectorAll('#accountsList .acc-card').length >= 2", 5000, "second account added");
  await sleep(500);
  const secondCard = "#accountsList .acc-card:nth-child(2)";
  await click(secondCard + ' [data-acc-action="login"]');
  await sleep(900);
  await scrollTo(secondCard);
  await caption("扫码登录：界面直接显示二维码，Cookie 只保存在本机");
  await sleep(2400);
  await waitFor("document.querySelector('" + secondCard + "').textContent.indexOf('登录有效') >= 0", 20000, "login succeeded");
  await sleep(900);
  await click("#btnCheckAll");
  await sleep(1800);

  // ---- settings + about
  await caption("设置：FFmpeg / 发布底座 sau / 发布频率保护");
  await click('.tab[data-tab="settings"]');
  await waitFor("document.querySelectorAll('#toolsStatus .tool').length >= 4", 4000, "tools status");
  await sleep(1900);
  await caption("关于：" + await evaluate("document.getElementById('brandName').textContent") + " · 仅限自有内容 · 账号风险自负");
  await click('.tab[data-tab="about"]');
  await waitFor("!!document.querySelector('#aboutBox .about-hero')", 5000, "about rendered");
  await sleep(1900);
  await scrollTo("#aboutBox .about-ops, #footProject");
  await sleep(1600);

  await cdp.send("Page.stopScreencast").catch(() => {});
  await sleep(300);
}

function finish(ok) {
  // Resample raw frames to a constant frame rate so FFmpeg gets a clean image sequence.
  const sampled = resolve(OUT_DIR, "sampled");
  mkdirSync(sampled, { recursive: true });
  const t0 = times.length ? times[0].t : Date.now();
  const t1 = times.length ? times[times.length - 1].t : t0;
  const duration = Math.max(1, (t1 - t0) / 1000);
  const total = Math.max(1, Math.round(duration * FPS));
  for (let i = 0; i < total; i++) {
    const t = t0 + (i * 1000) / FPS;
    let pick = times[0];
    for (const row of times) { if (row.t <= t) pick = row; else break; }
    if (!pick) break;
    copyFileSync(resolve(FRAMES_DIR, pick.f), resolve(sampled, "f_" + String(i + 1).padStart(5, "0") + ".jpg"));
  }
  writeFileSync(resolve(OUT_DIR, "timestamps.json"), JSON.stringify({ fps: FPS, duration, raw: times.length, sampled: total, width: frameW, height: frameH }, null, 2));
  console.log("DEMO_RECORD_" + (ok ? "OK" : "FAIL") + " raw=" + times.length + " sampled=" + total + " duration=" + duration.toFixed(1) + "s fps=" + FPS);
}

run().then(() => finish(true)).catch((err) => {
  console.error("DEMO_RECORD_FAIL", err && err.message);
  try { finish(false); } catch (e) { /* ignore */ }
}).finally(() => {
  try { cdp && cdp.ws.close(); } catch (e) { /* ignore */ }
  try { chrome && chrome.kill(); } catch (e) { /* ignore */ }
  setTimeout(() => process.exit(0), 300);
});
