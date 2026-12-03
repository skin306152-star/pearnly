// 手机键盘不盖住正在填的格（public/desk/keyboard.js）：可见区（visualViewport）变小时，聚焦的格被滚进
// 「可见区减去贴顶 / 贴底条」里；整页、弹窗里的滚动容器、贴底操作条、安卓整页变矮四种情况。
// 带建议列表的格（Link 选择框）摆到可见区上部三分之一、下面留给列表。
// 不该动的：电脑（非触屏）一行不执行、没聚焦文字格时可见区变化不动、勾选框 / 只读 / 日期格不动、人自己滚动不拉回、键盘收起后弹窗变量清掉。
// iOS App 内嵌网页（LINE 等内置浏览器）：元素坐标原点跟着可见区走、offsetTop 仍报几百，可见区按探针实际位置算。
// 弹窗里的日期格：摆它时不让 Frappe 弹窗的滚动把它失焦。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync('apps/pearnly_core/pearnly_core/public/desk/keyboard.js', 'utf8');

// 一个只够这份脚本用的假页面：元素有父子、样式、在页面里的位置；整页滚动与容器滚动都改它们在屏幕上的位置。
function page({ layout = 800, meta = 'width=device-width, initial-scale=1', coarse = true, documentHeight = layout } = {}) {
  const listeners = {}, viewListeners = {}, windowListeners = {}, timers = [];
  // origin：元素坐标原点比布局视口低多少（Safari / 安卓为 0；iOS App 内嵌网页是可见区顶端，等于 offsetTop）
  const state = { scrollY: 0, scrolledBy: [], scrolledTo: [], origin: 0, frames: [] };
  const element = (props) => {
    const el = {
      tagName: 'DIV', parentElement: null, style: { position: 'static', overflowY: 'visible' }, readOnly: false, disabled: false,
      isContentEditable: false, isConnected: true, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
      top: 0, height: 40,  // 在父元素内容里的位置（父是整页时就是页面坐标）
      ...props,
    };
    el.getAttribute = (name) => (el.attrs || {})[name] ?? null;
    el.addEventListener = () => {}; el.removeEventListener = () => {};
    el.setAttribute = (name, value) => { el.attrs = { ...(el.attrs || {}), [name]: value }; };
    el.removeAttribute = (name) => { const { [name]: _, ...rest } = el.attrs || {}; el.attrs = rest; };
    el.closest = (selector) => { for (let n = el; n; n = n.parentElement) if ((n.className || '').split(' ').includes(selector.slice(1))) return n; return null; };
    el.contains = (other) => { for (let n = other; n; n = n.parentElement) if (n === el) return true; return false; };
    el.getBoundingClientRect = () => {
      let top = el.top;
      let node = el;
      for (; node.parentElement && node.parentElement !== body; node = node.parentElement) {
        top += node.parentElement.top - node.parentElement.scrollTop;
      }
      if (node.style.position !== 'fixed') top -= state.scrollY;
      top -= state.origin;
      return { top, bottom: top + el.height, height: el.height, left: 0, width: 360 };
    };
    return el;
  };
  const body = element({ tagName: 'BODY' });
  const root = {
    clientHeight: layout, clientWidth: 360, classList: { set: new Set(), toggle(name, on) { on ? this.set.add(name) : this.set.delete(name); }, add(name) { this.set.add(name); }, remove(name) { this.set.delete(name); } },
    style: { vars: {}, setProperty(name, value) { this.vars[name] = value; }, removeProperty(name) { delete this.vars[name]; } },
  };
  const covers = [];  // 贴顶 / 贴底条：elementFromPoint 命中它们
  const viewport = { name: 'viewport', content: meta };
  // 探针：fixed，top / height 取 --pearnly-visible-top / height（与 product.css 的弹窗外框同一组变量）
  const probes = [];
  body.appendChild = (el) => { el.parentElement = body; probes.push(el); };
  const document = {
    documentElement: root, body, activeElement: body, scrollingElement: { scrollHeight: documentHeight },
    createElement: () => {
      const el = element({ style: { position: 'fixed', overflowY: 'visible' } });
      el.remove = () => { probes.splice(probes.indexOf(el), 1); el.parentElement = null; };
      el.getBoundingClientRect = () => {
        const top = parseFloat(root.style.vars['--pearnly-visible-top'] ?? '0') - state.origin;
        const height = parseFloat(root.style.vars['--pearnly-visible-height'] ?? String(layout));
        return { top, bottom: top + height, height, left: 0, width: 1 };
      };
      return el;
    },
    querySelector: (selector) => (selector === 'meta[name="viewport"]' ? viewport : null),
    addEventListener: (name, fn) => { listeners[name] = fn; },
    elementFromPoint: (x, y) => covers.find((el) => { const r = el.getBoundingClientRect(); return y >= r.top && y < r.bottom; }) || body,
  };
  const view = {
    height: layout, width: 360, offsetTop: 0, offsetLeft: 0, scale: 1,
    addEventListener: (name, fn) => { viewListeners[name] = fn; },
  };
  const window = {
    visualViewport: view, getComputedStyle: (el) => el.style, matchMedia: (query) => ({ matches: query === '(pointer: coarse)' && coarse }),
    setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout: () => {},
    scrollBy: (x, y) => { state.scrollY += y; state.scrolledBy.push(y); },
    scrollTo: (x, y) => { state.scrollY = y; state.scrolledTo.push(y); },
    get scrollY() { return state.scrollY; },
    get innerHeight() { return state.innerHeight ?? layout; },
    addEventListener: (name, fn) => { windowListeners[name] = fn; },
    requestAnimationFrame: (fn) => { state.frames.push(fn); },
  };
  // 时钟：state.clock 给了就用它（测「收起 1.5 秒之后」），否则真时间
  vm.runInNewContext(source, { window, document, Date: { now: () => state.clock ?? Date.now() } });
  const flush = () => { while (timers.length || state.frames.length) (timers.shift() || state.frames.shift())(); };
  return {
    body, root, view, viewport, state, covers, element, flush, listeners, viewListeners, probes,
    focus(el, from = null) { document.activeElement = el; listeners.focusin({ target: el, relatedTarget: from }); flush(); },
    // 焦点从 from 移到 el：浏览器先发 focusout（定时器里才看 activeElement），再发 focusin
    move(from, el) { listeners.focusout({}); document.activeElement = el; listeners.focusin({ target: el, relatedTarget: from }); flush(); },
    press(el) { document.activeElement = el; listeners.focusin({ target: el }); },  // 聚焦后不等定时器（浏览器紧接着自己滚）
    blur() { document.activeElement = body; listeners.focusout({}); flush(); },
    keyboard(height, top = 0) { view.height = height; view.offsetTop = top; viewListeners.resize(); flush(); },
    scrollView() { viewListeners.scroll(); flush(); },
  };
}
const input = (p, props) => p.element({ tagName: 'INPUT', type: 'text', parentElement: p.body, ...props });
const inside = (rect, top, bottom) => rect.top >= top && rect.bottom <= bottom;

test('a computer (no coarse pointer) runs nothing: no meta change, no listeners', () => {
  const p = page({ coarse: false });
  assert.equal(p.viewport.content, 'width=device-width, initial-scale=1');
  assert.deepEqual(Object.keys(p.listeners), []);
  assert.deepEqual(Object.keys(p.viewListeners), []);
});

test('viewport meta gets interactive-widget once', () => {
  assert.equal(page().viewport.content, 'width=device-width, initial-scale=1, interactive-widget=resizes-content');
  const kept = page({ meta: 'width=device-width, interactive-widget=resizes-content' });
  assert.equal(kept.viewport.content, 'width=device-width, interactive-widget=resizes-content');
});

test('a field on the page is scrolled above the keyboard, and only then', () => {
  const p = page();
  const field = input(p, { top: 700 });
  p.focus(field);
  assert.deepEqual(p.state.scrolledBy, [], 'no keyboard yet: nothing moves');
  assert.ok(!p.root.classList.set.has('pearnly-keyboard-open'));
  p.keyboard(400);
  assert.ok(inside(field.getBoundingClientRect(), 8, 392), JSON.stringify(field.getBoundingClientRect()));
  assert.ok(p.root.classList.set.has('pearnly-keyboard-open'));
  assert.equal(p.root.style.vars['--pearnly-visible-height'], '400px');
  // 人自己往回滚：可见区滚动不再把它拉回来
  p.state.scrollY -= 300;
  p.scrollView();
  assert.equal(p.state.scrolledBy.length, 1);
  // 键盘收起：类名与变量都清掉，弹窗回到原样
  p.keyboard(800);
  assert.ok(!p.root.classList.set.has('pearnly-keyboard-open'));
  assert.deepEqual(Object.keys(p.root.style.vars).filter((k) => k !== '--pearnly-page-height'), [], 'only the page height stays');
  assert.equal(p.probes.length, 0, 'the probe goes with the keyboard');
});

test('the viewport shrinking without a focused text field changes nothing', () => {
  const p = page();
  p.keyboard(400);
  p.keyboard(700);
  assert.ok(!p.root.classList.set.has('pearnly-keyboard-open'));
  assert.deepEqual(Object.keys(p.root.style.vars).filter((k) => k !== '--pearnly-page-height'), [], 'only the page height stays');
  assert.deepEqual(p.state.scrolledBy, []);
});

test('a sticky action bar at the bottom of the visible area is not covering the field (Android resizes the page)', () => {
  // 安卓 resizes-content：键盘弹出后整页变矮（布局高度跟着缩），贴底条贴在键盘上方；照样认得出键盘弹起
  const p = page();
  const bar = p.element({ parentElement: p.body, style: { position: 'sticky', overflowY: 'visible' }, height: 60 });
  bar.getBoundingClientRect = () => ({ top: 340, bottom: 400, height: 60 });
  p.covers.push(bar);
  const field = input(p, { top: 345 });
  p.focus(field);
  p.root.clientHeight = 400;
  p.keyboard(400);
  const rect = field.getBoundingClientRect();
  assert.ok(inside(rect, 8, 332), JSON.stringify(rect));
});

test('a field in a fixed dialog scrolls the dialog, not the page', () => {
  const p = page();
  const modal = p.element({ parentElement: p.body, style: { position: 'fixed', overflowY: 'auto' }, top: 0, height: 800,
    scrollHeight: 1200, clientHeight: 800 });
  Object.defineProperty(modal, 'scrollTop', {
    get() { return this._top || 0; },
    set(value) { this._top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)); },
  });
  const body = p.element({ parentElement: modal, top: 0, height: 1200 });
  const field = input(p, { parentElement: body, top: 1100 });
  p.covers.push(modal);  // 命中的是包着这一格的弹窗：不算遮挡
  modal.scrollTop = 400;  // 弹窗已滚到底，最后一格在 700
  p.focus(field);
  modal.clientHeight = 400;  // product.css：键盘弹起时弹窗外框缩成可见区（类名在摆格子之前就切好了）
  p.keyboard(400);
  const rect = field.getBoundingClientRect();
  assert.ok(inside(rect, 8, 392), JSON.stringify(rect));
  assert.deepEqual(p.state.scrolledBy, [], 'the page under a fixed dialog does not move');
  assert.equal(p.root.style.vars['--pearnly-visible-top'], '0px');
});

test('controls without a keyboard, read only and disabled fields are left alone', () => {
  const p = page();
  for (const props of [{ type: 'checkbox' }, { type: 'file' }, { type: 'date' }, { readOnly: true }, { disabled: true }, { tagName: 'SELECT' }]) {
    p.focus(input(p, { top: 700, ...props }));
    p.keyboard(400);
    assert.ok(!p.root.classList.set.has('pearnly-keyboard-open'), JSON.stringify(props));
    p.blur();
    p.keyboard(800);
  }
  assert.deepEqual(p.state.scrolledBy, []);
});

test('turning the phone resets the no-keyboard height', () => {
  const p = page();
  const field = input(p, { top: 300 });
  p.view.width = 800;  // 横屏：更宽、更矮，不是键盘
  p.keyboard(360);
  p.focus(field);
  assert.ok(!p.root.classList.set.has('pearnly-keyboard-open'));
  p.keyboard(160);  // 横屏下再弹键盘
  assert.ok(p.root.classList.set.has('pearnly-keyboard-open'));
});

test('a field with a suggestion list (Link) is placed in the top third so the list fits above the keyboard', () => {
  const p = page();
  const wrap = p.element({ parentElement: p.body, className: 'awesomplete', top: 0, height: 2000 });
  const link = input(p, { parentElement: wrap, top: 250 });
  p.focus(link);
  p.keyboard(354);  // 250..290 已在可见区里，但列表往下展开会被键盘挡住
  const rect = link.getBoundingClientRect();
  assert.ok(rect.top >= 8 && rect.bottom <= 354 / 3, JSON.stringify(rect));
  const combo = page();
  const box = input(combo, { top: 60, attrs: { role: 'combobox' } });
  combo.focus(box);
  combo.keyboard(354);
  assert.deepEqual(combo.state.scrolledBy, [], 'already in the top third: nothing moves');
  const dated = page();
  const date = input(dated, { top: 250, attrs: { 'data-fieldtype': 'Date' } });  // Frappe 日期控件：日历弹层在下面
  dated.focus(date);
  dated.keyboard(354);
  assert.ok(date.getBoundingClientRect().bottom <= 354 / 3, JSON.stringify(date.getBoundingClientRect()));
});

test('a sticky dialog header that only sticks after the scroll does not end up over the field', () => {
  // 开班弹窗真机：收银台 Link 在第一格，摆到可见区顶端后被滚动才贴顶的标题栏盖住（11-01）
  const p = page();
  const modal = p.element({ parentElement: p.body, style: { position: 'fixed', overflowY: 'auto' }, top: 0, height: 800,
    scrollHeight: 1200, clientHeight: 354 });
  Object.defineProperty(modal, 'scrollTop', {
    get() { return this._top || 0; },
    set(value) { this._top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)); },
  });
  const content = p.element({ parentElement: modal, top: 8, height: 1180 });
  const header = p.element({ parentElement: content, style: { position: 'sticky', overflowY: 'visible' }, top: 0, height: 47 });
  header.getBoundingClientRect = () => {  // 没滚时在 8–55，滚过 8px 后贴在 0–47
    const top = Math.max(0, 8 - modal.scrollTop);
    return { top, bottom: top + 47, height: 47 };
  };
  const link = input(p, { parentElement: content, top: 101, attrs: { role: 'combobox' } });
  p.covers.push(header, modal);
  p.focus(link);
  p.keyboard(354);
  const rect = link.getBoundingClientRect();
  assert.ok(rect.top >= header.getBoundingClientRect().bottom, JSON.stringify({ rect, header: header.getBoundingClientRect() }));
});

// 可滚动的固定弹窗：scrollTop 夹在 0 到可滚范围之间；键盘弹起时外框按 --pearnly-visible-top / height 摆（product.css）
function dialog(p, { height = 1200 } = {}) {
  const modal = p.element({ parentElement: p.body, className: 'modal show', style: { position: 'fixed', overflowY: 'auto' }, top: 0,
    height: 800, scrollHeight: height, clientHeight: 800 });
  Object.defineProperty(modal, 'scrollTop', {
    get() { return this._top || 0; },
    set(value) { this._top = Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)); (this.onscroll || (() => {}))(); },
  });
  const follow = () => {
    modal.top = parseFloat(p.root.style.vars['--pearnly-visible-top'] ?? '0');
    modal.clientHeight = modal.height = parseFloat(p.root.style.vars['--pearnly-visible-height'] ?? '800');
  };
  p.covers.push(modal);
  return { modal, follow };
}

test('iOS in-app browser: the visible area is where the dialog actually lands, not offsetTop (LINE transfer remark, 11-01)', () => {
  // iPhone LINE：键盘弹起后 offsetTop 363、可见区高 351，但元素坐标原点就是可见区顶端（弹窗 CSS top 363px，矩形却是 0–351）。
  // 旧算法把可见区当成 363–714，备注在 568–608 被当成看得见，一行没滚
  const p = page({ layout: 714 });
  const { modal, follow } = dialog(p);
  const content = p.element({ parentElement: modal, top: 0, height: 1200 });
  const remark = p.element({ tagName: 'TEXTAREA', parentElement: content, top: 1100, height: 40 });
  modal.scrollTop = 532;  // 点之前弹窗滚到下部，备注在 568–608
  p.focus(remark);
  p.view.height = 351; p.view.offsetTop = 363; p.state.origin = 363;
  p.viewListeners.resize();
  follow();
  p.flush();
  const rect = remark.getBoundingClientRect();
  assert.ok(inside(rect, 8, 343), JSON.stringify({ rect, scrollTop: modal.scrollTop }));
  assert.equal(p.probes.length, 1);
});

test('a date field low in a dialog keeps its focus: the scroll that places it does not look like a Date field to Frappe', () => {
  const p = page();
  const { modal, follow } = dialog(p);
  const content = p.element({ parentElement: modal, top: 0, height: 1200 });
  const date = input(p, { parentElement: content, top: 700, attrs: { 'data-fieldtype': 'Date' } });
  const seen = [];
  modal.onscroll = () => seen.push(date.getAttribute('data-fieldtype'));  // Frappe：弹窗滚动时焦点在 Date 格就 blur
  p.press(date);
  modal.scrollTop = 300;  // 安卓 Chrome：键盘弹出、页面变矮时自己先把弹窗滚一下露出这一格，在共用模块动手之前
  p.view.height = 354;
  p.viewListeners.resize();
  follow();
  p.flush();
  assert.ok(seen.length > 1, 'the dialog was scrolled by the browser and by the module');
  assert.deepEqual([...new Set(seen)], [null], 'no scroll happened while the field still said Date');
  assert.equal(date.getAttribute('data-fieldtype'), 'Date', 'the type is back after the scroll');
  assert.ok(date.getBoundingClientRect().bottom <= 354 / 3 + 1, JSON.stringify(date.getBoundingClientRect()));
});

// 12-01 iPhone LINE：采购新建页点「物料」再收键盘，iOS 推上去的整页没推回（App 内嵌网页留 34px、Safari 留 40px），
// Desk 的页面在一屏高的 `.main-section` 里滚，文档那一截人划不回来，页头只露一条边
test('after the keyboard closes, a one-screen page that iOS left pushed up goes back to where it was', () => {
  const p = page();
  const field = input(p, { top: 700 });
  p.focus(field);
  p.keyboard(351);
  p.state.scrollY = 362;  // iOS 自己把整页往上推，露出这一格
  p.blur();
  p.state.scrollY = 34;  // 收起时没推回去
  p.keyboard(800);
  assert.equal(p.state.scrollY, 0);
  assert.ok(p.state.scrolledTo.length >= 1);
});

test('a page that scrolls the document itself (website, LINE page) is not moved after the keyboard closes', () => {
  const p = page({ documentHeight: 2400 });
  const field = input(p, { top: 700 });
  p.state.scrollY = 500;
  p.focus(field);
  p.keyboard(351);
  p.blur();
  p.state.scrollY = 640;  // 人在键盘开着时自己往下滚了
  p.keyboard(800);
  assert.equal(p.state.scrollY, 640);
  assert.deepEqual(p.state.scrolledTo, []);
});

test('a one-screen page already where it was before the keyboard is not touched', () => {
  const p = page();
  const field = input(p, { top: 300 });
  p.focus(field);
  p.keyboard(351);
  p.blur();
  p.keyboard(800);
  assert.deepEqual(p.state.scrolledTo, []);
});

// 主会话 12-02：键盘换成选择器（焦点在下拉框 / 日期格）不滚，焦点离开再滚回（见下面 select 那条）。
// 12-03 iPhone LINE 录屏：打字的格还聚焦着、键盘已收起（输入法自带「收起键盘」键、安卓返回键、外接键盘）不会再有失焦，照常滚回原处
test('the keyboard closing while a typing field keeps focus (input method hide key, Android back, external keyboard) moves the page back to where it was', () => {
  const p = page();
  const field = input(p, { top: 700 });
  p.focus(field);
  p.keyboard(351);
  p.state.scrollY = 362;
  p.keyboard(800);  // 键盘收起，焦点还在
  assert.equal(p.state.scrollY, 0);
  assert.equal(p.root.style.vars['--pearnly-page-height'], '800px');
});

test('moving to the next field keeps the place from before the keyboard', () => {
  const p = page();
  const a = input(p, { top: 700 });
  const b = input(p, { top: 760 });
  p.focus(a);
  p.keyboard(351);
  p.state.scrollY = 362;
  p.move(a, b);
  assert.deepEqual(p.state.scrolledTo, [], 'still typing: nothing scrolls back');
  p.blur();
  p.keyboard(800);
  assert.equal(p.state.scrollY, 0);
});

test('a select picker replacing the keyboard does not move the page until focus leaves it', () => {
  const p = page();
  const a = input(p, { top: 700 });
  const select = p.element({ tagName: 'SELECT', parentElement: p.body, top: 720 });
  p.focus(a);
  p.keyboard(351);
  p.state.scrollY = 362;
  p.move(a, select);  // 键盘换成选择器：不是文字格，模块认为键盘收了
  assert.deepEqual(p.state.scrolledTo, []);
  assert.equal(p.state.scrollY, 362);
  p.blur();
  assert.equal(p.state.scrollY, 0);
});

// 主会话 12-02：焦点离开时只在文档确实不在原处才再核一次——没开过键盘时焦点离开不动 DOM、不开窗口；文档在原处时不拉回
test('focus leaving a control that never opened the keyboard touches nothing and opens no settle window', () => {
  const p = page();
  const button = p.element({ tagName: 'BUTTON', parentElement: p.body, top: 300 });
  const before = p.probes.length;
  let appended = 0;
  const append = p.body.appendChild;
  p.body.appendChild = (el) => { appended++; return append(el); };
  p.focus(button);
  p.blur();
  assert.equal(appended, 0, 'no ruler measured');
  assert.equal(p.probes.length, before);
  // 窗口没开：之后人自己拉文档（Safari 收地址栏），可见区滚动不把它拉回
  p.state.scrollY = 40;
  p.scrollView();
  assert.deepEqual(p.state.scrolledTo, []);
  assert.equal(p.state.scrollY, 40);
});

test('with the page already back in place, focus leaving the next control does not measure or scroll', () => {
  const p = page();
  const field = input(p, { top: 300 });
  p.focus(field);
  p.keyboard(351);
  p.blur();
  p.keyboard(800);
  assert.deepEqual(p.state.scrolledTo, [], 'the page never left its place');
  let appended = 0;
  const append = p.body.appendChild;
  p.body.appendChild = (el) => { appended++; return append(el); };
  const tapped = p.element({ tagName: 'BUTTON', parentElement: p.body, top: 100 });
  p.focus(tapped);
  p.blur();
  assert.equal(appended, 0, 'no ruler measured');
  assert.deepEqual(p.state.scrolledTo, []);
});

// 12-02 / 12-03 iPhone LINE 黄框录屏回放：百度键盘用自己的「收起键盘」键收起、光标还留在格里——可见高 734（整屏 768 少 34），
// 外壳原来定死 768，文档停在往上 34 处遮住页头。外壳高跟着可见高（--pearnly-page-height）；12-03 那台外壳跟上后文档仍 768，所以收起即拉回
test('replay 12-02 / 12-03 iPhone LINE: keyboard hidden with focus kept fits the shell to 734 and pulls the page back at once', () => {
  const p = page({ layout: 768 });
  assert.equal(p.root.style.vars['--pearnly-page-height'], '768px', 'fitted on load');
  const field = input(p, { top: 600 });
  p.focus(field);                       // 13.07 focus（sy0 ih768 vv768）
  p.state.innerHeight = 477;
  p.state.scrollY = 291;
  p.keyboard(334, 291);                 // 13.23 键盘弹起：vv334@291、sy291
  assert.ok(!p.root.classList.set.has('pearnly-page-fit'), 'the shell goes back to the framework height while the keyboard is up');
  p.state.innerHeight = 734;
  p.state.scrollY = 34;
  p.keyboard(734, 0);                   // 13.75 键盘收起、没有失焦：ih734 vv734@0 sy34
  assert.equal(p.root.style.vars['--pearnly-page-height'], '734px', 'the shell follows the 734 visible height');
  assert.ok(p.root.classList.set.has('pearnly-page-fit'));
  assert.equal(p.state.scrollY, 0, 'pulled back with focus still on the field');
  p.blur();                              // 18.86 真失焦
  assert.equal(p.state.scrollY, 0);
  p.state.innerHeight = 768;
  p.keyboard(768, 0);                   // 18.93 ih768 vv768
  assert.equal(p.root.style.vars['--pearnly-page-height'], '768px');
});

test('a pull-back skipped for a picker is retried when the visible area returns to full height, and done once focus leaves it', () => {
  const p = page({ layout: 768 });
  const field = input(p, { top: 600 });
  const select = p.element({ tagName: 'SELECT', parentElement: p.body, top: 640 });
  p.focus(field);
  p.keyboard(334, 291);
  p.state.scrollY = 34;
  p.move(field, select);                // 键盘换成选择器：跳过，记下待核
  assert.deepEqual(p.state.scrolledTo, []);
  p.view.height = 768; p.viewListeners.resize(); p.flush();
  assert.equal(p.state.scrollY, 34, 'focus still on the picker: still not pulled');
  p.blur();
  assert.equal(p.state.scrollY, 0);
});

test('a pending re-check that finds the page already back clears the mark: a later full-height resize opens no new pull-back window', () => {
  const p = page({ layout: 768 });
  const field = input(p, { top: 600 });
  const select = p.element({ tagName: 'SELECT', parentElement: p.body, top: 640 });
  p.focus(field);
  p.keyboard(334, 291);
  p.state.scrollY = 34;
  p.move(field, select);                // 键盘换成选择器：记下待核
  p.state.scrollY = 0;                  // iOS 自己回到顶
  p.blur();                              // 待核：已在原处，不用拉
  p.state.clock = Date.now() + 2000;    // 收起 1.5 秒之后
  p.state.scrollY = 40;                 // 人自己拉了文档（Safari 收地址栏）
  p.view.height = 768; p.viewListeners.resize(); p.flush();
  assert.equal(p.state.scrollY, 40, 'no stale pending pulls the page back');
  assert.deepEqual(p.state.scrolledTo, []);
});

test('pinch zoom does not refit the shell: innerHeight shrinks with the zoomed visible area on iOS', () => {
  const p = page({ layout: 768 });
  assert.equal(p.root.style.vars['--pearnly-page-height'], '768px');
  p.view.scale = 2;
  p.state.innerHeight = 384;
  p.keyboard(384, 0);                   // 放大 2 倍：可见区与 innerHeight 都只剩一半
  assert.equal(p.root.style.vars['--pearnly-page-height'], '768px', 'zoom is not a new page height');
  p.view.scale = 1;
  p.state.innerHeight = 768;
  p.keyboard(768, 0);
  assert.equal(p.root.style.vars['--pearnly-page-height'], '768px');
});

// 12-03 三星 LINE：安卓 resizes-content 弹键盘时整页（innerHeight、100vh）缩到键盘上方。外壳若还锁着收键盘前的高（731），
// 比可见区（421）高出一截，第 3 条按外壳摆格子会把日期格摆到贴顶分区导航底下。键盘开着时撤掉类、外壳回到 100vh（安卓跟着缩）
test('Android resizes-content: the fitted shell height is dropped while the keyboard is up and comes back after', () => {
  const p = page({ layout: 731 });
  assert.ok(p.root.classList.set.has('pearnly-page-fit'));
  const field = input(p, { top: 500 });
  p.focus(field);
  p.state.innerHeight = 420;
  p.keyboard(421);                      // 键盘弹起：整页缩到 420
  assert.ok(!p.root.classList.set.has('pearnly-page-fit'), 'framework 100vh, which shrinks with the page on Android');
  p.listeners.focusout && p.blur();
  p.state.innerHeight = 731;
  p.keyboard(731);
  assert.ok(p.root.classList.set.has('pearnly-page-fit'));
  assert.equal(p.root.style.vars['--pearnly-page-height'], '731px');
});
