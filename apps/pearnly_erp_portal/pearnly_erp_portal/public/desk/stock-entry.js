/* 入库 / 出库 / 调拨 / 物料调整（同一份代码，方向不同；调拨 = 多仓闭环 P2，同公司两仓之间，单头多一组「调入仓库 + 调入库位」；
 * 物料调整 = 岳父 11-06，号 IA，一张单正负混录，盘点差异也生成它的草稿；历史盘点生成的 AD 单也列在这一页）。
 *
 * 两条路（用户 2026-09-22 口径）：
 *   /desk/pearnly-stock-in        列表；点行 = 弹窗查看（已提交的只读）/ 提交（草稿）
 *   「新建入库单」= 弹窗：单据编号（只读，显示当前要发的号）、日期、仓库、明细、备注
 *   弹窗左下角「全屏编辑」= 官方 `QuickEntryForm` 同一颗 custom action → 二级页面
 *   /desk/pearnly-stock-in/new    二级页面：同样的字段摊成整页，明细表用原生 Grid
 *
 * **没有"保存草稿"这一步**：两级都只有一颗「提交」，提交即过账（服务端 `submit=1`，
 * 建单与过账同一事务），提交后直接回列表 —— 不停在弹窗、也不停在编辑页。
 * 老数据里留下的草稿仍然可以打开，弹窗那颗按钮同样会把它提交掉。
 *
 * 仓库是**自由填写**（Data，不再是官方的 ERP Warehouse 选择器）：服务端按名字找，
 * 找不到就建一个（`warehouses.resolve`），与"仓位"同一个口径。
 *
 * 单据号由服务端发（入库 IR / 出库 IS，类型码 + 佛历年 + 六位流水），界面上只读 ——
 * 收发存报表"关联单据"那一列显示的就是它，口径见 `numbering.contracts`。
 */
(() => {
	const p = frappe.pearnly;

	// 一个方向的整套页面（列表 / 弹窗 / 二级页）。`view`：只要它的只读查看窗（流水里点开单据，`p.stock_entry_view`）——
	// 不出提交、作废、删草稿、加附件。
	function entry_kit(page, t, direction, view = false) {
		const api = "pearnly_erp_portal.inventory.api.";
		// 页面名与注册名一致（`pearnly_stock_in.js` / `pearnly_stock_out.js` / `pearnly_stock_transfer.js`）。
		const transfer = direction === "transfer";
		const adjust = direction === "adjust";
		const root = { in: "pearnly-stock-in", out: "pearnly-stock-out", transfer: "pearnly-stock-transfer",
			adjust: "pearnly-stock-adjust" }[direction];
		const nav_label = { in: "nav.stockIn", out: "nav.stockOut", transfer: "nav.stockTransfer", adjust: "nav.stockAdjust" }[direction];
		// 问先填哪个仓时的单据类型（`warehouses.prefill`）
		const prefill_kind = transfer ? "transfer" : `stock_${direction}`;
		const SECOND = "new";
		const canWrite = !view && frappe.model.can_write("ERP Stock Entry");
		const url = (...parts) => p.subroute(root, ...parts);
		const title_new = () => t({ in: "trade.newIn", out: "trade.newOut", transfer: "trade.newTransfer",
			adjust: "trade.newAdjust" }[direction]);
		const express_label = (state, reason) => p.ledger_word(state, reason);  // 同单据页的状态词（用户 11-22）
		// 出库不填单价：旧线上出库单是按**结存成本**计价的（`contracts.issue()`），
		// 单价那一格在界面上只读、由服务端在过账时算，所以这里不给人填 —— 但**只锁那一格**，
		// 商品行本身要能加能改。
		// 物料调整的增加行可以填价（默认带当前均价），减少行那一格只读（`p.trade.lines_editor` 的 `adjust`）
		const priced = direction === "in" || adjust;
		// 弹窗点「全屏编辑」时把已填的值带进二级页面（两边在同一个闭包里，不必写进 URL）。
		let carry = null;
		let list, form, lines = null, head = null, page_files = null, department_follow = null;
		// 拍照时页面被系统回收也不丢单（`p.photo_draft`）。只管新建的：已存的草稿服务器上有
		const draft = p.photo_draft(root);
		let snapshot = null;
		const keep_draft = uploader => { if (snapshot) draft.during(uploader, snapshot); };
		const packed = (values, files, key) => ({ ...values, lines: lines ? lines.values({ check: false }) : values.lines,
			attachments: files.carry(), followed: department_follow?.state(), page_key: key });

		// 单据号的那一格：新建时把**当前要发的号**显示出来（只读预览，不占号）—— 号由系统发、
		// 不给改，但要看得见（旧系统 mrerp 的表单也是把号填进只读输入框）。
		async function doc_no_default(doc, posting_date) {
			return doc.doc_no
				|| (await p.call(api + "api_next_stock_entry_number",
					{ direction, posting_date })).doc_no;
		}

		// 字段顺序与旧线上入库/出库单据一致：单据号、日期、仓库，然后明细与说明。
		// `doc_no` 不进请求体：单据编号由服务端发，界面上只读。
		// 明细：**能录入的时候不用表格** —— 一条一段的官方控件（用户 2026-09-23："出库和入库
		// 界面添加物料那个位置不要用表格，拆出来"），见 `p.trade.lines_editor`；已提交 / 已作废
		// 的单据只是看，仍旧用只读的那张表（那是"看"，不是"加物料"）。
		// 单头两栏成行（11-01，原来六格竖成一长条）：单号 | 日期；调拨再一行左栏调出仓、右栏调入仓。
		// 明细、用途 / 备注各自一节。仓库按行（11-19，同 Express 原生）：入库 / 出库 / 物料调整的仓在明细每一行，单头不放。
		// `defaults`：建议仓与「只有一个仓」（`p.place.defaults`）。
		const entry_fields = ({ doc = {}, doc_no, editable, data, defaults = {} }) => [
			{ fieldtype: "Data", fieldname: "doc_no", label: t("trade.docNo"), read_only: 1,
				default: doc_no, description: doc.doc_no ? "" : t("stock.field.docNoAuto") },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Date", fieldname: "posting_date", label: t("trade.date"),
				default: doc.posting_date || frappe.datetime.get_today(), reqd: 1 },
			// 部门（12-22）。能改时不用 default（它走 Link 校验），建好表单后同步写进去
			...(defaults.departments || doc.department ? [{ fieldtype: "Link", options: "ERP Department",
				fieldname: "department", label: __("Department"), only_select: true, get_query: p.department.query,
				formatter: value => p.escape((value && frappe.utils.get_link_title("ERP Department", value)) || value || ""),
				...(editable ? {} : { default: doc.department || "" }) }] : []),
			// 调拨：单头调出仓 | 调入仓（同 Express 原生 RL；同一家公司的另一个仓，服务端核同公司、不同仓）。仓库用**官方原生**的
			// Link 到 `ERP Warehouse`（用户 2026-09-23："我说用官方原生，这是第四遍了"）：下拉里只列**当前公司**的仓库。
			...(transfer ? [{ fieldtype: "Section Break" },
				p.place.field({ label: t("trade.fromWarehouse"), editable, reqd: true, warehouse: doc.warehouse,
					onchange: () => { place?.changed(); void department_follow?.changed(); } }),
				{ fieldtype: "Column Break" },
				p.place.field({ label: t("trade.toWarehouse"), editable, reqd: true, warehouse: doc.to_warehouse,
					fieldname: "to_warehouse" })] : []),
			{ fieldtype: "Section Break" },
			...(editable
				// 明细的宿主（HTML 格）与"添加明细"那颗官方按钮：真正的控件由 `mount_lines` 建。
				? [{ fieldtype: "HTML", fieldname: "lines" },
					{ fieldtype: "Button", fieldname: "add_line", label: t("trade.action.addLine"),
						click: () => lines?.add() }]
				: [p.trade.lines(t, { stock: true, cost: true, readonly: true, locked_price: !priced,
					line_warehouses: !transfer && !defaults.single,
					data: doc.lines || [] }),
					...((doc.lines || []).some(row => row.photo_url || row.photo_cleared) ? [{ fieldtype: "HTML", fieldname: "line_photos" }] : [])]),
			// 用途（录制问题 #14）：入库是退库，出库是内部领用 / 报损；可以不填。调拨没有用途。
			// 只读时官方 Select 显示的是原值（other / internal_use），已提交的单改用文字框显示译文
			{ fieldtype: "Section Break" },
			...(transfer || adjust ? [] : [editable ? { fieldtype: "Select", fieldname: "purpose", label: __("stock.purpose.label"),
				options: [{ value: "", label: "" }, ...purpose_options()], default: doc.purpose || "" }
				: { fieldtype: "Data", fieldname: "purpose", label: __("stock.purpose.label"), default: purpose_label(doc.purpose) },
			{ fieldtype: "Column Break" }]),
			{ fieldtype: "Small Text", fieldname: "reason", label: t("trade.note"),
				default: doc.reason },
		].map(field => ({ ...field, read_only: editable ? 0 : 1 }))
			// 单据号永远是只读的（上面那次 map 会把它放开）。
			.map(field => (field.fieldname === "doc_no" ? { ...field, read_only: 1 } : field));

		// 按行选仓：第一行用建议仓（服务端 `warehouses.prefill`：唯一仓，多仓空着 = 必须选），新行跟上一行；
		// 只有一个仓的公司不出仓库栏。调拨的行就是单头调出仓，单头一变行跟着变（`p.place.track`）。
		let place = null;
		// 把逐条明细挂到某一处（弹窗 / 整页），并把实例记在闭包上（按钮、取值、搬家都要用）。
		// `follow`：新单的部门跟着第一条行选的仓（调拨是单头调出仓）取建议（`p.department.follow` 的起点 `{department, from}`）；已存的草稿照单上的，不给
		function mount_lines(container, rows, target, defaults = {}, department = "", follow = null) {
			head = target;
			p.place.put(head, "department", department);
			const first_place = () => (transfer ? head?.fields_dict?.warehouse?.get_value()
				: lines?.lines.map(line => line.form?.get_value("warehouse")).find(Boolean)) || "";
			department_follow = follow ? p.department.follow(head, prefill_kind, { ...follow, warehouse: first_place }) : null;
			const value = key => head?.fields_dict?.[key]?.get_value() || "";
			lines = p.trade.lines_editor(t, { cost: true, locked_price: !priced, adjust, data: rows || [],
				photo: canWrite ? `stock_${direction}` : "", on_photo_open: keep_draft,
				single: Boolean(defaults.single), on_place: () => void department_follow?.changed(),
				warehouse: () => (transfer ? value("warehouse") : (defaults.warehouse || "")),
				...(transfer ? { to_warehouse: () => value("to_warehouse") } : {}) });
			place = transfer ? p.place.track(head, () => lines.rows()) : null;
			// 调入仓那格同样不用 default（见 `p.place.put`）：草稿 / 全屏带过来的值在这里写进去
			if (transfer) p.place.put(head, "to_warehouse", head?.fields_dict?.to_warehouse?.df?.pearnly_place);
			container.empty().append(lines.host);
			const initial = (rows && rows.length) ? rows : [{ qty: 1 }];
			initial.forEach(row => lines.add(row));
			return lines;
		}

		// 按台管理的商品提交前逐行登记 / 选台（`p.serials`）：出库、调拨选这一行的仓在库的台，入库「退货」收回已售的台，
		// 其余入库登记新台
		// 物料调整：增加的行登记新台、减少的行选在库的台（主会话 11-06 审定 #3）；盘点生成的调整单不登记 / 不选台（服务端照盘点口径）
		const units = (lines_, values, way, counted) => counted ? lines_ : p.serials.collect(lines_, way === "adjust"
			? { mode: line => (Number(line.qty) < 0 ? "pick" : "register") }
			: way === "out" || way === "transfer"
			? { mode: "pick", filters: transfer ? { warehouse: values.warehouse } : {} }
			: { mode: values.purpose === "return" ? "return" : "register" });
		// 单头只交调拨的调出 / 调入仓；其余的仓在行上（单头存的默认仓由服务端取第一行的仓）
		const clean = values => ({ posting_date: values.posting_date,
			purpose: values.purpose || "", reason: values.reason,
			department: p.department.value(values),
			...(transfer ? { warehouse: values.warehouse, to_warehouse: values.to_warehouse } : {}),
			lines: p.trade.clean(values.lines) });
		const PURPOSES = { in: ["return", "other"], out: ["internal_use", "damage", "sample", "production", "other"] };
		// 这页的 `t` 只加载 `trade.` 前缀；用途的词条走原生 `__()`（键名词条同样认得）。
		const purpose_options = () => (PURPOSES[direction] || []).map(value => ({ value,
			label: __(`stock.purpose.${value}`) }));
		const purpose_label = value => (value ? __(`stock.purpose.${value}`) : "");

		// ── 附件：入库 / 出库附图片、PDF 或当场拍照（岳父 10-25，`inventory.attachments`）─────────────────────
		// 上传框是官方 FileUploader（拍照、多选），照片先压缩，传到统一原件层（`erp-originals.js`）。新建 / 草稿时选的先挂在
		// 页面上、提交时一起挂到单；已提交的单选了就挂上，只能加不能删；作废的单不再加。每张单最多 10 个（服务端同样拦）。
		const ATTACH_MAX = 10;
		const attachment_fields = can_attach => [
			{ fieldtype: "Section Break", label: __("Attachments") },
			{ fieldtype: "HTML", fieldname: "attachment_list" },
			...(can_attach ? [{ fieldtype: "Button", fieldname: "attach", label: __("Attach") }] : []),
		];
		function attachments_area(target, { name = null, status = "draft", can_attach = false } = {}) {
			let kept = [], pending = [], file_list = null;
			const live = Boolean(name) && status !== "draft";
			const render = async () => {
				file_list?.destroy?.();
				const host = target.fields_dict.attachment_list?.$wrapper;
				if (!host) return;
				const rows = [...kept.map(row => ({ ...row, kept: 1 })), ...pending];
				if (!rows.length) { host.empty(); return; }
				file_list = p.list({ page, container: host, compact_columns: true, selectable: false, doctype: "File",
					load: async () => ({ items: rows, total: rows.length }),
					// 图片就在本页看大图（另开页面在 LINE 里是空白，D-303）；PDF 照旧下载
					on_open: row => (/\.pdf$/i.test(row.file_name || "") ? window.open(row.file_url, "_blank", "noopener,noreferrer") : void p.photo_view(row.file_url)),
					columns: [{ fieldname: "file_name", label: __("File Name"), width: 260, min_width: 120 }],
					row_actions: row => (!can_attach || (row.kept && live)) ? [] : [{ id: "delete", label: __("Delete"),
						action: () => frappe.confirm(__("Are you sure you want to delete the attachment?"), async () => {
							if (row.kept) kept = await p.call(api + "api_remove_stock_entry_file", { name, file: row.name }, "POST");
							else {
								await p.drop_upload(row.name);
								pending = pending.filter(item => item.name !== row.name);
								draft.refresh();  // 填回来还没交的那份也跟着去掉，再被回收不会带回已删的
							}
							frappe.utils.play_sound("delete");
							await render();
						}) }] });
				const drawn = file_list; // 一次选几个文件会连着重画：等的这会儿 `file_list` 可能已换成还没画好的下一份
				await drawn.ready;
				drawn.$paging_area?.hide();
			};
			const on_success = async file => {
				if (!file?.name) return;
				if (live) kept = await p.call(api + "api_add_stock_entry_files", { name, files: [file.name] }, "POST");
				else if (!pending.some(row => row.name === file.name)) {
					pending.push({ name: file.name, file_url: file.file_url, file_name: file.file_name });
				}
				await render();
			};
			const pick = () => {
				if (kept.length + pending.length >= ATTACH_MAX) { frappe.msgprint(__("stock.attachmentLimit", [ATTACH_MAX])); return; }
				const uploader = new frappe.ui.FileUploader({ allow_multiple: true, allow_web_link: false, allow_google_drive: false,
					disable_file_browser: true, allow_take_photo: true, allow_toggle_private: false, make_attachments_public: false,
					allow_toggle_optimize: false, on_success,
					restrictions: { allowed_file_types: ["image/*", ".pdf"], max_file_size: frappe.boot.pearnly_upload_max_bytes } });
				if (!live) keep_draft(uploader);
				p.erp_upload_with(uploader, `stock_${direction}`, on_success, async () => {
					for (const item of uploader.uploader.files) {
						if (!item.file_obj || item.shrunk) continue;
						const smaller = await p.shrink_photo(item.file_obj);
						if (smaller !== item.file_obj) Object.assign(item, { file_obj: smaller, name: smaller.name });
						item.shrunk = true;
					}
				});
			};
			if (target.fields_dict.attach) target.fields_dict.attach.df.click = pick;
			return {
				async load() {
					if (name) kept = await p.call(api + "api_stock_entry_files", { name });
					await render();
				},
				names: () => pending.map(row => row.name),
				carry: () => pending.slice(),
				restore(rows) { pending = (rows || []).slice(); },
			};
		}

		function entry_values() {
			const values = form.get_values();
			if (!values) return null;
			// 明细不在 `get_values()` 里（它们是这一段小表单），单独取；必填没填时它会展开那一段
			// 并返回 null —— 那就别提交，让用户看到是哪一条。
			const rows = lines ? lines.values() : values.lines;
			if (rows === null) return null;
			return clean({ ...values, lines: rows });
		}

		// ── 列表 ────────────────────────────────────────────────────────────────

		function open_list() {
			// 没选中行时右上角还是原来那颗"新建入库/出库"（打开快捷弹窗）。
			// 只在**列表那一级**挂这颗主按钮：列表的异步刷新可能在我们已经切进二级页面（新建）
			// 之后才落地，那一笔 paint 会把"新建入库/出库单"盖到二级页面右上角（同盘点那个坑）。
			function restore_new() {
				if (frappe.get_route().length !== 1) return;
				if (canWrite) page.set_primary_action(title_new(), () => editor()); // entry: trade.newIn, trade.newOut, trade.newTransfer, trade.newAdjust
				else page.clear_primary_action();
			}
			// 选中若干张**已过账**的单据 → 右上角出现"作废选中"。库存流水不改不删，作废是追加
			// 反向流水（服务端 `api_void_stock_entry` 同一条路径），所以这里给的不是删除。
			const selection = p.selection_action({
				page, list: () => list, empty: restore_new,
				label: rows => t("trade.action.voidCount", rows.length),
				when: row => row.status === "submitted",
				reason: () => t("trade.voidBlocked"),
				confirm: rows => t("trade.voidConfirmCount", rows.length),
				run: async rows => {
					for (const row of rows) {
						await p.call(api + "api_void_stock_entry", { name: row.name }, "POST");
					}
				},
				success: rows => t("trade.voidNotice", rows.length),
				// 作废是"取消"类动作，官方放 `cancel`（不是"保存成功"那一声）。
				sound: "cancel",
			});
			// 五列一屏放得下、不用横向滑（用户 2026-09-23："内容太多，要滑动才能看得到"）。
			list = p.list({ page, doctype: "ERP Stock Entry", selectable: true, compact_columns: true,
				on_selection: selection,
				on_open: row => editor(row.name),
				empty_action: canWrite ? { label: title_new(), action: () => editor() } : null,
				// 列头点一下排序（`sort_fields` 用页面上的列名，服务端白名单里一一对应）。
				// 「备注」列不在里面：那个字段（`note`）受字段级权限保护，服务端排不了（见
				// `inventory/documents.py` 的白名单注释），点了只会报错，所以干脆不开放。
				sort_fields: ["doc_no", "posting_date", "warehouse_name", "status", "creation"],
				// 本页只开放「Express 状态」一个原生筛选（按状态词，结果不明单列一档；服务端 `express.contracts.ledger_word_filter`，
				// 同采购 / 销售列表），没接 Express 的站点不出
				...(p.express_used() || p.department.used() ? { filter_fields: [
					...p.department.filter(),
					...(p.express_used() ? [{ fieldname: "ledger_word", label: __("Express Status"), fieldtype: "Select",
						labels: value => __(value) }] : [])] } : {}),
				load: p.trade.load(api, "api_list_stock_entries", "api_stock_entry_total", () => ({ direction,
					ledger_word: p.filter_values(list).ledger_word || undefined,
					department: p.filter_values(list).department || undefined, conditions: p.filter_conditions(list) })),
				columns: [
					// 首列是**单据编号**（系统发的 IR/IS 号）：旧线上列表也是拿它当行标题，
					// 内部单据名只在点开单据时用，不占一列。
					// 老单据（编号是后来才发的）没有号，落回内部单据名，别留一列空白。
					{ fieldname: "doc_no", width: 150, min_width: 128, label: t("trade.docNo"),
						format: (_value, row) => row.doc_no || row.name },
					{ fieldname: "posting_date", width: 110, min_width: 96, label: t("trade.date") },
					{ fieldname: "warehouse_name", width: 150, min_width: 120, label: t(transfer ? "trade.fromWarehouse" : "trade.warehouse") },
					...(transfer ? [{ fieldname: "to_warehouse_name", width: 150, min_width: 120, label: t("trade.toWarehouse") }] : []),
					...p.department.column(),
					{ fieldname: "status", width: 90, min_width: 74, label: t("trade.status"), format: value => __(value) },
					// 备注前面带上用途（五列一屏放得下，不另占一列）。
					{ fieldname: "reason", width: 210, min_width: 150, label: t("trade.note"),
						format: (value, row) => [purpose_label(row?.purpose), value].filter(Boolean).join(" · ") },
					// 接了事务所 Express 账本的站点：写进去了显示 Express 单号，否则显示状态（同采购 / 销售列表）
					...(p.express_used() ? [{ fieldname: "ledger_docnum", width: 110, min_width: 76,
						label: __("Express"), format: (value, row) => value || p.ledger_word(row?.ledger_state, row?.ledger_reason, row),
						// 排队中、在等 Express 关闭：状态不变，悬浮说明是现成那句（`p.express_waiting`）
						title: (value, row) => p.express_waiting(row) }] : []),
				],
			});
			restore_new();
		}

		// ── 弹窗：新建 / 查看 / 提交 ─────────────────────────────────────────────

		// 打开的单在标题旁显示状态（主会话 12-12：同原生表单标题旁的状态标签 `page.set_indicator`，作废红、已提交蓝、草稿灰；
		// 字用列表状态列同一个词）。流水里点开的只读查看窗和列表点开的是同一个窗，一起显示。手机上同原生只出色点、悬停看字
		function status_pill(dialog, status) {
			const color = { void: "red", submitted: "blue" }[status] || "gray";
			const label = __(status);
			const pill = $("<span>").addClass(`indicator-pill no-indicator-dot whitespace-nowrap ${color}`);
			if (frappe.is_mobile?.()) {
				pill.attr("title", label).append($("<span>").addClass("indicator-doc-html").css("background-color", `var(--${color}-400)`));
			} else {
				pill.append($("<span>").text(label));
			}
			dialog.$wrapper.find(".modal-title").after(pill.addClass("ml-2 align-self-center"));
		}

		// 只读查看：各行附的库存卡排在明细下面，点开看大图（同盘点照片的排法）。只留最近几张，清掉的写「已清理」（`photo_retention.py`）
		function show_photos(dialog, rows) {
			const host = dialog.fields_dict.line_photos?.$wrapper;
			if (!host) return;
			$("<label class='control-label'>").text(__("stock.card.title")).appendTo(host.empty());
			const strip = $("<div class='pearnly-count-photos'>").appendTo(host);
			for (const row of rows.filter(line => line.photo_url || line.photo_cleared)) {
				const cell = $("<div class='pearnly-count-photo'>").appendTo(strip);
				if (row.photo_cleared) $("<span class='pearnly-photo-file text-muted'>").text(__("stock.card.cleared")).appendTo(cell);
				else p.photo_link(row.photo_url, row.product_name || "", row.photo_thumb).appendTo(cell);
				$("<span class='text-muted'>").text(row.product_name || row.product).appendTo(cell);
			}
		}

		async function editor(name, loaded = null) {
			const doc = loaded || (name ? await p.call(api + "api_get_stock_entry", { name }) : {});
			// 单头的调出 / 调入仓、行上的仓先取好显示名：只读的 Link 按标题缓存显示，没取过的显示成编号（12-12：调拨查看窗显示 WH-00066）
			if (name) await p.place.titles([doc, { warehouse: doc.to_warehouse }, ...(doc.lines || [])]);
			await p.department.title(doc.department);
			// 草稿（含老数据留下的、盘点生成的物料调整单）可以提交；已提交/已作废只能看。盘点生成的调整单盘点员也能提交（服务端同判）
			const can_write = canWrite || Boolean(!view && doc.stock_count && frappe.model.can_write("ERP Stock Count"));
			const editable = can_write && (!name || doc.status === "draft");
			const defaults = await p.place.defaults(prefill_kind);
			if (editable && transfer && !doc.warehouse) doc.warehouse = defaults.warehouse;
			const posting_date = doc.posting_date || frappe.datetime.get_today();
			const doc_no = await doc_no_default(doc, posting_date);
			let d;
			const can_attach = canWrite && doc.status !== "void";
			const fields = [...entry_fields({ doc, doc_no, editable, defaults }), ...attachment_fields(can_attach)];
			// 写进 Express 的情况（状态、单号、原因、再写一次）：采购 / 销售同一个弹窗
			// 已写进 Express 后又作废的：同一个弹窗里看 Express 作废原单的结果（转人工的能重试）
			if ((doc.status === "submitted" || doc.ledger_void_state || p.shown_unknown(doc.ledger_state, doc.ledger_reason)) && doc.ledger_state) fields.push({
				fieldtype: "Button", fieldname: "express", label: doc.ledger_target === "mrerp" ? __("MR.ERP") : __("Express"),  // 按钮名跟单据记的账本（同采购 / 销售单）
				click: () => p.express("ERP Stock Entry", name, () => list?.reload()) });
			// 已提交 / 已作废的单能打印（作废单带「已作废」水印），格式按单上的方向：历史盘点 AD 单方向是 in / out，照旧印收货单 / 领料单
			if (name && doc.status !== "draft") fields.push({ fieldtype: "Button", fieldname: "print", label: __("Print"),
				click: () => p.trade.print("ERP Stock Entry", name, { in: "Pearnly Goods Receipt Note", out: "Pearnly Goods Issue Slip",
					transfer: "Pearnly Stock Transfer", adjust: "Pearnly Stock Adjustment" }[doc.direction]) });
			// 草稿可以删（真删；盘点生成的调整单删了，盘点可以再生成）
			if (name && doc.status === "draft" && can_write) fields.push({ fieldtype: "Button", fieldname: "delete_draft",
				label: __("Delete"), click: () => frappe.confirm(__("Permanently delete {0}?", [doc.doc_no || name]),
					() => p.trade.act(d, async () => {
						await p.call(api + "api_delete_stock_entry_draft", { name }, "POST");
						frappe.utils.play_sound("delete");
						d.hide(); await list?.reload();
					})) });
			if (doc.status === "submitted" && can_write) fields.push({ fieldtype: "Button",
				fieldname: "void", label: t("trade.void"),
				click: () => frappe.confirm(t("trade.voidConfirm"), () => p.trade.act(d, async () => {
					await p.call(api + "api_void_stock_entry", { name }, "POST");
					d.hide(); await list.reload(); await editor(name);
				})) });
			// 这一次打开新建弹窗的幂等键（12-02）：连点、等锁超时后用原按钮再交都是同一张，不建第二张
			const dedupe_key = name ? null : "web:" + frappe.utils.get_random(32);
			d = p.dialog(name ? (doc.doc_no || name) : title_new(), fields, editable ? t("trade.action.submit") : t("trade.close"),
				async (values, dialog) => {
					if (!editable) { dialog.hide(); return; }
					if (department_follow) {
						await department_follow.settled();
						values.department = head.fields_dict.department?.get_value() || "";
					}
					// 明细不在弹窗的 `get_values()` 里（它们是逐条的小表单），单独取；
					// 必填没填时它会展开那一段并返回 null —— 那就别提交。
					const rows = lines ? lines.values() : values.lines;
					if (rows === null) return;
					if (!await units(rows, values, doc.direction || direction, Boolean(doc.stock_count))) return;
					// 接了 Express：这家公司这个单别的科目要人选一次时当场弹窗（同采购 / 销售提交前）；关掉弹窗不提交
					if (!await p.express_preflight("ERP Stock Entry", { direction: doc.direction || direction, ...clean({ ...values, lines: rows }) }, name)) return;
					// 一次调用就建单/改单 + 过账；完了回列表，不停在这一页。
					const result = await p.call(api + (name ? "api_update_stock_entry" : "api_create_stock_entry"), {
						...(name ? { name } : { direction, dedupe_key }), submit: 1, ...clean({ ...values, lines: rows }),
						attachments: files.names(),
					}, "POST");
					dialog.hide();
					p.success(t("trade.notice.submitted", result.doc_no || ""));
					await list?.reload();
				});
			d.$wrapper.find(".modal-dialog").addClass("modal-xl");
			if (name && doc.status) status_pill(d, doc.status);
			const files = attachments_area(d, { name, status: doc.status || "draft", can_attach });
			snapshot = editable && !name ? () => packed(d.get_values(true) || {}, files, dedupe_key) : null;
			await files.load();
			// 明细：录入时是**逐条摊开**的（见 `mount_lines`）；只读查看是共用只读表（`p.trade.show_lines`）。
			if (editable) mount_lines(d.fields_dict.lines.$wrapper, doc.lines || null, d, defaults,
				doc.department || (name ? "" : defaults.department), name ? null : { department: defaults.department, from: defaults.warehouse });
			else { show_photos(d, doc.lines || []); await p.trade.show_lines(d); }
			// 只有新建（或还没提交的草稿）才摊成整页；已提交的单据点开就是看。
			if (editable) {
				// 搬到整页去改：明细也一起带走（这里**不校验**，过去了再改）。
				p.edit_all(d, t("trade.action.fullPage"), url(SECOND), values => {
					carry = packed(values, files, null);
				});
			}
		}

		// ── 二级页面：同一套字段摊成整页，提交即过账 ──────────────────────────────

		// `current()`：这次渲染还是不是最新的一次（`p.routed_page`）。同一次跳转可能触发两次渲染，先发起、后完成的那次
		// 不能再建表单，否则会用默认仓盖掉用户刚选的仓（10-31 流程摄像头那格入库落到上一遍的仓）。
		let page_key = null, page_sending = false;  // 整页新建：幂等键与「正在交」
		async function open_new(current) {
			p.breadcrumbs({ label: __(nav_label),
				route: url(), trail: [{ label: title_new(), route: "" }] });
			const values = carry || {}, carried = Boolean(carry);
			carry = null;
			const defaults = await p.place.defaults(prefill_kind);
			if (transfer && !values.warehouse) values.warehouse = defaults.warehouse;
			if (!current()) return;
			// 带过来的明细行（弹窗里已经填好的那些）原样铺成逐条的小表单。
			const data = (values.lines?.length ? values.lines : null) || [{ qty: 1 }];
			const posting_date = values.posting_date || frappe.datetime.get_today();
			const doc_no = await doc_no_default({}, posting_date);
			if (!current()) return;
			form = p.layout(page.main, [...entry_fields({ doc: values, doc_no, editable: true, data, defaults }), ...attachment_fields(true)]);
			mount_lines(form.fields_dict.lines.$wrapper, data, form, defaults,
				carried ? p.department.value(values) : defaults.department,
				carried ? values.followed : { department: defaults.department, from: defaults.warehouse });
			page_files = attachments_area(form, { can_attach: true });
			page_files.restore(values.attachments);
			await page_files.load();
			// 这一次整页新建的幂等键（12-02，同弹窗）；从被回收的页面填回来的沿用原来那个：万一其实已经交成了，再交认得出是同一张
			page_key = values.page_key || "web:" + frappe.utils.get_random(32);
			snapshot = () => packed(form.get_values(true) || {}, page_files, page_key);
			if (values.page_key) {  // 填回来还没交、又被回收的，下次接着填（按那时的值）；交了、离开这页就删
				draft.hold(values);
				draft.follow(() => snapshot?.());
			}
			page.set_primary_action(t("trade.action.submit"), () => void submit_new());
		}

		async function submit_new() {
			if (page_sending) return;  // 整页防连点：上一次还没回来不再交（12-02）
			await department_follow?.settled();
			const values = entry_values();
			if (!values) return;
			if (!await units(values.lines, values, direction)) return;
			if (!await p.express_preflight("ERP Stock Entry", { direction, ...values })) return;
			page_sending = true;
			let result;
			try {
				result = await p.call(api + "api_create_stock_entry",
					{ direction, submit: 1, ...values, dedupe_key: page_key, attachments: page_files?.names() || [] }, "POST");
			} finally {
				page_sending = false;
			}
			draft.clear();
			await list?.reload();
			p.success(t("trade.notice.submitted", result.doc_no || ""));
			// 提交完回列表，不在编辑页停留。
			p.redirect_up(root);
		}

		// ── 路由 ────────────────────────────────────────────────────────────────

		// 带单号打开（ERP 版 CC「待处理」的出入库单，`express/pending.py`）：回到列表并打开这张单的查看弹窗
		let open_after = null;
		async function render(rest, current) {
			p.clear_page(page);
			list = null; form = null; lines = null; head = null; page_files = null; department_follow = null; snapshot = null;
			draft.clear();  // 自己占着时换了页 = 不要了
			// 上次拍照时页面被回收了：直接打开填好的整页。带单号进来的先看那张单，从弹窗转过来的（`carry`）以弹窗里的为准
			if (canWrite && !carry && !open_after && (!rest.length || rest[0] === SECOND)) {
				const lost = await draft.take();
				if (!current()) return;
				if (lost) {
					carry = lost;
					if (!rest.length) { frappe.set_route(url(SECOND)); return; }
				}
			}
			if (!rest.length) {
				open_list();
				const name = open_after;
				open_after = null;
				if (name && current()) await editor(name);
				return;
			}
			if (rest[0] !== SECOND) { open_after = rest.length === 1 ? rest[0] : null; p.redirect_up(root); return; }
			if (!canWrite) { p.redirect_up(root); return; }
			await open_new(current);
		}

		return { root, render, editor, leave: () => draft.clear() };
	}

	p.stockEntry = async (page, t, direction, wrapper) => {
		const { root, render, leave } = entry_kit(page, t, direction);
		const show = p.routed_page({ wrapper, root, render });
		$(wrapper).on("hide", leave);  // 切到别的页面 = 填回来的那张不要了，浏览器里不留
		await show();
	};

	// 只读查看一张出入库 / 调拨 / 物料调整单（叠在当前弹窗上，关掉回到原处）：库存流水里点开单据用（`p.open_source`，12-12）。
	// 方向按这张单自己的；盘点生成的历史 AD 单方向是 in / out，照入库 / 出库的样子看。
	p.stock_entry_view = async name => {
		const doc = await p.call("pearnly_erp_portal.inventory.api.api_get_stock_entry", { name });
		const t = await p.trade.texts();
		await entry_kit(cur_page?.page?.page, t, doc.direction, true).editor(name, doc);
	};

	// 流水 / 按台记录里一行的来源单据（服务端 `inventory.sources` 给的 `{doctype, name}`；读不到的单服务端不给）：
	// 出入库单、收银小票叠只读查看窗；采购单、销售单是整页，新标签打开，当前弹窗不丢。
	const SOURCE_PAGES = { "Purchase Document": "pearnly-purchase", "ERP Sales Document": "pearnly-sales",
		"ERP Stock Count": "pearnly-stock-count" };
	p.open_source = async target => {
		if (!target?.name) return;
		const root = SOURCE_PAGES[target.doctype];
		if (root) { window.open(p.subroute(root, target.name), "_blank", "noopener"); return; }
		if (target.doctype === "ERP Sale") { await p.trade.receipt_view(target.name, await p.trade.texts(), {}); return; }
		if (target.doctype === "ERP Stock Entry") await p.stock_entry_view(target.name);
	};
})();
