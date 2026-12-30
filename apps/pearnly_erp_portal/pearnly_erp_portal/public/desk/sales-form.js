/* Page-level sales form. All controls, upload, gallery and item sections are native. */
(() => {
	const p = frappe.pearnly, u = p.sales_ui;
	u.editor = async ({page, doc, defaults, editable, intake, still_current, reload, go, draft, lost, here}) => {
		// `intake`：从 LINE 卡片进来、已经识别完 —— 不再问「上传识别 / 手动录入」，直接显示字段。
		const state = {page, doc, defaults, editable, intake, can_write: frappe.model.can_write("ERP Sales Document"),
			// 票面读出的买方税号 / 分店（LINE 卡片打开时随单据带来，网页识别时更新）：提交时服务端按它认客户
			ocr_buyer: doc.buyer_tax_id ? {buyer_tax_id: doc.buyer_tax_id, buyer_branch_no: doc.buyer_branch_no || ""} : {},
			attachments: (doc.attachments || []).map(row => ({...row})), request_id: frappe.utils.get_random(32),
			form: null, lines: [], ready: false, busy: false, disposed: false, revision: 0};
		const changes = frappe.utils.debounce(async () => {
			if (!state.ready || !editable || state.disposed) return;
			const form = state.form, values = state.values(true);
			const revision = ++state.revision;
			const rows = state.lines.filter(line => line.form.get_value("description") || line.form.get_value("product"));
			const lines = u.clean_lines(values.lines);
			u.set(form, "merge_lines", {hidden: lines.length < 2 && !state.split_lines, label: state.split_lines ? __("Split") : __("Merge Items")});
			if (!lines.length) {await form.set_values({subtotal: 0, discount_total: 0, vat_amount: 0, grand_total: 0}); return;}
			if (lines.some(row => !(Number(row.qty) > 0))) return;
			const result = await u.call("api_sales_amounts", {payload: {...values, lines}}, true);
			if (!still_current() || state.disposed || revision !== state.revision) return;
			for (let i = 0; i < lines.length; i++) {
				await rows[i].form.set_values({line_total: result.lines[i].line_total});
			}
			await form.set_values(Object.fromEntries(["subtotal", "discount_total", "vat_amount", "grand_total"]
				.map(key => [key, result[key]])));
		}, 400);
		// 仓库按行（11-19）：第一行用建议仓（单上带着的仓 → 唯一仓 → 空 = 必须选），新行跟上一行；只有一个仓的公司明细不出仓库栏。
		// 单上带着的仓：LINE 卡片「编辑」打开时是 LINE 里问的那一个（一张票问一次，`integrations/intake.py::_place`），已存的单是它的默认仓
		const place = await p.place.defaults("sales", {company: doc.company, context: doc.warehouse});
		if (!still_current()) return () => {state.disposed = true;};
		state.single_warehouse = place.single;
		state.default_warehouse = editable ? place.warehouse : "";
		state.departments = place.departments;
		await p.department.title(doc.department);
		if (!still_current()) return () => {state.disposed = true;};
		state.form = p.layout(page.main, u.fields(state, changes));
		const form = state.form;
		state.party_choice = p.bind_entry_choice(form, {kind: "customer", context: "sales", reference: "customer", title: "buyer_name", editable,
			company: () => doc.company || frappe.boot.pearnly_company,
			on_select: row => form.set_values({party_type: row.party_type, address: row.address}),
			on_clear: () => form.set_values({party_type: "anonymous", address: ""})});
		const layout = u.continuous_layout(form, page);
		const cleanup_entry = u.entry_method(state, layout);
		// 拍照时页面被系统回收、重载后填回的（`p.photo_draft`）：表单的值在 `doc` 里，其余照放回；请求号沿用，万一其实交成了，再交认得出
		if (lost) Object.assign(state, lost.kept);
		state.sync_entry();
		state.values = (ignore_errors = false) => {
			const values = form.get_values(ignore_errors, !ignore_errors); if (!values) return null;
			const lines = [];
			for (const line of state.lines) {
				if (!line.form.get_value("description") && !line.form.get_value("product")) continue;
				const row = line.form.get_values(ignore_errors, !ignore_errors);
				if (!row) {line.section.collapse(false); layout.navigate("items"); return null;}
				lines.push(line.asked && row.product ? {...row, item_chosen: 1} : row);   // 没定的行，人这次选的（服务端 `line_memory.CHOSEN`）
			}
			// 内部来源与留底字段留在契约里，不作为商家可见的开关。
			return {...Object.fromEntries(["source", "source_file", "image_sha256", "ocr_review"]
				.filter(key => doc[key] !== undefined).map(key => [key, doc[key]])),
				...(state.ocr_review ? {ocr_review: state.ocr_review} : {}),
				source: state.source || doc.source || "web", ...state.ocr_buyer, ...p.trade.payment_values(state, values),
				department: p.department.value(values), lines};
		};
		const label_lines = () => state.lines.forEach((line, i) => {
			// Preserve the framework's collapse indicator/listeners while changing text.
			line.section.head.contents().filter((_, node) => node.nodeType === Node.TEXT_NODE).first()
				.replaceWith(document.createTextNode(`${__("Item")} ${i + 1} `));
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
			line.units = () => p.trade.bind_units(line.form, {active: () => Number(line.form.get_value("stock_out"))});
			line.choice = p.bind_entry_choice(line.form, {kind: "product", context: "sales", reference: "product", title: "description", editable,
				company: () => doc.company || frappe.boot.pearnly_company,
				on_select: async item => {
					// 单价只补空：识别读出 / 已填的单价不被商品默认价盖掉
					await line.form.set_values({description: item.product_name, unit: item.base_unit || item.unit,
					unit_price: Number(line.form.get_value("unit_price")) || (item.price_set ? item.unit_price : 0),
					vat_applicable: item.vat_applicable ? 1 : 0,
					// Express 的非库存品（运费、服务费类主档）默认只记账（同服务端预选 `line_rules`）
					...(item.express_code && !item.express_stock ? {stock_out: 0} : {})});
					await line.units();
					// 仓与库位跟单头，选商品不改（商品的建议库位只在属于这个仓的清单时由服务端补，多仓闭环 P1）
				}, on_clear: () => Promise.resolve()});
			line.form.sections.forEach(section => section.wrapper.addClass("px-0"));
			line.form.sections.forEach(section => section.columns.forEach(column => column.wrapper.addClass("px-0 px-sm-3")));
			line.form.sections[0].body.addClass("mt-0 pt-0");
			state.lines.push(line);
			// 出不出库：带来的行照它自己的类型（识别预选、已存的单），新行默认出库（11-06 按行选物料与库存）
			await line.form.set_values({qty: 1, unit_price: 0, discount: 0, vat_applicable: 1,
				...values, warehouse: values.warehouse || p.place.next(state.lines.at(-2)?.form.get_value("warehouse"), state.default_warehouse),
				stock_out: (values.item_type || "goods") === "goods" ? 1 : 0});
			line.form.sections.filter(section => section.df.collapsed).forEach(section => section.collapse(true));
			await line.choice.show();
			if (editable && values.pick_item && values.description) {line.asked = 1; await line.choice.ask({optional: !Number(line.form.get_value("stock_out"))});}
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
		if (!still_current() || state.disposed) return () => {state.disposed = true; cleanup_entry(); layout.destroy();};
		// 「已付款」不是单据上存的字段：新单默认已付（现金、今天）；存过的单按收款状态（收清才算，部分收款保存时照原实收）。
		// 11-15 真机：取消已付款提交后，详情仍照新单默认画成已付、收款方式空着的下拉显示成第一项「现金」；未付草稿再打开保存会被当成已付
		// 还没存、但带着付款状态打开的（LINE 卡「编辑」、网页多票另建）：照带来的，不套新单默认（12-22 真机：LINE 选「未付」，
		// 编辑页勾着「已付款」，直接提交会把未收款记成已收）
		const paid = doc.name ? (doc.payment_status === "paid" ? 1 : 0) : Number(doc.is_paid ?? 1) ? 1 : 0;
		await form.set_values({system_no: defaults.system_no, doc_kind: "receipt", doc_date: frappe.datetime.get_today(),
			party_type: "person", has_vat: 1, price_includes_vat: 0, vat_rate: defaults.default_vat_rate || 7,
			...(doc.name ? {} : {payment_method: "cash", payment_date: frappe.datetime.get_today()}), header_discount: 0,
			source: "web", ...Object.fromEntries(Object.entries(doc).filter(([key]) => key !== "lines")), is_paid: paid,
			// 带着「未付」打开的没有收款方式：人改勾「已付款」时从新单默认的现金开始，不留空
			...(doc.name ? {} : {payment_method: doc.payment_method || "cash"}),
			// 部门：已存的单照单上的，新单预填建议值
			department: doc.department ?? (doc.name || !editable ? "" : place.department),
			stock_posted_at: p.datetime_text(doc.stock_posted_at)});
		await state.party_choice.show();
		if (editable && !doc.name && (lost ? lost.followed : doc.department === undefined)) state.follow_department = p.department.follow(form, "sales", {company: doc.company,
			department: place.department, from: place.warehouse, ...lost?.followed, warehouse: () => state.lines.find(line =>
				Number(line.form.get_value("stock_out")) && line.form.get_value("warehouse"))?.form.get_value("warehouse")});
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
			gallery.$gallery.find("a.attachment-gallery-file").on("click.sales", event => {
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
				row_actions: row => !state.can_write || doc.status === "void" || row.intake ? [] : [{id: "delete", label: __("Delete"),
					action: () => frappe.confirm(__("Are you sure you want to delete the attachment?"), async () => {
						if (doc.name) await u.call("api_remove_sale_attachment", {name: doc.name, file: row.file}, true);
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
				await state.party_choice.sync();
				for (const line of state.lines) await line.choice.sync();
				await state.follow_department?.settled();
				const values = state.values(); if (!values) return;
				values.lines = u.clean_lines(values.lines);
				// 按台管理的商品：出库的销售单（收据）逐行选在库的台（`p.serials`；取消就不提交）
				// 选台只出这一行的仓在库的台（G17）
				if ((values.doc_kind || doc.doc_kind) === "receipt" && !(await p.serials.collect(
					values.lines.filter(row => (row.item_type || "goods") === "goods"), {mode: "pick"}))) return;
				if (state.ocr_hash) values.image_sha256 = state.ocr_hash;
				// LINE 那张源文件由服务端按卡片补上，这里只交用户另加的附件。
				values.attachments = state.attachments.filter(row => !row.intake);
				// 写进 Express 缺人要定的（同期账套、费用科目、同税号几个档…）提交前就问；关掉就不提交
				if (!(await p.express_preflight("ERP Sales Document", {...values, company: doc.company || undefined}, doc.name,
					state.attachments[0]?.file_url))) return;
				const result = intake ? await p.call("pearnly_erp_portal.integrations.api.api_submit_line_intake", {name: intake, payload: values}, "POST")
					: await u.call("api_post_sale", {payload: values, request_id: state.request_id, name: doc.name || undefined}, true);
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
					const result = await p.trade.recognise(u.api, "api_recognise_sales", {attachments: state.attachments, document_name: doc.name, progress_key}, now => {latest = now;});
					if (!still_current() || state.disposed) return;
					const allowed = Object.keys(form.fields_dict).filter(key => !form.fields_dict[key].df.read_only
						&& !["HTML", "Button", "Section Break", "Column Break", "Tab Break", "Table"].includes(form.fields_dict[key].df.fieldtype));
					await p.trade.forget_printed(form, state, result, doc.name);
					await form.set_values(Object.fromEntries(Object.entries(result).filter(([key]) => allowed.includes(key) && !p.trade.keeps_payment(key, doc.name))));
					p.trade.require_blank(form, result); // 读不懂的数空着、必须填（主会话 11-19）
					await p.trade.ask_payment(form, state, doc.name ? "" : result.payment_ask); // 草稿照单上原来选的
					// 客户按读出的买方税号由服务端预选（认不出就空着给人选）；税号 / 分店随提交带上，提交时再按它认或记进新客户
					await form.set_value("customer", result.customer || "");
					await state.party_choice.show();
					state.ocr_buyer = {buyer_tax_id: result.buyer_tax_id || "", buyer_branch_no: result.buyer_branch_no || ""};
					state.party_several = Boolean(result.party_several);
					state.source = result.source;
					state.ocr_hash = result.image_sha256;
					state.ocr_review = result.ocr_review; // 识别标记随提交带上；票面合计（上面已填）此后显示
					form.set_df_property("printed_total", "hidden", 0);
					if (result.lines) await state.set_lines(result.lines);
					state.ocr_complete = true;
					// 同一文件里还有别的单据：这一页填第一张；其余几张服务端另建了待提交记录（同 LINE 各出一张卡）。
					// 第 2 张起服务端已各建一条待提交记录：说一共几张、另建了几张，列出链接
					p.trade.more_records("pearnly-sales", result.additional_records);
					p.trade.mark_unsettled(form, result); // 识别定不下来的格框出来（改了就去掉）
					changes(); state.sync_entry();
					layout.navigate("information");
					await state.party_choice.require(state.party_several, result.buyer_tax_id); // 同税号几个客户档：客户栏留空聚焦
				} catch (error) { globalThis.pearnlyCaught?.(error, "sales-form");
					state.ocr_failed = true;
					// frappe.call already presents server failures in the native message dialog.
					if (!error?._server_messages && !error?.responseJSON) console.error(error);
				}
				finally {waiting.done();}
			});
			// 批量编辑（11-06 按行选物料与库存）：每行出库与仓库，原生 Dialog + Table
			state.bulk_edit = () => p.trade.bulk_lines({stock_label: __("trade.groupOut"), single: state.single_warehouse,
				lines: state.lines.filter(line => line.form.get_value("description") || line.form.get_value("product")).map(line => ({
					label: line.form.get_value("description") || "", stock: line.form.get_value("stock_out"),
					warehouse: line.form.get_value("warehouse"),
					set: values => line.form.set_values({stock_out: values.stock, warehouse: values.warehouse})}))});
			state.merge = async () => {
				const rows = u.clean_lines(state.values(true).lines); if (rows.length < 2 && !state.split_lines) return;
				if (state.split_lines) {await state.set_lines(state.split_lines); state.split_lines = null;}
				else {
					state.split_lines = structuredClone(rows);
					const first = rows[0], place = rows.find(row => row.warehouse)?.warehouse, total = rows.reduce((sum, row) => sum + Math.max(0, Number(row.qty) * Number(row.unit_price) - Number(row.discount || 0)), 0);
					await state.set_lines([{description: first.description, qty: 1, unit_price: Number(total.toFixed(2)),
						discount: 0, vat_applicable: first.vat_applicable, ...(place ? {warehouse: place} : {})}]);
				}
				changes();
			};
		} else if (doc.status === "void" && state.can_write && p.shown_unknown(doc.ledger_state, doc.ledger_reason)) {
			// 作废前就结果不明的：电脑不再核它，人在 Express 核对后在同一个弹窗里记下（12-24；原来作废后没有入口）
			// entry: Express
			page.add_inner_button(doc.ledger_target === "mrerp" ? __("MR.ERP") : __("Express"), () => p.express("ERP Sales Document", doc.name, reload, state.attachments[0]?.file_url));
		} else if (doc.status === "submitted" && state.can_write) {
			if (doc.ledger_state)
				// 按钮名跟单据记的账本（MR.ERP 公司的单写进 MR.ERP；用户 11-16 定沿用现成「MR.ERP」词条）
				// entry: Express
				page.add_inner_button(doc.ledger_target === "mrerp" ? __("MR.ERP") : __("Express"), () => p.express("ERP Sales Document", doc.name, reload, state.attachments[0]?.file_url));
			// 收满之后不再给收款入口（用户 2026-09-23：「已收不可更改」）。
			if (doc.doc_kind === "receipt" && doc.payment_status !== "paid")
				page.set_primary_action(__("Collection"), () => u.payment(doc, reload));
			// 作废动作、确认框标题、完成提示与状态同一个词（用户 11-28「统一已作废」，沿用 POS 的 trade.void / trade.state.void）；
			// 确认框里关掉对话框的那颗按钮是框架自己的，不动
			page.add_menu_item(__("trade.void"), async () => {
				const ledger_voided = await p.ledger_confirm("ERP Sales Document", doc.name);
				if (ledger_voided === null || !still_current()) return;
				p.dialog(__("trade.void"), [u.field("reason", "trade.voidReason", "Small Text", {reqd: 1})],
					__("Confirm"), async (values, dialog) => {
						await u.call("api_cancel_sale", {name: doc.name, ...values, ledger_voided}, true);
						dialog.hide(); p.success(__("trade.state.void"), "cancel"); await reload();
					});
			});
		}
		// 报价单 / 销售单打印（打印第二批）：标题按税票口径由版面定（接 Express 打送货单，没接打收据，都不印税票字样）；
		// 收银来源的单在销售记录页开的是小票查看器，按小票打。
		if (doc.name && ["submitted", "void"].includes(doc.status) && doc.source !== "pos")
			page.add_menu_item(__("Print"), () => p.trade.print("ERP Sales Document", doc.name, "Pearnly Sales Document"));
		await refresh_files();
		if (state.intake) p.trade.mark_unsettled(form, doc); // LINE / CC 收的票在网页打开：识别拿不准的格同样框出来
		state.ready = true; state.sync_entry();
		if (editable && !doc.name && draft) {
			state.draft = draft;
			state.pack = () => (state.disposed ? null : p.form_draft.pack(state, here, "stock_out"));
			if (lost) { draft.hold(state.pack()); draft.follow(state.pack); }  // 填回来还没交、又被回收的，下次接着填
		}
		if (editable) changes();
		// LINE 卡片「编辑」打开、同税号几个对方档还没选（服务端 `intake.open_for_edit` 的 `party_several`）：栏留空聚焦
		if (editable && doc.party_several && !(lost && form.get_value("customer"))) await state.party_choice.require(true, doc.buyer_tax_id);  // 填回来的已选好就不再留空
		return () => {state.disposed = true; cleanup_entry(); preview.destroy(); layout.destroy(); attachment_list?.destroy();};
	};
	u.payment = (doc, reload) => {
		// 表头口径：钱记在这张单上（`paid_amount` 是**累计已收**，不是这次追加）。
		// 所以弹窗只问三件事，不再给「未付 / 已付款」那种下拉 —— 那个下拉既会让人把
		// 已经收到的钱静默清零，又会挡在「提交」上面（见 docs/work 的 F3）。
		const f = u.field;
		p.dialog(__("Collection"), [
			f("amount", "Received Amount", "Currency", {reqd: 1, default: doc.grand_total,
				description: `${__("Grand Total")} ${p.money(doc.grand_total)}`, description_inline: 1}),  // 对照的数，留在下方
			f("method", "Collection Method", "Select", {options: u.options(["cash", "transfer", "promptpay", "other"]),
				default: doc.payment_method || "cash"}),
			f("date", "Collection Date", "Date", {default: doc.payment_date || frappe.datetime.get_today(), reqd: 1}),
			// 与采购付款弹窗同一套字段（金额/方式/日期/备注），用户 2026-09-23 口径。
			f("note", "Remarks", "Small Text", {default: doc.payment_note || ""}),
		], __("Submit"), async (values, dialog) => {
			await u.call("api_sale_payment", {name: doc.name, payload: values}, true);
			dialog.hide();
			// 主按动作要有回音：提示 + 提示音（与其他页面同一套 `p.success`）。
			// 金额说的是这张单**累计已收**（表头口径），不是这次追加的部分。
			p.success(__("Collected {0}", [p.money(values.amount)]));
			await reload();
		});
	};
})();
