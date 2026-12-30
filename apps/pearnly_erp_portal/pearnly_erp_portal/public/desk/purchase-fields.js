/* Purchase business fields composed only from native Frappe controls. */
(() => {
	const p = frappe.pearnly, u = p.purchase_ui = {};
	u.api = "pearnly_erp_portal.purchasing.api.";
	u.call = (method, args = {}, write = false) => p.call(u.api + method, args, write ? "POST" : "GET");
	u.labels = {
		// Express 列的状态词同单据页（`p.ledger_word`，用户 11-22 统一成 录入中 / 成功 / 失败）
		express_queued: p.ledger_word("queued"), express_held: p.ledger_word("held"), express_failed: p.ledger_word("failed"),
		express_mismatch: p.ledger_word("mismatch"), express_detached: p.ledger_word("detached"),
		express_written: p.ledger_word("written"), express_handled: p.ledger_word("handled"),
		purchase_invoice: __("Purchase Invoice"), expense: __("Expense"),
		goods: __("Goods"), service: __("Service"), tax_invoice: __("Tax Invoice"),
		simple_tax_receipt: __("Abbreviated Tax Invoice"), receipt: __("Receipt"),
		substitute_receipt: __("Substitute Receipt"), other: __("Other"),
		head_office: __("Head Office"), head: __("Head Office"), branch: __("Branch"), none: __("None"),
		exclusive: __("Tax Exclusive"), inclusive: __("Tax Inclusive"),
		cash: __("Cash"), transfer: __("Bank Transfer"), promptpay: __("PromptPay"), bank: __("Bank"), cheque: __("Cheque"),
		draft: __("Draft"), submitted: __("Submitted"), void: __("Voided"),
		unpaid: __("Unpaid"), partial: __("Partly Paid"), paid: __("Paid"),
		bill: __("Invoice"), payment_proof: __("Payment Receipt"), wht_cert: __("Withholding Tax Certificate"),
		web: __("Manual"), manual: __("Manual"), ocr: __("OCR"), line: __("LINE"),
	};
	u.label = value => u.labels[value] || value || "";
	u.options = values => values.map(value => ({ value, label: u.label(value) }));
	u.field = (fieldname, label, fieldtype = "Data", options = {}) => ({fieldname, label: __(label), fieldtype,
		// 只读时显示名称（Link 的标题缓存，`p.place.titles` 画行前取好），不出链接；没取到的照旧显示编号（11-20 线上：采购详情仓库显示 WH-00002）
		...(fieldtype === "Link" ? {only_select: true, no_create: true,
			formatter: (value, df) => p.escape((value && df?.options && frappe.utils.get_link_title(df.options, value)) || value || "")} : {}),
		...(fieldtype === "Select" ? {formatter: value => p.escape(u.label(value))} : {}), ...options});
	u.section = (label, options = {}) => ({fieldtype: "Section Break", label: __(label), ...options});
	u.column = () => ({fieldtype: "Column Break"});
	u.set = (form, name, changes) => {
		const field = form.fields_dict[name];
		if (!field) return;
		Object.assign(field.df, changes); field.refresh();
	};
	u.line_keys = ["item_type", "product", "description", "code", "barcode", "qty", "unit", "unit_price",
		"discount", "vat_rate", "wht_rate", "category", "subcategory", "warehouse", "new_item", "item_chosen"];
	// 行上「入库」勾选 = 这一行入不入库（11-06 按行选物料与库存）：不勾就是只记账（服务端 `item_type = service`）
	u.clean_lines = lines => (lines || []).filter(row => row.description || row.product)
		.map(row => ({...row, ...(row.stock_in === undefined ? {} : {item_type: Number(row.stock_in) ? "goods" : "service"})}))
		.map(row => Object.fromEntries(u.line_keys.filter(key => row[key] !== undefined).map(key => [key, row[key]])));
	// Each item is a native collapsible section + FieldGroup. No generic Grid menus,
	// column configuration, row import or framework document navigation is exposed.
	u.line_fields = (state, line, change) => {
		const f = u.field, col = u.column;
		return [
			u.section(""),
			{...p.entry_choice_field("Item", state.editable), reqd: 1},
			f("product", "Item", "Data", {hidden: 1}),
			f("description", "Item Name", "Data", {hidden: 1}),
			f("qty", "Quantity", "Float", {reqd: 1, default: 1, precision: 6}),
			{...f("unit", "UOM"), ...p.trade.unit_field(state.editable)}, f("unit_price", "Rate", "Currency", {default: 0}),
			f("stock_in", "trade.groupIn", "Check", {default: 1}),
			// 仓库按行（11-19，同 Express 原生赊购 / 现购明细）：入库的行选仓，新行跟上一行；只有一个仓的公司不出这一格（服务端取唯一仓）
			f("warehouse", "Warehouse", "Link", {options: "ERP Warehouse", get_query: p.warehouse_query(),
				hidden: state.single_warehouse ? 1 : 0, depends_on: "eval:doc.stock_in"}), col(),
			f("discount", "Discount Amount", "Currency", {default: 0}),
			f("vat_rate", "VAT Rate", "Percent", {default: state.defaults.settings.default_vat_rate}),
			f("wht_rate", "Withholding Tax Rate", "Percent", {default: 0}),
			f("line_total", "Amount", "Currency", {read_only: 1}),
			f("vat_amount", "VAT", "Currency", {read_only: 1}),
			f("wht_amount", "Withholding Tax", "Currency", {read_only: 1, depends_on: "eval:doc.wht_rate > 0"}),
			u.section("Additional Information", {collapsible: 1, collapsed: 1}),
			// 两栏：右栏分类。入不入库是上面的「入库」勾选（提交时由 `clean_lines` 换成 `item_type`）
			f("new_item", "Item", "Check", {hidden: 1}), col(),
			// 物料号 / 条码：**自动带出来的**（选了物料、或扫了码就填上），不是让人手打的格，
			// 所以从界面上收起来 —— 字段留着，值照旧随这一行提交（`LINE_FIELDS` 里要它们）。
			f("code", "Item Code", "Data", {hidden: 1}), f("barcode", "Barcode", "Data", {hidden: 1}),
			f("category", "Category", "Link", {options: "ERP Purchase Category", get_query: () => ({filters: {parent_category: ["is", "not set"], is_active: 1}}),
				onchange: () => line.ready && line.form.set_value("subcategory", "")}),
			f("subcategory", "Subcategory", "Link", {options: "ERP Purchase Category",
				get_query: () => ({filters: {parent_category: line.form?.get_value("category") || "__none__", is_active: 1}})}),
			...(state.editable ? [u.section(""), f("remove", "Delete", "Button", {click: () => state.remove_line(line)})] : []),
		].map(field => ({...field,
			read_only: ["Button", "Section Break", "Column Break"].includes(field.fieldtype) ? field.read_only : !state.editable || field.read_only,
			onchange: async function() {
				await field.onchange?.call(this);
				// 单位格跟着物料与出入库勾选换选项（只记账的行不限，`p.trade.bind_units`）
				if (state.editable && line.ready && ["product", "stock_in"].includes(field.fieldname)) await line.units();
				if (["warehouse", "stock_in"].includes(field.fieldname)) void state.follow_department?.changed();
				if (!field.read_only) change();
			},
			...(field.fieldtype === "Currency" ? {formatter: value => p.money(value, state.form?.get_value("currency") || state.defaults.settings.base_currency)} : {}),
		}));
	};
	u.fields = (state, change) => {
		const {doc, editable} = state, f = u.field, col = u.column;
		return [
			u.section("Attachments", {fieldname: "documents_section"}),
			f("attachment_kind", "Attachment Type", "Select", {options: u.options(["bill", "payment_proof"]), default: "bill", read_only: 0,
				hidden: state.doc.status === "void" || !state.can_write}),
			f("upload", "Attach", "Button", {read_only: 0, hidden: state.doc.status === "void" || !state.can_write, click: () => state.upload?.()}),
			f("recognise", "OCR", "Button", {hidden: !editable || !state.defaults.capabilities.ocr, click: () => state.recognise?.()}),
			f("document_preview", "Preview", "HTML"),
			f("gallery", "Attachments", "Attachment Gallery", {read_only: 1}),
			f("attachment_list", "Attachments", "HTML"),
			u.section("Details", {fieldname: "information_section"}),
			// 我方单据编号（系统发的 PE 号，只读）——与销售那边同一个位置、同一个字段口径。
			// 用户 2026-09-23："采购这边缺销售一样的单据编号"。
			f("system_no", "trade.systemNo", "Data", {read_only: 1}),
			f("doc_date", "Posting Date", "Date", {reqd: 1}),
			f("doc_no", "Supplier Invoice No"),
			f("department", "Department", "Link", {options: "ERP Department", get_query: p.department.query,
				hidden: !state.departments && !doc.department}),
			col(),
			f("doc_kind", "Type", "Select", {options: u.options(["purchase_invoice", "expense", ...(doc.doc_kind === "goods" || doc.doc_kind === "service" ? [doc.doc_kind] : [])]), reqd: 1}),
			f("is_paid", "Is Paid", "Check", {hidden: !editable}),
			// 识别来的票没写付款时替换「已付款」勾选的必选格（`p.trade.ask_payment`，用户 12-23）
			f("payment_choice", "Payment Status", "Select", {hidden: 1, options: [{value: "", label: ""}, ...u.options(["paid", "unpaid"])]}),
			f("payment_status", "Payment Status", "Select", {hidden: editable, read_only: 1, options: u.options(["unpaid", "partial", "paid"])}),
			f("payment_method", "Mode of Payment", "Select", {options: u.options(["cash", "transfer", "promptpay", "bank", "cheque", "other"]), depends_on: "eval:doc.is_paid"}),
			f("due_date", "Due Date", "Date", {depends_on: "eval:!doc.is_paid"}),
			// 这一段原先的标题就是「供应商」，紧跟的字段也叫「供应商」—— 同一个词连着出现两次
			// （用户 2026-09-23："这一页甚至出现供应商/供应商名称，这种重复字段"）。标题去掉，
			// 分组仍然靠 Section Break 换行；名字只在字段标签上说一次。
			u.section(""),
			// 左栏名称 / 地址，右栏税号 / 分支（11-01：总部时原来左三格右一格；Cowork 识别结果的对方一节同一套）
			p.entry_choice_field("Supplier", editable),
			f("supplier", "Supplier", "Data", {hidden: 1}),
			f("supplier_name", "Supplier Name", "Data", {hidden: 1}),
			f("supplier_address", "Address", "Small Text"), col(),
			f("supplier_tax_id", "Tax ID"),
			f("supplier_branch_type", "Branch Type", "Select", {options: u.options(["head_office", "branch", "none"])}),
			f("supplier_branch_no", "Branch No", "Data", {depends_on: "eval:doc.supplier_branch_type === 'branch'"}),
			f("supplier_branch_name", "Branch Name", "Data", {depends_on: "eval:doc.supplier_branch_type === 'branch'"}),
			...(doc.name && !editable ? [u.section("Payments", {collapsible: 1, collapsed: 1}),
				f("paid_amount", "Paid Amount", "Currency", {read_only: 1}), f("outstanding", "Outstanding Amount", "Currency", {read_only: 1}),
				f("payments", "Payments", "Table", {read_only: 1, cannot_add_rows: 1, cannot_delete_rows: 1,
					data: doc.payments || [], fields: [f("payment_date", "Date", "Date", {in_list_view: 1, columns: 2}),
						f("amount", "Paid Amount", "Currency", {in_list_view: 1, columns: 2, formatter: value => p.money(value, doc.currency)}),
						f("method", "Mode of Payment", "Select", {options: u.options(["cash", "transfer", "promptpay", "bank", "cheque", "other"]), in_list_view: 1, columns: 2}),
						f("note", "Remarks", "Data", {in_list_view: 1, columns: 4}), f("is_reversal", "Reversal", "Check"), f("reference", "Reference")]}),
			] : []),
			u.section("", {fieldname: "items_section"}),
			f("currency", "Currency", "Select", {options: "THB\nUSD\nEUR\nCNY\nJPY\nSGD", reqd: 1}), col(),
			f("fx_rate", "Exchange Rate", "Float", {reqd: 1, precision: 6, depends_on: `eval:doc.currency !== '${state.defaults.settings.base_currency}'`}),
			f("price_mode", "Prices Include Tax", "Select", {options: u.options(["exclusive", "inclusive"])}),
			u.section(""), f("lines", "Items", "HTML"),
			f("add_line", "Add row", "Button", {hidden: !editable, click: () => state.add_line?.()}),
			f("bulk_edit", "Bulk Edit", "Button", {hidden: !editable, click: () => state.bulk_edit?.()}),
			f("merge_lines", "Merge Items", "Button", {hidden: 1, click: () => state.merge?.()}),
			// 左栏净额 / 折扣 / 尾差，右栏税额与合计（11-01：原来左三格右五格）
			u.section("Taxes and Charges"),
			f("has_vat", "Tax Invoice", "Check", {hidden: !editable}),
			f("subtotal", "Net Total", "Currency", {read_only: 1}),
			f("discount_total", "Discount Amount", "Currency"), f("rounding", "Rounding Adjustment", "Currency"),
			// 识别来的单才有（写账前与合计核对，`express.contracts.printed_hold`）；识别后显示
			f("printed_total", "Printed Total", "Currency", {hidden: !(doc.ocr_review || state.intake), onchange: () => !state.editable && state.ready
				&& p.save_printed_total("Purchase Document", state.doc, state.form?.get_value("printed_total"))}), col(),
			...[["vat_amount", "VAT"], ["wht_amount", "Withholding Tax"], ["grand_total", "Grand Total"],
				["net_payable", "Amount Payable"]].map(([key, label]) => f(key, label, "Currency", {read_only: 1})),
			u.section("Invoice Amount", {collapsible: 1, collapsed: 1, hidden: !editable && !doc.amount_override}),
			f("amount_override", "Manually Set Amounts", "Check", {hidden: !editable, onchange: async () => {
				if (state.ready && state.form.get_value("amount_override")) await state.form.set_values({
					override_subtotal: state.form.get_value("subtotal"), override_discount: state.form.get_value("discount_total"),
					override_vat: state.form.get_value("vat_amount"), override_grand: state.form.get_value("grand_total")});
			}}),
			f("override_subtotal", "Net Total", "Currency", {depends_on: "eval:doc.amount_override"}),
			f("override_discount", "Discount Amount", "Currency", {depends_on: "eval:doc.amount_override"}), col(),
			f("override_vat", "VAT", "Currency", {depends_on: "eval:doc.amount_override"}),
			f("override_grand", "Grand Total", "Currency", {depends_on: "eval:doc.amount_override"}),
			u.section(""), f("notes", "Remarks", "Small Text"),
			...(doc.void_reason ? [f("void_reason", "trade.voidReason", "Small Text", {read_only: 1})] : []),
		].map(field => ({...field,
			read_only: ["Button", "HTML", "Tab Break", "Section Break", "Column Break"].includes(field.fieldtype)
				|| field.fieldname === "attachment_kind" ? field.read_only
				: field.fieldname === "printed_total" ? !p.printed_editable(state.doc, state.editable) : !editable || field.read_only,
			onchange: async function() { await field.onchange?.call(this); if (editable && !field.read_only) change(); },
			...(field.fieldtype === "Currency" ? {options: "currency", formatter: value => p.money(value, state.form?.get_value("currency") || doc.currency || state.defaults.settings.base_currency)} : {}),
		}));
	};
})();
