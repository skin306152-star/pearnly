// 手机键盘不盖住正在填的那一格（多产品共用：ERP / Cowork / DMS 的 Desk 页面与弹窗、网站页、LINE 独立页，2026-11-01；
// 控制面站点不装 pearnly_core，挂不上，管理后台在电脑上用）。
// 键盘弹出后浏览器只缩「可见区」（`window.visualViewport`）：iOS 不缩布局，安卓 Chrome 108 起默认也不缩；
// Frappe 弹窗（Bootstrap `.modal`）按整屏固定高度，最后几格滚不出来，贴顶 / 贴底的条（导航、页头、操作条）还会再盖一层。
// 这里统一处理，页面不再各写一份。只在触屏设备上加载生效；只在「文字输入格获得焦点、且可见区比同宽度下见过的最高时
// 矮 120px 以上（键盘真弹起）」期间动作，电脑、没有键盘、点勾选框 / 按钮 / 下拉时一行都不执行：
// 1. viewport 加 `interactive-widget=resizes-content`：安卓 Chrome / WebView 键盘弹出时整页变矮（iOS 不认，靠下面两条）；
//    Desk 的 viewport 写在框架 `desk.html` 里，这里运行时补上；LINE 独立页直接写在自己的 meta 里。
// 2. 键盘弹起期间 `<html>` 带 `pearnly-keyboard-open`，`--pearnly-visible-top / --pearnly-visible-height` 是可见区，
//    弹窗外框按它摆（`product.css`），弹窗在可见区里照官方方式自己滚；键盘收起即去掉，弹窗回到原样。
//    可见区在页面坐标里的位置不拿 visualViewport 的数自己推：iOS 上 App 内嵌的网页（LINE、Facebook 等内置浏览器）
//    元素坐标的原点就是可见区顶端，offsetTop 却仍报几百（11-01 iPhone LINE 调拨单备注没滚上来），Safari 两者又一致。
//    所以同期放一个看不见的 fixed 探针、与弹窗同一组变量摆放，读它实际落在哪里，弹窗落在哪里可见区就在哪里。
// 3. 聚焦那一刻、键盘弹起那一下（可见区变化）把这一格摆到「可见区减去贴顶 / 贴底条」的中间（带建议列表 / 日历弹层的
//    Link、日期格等摆到上部三分之一，下面留给弹层）：滚它所在的滚动容器，容器滚到头还差的再滚整页；在固定弹层里时不滚整页。
//    键盘停稳后稍晚再核一次（iOS 自己还会再滚一下）。不监听页面滚动、不锁滚动，人自己滚动不拉回来。
//    Frappe 弹窗一滚就让日期 / 时间格失焦（日历随之关掉，`frappe/ui/dialog.js`）；键盘弹出时浏览器自己也会滚弹窗把格子露出来。
//    所以弹窗里的这类格从聚焦起先拿掉类型标记，键盘弹完、摆好（或 1.2 秒内没弹键盘、或离开这一格）再放回，并让官方日历按可见区重选上 / 下。
// 接入（`scripts/check-keyboard-coverage.py` 拦漏接）：Desk 由 `hooks.app_include_js`、网站页（`templates/web.html`）由
// `hooks.web_include_js` 加载；LINE 手机盘点页等独立页用 Jinja 的 `versioned_asset` 挂同一份；LINE 票据编辑器（Vue，
// `frontend/src/main.ts`）把这一份打进自己的包。CC 对话页（`frontend/assistant`）有自己的键盘处理，不挂。同一页挂两次只生效一次。
(() => {
	if (window.pearnlyKeyboard) return;
	window.pearnlyKeyboard = true;
	const view = window.visualViewport;
	if (!view || !window.matchMedia || !window.matchMedia("(pointer: coarse)").matches) return;
	const meta = document.querySelector('meta[name="viewport"]');
	if (meta && !/interactive-widget/.test(meta.content)) meta.content += ", interactive-widget=resizes-content";
	const root = document.documentElement;
	const MARGIN = 8;  // 摆好后离可见区上下边至少留这么多
	const KEYBOARD = 120;  // 比同宽度下见过的最高可见区矮这么多才算键盘弹起（地址栏收放只有几十像素）
	const NO_KEYBOARD = new Set(["button", "checkbox", "color", "date", "datetime-local", "file", "hidden", "image", "month",
		"radio", "range", "reset", "submit", "time", "week"]);
	let field = null;
	let timer = 0;
	let settle = 0;
	let open = false;
	let probe = null;
	let held = null;  // 暂时拿掉类型标记的日期 / 时间格：{el, type}
	// 键盘只会让可见区变矮：同一宽度下见过的最高就是没键盘时的高度（安卓整页变矮时布局高度也跟着缩，不能拿布局比）；转屏换宽度重新记
	let tall = view.height;
	let wide = view.width;

	const typing = (el) => {
		if (!el || !el.tagName) return false;
		if (el.isContentEditable) return true;
		const tag = el.tagName.toLowerCase();
		if (tag === "textarea") return !el.readOnly && !el.disabled;
		return tag === "input" && !el.readOnly && !el.disabled && !NO_KEYBOARD.has((el.type || "text").toLowerCase());
	};
	// 聚焦后在下面弹出列表 / 日历的格：Link（awesomplete）、组合框、datalist、Frappe 日期 / 时间控件（日历弹层）
	const POPUP_TYPES = new Set(["Date", "Datetime", "Time"]);
	const suggests = (el, type) => !!(el.closest && el.closest(".awesomplete")) || el.getAttribute("role") === "combobox"
		|| !!el.getAttribute("aria-autocomplete") || !!el.getAttribute("list") || POPUP_TYPES.has(type);
	const style = (el) => window.getComputedStyle(el);
	// 盖在可见区上 / 下边的贴顶 / 贴底条：命中点往上找 fixed / sticky 的祖先；包着这一格的（它所在的弹窗）不算
	const cover = (el) => {
		for (let node = el; node && node !== document.body && node !== root; node = node.parentElement) {
			if (node.contains(field)) return null;
			const position = style(node).position;
			if (position === "fixed" || position === "sticky") return node;
		}
		return null;
	};
	// 可见区在页面坐标里的上下沿：探针与弹窗同一组变量，浏览器把它摆在哪里就是哪里
	const visible = () => {
		const box = probe.getBoundingClientRect();
		let top = box.top;
		let bottom = box.bottom;
		const edges = {top, bottom};
		for (const share of [0.2, 0.5, 0.8]) {
			const x = (root.clientWidth || view.width) * share;
			const below = cover(document.elementFromPoint(x, edges.bottom - 2));
			if (below) bottom = Math.min(bottom, below.getBoundingClientRect().top);
			const above = cover(document.elementFromPoint(x, edges.top + 2));
			if (above) top = Math.max(top, above.getBoundingClientRect().bottom);
		}
		return {top, bottom};
	};
	const scrolls = (node) => /(auto|scroll)/.test(style(node).overflowY) && node.scrollHeight > node.clientHeight;
	const inFixed = (node) => {
		for (; node && node !== document.body; node = node.parentElement) if (style(node).position === "fixed") return true;
		return false;
	};
	// 摆一次：要挪就挪、返回挪没挪
	const shift = (type) => {
		const {top, bottom} = visible();
		const rect = field.getBoundingClientRect();
		if (!rect.height) return false;
		let delta;
		if (suggests(field, type)) {
			// 带建议列表 / 日历弹层的格（Link、日期等）：弹层往下展开，格子摆到可见区上部三分之一以内，下面留给弹层
			if (rect.top >= top + MARGIN && rect.bottom <= top + (bottom - top) / 3) return false;
			delta = rect.top - top - MARGIN;
		} else {
			if (rect.top >= top + MARGIN && rect.bottom <= bottom - MARGIN) return false;
			// 高过可见区的（多行文本）顶端对齐，其余摆中间
			delta = rect.height > bottom - top - 2 * MARGIN
				? rect.top - top - MARGIN
				: rect.top + rect.height / 2 - (top + bottom) / 2;
		}
		const wanted = delta;
		for (let node = field.parentElement; node && node !== document.body && node !== root && Math.abs(delta) >= 1; node = node.parentElement) {
			if (!scrolls(node)) continue;
			const before = node.scrollTop;
			node.scrollTop = before + delta;
			delta -= node.scrollTop - before;
		}
		if (Math.abs(delta) >= 1 && !inFixed(field)) window.scrollBy(0, delta);
		return Math.abs(wanted) >= 1;
	};
	// sticky 的条（弹窗标题栏、页头）滚动之后才贴到边上：挪完再量一次，被它盖住就再挪一次
	const typeOf = (el) => (held && held.el === el ? held.type : el.getAttribute("data-fieldtype"));
	const hold = (el) => {
		const type = el.getAttribute("data-fieldtype");
		if (held || !POPUP_TYPES.has(type) || !el.closest(".modal")) return;
		held = {el, type};
		el.removeAttribute("data-fieldtype");
	};
	// 弹窗停止滚动后放回标记（浏览器的滚动带动画，事件要连着发一百多毫秒：150ms 没有新的滚动才算停，最多等 1 秒）。
	// 官方日历（air-datepicker）还停在弹键盘之前选的上 / 下，照 Frappe `update_datepicker_position` 的规则按可见区重选一次
	const release = () => {
		if (!held) return;
		const {el, type} = held;
		held = null;
		const box = el.closest(".modal");
		let quiet = 0;
		const done = () => {
			window.clearTimeout(quiet);
			window.clearTimeout(cap);
			box.removeEventListener("scroll", wait);
			if (held && held.el === el) return;
			el.setAttribute("data-fieldtype", type);
			const picker = open && el === field && window.jQuery && window.jQuery(el).data("datepicker");
			if (!picker || !picker.visible) return;
			const {top, bottom} = visible();
			const rect = el.getBoundingClientRect();
			const need = picker.$datepicker.outerHeight() + 12;
			picker.update("position", bottom - rect.bottom < need && rect.top - top > need ? "top left" : "bottom left");
		};
		const wait = () => {
			window.clearTimeout(quiet);
			quiet = window.setTimeout(done, 150);
		};
		const cap = window.setTimeout(done, 1000);
		box.addEventListener("scroll", wait);
		wait();
	};
	const place = () => {
		timer = 0;
		if (!open || !field || !field.isConnected || document.activeElement !== field) return;
		hold(field);
		const type = typeOf(field);
		if (shift(type)) shift(type);
		release();
	};
	const later = (wait) => {
		if (timer) window.clearTimeout(timer);
		timer = window.setTimeout(place, wait);
	};
	// 4. 键盘收起后整页停在半路（12-01 iPhone LINE：采购新建页点「物料」再收键盘，整页留在往上 34px 处，页头只露一条边、拉不下来）：
	//    iOS 弹键盘时把整页（文档）往上推，让这一格露出来；收起时不一定推回原处（模拟器实测 LINE 一类 App 内嵌网页留 34px、
	//    Safari 留 40px）。Desk 的页面本身不在文档上滚（框架 `.main-section` 一屏高 `100vh`、自己滚），人在页面上怎么划滚的都是
	//    `.main-section`，文档那一截再也回不去。所以：弹键盘前记下文档滚到哪；收起后（动画停下再核一次）文档不比一屏（`100vh`
	//    与没键盘时的可见区取大）高、却没回到原处的，滚回原处。文档本来就长、要在文档上滚的页面（网站页、LINE 独立页）不动。
	let rest = 0;
	const screenful = () => {
		const ruler = document.createElement("div");
		ruler.style.cssText = "position:fixed;top:0;width:1px;height:100vh;visibility:hidden;pointer-events:none";
		document.body.appendChild(ruler);
		const height = ruler.getBoundingClientRect().height;
		ruler.remove();
		return Math.max(height, tall);
	};
	let closed = 0;  // 键盘收起的时刻：之后 1.5 秒内可见区的变化（收起动画、iOS 自己再挪一下）都再核一次
	let screen = 0;  // 一屏多高：收起时量一次（收起动画里可见区事件连着发，不每次都量）
	// 焦点还在要键盘 / 选择器的格上（切到下一格、键盘换成下拉选择器或日期滚轮）：不滚，等焦点离开这类格再核
	const picking = (el) => !!el && (typing(el) || el.tagName === "SELECT"
		|| (el.tagName === "INPUT" && ["date", "datetime-local", "month", "time", "week"].includes((el.type || "").toLowerCase())));
	let pending = false;  // 收起时焦点还在格上、当时没拉回：焦点离开或可见区回到整屏时再核一次（不受 1.5 秒窗口限制）
	const back = () => {
		if (open || Date.now() - closed > 1500 || Math.abs((window.scrollY || 0) - rest) < 1) return;
		// 打字的格还聚焦着、键盘却已收起（这里 open 为假：可见区没比整屏矮出一个键盘）= 输入法自带「收起键盘」键或安卓返回键收的，
		// 光标留在格里、之后不会有失焦：照常拉回（12-03 iPhone LINE 录屏：外壳已跟到 734，文档仍有 768，停在往上 34 处 17 秒）。
		// 下拉选择框、日期类的格收起键盘后由系统选择器接着用，仍等焦点离开再核
		const el = document.activeElement;
		if (picking(el) && !typing(el)) { pending = true; return; }
		pending = false;
		const page = document.scrollingElement || root;
		if (page.scrollHeight <= screen + 1) window.scrollTo(0, rest);
	};
	const settleBack = () => {
		pending = false;  // 这次核过就清；焦点仍在格上时 back() 会再记上
		closed = Date.now();
		screen = screenful();
		back();
		window.setTimeout(back, 400);
	};
	// 5. 手机外壳高跟着此刻的整页可见高（12-02 iPhone LINE 黄框读数：百度键盘用自己的「收起键盘」键收起、光标还留在格里时，iOS 给的
	//    可见高是 734，整屏 768 少 34；框架外壳 `.main-section` 定死 `100vh`（768），文档就比可见区高 34、停在往上 34 处，页头被遮；
	//    光标一离开可见高回到 768 才好）。键盘没弹起时把 `innerHeight` 写进 `--pearnly-page-height`，外壳按它（product.css），
	//    文档始终等于可见区、没有多出来的一截可停。键盘弹起期间撤掉这个类、外壳回到框架原样（`100vh`）：安卓 resizes-content 时
	//    `100vh` 跟着缩到键盘上方（12-03 三星 LINE：外壳锁在 731、可见区只剩 421，日期格被摆到贴顶分区导航底下），iOS 不缩；
	//    格子由第 3 条摆进可见区，与没有这一条时一样。CC 对话页同理（`viewport.ts`）。
	const fit = () => {
		// 双指放大时 iOS 的 innerHeight 跟着放大后的可见区变矮，不算整页变了（同第 1 条判键盘）
		if (Math.abs(view.scale - 1) >= 0.01) return;
		if (open) return root.classList.remove("pearnly-page-fit");
		const height = Math.round(window.innerHeight || 0);
		if (!height) return;
		root.style.setProperty("--pearnly-page-height", `${height}px`);
		root.classList.add("pearnly-page-fit");
	};
	const measure = () => {
		if (Math.abs(view.width - wide) > 1) {
			wide = view.width;
			tall = view.height;
		}
		tall = Math.max(tall, view.height);
		const now = !!field && Math.abs(view.scale - 1) < 0.01 && tall - view.height > KEYBOARD;
		if (now) {
			root.style.setProperty("--pearnly-visible-top", `${view.offsetTop}px`);
			root.style.setProperty("--pearnly-visible-height", `${view.height}px`);
		}
		if (now === open) return fit();
		open = now;
		root.classList.toggle("pearnly-keyboard-open", open);
		fit();
		if (!open) settleBack();
		if (open) {
			probe = document.createElement("div");
			probe.setAttribute("aria-hidden", "true");
			probe.style.cssText = "position:fixed;left:0;width:1px;visibility:hidden;pointer-events:none;"
				+ "top:var(--pearnly-visible-top,0);height:var(--pearnly-visible-height,100%)";
			document.body.appendChild(probe);
		} else {
			probe.remove();
			probe = null;
			root.style.removeProperty("--pearnly-visible-top");
			root.style.removeProperty("--pearnly-visible-height");
		}
	};

	fit();
	window.addEventListener("resize", () => window.setTimeout(fit, 0));
	document.addEventListener("focusin", (event) => {
		// 弹键盘前文档在哪：从别处点进来时记；在这类格之间切换（上一格刚收起键盘、iOS 推上去的还没回来）不改
		if (!open && !picking(event.relatedTarget)) rest = window.scrollY || 0;
		field = typing(event.target) ? event.target : null;
		if (field) hold(field);
		if (held) window.setTimeout(() => { if (!open || !timer) release(); }, 1200);
		measure();
		if (open) later(0);
	});
	document.addEventListener("focusout", () => {
		window.setTimeout(() => {
			if (document.activeElement === field) return;
			release();
			field = null;
			measure();
			// 键盘已收（换成选择器那种）而焦点这才离开这类格：文档确实不在原处才再核一次（点按钮、勾选框这类没弹过键盘的不量、不开窗口，
			// 不然这 1.5 秒里人自己拉文档（Safari 收地址栏）会被拉回去）
			if (!open && !picking(document.activeElement) && (pending || Math.abs((window.scrollY || 0) - rest) >= 1)) settleBack();
		}, 0);
	});
	// 键盘弹出是一段动画，可见区连着变好几次：停下来再摆
	view.addEventListener("resize", () => {
		measure();
		if (!open && pending && view.height >= tall - 1) return settleBack();
		if (!open) return back();
		later(80);
		if (settle) window.clearTimeout(settle);
		settle = window.setTimeout(() => {
			settle = 0;
			if (!timer) place();
		}, 400);
	});
	view.addEventListener("scroll", () => {
		if (open) measure();
		else back();
	});
})();
