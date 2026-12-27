/* 收款（11-11；用户 11-14 收成一页、一个权限）：在 LINE / CC / 网页录的收款与写进 Express（RE）或 MR.ERP（FR）的结果。收款员只看、只改自己录的，
 * 主账号与勾了「看全部记录」的是本公司全部（用户 12-23，服务端判）。
 * 页头「新建」（弹窗 `collection-new.js`，提交即放行）；点一行：草稿开原生弹窗改各张本次收、现金、各方式与折扣、销售员与部门，
 * 副按钮「撤回」；待写入 / 失败的看明细并可「撤回」（同 LINE【撤回】）；写进 Express 结果不明的给「重试」，原来那台电脑核不了的给「已在 Express 核对」；已写入的只看。改与撤回只认打开时的版本，别人刚改过回原因。
 * LINE 确认卡【编辑】打开 `pearnly-collections/<记录>`（旧地址 `pearnly-my-collections/<记录>` 转到这里）：那一笔已经不是草稿时
 * 先说「此卡片已失效」。看凭证照旧（共用原件查看器 `desk/viewer.js`）。
 *
 * 列表是共用的原生列表（`desk/list.js`）：服务端分页、白名单排序、原生筛选（`collection.records`）。 */
(() => {
	// 旧地址「我的收款」（11-11～11-14，已发出的 LINE 卡【编辑】）：整页打开时（经 LIFF、LINE 登录跳转、已登录直接开）在框架路由开始前
	// 换成「收款」页同一笔。外壳的路由白名单只认菜单里的页（`desk/actions.js`），旧页已不在菜单，等路由起来再转就被换回首页了（11-14 真机）。
	const LEGACY = "/desk/pearnly-my-collections";
	if (window.location.pathname === LEGACY || window.location.pathname.startsWith(LEGACY + "/")) {
		window.history.replaceState(window.history.state, "", "/desk/pearnly-collections"
			+ window.location.pathname.slice(LEGACY.length) + window.location.search + window.location.hash);
	}
	const p = frappe.pearnly;
	p.collections = async (page, t, wrapper) => {
		const api = "pearnly_erp_portal.collection.api.";
		const root = "pearnly-collections";
		// 状态词（用户 11-22 统一成 录入中 / 成功 / 失败 / 已取消）：同 LINE 回执（`collection.contracts.STATUS_WORDS`，契约测试比对）；
		// result_unknown 只是筛选值（不落库），筛选下拉与条件标签显示「结果不明」
		const STATUS_WORDS = {draft: "erp.collection.status.draft", queued: "Entering", writing: "Entering", written: "Succeeded",
			failed: "Failed", withdrawn: "Cancelled", result_unknown: "Result unknown"};
		// 结果不明（写没写进去不知道）单列，不并进失败（主会话 11-25，同 `collection.contracts.UNKNOWN_REASONS`）
		const UNKNOWN_REASONS = ["cc_desktop.result_unknown", "mrerp.result_unknown"];
		const result_unknown = (value, reason) => value === "failed"
			&& UNKNOWN_REASONS.some(code => String(reason || "").startsWith(code));
		// 正在写时点了撤回、还没了结（服务端 `withdrawing`，12-03 NLT #8）：「撤回中」
		const status_label = (value, reason, withdrawing) => (!value ? "" : withdrawing ? __("Withdrawing")
			: result_unknown(value, reason) ? __("Result unknown") : __(STATUS_WORDS[value] || value));
		const source_label = value => (value ? t(`erp.collection.source.${value}`) : "");
		const money = value => p.money(value);
		const amount = value => Number(value || 0);
		// 待写入、此刻在等 Express 关闭（服务端读的时候算的只读字段 `express_wait`，`collection.records`）：状态不变，
		// 列表悬浮说明与点开后的内容是现成那句（11-12）
		// 服务端拒了（别人刚改过、电脑正在写…）框架已经弹出那句话；这里只接住，不让它变成页面上没接住的错误
		const settle = promise => promise.catch(window.pearnlyReported(null, "collections"));
		const waiting = row => (row?.status === "queued" && row?.express_wait ? __("express.error.ACCOUNT_BUSY_LOCKED") : "");
		let list, creating = false;
		// 取不到收款员名单只是少了那一格的选项，页面与 LINE 卡打开的那一笔照常
		const staff = await p.call(api + "api_collection_collectors").catch(window.pearnlyReported([], "collections"));
		page.set_title(__("erp.nav.collections"));
		p.breadcrumbs({label: __("erp.nav.collections"), route: p.subroute(root)});
		const search = page.add_field({fieldname: "q", label: __("Search"), fieldtype: "Data",
			change: () => void list?.reload()});
		// 日期一直看得见（同收发存报表，`p.trade.day_pair`）：先选按收款日期还是录入日期，再选起止；收款员只列本公司有收款记录的人。
		// 都可以不填：只填开始 = 从那天起，只填结束 = 到那天止，两格同一天 = 只要那一天
		const reload = () => void list?.reload();
		const date_basis = page.add_field({fieldname: "date_basis", fieldtype: "Select", label: t("erp.collection.dateBasis"), default: "date",
			options: [{value: "date", label: __("Collection Date")}, {value: "entry", label: __("Entry Date")}], change: reload});
		const days = p.trade.head_days(page, () => ({change: reload}));
		const collector = page.add_field({fieldname: "collector", fieldtype: "Select", label: __("Collector"),
			options: [{value: "", label: __("Collector")}, ...staff], change: reload});
		const fields = {date_basis, ...days, collector};
		// 手机上框架把页头各格倒过来、一格一行：排回原来的顺序，两格一行；悬浮标签点过后会挡住上面一格，去掉
		const phone_head = () => {
			if (!frappe.is_mobile()) return;
			page.page_form.removeClass("flex-column").css("justify-content", "");
			page.page_form.children(".filter-section").addClass("w-100");
			page.page_form.append(search.$wrapper.addClass("col-12"), ...[date_basis, collector, days.date_from, days.date_to]
				.map(control => control.$wrapper.addClass("col-6").tooltip("dispose")));
			// 右边那格的日历按原生的「靠右」弹出，靠左会伸出屏幕、最右几天点不到
			const end = days.date_to, place = end.update_datepicker_position.bind(end);
			end.update_datepicker_position = () => {
				place();
				end.datepicker.update("position", end.datepicker.opts.position.replace("left", "right"));
			};
		};
		// 页头这几格交给服务端的参数（`date_from` / `entry_from` …，与下载弹窗的字段同名）
		const in_head = () => {
			const basis = fields.date_basis.get_value() === "entry" ? "entry" : "date";
			return {[`${basis}_from`]: fields.date_from.get_value() || undefined, [`${basis}_to`]: fields.date_to.get_value() || undefined,
				collector: fields.collector.get_value() || undefined};
		};
		const parameters = () => {
			const picked = p.filter_values(list);
			return {q: search.get_value() || undefined, ...in_head(),
				status: picked.status || undefined, source: picked.source || undefined,
				conditions: p.filter_conditions(list)};
		};

		const viewer_load = (row, number) => (/\.pdf$/i.test(row.file_name || "")
			? p.call(api + "api_collection_voucher_page", {file: row.file, page: number})
			: Promise.resolve({image: row.file_url, pages: 1}));

		async function open(name, from_card = false) {
			const data = await p.call(api + "api_collection", {name});
			if (data.status === "draft") return edit(name);
			const shown = (fieldname, label, value, fieldtype = "Data") => ({fieldtype, fieldname, label, read_only: 1,
				default: value ?? ""});
			const vouchers = (data.methods || []).filter(item => item.file);
			// 待写入、写入中、失败的可以撤回（同 LINE【撤回】）；写入中的先记「撤回中」，这一轮写完没写进去就撤掉（12-03 NLT #8）
			// 账本是 MR.ERP 的、已写入的也能撤回：MR.ERP 没有删除导入，撤回后转人工、单号留着（`collection.mrerp.withdraw`）
			// 写进 Express 结果不明的不撤回（Express 里可能已有），只给「重试」：钉回原电脑、按参照号查重再写（`collection.service.retry`）；它核不了的问人（`checkable`）
			const can_retry = Boolean(data.retryable);
			// 失败、确定没写进去的：「重试」原来这一笔（不用重填），旁边照旧能撤回
			const can_resend = Boolean(data.resendable);
			// 原来那台电脑自己会核的只写「结果不明」，不叫人先去 Express 看（用户 12-24，同单据弹窗）
			const checks_itself = data.reason === "cc_desktop.result_unknown" && !data.checkable;
			const can_withdraw = !can_retry && !checks_itself && !data.checkable && !data.withdrawing && (["queued", "failed"].includes(data.status)
				|| (data.status === "writing" && data.ledger !== "mrerp")  // MR.ERP 写入中撤不了
				|| (data.ledger === "mrerp" && data.status === "written"));
			const voided = data.mrerp_voided;
			const dialog = new frappe.ui.Dialog({title: data.name, size: "large", fields: [
				...(from_card ? [{fieldtype: "HTML", fieldname: "expired",
					options: `<p>${frappe.utils.escape_html(__("This card has expired. Use the latest card in LINE."))}</p>`}] : []),
				shown("customer_name", __("Customer Name"), data.customer_name),
				shown("customer", __("Customer Code"), data.customer),
				shown("doc_date", __("Collection Date"), data.doc_date, "Date"),
				shown("collector", __("Collector"), data.collector_name),
				shown("source", __("Source"), source_label(data.source)),
				{fieldtype: "Column Break"},
				shown("status", __("Status"), [status_label(data.status, data.reason, data.withdrawing), waiting(data)].filter(Boolean).join(" · ")),
				shown("docnum", data.ledger === "mrerp" ? __("MR.ERP No.") : __("Express No."), data.docnum),
				shown("book", __("Account Set"), data.book),
				shown("total", __("Total"), money(data.total)),
				...((data.reason_text && !checks_itself) || voided?.text ? [shown("reason", __("Reason"), voided?.text || data.reason_text, "Small Text")] : []),
				{fieldtype: "Section Break"},
				{fieldtype: "Table", fieldname: "invoices", label: __("Invoices"), cannot_add_rows: true,
					cannot_delete_rows: true, in_place_edit: false, read_only: 1,
					// 抵减单（减项 / 定金）记负数：从合计里扣
					data: (data.invoices || []).map(row => row.offset
						? {...row, remaining: -amount(row.remaining), amount: -amount(row.amount)} : row), fields: [
						{fieldtype: "Data", fieldname: "docnum", label: __("Invoice No"), in_list_view: 1, read_only: 1},
						{fieldtype: "Date", fieldname: "invoice_date", label: __("Invoice Date"), in_list_view: 1, read_only: 1},
						{fieldtype: "Currency", fieldname: "remaining", label: __("Outstanding Amount"), in_list_view: 1, read_only: 1},
						{fieldtype: "Currency", fieldname: "amount", label: __("Amount"), in_list_view: 1, read_only: 1},
					]},
				shown("cash", __("Cash"), money(data.cash)),
				{fieldtype: "Table", fieldname: "methods", label: __("Payments"), cannot_add_rows: true,
					cannot_delete_rows: true, in_place_edit: false, read_only: 1, data: data.methods || [], fields: [
						{fieldtype: "Data", fieldname: "prefix", label: __("Prefix"), in_list_view: 1, read_only: 1},
						{fieldtype: "Data", fieldname: "name", label: __("Collection Method"), in_list_view: 1, read_only: 1},
						{fieldtype: "Currency", fieldname: "amount", label: __("Amount"), in_list_view: 1, read_only: 1},
					]},
				...(vouchers.length ? [{fieldtype: "Section Break", label: __("Attachments")},
					...vouchers.map((item, index) => ({fieldtype: "Button", fieldname: `voucher_${index}`,
						label: item.name || item.prefix, click: () => void viewer.show(item.file)})),
					{fieldtype: "HTML", fieldname: "voucher_preview"}] : []),
			]});
			if (data.checkable) {
				// 结果不明、要人核对的：去账本里看过后记下（同单据弹窗「已在 Express / MR.ERP 核对」）；不给撤回
				const mrerp = data.ledger === "mrerp";
				dialog.set_primary_action(__(mrerp ? "mrerp.unknown.check" : "express.unknown.check"), () => check(data.name, mrerp, dialog));
			} else if (can_retry || can_resend) {
				dialog.set_primary_action(__("Retry"), () => void settle(retry(data.name, dialog)));
				if (can_resend) {
					dialog.set_secondary_action_label(__("Withdraw"));
					dialog.set_secondary_action(() => void settle(withdraw(data.name, dialog)));
				}
			} else if (can_withdraw) {
				dialog.set_primary_action(__("Withdraw"), () => void settle(withdraw(data.name, dialog)));
			} else if (voided) {
				// 已写进 MR.ERP 后撤回：在 MR.ERP 作废后要不要在 ERP 重录（原生确认框）
				dialog.set_primary_action(__("New"), () => ask_again(voided, dialog));
			}
			const viewer = vouchers.length
				? p.document_viewer(dialog.fields_dict.voucher_preview.$wrapper, {load: viewer_load}) : null;
			dialog.$wrapper.addClass("pearnly-dialog");
			dialog.onhide = () => viewer?.destroy();
			dialog.show();
			if (viewer) void viewer.show(vouchers[0].file);
		}

		// 原生日期框的可选范围（`df.min_date` / `max_date`）：几段期间的最早起、最晚止（服务端已截到今天；没有期间也不过今天）
		const period_range = rows => {
			const starts = (rows || []).map(row => row.start).sort(), ends = (rows || []).map(row => row.end).sort();
			return starts.length ? {min_date: frappe.datetime.str_to_obj(starts[0]),
				max_date: frappe.datetime.str_to_obj(ends[ends.length - 1])} : {max_date: frappe.datetime.str_to_obj(frappe.datetime.get_today())};
		};

		async function edit(name) {
			const data = await p.call(api + "api_collection_card", {name}, "POST");
			const card = data.card;
			const methods = data.methods || {transfers: []};
			const current = Object.fromEntries((card.methods || []).map(row => [row.prefix, row]));
			const kinds = [...(methods.transfers || []).map(row => ({...row, role: "transfer"})),
				...(methods.discount ? [{...methods.discount, role: "discount"}] : [])];
			// MR.ERP：一笔只收一种钱（现金或一个银行），折扣另算（`service.methods` 的 single）
			const paid_row = (card.methods || []).find(row => row.role === "transfer");
			const single_fields = () => [
				{fieldtype: "Select", fieldname: "single_method", label: __("Collection Method"),
					default: paid_row ? paid_row.prefix : "cash",
					options: [...(methods.cash ? [{value: "cash", label: __("Cash")}] : []),
						...(methods.transfers || []).map(row => ({value: row.prefix, label: row.label || row.name}))]},
				{fieldtype: "Currency", fieldname: "single_amount", label: __("Amount"),
					default: paid_row ? amount(paid_row.amount) : amount(card.cash)},
				...(methods.discount ? [{fieldtype: "Currency", fieldname: "discount", label: __("Discount"),
					default: amount(current[methods.discount.prefix]?.amount)}] : []),
			];
			const choice = (rows, current) => [...(rows || []).map(row => ({value: row.code, label: `${row.code} ${row.name}`.trim()})),
				...(current && !(rows || []).some(row => row.code === current) ? [{value: current, label: current}] : [])];
			// 写前被电脑拒、退回草稿（`collection.push`，11-14）：原因放最前（同 LINE 还回的卡），改了再放行
			const returned = card.returned ? [{fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), read_only: 1,
				default: card.reason_text}, {fieldtype: "Section Break"}] : [];
			const fields = [
				...returned,
				{fieldtype: "Data", fieldname: "customer", label: __("Customer"), read_only: 1,
					default: `${card.customer} ${card.customer_name}`},
				{fieldtype: "Data", fieldname: "book", label: __("Account Set"), read_only: 1, default: card.book},
				// 收款日期：只能在这笔冻结的那本账套的期间里（原生日期框限定范围，服务端 `service._redate` 再判；LINE【编辑】打开的也是这里）
				{fieldtype: "Date", fieldname: "doc_date", label: __("Collection Date"), reqd: 1, default: card.doc_date,
					...period_range(data.periods)},
				{fieldtype: "Column Break"},
				{fieldtype: "Select", fieldname: "salesman", label: __("Salesman"), default: card.salesman,
					options: [{value: "", label: ""}, ...choice(data.staff?.salesmen, card.salesman)]},
				{fieldtype: "Select", fieldname: "department", label: __("Department"), default: card.department,
					options: choice(data.staff?.departments, card.department)},
				{fieldtype: "Section Break", label: __("Invoices")},
				// 抵减单（减项 / 定金）：金额与未收都记负数（同新建弹窗、确认卡，用户 11-30），从合计里扣；交回按正数（服务端按类型扣）
				...card.invoices.map((row, index) => ({fieldtype: "Currency", fieldname: `invoice_${index}`,
					label: row.offset ? `${row.docnum} · ${row.rectyp === "0" ? __("Deposit") : __("Credit Note")}` : row.docnum,
					default: row.offset ? (-amount(row.amount) || 0) : amount(row.amount),
					description: __("Due {0}", [(row.offset ? "-" : "") + money(data.available?.[row.docnum] ?? row.remaining)])})),
				{fieldtype: "Section Break", label: __("Collection Method")},
				...(methods.single ? single_fields() : [
					...(methods.cash || amount(card.cash) ? [{fieldtype: "Currency", fieldname: "cash", label: __("Cash"),
						default: amount(card.cash)}] : []),
					...kinds.map((row, index) => ({fieldtype: "Currency", fieldname: `method_${index}`,
						label: row.role === "discount" ? __("Discount") : row.name, default: amount(current[row.prefix]?.amount)})),
				]),
			];
			const dialog = new frappe.ui.Dialog({title: card.name, fields, primary_action_label: __("Save"),
				primary_action: values => void settle((async () => {
					// 同新建弹窗（`p.collection_invoices`）：抵减单填负数或正数都按扣这么多（交正数）；发票行打负数照交、服务端拒并说出那句，不静默丢
					const invoices = p.collection_invoices(card.invoices.map((row, index) => ({docnum: row.docnum,
						amount: values[`invoice_${index}`], offset: row.offset})));
					const single = methods.single ? values.single_method || "" : "";
					// 方式同新建弹窗：MR.ERP 单格只交正数；多种方式照填的交（抵减大于发票时转账可填负数退给客户，原生 RE0000035）
					const chosen = methods.single ? [
						...(single && single !== "cash" ? [{prefix: single, amount: values.single_amount || 0,
							voucher: current[single]?.voucher || paid_row?.voucher || ""}] : []),
						...(methods.discount ? [{prefix: methods.discount.prefix, amount: values.discount || 0}] : []),
					].filter(row => amount(row.amount) > 0) : p.collection_methods(kinds.map((row, index) => ({prefix: row.prefix,
						amount: values[`method_${index}`] || 0, voucher: current[row.prefix]?.voucher || ""})));
					const cash = methods.single ? (single === "cash" ? (values.single_amount || 0) : 0) : (values.cash || 0);
					dialog.disable_primary_action();
					try {
						await p.call(api + "api_collection_save", {name: card.name, version: card.version,
							invoices: JSON.stringify(invoices), cash, methods: JSON.stringify(chosen),
						salesman: values.salesman || "", department: values.department || "",
						// 只在改了日期时带：没改的草稿照旧按放行当天记
						...(values.doc_date && values.doc_date !== card.doc_date ? {doc_date: values.doc_date} : {})}, "POST");
					} finally {
						dialog.enable_primary_action();
					}
					frappe.utils.play_sound("click");
					frappe.show_alert({message: __("Saved"), indicator: "green"});
					dialog.hide();
					void list?.reload();
				})())});
			dialog.set_secondary_action_label(__("Withdraw"));
			dialog.set_secondary_action(() => void settle(withdraw(card.name, dialog)));
			dialog.$wrapper.addClass("pearnly-dialog");
			dialog.show();
		}

		async function withdraw(name, shown) {
			const view = await p.call(api + "api_collection_withdraw", {name}, "POST");
			frappe.utils.play_sound("cancel");
			frappe.show_alert({message: status_label(view?.status || "withdrawn", view?.reason, view?.withdrawing), indicator: "orange"});
			shown?.hide();
			void list?.reload();
			if (view?.mrerp_voided) ask_again(view.mrerp_voided);
		}

		function check(name, mrerp, shown) {
			frappe.prompt(p.unknown_fields(mrerp), values => void settle((async () => {
				const entered = values.outcome === "entered";
				await p.call(api + "api_collection_check", {name, entered: entered ? 1 : 0, docnum: entered ? values.check_docnum || "" : ""},
					"POST");
				frappe.utils.play_sound("click");
				frappe.show_alert({message: __("Saved"), indicator: "green"});
				shown?.hide();
				void list?.reload();
			})()), __(mrerp ? "mrerp.unknown.check" : "express.unknown.check"));
		}

		async function retry(name, shown) {
			const view = await p.call(api + "api_collection_retry", {name}, "POST");
			if (view?.checkable) {
				// 点【重试】的这会儿那台电脑关了、移除了：没有交回去，重新打开明细问人
				shown?.hide();
				void list?.reload();
				return settle(open(name));
			}
			frappe.utils.play_sound("submit");
			frappe.show_alert({message: status_label(view?.status || "queued"), indicator: "blue"});
			shown?.hide();
			void list?.reload();
		}

		// 已写进 MR.ERP 后撤回：先说单号与在哪个菜单作废，再问要不要在 ERP 重录（是 → 新建收款）
		function ask_again(voided, shown) {
			// 两句都是服务端按当前语言出的（`collection.mrerp.voided_facts`）
			const message = [voided.text, voided.question].map(line => frappe.utils.escape_html(line)).join("<br>");
			frappe.confirm(message, () => {
				shown?.hide();
				void p.collection_new({on_done: () => void list?.reload()});
			});
		}

		// 列表现在的搜索、状态、来源写成给人看的几行（写法同清单最上面，`collection.vouchers._filters`）；没有就是空
		const listed_text = params => {
			const known = {status: [__("Status"), status_label], source: [__("Source"), source_label]};
			const rows = params.q ? [`${__("Search")}: ${params.q}`] : [];
			const picked = ["status", "source"].filter(field => params[field]).map(field => [field, "=", params[field]]);
			for (let [field, operator, value] of [...picked, ...JSON.parse(params.conditions || "[]")]) {
				if (!known[field]) continue;
				const [label, word] = known[field];
				if (operator === "is") [operator, value] = [value === "set" ? "!=" : "=", ""];
				const sign = {"=": "", in: "", "!=": "≠ ", "not in": "≠ "}[operator] ?? `${operator} `;
				rows.push(`${label}: ${sign}${[].concat(value).map(item => word(item) || "-").join(", ")}`);
			}
			return rows.join("\n");
		};

		// 下载收款凭证（用户 12-23）：几个条件任意组合，清空就是不限，填了的同时满足；每次打开日期都是当天、收款员「全部」，不带页头的筛选。
		// 列表正在搜索或按状态、来源筛选时（弹窗里没有这几格）：弹窗写明这些条件，日期与收款员也照列表现在的填，下到的就是列表上这些（用户 12-27）。
		// 一条都没有就在弹窗里说，不出空包；打包在后台做，做完自动下载（`p.export_file`）
		function download_slips() {
			// 改了一种日期，另一种还是打开时的当天（没动过）就清空：两种要同时满足，留着当天会一条都选不到（用户 12-23）
			const today = frappe.datetime.get_today(), touched = new Set();
			const listed = parameters(), narrowed = listed_text(listed);
			const first = key => (narrowed ? listed[key] || "" : key === "collector" ? "" : today);
			let clearing = false;
			const picked = basis => {
				// 框架填默认值也会叫到这里：两格都还是当天就不算人改过
				if (narrowed || clearing || !dialog || ["from", "to"].every(end => dialog.get_value(`${basis}_${end}`) === today)) return;
				touched.add(basis);
				const other = basis === "date" ? "entry" : "date";
				if (touched.has(other)) return;
				touched.add(other);
				clearing = true;
				Promise.all(["from", "to"].map(end => dialog.set_value(`${other}_${end}`, ""))).finally(() => {clearing = false;});
			};
			const pair = basis => {
				const [from, to] = p.trade.day_pair([`${basis}_from`, `${basis}_to`], name => ({default: first(name), change: () => picked(basis)}));
				return [from, {fieldtype: "Column Break"}, to];
			};
			let dialog = null;
			dialog = p.dialog(t("erp.collection.slips.download"), [
				...(narrowed ? [{fieldtype: "HTML", fieldname: "listed"}] : []),
				{fieldtype: "Section Break", label: __("Collection Date")}, ...pair("date"),
				{fieldtype: "Section Break", label: __("Entry Date")}, ...pair("entry"),
				{fieldtype: "Section Break"},
				{fieldtype: "Select", fieldname: "collector", label: __("Collector"), default: first("collector") || "all",
					options: [{value: "all", label: __("All")}, ...staff]},
			], t("erp.collection.slips.action"), async values => {
				const params = {q: listed.q, status: listed.status, source: listed.source, conditions: listed.conditions,
					...values, collector: values.collector === "all" ? undefined : values.collector};
				dialog.clear_alert();
				if (!(await p.call(api + "api_collections", {params, limit: 1})).total) {
					dialog.set_alert(p.escape(__("Nothing to show")), "warning");
					return;
				}
				dialog.hide();
				void p.export_file(`${api}api_collection_slips_download`, {params});
			});
			// 按纯文字放进去：HTML 控件的 options 会被框架当模板执行，搜索的字不能走那条
			if (narrowed) dialog.fields_dict.listed.$wrapper.append($("<div class=\"text-muted\">").append(narrowed.split("\n").map(row => $("<div>").text(row))));
			dialog.no_focus = true;  // 一打开不聚焦：聚焦到收款员会把下拉展开
		}
		page.add_inner_button(t("erp.collection.slips.download"), () => download_slips());

		list = p.list({page, doctype: "ERP Collection", compact_columns: true,
			// 本页支持的筛选条件（官方的字段下拉里只列这两个；日期与收款员在页头）
			filter_fields: [
				// 下拉与条件标签用格子同一套词（`labels`，list.js）；筛选值仍是原码
				{fieldname: "status", label: __("Status"), fieldtype: "Select", labels: status_label},
				{fieldname: "source", label: __("Source"), fieldtype: "Select", labels: source_label},
			],
			on_open: row => void settle(open(row.name)),
			columns: [
				{fieldname: "doc_date", width: 100, min_width: 84, label: __("Collection Date")},
				{fieldname: "collector", width: 110, min_width: 80, label: __("Collector"),
					format: (value, row) => row.collector_name || value || ""},
				{fieldname: "customer_name", width: 150, min_width: 96, label: __("Customer Name"),
					format: (value, row) => value || row.customer || ""},
				{fieldname: "invoice_summary", width: 190, min_width: 110, label: __("Invoices")},
				{fieldname: "cash", width: 90, min_width: 66, label: __("Cash"),
					format: value => (Number(value) ? money(value) : "")},
				{fieldname: "transfer", width: 90, min_width: 66, label: __("Bank Transfer"),
					format: value => (Number(value) ? money(value) : "")},
				{fieldname: "method_summary", width: 130, min_width: 80, label: __("Collection Method")},
				{fieldname: "discount", width: 80, min_width: 60, label: __("Discount"),
					format: value => (Number(value) ? money(value) : "")},
				{fieldname: "voucher_count", width: 70, min_width: 52, label: __("Attachments"),
					format: value => (Number(value) ? String(value) : "")},
				// 写入结果：写进去了显示 RE 号，否则显示状态（失败的原因在点开的弹窗里）
				{fieldname: "docnum", width: 110, min_width: 76, label: __("Express"),
					format: (value, row) => value || status_label(row.status, row.reason, row.withdrawing),
					title: (value, row) => waiting(row),
					cell_class: (value, row) => (row.status === "failed" && !result_unknown(row.status, row.reason)
						? "pearnly-payment-due" : "")},
			],
			// 列头点一下排序（服务端白名单 `collection.records.SORT_FIELDS`）
			sort_fields: ["doc_date", "collector", "customer_name", "cash", "transfer", "discount", "docnum"],
			load: async ({start, page_length, sort_by, sort_order}) => {
				const out = await p.call(api + "api_collections",
					{params: parameters(), start, limit: page_length, sort_by, sort_order});
				// 当前公司账本是 MR.ERP（`records.page` 的 ledger）：写入结果那一列的列头说 MR.ERP；表头在取数之后才画
				const column = list.columns.find(item => item.df.fieldname === "docnum");
				if (column) column.df.label = out?.ledger === "mrerp" ? __("MR.ERP") : __("Express");
				// 能录收款的人（服务端判，`records.page` 的 can_create）：页头「新建」
				if (out?.can_create && !creating) {
					creating = true;
					page.set_primary_action(__("New"), () => void p.collection_new({on_done: () => void list?.reload()}), "add");
				}
				return out;
			},
		});
		await list.ready;
		phone_head();
		// 写账回执改了状态（待写入 → 已写入 / 失败）：服务端推一个只带单号的事件（`collection.push._live`），在这一页就刷新列表
		// （原生 socket.io；连不上时照常手动刷新。11-15 真机：「待写入」写完不自己变）
		const live = frappe.utils.debounce(() => {
			if (frappe.get_route()[0] === root) void list?.reload();
		}, 800);
		frappe.realtime.off("pearnly_erp_collection_changed");
		frappe.realtime.on("pearnly_erp_collection_changed", () => live());
		// LINE 确认卡【编辑】打开的 `pearnly-collections/<记录>`：直接开那一笔（不是草稿了先说卡片已失效）
		const show = p.routed_page({wrapper, root, render: async (rest, still_current) => {
			if (rest.length > 1) {p.redirect_up(root); return;}
			if (rest.length === 1 && still_current()) await open(rest[0], true);
		}});
		await show();
	};
})();
