// 页面操作步骤驱动（回归实验室复核用）：一个无头 Chrome 带会话打开起始页，按顺序在页面里执行若干段 JS（可 await），
// 每步输出一行 JSON（步骤名、返回值、这一步里的页面报错），可选截图。不点真实鼠标，步骤里直接调框架 / 产品的同一套函数。
// 报错留证（12-24）：每步结果的 `errors` 带报错原文、来源文件与行、页面地址、步骤名、时刻；job.error_shots 给了目录就当场截图（每格最多 3 张）。
// `page_errors` 照旧只有这一步里的（判过不过看它），步骤之间、页面加载时的只进 `errors`。
// 用法：node scripts/regression/ui_steps.mjs '<JSON>'，JSON = {base, cookie_domain, sid, start, ready, preload, shots, mobile, width, video, steps: [{name, js, wait_ms, shot, full, file, width, height, pointer}]}
// width：手机宽度（默认 390）；full：截图时把整张表单截全；height：手机宽度时这一步之前把视口高度改成它（模拟安卓键盘弹出整页变矮，0 = 还原 844）
// 实验室站点的域名：SMOKE_CHROME_RULES="MAP erp.regression.localhost 127.0.0.1"
import { DEVTOOLS_PORT_FLAG, devtoolsVersion } from "../smoke/devtools.mjs";
import { HEAD_MENU_NOT_LAST } from "../smoke/head-menu.mjs";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// `@<文件>`：JSON 放在文件里（run.py 这样传）。Linux 单个命令行参数最长 128 KB，步骤多的流程（cowork.recon.run）直接传会报
// Argument list too long（11-16 GitHub 机器上；Mac 没有单参数上限才没暴露）
const arg = process.argv[2] || "{}";
const job = JSON.parse(arg.startsWith("@") ? readFileSync(arg.slice(1), "utf8") : arg);
const chromePath = process.env.SMOKE_CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const profile = mkdtempSync(join(process.env.TMPDIR || tmpdir(), "steps-"));
// 假摄像头：job.video 是 make_barcode_video.py 写的 y4m（条码画面）；不给就用 Chrome 自带的测试画面
const camera = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", ...(job.video ? [`--use-file-for-fake-video-capture=${job.video}`] : [])];
const chrome = spawn(chromePath, ["--headless=new", DEVTOOLS_PORT_FLAG, `--user-data-dir=${profile}`, ...camera,
  ...(process.env.SMOKE_CHROME_RULES ? [`--host-resolver-rules=${process.env.SMOKE_CHROME_RULES}`] : []),
  // 静音但允许页面自己放提示音：步骤里直接调函数、脚本点按钮都不算真人手势，否则保存成功那一声 play() 被浏览器拦下记成页面报错。
  // 只为「脚本点击不算手势」服务：它也会放过「不是用户触发的提示音（例如实时推送来的）被浏览器拦下」这类真问题，那类要在真机上看。
  "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--no-first-run", "--no-default-browser-check", "--window-size=1280,900", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const logs = [];
let ws, seq = 0;
// 报错留证：noted 是还没随某一步打印出去的；截图在报错那一刻就发，takeErrors 等它落盘再交
const noted = [], snapping = [];
let stepName = "page load", pageUrl = "", pageSession, shotCount = 0;
const note = (kind, detail) => {
  const entry = { at: new Date().toISOString(), step: stepName, page: pageUrl.replace(/^https?:\/\/[^/]+/, ""), kind, ...detail };
  noted.push(entry);
  if (!job.error_shots || !pageSession || shotCount >= 3) return;
  // 名字带时刻：一格里跑两遍（手输、相机）用同一个目录，只编号会互相盖掉
  const file = `${entry.at.slice(11, 23).replace(/\D/g, "")}-${++shotCount}-${kind.replace(/\W+/g, "-")}.png`;
  snapping.push(send("Page.captureScreenshot", { format: "png" }, pageSession, 5000).then((shot) => {
    mkdirSync(job.error_shots, { recursive: true });
    writeFileSync(join(job.error_shots, file), Buffer.from(shot.data, "base64"));
    entry.shot = file;
  }).catch(() => {}));  // 页面卡死、连接断了就没有图，报错原文照样留
};
const takeErrors = async () => { await Promise.all(snapping.splice(0)); return noted.splice(0); };
const reported = (request) => {
  try {
    const text = request.postData ?? (request.postDataEntries || []).map((part) => Buffer.from(part.bytes || "", "base64").toString()).join("");
    return text.startsWith("{") ? JSON.parse(text) : Object.fromEntries(new URLSearchParams(text));
  } catch { return {}; }
};
const pending = new Map();
// 每个调试调用都有上限：Chrome 卡住或调试连接断开时，挂起的调用不再无限等下去（11-12 满载时整格卡满 run.py 的 900 秒，
// 杀掉时也看不出卡在哪一步）。超时 / 断开就带着调用名失败，外面按步骤记下、整格停下
const send = (method, params = {}, sessionId, ms = 60000) => {
  const message = { id: ++seq, method, params, ...(sessionId ? { sessionId } : {}) };
  if (!ws || ws.readyState !== 1) return Promise.reject(new Error(`debug connection closed before ${method}`));
  ws.send(JSON.stringify(message));
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(message.id); reject(new Error(`${method} timed out after ${ms / 1000}s`)); }, ms);
    pending.set(message.id, { resolve: (value) => { clearTimeout(timer); resolve(value); },
      reject: (error) => { clearTimeout(timer); reject(error); } });
  });
};
const STEP_MS = 300000;  // 一步页面脚本最多跑这么久（最慢的流程步骤约 100 秒）
try {
  const info = await devtoolsVersion(profile, chrome);
  if (!info) throw new Error(`Chrome did not start: ${chromePath}`);
  ws = new WebSocket(info.webSocketDebuggerUrl);
  // 连上就把这个兜底定时器清掉：不清的话 Node 要等它到点才退出，30 秒内跑完的流程每格都干等到满 30 秒（12-23 全套 702 格里 423 格）
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("debug connection did not open")), 30000);
    ws.addEventListener("open", () => { clearTimeout(timer); resolve(); });
  });
  // 连接断开（Chrome 崩溃 / 被杀）：挂着的调用全部立即失败
  ws.addEventListener("close", () => { for (const [, call] of pending) call.reject(new Error("debug connection closed")); pending.clear(); });
  ws.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      message.error ? reject(new Error(JSON.stringify(message.error))) : resolve(message.result);
    }
    if (message.method === "Runtime.exceptionThrown") {
      const details = message.params.exceptionDetails;
      logs.push(`${details.text} ${details.exception?.description || ""}`.slice(0, 300));
      const top = details.stackTrace?.callFrames?.[0];
      note("exception", { message: `${details.text} ${details.exception?.description || details.exception?.value || ""}`.slice(0, 1500),
        source: details.url || top?.url || "", line: (details.lineNumber ?? top?.lineNumber ?? -1) + 1, column: (details.columnNumber ?? top?.columnNumber ?? -1) + 1 });
    }
    // 页面自己接住、只回传给服务端的报错（`pearnly_core/public/desk/errors.js`）：不算异常，页面上看不出来，可站点 Error Log 会多一条
    if (message.method === "Network.requestWillBeSent" && message.params.request.url.includes("client_errors.report")) {
      const body = reported(message.params.request);
      note("reported", { message: String(body.message || "(no body)").slice(0, 1500), source: body.source || "", line: Number(body.line) || 0,
        column: Number(body.column) || 0, stack: String(body.stack || "").slice(0, 1500), route: body.route || "" });
    }
    if (message.method === "Page.frameNavigated" && !message.params.frame.parentId) pageUrl = message.params.frame.url;
    if (message.method === "Page.navigatedWithinDocument") pageUrl = message.params.url;
    if (message.method === "Page.javascriptDialogOpening") {
      note("native dialog", { message: `${message.params.type} ${String(message.params.message).slice(0, 500)}` });
      logs.push(`native dialog: ${message.params.type} ${String(message.params.message).slice(0, 200)}`);
      send("Page.handleJavaScriptDialog", { accept: false }, message.sessionId).catch(() => {});
    }
  });
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  pageSession = sessionId;
  await send("Runtime.enable", {}, sessionId);
  await send("Page.enable", {}, sessionId);
  await send("Network.enable", { maxTotalBufferSize: 0, maxResourceBufferSize: 0, maxPostDataSize: 20000 }, sessionId);  // 只为看见报错回传的内容，不留响应
  // 浏览器时区按用户所在地（租户默认 Asia/Bangkok，`pearnly_core.provisioning.TENANT_DEFAULT_TIMEZONE`），不随跑的机器：页面按浏览器本地时间
  // 取「当月」，GitHub 机器是 UTC，曼谷 0:00–7:00（UTC 还是前一天）页面取上个月、站点取这个月，月初那几小时「本月」类格假红（12-01）
  await send("Emulation.setTimezoneOverride", { timezoneId: job.timezone || "Asia/Bangkok" }, sessionId);
  // 页面自己的脚本跑之前先注入的一段（流程模块的 PRELOAD）：例如把某个接口放慢、从第一帧起采样页面，看加载途中的样子
  if (job.preload) await send("Page.addScriptToEvaluateOnNewDocument", { source: job.preload }, sessionId);
  await send("Network.setCookie", { name: "sid", value: job.sid, domain: job.cookie_domain, path: "/", secure: false }, sessionId);
  // 手机宽度：job.mobile 为真时按安卓手机模拟（390 × 844、触屏、安卓 Chrome 的 UA），页面按手机判
  if (job.mobile) {
    await send("Emulation.setDeviceMetricsOverride", { width: job.width || 390, height: 844, deviceScaleFactor: 2, mobile: true }, sessionId);
    await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 }, sessionId);
    await send("Emulation.setUserAgentOverride", { userAgent: "Mozilla/5.0 (Linux; Android 14; SM-A556E) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Mobile Safari/537.36" + (job.agent || "") }, sessionId);  // job.agent：接在后面的标识（LINE 小窗）
  }
  await send("Page.navigate", { url: new URL(job.start || "/desk", job.base).href }, sessionId);
  for (let i = 0; i < 100; i++) {
    // 页面就绪：默认等 Desk 起好；不是 Desk 的页面（LINE 手机盘点页等）由 job.ready 给自己的条件
    const ready = job.ready || "!!(window.frappe && frappe.boot && frappe.router && document.readyState === 'complete' && window.frappe.pearnly)";
    const ok = (await send("Runtime.evaluate", { expression: ready, returnByValue: true }, sessionId).catch(() => ({})))?.result?.value;
    if (ok) break;
    await sleep(300);
  }
  await sleep(1500);
  for (const [index, step] of (job.steps || []).entries()) {
    logs.length = 0;
    stepName = step.name;
    console.log(JSON.stringify({ progress: step.name }));  // 被外面整格杀掉时，run.py 据此说卡在哪一步
    // step.width：从这一步起换一个手机宽度（同一格里看 iPhone 375 与三星 412 两档，12-01 冻结列），之后的步骤沿用
    if (job.mobile && step.width) job.width = step.width;
    if (job.mobile && (step.height !== undefined || step.width)) {
      await send("Emulation.setDeviceMetricsOverride", { width: job.width || 390, height: step.height || 844, deviceScaleFactor: 2, mobile: true }, sessionId);
    }
    // step.desktop_width：电脑宽度（非手机）这一格从这一步起换成这个窗口宽度（窄一点的电脑窗口：菜单靠右放不下、子菜单改开在左边，12-15），
    // 之后的步骤沿用；手机宽度的格不受影响
    if (!job.mobile && step.desktop_width) {
      job.desktopWidth = step.desktop_width;  // 整页截图拉高后按它还原，不回到默认 1280
      await send("Emulation.setDeviceMetricsOverride", { width: step.desktop_width, height: 900, deviceScaleFactor: 1, mobile: false }, sessionId);
      await sleep(300);
    }
    // step.pointer：一个算出 [x, y]（视口坐标）的表达式，跑这一步之前把鼠标移过去（悬停底色这类 :hover 状态，12-01 冻结列）
    if (step.pointer) {
      const at = (await send("Runtime.evaluate", { expression: step.pointer, returnByValue: true }, sessionId).catch(() => ({})))?.result?.value;
      if (Array.isArray(at)) { await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: at[0], y: at[1] }, sessionId); await sleep(300); }
    }
    // step.mouse：真鼠标（浏览器自己做命中测试，被遮罩盖住的点不到；页面脚本 dispatchEvent 测不出这类问题，12-15 取日志子菜单）。
    // 每项 {at, click}：at 是算出 [x, y]（视口坐标）的表达式，到这一项时才算（前一项点开的菜单已经出来）；鼠标移过去，click 为真再按下抬起。
    // 算不出坐标（要点的没出来）就跳过这一项，由流程的 judge 按页面结果判
    for (const move of step.mouse || []) {
      const at = (await send("Runtime.evaluate", { expression: move.at, returnByValue: true }, sessionId).catch(() => ({})))?.result?.value;
      if (!Array.isArray(at)) continue;
      const [x, y] = at;
      await send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }, sessionId);
      await sleep(200);
      if (move.click) {
        await send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1 }, sessionId);
        await send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 1 }, sessionId);
        await sleep(400);
      }
    }
    const helper = `window.__headMenu = () => ${HEAD_MENU_NOT_LAST};
      window.__unmark = () => document.querySelectorAll('.__mark').forEach((e) => e.remove());
      window.__mark = (el, n) => { if (!el) return false; const r = el.getBoundingClientRect(); const pad = 4;
        const box = document.createElement('div'); box.className = '__mark';
        Object.assign(box.style, {position: 'fixed', left: (r.left - pad) + 'px', top: (r.top - pad) + 'px', width: (r.width + pad * 2) + 'px',
          height: (r.height + pad * 2) + 'px', border: '3px solid #e00', borderRadius: '6px', zIndex: 2147483647, pointerEvents: 'none'});
        const tag = document.createElement('div'); tag.className = '__mark'; tag.textContent = String(n);
        Object.assign(tag.style, {position: 'fixed', left: Math.max(0, r.left - pad - 14) + 'px', top: Math.max(0, r.top - pad - 14) + 'px',
          width: '26px', height: '26px', borderRadius: '13px', background: '#e00', color: '#fff', font: 'bold 15px/26px sans-serif',
          textAlign: 'center', zIndex: 2147483647, pointerEvents: 'none'});
        document.body.append(box, tag); return true; };
      window.__find = (text, root = document) => [...root.querySelectorAll('a, button, .btn, span, div, li, label')].filter((e) => e.offsetParent
        && (e.innerText || '').trim() === text).sort((a, b) => a.querySelectorAll('*').length - b.querySelectorAll('*').length)[0] || null;`;
    const result = await send("Runtime.evaluate", { expression: `(async () => { ${helper} const p = window.frappe && frappe.pearnly; ${step.js} })()`, awaitPromise: true, returnByValue: true, timeout: 60000 }, sessionId, STEP_MS)
      .catch((error) => ({ exceptionDetails: { exception: { description: String(error) } }, driverError: /timed out|connection/.test(String(error)) }));
    const failed = result.exceptionDetails?.exception?.description || result.result?.value?.error;
    if (failed) note("step error", { message: String(failed).slice(0, 1500) });
    if (step.wait_ms) await sleep(step.wait_ms);
    if (step.shot && job.shots) {
      // step.full：整张表单截全（弹窗 / 页面比一屏长时把视口临时拉到内容的高度，截完还原）
      const tall = step.full ? (await send("Runtime.evaluate", { expression: `(() => { const m = [...document.querySelectorAll('.modal.show .modal-dialog')].pop();
        const main = document.querySelector('.main-section');  // Desk 页面在这一层里滚
        return Math.ceil(Math.max(document.documentElement.scrollHeight, m ? m.getBoundingClientRect().bottom + 40 : 0,
          main ? main.getBoundingClientRect().top + main.scrollHeight : 0)); })()`, returnByValue: true }, sessionId)
        .catch(() => ({})))?.result?.value : 0;
      const width = job.mobile ? (job.width || 390) : (job.desktopWidth || 1280);
      if (tall > (job.mobile ? 844 : 900)) {
        await send("Emulation.setDeviceMetricsOverride", { width, height: Math.min(tall, 6000), deviceScaleFactor: job.mobile ? 2 : 1, mobile: !!job.mobile }, sessionId);
        await sleep(400);
      }
      const shot = await send("Page.captureScreenshot", { format: "png" }, sessionId).catch(() => null);
      if (tall > (job.mobile ? 844 : 900)) {
        if (job.mobile) await send("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 2, mobile: true }, sessionId);
        else if (job.desktopWidth) await send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false }, sessionId);
        else await send("Emulation.clearDeviceMetricsOverride", {}, sessionId);
      }
      if (shot?.data) writeFileSync(join(job.shots, step.file ? `${step.file}.png` : `${index + 1}-${step.name.replace(/[^\w.-]+/g, "_").slice(0, 60)}.png`), Buffer.from(shot.data, "base64"));
    }
    // ERP / Cowork 的字段说明收在标题旁的说明图标里（`pearnly_core/public/desk/field-help.js`）：每一步后看还有没有写在字段下方的，
    // 登记的例外（`data-pearnly-description="inline"`）与密码强度提示不算；顺带记下已在图标里的（运行时清单）
    const help = await send("Runtime.evaluate", { expression: `(() => { if (!(window.frappe && frappe.boot && frappe.boot.pearnly_field_help === "icon")) return {};
      const seen = (e) => e.getClientRects().length > 0;
      const name = (e) => { const c = e.closest(".frappe-control"); return (c && c.dataset.fieldname) || "?"; };
      return {below: [...document.querySelectorAll(".frappe-control .help-box, .grid-description, .form-section-description")]
          .filter((e) => seen(e) && (e.innerText || "").trim() && !e.closest('[data-pearnly-description="inline"], [data-fieldtype="Password"]'))
          .map((e) => name(e) + ": " + (e.innerText || "").trim().slice(0, 80)),
        icons: [...document.querySelectorAll(".pearnly-field-help")].filter(seen).map((e) => name(e) + ": " + (e.getAttribute("aria-label") || ""))}; })()`,
      returnByValue: true }, sessionId).catch(() => ({}));
    // CC 手机页任何画面都不许横向滚动（11-28 iPhone：看不见的测量层把对话区撑到 1000 多 px，整页能左滑走）：根节点，以及
    // 占半屏以上、能横滚的滚动区（对话区这类整页区域；标签条这类刻意横滚的窄条、回复里的表格与代码块不算），可滚宽度都不得大于自身宽度
    const hscroll = job.mobile ? await send("Runtime.evaluate", { expression: `(() => { if (!location.pathname.startsWith("/assistant")) return [];
      const out = []; const root = document.documentElement;
      if (root.scrollWidth > root.clientWidth + 1) out.push("document " + root.scrollWidth + " > " + root.clientWidth);
      for (const el of document.querySelectorAll("body *")) {
        if (el.clientHeight < innerHeight / 2 || el.scrollWidth <= el.clientWidth + 1) continue;
        if (!/auto|scroll/.test(getComputedStyle(el).overflowX) || el.closest(".aui-md, pre")) continue;  // 回复里的表格、代码块本就横滚
        // 说出真正伸出去的元素（查根因用）：被裁剪的祖先（overflow 不是 visible）包住的不算，svg 内部形状不算；最远的三个
        const edge = el.getBoundingClientRect().right; const found = [];
        const clipped = (kid) => { for (let up = kid.parentElement; up && up !== el; up = up.parentElement) {
          if (getComputedStyle(up).overflowX !== "visible") return true; } return false; };
        for (const kid of el.querySelectorAll("*")) {
          if (kid instanceof SVGElement && !(kid instanceof SVGSVGElement)) continue;
          const right = kid.getBoundingClientRect().right;
          if (right > edge + 1 && !clipped(kid)) found.push([right, kid]);
        }
        found.sort((a, b) => b[0] - a[0]);
        const label = (e) => e.getAttribute("data-slot") || e.tagName.toLowerCase() + "." + String(e.className?.baseVal ?? e.className).split(" ").slice(0, 2).join(".");
        const far = found.slice(0, 3).map(([right, kid]) => label(kid) + " +" + Math.round(right - edge) + "px「" + (kid.textContent || "").trim().slice(0, 16) + "」");
        out.push(label(el) + " " + el.scrollWidth + " > " + el.clientWidth + (far.length ? " (" + far.join("; ") + ")" : ""));
      }
      return out; })()`, returnByValue: true }, sessionId).catch(() => ({})) : null;
    // CC 对话里的卡（12-17 用户：卡片一起冒出来、确定过的还像能点）：同一时刻等人答的卡最多一张；答过 / 结束的卡里没有能点的按钮
    // （收起后的展开钮、被拒那几张的「撤回」不算）。只在 CC 页量
    const cards = await send("Runtime.evaluate", { expression: `(() => { if (!location.pathname.startsWith("/assistant")) return null;
      const seen = (e) => e.getClientRects().length > 0;
      const all = [...document.querySelectorAll(".cc-steps-card")].filter((c) => seen(c) && !c.parentElement.closest(".cc-steps-card"));
      const name = (c) => (c.getAttribute("data-slot") || "card") + (c.getAttribute("data-run") ? "#" + c.getAttribute("data-run") : "");
      const asking = all.filter((c) => c.querySelector('[data-phase="ask"]')).map(name);
      const keep = new Set(["cc-card-detail-toggle", "cc-guide-restore"]);
      const live = [];
      for (const c of all) {
        const phase = c.querySelector("[data-phase]")?.getAttribute("data-phase");
        if (!phase || phase === "ask") continue;
        for (const b of c.querySelectorAll("button")) {
          if (b.disabled || !seen(b) || keep.has(b.getAttribute("data-slot") || "") || b.closest('[data-slot="cc-guide-operator"]')) continue;
          live.push(name(c) + " " + phase + ": " + (b.getAttribute("data-slot") || (b.innerText || "").trim().slice(0, 20)));
        }
      }
      return { asking, live }; })()`, returnByValue: true }, sessionId).catch(() => ({}));
    // 页头「…」在最右（12-22）：每一步之后都量，全部流程经过的页面与按钮状态都算
    const headMenu = await send("Runtime.evaluate", { expression: HEAD_MENU_NOT_LAST, returnByValue: true }, sessionId).catch(() => ({}));
    console.log(JSON.stringify({ step: step.name, value: result.result?.value ?? null,
      error: result.exceptionDetails?.exception?.description?.slice(0, 300) || null, page_errors: [...logs],
      field_help: help?.result?.value?.below || [], field_icons: help?.result?.value?.icons || [],
      hscroll: hscroll?.result?.value || [], cards: cards?.result?.value ?? null,
      head_menu: headMenu?.result?.value || [], errors: await takeErrors() }));
    // 页面脚本本身超时或调试连接断了：后面的步骤都跑不了，整格停下（不再耗到外面的总超时）
    // 顺带探一下卡在哪一层：页面还能不能跑一句最简单的脚本（不能 = 页面自己忙死，例如脚本死循环，算产品问题）、浏览器本身还应不应答
    if (result.driverError) {
      const page = await send("Runtime.evaluate", { expression: "1", returnByValue: true }, sessionId, 5000).then(() => "page answers").catch(() => "page hung");
      const browser = await send("Browser.getVersion", {}, undefined, 5000).then(() => "browser answers").catch(() => "browser hung");
      throw new Error(`step "${step.name}": ${result.exceptionDetails.exception.description} (${page}, ${browser})`);
    }
  }
} catch (error) {
  console.log(JSON.stringify({ error: `driver: ${error.message}`, errors: await takeErrors() }));
} finally {
  if (noted.length) console.log(JSON.stringify({ late: true, errors: await takeErrors() }));  // 最后一步之后才冒出来的：不算一步
  try { ws?.close(); } catch {}
  chrome.kill("SIGKILL");
  await sleep(300);
  rmSync(profile, { recursive: true, force: true });
}
