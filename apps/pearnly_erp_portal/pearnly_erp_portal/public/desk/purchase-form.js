/* Page-level purchase form. All controls, upload, gallery and item sections are native. */
(() => {
	const p = frappe.pearnly, u = p.purchase_ui;
	u.editor = async ({page, doc, defaults, editable, amended_from, intake, still_current, reload, go, draft, lost, here}) => {
		// Historical prototypes stored WHT only on the header. Keep its cents when
		// continuing a draft or amending it through the line-based legacy contract.
		if (editable && doc.calculation_version === 1 && Number(doc.wht_amount) > 0 && !doc.lines?.some(row => Number(row.wht_rate))) {
			doc = {...doc, lines: doc.lines.map(row => ({...row}))};
			const taxable = doc.lines.filter(row => Number(row.line_total) > 0);
			const subtotal = taxable.reduce((sum, row) => sum + Number(row.line_total), 0);
			let remaining = Math.round(Number(doc.wht_amount) * 100);
			taxable.forEach((row, index) => {
				const cents = index === taxable.length - 1 ? remaining : Math.round(Number(doc.wht_amount) * 100 * Number(row.line_total) / subtotal);
				row.wht_rate = cents / Number(row.line_total); remaining -= cents;
			});
		}
		// `intake`：从 LINE 卡片进来、已经识别完 —— 不再问「上传识别 / 手动录入」，直接显示字段。
		const state = {page, doc, defaults, editable, amended_from, intake, can_write: frappe.model.can_write("Purchase Document"),
			attachments: (doc.attachments || []).map(row => ({...row})), request_id: frappe.utils.get_random(32),
			form: null, lines: [], ready: false, busy: false, disposed: false, revision: 0};
		state.printed_tax = intake && !doc.supplier && doc.supplier_tax_id || ""; // 票面读到的供应商税号：选的供应商没有登记税号时保留它
		state.slip_vat = doc.slip_vat || null; // LINE / 网页拆单收的票在这里打开：还没答的「抵不抵」一并带来
		// 小票、没读到买方的税票抵不抵（12-23）：识别后弹一次，结果落到 Tax Invoice 勾选；关掉没答的，提交时再问，不答不提交
		state.ask_vat = () => new Promise(resolve => {
			const slip = state.slip_vat;
			if (!slip?.ask || slip.answered) return resolve(true);
			const dialog = p.dialog(__(slip.why), [u.field("choice", "guide.q.vat", "Select", {reqd: 1, default: slip.value || "",
				options: [{value: "", label: ""}, ...["claim", "expense"].map(value => ({value, label: __(`guide.option.vat.${value}`)}))]})],
			__("Save"), async ({choice}) => {
				const spare = state.lines.filter(line => line.form.get_value("description") === slip.line
					&& Math.abs(Number(line.form.get_value("unit_price")) - Number(slip.vat)) < 0.01);
				if (choice === "claim") spare.forEach(line => state.remove_line(line));
				else if (slip.adds_line && !spare.length)
					await state.add_line({item_type: "service", description: slip.line, qty: 1, unit_price: Number(slip.vat), vat_rate: 0});
				slip.answered = choice;
				await state.form.set_value("has_vat", choice === "claim" ? 1 : 0);
				// 认不出含税 / 不含税的，选抵时按服务端定的（`web_question`），不然表单默认的「不含税」会再加一次税
				if (choice === "claim" && slip.price_mode) await state.form.set_value("price_mode", slip.price_mode);
				dialog.hide();
				changes();
			});
			dialog.onhide = () => resolve(Boolean(slip.answered));
		});
		const changes = frappe.utils.debounce(async () => {
			if (!state.ready || !editable || state.disposed) return;
			const form = state.form, values = state.values(true);
			u.set(form, "doc_no", {reqd: Boolean(values.has_vat)});
			u.set(form, "supplier_branch_no", {reqd: values.supplier_branch_type === "branch"});
			const revision = ++state.revision;
			const rows = state.lines.filter(line => line.form.get_value("description") || line.form.get_value("product"));
			const lines = u.clean_lines(values.lines);
			u.set(form, "merge_lines", {hidden: lines.length < 2 && !state.split_lines, label: state.split_lines ? __("Split") : __("Merge Items")});
			if (!lines.length) {await form.set_values({subtotal: 0, vat_amount: 0, wht_amount: 0, grand_total: 0, net_payable: 0}); return;}
			if (lines.some(row => !(Number(row.qty) > 0))) return;
			const result = await u.call("api_purchase_amounts", {payload: {...values, lines}}, true);
			if (!still_current() || state.disposed || revision !== state.revision) return;
			for (let i = 0; i < lines.length; i++) {
				await rows[i].form.set_values({line_total: result.lines[i].line_total,
					vat_amount: result.lines[i].vat_amount, wht_amount: result.lines[i].wht_amount});
			}
			await form.set_values(Object.fromEntries(["subtotal", "vat_amount", "wht_amount", "grand_total", "net_payable"]
				.map(key => [key, result[key]])));
		}, 400);
		// 仓库按行（11-19）：第一行用建议仓（单上带着的仓 → 唯一仓 → 空 = 必须选），新行跟上一行；只有一个仓的公司明细不出仓库栏。
		// 单上带着的仓：LINE 卡片「编辑」打开时是 LINE 里问的那一个（一张票问一次，`integrations/intake.py::_place`），已存的单是它的默认仓
		const place = await p.place.defaults("purchase", {company: doc.company, context: doc.warehouse});
		if (!still_current()) return () => {state.disposed = true;};
		state.single_warehouse = place.single;
		state.default_warehouse = editable ? place.warehouse : "";
		state.departments = place.departments;
		await p.department.title(doc.department);
		if (!still_current()) return () => {state.disposed = true;};
		state.form = p.layout(page.main, u.fields(state, changes));
		const form = state.form;
		state.party_choice = p.bind_entry_choice(form, {kind: "supplier", context: "purchase", reference: "supplier", title: "supplier_name", editable,
			company: () => doc.company || frappe.boot.pearnly_company,
			on_select: row => form.set_values({supplier_tax_id: row.tax_id || state.printed_tax || "", supplier_address: row.address,
				supplier_branch_type: row.branch_type === "head" ? "head_office" : row.branch_type || "none",
				supplier_branch_no: row.branch_no, supplier_branch_name: row.branch_name}),
			on_clear: () => form.set_values({supplier_tax_id: "", supplier_address: "", supplier_branch_type: "none",
				supplier_branch_no: "", supplier_branch_name: ""})});
		const layout = u.continuous_layout(form, page);
		const cleanup_entry = u.entry_method(state, layout);
		// 拍照时页面被系统回收、重载后填回的（`p.photo_draft`）：表单的值在 `doc` 里，其余照放回；请求号沿用，万一其实交成了，再交认得出
		if (lost) Object.assign(state, lost.kept);
		state.sync_entry();
		// Internal provenance and automatic posting options remain in the contract,
		// not as merchant-facing switches or framework fields.
		state.values = (ignore_errors = false) => {
			const values = form.get_values(ignore_errors, !ignore_errors); if (!values) return null;
			const lines = [];
			for (const line of state.lines) {
				if (!line.form.get_value("description") && !line.form.get_value("product")) continue;
				const row = line.form.get_values(ignore_errors, !ignore_errors);
				if (!row) {line.section.collapse(false); layout.navigate("items"); return null;}
				lines.push(line.asked && row.product ? {...row, item_chosen: 1} : row);   // 没定的行，人这次选的（服务端 `line_memory.CHOSEN`）
			}
			return {...Object.fromEntries(["source", "requester", "requester_user", "external_ref", "image_sha256", "ocr_review"]
				.filter(key => doc[key] !== undefined).map(key => [key, doc[key]])),
				...(state.ocr_review ? {ocr_review: state.ocr_review} : {}),
				// 小票 / 简易税票还没定「抵不抵」：交给服务端按 Tax Invoice 勾选重排「不可抵扣的增值税」行并按供应商记住（用户 12-03）
				...(state.slip_vat ? {slip_vat: state.slip_vat} : {}),
				// 到期日有默认值：收单带来票面的、或人改过的（与打开时显示的不同）才写进账本（`purchasing.amendment.due_of`）
				...(doc.due_given || (values.due_date || "") !== state.due_shown ? {due_given: 1} : {}),
				// 入不入库、认不到的物料新建与否按行定（11-06 按行选物料与库存），不再交整张的开关
				source: state.source || doc.source || "web", ...p.trade.payment_values(state, values),
				department: p.department.value(values), lines};
		};
		const label_lines = () => state.lines.forEach((line, i) => {
			// Preserve the framework's collapse indicator/listeners while changing text.
			line.section.head.contents().filter((_, node) => node.nodeType === Node.TEXT_NODE).first().replaceWith(document.createTextNode(`${__("Item")} ${i + 1} `));
		});
		state.add_line = async (values = {}, collapse_previous = true) => {
			if (collapse_previous) state.lines.forEach(line => line.section.collapse(true));
			const wrapper = $("<div>").appendTo(form.fields_dict.lines.$wrapper);
			const outer = p.layout(wrapper, [u.section(`${__("Item")} ${state.lines.length + 1}`, {collapsible: 1}), u.field("item", "Item", "HTML")]);
			// Native spacing utilities prevent nested business sections from consuming
			// three sets of gutters on a phone; controls keep their upstream geometry.
			outer.sections[0].wrapper.addClass("px-0");
			outer.sections[0].columns.forEach(column => column.wrapper.addClass("px-0"));
			const line = {wrapper, section: outer.sections[0], ready: false};
			line.form = p.layout(outer.fields_dict.item.$wrapper, u.line_fields(state, line, changes));
			line.units = () => p.trade.bind_units(line.form, {active: () => Number(line.form.get_value("stock_in"))});
			line.choice = p.bind_entry_choice(line.form, {kind: "product", context: "purchase", reference: "product", title: "description", editable,
				company: () => doc.company || frappe.boot.pearnly_company,
				on_select: async item => {
					await line.form.set_values({description: item.product_name, code: item.code, barcode: item.barcode,
					unit: item.base_unit || item.unit, unit_price: Number(line.form.get_value("unit_price")) || item.default_cost || 0,
					vat_rate: item.vat_applicable ? defaults.settings.default_vat_rate : 0,
					// Express 的非库存品（运费、服务费类主档）默认只记账（同服务端预选 `line_rules`）
					...(item.express_code && !item.express_stock ? {stock_in: 0} : {})});
					await line.units();
					// 仓与库位跟单头，选商品不改（商品的建议库位只在属于这个仓的清单时由服务端补，多仓闭环 P1）
				}, on_clear: () => line.form.set_values({code: "", barcode: ""})});
			line.form.sections.forEach(section => section.wrapper.addClass("px-0"));
			line.form.sections.forEach(section => section.columns.forEach(column => column.wrapper.addClass("px-0 px-sm-3")));
			line.form.sections[0].body.addClass("mt-0 pt-0");
			state.lines.push(line);
			// 类型「费用」的单：新明细默认只记账（10-24 验收：默认货物，提交时又要选仓库、对存货）；带来的行照它自己的类型（识别预选、已存的单）
			const item_type = values.item_type || (form.get_value("doc_kind") === "expense" ? "service" : "goods");
			await line.form.set_values({qty: 1, unit_price: 0, vat_rate: defaults.settings.default_vat_rate, wht_rate: 0,
				...values, warehouse: values.warehouse || p.place.next(state.lines.at(-2)?.form.get_value("warehouse"), state.default_warehouse),
				stock_in: item_type === "goods" ? 1 : 0});
			line.form.sections.filter(section => section.df.collapsed).forEach(section => section.collapse(true));
			await line.choice.show();
			if (editable && values.pick_item && values.description) {line.asked = 1; await line.choice.ask({optional: !Number(line.form.get_value("stock_in"))});}
			line.ready = true; if (editable) void line.units(); line.section.collapse(false); changes();
			return line;
		};
		state.remove_line = line => {
			++state.revision;
			line.wrapper.remove(); state.lines = state.lines.filter(item => item !== line); label_lines(); changes();
			void state.follow_department?.changed();
		};
		state.set_lines = async values => {
			++state.revision;
			form.fields_dict.lines.$wrapper.empty(); state.lines = [];
			await p.place.titles(values);
			for (const row of values) await state.add_line(row, false);
			state.lines.forEach((line, i) => line.section.collapse(i > 0));
		};
		const today = frappe.datetime.get_today();
		if (!still_current() || state.disposed) return () => {state.disposed = true; cleanup_entry(); layout.destroy();};
		await form.set_values({system_no: defaults.system_no, doc_kind: "purchase_invoice",
			doc_date: today, due_date: frappe.datetime.add_days(today, defaults.settings.default_due_days || 0),
			supplier_branch_type: "none", currency: defaults.settings.base_currency || "THB", fx_rate: 1,
			has_vat: 1, price_mode: "exclusive", is_paid: 1, update_stock: 1, auto_create_product: 1,
			payment_method: "cash", discount_total: 0, rounding: 0, amount_override: 0, source: "web",
			...Object.fromEntries(Object.entries(doc).filter(([key]) => key !== "lines")), stock_posted_at: p.datetime_text(doc.stock_posted_at),
			// 部门：已存的单（草稿、修改原单）照单上的，新单预填建议值
			department: doc.department ?? (doc.name || !editable ? "" : place.department),
			outstanding: Number(doc.net_payable || 0) - Number(doc.paid_amount || 0)});
		const due_opened = state.due_shown = lost?.kept.due_shown ?? (form.get_value("due_date") || "");
		await state.party_choice.show();
		// 改成「费用」时，还没选物料的入库行一并改成只记账
		form.fields_dict.doc_kind.df.onchange = () => {
			if (form.get_value("doc_kind") !== "expense") return;
			for (const line of state.lines) {
				if (line.form.get_value("stock_in") && !line.form.get_value("product")) void line.form.set_value("stock_in", 0);
			}
		};
		// 批量编辑（11-06 按行选物料与库存）：每行入库与仓库，原生 Dialog + Table
		state.bulk_edit = () => p.trade.bulk_lines({stock_label: __("trade.groupIn"), single: state.single_warehouse,
			lines: state.lines.filter(line => line.form.get_value("description") || line.form.get_value("product")).map(line => ({
				label: line.form.get_value("description") || "", stock: line.form.get_value("stock_in"),
				warehouse: line.form.get_value("warehouse"),
				set: values => line.form.set_values({stock_in: values.stock, warehouse: values.warehouse})}))});
		if (editable && !doc.name && (lost ? lost.followed : doc.department === undefined)) state.follow_department = p.department.follow(form, "purchase", {company: doc.company,
			department: place.department, from: place.warehouse, ...lost?.followed, warehouse: () => state.lines.find(line =>
				Number(line.form.get_value("stock_in")) && line.form.get_value("warehouse"))?.form.get_value("warehouse")});
		p.trade.require_blank(form, doc); // LINE 卡「编辑」打开：读不懂的数空着、必须填（主会话 11-19）
		await p.trade.ask_payment(form, state, lost ? lost.kept.payment_ask : doc.payment_ask); // 待提交记录打开、付款还没人定过的（用户 12-23）
		if (lost?.doc.payment_choice) await form.set_values({payment_choice: lost.doc.payment_choice, payment_method: lost.doc.payment_method});
		if (lost && state.ocr_review) form.set_df_property("printed_total", "hidden", 0);
		await state.set_lines(doc.lines?.length ? doc.lines : [{}]);
		form.sections.filter(section => section.df.collapsed).forEach(section => section.collapse(true));
		let attachment_list;
		const gallery = form.fields_dict.gallery;
		// Supply the native gallery's documented form context with the pending/posted
		// evidence collection. The gallery itself remains upstream, including thumbnails.
		gallery.frm = {doc: {__islocal: false}, get_files: () => state.attachments.map(row => ({...row, name: row.file})),
			attachments: {get_file_url: row => row.file_url, can_delete_attachment: () => false}, has_perm: () => false};
		const preview = u.document_viewer(form.fields_dict.document_preview.$wrapper);
		const show_preview = row => {
			state.preview_file = row?.file;
			void preview.show(row);
		};
		gallery.open_lightbox = (images, index) => show_preview(state.attachments.find(row => row.file === images[index]?.name));
		const refresh_files = async () => {
			if (state.disposed) return;
			await gallery.refresh_input();
			gallery.$gallery.find("a.attachment-gallery-file").on("click.purchase", event => {
				event.preventDefault();
				show_preview(state.attachments.find(row => row.file_url === event.currentTarget.getAttribute("href")));
			});
			show_preview(state.attachments.find(row => row.file === state.preview_file) || state.attachments[0]);
			gallery.$wrapper.toggle(state.attachments.length > 1 || state.attachments.some(row => !frappe.utils.is_image_file(row.file_name || row.file_url)));
			attachment_list?.destroy();
			if (!state.attachments.length) {form.fields_dict.attachment_list.$wrapper.empty(); return;}
			attachment_list = p.list({page, container: form.fields_dict.attachment_list.$wrapper, compact_columns: true,
				// 这是表单里的附件行（每行自带预览/删除），不是可以批量操作的集合列表 —— 明确关掉勾选框。
				selectable: false,
				doctype: "File", load: async () => ({items: state.attachments.map(row => ({...row, name: row.file})), total: state.attachments.length}),
				on_open: row => show_preview(row),
				columns: [{fieldname: "file_name", label: __("File Name"), width: 150, min_width: 100},
					{fieldname: "kind", label: __("Attachment Type"), width: 80, min_width: 56, format: u.label}],
				row_actions: row => !state.can_write || doc.status === "void" || row.generated || row.intake || amended_from ? [] : [{id: "delete", label: __("Delete"),
					action: () => frappe.confirm(__("Are you sure you want to delete the attachment?"), async () => {
						if (doc.name) await u.call("api_remove_purchase_attachment", {name: doc.name, file: row.file}, true);
						else await p.drop_upload(row.file);
						// 删掉的是附件，给的是官方那声 `delete`（不是"保存成功"那声）。
						frappe.utils.play_sound("delete");
						state.attachments = state.attachments.filter(item => item.file !== row.file);
						draft?.refresh();  // 填回来还没交的那份也跟着去掉
						await refresh_files();
					})}],
			});
			const drawn = attachment_list; // 连着重画时，等的这会儿 `attachment_list` 可能已换成还没画好的下一份
			await drawn.ready;
			// The evidence collection is already loaded in full; no page-size chooser.
			drawn.$paging_area?.hide();
		};
		state.upload = () => u.upload_evidence(state, refresh_files);
		const act = async callback => {
			if (state.busy) return;
			state.busy = true; state.sync_entry();
			try { await callback(); } finally { state.busy = false; if (!state.disposed) state.sync_entry(); }
		};
		if (editable) {
			page.set_primary_action(__("Submit"), () => state.can_submit() && act(async () => {
				if (!(await state.ask_vat())) return;
				await state.party_choice.sync();
				for (const line of state.lines) await line.choice.sync();
				await state.follow_department?.settled();
				const values = state.values(); if (!values) return;
				values.lines = u.clean_lines(values.lines);
				// 按台管理的商品：入库的进货逐行登记车辆（`p.serials`；取消就不提交）
				if (Number(values.update_stock ?? 1) && !(await p.serials.collect(
					values.lines.filter(row => (row.item_type || "goods") === "goods"), {mode: "register"}))) return;
				if (state.ocr_hash) values.image_sha256 = state.ocr_hash;
				// LINE 那张源文件由服务端按卡片补上，这里只交用户另加的附件。
				values.attachments = state.attachments.filter(row => !row.intake && (!amended_from || !(doc.attachments || []).some(old => old.file === row.file)));
				// 写进 Express 缺人要定的（同期账套、费用科目、同税号几个档…）提交前就问；关掉就不提交
				if (!(await p.express_preflight("Purchase Document", {...values, company: doc.company || undefined}, amended_from || doc.name,
					state.attachments[0]?.file_url))) return;
				// 填的这会儿原单可能刚写进账本：提交前再问一次（点「修订」时确认过、没变的不再问）
				const ledger_voided = amended_from ? await p.ledger_confirm("Purchase Document", amended_from,
					{confirmed: u.ledger_voided?.[amended_from]}) : "";
				if (ledger_voided === null) return;
				const result = intake ? await p.call("pearnly_erp_portal.integrations.api.api_submit_line_intake", {name: intake, payload: values}, "POST")
					: await u.call("api_post_purchase", {payload: values, request_id: state.request_id,
					name: amended_from ? undefined : doc.name, amended_from, ledger_voided: ledger_voided || undefined}, true);
				draft?.clear();
				p.success(__("Submitted")); await go(result.name);
			}));
			state.recognise = () => act(async () => {
				state.ocr_failed = false;
				// 白底 + 官方转圈 + 按页进度 + 已用秒数（用户 2026-09-30「白屏加动画」「按页分进度，不要按份」）：
				// 带一个随机进度号发起，识别每读完一页服务端记一次，等候期间按这个号问（`recognition.progress`）。
				const progress_key = frappe.utils.get_random(24);
				let latest = {}; // 后台识别的进度：`p.trade.recognise` 问到就更新，等候层直接读
				const waiting = p.waiting(state.page, __("Recognizing..."), {elapsed: true,
					pages: async () => latest});
				try {
					const result = await p.trade.recognise(u.api, "api_recognise_purchase", {attachments: state.attachments.filter(row => !row.generated), document_name: doc.name, progress_key}, now => {latest = now;});
					if (!still_current() || state.disposed) return;
					const allowed = Object.keys(form.fields_dict).filter(key => !form.fields_dict[key].df.read_only
						&& !["HTML", "Button", "Section Break", "Column Break", "Tab Break"].includes(form.fields_dict[key].df.fieldtype));
					await p.trade.forget_printed(form, state, result, doc.name || amended_from);
					await form.set_values(Object.fromEntries(Object.entries(result).filter(([key]) => allowed.includes(key) && !p.trade.keeps_payment(key, doc.name || amended_from))));
					// 抄到了但服务端判为不合理的到期日（没有 printed_due）：照样显示，人没改过就不算给了的
					state.due_shown = result.due_date && !result.printed_due ? form.get_value("due_date") || "" : due_opened;
					p.trade.require_blank(form, result); // 读不懂的数空着、必须填（主会话 11-19）
					await p.trade.ask_payment(form, state, doc.name || amended_from ? "" : result.payment_ask); // 草稿、「修改」照单上原来选的
					await form.set_value("supplier", "");
					await state.party_choice.show();
					const several = Boolean(result.party_several);
					state.printed_tax = result.supplier_tax_id || ""; // 同上（写账那一侧的规则是 `choices.kept_tax`）
					state.source = result.source;
					state.ocr_hash = result.image_sha256;
					state.ocr_review = result.ocr_review; // 识别标记随提交带上；票面合计（上面已填）此后显示
					state.slip_vat = result.slip_vat || null; // 抵不抵：记过答案的已算好；没记过的下面弹一次，提交时服务端按勾选定
					form.set_df_property("printed_total", "hidden", 0);
					if (result.lines) await state.set_lines(result.lines);
					state.ocr_complete = true;
					// 同一文件里还有别的单据：这一页填第一张；其余几张服务端另建了待提交记录（同 LINE 各出一张卡）。
					// 第 2 张起服务端已各建一条待提交记录：说一共几张、另建了几张，列出链接
					p.trade.more_records("pearnly-purchase", result.additional_records);
					p.trade.mark_unsettled(form, result); // 识别定不下来的格框出来（改了就去掉）
					changes(); state.sync_entry();
					layout.navigate("information");
					waiting.done(); // 弹题前先撤掉等候层：人要看着票面答
					await state.ask_vat();
					await state.party_choice.require(several, result.supplier_tax_id); // 同税号几个供应商档：供应商栏留空聚焦
				} catch (error) { globalThis.pearnlyCaught?.(error, "purchase-form");
					state.ocr_failed = true;
					// frappe.call already presents server failures in the native message dialog.
					if (!error?._server_messages && !error?.responseJSON) console.error(error);
				}
				finally {waiting.done();}
			});
			state.merge = async () => {
				const rows = u.clean_lines(state.values(true).lines); if (rows.length < 2 && !state.split_lines) return;
				if (state.split_lines) {await state.set_lines(state.split_lines); state.split_lines = null;}
				else {
					state.split_lines = structuredClone(rows);
					const first = rows[0], place = rows.find(row => row.warehouse)?.warehouse, total = rows.reduce((sum, row) => sum + Math.max(0, Number(row.qty) * Number(row.unit_price) - Number(row.discount || 0)), 0);
					await state.set_lines([{item_type: "goods", description: first.description, qty: 1, unit_price: Number(total.toFixed(2)),
						discount: 0, vat_rate: first.vat_rate, wht_rate: 0, category: first.category, subcategory: first.subcategory,
						...(place ? {warehouse: place} : {})}]);
				}
				changes();
			};
		} else if (doc.status === "void" && state.can_write && p.shown_unknown(doc.ledger_state, doc.ledger_reason)) {
			// 作废前就结果不明的：电脑不再核它，人在 Express 核对后在同一个弹窗里记下（12-24；原来作废后没有入口）
			// entry: Express
			page.add_inner_button(doc.ledger_target === "mrerp" ? __("MR.ERP") : __("Express"), () => p.express("Purchase Document", doc.name, reload, state.attachments[0]?.file_url));
		} else if (doc.status === "submitted" && state.can_write) {
			if (doc.ledger_state)
				// 按钮名跟单据记的账本（MR.ERP 公司的单写进 MR.ERP；用户 11-16 定沿用现成「MR.ERP」词条）
				// entry: Express
				page.add_inner_button(doc.ledger_target === "mrerp" ? __("MR.ERP") : __("Express"), () => p.express("Purchase Document", doc.name, reload, state.attachments[0]?.file_url));
			// 付清之后不再给付款入口（用户 2026-09-23：「已付不可更改」）。
			if (doc.payment_status !== "paid") page.set_primary_action(__("Payment"), () => u.payment(doc, reload));
			page.add_menu_item(__("Amend"), async () => {
				const confirmed = await p.ledger_confirm("Purchase Document", doc.name);
				if (confirmed === null || !still_current()) return;
				u.ledger_voided = {[doc.name]: confirmed};  // 修订页提交时带上；直接打开修订页的提交时再问
				await go("amend", doc.name);
			});
			// 作废动作、确认框标题、完成提示与状态同一个词（用户 11-28「统一已作废」，沿用 POS 的 trade.void / trade.state.void）；
			// 确认框里关掉对话框的那颗按钮是框架自己的，不动
			page.add_menu_item(__("trade.void"), async () => {
				const ledger_voided = await p.ledger_confirm("Purchase Document", doc.name);
				if (ledger_voided === null || !still_current()) return;
				p.dialog(__("trade.void"), [u.field("reason", "trade.voidReason", "Small Text", {reqd: 1})],
					__("Confirm"), async (values, dialog) => {
						await u.call("api_cancel_purchase", {name: doc.name, ...values, ledger_voided}, true);
						dialog.hide(); p.success(__("trade.state.void"), "cancel"); await reload();
					});
			});
			for (const kind of ["substitute_receipt", ...(Number(doc.wht_amount) > 0 ? ["wht_cert"] : [])]) {
				page.add_menu_item(u.label(kind), () => act(async () => { // entry: substitute_receipt, wht_cert
					const file = await u.call("api_purchase_voucher", {name: doc.name, kind}, true);
					if (!state.attachments.some(row => row.file === file.file)) state.attachments.push({...file, kind, generated: 1,
						file_name: decodeURIComponent(file.file_url.split("/").pop())});
					state.preview_file = file.file; await refresh_files();
				}));
			}
		}
		// 入了库的采购单能打印成收货单（同入库单的版面，岳父样板 1:1；作废单带「已作废」水印）
		if (doc.name && doc.stock_posted_at && ["submitted", "void"].includes(doc.status))
			page.add_menu_item(__("Print"), () => p.trade.print("Purchase Document", doc.name, "Pearnly Purchase Goods Receipt"));
		await refresh_files();
		if (state.intake) p.trade.mark_unsettled(form, doc); // LINE / CC 收的票在网页打开：识别拿不准的格同样框出来
		state.ready = true; state.sync_entry();
		if (editable && !doc.name && !amended_from && draft) {
			state.draft = draft;
			state.pack = () => (state.disposed ? null : p.form_draft.pack(state, here, "stock_in"));
			if (lost) { draft.hold(state.pack()); draft.follow(state.pack); }  // 填回来还没交、又被回收的，下次接着填
		}
		if (editable) changes();
		// LINE 卡片「编辑」打开、同税号几个对方档还没选（服务端 `intake.open_for_edit` 的 `party_several`）：栏留空聚焦
		if (editable) await state.ask_vat();
		if (editable && doc.party_several && !(lost && form.get_value("supplier"))) await state.party_choice.require(true, doc.supplier_tax_id);  // 填回来的已选好就不再留空
		return () => {state.disposed = true; cleanup_entry(); preview.destroy(); layout.destroy(); attachment_list?.destroy();};
	};
	u.payment = (doc, reload) => {
		// 与销售同一套弹窗（用户 2026-09-23）：只问这次付多少、什么方式、哪天（+备注）。
		// 不再给「未付 / 已付款」下拉 —— 那个下拉会挡在「提交」上面、也可能静默改状态。
		// 采购这边金额是**这次付出去的钱**（会累加进付款流水），默认值给还欠的数。
		const f = u.field, due = Number(doc.net_payable) - Number(doc.paid_amount), request_id = frappe.utils.get_random(32);
		p.dialog(__("Payment"), [
			f("amount", "Paid Amount", "Currency", {reqd: 1, default: due,
				description: `${__("Outstanding Amount")} ${p.money(due, doc.currency)}`, description_inline: 1}),  // 对照的数，留在下方
			f("method", "Mode of Payment", "Select", {options: u.options(["cash", "transfer", "promptpay", "bank", "cheque", "other"]), default: "cash"}),
			f("date", "Posting Date", "Date", {default: frappe.datetime.get_today(), reqd: 1}), f("note", "Remarks", "Small Text"),
		], __("Submit"), async (values, dialog) => {
			await u.call("api_purchase_payment", {name: doc.name, payload: {...values, request_id}}, true);
			dialog.hide();
			// 主按动作要有回音：提示 + 提示音（与其他页面同一套 `p.success`）。
			// 采购这边金额是**这次付出去的钱**（会累加进付款流水），与销售那边口径不同。
			p.success(__("Paid {0}", [p.money(values.amount)]));
			await reload();
		});
	};
})();
