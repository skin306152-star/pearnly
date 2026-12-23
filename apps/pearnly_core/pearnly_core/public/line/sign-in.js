// 用 LINE 身份令牌换票的页面共用的一份（DMS 交接页 `www/liff/dms-booking.html`、ERP 手机盘点 `www/stocktake.html`）：
// 初始化 LIFF、没登录就去登录、令牌被服务端拒绝（401）时重新登录一次再继续。页面只管拿令牌去换自己的票。
//
// 为什么要重新登录（D-65，2026-12-23 三星真机）：不在 LINE 小窗里打开时，SDK 把令牌存在浏览器里。登录（访问令牌）12 小时，
// 身份令牌只有 1 小时（LINE 文档）。SDK 2.32.1 的 `isLoggedIn()` 只看有没有访问令牌，`getIDToken()` 原样给出存着的那张，
// `init()` 已登录时不换新的 —— 登录 1 小时之后再打开，拿到的都是过期令牌，刷新也没用。
// 必须先 `logout()`：旧登录还在时，登录回来的 `init()` 不兑换新令牌。
(function () {
	"use strict";

	// 去过几次 LINE 登录的记号（时刻，逗号分开）：五分钟内到了上限就不再去，交给页面说清楚。每条去登录的路都经它，不靠「登录回来一定算
	// 登录」（D-79：ERP 的落地地址是站点根，登录参数丢在半路，两秒一轮来回跳不停）。换到票、或本人取消了登录就清掉。放 localStorage：
	// 安卓登录回来可能是新标签页。不另接存储报错：浏览器存储用不了时 SDK 自己先失败（令牌存在 localStorage，小窗里存在 sessionStorage），走不到这里。
	const MARK = "pearnly_line_sign_in_again";
	const MARK_MS = 5 * 60 * 1000;
	const RENEW = 1; // 有令牌但被拒：重新登录一次还被拒，再登也没用
	const FIRST = 2; // 没登录：登录页开了又关掉的，还能再去一次
	const RETURNED = ["liffClientId", "liffRedirectUri", "liffOAuth2Error", "code", "state", "error", "error_description"];

	const visits = () => (localStorage.getItem(MARK) || "").split(",").map(Number).filter((at) => at > Date.now() - MARK_MS && at <= Date.now());

	// 登录后回到这一页：去掉上一次登录留在地址里的参数（用过的 code 再带回去没有用）。
	function here() {
		const url = new URL(location.href);
		if (url.searchParams.has("liffClientId") || url.searchParams.has("liffOAuth2Error"))
			RETURNED.forEach((name) => url.searchParams.delete(name));
		url.hash = "";
		return url.toString();
	}

	// `liff.init` 可能永远不返回：安卓的普通浏览器（含 LINE 内置浏览器）登录回来时，SDK 弹「登录成功」框，只等人点了开新标签页；
	// LINE 内置浏览器开不了新标签页（12-23 三星真机：一直「正在加载资料」）。这时登录已完成，拿得到身份就往下走；
	// 半分钟还没有结论就报出去，不一直转圈。
	// 登录回来有两跳：先到带登录参数的地址，SDK 随即再跳到只剩原参数的地址，这时登录参数只在来源地址里，SDK 照样弹框，所以两处都看。
	function init(liffId) {
		return new Promise((resolve, reject) => {
			const back = (location.search + document.referrer).indexOf("liffClientId=") >= 0;
			let waited = 0;
			let known = 0;
			const timer = setInterval(() => {
				waited += 500;
				try {
					if (back && window.liff.isLoggedIn() && window.liff.getIDToken()) known += 500;
				} catch (e) {
					/* 还没初始化到能问的地步 */
				}
				if (known >= 1500) finish(resolve);
				else if (waited >= 30000) finish(reject, new Error("LIFF init did not settle"));
			}, 500);
			function finish(settle, value) {
				clearInterval(timer);
				settle(value);
			}
			window.liff.init({ liffId }).then(() => finish(resolve), (error) => finish(reject, error));
		});
	}

	// 去 LINE 登录；五分钟内去过 `limit` 次就不去、回 false。先退出旧的，登录回来 `init` 才会兑换新令牌。
	// LINE 小窗里不能调 `login()`：登录由 `init()` 自己做（LINE 文档），清掉旧令牌重开这一页即可。
	function signIn(limit) {
		const before = visits();
		if (before.length >= limit) return false;
		localStorage.setItem(MARK, [...before, Date.now()].join(","));
		window.liff.logout();
		if (window.liff.isInClient()) {
			// 地址 # 后面若还留着旧令牌（`init` 没成功过），SDK 会再用它，先去掉
			history.replaceState(null, "", here());
			location.reload();
		} else window.liff.login({ redirectUri: here() });
		return true;
	}

	// 拿 LINE 身份换票。`send(id_token)` 是页面自己的换票请求，被拒时抛出的错误要带 `status`。
	// 返回 `send` 的结果；返回 null 表示正在跳去登录，页面什么都不用做。
	// 登不上（初始化失败、取消登录、重新登录后仍被拒、登录回来仍算没登录）时抛出的错误带 `signIn: true`。
	// `session`：没登录 LINE 时先不带令牌问一次（页面允许用本站登录的账号），服务端不认再去登录。
	async function exchange(liffId, send, { session = false } = {}) {
		// 没配 LIFF 或 SDK 没载入：只剩本站登录的账号这一条路，认不认由服务端定
		if (!liffId || !window.liff) return send("");
		let ready = true;
		try {
			await init(liffId);
		} catch (error) {
			// SDK 自己也验令牌（地址里带来的、还没验过的那张），过期时 `init` 就失败，到不了服务端
			if (error && error.code === "INVALID_ID_TOKEN" && signIn(RENEW)) return null;
			// 本人在 LINE 登录页取消：这一次停下说明，下次打开照常能登录
			if (new URLSearchParams(location.search).has("liffOAuth2Error")) localStorage.removeItem(MARK);
			if (!session) throw Object.assign(error instanceof Error ? error : new Error(String(error)), { signIn: true });
			ready = false;
		}
		const signedIn = ready && window.liff.isLoggedIn();
		if (ready && !signedIn && !session) {
			if (signIn(FIRST)) return null;
			throw Object.assign(new Error("LINE sign-in did not take"), { signIn: true });
		}
		try {
			const result = await send((signedIn && window.liff.getIDToken()) || "");
			if (ready) localStorage.removeItem(MARK);
			return result;
		} catch (error) {
			if (!error || error.status !== 401) throw error;
			if (ready && signIn(signedIn ? RENEW : FIRST)) return null;
			error.signIn = true;
			throw error;
		}
	}

	window.PearnlyLineSignIn = { exchange, here };
})();
