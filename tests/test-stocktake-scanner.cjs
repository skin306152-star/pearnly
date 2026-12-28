// Camera lifecycle without hardware: no duplicate delivery, cancellation, exact QR,
// and late permission resolution. Decoder accuracy remains a real-device check.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
// 读码器本体在共用层，ERP 的扫码动作在 ERP；站点上按这个顺序加载（2026-09-26 去重）。
const source = ['apps/pearnly_core/pearnly_core/public/scan/reader.js',
  'apps/pearnly_core/pearnly_core/public/desk/scan.js',
  'apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/scan.js'].map(path => fs.readFileSync(path, 'utf8')).join('\n');
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture({ acquire, decode, muted = 0, devices = [], ua = 'Mozilla/5.0 (Linux; Android 13) Chrome/106', supported, capture, caps = { torch: true }, permission, native = true, bundled = false } = {}) {
  const callbacks = new Map(), result = [], details = [], errors = [], constraints = [];
  // 反馈那一层看得见的东西：震动次数与放过的音（音效/震动都归"静音"这一位管）。
  const vibrations = [], sounds = [];
  let id = 0, stops = 0;
  const track = { stop: () => stops++, getCapabilities: () => caps,
    applyConstraints: async value => constraints.push(value) };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const video = { readyState: 2, play: async () => {} };
  const hint = { isConnected: true, shown: true, getClientRects() { return this.shown ? [{}] : []; } }, seen = new Set();   // 提示那一句、`visibilitychange` 的监听
  const box = { is_visible: false, msg_area: { text: () => messages.at(-1)?.message || '' }, hide() { this.is_visible = false; } };   // 框架的提示弹窗
  const page = { visibilityState: 'visible', addEventListener: (_type, fn) => seen.add(fn), removeEventListener: (_type, fn) => seen.delete(fn) };
  const $ = () => ({ 0: hint, text() { return this; }, find: () => ({ get: () => video, addClass() {}, removeClass() {}, one() {} }) });
  const p = {}, formats = ['ean_13','ean_8','upc_a','upc_e','code_128','code_39','itf','codabar','qr_code'];
  class Detector {
    static async getSupportedFormats() { if (supported) return supported(); return formats; }
    async detect() { return decode ? decode() : [{ rawValue: '  盘点 QR 001  ', format: 'qr_code' }]; }
  }
  const requests = [], messages = [], scripts = [], prepares = [];
  // 自带的识别器（浏览器没有、或认的码制不全时才载入）：载入脚本就得到同样的接口
  if (bundled) page.createElement = () => ({});
  if (bundled) page.head = { appendChild(script) { scripts.push(script.src);
    window.BarcodeDetectionAPI = { BarcodeDetector: Detector, prepareZXingModule: async config => prepares.push(config) }; script.onload(); } };
  const schedule = callback => { callbacks.set(++id, callback); return id; };
  const cancel = key => callbacks.delete(key);
  const window = { BarcodeDetector: native ? Detector : undefined, isSecureContext: true, setTimeout: schedule, clearTimeout: cancel,
    location: { href: 'https://site.invalid/desk/pearnly-stock-count/C1' } };
  vm.runInNewContext(source, { window, URL, document: page,
    navigator: { userAgent: ua, permissions: permission && { query: permission }, mediaDevices: {
      getUserMedia: value => { requests.push(value); return acquire ? acquire(stream, value) : Promise.resolve(stream); },
      enumerateDevices: async () => devices },
      vibrate: ms => vibrations.push(ms) },
    __: text => text,
    frappe: { provide() {}, pearnly: p,
      utils: { play_sound: name => sounds.push(name) },
      boot: { user: { mute_sounds: muted }, pearnly_liff_id: '2000-abc' },
      ui: capture ? { Capture: capture } : undefined, msgprint: options => { messages.push(options); box.is_visible = true; return box; } },
    $, setTimeout: schedule, clearTimeout: cancel,
  });
  // `p.sounds_muted` 是共享层（`pearnly_core/public/desk/product.js`）给的：这份测试只加载
  // scan.js，所以按同一份契约补一个 —— 判据就是官方那一位 `frappe.boot.user.mute_sounds`。
  p.sounds_muted = () => Boolean(muted);
  const reader = p.scan_reader({ host: {}, on_result: (code, metadata) => {result.push(code);details.push(metadata);}, on_error: error => errors.push(error) });
  return { p, reader, window, messages, hint, page, box, come_back: () => [...seen].forEach(fn => fn()), pending: () => callbacks.size, result, details, errors, constraints, video, vibrations, sounds, requests, scripts, prepares, stops: () => stops,
    async tick() { const next = callbacks.entries().next().value; assert.ok(next); callbacks.delete(next[0]); await next[1](); await flush(); } };
}

(async () => {
  const f = fixture();
  await f.reader.start(); await flush();
  assert.equal(f.result.length, 0);
  await f.tick(); assert.deepEqual(f.result, ['盘点 QR 001']);
  assert.equal(f.details[0].kind, 'qr');
  assert.equal(f.details[0].format, 'qr_code');
  await f.tick(); assert.equal(f.result.length, 1);
  assert.equal(f.reader.has_torch(), true);
  await f.reader.torch(true); assert.equal(f.constraints[0].advanced[0].torch, true);
  f.reader.resume(); await f.tick(); await f.tick(); assert.equal(f.result.length, 2);
  f.reader.stop(); assert.equal(f.stops(), 1); assert.equal(f.video.srcObject, null);
  let grant;
  const late = fixture({ acquire: stream => new Promise(resolve => { grant = () => resolve(stream); }) });
  const pending = late.reader.start(); await flush(); late.reader.stop(); grant(); await pending;
  assert.equal(late.stops(), 1); assert.equal(late.video.srcObject, null);
  // 浏览器没有识别器、或只认二维码：用同源自带的那份，同样连续两帧才算（原来在旧手机盘点页的单测里）
  for (const lacking of [{ bundled: true, native: false }, { bundled: true, supported: async () => ['qr_code'] }]) {
    const own = fixture(lacking);
    await own.reader.start(); await flush();
    assert.deepEqual(own.scripts, ['/assets/pearnly_core/vendor/barcode-detector/ponyfill.js']);
    assert.equal(own.prepares[0].overrides.locateFile('reader.wasm'), '/assets/pearnly_core/vendor/barcode-detector/zxing_reader.wasm');
    assert.equal(own.result.length, 0, 'the first frame alone is not a confirmed result');
    await own.tick(); assert.deepEqual(own.result, ['盘点 QR 001']);
    own.reader.stop(); assert.equal(own.stops(), 1);
  }
  const denied = fixture({ acquire: () => Promise.reject(new Error('permission denied')) });
  await denied.reader.start(); assert.equal(denied.errors.length, 1);
  assert.equal(denied.reader.has_torch(), false);
  let format = 'ean_13';
  const typed = fixture({decode: () => [{rawValue:'8850000009912', format}]});
  await typed.reader.start(); await flush();
  format = 'qr_code';
  await typed.tick(); assert.equal(typed.result.length, 0, 'Identical text in different formats is not a stable detection');
  await typed.tick(); assert.equal(typed.details[0].kind, 'qr', 'Numeric QR must remain QR');
  typed.reader.resume(); format = 'ean_13';
  await typed.tick(); await typed.tick(); assert.equal(typed.details[1].kind, 'barcode');
  typed.reader.resume(); format = 'unknown';
  await typed.tick(); await typed.tick(); assert.equal(typed.details[2].kind, null, 'Unknown formats must not be guessed from text');
  typed.reader.stop();

  // 反馈：读到的那一刻只闪 + 震，**不出声**（出声会变成"一件事两声"）；结果那一声由
  // 调用方在成了/没成的时候放（官方 POS 的口径）。
  const feedback = fixture();
  await feedback.reader.start(); await flush();
  await feedback.tick();
  assert.deepEqual(feedback.result, ['盘点 QR 001']);
  assert.deepEqual(feedback.sounds, [], '读到的瞬间不放音效');
  assert.deepEqual(feedback.vibrations, [60], '读到的瞬间震一下');
  feedback.reader.stop();

  // 账户静音：震动跟音效同一个开关，一起停。
  const quiet = fixture({ muted: 1 });
  await quiet.reader.start(); await flush();
  await quiet.tick();
  assert.deepEqual(quiet.result, ['盘点 QR 001']);
  assert.deepEqual(quiet.vibrations, [], '静音时不震');
  assert.deepEqual(quiet.sounds, [], '静音时也不出声');
  // 结果音：命中 `submit`、没命中 `error`，跟官方 POS 用同两个音（静音与否由官方
  // `play_sound` 自己判断，所以这里只断言我们点的是哪一声）。
  quiet.p.scan_result_sound(true); quiet.p.scan_result_sound(false);
  assert.deepEqual(quiet.sounds, ['submit', 'error']);
  quiet.reader.stop();


  // 相机打不开要说清是哪一类原因（安卓上被拒过权限 / 被占用 / 内置浏览器 / 识别器坏），
  // 不再一律说"请在 HTTPS 页面允许"。
  const named = name => Object.assign(new Error(name), { name });
  const blocked = fixture({ acquire: () => Promise.reject(named('NotAllowedError')) });
  await blocked.reader.start();
  assert.equal(blocked.p.scan_failure(blocked.errors[0]), 'denied');
  assert.equal(blocked.p.scan_failure_text(blocked.errors[0]), 'common.scan.denied_android', 'settings path for an Android browser');
  assert.equal(blocked.requests.length, 1, 'A refused permission is not retried');
  // 在地址栏的图标里改回允许：页面没离开过，听权限变化自己接着扫；还是不允许就不动，取消了就不再叫，旧浏览器不报也不出错
  for (const [states, stop, want] of [[['denied', 'granted', 'granted'], false, 1], [['denied'], false, 0], [['granted'], true, 0], [null, false, 0]]) {
    const heard = new Set(), status = { state: 'denied', addEventListener: (_type, fn) => heard.add(fn), removeEventListener: (_type, fn) => heard.delete(fn) };
    const page = fixture({ permission: async () => { if (!states) throw new TypeError('camera'); return status; } });
    let again = 0;
    const cancel = page.window.PearnlyScan.on_allowed(() => again++);
    await flush();
    if (stop) cancel();
    for (const state of states || []) { status.state = state; [...heard].forEach(fn => fn()); }
    assert.equal(again, want);
  }
  // 直接关掉授权框的（询问 → 允许）、先重置再允许的也自己开，只开一次；LINE 里不听这一条（D-155：没有地址栏图标，一次性授权自己会变状态）
  for (const [from, states, want, ua] of [['granted', ['prompt'], 0], ['prompt', ['granted', 'prompt', 'granted'], 1], ['denied', ['prompt', 'granted'], 1], ['denied', ['prompt'], 0],
    ['denied', ['granted'], 0, 'Mozilla/5.0 (Linux; Android 13; wv) Line/14.1.0 LIFF']]) {
    const heard = new Set(), status = { state: from, addEventListener: (_type, fn) => heard.add(fn), removeEventListener: (_type, fn) => heard.delete(fn) };
    const page = fixture({ permission: async () => status, ...(ua ? { ua } : {}) });
    let again = 0;
    page.window.PearnlyScan.on_allowed(() => again++);
    await flush();
    for (const state of states) { status.state = state; [...heard].forEach(fn => fn()); }
    assert.equal(again, want, `${from} → ${states}${ua ? ' in LINE' : ''}`);
  }
  // 提示接上权限变化：改回允许就重开一次；页面还在后台时不开，切回来才开；提示已被别的内容换掉（人改用手动输入）就不开
  for (const [hidden, connected, before, after] of [[false, true, 1, 1], [true, true, 0, 1], [false, false, 0, 0]]) {
    const heard = new Set(), status = { state: 'denied', addEventListener: (_type, fn) => heard.add(fn), removeEventListener: (_type, fn) => heard.delete(fn) };
    const hinted = fixture({ permission: async () => status });
    let opened = 0;
    hinted.p.scan_hint({ empty() { return this; }, append() { return this; } }, 'denied', () => opened++);
    await flush();
    hinted.hint.isConnected = connected;
    if (hidden) hinted.page.visibilityState = 'hidden';
    status.state = 'granted'; [...heard].forEach(fn => fn());
    assert.equal(opened, before, 'permission allowed');
    hinted.come_back(); hinted.page.visibilityState = 'visible'; hinted.come_back(); hinted.come_back();
    assert.equal(opened, after, 'back to the page');
  }
  // D-160：提示那一格被藏起来了（改用手动输入、正在填数量），切走再切回不开相机
  {
    const page = fixture();
    let opened = 0;
    page.p.scan_hint({ empty() { return this; }, append() { return this; } }, 'denied', () => opened++);
    page.hint.shown = false;
    page.page.visibilityState = 'hidden'; page.come_back(); page.page.visibilityState = 'visible'; page.come_back();
    assert.equal(opened, 0, 'a hint that is hidden does not reopen the camera');
  }
  // D-155：系统授权框弹着时页面算看不见，点「不允许」、框一收又看得见：不是从设置回来，不再要相机；真的去过设置再回来才要
  {
    const page = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; wv) Line/26.20.0 LIFF' });
    let opened = 0;
    page.page.visibilityState = 'hidden';
    page.p.scan_hint({ empty() { return this; }, append() { return this; } }, 'in_line', () => opened++);
    page.page.visibilityState = 'visible'; page.come_back();
    assert.equal(opened, 0, 'the system permission box closing is not a return from the settings');
    page.page.visibilityState = 'hidden'; page.come_back(); page.page.visibilityState = 'visible'; page.come_back(); page.come_back();
    assert.equal(opened, 1);
  }
  // 同是被拒，要人做的不一样：弹窗里点了「不允许」只记在这个网址上，手机系统设置里看不出来；只是关掉弹窗的，重试会再弹
  const key = blocked.window.PearnlyScan.text_key;
  assert.deepEqual([key('denied'), key('denied', 'denied'), key('denied', 'prompt'), key('denied', 'granted'), key('busy', 'denied')],
    ['denied_android', 'denied_site', 'denied_ask', 'denied_android', 'busy']);
  const line = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; wv) Line/14.1.0', acquire: () => Promise.reject(named('NotAllowedError')) });
  await line.reader.start();
  assert.equal(line.p.scan_failure(line.errors[0]), 'in_line');
  const facebook = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13) [FBAN/EMA]', acquire: () => Promise.reject(named('NotAllowedError')) });
  await facebook.reader.start();
  assert.equal(facebook.p.scan_failure(facebook.errors[0]), 'in_app');
  // LINE 没有手机相机权限时，请求既不弹窗也不报错：5 秒后先给提示（读码器继续等），相机后来开了再通知页面收起提示。
  let grant_line;
  const hanging = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; wv) Line/26.15.1',
    acquire: stream => new Promise(resolve => { grant_line = () => resolve(stream); }) });
  const waits = [], starts = [];
  const slow_reader = hanging.p.scan_reader({ host: {}, on_result: () => {}, on_error: error => hanging.errors.push(error),
    on_waiting: reason => waits.push(reason), on_started: () => starts.push(1) });
  const starting = slow_reader.start(); await flush();
  await hanging.tick();
  assert.deepEqual(waits, ['in_line'], 'a hanging camera request inside LINE gets a hint');
  assert.equal(hanging.errors.length, 0, 'the reader keeps waiting');
  grant_line(); await starting;
  assert.equal(starts.length, 1, 'the page hears when the camera finally opens');
  slow_reader.stop();
  const busy = fixture({ acquire: () => Promise.reject(named('NotReadableError')) });
  await busy.reader.start();
  assert.equal(busy.p.scan_failure(busy.errors[0]), 'busy');
  assert.equal(busy.requests.length, 2, 'A busy or picky camera gets one plain retry');
  // 指定后置起不来的机型：按名字挑后置镜头再开一次，成功就照常读码。
  const picky = fixture({
    devices: [{ kind: 'videoinput', deviceId: 'front', label: 'camera2 1, facing front' },
      { kind: 'videoinput', deviceId: 'rear', label: 'camera2 0, facing back' }],
    acquire: (stream, value) => value.video?.facingMode ? Promise.reject(named('OverconstrainedError')) : Promise.resolve(stream),
  });
  await picky.reader.start(); await flush();
  // 每一次都要 1080p（ideal：给不了就给能给的）——只要「后置」很多手机给 640×480，离远了条码读不出（10-23 双摄 iPhone）。
  const SHARP = { width: { ideal: 1920 }, height: { ideal: 1080 } };
  assert.equal(JSON.stringify(picky.requests[0]), JSON.stringify({ video: { facingMode: { ideal: 'environment' }, ...SHARP } }));
  assert.equal(JSON.stringify(picky.requests[1]), JSON.stringify({ video: { deviceId: { exact: 'rear' }, ...SHARP } }));
  assert.equal(picky.errors.length, 0);
  await picky.tick(); assert.deepEqual(picky.result, ['盘点 QR 001']);
  picky.reader.stop();
  // 能连续自动对焦的镜头（安卓 Chrome）打开连续对焦；没有这项能力（iPhone 自己对焦）就不动它。
  const focusing = fixture({ caps: { focusMode: ['manual', 'single-shot', 'continuous'] } });
  await focusing.reader.start(); await flush();
  assert.equal(JSON.stringify(focusing.constraints), JSON.stringify([{ advanced: [{ focusMode: 'continuous' }] }]));
  focusing.reader.stop();
  const fixed = fixture({ caps: {} });
  await fixed.reader.start(); await flush();
  assert.equal(fixed.constraints.length, 0);
  fixed.reader.stop();
  // 识别器加载失败：相机已经打开过也要关掉，原因归到"识别器"，不说成相机的事。
  const broken = fixture({ supported: () => Promise.reject(new Error('module')) });
  await broken.reader.start();
  assert.equal(broken.errors.length, 1);
  assert.equal(broken.p.scan_failure(broken.errors[0]), 'decoder');
  assert.equal(broken.stops(), 1, 'The opened camera is released when the reader cannot load');
  assert.equal(hanging.p.scan_failure(Object.assign(new Error('x'), { name: 'NotAllowedError' })), 'in_line');
  // 转 LIFF：只在 LINE 普通内置浏览器里、配了 LIFF、链接上还没有标记时才转，转一次。
  // LINE 把深链交给 LIFF 时只留第一个参数：转 LIFF 与「接着扫」合在一个参数里。
  assert.equal(hanging.p.scan_to_liff(true), true);
  assert.equal(hanging.window.location.href,
    'https://liff.line.me/2000-abc/desk/pearnly-stock-count/C1?pearnly_liff=scan');
  assert.equal(hanging.p.scan_to_liff(true), false, 'already in LIFF: never bounce twice');
  assert.equal(fixture().p.scan_to_liff(), false, 'outside LINE nothing moves');
  // LINE 普通内置浏览器（安卓 `Line/<版本>/IAB`、iPhone `Line/<版本>`）拿不到相机：要相机前就转 LIFF；LIFF 里（`Line/<版本> LIFF`）照常开相机。
  const iab = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; SM-A146P; wv) Chrome/106 Mobile Safari/537.36 Line/26.15.1/IAB' });
  assert.equal(iab.p.scan_liff_first(true), true);
  assert.equal(iab.window.location.href, 'https://liff.line.me/2000-abc/desk/pearnly-stock-count/C1?pearnly_liff=scan');
  assert.equal(iab.requests.length, 0, 'no camera request in a browser that can never get one');
  const liff = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; SM-A146P; wv) Chrome/106 Mobile Safari/537.36 Line/26.15.1 LIFF' });
  assert.equal(liff.p.scan_liff_first(true), false, 'inside LIFF the camera is used directly');
  const iphone = fixture({ ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Mobile/15E148 Safari Line/26.16.0' });
  assert.equal(iphone.p.scan_liff_first(true), true, 'LINE on iPhone goes to LIFF too (2026-10-23 real device)');
  assert.equal(iphone.requests.length, 0);
  const iphone_liff = fixture({ ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Mobile/15E148 Safari Line/26.16.0 LIFF' });
  assert.equal(iphone_liff.p.scan_liff_first(true), false, 'inside LIFF on iPhone the camera is used directly');
  const safari = fixture({ ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Version/18.7 Mobile/15E148 Safari/604.1' });
  assert.equal(safari.p.scan_liff_first(true), false, 'Safari asks for the camera itself');
  // LIFF 里授权窗可能开着好一会儿（网页的、再到系统给 LINE 的）：不提前提示。
  const asking = fixture({ ua: 'Mozilla/5.0 (Linux; Android 13; wv) Chrome/106 Line/26.15.1 LIFF',
    acquire: () => new Promise(() => {}) });
  const asking_waits = [];
  const asking_reader = asking.p.scan_reader({ host: {}, on_result: () => {}, on_waiting: reason => asking_waits.push(reason) });
  void asking_reader.start(); await flush();
  assert.equal(asking.pending(), 0, 'no hint timer is scheduled inside LIFF');
  assert.equal(asking_waits.length, 0, 'no early hint while a LIFF permission prompt is open');
  asking_reader.stop();
  console.log('PASS camera failures are classified (blocked, LINE, other in-app browser, busy, decoder), a hanging LINE request gets a hint, a picky rear camera is retried by device');
  // 电脑上「拍照」（框架上传器）打不开相机：同一套第 ③ 步提示，不再是笼统的一句。
  class Capture {
    render_stream() { return Promise.reject(Object.assign(new Error('x'), { name: 'NotAllowedError' })); }
    show_for_desktop() { throw new Error('native message'); }
  }
  const photo = fixture({ ua: 'Mozilla/5.0 (Macintosh) Chrome/141', capture: Capture });
  await new Capture().show_for_desktop(); await flush();
  assert.equal(photo.messages[0].message, 'common.scan.denied', 'desktop photo capture gets the settings hint');
  // 改回允许：提示还开着就收起它、接着拍；人已关掉提示就不再开相机
  for (const [closed, want] of [[false, 1], [true, 0]]) {
    const heard = new Set(), status = { state: 'denied', addEventListener: (_type, fn) => heard.add(fn), removeEventListener: (_type, fn) => heard.delete(fn) };
    let allowed = false, shown = 0;
    class Camera {
      constructor() { this.dialog = { show: () => shown++ }; }
      render_stream() { return allowed ? Promise.resolve() : Promise.reject(Object.assign(new Error('x'), { name: 'NotAllowedError' })); }
      show_for_desktop() { throw new Error('native message'); }
    }
    const again = fixture({ ua: 'Mozilla/5.0 (Macintosh) Chrome/141', capture: Camera, permission: async () => status });
    await new Camera().show_for_desktop(); await flush();
    if (closed) again.box.hide();
    allowed = true; status.state = 'granted'; [...heard].forEach(fn => fn()); await flush();
    assert.equal(shown, want); assert.equal(again.box.is_visible, false); assert.equal(again.messages.length, 1);
  }
  // 关掉第一个上传框、在第二个里又被拒：允许后只有第二个接着拍（提示弹窗是同一个、字也一样）
  {
    const heard = new Set(), status = { state: 'denied', addEventListener: (_type, fn) => heard.add(fn), removeEventListener: (_type, fn) => heard.delete(fn) };
    let allowed = false;
    const shown = [];
    class Camera {
      constructor(name) { this.dialog = { show: () => shown.push(name) }; }
      render_stream() { return allowed ? Promise.resolve() : Promise.reject(Object.assign(new Error('x'), { name: 'NotAllowedError' })); }
      show_for_desktop() { throw new Error('native message'); }
    }
    const twice = fixture({ ua: 'Mozilla/5.0 (Macintosh) Chrome/141', capture: Camera, permission: async () => status });
    await new Camera('first').show_for_desktop(); await flush(); twice.box.hide();
    await new Camera('second').show_for_desktop(); await flush();
    allowed = true; status.state = 'granted'; [...heard].forEach(fn => fn()); await flush();
    assert.deepEqual(shown, ['second']);
  }
  console.log('PASS desktop photo capture failures use the same settings hint, and allowing the camera carries on');
  // 手机「摄像头」：官方加进页面的文件框真的藏起来、取消就删（D-158，留着会把整页挤坏）；相机没开起来给第 ③ 步提示，人在相机里按返回的不给（D-157）
  for (const [ua, covered, said] of [['Mozilla/5.0 (Linux; Android 13) Chrome/141', 0, 'common.scan.photo_denied'], ['Mozilla/5.0 (Linux; Android 13; wv) Line/26.20.0 LIFF', 0, ''],  // LINE 里不提示：拒绝后它自己改开相册，分不出来（D-191）
    ['Mozilla/5.0 (Linux; Android 13) Chrome/141', 900, ''], ['Mozilla/5.0 (Linux; Android 13) Chrome/141', 200, ''],  // 相机开了、马上按返回的也不给（D-180）
    ['Mozilla/5.0 (Linux; Android 13) Chrome/141', 'slow', 'common.scan.photo_denied'],  // 看了一会儿授权框才点「不允许」：给（D-180，页面一直看得见）
    ['Mozilla/5.0 (Linux; Android 13; wv) Line/26.20.0 LIFF', 'slow', ''], ['Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) Version/18.7 Mobile/15E148 Safari/604.1', 0, ''], ['Mozilla/5.0 (Linux; Android 13) Chrome/141', 'photo', '']]) {
    const inputs = [];
    class Phone {
      show_for_mobile() {
        const input = Object.assign(new EventTarget(), { style: {}, there: true, remove() { this.there = false; } });
        inputs.push(input); this.input = input;
      }
    }
    const page = fixture({ ua, capture: Phone });
    const one = new Phone();
    for (let round = 1; round <= 3; round++) {
      one.show_for_mobile(); const made = inputs.length; one.show_for_mobile(); assert.equal(inputs.length, made, 'a double tap opens one camera');
      assert.equal(one.input.style.display, 'none');
      if (covered > 0) { page.page.visibilityState = 'hidden'; page.come_back(); await new Promise(resolve => setTimeout(resolve, covered - 150)); page.page.visibilityState = 'visible'; page.come_back(); }
      if (covered === 'slow') await new Promise(resolve => setTimeout(resolve, 1550));   // 系统的授权框开了一阵才点「不允许」
      one.input.dispatchEvent(new Event(covered === 'photo' ? 'change' : 'cancel'));
      assert.deepEqual(page.messages.map(one => one.message), said ? Array(round).fill(said) : []);
      if (covered === 'photo' || covered === 'slow') break;
      assert.equal(one.input, null); assert.equal(inputs.filter(input => input.there).length, 0, 'nothing is left in the page');
    }
  }
  console.log('PASS the phone camera leaves nothing behind when it is cancelled, and says where to allow it when it did not open');
  console.log('PASS two-frame decode, exact QR, pause/resume, torch, stream cleanup and late permission cancellation');
  console.log('PASS decoder format propagation, numeric QR and mixed-format stability');
  console.log('PASS read-time feedback is silent (flash + vibrate only), mute stops the vibration, result sound is submit/error');
})().catch(error => { console.error(error); process.exitCode = 1; });

// 扫码弹窗 `p.scan`（商品、单据选商品、收银台、选择框扫码共用）：Frappe 的 `set_df_property` 会重画 HTML 字段、
// 换掉里面的 <video>。相机开了以后再改画面那一格，画面就接在被换掉的元素上——相机亮着、弹窗一片黑
// （10-15 起所有浏览器都这样，10-23 用户截图 + 无头 Chrome 假摄像头复现）。这里按框架的重画行为模拟：
// 读码器拿到的 <video> 必须就是最后留在弹窗里的那一个。
(async () => {
  const videos = [];
  const make_video = () => { const v = { readyState: 2, play: async () => {}, srcObject: null }; videos.push(v); return v; };
  let current = make_video();
  const track = { stop() {}, getCapabilities: () => ({}) };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  const $ = target => ({ find: () => ({ get: () => target.video(), addClass() {}, removeClass() {}, one() {} }),
    empty() { return this; }, append() { return this; } });
  class Dialog {
    constructor({ fields }) {
      this.fields_dict = {};
      for (const f of fields) this.fields_dict[f.fieldname] = { df: { ...f }, $wrapper: { video: () => current, empty() {}, append() {} } };
    }
    show() {} hide() { this.onhide?.(); }
    set_df_property(name, prop, value) {
      this.fields_dict[name].df[prop] = value;
      if (name === 'reader') current = make_video();   // 框架重画 HTML 字段：换一个新的 <video>
    }
  }
  const p = {};
  class Detector { static async getSupportedFormats() { return ['ean_13','ean_8','upc_a','upc_e','code_128','code_39','itf','codabar','qr_code']; }
    async detect() { return []; } }
  const window = { BarcodeDetector: Detector, isSecureContext: true, setTimeout: () => 0, clearTimeout() {},
    location: { href: 'https://site.invalid/desk/pearnly-products' } };
  vm.runInNewContext(source, { window, URL, $: host => host?.video ? $(host) : $({ video: () => current }),
    navigator: { userAgent: 'Mozilla/5.0 (Windows NT 10.0) Chrome/155', mediaDevices: { getUserMedia: async () => stream, enumerateDevices: async () => [] } },
    __: text => text,
    frappe: { provide() {}, pearnly: p, utils: { play_sound() {}, icon: () => '' }, boot: { user: {} }, ui: { Dialog }, msgprint() {} } });
  p.texts = async () => key => key;
  await p.scan({ kind: 'all', on_result: () => {} });
  await flush(); await flush();
  const shown = current;
  assert.ok(shown.srcObject === stream, 'the camera stream is on the <video> left in the dialog, not on a replaced one');
  console.log('PASS the scan dialog shows its picture area before the camera opens, so the stream stays on the visible <video>');
})().catch(error => { console.error(error); process.exitCode = 1; });

// 页面刚说"这个码不行"（按台管理没登记、服务端不认、查找出错）：`resume(code)` 接着读但跳过这个码——
// 镜头还对着它就不再交回去（10-28 polymer：同一个码每秒被查十几次），读到别的码才放开。
(async () => {
  let seen = 'TC001167';
  const f = fixture({ decode: () => [{ rawValue: seen, format: 'qr_code' }] });
  await f.reader.start(); await flush();
  await f.tick(); await f.tick();
  assert.deepEqual(f.result, ['TC001167']);
  f.reader.resume('TC001167');
  for (let i = 0; i < 6; i++) await f.tick();
  assert.deepEqual(f.result, ['TC001167'], 'the skipped code is not handed back while it stays in view');
  seen = 'P-000099';
  await f.tick(); await f.tick();
  assert.deepEqual(f.result, ['TC001167', 'P-000099'], 'another code is read as usual');
  f.reader.resume();
  seen = 'TC001167';
  await f.tick(); await f.tick();
  assert.deepEqual(f.result, ['TC001167', 'P-000099', 'TC001167'], 'after another code the first one can be read again');
  console.log('PASS resume(code) skips the code the page just turned down until another code is read');
})().catch(error => { console.error(error); process.exitCode = 1; });
