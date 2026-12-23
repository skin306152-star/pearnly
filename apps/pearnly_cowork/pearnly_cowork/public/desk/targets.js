/* 目标 ERP（MR.ERP / Express）两条通道的现状与动作，给录入那一步用。
 *
 * 状态一律取自服务端合同，前端不推断"连没连上"：
 *   · 连接：`pearnly_cowork.connections.api.records`（给出 adapter / enabled / 凭据有无）；
 *   · 助手：`pearnly_cowork.companion.api.online`（在不在线，录入角色可用）；
 *   · 安装包：`pearnly_cowork.companion.api.installer`（程序本体不在本仓，地址是部署配置）。
 *
 * **界面上不出现 Cowork 自己的公司资料**（用户 2026-09-25：Cowork 不记账、只留记录）：
 * 连接落在哪一份归属上由服务端解析，这里既不显示也不传。要选的「公司 / 年度」是
 * **目标 ERP 那边的**账套（用户 2026-09-26：以第三方为准），见下方 `catalog`。
 *
 * 两条通道各带一颗属于自己的按钮：MR.ERP 云端连接（网址；登录在 CC 桌面版里授权），Express 在商家
 * 自己的电脑上跑助手，所以先装上并绑定助手。
 * 文案尽量用产品已有的术语：状态词就是连接域那三个（`connect.state.*`）。
 */
(() => {
	const p = frappe.pearnly;
	const API = {
		connections: "pearnly_cowork.connections.api.",
		companion: "pearnly_cowork.companion.api.",
	};
	// 目标的定义只在这一处：卡片、状态、按钮都从它派生。
	// 「仅识别」（用户 2026-09-26）：识别后导出复核工作簿，不走任何推送，所以不需要连接。
	const TARGETS = [
		{adapter: "mrerp", label: "MR.ERP", action: "connect"},
		{adapter: "express", get label() {return __("company.connect.expressLocal");}, action: "connect"},
		{adapter: "none", get label() {return __("intake.target.recognizeOnly");}, action: null},
	];
	const RECOGNIZE_ONLY = "none";
	const key = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

	/** 每种 ERP 只认主连接（服务端 `records` 标的 `main`：最早建、启用、不挂客户），与电脑登记、LINE、CC 同一条。 */
	const main_of = (rows, adapter) => (rows || []).find(row => row.adapter === adapter && row.main) || null;

	/** 两条通道的现状：连接记录，外加 Express 池的状态（有没有能写的电脑、在不在线）。
	 *  ``fixed``：`{adapter: 连接名}`，那种 ERP 用这条连接而不是主连接（提交没记账套的票时按票上的连接问，`intake-choices.js` 的
	 *  `account_only`）；不在列表里就当没有。 */
	async function state(fixed = null) {
		const rows = (await p.call(API.connections + "records", {limit: 100})) || [];
		const connections = {};
		for (const target of TARGETS) {
			const name = fixed?.[target.adapter];
			connections[target.adapter] = name ? rows.find(row => row.name === name) || null : main_of(rows, target.adapter);
		}
		// 助手在不在线走不要求管理权限的 `online`：只有录入角色的员工也要能选 Express。
		const express = connections.express;
		const agent = express ? await p.call(API.companion + "online", {connection: express.name}) : null;
		return {connections, agent};
	}

	/** 一条通道现在该怎么描述：文案 + 颜色档。判据全部来自服务端字段。 */
	function describe(adapter, snapshot) {
		if (adapter === RECOGNIZE_ONLY) return null;
		const connection = snapshot.connections[adapter];
		if (!connection) return {text: __("connect.state.notConnected"), tone: "gray"};
		if (!connection.enabled) return {text: __("connect.state.disabled"), tone: "red"};
		// Express 以池里能写的电脑**实际连上**为准（服务端 `online`：3 分钟内报过到），只生成密钥不算。
		if (adapter === "mrerp" || snapshot.agent?.online) return {text: __("connect.state.connected"), tone: "green"};
		// 第 6 批（ADR-021，D4）：能写的电脑都关着 →「电脑离线」，仍可选（排队，开机后写）；池里有电脑、却没有一台能写 →
		// 「没有能写的电脑」；一台电脑都没有 → 现有「CC 桌面版未连接」。
		// 能替他写的同事电脑在线时服务端已算在线（领单时判，用户 11-17 定稿）
		if (snapshot.agent?.writers_known) return {text: __("intake.agent.state.offline"), tone: "orange"};
		return {text: __(snapshot.agent?.computers ? "intake.agent.state.noWriter" : "intake.agent.state.missing"),
			tone: "orange"};
	}

	/** 选定 Express 账套后：排在这份账套最前面的单要的载荷版本，池里够得到它的电脑没有一台支持（`api.online` 按账套问的
	 *  `needs_update`，与推送记录上的 `payload_version_outdated` 同一判据）→「CC 桌面版需更新」；否则空串。读不出也是空串。 */
	async function account_note(connection, account_set_key) {
		if (connection?.adapter !== "express" || !account_set_key) return "";
		// `online` 只收 GET：用产品壳 p.call（默认 GET），不用 frappe.xcall（默认 POST，回 403 弹「没有权限」，11-08）
		const found = await p.call(API.companion + "online", {connection: connection.name, account_set_key})
			.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
		return found?.needs_update ? __("intake.agent.state.needsUpdate") : "";
	}

	/** 卡片上的「连接」按钮：已连接（状态已写「已连接」）不再出按钮；没连、停用、电脑不在线才出（12-10 走查 O6）。
	 *  新建弹窗与自动录入规则弹窗共用这一处，判据同 `describe`。 */
	function connect_action(adapter, snapshot, on_done) {
		if (adapter === RECOGNIZE_ONLY || describe(adapter, snapshot)?.tone === "green") return null;
		return {label: __("Connect"), on_click: () => void (adapter === "express"
			? express_dialog({connection: snapshot.connections.express, on_done})
			: connect_dialog({connection: snapshot.connections.mrerp, on_done}))};
	}

	/** 能不能进上传识别：MR.ERP 要有可用连接；Express 要池里有能写的电脑（`writers_known`，关着也算：排队等开机后写）。 */
	function ready(adapter, snapshot) {
		if (adapter === RECOGNIZE_ONLY) return true;
		const connection = snapshot.connections[adapter];
		if (!connection || !connection.enabled) return false;
		if (adapter === "mrerp") return true;
		return Boolean(snapshot.agent?.writers_known ?? snapshot.agent?.online);
	}

	/** 助手安装包：没配地址就如实说，不猜一个我们并不拥有的下载链接。 */
	async function download_agent() {
		const info = await p.call(API.companion + "installer");
		if (!info?.configured) {
			frappe.msgprint({title: __("intake.target.download"), indicator: "orange",
				message: __("intake.installerMissing")});
			return;
		}
		window.open(info.url, "_blank", "noopener,noreferrer");
	}

	/** MR.ERP 的连接只留一个入口（用户 11-07）：CC「设置 → 连接」最上面的 MR.ERP 一行（地址 + 在 CC 桌面版中授权，
	 *  frontend/assistant 的 components/mrerp-connect.tsx）。这里新开一页到那一栏（CC 认 `?settings=connections`），
	 *  Desk 不再自己弹窗；回到这页后卡片状态照原来的定时重读刷新。 */
	function connect_dialog() {
		window.open("/assistant?settings=connections", "_blank", "noopener");
	}

	/**
	 * Express 的连接：「下载助手」+ 连接状态。2026-10-10 起不用配对码：在装有 Express 的电脑上装 CC、
	 * 用本账号登录，桌面端就按账号权限自动连上（服务端 `companion.api.register`，没有 Express 通道时由它建）。
	 */
	async function express_dialog({connection, on_done}) {
		return helper_dialog({connection, adapter: "express", title: __("company.connect.connectLocal"), on_done});
	}

	/**
	 * 给一条连接配小助手，Express 与 MR.ERP 同一个弹窗（2026-10-09）。MR.ERP 的小助手只读文件夹（定时任务）。
	 * 开着时每 3 秒问一次在不在线（`online`，录入角色也能问），电脑一连上就变「已连接」。
	 */
	async function helper_dialog({connection, adapter, title, on_done}) {
		const d = new frappe.ui.Dialog({
			title,
			fields: [
				{fieldtype: "HTML", fieldname: "state"},
				{fieldtype: "Button", fieldname: "download", label: __("intake.target.download"),
					description: __("intake.agent.loginHint"), click: () => void download_agent()},
			],
		});
		const paint = online => d.fields_dict.state.$wrapper.html(online
			? `<span class="indicator-pill green">${__("connect.state.connected")}</span>`
			: `<span class="indicator-pill orange">${__("intake.agent.state.missing")}</span>`);
		const check = async () => {
			if (!connection && adapter) {
				// 还没有通道：电脑登录 CC 时服务端会建，建好后接着问它
				const rows = await frappe.xcall(API.connections + "records", {limit: 100}).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => [])(caughtError); });
				connection = main_of(rows, adapter);
			}
			if (!connection) return paint(false);
			const result = await p.call(API.companion + "online", {connection: connection.name}).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
			paint(Boolean(result?.online));
		};
		const timer = setInterval(() => void check(), 3000);
		d.$wrapper.addClass("pearnly-dialog");
		d.onhide = () => {
			clearInterval(timer);
			void on_done?.();
		};
		paint(false);
		d.show();
		await check();
		return d;
	}

	/* ── 公司 / 年度：第三方 ERP 自己的账套目录 ──────────────────────────────
	 *
	 * 目录只认服务端合同（`connections.api.targets`）：MR.ERP 由服务端登录去读选公司页
	 * （`connections/mrerp_collector.py`），Express 由已连上的助手上报。两级怎么分由服务端给
	 * （`groups`，与 LINE 同一份，见 `targets/catalog_groups.py`）：
	 *   · MR.ERP：公司 → 年度（年度就是 MR.ERP 的账套名）；
	 *   · Express：年度 → 账套，照 Express 的真实用法（用户 2026-09-27）：年度是数据文件夹
	 *     （打开哪一年的 Express），账套是那个文件夹登录列表里的一行，名字与顺序原样。
	 * **打开弹窗用服务端存着的那份，不现扫**（用户 2026-09-27）：助手发现登记表有变化会自己上报；
	 * 要全盘重扫（例如新建了年度文件夹）就点「重新读取」。服务端还没有目录时才自动读一次。
	 * 选中的值是账套键（`comidyear:seldb` / Express 路径）；推送时服务端按当前目录核对，
	 * 写入前助手再对照 Express 登记表核一次。
	 */
	// 旧版轮询节奏：前 10 秒每 0.8 秒一次，之后每 2.5 秒；助手首次全盘扫描较慢，放足余量再停。
	const POLL = {fast_ms: 800, fast_for_ms: 10000, slow_ms: 2500, give_up_ms: 330000};
	const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

	/** 连接上配置的默认账套（MR.ERP 的年/库、Express 的账套路径），用来预选。 */
	function default_key(connection) {
		const config = connection?.config || {};
		if (connection?.adapter === "mrerp") {
			return config.comidyear && config.seldb ? `${config.comidyear}:${config.seldb}` : "";
		}
		return config.account_set || config.account_dir || "";
	}

	function catalog_view(connection, data, extra = {}) {
		return {groups: data.groups || [], status: data.status, error_code: data.error_code || null,
			default_key: default_key(connection), collector_available: Boolean(data.collector_available), ...extra};
	}

	/**
	 * 给出服务端存着的目录；`reload` 为真（「重新读取」）或服务端还没有目录时，才让助手 / 服务端
	 * 重新读一次，读完换成新的（期间旧的照常能选）。`alive()` 为假时停止轮询。
	 */
	async function catalog(connection, {on_update, alive, reload = false}) {
		const read = () => p.call(API.connections + "targets", {name: connection.name});
		let data = await read();
		if (!alive()) return;
		const empty = !(data.groups || []).length && data.status === "missing";
		if (!data.collector_available || !(reload || empty)) {
			on_update(catalog_view(connection, data, {loading: false}));
			return;
		}
		on_update(catalog_view(connection, data, {loading: true}));
		const request = await p.call(API.connections + "request_refresh",
			{name: connection.name, request_key: key()}, "POST");
		const started = Date.now();
		let status = request;
		while (alive()) {
			if (status.status === "succeeded") {
				data = await read();
				// 助手的自动上报可能已经在这次结果之后又更新了一版，同样算数。
				if (Number(data.revision) >= Number(status.result_revision)) {
					if (alive()) on_update(catalog_view(connection, data, {loading: false}));
					return;
				}
			} else if (status.status === "failed" || status.status === "superseded") {
				if (alive()) on_update(catalog_view(connection, data, {loading: false, error_code: status.error_code
					|| "ERR_UNEXPECTED"}));
				return;
			}
			const elapsed = Date.now() - started;
			if (elapsed > POLL.give_up_ms) {
				on_update(catalog_view(connection, data, {loading: false, error_code: "ERR_TIMEOUT"}));
				return;
			}
			await wait(elapsed < POLL.fast_for_ms ? POLL.fast_ms : POLL.slow_ms);
			if (!alive()) return;
			status = await p.call(API.connections + "refresh_status",
				{name: connection.name, request_id: request.request_id});
		}
	}

	/**
	 * 选定 Express 账套就让助手去读这份账套的主档（商品、存货科目组、记账指纹、科目表），识别期间读完，
	 * 推送前的库存检查才有这份账套的资料（用户 2026-09-27）。读不到不拦推送，失败不打扰用户。
	 * 已经在读、刚读过就不再排，也不打断正在读的（服务端 `ensure_account_masters`）。
	 */
	function prefetch_account(connection, account_set_key, {force = false} = {}) {
		if (connection?.adapter !== "express" || !account_set_key) return Promise.resolve(null);
		return p.call(API.connections + "ensure_account_masters",
			{name: connection.name, account_set_key, ...(force ? {force: 1} : {})}, "POST").catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
	}

	/* ── 按批预选的部门（12-15，服务端唯一声明 `connections.batch_fields`，弹窗口径 `dialog`，用户 12-18）──
	 * 回 `{state, options:[{value,label}], preselect}`：不是 Express、没选账套或方向 → hidden；其余都出这一格：
	 * 「不记部门」+ 这份账套的部门；没有部门时只有「不记部门」，读过确实没有才预选（还没读到、读不到不预选）。 */
	const DEPARTMENT_NONE = "__none__";
	async function batch_department(connection, account_set_key, direction) {
		if (connection?.adapter !== "express" || !account_set_key || !direction) return {state: "hidden", options: [], preselect: ""};
		const view = await p.call(PUSH_API + "batch_department", {connection: connection.name, account_set_key, direction})
			.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
		const options = view?.options?.length ? view.options : [{code: DEPARTMENT_NONE}];  // 读不到同没有部门
		return {state: "shown", preselect: view?.preselect || "",  // 读不到时不预选（可能有部门）
			departments: options.filter(row => row.code !== DEPARTMENT_NONE).length,
			options: options.map(row => ({value: row.code,
				label: row.code === DEPARTMENT_NONE ? __("cowork.department.none") : [row.code, row.name].filter(Boolean).join(" · ")}))};
	}

	/* ── 存货科目组：每个账套选一次（用户 2026-09-28）──
	 * 以后在这份账套新建的库存品都挂所选的组。候选是小助手为这份账套上报、判过确是存货科目的组；
	 * 只有一个就不问（直接用它），一个都没有由推送拦下（要会计先在 Express 建组）。 */

	/** 这份 Express 账套的存货科目组：`{known, groups, chosen}`。读不到当作未知（不问、不拦）。 */
	async function stock_group(connection, account_set_key) {
		if (connection?.adapter !== "express" || !account_set_key) return null;
		return p.call(API.connections + "stock_acc_group", {name: connection.name, account_set_key}).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
	}

	/** 该请用户选：候选已知、合格的有两个以上、这份账套还没选过。 */
	function stock_group_needed(view) {
		return Boolean(view?.known && !view.chosen && (view.groups || []).length >= 2);
	}

	/** 下拉选项：「码 · 科目号 · 科目名 · N 个商品在用」（用量帮会计认出这家真在用的组）。 */
	function stock_group_options(view) {
		return (view?.groups || []).map(group => ({value: group.acccod, label: [group.label,
			typeof group.used_by === "number" ? __("used by {0} items", [group.used_by]) : ""].filter(Boolean).join(" · ")}));
	}

	function choose_stock_group(connection, account_set_key, acccod) {
		return p.call(API.connections + "choose_stock_acc_group", {name: connection.name, account_set_key, acccod}, "POST");
	}

	/** 请用户选一次（原生弹窗 + 下拉）。选好存下返回 true；关掉弹窗返回 false。 */
	function ask_stock_group(connection, account_set_key, view) {
		return new Promise(resolve => {
			const d = p.dialog(__("Inventory account group"), [{fieldtype: "Select", fieldname: "acccod",
				label: __("Inventory account group"), options: stock_group_options(view), reqd: 1}], __("Save"),
			async values => {
				await choose_stock_group(connection, account_set_key, values.acccod);
				resolve(true);
				d.hide();
			});
			d.onhide = () => resolve(false);
		});
	}

	/* ── MR.ERP 导入菜单：每个账套每类单据选一次（用户 2026-09-28）──
	 * 菜单号是各公司自己的；只有当前年度已关联日记账的菜单能用（服务端从 MR.ERP 导入页读出来，见
	 * `targets/mrerp_menus.py`）。某类只有一个就不问（直接用它）；多个且没选过、或选过的已失效时请人选一次，
	 * 按连接 + 账套 + 单据类型记住。一个都没有由推送拦下（要先在 MR.ERP 关联日记账）。 */
	const MENU_KINDS = {purchase: ["purchase", "purchase_expense"], sales: ["sales_credit", "sales_cash"]};
	const MENU_READ = {every_ms: 1500, give_up_ms: 90000};

	/** 这份 MR.ERP 账套的菜单视图；`fresh` 为真或还没读过时，先让服务端去 MR.ERP 读一次再给（这时带 `read_now`）。读不到返回 null。 */
	async function mrerp_menu(connection, account_set_key, {fresh = false} = {}) {
		if (connection?.adapter !== "mrerp" || !account_set_key) return null;
		const args = {name: connection.name, account_set_key};
		const read = () => p.call(API.connections + "mrerp_menu", args).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
		let view = await read();
		// 菜单与主档都读到过才直接用（09-28 起读过菜单的账套还没读过主档，第一次要补读）
		if (!view || (view.known && view.defaults?.known && !fresh)) return view;
		const request = await p.call(API.connections + "request_mrerp_menu", args, "POST").catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "targets"); return (() => null)(caughtError); });
		if (!request) return view;
		const started = Date.now();
		while (Date.now() - started < MENU_READ.give_up_ms) {
			await wait(MENU_READ.every_ms);
			view = await read();
			if (!view) return null;
			if ((view.observed_at || "") >= request.requested_at || (view.error_at || "") >= request.requested_at) {
				return {...view, read_now: true};
			}
		}
		return view;
	}

	/** 这张票会用到、要请人选的单据类型（方向没定就四类都看）。 */
	function mrerp_menu_needed(view, direction) {
		const kinds = MENU_KINDS[direction] || [...MENU_KINDS.purchase, ...MENU_KINDS.sales];
		return kinds.filter(kind => view?.kinds?.[kind]?.needed);
	}

	/* 主档默认值（部门 / 员工 / 科目等，用户 2026-10-08）：这家公司 MR.ERP 主档里某项只有一个就不问，多个时请人选一次，
	 * 按连接 + 账套记住（服务端 `targets/mrerp_masters.py`）。与菜单同一个弹窗一次问齐。 */
	const DEFAULT_FIELDS = {
		sales: ["branch", "dept", "job", "store", "employee", "area", "delivery", "customer_type", "ar_account",
			"bank_account", "product_group"],
		purchase: ["branch", "dept", "job", "store", "employee", "supplier_type", "ap_account", "product_group",
			"unit", "expense_account"],
	};

	function mrerp_default_needed(view, direction) {
		const fields = DEFAULT_FIELDS[direction] || [...new Set([...DEFAULT_FIELDS.sales, ...DEFAULT_FIELDS.purchase])];
		return fields.filter(field => view?.defaults?.fields?.[field]?.needed);
	}

	/**
	 * 推 MR.ERP 前，这份账套这张票会用到的菜单得定下来。要选时导入页不是刚读的就重读一次（选项可能刚变），
	 * 再用原生弹窗一次选齐；选好存下返回 true，关掉弹窗返回 false（这份账套的票这次先不推）。
	 * 读不到菜单不在这里拦（推送时服务端会核对并说明原因）。
	 */
	/** ``asking``（可选）：真要弹窗前调一次（整批提交时由调用方先撤下遮罩；不用问就不撤，遮罩不闪）。 */
	async function mrerp_menu_ready(connection, account_set_key, direction, {asking} = {}) {
		const any_needed = view => mrerp_menu_needed(view, direction).length || mrerp_default_needed(view, direction).length;
		let view = await mrerp_menu(connection, account_set_key);
		if (!any_needed(view)) return true;
		// 刚去 MR.ERP 读过的不再重读（11-11 真站点实测：连读两次 = 登录两次、踢会计两次）
		if (!view?.read_now) view = await mrerp_menu(connection, account_set_key, {fresh: true});
		const needed = mrerp_menu_needed(view, direction);
		const defaults = mrerp_default_needed(view, direction);
		if (!needed.length && !defaults.length) return true;
		const option_label = option => [option.code, option.name].filter(Boolean).join(" · ");
		asking?.();
		return new Promise(resolve => {
			const d = p.dialog(__(defaults.length ? "intake.mrerpDefault.title" : "intake.mrerpMenu.title"), [
				...needed.map(kind => ({fieldtype: "Select", fieldname: kind,
					label: __(`intake.mrerpMenu.${kind}`), reqd: 1,
					options: view.kinds[kind].options.map(option => ({value: option.idmenu, label: option.label || option.idmenu})),
				})),
				...defaults.map(field => ({fieldtype: "Select", fieldname: `default_${field}`,
					label: __(`intake.mrerpDefault.${field}`), reqd: 1,
					options: view.defaults.fields[field].options.map(option => ({value: option.code, label: option_label(option)})),
				})),
			], __("Save"), async values => {
				for (const kind of needed) {
					await p.call(API.connections + "choose_mrerp_menu",
						{name: connection.name, account_set_key, doc_type: kind, idmenu: values[kind]}, "POST");
				}
				for (const field of defaults) {
					await p.call(API.connections + "choose_mrerp_default",
						{name: connection.name, account_set_key, field, code: values[`default_${field}`]}, "POST");
				}
				resolve(true);
				d.hide();
			});
			d.onhide = () => resolve(false);
		});
	}

	/* ── Express 账套里系统猜不准的决定：选一次、记住后同类自动套用（用户 2026-09-28）──
	 * 对方档（同税号几个档 / 分店号对不上）、存货（票面叫法对不上 Express 存货名）、服务类费用科目、
	 * 现购 / 赊购、小票税额抵不抵进项、部门、多仓账套的默认仓（不预选，用户 12-04）。判定在服务端（`push/express/choices.py`），这里只把
	 * 要问的一次问齐。选好存下返回 true；关掉弹窗返回 false（这张票这次先不推）。 */
	const PUSH_API = "pearnly_cowork.push.application.api.";
	const NEW_CHOICE = "__new__";
	const EXPENSE_CHOICE = "__expense__";  // 存货对照的「记费用」：这一行不建存货、写成费用行（11-06 按行选）
	// 服务品进项税口径（12-04 起复核页也问：不问 CC 桌面版写赊购单时拒写 SERVICE_VAT_BASIS_CHOICE）
	const CHOICE_VALUES = {payment: ["cash", "credit"], vat: ["claim", "expense"], service_vat: ["accrual", "cash_basis"]};

	/* 题目说清楚（提问重做 12-16 / 12-17）：标题、顶部单号与对方、题名、分节、原件按共用排法（`pearnly_core/public/desk/choice-dialog.js`，
	 * ERP 同一份）；这里只给每题的选项。 */
	function choice_field(item, index, renew) {
		// 对方档按方向叫 Express 的栏名「客户编号 / 供应商编号」（12-14 用户同意）；有上下文时题名直说「选择客户 / 选择商品…」
		const kind = item.kind === "party" ? (String(item.subject || "").startsWith("sales|") ? "customer" : "supplier") : item.kind;
		const label = p.choice_dialog.label(item) || [__(`cowork.choice.${kind}`), item.label].filter(Boolean).join(" · ");
		// 默认值：写账规则给的当前值优先（同以前）；没有时用写账前置判定卡同一份预选（服务端共用分派 `preselect.propose` 给每题的
		// ``preselect``，12-04：对方档、默认仓、收入科目等也有默认值）；费用科目的预选就是第一条建议（下面另有兜底）
		const base = {fieldname: `c${index}`, label, reqd: 1, default: item.current || item.preselect?.value || undefined};
		// 选项多的不分是哪种题：都到服务端按页搜（门槛与搜法同引导卡、LINE）；「新建」「记费用」由服务端排在末尾（`service.with_options`）
		const text = row => (row.entry ? row.name || __("guide.option.unit.factor") : row.code === NEW_CHOICE ? __("cowork.choice.new") : row.code === EXPENSE_CHOICE ? __("cowork.choice.expenseLine")
			: [row.code, row.name === row.code ? "" : row.name, row.branch && row.branch !== "00000" ? row.branch : ""].filter(Boolean).join(" · "));
		const suggested = (item.suggested || []).filter(row => row?.code);
		if (!base.default && suggested.length) base.default = suggested[0].code;  // 没有预选时预选第一条建议；仍要点「保存」才算选定
		const long = p.choice_dialog.long(item, text, renew);
		if (long) return {...base, ...long};
		// 票上没读到客户（12-23）：整份客户表里打字找（多的上面已到服务端搜）；没有名字，不给「新建」（`service.with_options`）
		if (item.kind === "party" && item.missing) return {...base, fieldtype: "Autocomplete", ...(item.typed ? {ignore_validation: true} : {}), options: (item.options || []).map(row => ({value: row.code, label: text(row)}))};
		if (["party", "department", "location", "unit", "pay_method"].includes(item.kind)) {
			return {...base, fieldtype: "Select", options: (item.options || []).map(row => ({value: row.code, label: text(row)}))};
		}
		if (CHOICE_VALUES[item.kind]) {
			return {...base, fieldtype: "Select", options: CHOICE_VALUES[item.kind].map(value => ({value,
				label: __(`cowork.choice.${value}`)}))};
		}
		const options = (item.options || []).map(row => ({value: row.code, label: text(row)}));
		// 主档没报上来（科目表空）时只能手填科目码，服务端照样核。
		return {...base, fieldtype: options.length ? "Autocomplete" : "Data", options};
	}

	// 存货题选了「新建」时紧跟一个原生勾选框「允许负库存」（12-17 用户定：由人定；默认不勾。勾 = 写 Y，不勾 = 不写、跟账套）
	const NEGALLOW = "negallow";
	// 题上标了 ``no_negallow``（「新建」建的不是库存品：销售服务行，12-19 真机 B6）不出，同 CC 卡 `offersNegallow`
	const offers_negallow = item => item.kind === "item" && !item.no_negallow;
	function negallow_field(index) {
		return {fieldtype: "Check", fieldname: `n${index}`, label: __("express.item.negallow"), default: 0,
			depends_on: `eval:doc.c${index} === "${NEW_CHOICE}"`};
	}

	// 这份账套的科目表还没读到（服务端已请电脑读，`view.wait`）：一般十几秒读完，等一会儿再问；还没读到就照实说、这次先不推。
	const MASTERS_WAIT = {every_ms: 3000, give_up_ms: 45000};

	/** ``asking`` 同 :func:`mrerp_menu_ready`：要弹说明或选择窗前调一次，不用问不调。
	 * 答完一轮再查一遍：有的题要等前一题定了才判得出（选完同税号对方档，才知道这家要不要问服务品进项税口径），同一次接着问完，
	 * 不留到推送时停成「需人工」（12-17 真机 A1：两张票 `choice_needed:service_vat`，要再点一次提交）。每轮至少问一道这次没问过的题，
	 * 服务端再回已问过的（没收下）就停，交推送照常判。 */
	async function express_choices_ready(connection, account_set_key, history, posting_kind, {asking, batch, closed} = {}) {
		const args = {history, connection: connection.name, account_set_key, posting_kind: posting_kind || undefined, options: "page"};
		// ``picked``：弹窗里已选、还没保存的物料（W8）；主档还没读到时回空，弹窗先不动
		const fetch = async picked => {
			const view = await p.call(PUSH_API + "choices", picked.length ? {...args, picked: JSON.stringify(picked)} : args, picked.length ? "POST" : "GET");
			return view?.wait ? null : view?.needed;
		};
		const asked = new Set();  // 这次已问过 / 已照用的题（类别 + 记答案的键）
		const asked_key = item => `${item.kind}|${item.record_subject || item.subject}`;
		for (;;) {
			let view = await p.call(PUSH_API + "choices", args);
			const started = Date.now();
			if (view?.wait?.state === "reading") frappe.show_alert({message: view.wait.message, indicator: "blue"});
			while (view?.wait?.state === "reading" && Date.now() - started < MASTERS_WAIT.give_up_ms) {
				await wait(MASTERS_WAIT.every_ms);
				view = await p.call(PUSH_API + "choices", args);
			}
			if (view?.wait) {
				asking?.();
				frappe.msgprint({message: view.wait.message, indicator: "orange"});
				return false;
			}
			const all = (view?.needed || []).filter(item => !asked.has(asked_key(item)));
			if (!all.length) return true;
			const later = async picked => (await fetch(picked))?.filter(item => !asked.has(asked_key(item)));
			const answered = await express_choices_round(connection, account_set_key, history, later, all, {asking, batch, closed});
			if (!answered) return false;
			// 没轮到问的（费用科目等物料题答「记费用」）不算问过：物料选了别的、服务端仍要定科目时下一轮照问
			answered.forEach(item => asked.add(asked_key(item)));
		}
	}

	/** 一轮：这几道题里同一次提交答过的照用，其余弹窗问齐；存下回这一轮问到的题，关掉弹窗回 false。``fetch(picked)``：按弹窗里
	 * 已选的物料再取一次题（`choice_dialog.follow`）。 */
	async function express_choices_round(connection, account_set_key, history, fetch, all, {asking, batch, closed} = {}) {
		// 同税号几个对方档：答案记在这张票自己的键（``record_subject``）上；这一次提交里同一题（``subject``）答过的照用，不再弹
		const key = item => `${account_set_key}|${item.subject}`;
		const reused = item => Boolean(item.record_subject && batch?.has(key(item)));
		const known = all.filter(reused);
		const needed = all.filter(item => !known.includes(item));
		const reuse = known.map(item => ({kind: item.kind, subject: item.record_subject, value: batch.get(key(item)),
			label: item.label || ""}));
		const save = async items => p.call(PUSH_API + "save_choices", {history, connection: connection.name, account_set_key,
			items: JSON.stringify(items)}, "POST");
		if (!needed.length) {
			await save(reuse);
			return known;
		}
		asking?.();
		return new Promise(resolve => {
			// 标题 = 描述句（用户 12-17，取代 12-16 的「选择对应档案 / 此账套仅需选择一次」）：只有一种描述句时标题就是它；几种时标题
			// 「这张票有 N 项需要选择」、每种一节（节标题 = 描述句）。同税号几个对方档题排最前（同以前）；管多久仍在每题题名后面
			const name = at => `c${at}`;
			const later = async picked => (await fetch(picked))?.filter(item => !reused(item));
			let live;
			const renew = () => later(live?.picked() || []);  // 令牌过期时按此刻的暂答重取：补出来的题也找得回
			const field = (item, index) => [
				{...choice_field(item, index, renew), ...p.choice_dialog.depends(needed, item, name)},
				...p.choice_dialog.entry(item, name(index)), ...(offers_negallow(item) ? [negallow_field(index)] : [])];
			const fields = p.choice_dialog.fields(needed, field);
			const fallback = __("choice.manyTitle", [needed.length]);
			let saved = false;
			// 没有描述句的题（旧回包）兜底同多题那句「这张票有 N 项需要选择」，不再露旧词「此账套仅需选择一次」
			const d = p.dialog(p.choice_dialog.title(needed, fallback), fields,
				__("Save"), async values => {
					if (await live.settled()) return;  // 刚选的物料又带出（或收起）了题：弹窗留着接着答
					const skipped = needed.filter(item => !p.choice_dialog.asked(needed, item, at => values[name(at)]));
					const items = needed.map((item, index) => ({kind: item.kind, subject: item.record_subject || item.subject,
						value: p.choice_dialog.entered(item, values, name(index)), label: item.label || ""})).filter((_answer, index) => !skipped.includes(needed[index]));
					// 选了「新建」的存货：勾没勾都记一条（Y / N），N 只表示问过、不写进 Express
					needed.forEach((item, index) => {
						if (offers_negallow(item) && values[`c${index}`] === NEW_CHOICE) {
							items.push({kind: NEGALLOW, subject: item.record_subject || item.subject, value: values[`n${index}`] ? "Y" : "N",
								label: item.label || ""});
						}
					});
					needed.forEach((item, index) => { if (item.record_subject && batch) batch.set(key(item), values[`c${index}`]); });
					await save([...items, ...reuse]);
					saved = true;
					d.hide();
					resolve([...known, ...needed.filter(item => !skipped.includes(item))]);
				});
			live = p.choice_dialog.follow(d, needed, {name, field, fetch: later, fallback});
			p.choice_dialog.original(d, needed);  // 原件：底部与「保存」同一行，新标签页开原件第一页（用户 12-17）
			// 人关掉了弹窗（区别于账套主档还在读）：调用方据此记失败（12-16）；存下后收起的不算关掉
			d.onhide = () => { if (saved) return; closed?.(); resolve(false); };
		});
	}

	/** 目录失败的原因：错误码有对应文案就用，没有就给通用那一句（不把原始码摆给商家）。 */
	function catalog_error(code) {
		const text = __(`intake.catalog.${code}`);
		return text === `intake.catalog.${code}` ? __("intake.catalog.ERR_UNEXPECTED") : text;
	}

	p.intake_targets = {TARGETS, RECOGNIZE_ONLY, DEPARTMENT_NONE, account_note, batch_department, catalog, catalog_error, connect_action, connect_dialog, describe, download_agent,
		prefetch_account,
		express_dialog, helper_dialog,
		stock_group, stock_group_needed, stock_group_options, choose_stock_group, ask_stock_group,
		mrerp_menu, mrerp_menu_needed, mrerp_default_needed, mrerp_menu_ready,
		express_choices_ready,
		ready, state};
})();
