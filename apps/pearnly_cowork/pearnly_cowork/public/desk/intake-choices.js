/* 「新建录入」的弹窗：这一批的口径都在这里选完，二级页面只做上传与复核。
 *
 *   1. 目标 ERP（MR.ERP / Express / 仅识别）—— 先看连接状态：没连上 / 助手不在线的那张卡不可选，
 *      卡片自带「连接」；Express 的助手状态开着弹窗时每 30 秒重读一次（旧版同一节奏）；
 *   2. 两级账套 —— **目标 ERP 自己的账套目录**（用户 2026-09-26，见 `targets.js` 的 `catalog`）：
 *      MR.ERP 是「公司 → 年度」，Express 照真实用法是「年度（数据文件夹）→ 账套（登录列表原样）」
 *      （用户 2026-09-27）；用服务端存着的那份，「重新读取」才让助手重扫；上次选的账套下次预选；
 *   3. 进项 / 销项；
 *   4. 入账方式 —— **以第三方为准**（用户 2026-09-26），与旧线上 `mode_options` 一致（11-06 起 Express 不在这里选，见 MODE）：
 *      · MR.ERP 选付款方式（现金 / 赊账），进项、销项都一样（11-14 起现购照写，按现金供应商记账）；不选过账类型；
 *      · Express 选过账类型（服务 / 存货）；付款按票面由六级漏斗判定，复核页仍可逐张改。
 *        选了存货、这份账套又有两个以上合格的存货科目组且没选过：在这里选一次存回账套（用户 2026-09-28），
 *        以后这份账套新建的库存品都挂它；小助手还没读过这份账套时不问，提交前再问（`intake-upload.js`）。
 *   「仅识别」（用户 2026-09-26）：识别后导出复核工作簿、不推送，只选进项 / 销项。
 * 「只选账套」（`account_only`，12-15）：提交没记账套的票（先仅识别、LINE / CC 传进来没定去向的）时用同一个弹窗、同一份声明问一次
 *   推往哪：要推往的连接已定就锁住那张卡、不摆；没定才摆 ERP 卡（不含仅识别与自动录入规则）。这批票自己已有的进项 / 销项、
 *   入账方式不再问（`ACCOUNT_ONLY_SKIP`），其余各排（含以后加的）照常。关掉弹窗 = 这批不推。
 *   票自己的进项 / 销项随 `account_only.direction` 传进来（不摆这一排），「部门」这一格照它出、照同一份声明预填（12-15 主会话定）。
 * 这几排是**官方下拉**（用户 2026-09-25：ERP 那种卡片只留给目标系统）。都选好「继续」才可点；
 * 目标系统没就绪之前，后面几排没有选项、也点不动。目标卡片只有一份实现（`choice.js`）。
 */
(() => {
	const p = frappe.pearnly;

	p.intake_create = async (t, on_start, account_only = null) => {
		let snapshot = null;
		let catalog = null;            // 当前目标的两级账套目录（见 `targets.js` 的 `catalog`）
		let generation = 0;            // 换目标就作废上一次的目录轮询
		const picked = {target: null, connection: null, company: null, account_set_key: null,
			account_label: null, direction: null, posting_kind: null, payment: null, department: null};
		const STEP_FIELDS = ["company", "year", "direction", "posting_kind", "payment"];
		// 每个目标在入口要选的那一样（旧线上 `line_target_projection.mode_options`）。Express 不再整批选服务 / 存货：
		// 每一行在复核页或推送前按行定（存货 / 新建存货 / 记费用，11-06 按行选物料，评估 2026-11-06 第 15 节 C7）。
		const MODE = {mrerp: "payment"};
		// 「只选账套」时不问的几排：票上已有（识别出的进项 / 销项、按行定的入账方式）。
		const ACCOUNT_ONLY_SKIP = ["direction", "posting_kind", "payment"];
		const skipped = name => Boolean(account_only) && ACCOUNT_ONLY_SKIP.includes(name);
		const options = {
			direction: () => [{value: "purchase", label: t("intake.dir.purchase")},
				{value: "sales", label: t("intake.dir.sales")}],
			posting_kind: () => [{value: "service", label: __("Service")}, {value: "stock", label: __("Stock")}],
			payment: () => [{value: "cash", label: __("Cash")}, {value: "credit", label: __("Credit")}],
			company: () => (catalog?.groups || []).map(({value, label}) => ({value, label})),
			year: () => (catalog?.groups || []).find(row => row.value === picked.company)?.items || [],
		};

		// 下拉的变化一律走字段自己的 `onchange`（用户选和程序赋值都经过它）：产品皮肤把下拉换成了
		// 可搜索的组合框，输入框上的原生 change 只在失焦时才有，靠不住。
		const changed = name => () => on_change(name);
		const fields = [
			{fieldtype: "HTML", fieldname: "target"},
			// 公司 / 年度下方是读取中、读取失败、「CC 桌面版需更新」这类状态，留在下方（不是说明图标）
			{fieldtype: "Select", fieldname: "company", label: __("Company"), options: [], description_inline: 1, onchange: changed("company")},
			// 一个 Express 年度文件夹里可能有上百份账套，下拉不能只列前 99 个（官方默认）。
			{fieldtype: "Select", fieldname: "year", label: __("intake.target.year"), options: [], max_items: 1000, description_inline: 1,
				onchange: changed("year")},
			// 按钮一开始是隐藏的，Frappe 这时还没建按钮元素：点击要写在字段定义上，不能事后绑。
			{fieldtype: "Button", fieldname: "catalog_reload", label: __("intake.catalog.reload"), hidden: 1,
				click: () => { load_catalog(true); void reread_department(); }},
			{fieldtype: "Select", fieldname: "direction", label: t("intake.field.direction"), options: [],
				onchange: changed("direction")},
			// 部门（12-15，按批预选；12-18 用户定口径）：Express 选定账套与进项 / 销项后出，选项是「不记部门」+ 这份账套的部门，
			// 没有部门时只有「不记部门」并预选；不打星号；这一批全按它写。规则在服务端 `connections.batch_fields.dialog`
			{fieldtype: "Select", fieldname: "department", label: __("cowork.choice.department"), options: [], hidden: 1,
				onchange: changed("department")},
			{fieldtype: "Select", fieldname: "posting_kind", label: __("Posting Kind"), options: [], hidden: 1,
				onchange: changed("posting_kind")},
			{fieldtype: "Select", fieldname: "stock_acc_group", label: __("Inventory account group"), options: [], hidden: 1,
				onchange: () => paint_primary()},
			{fieldtype: "Select", fieldname: "payment", label: __("Payment Method"), options: [], hidden: 1,
				onchange: changed("payment")},
		];
		let started = false;
		const d = p.dialog(account_only ? __("intake.target.accountSet") : t("intake.action.new"), fields, __("Continue"), async () => {
			if (stock_needed()) {
				await p.intake_targets.choose_stock_group(snapshot.connections[picked.target], picked.account_set_key,
					d.get_value("stock_acc_group"));
			}
			remember(picked.connection, picked.account_set_key);
			p.intake_targets.prefetch_account(snapshot?.connections?.[picked.target], picked.account_set_key);
			started = true;
			d.hide();
			on_start({...picked});
		});
		// 上次在这条连接上选的账套，下次打开直接预选（只是本机的方便，读写失败就当没有）。
		const LAST = "pearnly.intake.account_set.";
		const remembered = connection => {
			try { return connection ? localStorage.getItem(LAST + connection) || "" : ""; } catch (error) { return ""; }
		};
		const remember = (connection, account) => {
			try { if (connection && account) localStorage.setItem(LAST + connection, account); } catch (error) { /* 无痕窗口等 */ }
		};

		const mode = () => MODE[picked.target] || null;
		const recognize_only = () => picked.target === p.intake_targets.RECOGNIZE_ONLY;
		const gated = () => Boolean(snapshot) && p.intake_targets.ready(picked.target, snapshot);
		// 「继续」只在该选的都选好时可用；其余情况是真禁用（不是只看着灰）。
		const paint_primary = () => {
			sync_stock_group();
			const ready = gated() && Boolean(account_only ? !recognize_only() && picked.account_set_key : picked.direction
				&& (recognize_only() || (picked.account_set_key && (!mode() || picked[mode()]))))
				&& (!stock_needed() || Boolean(d.get_value("stock_acc_group")));
			if (ready) d.enable_primary_action();
			else d.disable_primary_action();
			d.get_primary_btn?.()?.prop("disabled", !ready);
		};
		// 存货科目组：Express + 存货 + 选定账套时读这份账套的候选，该选才摆出下拉（见文件头）。
		let stock_key = null;
		let stock_view = null;
		const stock_needed = () => Boolean(stock_key) && p.intake_targets.stock_group_needed(stock_view);
		const paint_stock_group = () => {
			const show = stock_needed();
			d.set_df_property("stock_acc_group", "options", show ? p.intake_targets.stock_group_options(stock_view) : []);
			if (d.get_value("stock_acc_group")) d.set_value("stock_acc_group", "");
			d.set_df_property("stock_acc_group", "hidden", show ? 0 : 1);
		};
		const sync_stock_group = () => {
			const connection = snapshot?.connections?.[picked.target];
			const key = picked.target === "express" && picked.posting_kind === "stock" && picked.account_set_key
				&& connection?.name ? `${connection.name}\n${picked.account_set_key}` : null;
			if (key === stock_key) return;
			stock_key = key;
			stock_view = null;
			paint_stock_group();
			if (!key) return;
			void p.intake_targets.stock_group(connection, picked.account_set_key).then(view => {
				if (stock_key !== key) return;
				stock_view = view;
				paint_stock_group();
				paint_primary();
			});
		};
		// 部门：选定 Express 账套 + 进项 / 销项后向服务端要这一格（选项、预填）；换账套 / 方向 / 「重新读取」后重取。
		// 这份账套还没读到部门（刚请电脑读）时隔一会儿再取几次，读到了部门自己出现。
		let department_key = null;
		let department_view = null;
		const DEPARTMENT_RETRIES = 12, DEPARTMENT_RETRY_MS = 5000;
		const paint_department = () => {
			const view = department_view;
			const show = view?.state === "shown";
			d.set_df_property("department", "options", show ? view.options : []);
			d.set_df_property("department", "hidden", show ? 0 : 1);
			if (!show) { if (picked.department) set_value("department", null); return; }
			if (picked.department && !view.options.some(row => row.value === picked.department)) set_value("department", null);
			if (!picked.department && view.preselect) set_value("department", view.preselect);
		};
		const sync_department = async ({retries = 0, force = false} = {}) => {
			const connection = snapshot?.connections?.[picked.target];
			const key = picked.target === "express" && connection?.name && picked.account_set_key && picked.direction
				? `${connection.name}\n${picked.account_set_key}\n${picked.direction}` : null;
			if (key === department_key && !force) return;  // 同一账套同一方向已取过（`paint_year` 常被调用）
			if (key !== department_key) {
				department_key = key;
				department_view = null;
				if (picked.department) set_value("department", null);
				paint_department();
			}
			if (!key) return;
			const view = await p.intake_targets.batch_department(connection, picked.account_set_key, picked.direction);
			if (department_key !== key) return;
			// 刚才没有部门（只预选了「不记部门」）、这次读到了部门：换成这次的预填，不留着自动选的那一项
			if (!department_view?.departments && view.departments && picked.department === p.intake_targets.DEPARTMENT_NONE) {
				set_value("department", null);
			}
			department_view = view;
			paint_department();
			paint_primary();
			if (!view.departments && retries > 0) {
				setTimeout(() => { if (department_key === key && d.display) void sync_department({retries: retries - 1, force: true}); },
					DEPARTMENT_RETRY_MS);
			}
		};
		// 「重新读取」：连同所选账套的主档立刻重读（读到过的也读），Express 里刚加的部门读到后出现在这一格
		const reread_department = async () => {
			const connection = snapshot?.connections?.[picked.target];
			if (picked.target !== "express" || !picked.account_set_key) return;
			department_key = null;
			await p.intake_targets.prefetch_account(connection, picked.account_set_key, {force: true});
			await sync_department({retries: DEPARTMENT_RETRIES, force: true});
		};
		let lost = false;  // 上次在这条连接上选的账套不在目录里了：不替人换成别的
		const set_value = (name, value) => {
			const key = name === "year" ? "account_set_key" : name;
			picked[key] = value || null;
			if (d.get_value(name) !== (value || "")) d.set_value(name, value || "");
		};
		/** 按当前状态重铺一排下拉：没就绪就清空并禁用；选过的值不在新选项里就清掉。 */
		const paint = name => {
			if (skipped(name)) {
				d.set_df_property(name, "hidden", 1);
				return;
			}
			const ready = gated() && (name !== "year" || Boolean(picked.company));
			const list = ready ? options[name]() : [];
			d.set_df_property(name, "options", list);
			d.fields_dict[name].$input?.prop("disabled", !ready || !list.length);
			const key = name === "year" ? "account_set_key" : name;
			if (picked[key] && !list.some(row => row.value === picked[key])) set_value(name, null);
			else if (!picked[key] && d.get_value(name)) d.set_value(name, "");  // 上一级换了：清掉旧显示
			if (!picked[key] && list.length === 1 && ["company", "year", "payment"].includes(name) && !(name === "year" && (lost || list[0].left_over))) {
				set_value(name, list[0].value);  // 只有一个可选就直接选上；原来用的那本不在、只剩这一本的除外（D-222）
			}
		};
		// 选定的 Express 账套：够得到它的电脑都不支持排头要的载荷版本时，在下拉下面写「CC 桌面版需更新」（仍可选，第 6 批）
		let noted = null;
		const note_account = () => {
			const connection = snapshot?.connections?.[picked.target];
			const key = picked.target === "express" ? picked.account_set_key : null;
			if (key === noted) return;
			noted = key;
			d.set_df_property("year", "description", "");
			if (!key) return;
			void p.intake_targets.account_note(connection, key).then(text => {
				if (noted === key) d.set_df_property("year", "description", text);
			});
		};
		const paint_year = () => {
			paint("year");
			const year = options.year().find(row => row.value === picked.account_set_key);
			const company = options.company().find(row => row.value === picked.company);
			picked.account_label = year ? [company?.label, year.label].filter(Boolean).join(" · ") : null;
			note_account();
			void sync_department();
		};
		const paint_mode = () => {
			d.set_df_property("posting_kind", "hidden", skipped("posting_kind") || mode() !== "posting_kind");
			d.set_df_property("payment", "hidden", skipped("payment") || mode() !== "payment");
			for (const name of ["posting_kind", "payment"]) {
				if (mode() !== name && picked[name]) set_value(name, null);
				paint(name);
			}
		};
		const paint_catalog = () => {
			const connection_label = p.intake_targets.TARGETS.find(row => row.adapter === picked.target)?.label || "";
			let note = "";
			if (catalog?.loading) note = __("intake.catalog.loading", [connection_label]);
			else if (catalog?.error_code) note = p.intake_targets.catalog_error(catalog.error_code);
			else if (catalog && !catalog.groups.length) note = __("intake.catalog.ERR_ACCOUNT_SET_EMPTY");
			d.set_df_property("company", "description", note);
			// Express 先年度（数据文件夹）后账套；MR.ERP 先公司后年度。
			const express = picked.target === "express";
			d.set_df_property("company", "label", express ? __("intake.target.year") : __("Company"));
			d.set_df_property("year", "label", express ? __("intake.target.accountSet") : __("intake.target.year"));
			d.set_df_property("catalog_reload", "hidden", !(catalog?.collector_available && !recognize_only()));
			d.fields_dict.catalog_reload.$input?.prop("disabled", Boolean(catalog?.loading));
			// 仅识别不对接任何 ERP：两级账套整排不摆。
			for (const name of ["company", "year"]) d.set_df_property(name, "hidden", recognize_only() ? 1 : 0);
			paint("company");
			paint_year();
			paint_primary();
		};
		const open_steps = () => {
			for (const name of STEP_FIELDS) paint(name);
			paint_year();
			paint_mode();
			paint_catalog();
		};

		/** 读目标 ERP 的两级账套：用服务端那份；`reload` 时让助手重扫、扫完再换（旧的照常可选）。
		 *  上次选的账套在目录里就预选；没选过的用连接的默认账套。上次选的不在了、或那本是「剩下的那本」（服务端 `left_over`，
		 *  公司用的是另一本）都不预选，请人选（D-222）。 */
		const load_catalog = (reload = false) => {
			const run = ++generation;
			if (!reload) catalog = null;
			else if (catalog) { catalog = {...catalog, loading: true, error_code: null}; paint_catalog(); }
			const connection = snapshot?.connections?.[picked.target];
			if (!gated() || !connection || recognize_only()) {
				paint_catalog();
				return;
			}
			void p.intake_targets.catalog(connection, {
				alive: () => run === generation,
				reload,
				on_update: next => {
					catalog = next;
					// Express 的账套键是规范化后的路径（小写、反斜杠），连接上存的默认账套是原样路径。
					const same_key = (a, b) => String(a).replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase()
						=== String(b).replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
					const locate = key => {
						for (const group of key ? next.groups : []) {
							const item = group.items.find(row => same_key(row.value, key));
							if (item) return {group, item};
						}
						return null;
					};
					const last = remembered(connection.name);
					// 上次选的、或弹窗里刚选的（点了「重新读取」）不在了：之后一直不替人选，直到换目标
					lost = lost || Boolean(next.groups.length && [last, picked.account_set_key].some(key => key && !locate(key)));
					paint_catalog();  // 先把选项铺上，下面的预选才落得进下拉
					if (picked.company || lost) return;
					const found = locate(last || next.default_key);
					if (found) {
						set_value("company", found.group.value);
						paint_year();
						if (!found.item.left_over) set_value("year", found.item.value);
						paint_catalog();
					}
				},
			}).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-choices"); return (error => {
				if (run !== generation) return;
				catalog = {groups: [], ...catalog, loading: false, error_code: error?.exc_type || "ERR_UNEXPECTED"};
				paint_catalog();
			})(caughtError); });
		};

		// 第四张卡片「自动录入规则」（2026-10-07）：不是推送目标，点了关掉弹窗进规则页；规则页脚本没加载时不摆。
		const folder_card = () => account_only ? [] : [p.intake_folder_card?.()].filter(Boolean);
		const target_rows = () => p.intake_targets.TARGETS.filter(target =>
			!account_only || target.adapter !== p.intake_targets.RECOGNIZE_ONLY);
		const paint_targets = () => {
			picked.connection = snapshot.connections[picked.target]?.name || null;
			target_choice.set_items([...target_rows().map(target => ({
				value: target.adapter,
				label: target.label,
				status: p.intake_targets.describe(target.adapter, snapshot),
				disabled: !p.intake_targets.ready(target.adapter, snapshot),
				action: target.action !== "connect" ? null : p.intake_targets.connect_action(target.adapter, snapshot, refresh),
			})), ...folder_card()]);
		};
		// 「只选账套」且票上已有连接：用那一条（不一定是主连接），目录、在线都按它
		const fixed = account_only?.target && account_only?.connection ? {[account_only.target]: account_only.connection} : null;
		const refresh = async () => {
			snapshot = await p.intake_targets.state(fixed);
			paint_targets();
			open_steps();
			load_catalog();
		};
		// 助手上下线只体现在心跳上，没有推送事件：开着弹窗时定时重读。只有状态真的变了才重画，
		// 当前目标的就绪与否变了才重读目录（不打断正在选的下拉）。
		const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
		const signature = state => p.intake_targets.TARGETS.map(target =>
			[p.intake_targets.describe(target.adapter, state), p.intake_targets.ready(target.adapter, state)]);
		const watch = setInterval(async () => {
			if (document.hidden || !snapshot) return;
			const next = await p.intake_targets.state(fixed).catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "intake-choices"); return (() => null)(caughtError); });
			if (!next || same(signature(next), signature(snapshot))) return;
			const was_ready = gated();
			snapshot = next;
			paint_targets();
			if (gated() !== was_ready) {
				open_steps();
				load_catalog();
			}
		}, 30000);

		function on_change(name) {
			const key = name === "year" ? "account_set_key" : name;
			const value = d.get_value(name) || null;
			if (picked[key] === value) return;  // 程序赋值时已先记进 picked，这里不重复处理
			picked[key] = value;
			if (name === "company") {
				picked.account_set_key = null;  // 换公司，年度要重选
				paint_year();
			}
			if (name === "year") {
				paint_year();
				// 选定账套就请电脑读它的主档（读过很久的才读），部门这一格靠它
				void p.intake_targets.prefetch_account(snapshot?.connections?.[picked.target], picked.account_set_key)
					.then(found => sync_department({retries: found?.requested ? DEPARTMENT_RETRIES : 0, force: true}));
			}
			if (name === "direction") { paint_mode(); void sync_department(); }
			paint_primary();
		}
		d.onhide = () => {  // 关掉弹窗就停止目录轮询与助手状态重读
			generation += 1;
			clearInterval(watch);
			if (!started) account_only?.on_close?.();
		};

		const host = name => d.fields_dict[name]?.$wrapper;
		const target_choice = p.cowork_choice(host("target"), {
			items: [...target_rows().map(target => ({value: target.adapter, label: target.label})), ...folder_card()],
			on_change: value => {
				if (value === "folder") {
					d.hide();
					void frappe.set_route("pearnly-intake", "folders");
					return;
				}
				lost = false;
				picked.target = value;
				picked.connection = snapshot?.connections?.[value]?.name || null;
				for (const name of ["company", "year", "posting_kind", "payment"]) set_value(name, null);
				open_steps();
				load_catalog();
			},
		});
		// 四张卡片排成两排（2026-10-07）：只作用在这个弹窗的目标卡片上，别处的卡片组不变。
		if (folder_card().length) host("target").addClass("pearnly-intake-targets-quad");
		// 目标系统这一组是卡片，自己带一个标题（下拉那几组的标题由字段标签给）。
		$("<div class='pearnly-choice-title'>").text(__(t("intake.target.title"))).prependTo(host("target"));
		target_choice.set_enabled(true);
		if (account_only?.target) {
			// 要推往的连接已定：锁住那张卡、不摆（只剩账套等几排）
			picked.target = account_only.target;
			host("target").addClass("hidden");
		}
		// 「只选账套」：票上已有的进项 / 销项当作已选（这一排不摆），部门格按它出
		if (account_only?.direction) picked.direction = account_only.direction === "sales" ? "sales" : "purchase";
		open_steps();
		await refresh();
		return d;
	};
})();
