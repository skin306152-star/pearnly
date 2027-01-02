/* Shared business line fields, composed from native Dialog/Grid controls. */
(() => {
	const p = frappe.pearnly;
	// 仓库字段一律是**官方原生**的 Link → `ERP Warehouse`，下拉里只列当前公司的仓库
	// （仓库属于公司，一租户多公司）。`df.get_query` 是框架 Link 控件自己认的写法：
	// 给一个普通对象它就当过滤条件用（`link.js`：`$.isPlainObject(get_query)`）。
	p.warehouse_query = () => ({
		filters: {company: frappe.boot.pearnly_company || "", is_active: 1},
	});
	// 库位格（盘点的「实际仓位」）：原生 Autocomplete，选项按这一行的仓库从服务端按输入取（`inventory.locations`）。
	// 仓库没建仓位清单时没有选项、照旧手输；建了清单就从清单选（服务端同样核）。库存只到仓库（11-19），仓位只在盘点里记。
	p.location_query = warehouse => doc => ({ query: "pearnly_erp_portal.inventory.locations.api_location_options",
		params: { warehouse: (typeof warehouse === "function" ? warehouse(doc) : warehouse) || doc?.warehouse || "" } });
	// 仓库（多仓闭环 P1，G2–G4；11-19 按行选仓，同 Express 原生）：采购、销售、入库、出库、物料调整明细每行一个仓库，调拨单头一出一进，
	// 期初、盘点单头一个仓。建议仓按服务端 `warehouses.prefill`（来源 → 唯一启用仓 → 空 = 必须选；多仓不替人选，用户 12-24），
	// 看得见、可改；服务端不再替人猜。只有一个仓的公司明细不出仓库栏（服务端自动取唯一仓）。
	p.place = {
		// `{warehouse, single}`：建议仓与「这家公司只有一个启用仓」
		async defaults(kind, { company, context } = {}) {
			const result = await p.call("pearnly_erp_portal.inventory.warehouses.api_prefill",
				{ kind, company: company || frappe.boot.pearnly_company || "", context: context || "" });
			const warehouse = result?.warehouse || "";
			// 先取好显示名（Link 的标题缓存），`put` 写进去时显示就是同步的
			if (warehouse && !frappe.utils.get_link_title("ERP Warehouse", warehouse)) {
				await frappe.utils.fetch_link_title("ERP Warehouse", warehouse);
			}
			if (result?.department) await p.department.title(result.department);
			return { warehouse, single: Boolean(result?.single),
				departments: Boolean(result?.departments), department: result?.department || "" };
		},
		// 一组行上的仓先取好显示名（Link 的标题缓存）：只读的单据详情直接按缓存画，没取过的显示成编号
		// （11-20 线上：采购详情第 1 行仓库显示 WH-00002，同公司销售详情碰巧取过才显示名称）
		async titles(rows) {
			const codes = [...new Set((rows || []).map(row => row?.warehouse).filter(Boolean))]
				.filter(code => !frappe.utils.get_link_title("ERP Warehouse", code));
			await Promise.all(codes.map(code => frappe.utils.fetch_link_title("ERP Warehouse", code)));
		},
		async prefill(kind, options = {}) {
			return (await p.place.defaults(kind, options)).warehouse;
		},
		// 把服务端给的建议仓写进表头那格：只在还空着时写，并且**同步**写（不走 `set_value` 的 Link 校验）。
		// 原生 `set_value` 校验那一来一回期间控件处于「正在变更」，人这时选别的仓会被框架丢掉，校验回来又显示建议仓（10-31）；
		// 建议仓本来就是服务端按这家公司启用的仓算出来的，不需要再校验。`notify`：写完照常走这一格的 onchange。
		put(form, fieldname, warehouse, { notify = false } = {}) {
			const control = form?.fields_dict?.[fieldname];
			if (!control || !warehouse || control.get_value()) return;
			control.set_input(warehouse);
			if (notify) control.df.onchange?.call(control);
			form.refresh_dependency?.();
		},
		// 单头一格官方仓库 Link（只列当前公司启用的仓；调拨的调入仓 `fieldname: "to_warehouse"`）
		field({ label, editable = true, reqd = false, warehouse, onchange, depends_on, fieldname = "warehouse" } = {}) {
			return { fieldtype: "Link", options: "ERP Warehouse", fieldname, label,
				get_query: p.warehouse_query(), only_select: true, reqd: reqd ? 1 : 0,
				// 能改时不用 `default`（它走 Link 校验，见 `put`），由 `track` 建好时同步写进去；只读照旧
				...(editable ? { pearnly_place: warehouse || "" } : { default: warehouse || "" }),
				read_only: editable ? 0 : 1, depends_on, onchange: () => onchange?.() };
		},
		// 单头从 `before` 换成 `after`：行上的仓空着或等于旧单头仓的跟着换（逐行改过的不动）。`rows`：[{get(key), set(values)}]。
		follow(rows, before, after) {
			const same = (a, b) => String(a || "") === String(b || "");
			if (same(before, after)) return;
			for (const row of rows) {
				if (!row.get("warehouse") || same(row.get("warehouse"), before)) row.set({ warehouse: after || "" });
			}
		},
		// 单头那格接到明细行（期初的表头仓作各行默认）：`form` 是单头所在的表单，`rows()` 回此刻的明细行（[{get, set}]）。
		// 那格的 onchange 调 `changed()`。`live: false`：表单还要整批填值（打开已有的单），填完调 `sync()` 才开始跟。
		track(form, rows, { live = true, fieldname = "warehouse" } = {}) {
			p.place.put(form, fieldname, form?.fields_dict?.[fieldname]?.df?.pearnly_place);
			const read = () => form.get_value(fieldname) || "";
			let last = read(), started = live;
			return {
				sync() { last = read(); started = true; },
				changed() {
					if (!started) return;
					const now = read();
					if (now === last) return;
					const before = last;
					last = now;
					p.place.follow(rows(), before, now);
				},
			};
		},
		// 明细新加的一行用哪个仓：跟上一行（还没有行就用建议仓）
		next(previous, fallback) {
			return previous || fallback || "";
		},
	};
	// 这一页按哪家公司：LINE 卡片「编辑」打开别家公司的单时是那一家（`p.page_company` 换进来的），其余是当前公司
	p.current_company = () => frappe.boot.pearnly_page_company || (frappe.boot.pearnly_companies || []).find(row => row.is_current);
	// 单头「部门」（12-22）：照 Express 一张单一个、可以留空。只有这家公司有启用的部门才出（单上已经记着的照样显示）。
	// 建议值随 `p.place.defaults` 一起取；人清空了就是不记，提交时照空的交（`value`），服务端不再补。
	p.department = {
		used: () => Boolean(p.current_company()?.departments),
		// 这家公司的部门归账本管（Express / MR.ERP，服务端 `masters.departments.ledger_managed`）：这里不建、不改名
		managed: () => Boolean(p.current_company()?.departments_managed),
		async title(name) {
			if (name && !frappe.utils.get_link_title("ERP Department", name)) await frappe.utils.fetch_link_title("ERP Department", name);
		},
		query: () => ({ filters: { company: frappe.boot.pearnly_company || "", is_active: 1 } }),
		every: () => ({ filters: { company: frappe.boot.pearnly_company || "" } }),  // 查旧单用（导出）：停用的也列
		value: values => values?.department || "",
		// 建议的部门跟着仓走（12-24）：多仓公司打开表单时还没有仓，人选了仓再按它取一次建议（仓库可以绑部门；服务端存单也按这个仓取建议，
		// 不跟的话人没见过的建议会被当成「清空过」）。部门那格还是上次建议的值才换，人改过、清空过的不动。`warehouse()` 回单上第一个仓。
		// 回 `{changed, settled, state}`：换仓、删行时调 `changed`；提交前等 `settled`（取建议还没回来、上次没取成的再取一次）；
		// `state` 搬到整页时带过去接着跟（`from` / `department`）。
		follow(form, kind, { company, department = "", warehouse, from = "" }) {
			let last = from, offered = department, running = null;
			const run = async () => {
				const control = form?.fields_dict?.department;
				const now = warehouse() || "", before = last;
				if (!control || !now || now === last) return;
				last = now;
				const untouched = () => (control.get_value() || "") === offered;
				if (!untouched()) return;
				let found;
				try { found = await p.place.defaults(kind, { company, context: now }); }
				catch (error) { if (last === now) last = before; throw error; }
				if (last !== now || !untouched() || found.department === offered) return;
				offered = found.department;
				control.set_input(offered);
			};
			const changed = () => (running = run());
			return { changed, state: () => ({ department: offered, from: last }), async settled() {
				await running?.catch(error => globalThis.pearnlyCaught?.(error, "department"));
				await changed();
			} };
		},
		// 列表：一列名称、一个原生筛选（公司没有部门时都不出）
		column: () => (p.department.used() ? [{ fieldname: "department_name", width: 110, min_width: 76, label: __("Department") }] : []),
		filter: () => (p.department.used() ? [{ fieldname: "department", label: __("Department"), fieldtype: "Link" }] : []),
	};
	// 当前公司接了 Express（启动数据里当前那家带 `express_linked`）：仓库由 Express 主档同步来、期初从 Express 读回，
	// ERP 里不给新建仓、不录期初（服务端同样拒，多仓闭环 P1）
	// 当前公司的仓库归哪种账本管（服务端 `inventory.warehouses.ledger_of`）：空 = 自己建；接了 Express / MR.ERP 的只从账本读回
	p.warehouse_ledger = () => p.current_company()?.warehouses_ledger || "";
	// 当前公司那几样（归不归账本管……）重取一次：启动数据是登录时的，刚接上账本、没刷新过页面时还是旧的（D-154）。LINE 里打开别家公司的单
	// 用的是随单给的那一家，不动；取不到照原来的
	p.refresh_company = async () => {
		if (frappe.boot.pearnly_page_company) return;
		const { companies } = await p.call("pearnly_erp_portal.masters.api.api_company_context");
		const row = p.current_company(), fresh = (companies || []).find(item => item.is_current);
		if (row && fresh?.name === row.name) Object.assign(row, fresh);
	};
	p.express_company = () => Boolean(p.current_company()?.express_linked);
	// 当前公司接过 Express（同步落过库）：列表出 Express 列；断开后已写进 / 已断开的单照样看得见（主会话 11-01）
	p.express_used = () => p.express_company() || Boolean(p.current_company()?.express_used);
	// 当前公司的类型（用户 10-29）：汽车 / 手机电器按台管理，普通公司不出按台的格子与弹窗（服务端 `companies.unit_tracking` 同一口径）
	const UNIT_KINDS = { vehicle: "vehicle", device: "device" };
	p.unit_kind = () => UNIT_KINDS[p.current_company()?.company_type] || "";
	p.unit_tracking = () => Boolean(p.unit_kind());
	// 能不能改这类主档（供应商 / 客户 / 物料）：认服务端启动数据 `pearnly_edit`。原生 `frappe.model.can_write` 把「能建」也算成能写，
	// 录采购 / 销售的人只能在单据里新建（12-10 走查 O2），打开已有的要是只读；启动数据里没有的表照旧看原生写权限
	p.can_edit_master = doctype => {
		const known = frappe.boot.pearnly_edit || {};
		return doctype in known ? Boolean(known[doctype]) : Boolean(frappe.model.can_write(doctype));
	};
	// 识别来的单的「票面合计」（写账前与合计核对）：草稿随表单改；已提交、还没写进账本的单也能单独改这一栏（服务端
	// `express.api.set_printed_total` 留版本记录，停在票面合计上的单当场重新写账）
	p.printed_editable = (doc, editable) => editable || (doc.status === "submitted" && Boolean(doc.ocr_review)
		&& !["written", "mismatch"].includes(doc.ledger_state));
	p.save_printed_total = async (doctype, doc, value) => {
		if (!value || flt(value) === flt(doc.printed_total)) return;
		await p.call("pearnly_erp_portal.express.api.set_printed_total", {doctype, name: doc.name, value}, "POST");
		doc.printed_total = value;
		p.success(__("Saved"), "click");
	};
	p.terminal_query = () => ({
		filters: {company: frappe.boot.pearnly_company || "", is_active: 1},
	});
	// 单据写进 Express 的情况（CC 桌面版直连 ERP，ADR-025）：状态、Express 单号、停下的原因；要人拿主意的项在这里选一次
	// （服务端只认这份账套里有的值，选过记在这家公司名下），转人工的可以再写一次。
	// 给人看的状态词（用户 11-22 统一成 录入中 / 成功 / 失败）：列表、详情、Express 弹窗与 LINE 回执同一张表（服务端
	// `express.contracts.LEDGER_WORDS` / `AUTO_RETRY_REASONS`，契约测试比对）。录入中 = 交出去还在路上：排队中，以及停在每分钟
	// 自己会再试的原因上；失败只给要人处理的。核对不一致（mismatch）算失败，原因栏写「核对不一致」
	const LEDGER_WORDS = {queued: "Entering", written: "Succeeded", handled: "Succeeded", held: "Failed", failed: "Failed",
		mismatch: "Failed", detached: "Failed"};
	const AUTO_RETRY = ["express.account_set_missing", "express.masters_reading", "express.pos_refund_waiting", "express.no_writer",
		"express.masters_offline", "express.masters_update_needed", "express.masters_failed", "choice_needed:account_set:away"];
	// 结果不明单列成状态（用户 11-28；同服务端 `express.contracts.shown_unknown` / `UNKNOWN_REASONS`，契约测试比对）：写没写进去
	// 不知道的，加迟到写成（已写进 Express、需人工处理：说「失败」会让人重录、变两张，主会话 11-28）；原因栏各说各的
	const UNKNOWN_REASONS = ["cc_desktop.result_unknown", "mrerp.result_unknown"];
	p.shown_unknown = (state, reason) => state === "held" && UNKNOWN_REASONS.some(code => String(reason || "").startsWith(code));
	// 列表传 `row`：写着时点了撤回、还没了结的写「撤回中」（服务端读时补的 `ledger_waiting`，12-22，同 Cowork 录入列表）
	p.ledger_word = (state, reason, row) => (!state ? "" : row?.ledger_waiting === "withdrawing" ? __("Withdrawing") : state === "held" && AUTO_RETRY.includes(reason || "") ? __("Entering")
		: p.shown_unknown(state, reason) ? __("Result unknown") : __(LEDGER_WORDS[state] || state));
	const EXPRESS_REASONS = {
		"express.company_tax_missing": "express.reason.taxMissing", "express.account_set_missing": "express.reason.noBook",
		"express.no_writer": "express.reason.noWriter", "express.masters_reading": "express.reason.reading",
		"express.masters_offline": "express.reason.offline", "express.masters_update_needed": "CC Desktop needs an update",
		"express.masters_failed": "company.syncExpress.failed",
		"cc_desktop.result_unknown": "express.reason.resultUnknown",
		"express.account_period_mismatch": "express.reason.periodOutside",
		"express.stock_book_missing": "express.reason.noStockBook", "express.pos_net_negative": "express.reason.posNetNegative",
		"express.pos_refund_waiting": "express.reason.refundWaiting", "pos_refund_items_invalid": "express.reason.refundItems",
		"express.pos_refund_cross_year": "express.reason.refundCrossYear",
		"express.pos_refund_original_manual": "express.reason.refundOriginalManual",
		"express.warehouse_unmapped": "express.reason.warehouseUnmapped",
		"express.item_unmapped": "express.reason.itemUnmapped",
		"express.operator_owned": "express.reason.operatorOwned",
		"express.printed_total_missing": "express.reason.printedTotalMissing",
		"express.printed_total_mismatch": "express.reason.printedTotalMismatch",
		"express.printed_vat_missing": "express.reason.printedVatMissing",
		"express.cc_desktop_not_connected": "No computer connected", "express.cc_desktop_offline": "express.reason.offline", "express.voided_after_write": "express.reason.voidedAfterWrite",
		"cc_desktop.result_unknown:moved_during_write": "express.reason.writtenNeedsHandling",
		"mrerp.not_configured": "mrerp.reason.notConfigured", "mrerp.login_missing": "mrerp.reason.loginMissing",
		"mrerp.account_busy": "mrerp.reason.accountBusy",
		"mrerp.importing": "mrerp.reason.importing", "mrerp.voided_after_write": "mrerp.reason.voidedAfterWrite",
		"mrerp.confirmed_not_entered": "mrerp.reason.checkedNotEntered", "express.confirmed_not_entered": "mrerp.reason.checkedNotEntered",
		"push.result_unknown": "express.reason.resultUnknown",
		"cancelled": "Cancelled", "replaced": "Cancelled", "voided": "Cancelled", "express.withdrawn": "Cancelled",
		"disconnected": "express.state.detached", "express.disconnected": "express.state.detached",
		"mrerp.disconnected": "mrerp.state.detached",
	};
	const EXPRESS_KINDS = {
		party: {sales: "Customer", purchase: "Supplier"}, item: "Item", account: "express.kind.account",
		department: "Department", payment: "Payment Method", vat: "express.kind.vat", account_set: "Account Set",
		stock_group: "express.kind.stockGroup", receipt: "express.kind.receipt", vat_registered: "express.kind.vatRegistered",
		stock_book: "trade.kind",  // 出库用途对应的领用簿这份账套没有：选这份账套里领用类的哪一本
		refund: "express.kind.refundAccount", exempt_mode: "express.kind.exemptMode", service_vat: {sales: "guide.q.service_vat", purchase: "express.kind.serviceVat"},
		unit: "Unit",  // 随单新建的物料用哪个单位（12-22）
		pay_method: "choice.ask.payment",  // 不是付现金的：用账套里的哪种付款方式（12-24 D-56）
		location: "Warehouse",  // 多仓账套这一行进哪个仓（按行问，12-05）
		// 账本是 MR.ERP 的单（`express.api._mrerp_view`）：导入菜单 / 默认值，选项说明是服务端译好的单据类型 / 字段
		mrerp_menu: "mrerp.menu.title", mrerp_default: "mrerp.default.title",
	};
	const EXPRESS_CODES = {PERIOD_LOCKED: "express.reason.periodLocked", STOCK_INSUFFICIENT: "express.reason.stockInsufficient",
		OPERATOR_STOPPED: "Cancelled"};
	const EXPRESS_OPTIONS = {cash: "Cash", credit: "Credit", claim: "express.option.claim", expense: "express.option.expense",
		__new__: "New", yes: "express.option.yes", no: "express.option.no", split: "express.option.exemptSplit",
		whole: "express.option.exemptWhole", accrual: "express.option.accrual", cash_basis: "express.option.cashBasis"};
	/* 题目说清楚（提问重做 12-16 / 12-17 用户「ERP 统一成 Cowork 这样」）：标题 = 描述句、顶部只读单号与对方、题名、分节、底部「原件」
	 * 都按共用排法（`pearnly_core/public/desk/choice-dialog.js`，Cowork 同一份）；这里只给每题的选项与没有上下文时的叫法（ERP 的存货叫物料）。 */
	// 物料题选了「新建」时紧跟一个原生勾选框「允许负库存」（12-17 用户定：由人定；默认不勾。勾 = 写 Y，不勾 = 不写、跟账套）
	const NEW_CHOICE = "__new__";
	// 题上标了 ``no_negallow``（「新建」建的不是库存品：销售服务行，12-19 真机 B6）不出，同 CC 卡 `offersNegallow`
	const offers_new = item => item.kind === "item" && !item.no_negallow && (item.options || []).some(option => option.code === NEW_CHOICE);
	const negallow_field = index => ({fieldtype: "Check", fieldname: `neg_${index}`, label: __("express.item.negallow"), default: 0,
		depends_on: `eval:doc.pick_${index} === "${NEW_CHOICE}"`});
	// ``renew``：重新取一次要选的题（弹窗开久了、服务端留的选项过期时接着搜）
	const pick_name = at => `pick_${at}`;
	const pick_field = (needed, direction, renew) => (item, index) => {
		const [pick, ...rest] = needed_field(item, index, direction, renew);
		return [{...pick, ...p.choice_dialog.depends(needed, item, pick_name)}, ...rest];
	};
	/** 要答的题的字段与「选了物料接着出题」（共用排法 `choice_dialog.follow`，W8）：``fetch(picked)`` 按弹窗里已选、还没保存的物料取题。
	 * 用法：``fields`` 摆进弹窗，弹窗建好立刻 ``start(dialog)``，「保存」里先看 ``settled()``。 */
	const needed_form = (needed, direction, fetch) => {
		let live = null;
		const field = pick_field(needed, direction, () => fetch(live?.picked() || []));  // 令牌过期时按此刻的暂答重取
		return {fields: p.choice_dialog.fields(needed, field),
			start: dialog => { live = p.choice_dialog.follow(dialog, needed, {name: pick_name, field, fetch, fallback: __("Express")}); },
			settled: async () => Boolean(await live?.settled())};
	};
	const was_asked = (needed, values) => item => p.choice_dialog.asked(needed, item, at => values[`pick_${at}`]);
	const needed_field = (item, index, direction, renew) => {
		const kind = EXPRESS_KINDS[item.kind];
		const label = option => option.entry ? option.name : EXPRESS_OPTIONS[option.code] ? __(EXPRESS_OPTIONS[option.code])
			: item.kind === "account_set" ? option.name || option.code  // 账套的编码是内部键，只显示名称与位置（名称空时才露编码）
			: [option.code, option.name === option.code ? "" : option.name, option.branch, p.choice_dialog.why(option)].filter(Boolean).join(" · ");
		// 选项多（科目表、整张对方档表、物料）到服务端按页搜，少的用普通下拉
		return [{fieldname: `pick_${index}`, reqd: 1,
			// MR.ERP 的导入菜单 / 主档默认值：同类几项一起问时，标题用这一项自己的名字（ซื้อ (สินค้า)、บัญชีเจ้าหนี้…），
			// 同类总称挪进说明（用户 11-16 定，沿用现成词条；Express 各项不变）
			...(item.kind.startsWith("mrerp_") && item.label
				? {label: item.label, description: __(kind?.[direction] || kind || item.kind)}
				: p.choice_dialog.label(item, {erp: true})
					? {label: p.choice_dialog.label(item, {erp: true})}
					: {label: __(kind?.[direction] || kind || item.kind), description: item.label || ""}),
			default: item.current || "",
			...(p.choice_dialog.long(item, label, renew) || {fieldtype: "Select", options: [{value: "", label: ""},
				...item.options.map(option => ({value: option.code, label: label(option)}))]})}, ...p.choice_dialog.entry(item, pick_name(index)),
			...(offers_new(item) ? [negallow_field(index)] : [])];
	};
	const answers_of = (needed, values) => [...needed.map((item, index) =>
		({kind: item.kind, subject: item.subject, value: p.choice_dialog.entered(item, values, pick_name(index))})).filter((_answer, index) => was_asked(needed, values)(needed[index])),
		// 选了「新建」的物料：勾没勾都记一条（Y / N），N 只表示问过、不写进 Express
		...needed.flatMap((item, index) => offers_new(item) && values[`pick_${index}`] === NEW_CHOICE
			? [{kind: "negallow", subject: item.subject, value: values[`neg_${index}`] ? "Y" : "N"}] : [])];
	// 提交前（用户 10-23：「点提交后，缺字段应该马上弹窗要求选择」）：服务端按写账规则把表单此刻的内容准备一遍，有要人定的
	// 就当场弹窗问，选完记住再判一遍，直到没有要问的才回 true；关掉弹窗回 false（不提交，单据留在表单里）。没接 Express 直接 true。
	// `name`：提交的是已有的草稿（采购「修改」给原单）：接上之前开始的单不写进 Express，服务端不问
	// ``original``：这张单的原件地址（单据页上预览的那一份），有就在弹窗底部放「原件」（同 Cowork，用户 12-17）
	p.express_preflight = async (doctype, payload, name, original) => {
		if (!frappe.boot.pearnly_express) return true;
		const api = "pearnly_erp_portal.express.api.preflight";
		const direction = doctype === "Purchase Document" ? "purchase" : "sales";
		// 表单本身的错（缺仓库等，服务端已弹出原因）：不提交，同提交时一样被拒；网络 / 服务出错不拦，提交后照常准备、要选的再弹出
		const shown = error => Boolean(error?._server_messages || error?.responseJSON?._server_messages);
		const args = {doctype, payload: JSON.stringify(payload), name: name || undefined, paged: 1};
		const fetch = async picked => (await p.call(api, picked.length ? {...args, picked: JSON.stringify(picked)} : args, "POST"))?.needed;
		let info;
		try {
			info = await p.call(api, args, "POST");
		} catch (error) { globalThis.pearnlyCaught?.(error, "transactions");
			if (shown(error)) return false;
			info = null;
		}
		while (info?.needed?.length) {
			const needed = info.needed;
			const answers = await new Promise(resolve => {
				let picked = false;
				const form = needed_form(needed, direction, fetch);
				// 标题 = 描述句（用户 12-17）；没有描述句的照旧「Express」
				const dialog = p.dialog(p.choice_dialog.title(needed, __("Express")), form.fields,
					__("Save"), async (values, d) => {
					if (await form.settled()) return;  // 刚选的物料又带出（或收起）了题：弹窗留着接着答
					picked = true;
					d.hide();
					resolve(answers_of(needed, values));
				});
				form.start(dialog);
				p.choice_dialog.original(dialog, needed, original);
				dialog.onhide = () => { if (!picked) resolve(null); };
			});
			if (!answers) return false;
			info = await p.call(api, {...args, answers: JSON.stringify(answers)}, "POST")
				.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "transactions"); return (() => null)(caughtError); });
		}
		return true;
	};
	// 电脑写时才发现要人选的（疑似重复对方档、存货科目组）：服务端推给录入人，在线就直接弹出那张单的 Express 弹窗
	const listen_needed = () => {
		if (p.express_needed_listening || !frappe.realtime?.socket) return;
		p.express_needed_listening = true;
		frappe.realtime.on("pearnly_erp_express_needed", data => {
			if (data?.doctype && data?.name) void p.express(data.doctype, data.name);
		});
	};
	listen_needed();
	$(document).on("app_ready", listen_needed);  // 实时连接在桌面起好后才有
	/** 「排队中」的单此刻在等 Express 关闭（有人开着这本账套；服务端读的时候算的只读字段 `ledger_waiting`，
	 * `express/waiting.py`）→ 现成那句；不在等的回空串。采购 / 销售 / 出入库 / 收银小票列表 Express 一栏的悬浮说明同用（11-12）。 */
	// 排队中的单钉在一台此刻不在线的电脑上（服务端原因栏「express.waiting_computer:<电脑名>」，`express.contracts.waiting_computer`）：
	// 「等待电脑 · 名称」，状态词照旧是「录入中」（11-25 两台电脑实测）
	// 名称里有冒号等照样只认第一个冒号前的前缀；取不到名称（只存了码）只写「等待电脑」。纯文本：列表悬浮与弹窗只读栏各自转义
	const WAITING_COMPUTER = "express.waiting_computer";
	p.waiting_computer = reason => {
		const text = reason || "";
		if (text === WAITING_COMPUTER) return __("Waiting for computer");
		return text.startsWith(WAITING_COMPUTER + ":")
			? [__("Waiting for computer"), text.slice(WAITING_COMPUTER.length + 1)].filter(Boolean).join(" · ") : "";
	};
	// 停在要人处理的等待上（电脑没开 / 要更新 / 读失败 / 没有能写的电脑；服务端 `express.contracts.NEEDS_PERSON_WAIT`，契约测试比对）：
	// 状态词仍是「录入中」，悬浮说要做什么（12-03 B 下半截）
	const NEEDS_PERSON_WAIT = ["express.no_writer", "express.masters_offline", "express.masters_update_needed", "express.masters_failed"];
	// 排队中而此刻没人能写（电脑都关着 / 没连 CC / 够不到账套；服务端 `express.contracts.QUEUED_PERSON_WAITS`，契约测试比对）同样说原因
	const QUEUED_PERSON_WAITS = ["express.cc_desktop_offline", "express.cc_desktop_not_connected", "express.no_writer"];
	p.express_waiting = row => {
		const reason = row?.ledger_reason || "";
		if (row?.ledger_state === "held" && NEEDS_PERSON_WAIT.includes(reason)) return __(EXPRESS_REASONS[reason]);
		if (row?.ledger_state !== "queued") return "";
		if (row?.ledger_waiting === "express_open") return __("express.error.ACCOUNT_BUSY_LOCKED");
		return QUEUED_PERSON_WAITS.includes(reason) ? __(EXPRESS_REASONS[reason]) : p.waiting_computer(reason);
	};
	// 采购 / 销售单作废、修订前（用户 12-24）：已写进账本或结果不明的，先确认账本里那张已经作废。回确认码（交给作废 / 修订接口，服务端在锁里
	// 再核）；不用确认回空串；取消、或正在写要等一会儿的回 null（不往下做）。``confirmed``：刚确认过的，样子没变就不再问（服务端核）。确认后服务端去 Express 核一次，那张还在的报出来、不往下做
	p.ledger_confirm = async (doctype, name, {confirmed} = {}) => {
		const api = "pearnly_erp_portal.express.api.";
		const held = await p.call(api + "ledger_hold", {doctype, name, confirmed: confirmed || undefined}, "POST");
		if (!held?.kind) return confirmed || "";
		if (held.kind === "writing") {
			frappe.msgprint(p.escape(held.message));
			return null;
		}
		const said = await new Promise(resolve => {
			let yes = false;
			const dialog = frappe.warn(held.ledger, p.escape(held.message), () => {yes = true;},
				__(held.kind === "written" ? "express.written.voided" : "express.written.checked"));
			dialog.onhide = () => resolve(yes);
		});
		if (!said) return null;
		frappe.dom.freeze();
		try {
			return (await p.call(api + "ledger_voided", {doctype, name}, "POST"))?.confirm || "";
		} catch (error) { globalThis.pearnlyCaught?.(error, "transactions");
			return null;  // 还在账本里（或没核成）：原因已弹出
		} finally { frappe.dom.unfreeze(); }
	};
	// 「已在 Express / MR.ERP 核对」那两格：结果 + 单号（单据弹窗、收款页同一份）。``voiding``：核的是库存单的作废做成了没有，没有单号要填
	p.unknown_fields = (mrerp, voiding = false) => [
		{fieldtype: "Select", fieldname: "outcome", label: __(mrerp ? "mrerp.unknown.outcome" : "express.unknown.outcome"), reqd: 1,
			options: [{value: "entered", label: voiding ? __("Voided") : __("mrerp.unknown.entered")},
				{value: "not_entered", label: voiding ? __("express.unknown.not_voided") : __("mrerp.unknown.not_entered")}]},
		...(voiding ? [] : [{fieldtype: "Data", fieldname: "check_docnum", label: __(mrerp ? "MR.ERP No." : "Express No."),
			depends_on: "eval:doc.outcome==='entered'"}]),
	];
	p.express = async (doctype, name, reload, original) => {
		const api = "pearnly_erp_portal.express.api.";
		const read = (picked = []) => p.call(api + "document_express",
			{doctype, name, paged: 1, ...(picked.length ? {picked: JSON.stringify(picked)} : {})}, "POST");
		const info = await read();
		const direction = doctype === "Purchase Document" ? "purchase" : "sales";
		const mrerp_ledger = info.ledger === "mrerp";  // 同一个弹窗按账本来源取标题与单号栏（服务端 `ledger_of`）
		// CC 桌面版回报的「[错误码] 原文」：认得的码给译文（会计期间已关账等）；认不出的不露原文（服务端 `reason_label`，12-03 NLT）
		const code = (info.reason || "").match(/^\[([A-Z0-9_]+)\]/)?.[1];
		// 其余电脑回报的码照 Cowork 同一套文案（`express.error.<码>`）
		// 科目不能记账：服务端按原文说清是哪个科目（`reason_label`，`express_rules.push.account_refusal`）
		const coded = code && code !== "ACCOUNT_NOT_POSTABLE" && __(`express.error.${code}`) !== `express.error.${code}` ? `express.error.${code}` : "";
		// MR.ERP 账本的单（同 `express.pending.reason_label`）：结果不明一句；共用层的「码」「码:细节」「码; 原文」用 `mrerp.error.<码>`
		// 没发出去、等着自动再试的（`mrerp.contracts.RETRY`）：说上一次为什么没成
		const bare = (info.reason || "").replace(/^mrerp\.retry:\d+:/, "").match(/^(ERR_[A-Z0-9_]+|[a-z][a-z0-9_]*)(?=$|[:;])/)?.[1];
		// 写入前通用检查的码（low_confidence:vendor_missing、bad_or_missing_date…，同 `express.pending.reason_label`）用 `express.fail.<码>`
		const mrerp = (info.reason || "").startsWith("mrerp.result_unknown") ? "mrerp.reason.resultUnknown"
			// 票上缺了哪几项（low_confidence:supplier_missing,…）：服务端拼好的那句（`reason_label`）
			: bare === "low_confidence" && info.reason_label ? ""
			: bare && __(`express.fail.${bare}`) !== `express.fail.${bare}` ? `express.fail.${bare}`
			: bare && __(`mrerp.error.${bare}`) !== `mrerp.error.${bare}` ? `mrerp.error.${bare}` : "";
		const shortages = code === "STOCK_INSUFFICIENT"
			// 库存不足按仓列出（CC `stock_guard.message`：「物料@仓 need 要 have 有」；没有分仓结存的账套仓记 all）
			? [...info.reason.matchAll(/(\S+)@(\S+) need (\S+) have (\S+)/g)].map(([, item, loc, need, have]) =>
				__("express.reason.stockShort", [item, loc === "all" ? __("All") : loc, need, have])) : [];
		// 已断开的单：状态本身就说明了（「未写入 Express（已断开）」），不再重复原因
		// 排队中、此刻在等 Express 关闭（`waiting`，这张单或它的 Express 作废那一件）：「原因」一栏显示现成那句
		// （手机上没有悬浮，点开单据的 Express 弹窗看这一栏）
		const waiting = info.waiting === "express_open"
			? p.express_waiting({ledger_state: "queued", ledger_waiting: info.waiting}) : "";
		// 「没有账套」：服务端按单据日期说出已连接各本的期间（`reason_text`，用户 11-14）
		const computer = info.state === "queued" ? p.waiting_computer(info.reason) : "";
		// 结果不明、不用人核对的（原来那台电脑能核：给【重试】，或正等着它核）只写状态，不叫人先去 Express 看（用户 12-24）；
		// 问人的（`can_check`）照旧说先去核对
		const checks_itself = info.reason === "cc_desktop.result_unknown" && !info.can_check;
		const reason = checks_itself ? "" : waiting ? waiting : computer ? computer : info.reason_text ? info.reason_text
			: info.reason && !info.reason.startsWith("choice_needed") && info.state !== "detached"
			? [__(EXPRESS_REASONS[info.reason] || EXPRESS_CODES[code] || coded || mrerp
				|| info.reason_label || ""), ...shortages].filter(Boolean).join("\n")
			// 已断开：原因写「未写入 Express（已断开）」，账本是 MR.ERP 的说 MR.ERP；核对不一致：原因写「核对不一致」（状态词都是「失败」）
			: info.state === "detached" ? __(info.reason === "mrerp.disconnected" ? "mrerp.state.detached" : "express.state.detached") : info.state === "mismatch" ? __("express.reason.mismatch") : "";
		const form = info.needed?.length ? needed_form(info.needed, direction, async picked => (await read(picked))?.needed) : null;
		// 点晚了一步（`late`，D-186）：别人先答掉、再写、写成了，这一下没用上。写它此刻的状态，不说「已保存」「录入中」
		const applied = (view, words, sound) => view?.late
			? frappe.show_alert({message: p.ledger_word(view.state, view.reason), indicator: "blue"}) : p.success(words, sound);
		const fields = [
			{fieldtype: "Data", fieldname: "state", label: __("Status"), read_only: 1,
				default: info.withdrawing ? __("Withdrawing") : p.ledger_word(info.state, info.reason)},
			...(info.docnum ? [{fieldtype: "Data", fieldname: "docnum", label: mrerp_ledger ? __("MR.ERP No.") : __("Express No."),
				read_only: 1, default: info.docnum}] : []),
			// 已写进 Express 又在 ERP 作废的单：Express 作废原单的进度
			...(info.void ? [{fieldtype: "Data", fieldname: "void", label: __("express.void"), read_only: 1,
				default: __({queued: "Entering", voided: "Voided", held: "Failed"}[info.void] || info.void)}] : []),
			...(reason ? [{fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), read_only: 1, default: reason}] : []),
			// 按账套设置整张计税（账套没开逐行 VAT、公司选了整张计税）：税额与收银小票逐行拆出的不同，标明
			...(info.vat_whole ? [{fieldtype: "Check", fieldname: "vat_whole", label: __("Whole document taxed"),
				read_only: 1, default: 1}] : []),
			// 题另起一节：共用排法的顶部单号 / 对方带分栏，不另起会把上面的状态几格挤进左半栏（代码审查 12-17）
			...(form ? [{fieldtype: "Section Break"}, ...form.fields] : []),
			// 结果不明、要人核对的（MR.ERP；Express 而原来那台电脑核不了）：人去账本里看过后记下（同 Cowork 复核页「核对」那张：结果 + 单号）
			...(info.can_check ? p.unknown_fields(mrerp_ledger, Boolean(info.void)) : []),
			// 停在「税务发票没有税额」：票上确实没有税的，人确认后按没有税写（D-51）
			...(info.can_skip_vat ? [{fieldtype: "Button", fieldname: "without_vat", label: __("express.action.withoutVat"), click: async () => {
				applied(await p.call(api + "write_without_vat", {doctype, name}, "POST"), __("Entering"), "submit");
				cur_dialog?.hide();
				await reload?.();
			}}] : []),
			// 收银日汇总 / 退货单停住时的出口：人在 Express 里手工处理好了，标一下就不再写（主会话 10-26）
			...(info.can_mark_handled ? [{fieldtype: "Button", fieldname: "mark_handled", label: __("express.action.markHandled"),
				click: () => frappe.prompt([{fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1}], async values => {
					applied(await p.call(api + "mark_handled", {doctype, name, reason: values.reason}, "POST"), __("express.state.handled"), "click");
					cur_dialog?.hide();
					await reload?.();
				}, __("express.action.markHandled"))}] : []),
		];
		const action = info.can_answer ? __("Save") : info.can_check ? __(mrerp_ledger ? "mrerp.unknown.check" : "express.unknown.check")
			: info.can_retry ? __("Retry") : __("Close");
		// 标题 = 描述句，同提交前那个弹窗（用户 12-17）；没有要答的题照旧「Express」
		const shown = p.dialog(mrerp_ledger ? "MR.ERP" : info.can_answer ? p.choice_dialog.title(info.needed, __("Express")) : __("Express"),
			fields, action,
			async (values, dialog) => {
			if (info.can_answer && await form.settled()) return;  // 刚选的物料又带出（或收起）了题：弹窗留着接着答
			let after = null;
			if (info.can_answer) {
				after = await p.call(api + "answer", {doctype, name, answers: JSON.stringify(answers_of(info.needed, values))}, "POST");
				applied(after, __("Saved"), "click");
			} else if (info.can_check) {
				const entered = values.outcome === "entered";
				const view = await p.call(api + "resolve_unknown", {doctype, name, entered: entered ? 1 : 0,
					docnum: entered ? values.check_docnum || "" : ""}, "POST");
				applied(view, __("Saved"), "click");
			} else if (info.can_retry) {
				after = await p.call(api + "retry", {doctype, name}, "POST");
				if (!after?.can_check) applied(after, __("Entering"), "submit");
			}
			dialog.hide();
			if (info.can_answer || info.can_check || info.can_retry) await reload?.();
			// 点【重试】的这会儿那台电脑关了、移除了：没有交回去，同一个弹窗改成问人
			if (info.can_retry && after?.can_check) await p.express(doctype, name, reload, original);
			// 答完才判得出的后续题（选完对方档才知道要不要问服务品进项税口径等）：同一次接着弹，不等再点一次（同 Cowork 整批提交，
			// 12-17 真机 A1）；回来的还是刚答过的那几题（没收下）不再弹
			const answered = new Set((info.needed || []).filter(was_asked(info.needed || [], values)).map(item => `${item.kind}|${item.subject}`));
			if (after?.can_answer && after.needed?.some(item => !answered.has(`${item.kind}|${item.subject}`))) {
				await p.express(doctype, name, reload, original);
			}
		});
		// 还在等电脑的直写可以撤回（误操作要能撤回，不另确认，同 Cowork 录入页）：撤了停在「已取消」、可重试；正在写的先是「撤回中」
		if (info.can_withdraw) {
			shown.set_secondary_action_label(__("Withdraw"));
			shown.set_secondary_action(() => void p.trade.act(shown, async () => {
				const view = await p.call(api + "withdraw", {doctype, name}, "POST");
				shown.hide();
				frappe.show_alert(view?.withdrawing ? {message: __("Withdrawing"), indicator: "blue"}
					: view?.reason === "express.withdrawn" ? {message: __("Cancelled"), indicator: "green"}
					: {message: p.ledger_word(view?.state, view?.reason), indicator: "blue"});
				await reload?.();
			}));
		}
		if (info.can_answer) form.start(shown);
		if (info.can_answer) p.choice_dialog.original(shown, info.needed, original);  // 要答题时底部带「原件」（同提交前那个弹窗）
	};
	p.trade = {
		// 一段日期 = 两格原生日期框「开始日期 / 结束日期」，只此一套（收发存报表、收款，用户 12-23）；只要一天就两格填同一天。
		// 收发存报表的导出弹窗与明细照同样的控件与标签直接写在字段表里（分栏检查按字面读字段）。
		// `names`：两格的字段名；`extra(字段名)`：各格另加的属性（默认值、必填、change）
		day_pair(names = ["date_from", "date_to"], extra = () => ({})) {
			return names.map((fieldname, index) => ({ fieldtype: "Date", fieldname,
				label: __(index ? "trade.to" : "trade.from"), ...extra(fieldname) }));
		},
		// 页头上的那两格：回 `{date_from, date_to}`。页头控件不挂单据，框架拿「空」比「空」以为没变，清空日期不通知页面
		// （列表还按原来的日期列着），这里补上那一次
		head_days(page, extra) {
			const out = {};
			for (const df of p.trade.day_pair(undefined, extra)) {
				const control = out[df.fieldname] = page.add_field(df);
				control.$input.on("change", () => {
					if (control.$input.val() || !control.value) return;
					control.value = null;
					control.datepicker?.clear();  // 不经键盘清空（长按剪切）时日历还记着旧日期，会写回框里
					df.change?.();
				});
			}
			return out;
		},
		// 单据打印：框架原生打印视图（预览、打印、存 PDF 都在那一页），版面是 `printing` 的标准 Print Format（岳父样板 1:1）
		// `extra`：打印取数要的选项（盘点的版式与筛选，打印取数从地址参数读，`printing.context._count`）；`pdf` 直接下 PDF
		print(doctype, name, format, extra = {}, { pdf = false } = {}) {
			const query = new URLSearchParams({ doctype, name, format, no_letterhead: 1,
				...Object.fromEntries(Object.entries(extra).filter(([, value]) => value)) });
			const path = pdf ? "/api/method/frappe.utils.print_format.download_pdf?" : "/printview?";
			window.open(path + query.toString(), "_blank", "noopener,noreferrer");
		},
		// 采购 / 销售网页识别在后台跑（2026-10-02：同步请求读多页 PDF 会撞 120 秒超时）。推送优先、轮询兜底（同 Cowork 录入
		// `intake-upload.js`，几百人同时识别时不能一两秒问一次）：服务端每读完一页、读完都推「pearnly_erp_recognise」给发起人，
		// 收到页数直接更新等候层，收到结论立刻读结果；实时连接在线时 20 秒兜底问一次，不在线 5 秒。读完返回结果；失败按服务端
		// 给的原因用原生提示弹出（与原先同步调用时一样）。服务端说任务已经不在会回失败；30 秒仍问不到任何状态（号丢了）也停。
		async recognise(api, method, args, progress) {
			const key = args.progress_key, started = Date.now();
			let wake = null, pushed = false;
			const heard = data => {
				if (data?.token !== key) return;
				if (data.state) {pushed = true; wake?.();}
				else if (Number.isFinite(data.done)) progress?.({done: data.done, total: data.total, checked: data.checked, to_check: data.to_check});
			};
			frappe.realtime?.on?.("pearnly_erp_recognise", heard);
			try {
				await p.call(api + method, args, "POST");
				for (;;) {
					if (!pushed) await new Promise(resolve => {
						wake = resolve;
						setTimeout(resolve, frappe.realtime?.socket?.connected ? 20000 : 5000);
					});
					wake = null; pushed = false;
					let now;
					try {
						now = (await frappe.call({method: api + "api_recognise_progress", args: {progress_key: key},
							type: "GET", silent: true})).message || {};
					} catch (error) { globalThis.pearnlyCaught?.(error, "transactions");
						continue; // 一时问不到就下次再问
					}
					if (now.total) progress?.(now);
					if (now.state === "done") return now.result;
					if (now.state === "failed" || (!now.state && Date.now() - started > 30000)) {
						frappe.msgprint({message: now.message || __("Recognition failed. Please try again."), indicator: "red"});
						throw {_server_messages: true};
					}
				}
			} finally {
				frappe.realtime?.off?.("pearnly_erp_recognise", heard);
			}
		},
		// 网页上传识别一页多票（12-03 用户批「每张都录」）：第 2 张起服务端各建了一条待提交记录（`integrations.intake.keep_web`，
		// 同 LINE 卡片）。列出来，在新标签页用同一个编辑页（`<root>/line/<记录>`）打开提交，不离开正在填的第一张。
		more_records(root, records) {
			if (!records?.length) return;
			const items = records.map((row, index) => {
				const label = [row.doc_no, row.party].filter(Boolean).join(" · ") || String(index + 2);
				return `<li><a href="${p.subroute(root, "line", row.name)}" target="_blank" rel="noopener">${frappe.utils.escape_html(label)}</a></li>`;
			}).join("");
			// 列表里只有单号 / 对方（票面读出的，已转义）；那句文案用户 12-03 确认
			const message = `${__("This file holds {0} documents; {1} more drafts created.", [records.length + 1, records.length])}<ul>${items}</ul>`;
			frappe.msgprint({message});
		},
		// 收银小票的只读查看器：销售记录里点到"来源=POS"的行，或收银页点小票，都开这一个。
		// `actions` 由调用方给（收银页给「退货退款 / 作废」，销售记录只读打开时不给）。
		async receipt_view(name, t, actions = {}) {
			const api = "pearnly_erp_portal.cashier.api.";
			const doc = await p.call(api + "api_get_sale", { name });
			const fields = [
				{ fieldtype: "Data", fieldname: "currency", default: "THB", hidden: 1 },
				{ fieldtype: "Data", fieldname: "status", label: t("trade.status"), read_only: 1,
					default: t(`trade.state.${doc.status}`) },
				// 明细表整表只读：只给内层 `cannot_add_rows/cannot_delete_rows` 的话，弹窗里的
				// 原生表格照样会画出"添加行 / 删除 / 上传 / 批量添加"那一排（实测），点开一张
				// 已卖出的小票不该能改行，所以再加一层字段级 `read_only`。
				{ ...p.trade.lines(t, { readonly: true, data: doc.lines }), read_only: 1 },
				{ fieldtype: "Currency", options: "currency", formatter: value => p.money(value),
					fieldname: "total", label: t("trade.total"), read_only: 1, default: doc.grand_total },
				// 标价含税：增值税登记户的小票逐行拆出的税额（合计已含，`cashier.vat`）
				...(Number(doc.vat_amount) ? [{ fieldtype: "Currency", options: "currency", formatter: value => p.money(value),
					fieldname: "vat", label: __("VAT"), read_only: 1, default: doc.vat_amount }] : []),
			];
			let dialog;
			if (doc.sale_type === "sale" && actions.refund) {
				fields.push({ fieldtype: "Button", fieldname: "refund", label: t("trade.refund"),
					click: () => actions.refund(doc, dialog) });
			}
			if (actions.void) {
				fields.push({ fieldtype: "Button", fieldname: "void", label: t("trade.void"),
					click: () => frappe.confirm(t("trade.voidConfirm"),
						() => p.trade.act(dialog, () => actions.void(doc, dialog))) });
			}
			// 打印小票（热敏 80 mm；退货打退货小票，作废带「已作废」）：打印第二批
			fields.push({ fieldtype: "Button", fieldname: "print", label: __("Print"),
				click: () => p.trade.print("ERP Sale", name, "Pearnly POS Receipt") });
			// 这张小票已合进现销日汇总（接了 Express，B3a）：看那张日汇总写进 Express 的情况（同采购 / 销售的弹窗）
			if (doc.express_summary) {
				fields.push({ fieldtype: "Button", fieldname: "express", label: __("Express"),
					click: () => p.express("ERP POS Day Summary", doc.express_summary) });
			}
			dialog = p.dialog(doc.receipt_no, fields, t("trade.close"), async (_values, d) => d.hide());
			dialog.$wrapper.find(".modal-dialog").addClass("modal-xl");
			await p.trade.show_lines(dialog);
			return doc;
		},
		load(api, method, totalMethod, query = () => ({})) {
			// 列头点一下排序：`sort_by/sort_order` 一路交给服务端（列表是服务端分页的），
			// 具体认哪些字段由各接口自己的白名单决定（见 `pearnly_erp_portal.listing`）。
			return async ({ start, page_length, sort_by, sort_order }) => {
				const [items, total] = await Promise.all([
					p.call(api + method, { ...query(), start, limit: page_length, sort_by, sort_order }),
					p.call(api + totalMethod, query()),
				]); return { items, total };
			};
		},
		async texts() { return p.texts("trade."); },
		// `locked_price`：只锁单价那一格，其余照常能编 —— 出库就是这样（成本由服务端按
		// 当前结存算，界面上看得到、改不了）；整表 `readonly` 是另一回事（只读查看）。
		// `line_warehouses`：明细显示仓库列（按行选仓，11-19；调拨的行不放仓、只有一个仓的公司不显示）
		lines(t, { cost = false, stock = false, readonly = false, locked_price = false,
			line_warehouses = true, data = [], onChange = () => {} } = {}) {
			const price = cost ? "unit_cost" : "unit_price";
			// 只读查看（已提交的入 / 出 / 调拨 / 调整单、收银小票）：不用原生 Grid（手机上只显示两三列、点行才看全），
			// 改用共用 `p.table` 只读表（11-30 手机表格第二步：手机与电脑同列同序、表格自己横滑、文本列换行）。
			// 列就是原来那行里的全部内容（原来点行展开才看到的单位、折扣、税率也直接成列）；表格在弹窗显示后由 `p.trade.show_lines` 画。
			if (readonly) return { fieldtype: "HTML", fieldname: "lines", pearnly_lines: { t, cost, stock, line_warehouses, data } };
			return {
				fieldtype: "Table", fieldname: "lines", label: t("trade.lines"),
				reqd: 1, in_place_edit: true, cannot_add_rows: readonly, cannot_delete_rows: readonly,
				data: data.map(row => ({ currency: "THB", ...row, warehouse: row.warehouse_name || row.warehouse,
					product: readonly ? row.description || row.product_name || row.product : row.product })),
				fields: [
					{ fieldtype: readonly ? "Data" : "Link", fieldname: "product", options: "ERP Product",
						label: t("trade.product"), reqd: stock, in_list_view: 1, columns: 3,
						get_query: () => ({ filters: { is_active: 1 } }),
						// 品名后接「分类 · 特性/颜色」（服务端按物料现值给 `spec`，岳父 11-01）
						formatter: (value, _df, _options, row) => p.escape([row.description || row.product_name || value,
							row.spec, stock && row.internal_code].filter(Boolean).join(" · ")),
						async onchange() {
							const row = this.doc, selected = row.product;
							if (!selected || readonly) return;
							const item = await p.call("pearnly_erp_portal.products.service.api_get_product", { name: selected });
							if (row.product !== selected) return;
							// 选商品不动这一行的仓
							Object.assign(row, { description: item.product_name, unit: item.unit || item.base_unit,
								[price]: cost ? item.default_cost : item.unit_price });
							this.grid_row.refresh();
						} },
					// 仓库：官方原生 Link（不是自由填写），只列当前公司的仓库。
					{ fieldtype: "Link", options: "ERP Warehouse", get_query: p.warehouse_query(), only_select: true,
						fieldname: "warehouse", label: t("trade.warehouse"), in_list_view: line_warehouses ? 1 : 0, columns: 2 },
					{ fieldtype: "Float", fieldname: "qty", label: t("trade.qty"), reqd: 1, default: 1, in_list_view: 1, columns: 1, formatter: value => p.number(value) },
					{ fieldtype: "Currency", fieldname: price, options: "currency", formatter: value => p.money(value), label: t(cost ? "trade.cost" : "trade.price"), in_list_view: 1, columns: 2 },
					{ fieldtype: "Data", fieldname: "currency", default: "THB", hidden: 1 },
					{ fieldtype: "Data", fieldname: "description", label: t("trade.description"), reqd: !stock },
					{ fieldtype: "Data", fieldname: "unit", label: t("trade.unit") },
					...(!stock ? [
						{ fieldtype: "Currency", fieldname: "discount", options: "currency", label: t("trade.discount"), default: 0 },
						{ fieldtype: "Percent", fieldname: "vat_rate", label: t("trade.vat"), default: 7 },
					] : []),
				 ].map(field => ({ ...field,
					read_only: readonly || (locked_price && field.fieldname === price) ? 1 : 0,
					onchange: async function () {
						await field.onchange?.call(this);
						onChange();
					},
				})),
			};
		},
		// 画只读明细（`lines(t, {readonly: true})` 给的 HTML 格）：form = 弹窗 / 表单（有 `fields_dict`）。标题同原生表格字段的字段名标签。
		async show_lines(form) {
			const field = form?.fields_dict?.lines;
			const spec = field?.df?.pearnly_lines;
			if (!spec) return null;
			const { t, cost, stock, line_warehouses, data } = spec;
			const price = cost ? "unit_cost" : "unit_price";
			// 弹窗刚 `show()` 还没挂进页面时由 `p.table` 自己等宿主挂上
			const host = field.$wrapper.empty();
			$('<div class="clearfix"><label class="control-label"></label></div>').appendTo(host).find("label").text(t("trade.lines"));
			const columns = [
				// 电脑上按比例分栏（原生 `ratio` 版式，同原来明细表的栏宽：物料 3、仓库 2、数量 1、单价 2）；手机上各列按内容量（`p.table` 手机版式）
				{ name: t("trade.product"), width: 3, format: p.escape },
				...(line_warehouses ? [{ name: t("trade.warehouse"), width: 2, format: p.escape }] : []),
				{ name: t("trade.qty"), width: 1, align: "right", format: p.escape },
				{ name: t("trade.unit"), width: 1, format: p.escape },
				{ name: t(cost ? "trade.cost" : "trade.price"), width: 2, align: "right", format: p.escape },
				...(!stock ? [{ name: t("trade.discount"), width: 1, align: "right", format: p.escape },
					{ name: t("trade.vat"), width: 1, align: "right", format: p.escape }] : []),
			];
			const rows = (data || []).map(row => [
				// 品名后接「分类 · 特性/颜色」（服务端按物料现值给 `spec`，岳父 11-01），入出库再接内部编码（同原来的格式）
				[row.description || row.product_name || row.product, row.spec, stock && row.internal_code].filter(Boolean).join(" · "),
				...(line_warehouses ? [row.warehouse_name || row.warehouse || ""] : []),
				p.number(row.qty),
				row.unit || "",
				row[price] == null ? "" : p.money(row[price]),  // 没有单价 / 成本留空（同原来明细表），不显示成 ฿0
				...(!stock ? [p.money(row.discount || 0), row.vat_rate == null ? "" : `${p.number(row.vat_rate)}%`] : []),
			]);
			return p.table($("<div>").appendTo(host), columns, rows, { layout: "ratio" });
		},
		clean(lines) {
			// 空白行不发：明细表是可编辑的空表，框架会给它带一行空的（数量默认 1、没有商品、
			// 也没有文字说明）—— 那一行不是业务明细。以前它跟着请求发出去，入库/出库那边
			// 收到没有商品的明细直接抛 KeyError，用户看到的是服务器错误。采购/销售的自由行
			// （只有说明、没有商品）要留下，所以判空是"商品和说明都没有"。
			const kept = (lines || []).filter(row => row
				&& (String(row.product || "").trim() || String(row.description || "").trim()));
			return kept.map(row => Object.fromEntries([
				"product", "warehouse", "description", "qty", "unit", "unit_price",
				"unit_cost", "unit_cost_manual", "discount", "vat_rate", "original_line", "serials", "photo",
			].filter(key => row[key] !== undefined).map(key => [key, row[key]])));
		},
		// ── 明细：逐条摊开（入库/出库的录入**不用表格**）───────────────────────────
		// 用户 2026-09-23："出库和入库界面添加物料那个位置不要用表格，拆出来"。
		// 版式与采购/销售的自由行同一套：**一条一段**（官方可折叠 Section Break）+ 官方控件，
		// 段里的每一格与老表格那一列一一对应（物料、仓库、数量、单价、说明、单位），换个版式、不换口径；
		// 段里按录入顺序一排一排排满（用户 01-02，原来按类分三栏、长短不一留空洞）：物料 | 内部编码 | 说明，再是仓库、数量、单位、单价，
		// 最后是这一行的库存卡与删除；一行物料里不画线，每行末尾收一条线（「添加明细」不算哪一行的，用户 01-02）。四种单、弹窗与整页都是这一份。
		// 值仍按 `p.trade.clean()` 认的形状交回去；行里原来带的、界面上没有的键（编辑草稿时
		// 的 `original_line` 这类）原样带回去 —— 老表格是整行对象，换成小表单别把字段丢了。
		// 仓库按行（11-19，同 Express 原生 OU / JU / TK / PI 明细每行可选仓）：每行一格仓库，新行跟上一行，第一行用 `warehouse()`
		// （建议仓）；`single`：只有一个仓的公司不出这一格（服务端取唯一仓，`inventory/positions.py::prepare`）。
		// `to_warehouse`：调拨单（多仓闭环 P2）——单头一出一进（同 Express 原生 RL），行上不放仓，行的仓就是单头调出仓。
		// `adjust`：物料调整单（岳父 11-06）——数量可正可负；增加的行单价默认带这一行的仓现在的均价（人可以改，改过的记
		// `unit_cost_manual`，写 Express 只带这种），减少的行单价那一格只读（按出货时均价出）
		// `photo`：每行一格「库存卡」（提交后更新这一行物料的库存卡，岳父 01-01），值是上传方向（`stock_in`…），不给就不出；按台管理的
		// 商品是车型、机型，不出这一格
		lines_editor(t, { cost = false, locked_price = false, adjust = false, data = [], warehouse, to_warehouse,
			single = false, on_place, photo = "", on_photo_open } = {}) {
			const price = cost ? "unit_cost" : "unit_price";
			const host = $("<div class='pearnly-line-editor'></div>");
			const lines = [];
			const transfer = typeof to_warehouse === "function";
			const field_names = ["product", "internal_code", "warehouse", "qty", price, "description", "unit", "currency",
				"photo", "photo_url", "photo_view", "photo_fresh", "tracked"];
			const any = value => String(value ?? "").trim();
			// 表头 / 建议的那个仓（由调用方给）：调拨行的仓、按行选仓时第一行的默认。
			const head_warehouse = () => (typeof warehouse === "function" ? warehouse() || "" : "");
			function line_fields(line) {
				const no_place = transfer || single;
				// 仓库：官方原生 Link，只列当前公司启用的仓；调拨的行就是单头调出仓（不显示），只有一个仓的公司不显示
				const place_field = { fieldtype: "Link", options: "ERP Warehouse", only_select: true, get_query: p.warehouse_query(),
					reqd: no_place ? 0 : 1, hidden: no_place ? 1 : 0,
					fieldname: "warehouse", label: t("trade.warehouse"),
					onchange: () => { if (adjust && line.ready) void default_cost(line); on_place?.(); } };
				const qty_field = { fieldtype: "Float", fieldname: "qty", label: t("trade.qty"), reqd: 1, default: 1,
					precision: 3, formatter: value => p.number(value), onchange: () => (adjust ? lock_price(line) : null) };
				const unit_field = { ...p.trade.unit_field(true), fieldname: "unit", label: t("trade.unit"),
					onchange: () => (adjust && line.ready ? void default_cost(line) : null) };
				const price_field = { fieldtype: "Currency", fieldname: price, options: "currency",
					label: t(cost ? "trade.cost" : "trade.price"),
					// 出库不给人填价：只锁这一格，行照样能加能改（结存成本由服务端算）；物料调整的减少行同样
					read_only: locked_price ? 1 : 0,
					formatter: value => p.money(value),
					onchange: () => { if (adjust && line.ready && !line.pricing) line.manual = 1; } };
				return [
					{ fieldtype: "Link", options: "ERP Product", fieldname: "product", label: t("trade.product"),
						// 下方一行是选中物料的「分类 · 特性」（岳父 11-01 要一眼看见），不收进说明图标
						reqd: 1, description_inline: 1, get_query: () => ({filters: {is_active: 1}}),
						async onchange() {
							const selected = line.form.get_value("product");
							if (!line.ready) return;
							void p.trade.bind_units(line.form);
							if (!selected) return;
							const item = await p.call("pearnly_erp_portal.products.service.api_get_product",
								{name: selected});
							if (line.form.get_value("product") !== selected) return;
							// 售价取主数据里"设过的"那个价（没设过就别替商家宣布免费）；成本直接取主档成本。选商品不改这一行的仓
							await priced(line, () => line.form.set_values({ description: item.product_name,
								internal_code: item.internal_code || "", unit: item.unit || item.base_unit,
								...(adjust ? {} : { [price]: cost ? item.default_cost : (item.price_set ? item.unit_price : 0) }) }));
							await p.trade.bind_units(line.form);
							show_photo(line, Boolean(item.track_serial) && p.unit_tracking());
							if (adjust) await default_cost(line);
							// 物料格下面一行小字「分类 · 特性/颜色」（岳父 11-01：同名不同色 / 尺寸一眼分得开）
							line.form.set_df_property("product", "description",
								[item.category_name, item.attribute].filter(Boolean).join(" · "));
						} },
					{ fieldtype: "Column Break" },
					// 商品的内部编码（只读，收发货页显示内部编码，10-29）
					{ fieldtype: "Data", fieldname: "internal_code", label: __("product.field.internalCode"), read_only: 1 },
					{ fieldtype: "Column Break" },
					{ fieldtype: "Data", fieldname: "description", label: t("trade.description") },
					{ fieldtype: "Section Break", hide_border: 1 },
					// 行上选仓的多一格仓库：仓库 | 数量 | 单位，单价落到下一排；不选仓的：数量 | 单位 | 单价
					...(no_place
						? [place_field, qty_field, { fieldtype: "Column Break" }, unit_field, { fieldtype: "Column Break" }, price_field,
							{ fieldtype: "Section Break", hide_border: 1 }]
						: [place_field, { fieldtype: "Column Break" }, qty_field, { fieldtype: "Column Break" }, unit_field,
							{ fieldtype: "Section Break", hide_border: 1 }, price_field, { fieldtype: "Column Break" }]),
					{ fieldtype: "Data", fieldname: "currency", default: "THB", hidden: 1 },
					// 库存卡排在这一行所有要填的格子之后（用户 01-01：手机上插在中间，把要紧的几格隔开了）
					...(photo ? [{ fieldtype: "Attach Image", fieldname: "photo_view", label: __("stock.card.title"),
						hidden: line.tracked ? 1 : 0,
						onchange: () => { if (line.ready && line.photo && !line.form.get_value("photo_view")) set_photo(line, null); } },
						{ fieldtype: "Column Break" }] : []),
					// 空一栏：这一排与上面两排同一个栅格，「删除」落在第三栏（单价、库存卡两格里只出一格时才要补）
					...(Boolean(photo) === no_place ? [{ fieldtype: "Column Break" }] : []),
					{ fieldtype: "Button", fieldname: "remove", label: __("Delete"),
						click: () => drop(line) },
				];
			}
			function show_photo(line, tracked) {
				line.tracked = tracked;
				if (tracked && photo && line.photo) { set_photo(line, null); void line.form.set_value("photo_view", ""); }
				if (photo) line.form.set_df_property("photo_view", "hidden", tracked ? 1 : 0);
			}
			// 这一行的图；没有这一格的人（盘点员提交草稿）原样带回去
			const photo_of = line => (line.tracked ? null : line.photo);
			// 换一张 / 清掉（`next` 空）：这一页新传、还没挂单的那份当场删掉，不留没人要的文件；草稿上已挂着的由服务端存单时删
			function set_photo(line, next) {
				const before = line.photo;
				line.photo = next;
				if (before?.fresh && before.name !== next?.name) {
					void frappe.call({ method: "frappe.client.delete", args: { doctype: "File", name: before.name }, type: "POST" });
				}
			}
			// 物料调整：减少的行（数量 ≤ 0）单价那一格只读（按出货时均价出，官方 set_df_property）
			function lock_price(line) {
				const locked = !(Number(line.form.get_value("qty")) > 0) ? 1 : 0;
				if (line.form.fields_dict[price]?.df.read_only !== locked) line.form.set_df_property(price, "read_only", locked);
			}
			// 程序带出的价不算人填的（`line.pricing` 期间单价格的 onchange 不记人填）
			async function priced(line, set) {
				line.pricing = true;
				try { await set(); } finally { line.pricing = false; }
			}
			// 物料调整：人没改过单价的行，选物料 / 换仓 / 换单位时按这一行的仓现在的均价带出（看不到成本的人服务端回空）。
			// 这一行还没选仓（多仓公司、没有建议仓，先选了物料）：先不取，选了仓再带（仓那一格的 onchange）；不拿空仓去问服务端，
			// 那会弹「请选择仓库」
			async function default_cost(line) {
				const product = line.form.get_value("product");
				const warehouse = line.form.get_value("warehouse") || head_warehouse();
				if (!product || !warehouse || line.manual) return;
				const result = await p.call("pearnly_erp_portal.inventory.api.api_default_unit_cost", { product,
					warehouse, unit: line.form.get_value("unit") || "" });
				if (line.form.get_value("product") !== product || line.manual) return;
				await priced(line, () => line.form.set_value(price, result?.unit_cost ?? null));
			}
			// 段标题按当前顺序重排（删掉中间一条之后，后面的段号要接上）。
			function relabel() {
				lines.forEach((line, index) => {
					line.section.head.contents().filter((_, node) => node.nodeType === Node.TEXT_NODE)
						.first().replaceWith(document.createTextNode(`${t("trade.lines")} ${index + 1} `));
				});
			}
			function drop(line) {
				set_photo(line, null);
				line.wrapper.remove();
				lines.splice(lines.indexOf(line), 1);
				relabel();
				on_place?.();
			}
			// 扫码枪：码打完立刻补一个回车。网慢时 Link 下拉的结果还没回来，回车什么也没选中，
			// 离开这一格时框架又把「不是商品编号的这串码」清掉，这一行就丢了（录制问题 #18）；
			// 下拉若还是获得焦点时那份默认列表，回车又会选中它高亮的另一件（10-24 验收）。
			// 所以回车一律先按码查商品（编码 / 条码 / 二维码 / 单位条码，与扫码查商品同一个接口），查到就填上；
			// 查不到才照原生回车选下拉里此刻高亮的那项（按名称打字选物料的用法不变）。
			function scan_by_code(line) {
				const control = line.form.fields_dict.product;
				control.input.addEventListener("keydown", event => {
					if (event.key !== "Enter") return;
					const code = String(control.$input.val() || "").trim();
					if (!code) return;
					event.preventDefault(); event.stopImmediatePropagation();
					const list = control.awesomplete;
					void p.call("pearnly_erp_portal.products.service.api_find_product", {value: code}).then(async found => {
						if (found?.ambiguous) {
							// 撞号：让人选一件；关掉弹窗就什么都不填（不落回「选下拉高亮项」那条老路，验收 10-26）
							list?.close();
							const name = await p.pick_product(found.candidates);
							if (name && line.form.get_value("product") !== name) await line.form.set_value("product", name);
							return;
						}
						if (found?.name) {
							list?.close();
							return line.form.get_value("product") === found.name ? null : line.form.set_value("product", found.name);
						}
						const picked = list?.ul?.querySelector("[aria-selected='true']");
						if (picked) list.select(picked);
					});
				}, true);
			}
			function add(values = {}, collapse_previous = true) {
				if (collapse_previous) lines.forEach(line => line.section.collapse(true));
				const wrapper = $("<div class='border-bottom pb-3 mb-3'>").appendTo(host);
				const outer = p.layout(wrapper, [
					{ fieldtype: "Section Break", label: `${t("trade.lines")} ${lines.length + 1}`, collapsible: 1 },
					{ fieldtype: "HTML", fieldname: "fields" },
				]);
				const line = { wrapper, section: outer.sections[0], ready: false, manual: values.unit_cost_manual ? 1 : 0,
					tracked: Boolean(values.tracked), photo: values.photo ? { name: values.photo, file_url: values.photo_url, fresh: Boolean(values.photo_fresh) } : null,
					stash: Object.fromEntries(Object.entries(values).filter(([key]) => !field_names.includes(key))) };
				line.form = p.layout(outer.fields_dict.fields.$wrapper, line_fields(line));
				// 一行是一整块：段里不再一层层缩进（整页的分节、分栏各带左右内边距），「删除」靠这一行的右下角（手机叠成一列时照旧靠左）
				wrapper.find(".form-section").addClass("px-0");
				outer.fields_dict.fields.$wrapper.closest(".form-column").addClass("px-0");
				line.form.fields_dict.remove.$wrapper.addClass("text-sm-right").closest(".form-column").addClass("align-self-end");
				p.trade.require_blank(line.form, values);
				if (values.spec) line.form.set_df_property("product", "description", values.spec);
				scan_by_code(line);
				if (photo) {
					p.item_photo(line.form.fields_dict.photo_view, photo, file => {
						set_photo(line, { name: file.name, file_url: file.file_url, fresh: true });
						void line.form.set_value("photo_view", file.file_url);
					}, on_photo_open);
				}
				lines.push(line);
				relabel();
				// 先铺值再放开 onchange：初始化时别把"带出来的"值又算一遍。
				// 行的仓：调拨就是单头调出仓；其余行上带着的为准，没有跟上一行，再没有用建议仓。
				const previous = lines.length > 1 ? lines[lines.length - 2].form.get_value("warehouse") : "";
				void priced(line, () => line.form.set_values({ qty: 1, currency: "THB", ...values, ...(photo ? { photo_view: values.photo_url || "" } : {}),
					warehouse: transfer ? head_warehouse() : (values.warehouse || p.place.next(previous, head_warehouse())) })).then(() => {
					line.ready = true;
					void p.trade.bind_units(line.form);
					if (adjust) lock_price(line);
					// 只有**最后那一条**默认展开：铺一叠草稿行时不会一串全开着（前面几条在
					// `add` 开头就收起来了；这里判"还是不是最后一条"，避免异步回来时又展开）。
					if (lines[lines.length - 1] === line) line.section.collapse(false);
				});
				return line;
			}
			return {
				host, add, lines,
				// 交给 `p.place.track`：调拨的单头调出仓一变，行里的仓跟着变
				rows() {
					return lines.map(line => ({ get: key => line.form.get_value(key), set: values => line.form.set_values(values) }));
				},
				// 交回明细：默认**校验**（必填没填会就地标红并展开那一段，同时返回 null 让调用方别提交）；
				// `check: false` 是"搬家"（弹窗→整页）用的，只取值不拦人。
				values({ check = true } = {}) {
					const out = [];
					for (const line of lines) {
						// 空行（没选物料、也没写字）等于没填：老表格就是把它丢掉的，不拿它拦提交。
						if (!any(line.form.get_value("product")) && !any(line.form.get_value("description"))) continue;
						const row = line.form.get_values(!check, check);
						if (!row) { line.section.collapse(false); return null; }
						// 搬家时必填的数空着也带上（null）：`get_values` 会丢掉空的，到了那边清空的数量又变回默认的 1
						if (!check) for (const key of p.trade.NUMBER_FIELDS) if (line.form.fields_dict[key]?.df.reqd && !(key in row)) row[key] = null;
						delete row.photo_view;
						const picked = photo_of(line);
						out.push({ ...line.stash, ...row, ...(adjust ? { unit_cost_manual: line.manual ? 1 : 0 } : {}),
							...(line.tracked ? { tracked: true } : {}), ...(picked ? { photo: picked.name, photo_url: picked.file_url, photo_fresh: picked.fresh } : {}) });
					}
					return out;
				},
			};
		},
		async act(dialog, callback) {
			if (dialog.pearnly_busy) return;
			dialog.pearnly_busy = true;
			dialog.$wrapper.find("button").prop("disabled", true);
			try { await callback(); }
			finally { dialog.pearnly_busy = false; dialog.$wrapper.find("button").prop("disabled", false); }
		},
	};
	// 明细「单位」格（12-22）：原生 Autocomplete——选了物料就只能选它自己的单位（`selection.api_units`，同服务端 `resolve_factor` 认的），
	// 没选物料的行没有选项、照旧手打。已存 / 识别带来的单位不在里面时留着显示（清掉会被当成基本单位、数量就错了），提交照旧由服务端拒。
	// `active` 给了且为假（采购 / 销售只记账的行）：不限。
	// 换物料时先清空旧选项再写新单位：控件按手上的选项核，旧选项会把新物料的单位当成不认得的清掉。
	p.trade.unit_field = editable => ({fieldtype: editable ? "Autocomplete" : "Data", ...(editable ? {max_items: 50} : {})});
	// 同一次选物料会连着要几回，几秒内用同一份；不留更久——人去物料页加了单位回来要看得到。
	const UNITS_KEPT_MS = 5000;
	const product_units = new Map();
	const units_of = product => {
		const kept = product_units.get(product);
		if (kept && Date.now() - kept.at < UNITS_KEPT_MS) return kept.units;
		// 取不到的不留着，下回再取；错照样交给调用方（`bind_units` 记下来）
		const units = Promise.resolve(p.call("pearnly_erp_portal.masters.selection.api_units", {product}))
			.catch(error => { product_units.delete(product); throw error; });
		product_units.set(product, {at: Date.now(), units});
		return units;
	};
	p.trade.bind_units = async (form, {active} = {}) => {
		const control = form.fields_dict.unit;
		const product = form.get_value("product");
		const limited = Boolean(product) && (!active || active());
		const own = control.pearnly_units = (control.pearnly_units || 0) + 1;
		control.set_data([]);
		// 必填跟着「有没有选项」走：打了没有的单位会被控件清空，空着提交服务端按基本单位算、数量就错了
		const required = value => {if (Number(control.df.reqd || 0) !== value) form.set_df_property("unit", "reqd", value);};
		if (!limited) return required(0);
		let units = [];
		try { units = await units_of(product); } catch (error) { globalThis.pearnlyCaught?.(error, "line-units"); }  // 取不到：照旧手打，提交时服务端核
		if (own !== control.pearnly_units) return;  // 弹窗还没显示时也要写进去：草稿的明细先铺好、弹窗后出来
		// 存着空单位的行：显示基本单位（服务端就是按它算的），不触发「改过」
		if (units.length && !control.get_value()) control.set_input(units[0]);
		const kept = control.get_value();
		control.set_data([...new Set([...units, ...(units.length && kept ? [kept] : [])])]);
		// 单位是主档数据，照原样显示（`set_data` 会拿界面词典翻选项的字）
		for (const row of control.get_data()) row.label = row.value;
		required(units.length ? 1 : 0);
	};
	// 识别读不懂的数（服务端给的是 null，`recognition.background.web_numbers`）：那一格空着、设成原生必填，不填提交不了，
	// 不让数字控件显示成 0 被不知不觉提交（主会话 11-19）。只看给了 null 的这几格，别的照旧。
	p.trade.NUMBER_FIELDS = ["qty", "unit_price", "unit_cost", "discount", "discount_total", "rounding", "wht_amount", "header_discount"];
	p.trade.require_blank = (form, values) => {
		for (const key of p.trade.NUMBER_FIELDS) {
			if (values && key in values && values[key] === null && form.fields_dict[key]) form.set_df_property(key, "reqd", 1);
		}
	};
	// 票面写明的付款与到期日（12-22）只有票面有时识别才给：换一份文件再识别，上一张读出的先退回识别前表单上的值，人改过的不动——
	// 留着的话会当成这一张票面写的记账、写进账本（12-23）。在识别回填之前调。
	p.trade.PRINTED_FIELDS = ["due_date", "is_paid", "payment_method"];
	// `saved`：草稿、「修改」的单号——付款照单上的、不回填（`keeps_payment`），也就没有「上一张读出的」可退。
	p.trade.forget_printed = async (form, state, result, saved) => {
		const text = value => String(value ?? "");
		const undo = {};
		for (const [key, last] of Object.entries(state.printed || {})) {
			if (text(form.get_value(key)) === text(last.read)) undo[key] = last.before;
		}
		if (Object.keys(undo).length) await form.set_values(undo);
		state.printed = Object.fromEntries(p.trade.PRINTED_FIELDS.filter(key => text(result[key]) !== "" && !p.trade.keeps_payment(key, saved))
			.map(key => [key, {read: result[key], before: form.get_value(key)}]));
	};
	// 识别来的票没写付款、这家也没记过的（服务端 `recognition.payment.web_fields` 给 ``payment_ask``，用户 12-23「网页空着选了才能提交」）：
	// 「已付款」勾选换成一格空着的必填下拉，选了已付再选付款方式，都不预选；报价单不收钱、不出这一格。手工新建不经这里，照旧默认已付。
	p.trade.ask_payment = async (form, state, ask) => {
		if (!state.payment_ask && !ask) return;
		const kind = form.fields_dict.doc_kind;
		state.payment_methods ||= form.fields_dict.payment_method.df.options;
		state.payment_ask = ask || "";
		const draw = () => {
			const asking = Boolean(state.payment_ask), open = asking && form.get_value("doc_kind") !== "quotation";
			form.set_df_property("is_paid", "hidden", asking ? 1 : 0);
			form.set_df_property("payment_choice", "hidden", open ? 0 : 1);
			form.set_df_property("payment_choice", "reqd", open ? 1 : 0);
			form.set_df_property("payment_method", "reqd", open && form.get_value("payment_choice") === "paid" ? 1 : 0);
		};
		form.set_df_property("payment_method", "options", ask ? [{value: "", label: ""}, ...state.payment_methods] : state.payment_methods);
		if (!state.payment_bound) {
			state.payment_bound = true;
			form.fields_dict.payment_choice.df.onchange = async () => {
				if (!state.payment_ask) return;
				await form.set_values({is_paid: form.get_value("payment_choice") === "paid" ? 1 : 0, payment_method: ""});
				draw();
			};
			const changed = kind.df.onchange;
			kind.df.onchange = () => { changed?.(); draw(); };
		}
		if (ask) await form.set_values({payment_choice: "", is_paid: 0, payment_method: ""});
		draw();
	};
	// 草稿、「修改」上重新识别：付款照单上原来选的，不拿识别结果盖
	p.trade.keeps_payment = (key, saved) => Boolean(saved) && ["is_paid", "payment_method"].includes(key);
	// 提交的付款：按下拉选的算（勾选框藏着时值是 0，Frappe 取表单值会丢掉它，没有要选的也补回 0）；还没选的不带 ``is_paid``（服务端据此拒收，不当成未付）
	p.trade.payment_values = (state, {payment_choice, is_paid, ...values}) => !state.payment_ask || values.doc_kind === "quotation"
		? {...values, is_paid: is_paid ? 1 : 0} : {...values, payment_ask: state.payment_ask, ...(payment_choice ? {is_paid: payment_choice === "paid" ? 1 : 0} : {})};
	// 识别重读后仍定不下来的栏：服务端按共用规则（`tax_documents.unsure`）对好表单的格（`recognition.checks.unsure_fields`），
	// 这里用官方的出错样式框出来，一改就去掉；不拦保存（12-14 识别第三车）。识别回填全部做完后再调（字段刷新会重算样式）。
	p.trade.mark_unsettled = (form, values) => {
		for (const key of values?.unsure_fields || []) {
			const wrapper = form.fields_dict[key]?.$wrapper;
			if (!wrapper) continue;
			// 自己的类、官方出错边框（`product.css`）：`has-error` 会被官方按必填状态刷新冲掉，`df.invalid` 提交时会被当成填错拦下
			wrapper.addClass("pearnly-unsure");
			wrapper.off("input.unsettled change.unsettled")
				.one("input.unsettled change.unsettled", "input, select, textarea", () => wrapper.removeClass("pearnly-unsure"));
		}
	};
	// 采购 / 销售明细「批量编辑」（11-06 按行选物料与库存，评估 6.2；11-19 按行选仓）：原生 Dialog + Table，每行入库（出库）与仓库，
	// 「全部」一键设同一种入库方式 / 同一个仓，点保存写回各行（不提交）。`lines`：[{label, stock, warehouse, set({stock, warehouse})}]；
	// `stock_label`：入库 / 出库那一列的字（已翻译）；`single`：只有一个仓的公司不出仓库（服务端取唯一仓）。
	p.trade.bulk_lines = async ({lines, stock_label, single = false}) => {
		if (!lines.length) return;
		const rows = lines.map(line => ({label: line.label, stock: line.stock ? 1 : 0, warehouse: line.warehouse || ""}));
		const all = (key, value) => {
			for (const row of d.fields_dict.rows.df.data) row[key] = value;
			d.fields_dict.rows.grid.refresh();
		};
		const d = p.dialog(__("Bulk Edit"), [
			...(single ? [] : [{fieldtype: "Link", fieldname: "warehouse", label: __("Warehouse"), options: "ERP Warehouse", only_select: true,
				get_query: p.warehouse_query(), onchange: () => d.get_value("warehouse") && all("warehouse", d.get_value("warehouse"))},
			{fieldtype: "Column Break"}]),
			{fieldtype: "Select", fieldname: "all", label: __("erp.trade.allLines"),
				options: [{value: "", label: ""}, {value: "goods", label: stock_label}, {value: "service", label: __("erp.line.tag.none")}],
				onchange: () => d.get_value("all") && all("stock", d.get_value("all") === "goods" ? 1 : 0)},
			{fieldtype: "Section Break"},
			{fieldtype: "Table", fieldname: "rows", label: __("Items"), cannot_add_rows: 1, cannot_delete_rows: 1, in_place_edit: 1,
				data: rows, fields: [
					{fieldtype: "Data", fieldname: "label", label: __("Item Name"), read_only: 1, in_list_view: 1, columns: 5},
					{fieldtype: "Check", fieldname: "stock", label: stock_label, in_list_view: 1, columns: 2},
					...(single ? [] : [{fieldtype: "Link", fieldname: "warehouse", label: __("Warehouse"), options: "ERP Warehouse",
						only_select: true, get_query: p.warehouse_query(), in_list_view: 1, columns: 3}]),
				]},
		], __("Save"), async () => {
			const data = d.fields_dict.rows.df.data || [];
			for (const [index, line] of lines.entries()) {
				await line.set({stock: data[index]?.stock ? 1 : 0,
					...(single ? {} : {warehouse: data[index]?.warehouse || line.warehouse || ""})});
			}
			d.hide();
		});
	};
})();
