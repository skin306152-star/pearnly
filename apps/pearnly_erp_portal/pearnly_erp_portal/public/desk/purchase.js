/* Purchase records: the same native page list and toolbar as the accepted inventory pages. */
(() => {
	const p = frappe.pearnly, u = p.purchase_ui;
	p.purchase = async (page, t, wrapper) => {
		const root = "pearnly-purchase", can_write = frappe.model.can_write("Purchase Document");
		const go = (...parts) => frappe.set_route(root, ...parts);
		let cleanup = () => {}, list_cleanup = () => {};
		const draft = p.photo_draft(root);  // 拍照时页面被系统回收也不丢填着的单
		const title = () => __("Purchase Records");
		async function listing(still_current) {
			page.set_title(title());
			p.breadcrumbs({label: title(), route: p.subroute(root)});
			const defaults = await u.call("api_purchase_defaults"); if (!still_current()) return;
			let live = true, list, selected = [];
			const search = page.add_field({fieldname: "q", label: __("Search"), fieldtype: "Data",
				change: () => void list?.reload()});
			// 筛选是**官方原生**那套（那颗 Filter 按钮 + 弹层里的条件行），字段在下面 `filters`
			// 里声明；这里把条件翻成接口参数（与服务端的参数名一一对应）。
			const parameters = () => {
				const picked = p.filter_values(list);
				const [from, to] = picked.doc_date || [];
				return {q: search.get_value() || undefined,
					date_basis: "document",
					date_from: from || undefined, date_to: to || undefined,
					doc_kind: picked.doc_kind || undefined,
					payment_status: picked.payment_status || undefined,
					department: picked.department || undefined,
					supplier: picked.supplier || undefined,
					status: picked.status || undefined,
					ledger_word: picked.ledger_word || undefined,
					conditions: p.filter_conditions(list)};
			};
			const primary = () => {
				if (!live || !still_current()) return;
				if (!can_write) {page.clear_primary_action(); return;}
				if (!selected.length) {page.set_primary_action(__("New"), () => {void go("new");}); return;}
				if (selected.some(row => row.status !== "draft")) {page.clear_primary_action(); return;}
				// entry: Delete
				page.set_primary_action(`${__("Delete")} (${selected.length})`, () => frappe.confirm(__("Are you sure you want to delete?"), async () => {
					await u.call("api_delete_purchase_drafts", {names: selected.map(row => row.name)}, true);
					// 主按动作要有回音：提示 + 提示音。删掉的和"保存成功"不是同一声 —— 官方
					// 批量删除放的是 `delete`（框架 `bulk_operations.js` 也是按动作名给音）。
					p.success(__("Deleted {0}", [selected.length]), "delete");
					await refresh();
				}));
			};
			list = p.list({page, doctype: "Purchase Document", selectable: true, compact_columns: true,
				// 本页支持的筛选条件（官方的字段下拉里只列这五个）。
				filter_fields: [
					{fieldname: "doc_date", label: __("Posting Date"), fieldtype: "Date"},
					// 下拉与条件标签用格子同一套词（`labels`，list.js）；筛选值仍是原码
					{fieldname: "doc_kind", label: __("Type"), fieldtype: "Select", labels: u.label},
					{fieldname: "payment_status", label: __("Payment Status"), fieldtype: "Select", labels: u.label},
					{fieldname: "supplier", label: __("Supplier"), fieldtype: "Link"},
					{fieldname: "status", label: __("Status"), fieldtype: "Select", labels: u.label},
					...p.department.filter(),
					// Express 状态按状态词筛（结果不明单列一档；服务端 `express.contracts.ledger_word_filter`），没接 Express 不列
					...(p.express_used() ? [{fieldname: "ledger_word", label: __("Express Status"), fieldtype: "Select",
						labels: value => __(value)}] : []),
				],
				on_open: row => go(row.name),
				columns: [
					// 底线要能塞进最窄的常见窗口：否则最右那两列会被右边那块（计数 /「付款」）
					// 盖住 —— 用户 2026-09-23 报的"状态和内容对不上"。
					{fieldname: "system_no", width: 154, min_width: 128, label: __("System number"), format: (value, row) => value || row.name},
					{fieldname: "doc_date", width: 106, min_width: 88, label: __("Posting Date")},
					{fieldname: "supplier_name", width: 160, min_width: 96, label: __("Supplier")},
					{fieldname: "summary", width: 180, min_width: 96, label: __("Description")},
					{fieldname: "grand_total", width: 108, min_width: 82, label: __("Grand Total"), format: (value, row) => p.money(value, row.currency)},
					...p.department.column(),
					{fieldname: "doc_kind", width: 90, min_width: 66, label: __("Type"), format: u.label},
					// 还没付出去的钱标红（颜色走 `cell_class`，列表这一层只出转义文本）。
					{fieldname: "payment_status", width: 85, min_width: 62, label: __("Payment Status"), format: u.label,
						cell_class: value => value === "paid" ? "" : "pearnly-payment-due"},
					{fieldname: "status", width: 72, min_width: 52, label: __("Status"), format: u.label},
					// 接了事务所 Express 账本的站点：写进去了显示 Express 单号，否则显示状态
					...(p.express_used() ? [{fieldname: "ledger_docnum", width: 110, min_width: 76, label: __("Express"),
						format: (value, row) => value || p.ledger_word(row.ledger_state, row.ledger_reason, row),  // 同单据页的状态词（11-22）
						// 排队中、在等 Express 关闭：状态不变，悬浮说明是现成那句（`p.express_waiting`）
						title: (value, row) => p.express_waiting(row)}] : []),
				],
				// 列头点一下排序（`sort_fields` 声明服务端认的字段，见 core `p.list`）。
				sort_fields: ["system_no", "doc_date", "supplier_name", "grand_total",
					"doc_kind", "payment_status", "status", "creation"],
				load: ({start, page_length, sort_by, sort_order}) => u.call("api_purchase_records",
					{params: parameters(), start, limit: page_length, sort_by, sort_order}),
				on_selection: rows => {selected = rows; primary();},
				// 行内付款和销售同一套：开弹窗、能看到金额、能改方式与日期（用户 2026-09-23）。
				// 已经付清的单据不再提供入口（用户 2026-09-23 口径「已付不可更改」）。
				row_actions: can_write ? row => row.status !== "submitted" || row.payment_status === "paid" ? []
					: [{id: "payment", label: __("Payment"), action: () => u.payment(row, refresh)}] : null,
				empty_action: can_write ? {label: __("New"), action: () => go("new")} : null,
			});
			async function refresh() {await list.reload(); primary();}
			// 导出的范围只由弹窗里的几格定，不带列表上的搜索与筛选（用户 12-27，共用外壳 `p.export_dialog`）；日期空着就是全部
			page.add_menu_item(__("Export"), () => void p.export_dialog({title: __("Export"), doctype: "Purchase Document",
				method: `${u.api}api_purchase_export`, fields: () => {
					const [from, to] = p.trade.day_pair(), pick = p.export_dialog.select, link = p.export_dialog.link;
					return [{fieldtype: "Section Break", label: __("Posting Date")}, from, {fieldtype: "Column Break"}, to,
						{fieldtype: "Section Break"},
						pick("Purchase Document", "doc_kind", __("Type"), u.label),
						link("ERP Supplier", "supplier", __("Supplier")),
						pick("Purchase Document", "payment_status", __("Payment Status"), u.label),
						pick("Purchase Document", "status", __("Status"), u.label),
						...(p.department.used() ? [link("ERP Department", "department", __("Department"), {get_query: p.department.every})] : []),
						...(p.express_used() ? [pick("Purchase Document", "ledger_word", __("Express Status"), value => __(value))] : [])];
				}}));
			primary(); await list.ready;
			list_cleanup = () => {live = false; list.destroy();};
		}
		const show = p.routed_page({wrapper, root, render: async (rest, still_current) => {
			draft.clear();  // 自己占着时换了页 = 不要了
			cleanup(); list_cleanup(); cleanup = list_cleanup = () => {};
			p.clear_page(page); page.clear_menu();
			if (!rest.length) {await listing(still_current); return;}
			// 从 LINE 卡片「编辑」进来（`line/<记录>`）：识别结果与 LINE 里的选择已填好；
			// 已入账就转去那张单的查看页；按 LINE 里选的公司打开（只在这一页，`p.page_company`）。
			const from_line = rest[0] === "line" && rest.length === 2 ? rest[1] : undefined;
			// 卡片上的这张已不在 / 已失效（旧卡片、已作废）：框架已弹原生那句「已不可用」，回到列表，不在后面留一张空页面（11-15 线上，
			// 同 Cowork 录入「编辑」）
			const gone = error => error?.status === 404 || (error?.responseJSON?.exc_type || error?.exc_type) === "DoesNotExistError";
			const opened = from_line ? await p.call("pearnly_erp_portal.integrations.api.api_open_line_intake", {name: from_line}, "POST")
				.catch(error => { if (gone(error)) return {gone: true}; throw error; }) : null;
			if (!still_current()) return;
			if (opened?.gone) {await go(); return;}
			// 这张单是另一家公司的：只这一页（编辑与之后的查看页）按那家取数，同页再开另一张时按新的一张重来（线上 6：原来改本人的
			// 当前公司、整页重载，点完网页别处也换了公司）
			if (opened) p.page_company.enter(opened.company, opened.company_name, opened.company_facts);
			if (opened?.recorded) {await go(opened.recorded); return;}
			const is_new = rest[0] === "new" || Boolean(opened), amended_from = rest[0] === "amend" ? rest[1] : undefined;
			if ((!is_new && !amended_from && rest.length > 1) || (rest[0] === "amend" && !amended_from)) {await go(); return;}
			const defaults = await u.call("api_purchase_defaults");
			let doc = opened ? opened.doc : is_new ? {} : await u.call("api_purchase_document", {name: amended_from || rest[0]});
			if (!still_current()) return;
			const editable = can_write && (is_new || amended_from || doc.status === "draft");
			page.set_title(is_new ? __("New") : amended_from ? __("Amend") : doc.system_no || doc.name);
			p.breadcrumbs({label: title(), route: p.subroute(root), trail: [{label: page.title, route: ""}]});
			if (amended_from) doc = {...doc, system_no: defaults.system_no, attachments: doc.attachments.filter(row => row.kind === "bill")};
			const here = rest.join("/"), lost = editable && is_new && !doc.name ? await draft.take(values => values.page === here) : null;
			if (!still_current()) return;
			if (lost) doc = {...doc, ...lost.doc};
			cleanup = await u.editor({page, doc, defaults, editable, amended_from, intake: opened?.intake, still_current, reload: () => show(), go, draft, lost, here});
		}});
		$(wrapper).on("hide", () => draft.clear());  // 切到别的页面 = 填回来的那张不要了
		await show();
	};
})();
