/* 网页「新建」收款（11-14 用户：「网页端也可以新建收款，弹窗编辑相关字段，提交后就写入 exp」）：「销售 → 收款」页头。
 * 原生 Dialog：公司（默认取页面当前公司；本人能用、接了账本的只有一家时不显示，多家才给下拉，只列本人能用的，服务端再判）→ （同期两本时）账套 → 客户（官方 Autocomplete，服务端按编号 / 名字搜、一次一页）→ 这位客户能收的发票
 * （原生表格，填本次收）→ 现金 / 各转账方式（附凭证，官方上传框）/ 折扣 → 提交。弹窗就是复核，提交即放行（`collection.service.submit_web`），
 * 规则与 LINE、CC 同一份：超收、缺凭证、同一张已被收、账套不对都由服务端照码拒，一句话原样显示，什么都不留。 */
(() => {
	const p = frappe.pearnly;
	const amount = value => Number(value || 0);
	// 交回服务端的发票行（新建弹窗、草稿编辑弹窗 `collections.js` 同一口径）：抵减单（减项 / 定金）填正数或负数都按正数交（服务端按类型扣）；
	// 发票行照填的交，负数也交——原生 RE 的发票行没有负数，服务端照码拒并说出那句（`collection.contracts.money`），不在这里改号或丢掉；
	// 空着 / 0 的行不交（没收这一张）
	p.collection_invoices = rows => rows.map(row => ({docnum: row.docnum,
		amount: row.offset ? Math.abs(amount(row.amount)) : amount(row.amount)})).filter(row => row.amount !== 0);
	// 交回服务端的方式（转账、折扣）：照填的交、空着 / 0 的不交；抵减大于发票时转账可填负数（退给客户，原生 RE0000035），别的负数由服务端拒
	p.collection_methods = rows => rows.filter(row => amount(row.amount) !== 0);
	// 服务端拒了（超收、缺凭证、没权限…）框架已经弹出那句话、弹窗不关；这里只接住，不让它变成页面上没接住的错误
	const settle = promise => promise.catch(window.pearnlyReported(null, "collection-new"));
	const new_request = () => (crypto?.randomUUID ? crypto.randomUUID()
		: `${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 14)}`);

	async function upload_voucher(on_done) {
		const uploader = new frappe.ui.FileUploader({allow_multiple: false, allow_web_link: false, allow_google_drive: false,
			restrictions: {allowed_file_types: ["image/*", ".pdf"]}, make_attachments_public: false, dialog_title: __("Attachments")});
		uploader.upload_files = async () => {
			const item = uploader.uploader.files[0];
			if (!item?.file_obj) return;
			Object.assign(item, {uploading: true, failed: false, error_message: ""});
			try {
				const body = new FormData();
				body.append("file", item.file_obj, item.file_obj.name);
				const response = await fetch("/api/method/pearnly_erp_portal.collection.api.api_collection_voucher_upload", {method: "POST", body,
					credentials: "same-origin", headers: {"X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json"}});
				// 回的不是 JSON（网关错误页等）：记下，按上传失败说
				const payload = await response.json().catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "collection-new"); return null; });
				if (!response.ok || !payload || !("message" in payload)) throw {...(payload || {}), status: response.status};
				item.request_succeeded = true;
				on_done({...payload.message, file_name: item.file_obj.name});
				uploader.dialog.hide();
			} catch (error) { globalThis.pearnlyCaught?.(error, "collection-new");
				Object.assign(item, {failed: true, error_message: p.erp_upload_failure(error)});
			} finally {
				item.uploading = false;
			}
		};
	}

	p.collection_new = async ({on_done, draft, lost} = {}) => {
		const request = lost?.request || new_request();  // 这一次打开的号：连点、重发只建一笔
		// 取可选公司期间给原生的加载遮罩（11-15 真机：点「新建」2–3 秒没反馈）
		frappe.dom.freeze();
		const first = await p.call("pearnly_erp_portal.collection.api.api_collection_new_options", {}, "POST")
			.finally(() => frappe.dom.unfreeze());
		const companies = first.companies || [];
		let methods = null, vouchers = {}, open = [], restoring = Boolean(lost);
		const narrow = frappe.is_mobile();
		const current = companies.find(row => row.value === frappe.boot.pearnly_company)?.value
			|| (companies.length === 1 ? companies[0].value : "");
		// no_focus（原生开关）：打开时不把焦点放进第一格，公司下拉不自己展开盖住客户框（11-15 真机）
		const dialog = new frappe.ui.Dialog({title: __("New"), size: "large", no_focus: true, fields: [
			{fieldtype: "Select", fieldname: "company", label: __("Company"), reqd: 1, hidden: companies.length <= 1 ? 1 : 0,
				options: [{value: "", label: ""}, ...companies], change: () => void settle(pick_company())},
			// 收款日期：默认今天；今天不在这家任何一本账套的期间里时清空、限定到可录的期间，选好再往下（账套跟着日期走，
			// `service.day_options`；用户 11-15：同 Express 里把工作日期改进期间再录）
			// 不能晚于今天（12-16 主会话；服务端 `service.DAY_FUTURE` 再判）
			{fieldtype: "Date", fieldname: "doc_date", label: __("Collection Date"), reqd: 1, default: frappe.datetime.get_today(),
				max_date: frappe.datetime.str_to_obj(frappe.datetime.get_today()), change: () => void settle(pick_company())},
			{fieldtype: "Select", fieldname: "book", label: __("Account Set"), hidden: 1, change: () => void settle(pick_book())},
			// 账本是 MR.ERP、收款导入菜单不止一个已关联的：选一次记住（同 ERP 单据，`service.choose_menu`）
			{fieldtype: "Select", fieldname: "menu", label: __("mrerp.menu.title"), hidden: 1, change: () => void settle(pick_menu())},
			{fieldtype: "Column Break"},
			{fieldtype: "Autocomplete", fieldname: "customer", label: __("Customer"), reqd: 1, ignore_validation: true,
				// 服务端搜出来的照单列出（原生那一格会在浏览器里再筛一遍，容错找到的会被筛掉）
				get_query: () => ({}), search_rows: txt => p.call("pearnly_erp_portal.collection.api.api_collection_customer_search",
					{txt: txt || "", company: dialog.get_value("company") || ""}),
				change: () => void settle(pick_customer())},
			{fieldtype: "Section Break", label: __("Invoices")},
			{fieldtype: "Table", fieldname: "invoices", cannot_add_rows: true, cannot_delete_rows: true, in_place_edit: true,
				data: [], fields: [
					// 原生表格的列宽（`columns`，一行合计 10）：手机宽度不放日期，单号、未收、本次收各占得下（11-14 真机：四列都被截断）
					{fieldtype: "Data", fieldname: "docnum", label: __("Invoice No"), in_list_view: 1, read_only: 1,
						columns: narrow ? 4 : 3},
					{fieldtype: "Date", fieldname: "doc_date", label: __("Invoice Date"), in_list_view: narrow ? 0 : 1, read_only: 1,
						columns: 2},
					{fieldtype: "Currency", fieldname: "available", label: __("Outstanding Amount"), in_list_view: 1, read_only: 1,
						columns: 3},
					{fieldtype: "Currency", fieldname: "amount", label: __("Amount"), in_list_view: 1, columns: narrow ? 3 : 2},
				]},
			{fieldtype: "Section Break", fieldname: "methods_section", label: __("Collection Method")},
			{fieldtype: "HTML", fieldname: "methods_area"},
		], primary_action_label: __("Submit"), primary_action: values => void settle(submit(values))});
		dialog.$wrapper.addClass("pearnly-dialog");
		// 弹窗关了没有自己记：原生的 `display` 要等淡入完才置真，填回来时一打开就取发票，回得快会被当成「已关」丢掉，表格从此空着
		let gone = false;
		dialog.$wrapper.on("hide.bs.modal", event => { if (event.target === dialog.$wrapper[0]) gone = true; });
		const extra = {};  // 方式那几格（随公司 / 账套换）：fieldname → control

		const clear_methods = () => {
			for (const control of Object.values(extra)) control.$wrapper.remove();
			for (const key of Object.keys(extra)) delete extra[key];
			methods = null; vouchers = {};
		};
		const show_methods = found => {
			clear_methods();
			methods = found;
			const parent = dialog.fields_dict.methods_area.$wrapper;
			const add = df => {
				const control = frappe.ui.form.make_control({df, parent, render_input: true});
				extra[df.fieldname] = control;
				return control;
			};
			if (found.single) {
				// MR.ERP：一笔只收一种钱（现金或一个银行，`service.methods` 的 single），折扣另算
				const kinds = [...(found.cash ? [{value: "cash", label: __("Cash")}] : []),
					...(found.transfers || []).map(row => ({value: row.prefix, label: row.label || row.name}))];
				let button = null;
				const pick = add({fieldtype: "Select", fieldname: "single_method", label: __("Collection Method"),
					options: kinds, default: kinds[0]?.value || "",
					change: () => button?.$wrapper.toggle(pick.get_value() !== "cash")});
				add({fieldtype: "Currency", fieldname: "single_amount", label: __("Amount")});
				button = add({fieldtype: "Button", fieldname: "single_voucher", label: __("Attachments"),
					click: () => void settle(upload_voucher(stored => {
						vouchers[pick.get_value()] = stored.file;
						button.$input.text(stored.file_name || __("Attachments"));
					}))});
				pick.set_value(kinds[0]?.value || "");
				button.$wrapper.toggle((kinds[0]?.value || "cash") !== "cash");
				if (found.discount) add({fieldtype: "Currency", fieldname: "discount", label: __("Discount")});
				return;
			}
			if (found.cash) add({fieldtype: "Currency", fieldname: "cash", label: __("Cash")});
			(found.transfers || []).forEach((row, index) => {
				add({fieldtype: "Currency", fieldname: `transfer_${index}`, label: row.label || row.name});
				const button = add({fieldtype: "Button", fieldname: `voucher_${index}`, label: __("Attachments"),
					click: () => void settle(upload_voucher(stored => {
						vouchers[row.prefix] = stored.file;
						button.$input.text(stored.file_name || __("Attachments"));
					}))});
			});
			if (found.discount) add({fieldtype: "Currency", fieldname: "discount", label: __("Discount")});
		};
		// 已列出的是哪家公司的哪位客户：原生 Autocomplete 失焦时会再报一次 change（点表格里的勾选框、「本次收」格子都会让客户框失焦），
		// 客户没换就不重新拉、不清表，否则刚勾的行与刚填的金额被冲成 0，提交报「请至少选择一张发票」（11-14 真机）
		let listed = "";
		// 这一次取发票的号：换客户 / 换公司 / 关弹窗后，还在等的那一轮（电脑读取中再取）作废
		let ticket = 0, loading = "";
		const reset_customer = () => {
			open = []; listed = ""; ticket += 1; loading = "";
			dialog.fields_dict.invoices.df.data = [];
			dialog.fields_dict.invoices.grid.refresh();
		};
		// 这一天不在可录期间：日期框限定到各段期间、说出期间（服务端那句），清空等人选
		const limit_day = needed => {
			const control = dialog.fields_dict.doc_date;
			const starts = (needed?.periods || []).map(row => row.start).sort(), ends = (needed?.periods || []).map(row => row.end).sort();
			const range = starts.length ? {min_date: frappe.datetime.str_to_obj(starts[0]),
				max_date: frappe.datetime.str_to_obj(ends[ends.length - 1])} : {min_date: null, max_date: frappe.datetime.str_to_obj(frappe.datetime.get_today())};
			Object.assign(control.df, range);
			control.datepicker?.update({minDate: range.min_date || false, maxDate: range.max_date || false});
			dialog.set_df_property("doc_date", "description", needed?.text || "");
		};
		async function pick_company() {
			if (restoring) return;  // 填回来的那几格由 `refill` 一起放
			const company = dialog.get_value("company"), day = dialog.get_value("doc_date") || "";
			clear_methods(); reset_customer();
			dialog.set_value("customer", "");
			dialog.set_df_property("book", "hidden", 1);
			dialog.set_df_property("menu", "hidden", 1);
			if (!company) return;
			const found = await p.call("pearnly_erp_portal.collection.api.api_collection_new_options", {company, day}, "POST");
			limit_day(found.day_needed);
			if (found.day_needed) {
				if (day) dialog.set_value("doc_date", "");  // 清空会再报一次 change：那次 day 为空，到这里就停
				return;
			}
			if (found.book?.options?.length) {
				dialog.set_df_property("book", "options", [{value: "", label: ""},
					...found.book.options.map(row => ({value: row.code, label: row.name}))]);
				dialog.set_df_property("book", "hidden", 0);
				return;
			}
			if (ask_menu(found.menu)) return;
			show_methods(found.methods || {});
		}
		const ask_menu = menu => {
			if (!menu?.options?.length) return false;
			dialog.set_df_property("menu", "options", [{value: "", label: ""},
				...menu.options.map(row => ({value: row.code, label: row.name}))]);
			dialog.set_df_property("menu", "hidden", 0);
			return true;
		};
		async function pick_menu() {
			const company = dialog.get_value("company"), value = dialog.get_value("menu");
			if (!company || !value) return;
			const day = dialog.get_value("doc_date") || "";
			await p.call("pearnly_erp_portal.collection.api.api_collection_choose_menu", {company, value, day}, "POST");
			const found = await p.call("pearnly_erp_portal.collection.api.api_collection_new_options", {company, day}, "POST");
			dialog.set_df_property("menu", "hidden", 1);
			show_methods(found.methods || {});
		}
		async function pick_book() {
			const company = dialog.get_value("company"), key = dialog.get_value("book");
			if (!company || !key) return;
			const day = dialog.get_value("doc_date") || "";
			await p.call("pearnly_erp_portal.collection.api.api_collection_choose_book", {company, key, day}, "POST");
			const found = await p.call("pearnly_erp_portal.collection.api.api_collection_new_options", {company, day}, "POST");
			dialog.set_df_property("book", "hidden", 1);
			if (ask_menu(found.menu)) return;
			show_methods(found.methods || {});
		}
		// 电脑还在读这位客户的发票（服务端 refresh = reading，12-14 实测 C：首次多半是这样，原来只取一次、一直空着）：
		// 过一会儿再取，读好（或电脑没连 / 要更新）就停；间隔 3、5、8、13 秒……封顶 30 秒，最多 READ_TRIES 次（同 CC 引导卡 WAIT_TRIES），不常驻轮询
		const READ_TRIES = 12;
		const read_delay = attempt => {
			let a = 3000, b = 5000;
			for (let i = 0; i < attempt; i++) [a, b] = [b, a + b];
			return Math.min(a, 30000);
		};
		const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
		// 再取到的发票换进表格：已勾的行、已填的「本次收」按单号留着（读取中先列出的快照行，人可能已经在填）
		// settled：这次读完了。只有一张未收的发票就先勾上、填未收余额（同 LINE，用户 12-22）；读取中先列出的那份可能还不全，不替人勾
		const show_invoices = (rows, keep, settled) => {
			const kept = Object.fromEntries((keep || []).map(row => [row.docnum, row]));
			const only = settled && rows.length === 1 && !rows[0].offset ? rows[0].docnum : "";
			if (only && !kept[only]?.__checked && !amount(kept[only]?.amount)) kept[only] = {amount: amount(rows[0].available), __checked: 1};
			open = rows;
			// 行要有 name：原生表格的勾选按行名记（`grid.js` setup_check），没名字的行勾了也不算选中
			// 抵减单（减项 / 定金，服务端 `offset`）列在发票下面、未收记负数：勾上从合计里扣（交回时按正数，服务端按类型扣）
			dialog.fields_dict.invoices.df.data = open.map(row => ({name: row.docnum, docnum: row.docnum, doc_date: row.doc_date,
				available: row.offset ? -amount(row.available) : amount(row.available), amount: kept[row.docnum]?.amount || 0,
				...(kept[row.docnum]?.__checked ? {__checked: 1} : {})}));
			dialog.fields_dict.invoices.grid.refresh();
		};
		// again：在下拉里又点了同一位客户（原生 Autocomplete 值没变不报 change，只有 awesomplete-selectcomplete）——重取
		async function pick_customer(again = false, keep = []) {
			if (restoring) return;
			const company = dialog.get_value("company"), customer = dialog.get_value("customer");
			const key = `${company}\n${customer}`;
			if (company && customer && listed === key && (!again || loading === key)) return;
			reset_customer();
			if (!company || !customer) return;
			listed = key; loading = key;
			const mine = ticket;
			const still = () => mine === ticket && !gone;
			try {
				for (let attempt = 0; ; attempt++) {
					const found = await p.call("pearnly_erp_portal.collection.api.api_collection_open_invoices",
						{company, customer, day: dialog.get_value("doc_date") || ""}, "POST");
					if (!still()) return;
					show_invoices(found.items || [], attempt ? dialog.fields_dict.invoices.grid.get_data() : keep,
						found.refresh !== "reading");
					if (found.refresh !== "reading" || attempt + 1 >= READ_TRIES) return;
					await wait(read_delay(attempt));
					if (!still()) return;
				}
			} finally {
				if (mine === ticket) loading = "";
			}
		}
		// 勾选一张发票（原生表格的行勾选）= 收它：「本次收」还空着就填未收余额，可再改（11-14 真机：只勾不填提交报「请至少选择一张发票」）
		const fill_checked = () => {
			const grid = dialog.fields_dict.invoices.grid;
			let changed = false;
			for (const row of grid.get_selected_children()) {
				if (!amount(row.amount)) { row.amount = row.available; changed = true; }
			}
			if (changed) grid.refresh();
		};
		// 原生在 click 上记勾选；排在它之后再填
		dialog.fields_dict.invoices.grid.wrapper.on("click", ".grid-row-check", () => setTimeout(fill_checked));
		// 下拉里点了客户：换了人由 change 取；点回同一位（值没变，原生不报 change）在这里重取。点的那一刻记下列着的是谁：
		// 原生的 change 在它之后才跑完（换了人 listed 就变了），所以过一拍还是同一位才算点回；正在取的不重发
		dialog.fields_dict.customer.$input.on("awesomplete-selectcomplete", () => {
			const before = listed;
			setTimeout(() => {
				if (before && listed === before) void settle(pick_customer(true));
			});
		});
		async function submit(values) {
			fill_checked();
			// 读表格自己的行（在格子里改的「本次收」在这里），不读打开时塞进去的那份
			const offsets = new Set(open.filter(row => row.offset).map(row => row.docnum));
			const invoices = p.collection_invoices((dialog.fields_dict.invoices.grid.get_data() || [])
				.map(row => ({docnum: row.docnum, amount: row.amount, offset: offsets.has(row.docnum)})));
			const single = methods?.single ? extra.single_method?.get_value() || "" : "";
			const paid = methods?.single ? extra.single_amount?.get_value() || 0 : 0;
			const chosen = methods?.single ? [
				...(single && single !== "cash" ? [{prefix: single, amount: paid, voucher: vouchers[single] || ""}] : []),
				...(methods.discount ? [{prefix: methods.discount.prefix, amount: extra.discount?.get_value() || 0}] : []),
			].filter(row => amount(row.amount) > 0) : p.collection_methods([
				...(methods?.transfers || []).map((row, index) => ({prefix: row.prefix,
					amount: extra[`transfer_${index}`]?.get_value() || 0, voucher: vouchers[row.prefix] || ""})),
				...(methods?.discount ? [{prefix: methods.discount.prefix, amount: extra.discount?.get_value() || 0}] : []),
			]);
			dialog.disable_primary_action();
			try {
				await p.call("pearnly_erp_portal.collection.api.api_collection_submit", {company: values.company, customer: values.customer,
					invoices: JSON.stringify(invoices), cash: methods?.single ? (single === "cash" ? paid : 0) : (extra.cash?.get_value() || 0),
					methods: JSON.stringify(chosen),
					request, doc_date: values.doc_date || ""}, "POST");
			} finally {
				dialog.enable_primary_action();
			}
			frappe.utils.play_sound("submit");
			frappe.show_alert({message: __("Entering"), indicator: "green"});  // 同列表状态词（用户 11-22）
			draft?.clear();
			dialog.hide();
			on_done?.();
		}

		// 拍凭证时页面被系统回收也不丢填着的（`p.photo_draft`，12-28）：发票、收款方式按服务端此刻的重取，只放回人填的
		const pack = () => ({request, company: dialog.get_value("company"), doc_date: dialog.get_value("doc_date") || "",
			customer: dialog.get_value("customer") || "", vouchers: {...vouchers},
			// 那一格只认搜出来过的名称：一起存着，填回来才显示名称、不是光一个编码
			customer_name: (dialog.fields_dict.customer.seen_rows || []).find(row => row.value === dialog.get_value("customer"))?.label || "",
			invoices: (dialog.fields_dict.invoices.grid.get_data() || []).filter(row => row.__checked || amount(row.amount))
				.map(row => ({docnum: row.docnum, amount: row.amount, __checked: row.__checked ? 1 : 0})),
			filled: Object.fromEntries(Object.entries(extra).map(([name, control]) => [name,
				control.df.fieldtype === "Button" ? control.$input.text() : control.get_value()]))});
		async function refill() {
			if (lost.customer_name) dialog.fields_dict.customer.set_data([{value: lost.customer, label: lost.customer_name}]);
			await dialog.set_values({company: lost.company, doc_date: lost.doc_date, customer: lost.customer});
			const found = await p.call("pearnly_erp_portal.collection.api.api_collection_new_options",
				{company: lost.company, day: lost.doc_date}, "POST");
			restoring = false;
			// 日期、账套、菜单又要人定了（这会儿账套名单变了）：照平时那样问，不硬放回
			if (found.day_needed || found.book?.options?.length || found.menu?.options?.length) return pick_company();
			show_methods(found.methods || {});
			vouchers = {...lost.vouchers};
			for (const [name, value] of Object.entries(lost.filled || {})) {
				if (!extra[name]) continue;
				if (extra[name].df.fieldtype === "Button") extra[name].$input.text(value);
				else await extra[name].set_value(value);
			}
			await pick_customer(false, lost.invoices);
		}
		dialog.show();
		if (draft) {
			const closed = draft.away(() => (restoring ? null : pack()));
			dialog.$wrapper.on("hidden.bs.modal", event => { if (event.target === dialog.$wrapper[0]) closed(); });
		}
		if (lost) {
			draft.hold(lost);
			await refill().finally(() => { restoring = false; });
			draft.follow(pack);
		} else if (current) dialog.set_value("company", current);
	};
})();
