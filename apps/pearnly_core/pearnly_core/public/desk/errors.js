// 页面 JS 报错回传（共用件连带回归闸门，2026-10-25）：Desk 页面上的报错与未处理的 Promise 拒绝发给
// `pearnly_core.desk.client_errors.report`，记进本站 Error Log，部署后回读与冒烟按它查。
// 最先加载（`hooks.app_include_js` 第一个），后面的共用组件出错也抓得到。每页最多发 10 条，同一条只发一次；
// 只发报错原文、文件、行列、堆栈和路由路径（服务端再去个人信息、限频）。
// 前端单页（LIFF 票据页 pearnly-app、CC 对话页 assistant、dms-booking、手机盘点 stocktake）也挂这一份（www 页面用 Jinja 的 `versioned_asset` 挂，地址带内容指纹；
// 票据页的前端包自己也带一份：从 LINE 直接开的是包里的静态页，`frontend/src/main.ts`），产品站点的网站页（改密码页）走 `web_include_js`；
// Vue / React 自己接住、不再抛到 window 的报错由它们调 `window.pearnlyReportError(error, kind)` 交过来。
(() => {
	if (window.pearnlyReportError) return; // 网页壳已挂过、壳里的前端包又带一份：只留先到的，同一条不发两遍
	const sent = new Set();
	let budget = 10;
	const token = () => (window.frappe && window.frappe.csrf_token) || window.csrf_token || "";
	// 被 CSRF 拒掉的（登录会话、页面还没拿到令牌：LINE 盘点页、LIFF 票据页的令牌是页面自己问接口要的）先留着，
	// 页面拿到令牌后补发一次（每秒看一次，最多看 60 秒）。访客不校验 CSRF，第一次就收。
	const waiting = [];
	let watching = null;
	const post = (body, retry) => {
		try {
			fetch("/api/method/pearnly_core.desk.client_errors.report", {
				method: "POST",
				credentials: "same-origin",
				keepalive: true,
				referrerPolicy: "origin", // 框架记错误时会存下来源页的整个地址：只给站点，不给地址里的参数
				headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": token() },
				body,
			}).then((response) => {
				if (retry && (response.status === 400 || response.status === 403) && !token()) wait(body);
			}).catch(() => {});
		} catch (e) {
			// 回传本身失败不影响页面
		}
	};
	const wait = (body) => {
		waiting.push(body);
		if (watching) return;
		let left = 60;
		watching = setInterval(() => {
			left -= 1;
			if (!token() && left > 0) return;
			clearInterval(watching);
			watching = null;
			if (token()) waiting.splice(0).forEach((item) => post(item, false));
			else waiting.length = 0;
		}, 1000);
	};
	let stopped = false; // 重新载入过还是不行、停下了
	let starting = false; // 启动脚本没到、正要重新载入（见下）：后面的脚本会连环报错，都不是真原因，不回传
	const send = (payload) => {
		if (starting) return;
		const key = [payload.message, payload.source, payload.line].join("|");
		if (!budget || sent.has(key)) return;
		sent.add(key);
		budget -= 1;
		// 地址里的参数（票据、签名）在这里就去掉：服务端存的正文会清，框架另存的那份原始参数不清。末尾的「:行:列」留着，查错靠它
		const bare = text => String(text || "").replace(/[?#](?:(?!:\d+(?::\d+)?(?:[\s)]|$))[^\s)'"])*/g, "");
		post(JSON.stringify({ ...payload, source: bare(payload.source), stack: bare(payload.stack), route: location.pathname }), true);
	};
	// 页面正在离开（换页、关标签、刷新）：浏览器打断还在路上的请求，fetch 抛 TypeError（Chrome「Failed to fetch」、
	// Safari「Load failed」、Firefox「NetworkError when attempting to fetch resource.」）。这不是页面的错，不回传（12-18：
	// 流程 cowork.mrerp-login 换页时取工具名被打断，记进 Error Log，让 Flows 随机变红；线上用户切页也会留下同样的假记录）。
	// 只认「已开始离开」之后的这一类：离开前的同样报错照常回传。beforeunload 之后页面没走（离开被取消）3 秒后恢复；
	// 从往返缓存回来（pageshow persisted）也恢复。
	let leaving = false;
	let staying = null;
	const leave = (event) => {
		leaving = true;
		clearTimeout(staying);
		staying = event && event.type === "beforeunload" ? setTimeout(() => { leaving = false; }, 3000) : null;
	};
	window.addEventListener("beforeunload", leave);
	window.addEventListener("pagehide", leave);
	window.addEventListener("pageshow", (event) => {
		if (event && event.persisted) leaving = false;
	});
	const interrupted = (error) => leaving && error && error.name === "TypeError"
		&& /failed to fetch|load failed|networkerror/i.test(String(error.message || ""));
	window.pearnlyReportError = (error, kind) => {
		if (!(error instanceof Error) || interrupted(error)) return;
		send({ kind: String(kind || "error"), message: String(error.message || ""), source: "", line: 0, column: 0, stack: String(error.stack || "") });
	};
	// 统一出错回传（吞错闸门，主会话 10-28）：代码里接住的错误一律交这里。请求被站点拒收 / 网络失败（带状态码、`exc_type`、
	// 站点给的提示）服务端已经记过、页面也已提示，不再回传；用户取消（AbortError）不算错。其余是前端自己的异常，记进 Error Log。
	// `scripts/check-swallowed-errors.py` 要求每个 catch 重抛，或调这里（`pearnlyCaught` / `pearnlyReported`）。
	const request_failure = (error) => Boolean(error && (Number(error.status) || error.exc_type || error.excType
		|| error._server_messages || error.responseJSON || ["SiteError", "RequestError", "ApiError", "AbortError"].includes(error.name)));
	window.pearnlyCaught = (error, kind) => {
		if (!request_failure(error)) window.pearnlyReportError(error, kind);
	};
	// `.catch(window.pearnlyReported(原来的处理, "哪里"))`：先回传，再照原来的处理（函数就调用、其它值原样返回）
	window.pearnlyReported = (fallback, kind) => (error) => {
		window.pearnlyCaught(error, kind);
		return typeof fallback === "function" ? fallback(error) : fallback;
	};
	// 浏览器自己发的提示，不是页面脚本抛的错：一帧里尺寸变化的通知没送完、顺延到下一帧时，它往 window 发一个 error 事件
	// （没有 error 对象、没有堆栈；旧版 Chrome 写作「loop limit exceeded」）。页面照常，不回传（D-163，12-27：线上慢设备留下
	// 假记录，流程里代录对话的手机格随机变红）。页面代码自己抛的、带 error 对象的不在此列
	const browser_notice = (event) => !event.error
		&& /ResizeObserver loop (completed with undelivered notifications|limit exceeded)/.test(String(event.message || ""));
	window.addEventListener("error", (event) => {
		if (!event || (!event.message && !event.error)) return; // 资源加载失败（图片等）不算
		if (browser_notice(event)) return;
		send({
			kind: "error",
			message: String(event.message || (event.error && event.error.message) || ""),
			source: String(event.filename || ""),
			line: event.lineno || 0,
			column: event.colno || 0,
			stack: String((event.error && event.error.stack) || ""),
		});
	});
	window.addEventListener("unhandledrejection", (event) => {
		const reason = event && event.reason;
		// 只收脚本自己抛的 Error（带堆栈）：frappe.call 失败（框架已提示、服务端已记）、框架拿字符串当流程控制的拒绝
		// （如报表缺必填筛选时的 "Filter missing"）都不算
		if (!(reason instanceof Error) || !reason.stack || interrupted(reason)) return;
		send({
			kind: "rejection",
			message: String((reason && reason.message) || reason || ""),
			source: "",
			line: 0,
			column: 0,
			stack: String((reason && reason.stack) || ""),
		});
	});

	// ── Desk 启动脚本没下载到（线上 12-21：打开页面那一下断网，`libs`、`desk`、`product.js` 没到，整页全白，后面的脚本连环报
	// 「$ is not defined」等 10 条）。页面还没画出来、没有可丢的内容：自动重新载入，最多两次（第二次隔 3 秒），下载到的有缓存。
	// 恢复后回传一条真原因；两次都没好也回传一条、停下。框架的脚本在本文件之前加载，按各自定义的名字判断（锁定的 Frappe 里
	// 有没有这些名字由 `tests/test_desk_startup_scripts.py` 核）；本文件之后的听加载失败事件。LINE 单页与 CC 对话页不在此列。
	if (!window.app || !window.frappe || !frappe.boot) return;
	const RELOADS = [0, 3000];
	const STORE = "pearnly-startup-reloads";
	const BASE = {
		"libs.bundle": () => window.jQuery,
		"desk.bundle": () => frappe.provide,
		"list.bundle": () => frappe.views && frappe.views.BaseList,
		"form.bundle": () => frappe.ui && frappe.ui.form && frappe.ui.form.Form,
		"controls.bundle": () => frappe.ui && frappe.ui.form && frappe.ui.form.Control,
		"report.bundle": () => frappe.views && frappe.views.ReportView,
	};
	// 存不了（浏览器禁用了会话存储）就当已经试完：没有次数可数，不能一直重新载入
	const stored = () => {
		try {
			return JSON.parse(sessionStorage.getItem(STORE) || "null") || { tried: 0, names: "" };
		} catch (blocked) {
			window.pearnlyCaught(blocked, "startup");
			return { tried: RELOADS.length, names: "" };
		}
	};
	const report = (text, names) => send({ kind: "startup", message: `Startup scripts did not load or run, ${text}: ${names}`,
		source: "", line: 0, column: 0, stack: "" });
	const missing = (names) => {
		if (starting || leaving) return;
		const { tried } = stored();
		if (tried >= RELOADS.length) {
			report("still missing", names); // 次数留着，好了才清：一直到不了的脚本不会每次打开都重新载入
			starting = stopped = true;
			return;
		}
		starting = true;
		sessionStorage.setItem(STORE, JSON.stringify({ tried: tried + 1, names }));
		setTimeout(() => location.reload(), RELOADS[tried]);
	};
	const lost = Object.keys(BASE).filter((name) => !BASE[name]());
	// 整份翻译表（`messages.js` 插入的那一条，加载失败时自己打上标记）：没到的话页面全是词条代号
	const words = [...document.scripts].find((script) => script.src.includes("boot_messages.messages"));
	if (frappe.boot.pearnly_messages && (!words || words.dataset.lost)) lost.push("messages");
	if (lost.length) missing(lost.join(", "));
	window.addEventListener("error", (event) => {
		const script = event.target;
		if (document.readyState === "loading" && script && script.tagName === "SCRIPT" && script.src.includes("/assets/")) {
			missing(new URL(script.src).pathname);
		}
	}, true);
	document.addEventListener("DOMContentLoaded", () => {
		if (stopped) starting = false; // 加载那一阵的连环报错过去了，之后的报错照常回传
		if (starting || stopped) return;
		const { tried, names } = stored();
		if (names) report(`recovered after ${tried} reload(s)`, names);
		if (names) sessionStorage.removeItem(STORE);
	});
})();
