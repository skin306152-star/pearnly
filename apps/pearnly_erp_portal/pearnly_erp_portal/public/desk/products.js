/* 商品：**原生列表**（框架装的 ListView 渲染器），只用我们自己的取数接口。
 *
 * 为什么走 `frappe.pearnly.list`：它继承的是框架装的 BaseList + ListView 渲染，
 * 于是复选框列、第 N 项/共 M 项、20/100/500/2500 分页、空状态、行高与移动端样式
 * 全部是原生那套；而"列表视图切换 / 已保存的筛选器 / 过滤器 / 排序"属于 ListView 的
 * 另外几条装配路径（`setup_view_menu` / `setup_standard_filters` / `setup_filter_area`），
 * 产品列表按用户 2026-09-21 的口径**不放这些**，走 BaseList 正好天然没有。
 *
 * 复选框列留着的理由：它后面挂着**真有的功能** —— 批量启用/停用选中的商品。
 * 没有去处的话就不该放出来。
 *
 * 新建两条路（用户 2026-09-22 口径："弹窗只是快捷添加方式……左下角是全屏编辑，
 * 点进去才是二级面包屑"）：
 *   /desk/pearnly-products       列表；点行 = 原生弹窗查看/编辑（查看是弹窗）
 *   「新建商品」= 弹窗，一次一个，那一格「条码/二维码」自带扫码图标
 *   弹窗左下角「全屏编辑」= 官方 `QuickEntryForm` 用的同一颗 custom action
 * （`add_custom_action(…, …)`，官方英文串是 "Edit Full Form"）
 *   /desk/pearnly-products/new   二级页面：原生 Grid，一次填多行、一次建完
 *
 * 文案全部来自 `pearnly_erp_portal/i18n/messages.tsv` 的 `product.*` 键。
 */
(() => {
	const p = frappe.pearnly;

	p.products = async (page, t, wrapper, inline = null) => {
		const api = "pearnly_erp_portal.products.service.";
		const root = "pearnly-products";
		// 二级页面的路由段。`frappe.get_route()` 是第一段之后的分段，所以列表是空数组。
		const SECOND = "new";
		const can_create = frappe.model.can_create("ERP Product");
		const url = (...parts) => p.subroute(root, ...parts);
		// 弹窗点「全屏编辑」时把已填的值带进二级页面：两边在同一个闭包里，不必写进 URL。
		let carry = null;
		// 拍物料图时页面被系统回收也不丢填着的（`p.photo_draft`，12-28）：新建弹窗、改物料弹窗、整页新建三处；别处借来就地新建的
		// （单据、盘点里）不存：回来时借它的那张单已经不在了
		const draft = inline ? null : p.photo_draft(root);
		const keep = (dialog, pack, lost) => {
			if (!draft) return;
			const now = () => (dialog.pearnly_putting ? lost : pack());  // 还没放完又被回收的，存的仍是上次那份
			const closed = draft.away(now);
			dialog.$wrapper.on("hidden.bs.modal", event => { if (event.target === dialog.$wrapper[0]) closed(); });
			if (lost) { draft.hold(now()); draft.follow(now); }  // 填回来还没交、又被回收的，下次接着填
		};
		let list, form;

		// "设过没有"要跟值一起看：Currency 列存不下 NULL，库里 0 与"从未设过"是同一个数字。
		// 没有成本权限的岗位，服务端把值与标记一起清空，于是这里自然显示"未设"。
		const marked = (row, flag, value) =>
			row[flag] ? p.money(value) : t("product.cell.notSet");

		// 扫码图标：取景框 + 码线。一个图标同时指条码与二维码，跟合并后的那一格同名同义。
		const SCAN_ICON = `<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
			<path d="M2 5.6V3.7c0-.9.8-1.7 1.7-1.7h1.9M10.4 2h1.9c.9 0 1.7.8 1.7 1.7v1.9M14 10.4v1.9c0 .9-.8 1.7-1.7 1.7h-1.9M5.6 14H3.7c-.9 0-1.7-.8-1.7-1.7v-1.9"
				stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/>
			<path d="M5.6 6.5v3M7.3 6.5v3M9 6.5v3M10.7 6.5v3" stroke="currentColor"
				stroke-width="1.4" stroke-linecap="round"/></svg>`;

		// 建与改共用一个表单：落库的字段与旧线上 products 的列一一对应（不多不少）。
		// 条码与二维码内容在界面上是**一格**（用户 2026-09-22 口径）：库里两列都留着 ——
		// Excel 导入导出仍按两列、扫码找品也仍旧三列一起查 —— 落哪一列由"怎么来的"决定。
		// 这一格里的值是不是条码形状：条码是短 ASCII（Code39/128 的字符集），其余（含中文、
		// 空格串、超过条码上限的长串）归二维码内容那一列 —— 服务端两列的长度上限不同，
		// 塞错了会被判成 "Invalid value"。
		const BARCODE_SHAPE = /^[A-Za-z0-9][A-Za-z0-9\-$\/+.% ]{0,99}$/;
		// 码型 → 服务端列名：界面上是一格，库里仍是旧线上那两列（导入导出的两列不动）。
		const CODE_FIELD = { barcode: "barcode", qr: "qr_payload" };
		function code_kind(value, scanned) {
			if (scanned === "qr" || scanned === "barcode") return scanned;
			const text = String(value ?? "").trim();
			if (!text) return "barcode";
			return BARCODE_SHAPE.test(text) ? "barcode" : "qr";
		}

		// 新建（弹窗与二级页面同一条）：界面上只有一格，所以两列一起写，另一列显式清空。
		function code_payload(value, scanned) {
			const text = String(value ?? "").trim();
			if (!text) return {};
			const kind = code_kind(text, scanned);
			return { [CODE_FIELD[kind]]: text,
				[kind === "barcode" ? "qr_payload" : "barcode"]: "" };
		}

		// 编辑已有商品：没动过这一格就写回原来那一列（另一列的历史值不因改价格被清掉），
		// 动过就按码型落一列、并把另一列清空 —— 界面上只有一格，留个看不见的旧值就是鬼数据。
		function code_changes(state, values) {
			const text = String(values.code_value ?? "").trim();
			if (!text || text === state.original) return { [CODE_FIELD[state.kind]]: text };
			return code_payload(text, state.scanned);
		}

		// `preview_code`：新建时把**系统将要发的编码**显示在只读那一格（用户 2026-09-22 口径：
		// 编码不给手输，但要看得见，跟入库/出库表单显示当前单据号同一个道理）。
		const tracked_card = existing => Boolean(existing.track_serial && existing.stock_card && p.unit_tracking());
		function product_fields(existing = {}, preview_code = "") {
			const value = (field, fallback = null) =>
				existing[field] === undefined ? fallback : existing[field];
			const original = String(existing.barcode || existing.qr_payload || "").trim();
			// 只有二维码那一列有值的商品，改的时候仍旧落二维码；其余默认条码。
			const state = { original, scanned: null,
				kind: existing.qr_payload && !existing.barcode ? "qr" : "barcode" };
			// **一个 Section 只分一次栏**：原生 `.form-section` 每条都带 12px 上内边距 +
			// 16px 上外边距，一行一个 Section 会把十行表单撑出三百多像素的空白（实测）。
			// 左列"这是什么商品"，右列"怎么计量、怎么卖、放哪"（两列长度接近，用户 10-31）。
			// 左列先后照岳父手写的那张单（11-01）：条码、名称、分类、特性/颜色，其余在后 —— 手机上左列整列在前，
			// 扫码进来第一眼就是这四格。
			return { state, fields: [
				{ fieldtype: "Section Break" },
				{ fieldtype: "Data", fieldname: "code_value", label: t("product.field.codeValue"),
					// 上限跟服务端二维码那一列（500）对齐：合并后这一格是录入二维码的唯一入口，
					// 用 Data 的默认 140 会让长二维码内容粘贴不进来。
					length: 500, default: original },
				{ fieldtype: "Data", fieldname: "product_name", label: t("product.field.name"),
					reqd: 1, default: value("product_name") },
				// 分类是主档（`products/categories.py`）：打字服务端搜，下拉里原地新建 / 改名（本文件末尾的 link_editors）
				{ fieldtype: "Link", fieldname: "category", options: "ERP Product Category", label: t("product.field.category"),
					only_select: true, get_query: () => ({ filters: { is_active: 1 } }), default: value("category") },
				{ fieldtype: "Data", fieldname: "attribute", label: t("product.field.attribute"),
					length: 140, default: value("attribute") },
				{ fieldtype: "Data", fieldname: "code", label: t("product.field.code"),
					read_only: 1, description: t("product.field.codeAuto"),
					default: value("code") || preview_code },
				// 内部编码（主会话 10-26）：本地商品手输、扫码搜索盘点都认；Express 来的商品就是 Express 编码（只读）
				{ fieldtype: "Data", fieldname: "internal_code", label: t("product.field.internalCode"),
					length: 20, default: value("internal_code") || existing.express_code || "" },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Data", fieldname: "unit", label: t("product.field.unit"),
					default: value("unit") },
				{ fieldtype: "Data", fieldname: "base_unit", label: t("product.field.baseUnit"),
					description: t("product.field.baseUnitHint"), default: value("base_unit") },
				// 空售价 = "从未设过"，与 ฿0 是两回事（服务端用 *_set 记这个区别）。
				{ fieldtype: "Currency", fieldname: "unit_price", label: t("product.field.price"),
					options: "THB", default: existing.price_set ? existing.unit_price : null },
				{ fieldtype: "Currency", fieldname: "default_cost", label: t("product.field.cost"),
					options: "THB", default: existing.cost_set ? existing.default_cost : null },
				// 商品上的"默认仓""默认仓位"都删掉了（用户 2026-09-24："进货就进卖货那个仓"；11-19 取消仓位）：
				// 仓在单据明细每一行上选。
				{ fieldtype: "Float", fieldname: "min_stock", label: t("product.field.minStock"),
					default: value("min_stock") },
				// 来由（多仓评估 13.2-6）：手建 / 导入 / Express 同步 / 采购、销售自动建 / 盘点新建 · 盘点单号；只读（11-19 默认仓位删掉后挪到右栏末，两栏长度照旧接近）
				// 来由能点开那张单时（服务端给 `origin_open`，12-12）只读格按原生 `df.formatter` 画成链接：弹窗重画字段也还是链接
				...(existing.origin ? [{ fieldtype: "Data", fieldname: "origin_text", label: t("product.field.origin"), read_only: 1,
					default: [t(`product.origin.${existing.origin}`), existing.origin_name].filter(Boolean).join(" · "),
					...(existing.origin_open ? { formatter: value => `<a href="#" data-pearnly-origin="1">${p.escape(value ?? "")}</a>` } : {}) }] : []),
				{ fieldtype: "Section Break" },
				// 按台管理（车辆按台，主会话 10-26）：有库存时打开要先按台期初登记（`open_serial_opening`）。
				// 只在按台类型的公司出现（汽车 / 手机电器，用户 10-29）；普通公司不出这两格，商品上的标志不动
				...(p.unit_tracking() ? [
					{ fieldtype: "Check", fieldname: "track_serial", label: __("serial.track"), default: value("track_serial", 0) },
					{ fieldtype: "Select", fieldname: "serial_kind", label: __("serial.kind"), depends_on: "eval:doc.track_serial",
						options: [{ value: "vehicle", label: __("serial.kind.vehicle") }, { value: "device", label: __("serial.kind.device") }],
						default: value("serial_kind", p.unit_kind()) },
				] : []),
				{ fieldtype: "Check", fieldname: "vat_applicable", label: t("product.field.vat"),
					default: value("vat_applicable", 1) },
				{ fieldtype: "Column Break" },
				// 图片走原生附件控件（自带上传按钮、只收图片、带缩略图预览），落库的还是那个 URL。
				{ fieldtype: "Attach Image", fieldname: "image_url", item_photo: 1, label: t("product.field.image"),
					default: value("image_url") },
				// 库存卡：这里能添加、更换（用户 01-02，同物料图片一格），四种库存单明细行上附的也更新到这里，最新的一张是当前
				// （`products/stock_card.py`）。按台管理的没有这一格（同库存单明细行），先前有过的只看
				...(tracked_card(existing) ? [{ fieldtype: "HTML", fieldname: "stock_card_view" }]
					: [{ fieldtype: "Attach Image", fieldname: "stock_card", item_photo: 1, label: __("stock.card.title"),
						default: value("stock_card"), ...(p.unit_tracking() ? { depends_on: "eval:!doc.track_serial" } : {}) }]),
			] };
		}

		// 扫到的码已经是别人的：**当场**说，并给一条"去改那一条"的出路。
		// 旧线上也是当场拦（撞码拖到保存才报，会让人白填一整张表）。
		async function flag_taken(code, self_name, on_open) {
			const found = await p.call(api + "api_find_product",
				{ value: code, exclude: self_name || "" });
			const taken = found?.ambiguous ? found.candidates[0] : found;  // 撞了几件：报第一件就够（这个码已被占用）
			if (!taken || !taken.name) return false;
			frappe.msgprint({
				title: t("product.scan.taken"),
				indicator: "orange",
				message: t("product.scan.takenBody", taken.product_name, taken.code || "—"),
				primary_action: {
					label: t("product.scan.open"),
					action: () => {
						on_open?.();
						void open_detail(taken);
					},
				},
			});
			return true;
		}

		// 扫码入口就在那一格里（原生输入框 + 右侧图标按钮），不再占对话框底部一颗按钮 ——
		// 那颗和"保存"并排，既抢眼又容易被当成主操作。
		// `check_taken`：借这个弹窗的别处（盘点就地新建）不一定有商品查看权，撞码交给它自己的服务端（先按码认一次）。
		function attach_scan_icon(dialog, state, self_name, check_taken = true) {
			const field = dialog.get_field("code_value");
			const label = p.escape(t("product.action.scan"));
			const button = $(`<button type="button" class="pearnly-scan-icon"
				title="${label}" aria-label="${label}">${SCAN_ICON}</button>`);
			field.$wrapper.find(".control-input").addClass("pearnly-code-input").append(button);
			button.on("click", () => {
				if (!p.scan_supported()) return frappe.msgprint(t("product.scan.unsupported"));
				return p.scan({ kind: "all", on_result: async (code, details) => {
					state.scanned = details?.kind || null;
					await dialog.set_value("code_value", code);
					// 结果那一声（官方 POS 的口径：进了才算数）：写进表单是成功，码是别人的
					// 是要你处理，两种给不同的音。
					const taken = check_taken && await flag_taken(code, self_name, () => dialog.hide());
					p.scan_result_sound(!taken);
				} });
			});
			// 扫码枪就是个键盘（它打进来的是文字，没有码型）：打完补的那个回车不能顺手把表单存了。
			// 回车或离开这一格时就查重，与摄像头扫码同一个时机提醒（录制问题 #6：以前要到保存才报）。
			let checked = String(field.get_value() || "").trim();
			const check = async () => {
				const code = String(field.$input.val() || "").trim();
				if (!check_taken || !code || code === checked) return;
				checked = code;
				await flag_taken(code, self_name, () => dialog.hide());
			};
			field.$input.off("keypress").on("keydown keypress", event => {
				if (event.key !== "Enter") return;
				event.preventDefault(); event.stopPropagation();
				if (event.type === "keydown") void check();
			});
			field.$input.on("blur", () => void check());
		}

		// 空串要变 null：那是"从未设过"，让它落成 0 就把"没设价"和"真的 ฿0"混成一个值。
		function normalize(values) {
			const out = { ...values };
			for (const field of ["unit_price", "default_cost"]) {
				if (out[field] === "") out[field] = null;
			}
			// `code_value` 只是界面上那一格的名字，服务端没有这个参数；
			// 落库的两列由 `code_changes` 拆好，这里把它摘掉。
			delete out.code_value;
			delete out.origin_text;
			if (out.track_serial) delete out.stock_card;  // 按台管理的没有库存卡那一格
			// 开 / 关按台不走保存商品的接口（`toggle_serial`）
			delete out.track_serial;
			// 期初库存网格 → 服务端 `create_product(opening=…)`：只交有数量的行（与商品同一事务建，多仓闭环 P1 G1）
			if (out.opening) out.opening = opening_rows(out.opening);
			return out;
		}

		// ── 建商品顺手放期初（多仓闭环 P1 G1）──────────────────────────────────
		// 能录期初的人才出现（同库存页「录入期初库存」入口）；接了 Express 的公司期初从 Express 读回，不出现（服务端同样拒）。
		const can_open = () => Boolean(frappe.boot.pearnly_pages?.includes("pearnly-stock-in")) && !p.express_company();
		// 一件商品放进几个仓：原生 Grid，仓库按 `warehouses.prefill` 先填（唯一仓；多仓空着 = 必须选）
		const opening_grid = warehouse => [
			{ fieldtype: "Section Break", label: t("product.field.opening"), collapsible: 1, collapsed: 1 },
			{ fieldtype: "Table", fieldname: "opening", label: t("product.field.opening"), data: [], fields: [
				{ fieldtype: "Link", fieldname: "warehouse", options: "ERP Warehouse", label: __("stock.col.warehouse"),
					get_query: p.warehouse_query(), only_select: true, reqd: 1, in_list_view: 1, columns: 3, default: warehouse || "" },
				// 数量、成本都必填（同期初页；服务端没有成本就整件不建，验收复核 P1）
				{ fieldtype: "Float", fieldname: "qty", label: __("stock.opening.qty"), reqd: 1, in_list_view: 1, columns: 2, formatter: value => p.number(value) },
				{ fieldtype: "Currency", fieldname: "unit_cost", options: "THB", label: __("stock.opening.cost"), reqd: 1, in_list_view: 1, columns: 2 },
			] },
		];
		const opening_rows = rows => (rows || []).filter(row => Number(row.qty) > 0)
			.map(row => ({ warehouse: row.warehouse, qty: row.qty, unit_cost: row.unit_cost }));

		// ── 按台管理 ────────────────────────────────────────────────────────────
		const SERIALS = "pearnly_erp_portal.inventory.serials.";

		// 开 / 关按台：没有库存直接开；有库存先按台期初登记（每个仓登记的台数等于账面数，同一个事务里开）。
		// 回 false = 没开成（期初登记弹窗关掉了），调用方别关商品弹窗。
		async function toggle_serial(name, before, after, kind) {
			if (Boolean(Number(before)) === Boolean(Number(after))) return true;
			if (!Number(after)) {
				await p.call(SERIALS + "api_turn_off", { product: name }, "POST");
				return true;
			}
			const stock = await p.call(SERIALS + "api_opening_stock", { product: name });
			if (!stock.length) {
				await p.call(SERIALS + "api_turn_on", { product: name, kind }, "POST");
				return true;
			}
			return open_serial_opening(name, kind, stock);
		}

		function open_serial_opening(name, kind, stock) {
			return new Promise(resolve => {
				let file_url = "", done = false;
				const dialog = p.dialog(__("serial.opening"), [
					{ fieldtype: "HTML", fieldname: "stock" },
					{ fieldtype: "Button", fieldname: "template", label: t("product.import.template"), click: () => {
						void p.export_file(`${SERIALS}api_opening_template`, { product: name });
					} },
					{ fieldtype: "Button", fieldname: "pick", label: t("product.import.pick"), click: () => {
						new frappe.ui.FileUploader({ allow_multiple: false, allow_web_link: false, allow_google_drive: false,
							allow_take_photo: false, disable_file_browser: true, allow_toggle_private: false,
							make_attachments_public: false, restrictions: { allowed_file_types: [".xlsx"], max_file_size: 5 * 1024 * 1024 },
							on_success: file => { file_url = file.file_url; dialog.set_value("file_name", file.file_name); } });
					} },
					{ fieldtype: "Data", fieldname: "file_name", label: t("product.field.importFile"), read_only: 1 },
				], t("product.action.submit"), async (_values, d) => {
					if (!file_url) { frappe.msgprint(__("Choose a file to import")); return; }
					let result = await p.call(SERIALS + "api_turn_on_from_file", { product: name, file_url, kind }, "POST");
					if (result.job) result = await p.import_progress(result, __("serial.opening"));
					if (result.status === "failed") return;
					done = true;
					d.hide();
					p.success(`${__("serial.track")} · ${result.registered}`, "click");
					resolve(true);
				});
				dialog.onhide = () => { if (!done) resolve(false); };
				// 各仓账面数（原生 DataTable，走共用 `p.table`：手机上与电脑同列、表格自己横滑、文本列换行）：按台期初每个仓要登记这么多台
				void p.table(dialog.fields_dict.stock.$wrapper, [{ name: __("stock.col.warehouse"), format: p.escape },
					{ name: __("Qty"), align: "right", format: p.escape }],
					stock.map(row => [row.warehouse_name, row.qty == null ? "" : p.number(row.qty)]));
			});
		}

		// 这件商品的每一台：原生列表（服务端分页、搜号码），可导出
		function open_units(item) {
			// 搜索栏放第一个：弹窗打开时原生焦点落在它上面，不会落到状态下拉、把列表挡住（验收 10-26）
			const dialog = p.dialog(`${__("serial.units")} · ${item.product_name}`, [
				{ fieldtype: "Data", fieldname: "q", label: __("Search"), change: () => units?.reload() },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Select", fieldname: "status", label: __("Status"), options: [{ value: "", label: "" },
					...["in_stock", "sold", "issued", "void"].map(value => ({ value, label: __(`serial.status.${value}`) }))],
					change: () => units?.reload() },
				{ fieldtype: "Section Break" },
				{ fieldtype: "HTML", fieldname: "units" },
			], __("Export"), () => {
				void p.export_file(`${SERIALS}api_export_units`, query());
			});
			dialog.$wrapper.find(".modal-dialog").addClass("modal-xl");
			const query = () => ({ product: item.name, status: dialog.get_value("status") || "", q: dialog.get_value("q") || "" });
			// 已售 / 已出库的台整行点开出库那张单（服务端给的目标，读不到的不给；在库的台没有，12-12）
			const units = p.list({ page, container: dialog.fields_dict.units.$wrapper, compact_columns: true, selectable: false, doctype: "ERP Serial No",
				on_open: row => (row.open ? p.open_source(row.open) : undefined),
				can_open: row => Boolean(row.open),  // 在库的台没有可开的单：不显示成能点（12-12）
				load: async ({ start, page_length }) => {
					const [items, total] = await Promise.all([
						p.call(SERIALS + "api_list_units", { ...query(), start, limit: page_length }),
						p.call(SERIALS + "api_count_units", query()),
					]);
					return { items, total };
				},
				columns: [
					{ fieldname: "serial_no", label: p.serials.label(item, "primary"), width: 180 },
					{ fieldname: "secondary_no", label: p.serials.label(item, "secondary"), width: 140 },
					{ fieldname: "color", label: __("serial.color"), width: 90 },
					{ fieldname: "status", label: __("Status"), width: 90, format: value => __(`serial.status.${value}`) },
					{ fieldname: "out_ref", label: __("Out Reference"), width: 150 },
				] });
		}

		// ── 列表 ────────────────────────────────────────────────────────────────

		async function open_list() {
			// 右上角那一颗主按钮：没选中任何行时是"新建商品"（打开快捷弹窗），选中若干行时
			// 切换成批量启用/停用 —— 商品真有的动作。选中即出现操作这套行为由共享层的
			// `p.selection_action` 提供，其余列表页用的是同一套（确认、忙碌禁用、失败保留选择）。
			// 只在**列表那一级**挂这颗主按钮：列表的异步刷新可能在我们已经切进二级页面（新建）
			// 之后才落地，那一笔 paint 会把"新建商品"盖到二级页面右上角（同盘点工作台那个坑）。
			function restore_primary() {
				if (frappe.get_route().length !== 1) return;
				if (can_create) page.set_primary_action(t("product.action.new"), () => open_quick());
				else page.clear_primary_action();
			}
			const selection = p.selection_action({
				page, list: () => list, sound: "click", empty: restore_primary,
				label: rows => (rows.every(row => !row.is_active)
					? t("product.action.bulkEnable", rows.length)
					: t("product.action.bulkDisable", rows.length)),
				run: async rows => {
					const enabling = rows.every(row => !row.is_active);
					for (const row of rows) {
						await p.call(api + "api_set_active",
							{ name: row.name, active: enabling ? 1 : 0 }, "POST");
					}
				},
				success: rows => t("product.notice.toggledCount", rows.length),
			});

			const filters = {};
			filters.search = page.add_field({
				fieldtype: "Data",
				fieldname: "search",
				label: t("product.field.search"),
				change: () => void list?.reload(),
			});
			// 上面那个自研的"显示已停用"勾选撤掉了，改成**官方原生筛选**里的「上架」(is_active)
			// 条件（用户 2026-09-23："把我们自己设计的勾选筛选取消掉，做成官方原生的显示出来"）。
			const query = () => {
				const picked = p.filter_values(list);
				return {
					search: filters.search.get_value() || undefined,
					is_active: picked.is_active === undefined || picked.is_active === ""
						? undefined : picked.is_active,
					conditions: p.filter_conditions(list),
				};
			};

			list = p.list({
				page,
				doctype: "ERP Product",
				selectable: true,
				// 本页支持的筛选条件（官方的字段下拉里只有这一个：上架 / 停用）。
				// 名称、物料号、条码、二维码仍然走搜索框（一次搜四样，比逐个字段筛更快）。
				filter_fields: [
					{ fieldname: "is_active", label: t("product.col.status"), fieldtype: "Check" },
				],
				on_selection: selection,
				on_open: (row) => open_detail(row),
				// 七列一屏放得下、不用横向滑（用户 2026-09-23："内容太多，要滑动才能看得到"）。
				// 宽度按下面的口径走，窗口更宽时等比放宽；`min_width` 是不能再压的底线。
				compact_columns: true,
				// 名称放不下就换行完整显示（11-20）；其它列按最长的值定宽、编码完整显示，富余宽度名称 2 : 其它各 1（11-22）
				wrap_subject: true,
				// 空态用原生那一页（图标 + 按钮），按钮就是这颗"新建商品"。
				empty_action: can_create ? { label: t("product.action.new"), action: open_quick } : null,
				// 列头点一下排序（`sort_fields` 声明服务端认的字段，见 core `p.list`）。
				sort_fields: ["product_name", "internal_code", "barcode", "attribute", "unit", "unit_price"],
				load: async ({ start, page_length, sort_by, sort_order }) => {
					// 列表框架给的是 {start, page_length}；服务端的参数名是 start / limit。
					const [items, total] = await Promise.all([
						p.call(api + "api_list_products",
							{ start, limit: page_length, sort_by, sort_order, ...query() }),
						p.call(api + "api_count_products", query()),
					]);
					return { items, total };
				},
				columns: [
					// 「位置」一栏删了（岳父 11-18：只在盘点保留仓位）；系统编码、参考成本、状态三栏不在列表显示（11-20 用户定，
					// 详情页与按状态筛选照旧），名称换行完整显示
					{ fieldname: "product_name", width: 260, min_width: 180, label: t("product.col.name") },
					{ fieldname: "internal_code", width: 96, min_width: 80, label: t("product.col.internalCode"),
						format: (_value, row) => row.internal_code || row.express_code || "" },
					// 条码与二维码在界面上是同一格：哪个有值就显示哪个，列名跟表单一致。
					{ fieldname: "barcode", width: 136, min_width: 104, label: t("product.col.codeValue"),
						format: (_value, row) => row.barcode || row.qr_payload || "" },
					// 分类、特性/颜色（岳父 11-01）：搜索框也搜得到这两样
					{ fieldname: "category", width: 88, min_width: 64, label: t("product.field.category"),
						format: (_value, row) => row.category_name || "" },
					{ fieldname: "attribute", width: 96, min_width: 72, label: t("product.col.attribute") },
					{ fieldname: "unit", width: 60, min_width: 52, label: t("product.col.unit") },
					{ fieldname: "unit_price", width: 92, min_width: 82, label: t("product.col.price"),
						format: (_value, row) => marked(row, "price_set", row.unit_price) },
				],
			});

			// 工具栏：导入在新建左边（新建是页面主按钮，永远在最右）。
			if (can_create) page.add_inner_button(t("product.action.import"), () => open_import());
			restore_primary();
			await list.ready;
			// 别处的选择框点「新建」指过来时，开这一页自己的快捷弹窗（与右上角那颗同一个，
			// 用户 2026-09-23："点新建跳转到我们已有的对应位置"）。
			if (can_create) await p.take_create(root, "ERP Product", () => open_quick());
			// 箭头（打开这条记录）也回到这一页：在**已加载的行**里找到它就开详情弹窗
			// （商品列表是分页的，没在当页就只落到列表 —— 不为了一个箭头去拉全表）。
			await p.take_open(root, "ERP Product", name => {
				const row = (list.data || []).find(item => item.name === name);
				if (row) open_detail(row);
			});
		}

		const plain = rows => (rows || []).map(({ name, idx, __islocal, ...row }) => row);  // 表格行去掉框架自己的记号
		// 分类的默认值直接用填过的那个：先出原来的、再换，原来那个的校验晚到时会盖回来
		const refill = (fields, lost) => fields.forEach(field => {
			if (lost && field.fieldtype === "Link" && field.fieldname in lost.values) field.default = lost.values[field.fieldname];
		});
		async function put_back(dialog, state, lost) {
			// 没放完时不让提交（存进去的会是原来的值）；回车提交不看按钮灰没灰，看 `pearnly_busy`
			const submit = dialog.get_primary_btn().prop("disabled", true);
			dialog.pearnly_busy = dialog.pearnly_putting = true;
			state.scanned = lost.scanned;
			const opening = dialog.fields_dict.opening?.grid;
			if (opening && lost.opening) { opening.df.data = lost.opening; opening.refresh(); }
			try { await p.form_draft.put(dialog, lost.values); }
			finally { dialog.pearnly_busy = dialog.pearnly_putting = false; submit.prop("disabled", false); }
		}

		// ── 新建弹窗（快捷）────────────────────────────────────────────────────

		// 快捷新建：编码由服务端发，这里先取一个**预览**填进只读那一格（不占号）。
		// 别处原地借这个弹窗新建（盘点扫到没有的码，用户 11-01）：`inline.code` 预填进「条码/二维码」；编码预览与保存走
		// 它自己的接口和权限（`inline.preview` / `inline.submit(payload, values)`，按台在它的服务端建档时一并开）；期初不出（盘点自己记数）。
		async function open_quick(lost = null) {
			const borrowed = Boolean(inline?.submit);
			const preview_code = (await (inline?.preview ? inline.preview() : p.call(api + "api_next_product_code"))).code;
			const scanned = String(inline?.code || "").trim();
			const { fields, state } = product_fields({product_name: inline?.initial || "",
				...(scanned ? { [CODE_FIELD[code_kind(scanned)]]: scanned } : {})}, preview_code);
			// 只能建、不能改物料的人（录采购 / 销售的人在单据里就地新建，12-10 走查 O2）：不放期初、不开按台（开按台要物料修改权）；
			// 看不到成本的不出「参考成本」
			const manage = p.can_edit_master("ERP Product");
			const opening = !borrowed && manage && can_open() ? opening_grid(await p.place.prefill("opening")) : [];
			const hidden = new Set([...(manage || borrowed ? [] : ["track_serial", "serial_kind"]),
				...(manage || frappe.boot.pearnly_cost ? [] : ["default_cost"])]);
			const shown = fields.filter(field => !hidden.has(field.fieldname));
			refill(shown, lost);
			const dialog = p.dialog(
				t("product.action.new"),
				[...shown, ...opening],
				t("product.action.submit"),
				async (values, d) => {
					const payload = normalize({ ...values, ...code_changes(state, values) });
					const saved = borrowed ? await inline.submit(payload, values)
						: await p.call(api + "api_create_product", payload, "POST");
					if (!borrowed && p.unit_tracking()) await toggle_serial(saved.name, 0, values.track_serial, values.serial_kind);
					d.hide();
					p.success(t("product.notice.saved", values.product_name), "click");
					await inline?.on_saved?.({...values, ...saved});
					await list?.reload();
				},
			);
			dialog.$wrapper.find(".modal-dialog").addClass("modal-lg");
			p.photo_thumb(dialog.fields_dict.image_url);
			p.photo_thumb(dialog.fields_dict.stock_card);
			attach_scan_icon(dialog, state, null, !borrowed);
			const placed = lost && put_back(dialog, state, lost);
			keep(dialog, () => ({ kind: "new", values: p.form_draft.values(dialog), scanned: state.scanned,
				opening: dialog.fields_dict.opening ? plain(dialog.get_value("opening")) : null }), lost);
			await placed;
			// 条码在第一格：码已经带进来（盘点扫到的）就把光标放到名称，不然落在条码上等扫码枪
			if (scanned) dialog.$wrapper.one("shown.bs.modal", () => setTimeout(() => dialog.fields_dict.product_name?.$input?.trigger("focus"), 0));
			// 左下角那颗"全屏编辑"（官方插槽）：要批量建、或者字段在弹窗里挤，就进二级页面。
			if (!inline) p.edit_all(dialog, t("product.action.fullPage"), url(SECOND), values => {
				// 期初填了几个仓就带几行（D-69：以前只带第一个仓，其余不提示就没了）
				carry = { ...values, __scanned: state.scanned };
			});
			return dialog;
		}

		// ── 二级页面：一次建多个商品 ─────────────────────────────────────────────

		// 与弹窗**同一套字段**（用户 2026-09-22 口径"字段不变"）：列表里露出来的那几列先
		// 横着排，其余字段在原生 Grid 的行展开里 —— 点行左边那个箭头就是完整字段。
		// Grid 自带的「添加行」和勾选列原样保留（那是框架的，勾选是"选中行→批量删除"）。
		// `code` 不放进来：编码由服务端发（弹窗里那格是只读预览；这一页把"本次从哪个号
		// 开始发"写在下面那行提示里）。
		//
		// **露出来的列加起来不能超过 10**：框架的 Grid 一旦 `total_colsize > 10` 就切成
		// "列超限"模式（横向滚动），右侧的列会被切在可视区外 —— 用户看到的就是"后面的字段
		// 都看不到了"。所以只留最常用的四列，其余（单位/库存单位/参考成本/
		// 分类/低库存/批次/有效期/VAT/图片）都在行展开里。
		// 按台管理：同弹窗，只在按台类型的公司、给能改物料的人（开按台要物料修改权）
		const can_track = () => p.unit_tracking() && p.can_edit_master("ERP Product");
		let sync_items = null;  // 期初表的「物料」选项跟着上面的行变（`link_openings`）；没有期初表时是空的
		const grid_fields = () => [
			{ fieldtype: "Data", fieldname: "product_name", label: t("product.field.name"),
				reqd: 1, in_list_view: 1, columns: 3, onchange: () => sync_items?.() },
			{ fieldtype: "Data", fieldname: "code_value", label: t("product.field.codeValue"), onchange: () => sync_items?.(),
				length: 500, in_list_view: 1, columns: 3, description: t("product.field.codeAuto") },
			{ fieldtype: "Currency", fieldname: "unit_price", options: "THB",
				label: t("product.field.price"), in_list_view: 1, columns: 2 },
			{ fieldtype: "Data", fieldname: "unit", label: t("product.field.unit"),
				in_list_view: 1, columns: 1 },
			{ fieldtype: "Currency", fieldname: "default_cost", options: "THB",
				label: t("product.field.cost"), columns: 2 },
			{ fieldtype: "Data", fieldname: "base_unit", label: t("product.field.baseUnit"),
				columns: 2 },
			{ fieldtype: "Link", fieldname: "category", options: "ERP Product Category", label: t("product.field.category"),
				only_select: true, get_query: () => ({ filters: { is_active: 1 } }), columns: 2 },
			{ fieldtype: "Data", fieldname: "attribute", label: t("product.field.attribute"), length: 140,
				columns: 2 },
			{ fieldtype: "Data", fieldname: "internal_code", label: t("product.field.internalCode"), length: 20,
				columns: 2 },
			{ fieldtype: "Float", fieldname: "min_stock", label: t("product.field.minStock"),
				columns: 2 },
			...(can_track() ? [
				{ fieldtype: "Check", fieldname: "track_serial", label: __("serial.track"), columns: 1 },
				{ fieldtype: "Select", fieldname: "serial_kind", label: __("serial.kind"), depends_on: "eval:doc.track_serial", columns: 2,
					options: [{ value: "vehicle", label: __("serial.kind.vehicle") }, { value: "device", label: __("serial.kind.device") }],
					default: p.unit_kind() },
			] : []),
			{ fieldtype: "Check", fieldname: "vat_applicable", label: t("product.field.vat"),
				default: 1, columns: 1 },
			{ fieldtype: "Attach Image", fieldname: "image_url", item_photo: 1, label: t("product.field.image"),
				columns: 2 },
			{ fieldtype: "Attach Image", fieldname: "stock_card", item_photo: 1, label: __("stock.card.title"),
				columns: 2, ...(can_track() ? { depends_on: "eval:!doc.track_serial" } : {}) },
		];

		// 整页的「期初库存」表（D-69）：与弹窗那张同一份字段（`opening_grid`），前面多一列「物料」指上面哪一行。
		// 指的是行自己的记号（`__item`），不是行号：物料行拖动、插行后期初行照样跟着它，显示的行号随之更新；
		// 物料行删了，它的期初行留着、「物料」变空，提交时要人重选或删掉，不悄悄丢。
		let item_seq = 0;
		const item_label = {};
		const opening_table = (warehouse, rows) => {
			const table = opening_grid(warehouse)[1];
			return { ...table, in_place_edit: true, data: rows, fields: [
				{ fieldtype: "Select", fieldname: "item", label: __("Item"), options: [], reqd: 1, in_list_view: 1, columns: 3,
					formatter: value => item_label[value] || "" },
				...table.fields,
			] };
		};
		// 两张表接上：上面一变（加、删、拖、改名称），下面「物料」的选项跟着变
		function link_openings(items, openings) {
			let shown = "";
			const sync = () => {
				const seen = new Set();
				const options = (items.df.data || []).map((row, index) => {
					if (!row.__item || seen.has(row.__item)) row.__item = `item-${++item_seq}`;
					seen.add(row.__item);
					// 选项与格子都按 HTML 画，品名先转义
					return { value: row.__item, label: p.escape([index + 1, row.product_name || row.code_value].filter(Boolean).join(" · ")) };
				});
				const now = JSON.stringify(options);
				if (now === shown) return;
				shown = now;
				Object.keys(item_label).forEach(key => delete item_label[key]);
				options.forEach(option => { item_label[option.value] = option.label; });
				(openings.df.data || []).forEach(row => { if (row.item && !seen.has(row.item)) row.item = ""; });
				const choices = [{ value: "", label: "" }, ...options];
				openings.df.fields.find(field => field.fieldname === "item").options = choices;  // 表还没画出行时，原生只改行上的那份
				openings.update_docfield_property("item", "options", choices);
			};
			// 新加的期初行先指到还没有期初的那件，没有就跟上一行；可以改
			openings.df.on_add_row = () => {
				const rows = openings.df.data, used = new Set(rows.slice(0, -1).map(row => row.item));
				const free = (items.df.data || []).find(row => row.product_name && !used.has(row.__item)) || (rows.length > 1 ? null : items.df.data?.[0]);
				rows[rows.length - 1].item = free?.__item || rows[rows.length - 2]?.item || "";
			};
			// 加、删、拖动最后都走原生 refresh，它会触发 change；格子里打字改名称要等值写进行里，走字段自己的 onchange
			items.wrapper.on("change", sync);
			sync_items = sync;
			sync();
		}

		// `current()`：这次渲染还是最新的一次（`p.routed_page`）；过时的那次不再建表单，免得盖掉已经打开的那份
		async function open_new(current) {
			p.breadcrumbs({ label: __("nav.products"), route: url(),
				trail: [{ label: t("product.action.new"), route: "" }] });
			const lost = carry ? null : await draft?.take(values => values.kind === "page");
			const { opening: carried, ...first } = carry || {};
			if (lost) item_seq = Math.max(item_seq, ...lost.products.map(row => Number(String(row.__item).split("-")[1]) || 0));
			const rows = lost ? lost.products : [{ ...first, __item: `item-${++item_seq}` }];
			const openings = lost ? lost.opening : (carried || []).map(({ warehouse, qty, unit_cost }) => ({ item: rows[0].__item, warehouse, qty, unit_cost }));
			carry = null;
			sync_items = null;
			// 编码由服务端在入库那一刻发；这里只是把"本次从哪个号开始"写进提示给人看。
			const start_code = (await p.call(api + "api_next_product_code")).code;
			// 出现条件同弹窗：能录期初、能改物料、这家公司没接 Express
			const opens = can_open() && p.can_edit_master("ERP Product");
			const warehouse = opens ? await p.place.prefill("opening") : "";
			if (!current()) return;
			form = p.layout(page.main, [
				{ fieldtype: "Section Break" },
				{ fieldtype: "Table", fieldname: "products", label: t("product.new.lines"),
					in_place_edit: true, data: rows, fields: grid_fields() },
				{ fieldtype: "HTML", fieldname: "hint",
					options: `<p class="text-muted">${p.escape(t("product.new.hint"))}${
						start_code ? " " + p.escape(t("product.new.hintCode", start_code)) : ""}</p>` },
				...(opens ? [{ fieldtype: "Section Break" }, opening_table(warehouse, openings)] : []),
			]);
			const grid = form.fields_dict.products.grid;
			const opening = form.fields_dict.opening?.grid;
			if (opening) link_openings(grid, opening);
			const pack = () => ({ kind: "page", products: plain(grid.df.data), opening: plain(opening?.df.data) });
			draft?.away(pack);
			if (lost) { draft.hold(lost); draft.follow(pack); }
			const openings_of = row => (opening ? opening_rows((form.get_value("opening") || []).filter(line => line.item === row.__item)) : []);

			// 扫码入口：Grid 的单元格是框架按行即时建的（一行一控，`make_control` 在框架
			// 内部），塞不进"每格一颗图标"而不改框架代码；这里用 Grid 自己的
			// `.grid-custom-buttons` 官方插槽（DocType 的自定义按钮就挂这儿），
			// 扫码 = 新加一行并把码填进那一行的「条码/二维码」。
			const scan_label = p.escape(t("product.action.scan"));
			const scan_button = $(`<button type="button" class="btn btn-default btn-xs pearnly-scan-icon"
				title="${scan_label}" aria-label="${scan_label}">${SCAN_ICON}</button>`);
			grid.wrapper.find(".grid-custom-buttons").append(scan_button);
			scan_button.on("click", () => {
				if (!p.scan_supported()) return frappe.msgprint(t("product.scan.unsupported"));
				return p.scan({ kind: "all", on_result: async (code, details) => {
					grid.add_new_row();
					const row = grid.df.data[grid.df.data.length - 1];
					row.code_value = code;
					row.__scanned = details?.kind || null;
					grid.refresh();
					const taken = await flag_taken(code, "", null);
					p.scan_result_sound(!taken);
				} });
			});
			// 手打或扫码枪打进表格那一格：回车或改完就查重（与摄像头扫码同一时机，录制问题 #6）。
			const checked = new Set();
			grid.wrapper.on("change keydown", "input[data-fieldname='code_value']", event => {
				if (event.type === "keydown" && event.key !== "Enter") return;
				const code = String(event.target.value || "").trim();
				if (!code || checked.has(code)) return;
				checked.add(code);
				void flag_taken(code, "", null);
			});

			// Grid 的数字格读不出"空"（原生 Float/Currency 控件空值就是 0），所以这里按
			// "0 = 没设"处理：与弹窗里留空（null）落到同一个结果，免得快录出来的商品被记成
			// "设过价为 ฿0"（收银台的零元闸读的就是这个标记）。要一个真的 ฿0 就用弹窗填。
			const row_payload = row => ({
				product_name: row.product_name,
				unit: row.unit,
				base_unit: row.base_unit,
				category: row.category,
				attribute: row.attribute,
				internal_code: row.internal_code,
				unit_price: Number(row.unit_price) > 0 ? row.unit_price : null,
				default_cost: Number(row.default_cost) > 0 ? row.default_cost : null,
				min_stock: row.min_stock,
				vat_applicable: row.vat_applicable,
				image_url: row.image_url,
				...(row.stock_card && !row.track_serial ? { stock_card: row.stock_card } : {}),
				...code_payload(row.code_value, row.__scanned),
				...(openings_of(row).length ? { opening: openings_of(row) } : {}),
			});

			async function submit_all() {
				const rows = (form.get_value("products") || []).filter(row =>
					String(row.product_name || "").trim() || String(row.code_value || "").trim());
				if (!rows.length) {
					return frappe.msgprint({ title: t("product.action.new"), indicator: "orange",
						message: t("product.notice.nothingToSave") });
				}
				// 填了数量却没指到要建的物料的期初行：停下来让人选，不丢
				const known = new Set(rows.map(row => row.__item));
				if (opening && (form.get_value("opening") || []).some(line => Number(line.qty) > 0 && !known.has(line.item))) {
					return frappe.msgprint({ title: t("product.field.opening"), indicator: "orange", message: __("Please select an Item") });
				}
				let done = 0;
				const failed = [];
				for (const row of rows) {
					let saved;
					try {
						saved = await p.call(api + "api_create_product", row_payload(row), "POST");
						done += 1;
						grid.df.data = grid.df.data.filter(line => line !== row);  // 建好一件去掉一件：半路被回收，填回来的不含已经建好的
						draft?.refresh();
					} catch (error) { globalThis.pearnlyCaught?.(error, "products");
						// 服务端已经用 msgprint 说了原因；这里只把这一行留在表里让人改。
						if (!error?._server_messages && !error?.responseJSON) console.error(error);
						failed.push(row);
						continue;
					}
					// 物料已经建好：开按台没成也不把这一行留在表里，免得再提交重复建（原因服务端已提示，可在物料里再开）
					if (can_track() && Number(row.track_serial)) {
						try { await toggle_serial(saved.name, 0, 1, row.serial_kind || p.unit_kind()); }
						catch (error) { globalThis.pearnlyCaught?.(error, "products"); }
					}
				}
				// 建成功的从表里去掉，免得再点一次提交重复建。
				if (opening) {
					// 建成的物料，期初已一起入账：它的期初行跟着去掉；没建成的留在原处
					const kept = new Set(failed.map(row => row.__item));
					opening.df.data = (opening.df.data || []).filter(line => !known.has(line.item) || kept.has(line.item));
					opening.refresh();
				}
				grid.df.data = failed;
				grid.refresh();
				if (!failed.length) {
					p.success(t("product.notice.savedCount", done), "click");
					await list?.reload();
					p.redirect_up(root);
					return;
				}
				frappe.msgprint({ title: t("product.action.new"), indicator: "orange",
					message: t("product.notice.partial", done, failed.length) });
			}

			page.set_primary_action(t("product.action.submit"), () => void submit_all());
		}

		// Excel 导入：走原生上传组件（它负责落 File 记录、限制类型与大小），
		// 传完拿 file_url 交给服务端解析入库。只收本机文件 —— 导入读的是客户手里那张表，
		// 库里已有的文件、摄像头拍照都不是这条路的输入。
		function open_import() {
			let file_url = "";
			const dialog = p.dialog(
				t("product.action.import"),
				[
					{ fieldtype: "HTML",
						options: `<p class="text-muted">${p.escape(t("product.import.hint"))}</p>` },
					{ fieldtype: "Button", fieldname: "pick", label: t("product.import.pick"),
						click: () => {
							new frappe.ui.FileUploader({
								allow_multiple: false,
								allow_web_link: false,
								allow_google_drive: false,
								allow_take_photo: false,
								disable_file_browser: true,
								allow_toggle_private: false,
								make_attachments_public: false,
								restrictions: {
									allowed_file_types: [".xlsx"],
									max_file_size: 5 * 1024 * 1024,
								},
								on_success: (file) => {
									file_url = file.file_url;
									dialog.set_value("file_name", file.file_name);
								},
							});
						} },
					{ fieldtype: "Data", fieldname: "file_name",
						label: t("product.field.importFile"), read_only: 1 },
					{ fieldtype: "Button", fieldname: "template",
						label: t("product.import.template"), click: () => {
							// 模板是服务端现生成的（表头跟着站点语言走），走下载口拿，
							// 不在租户里留 File 记录。
							void p.export_file("pearnly_erp_portal.products.service.api_import_template");
						} },
				],
				t("product.action.import"),
				async (_values, d) => {
					let result = await p.call(api + "api_import_products", { file_url }, "POST");
					d.hide();
					if (result.job) result = await p.import_progress(result, t("product.action.import"));
					if (result.status === "failed") return list?.reload();
					p.success(t("product.notice.imported", result.created), "click");
					if (result.failed) {
						frappe.msgprint({
							title: t("product.action.import"),
							indicator: "orange",
							message: t("product.notice.importSkipped", result.failed) + "<br>"
								+ result.errors.map((row) =>
									`${p.escape(row.row)}: ${p.escape(row.error)}`).join("<br>"),
						});
					}
					await list?.reload();
				},
			);
		}

		// 查看/编辑：**原生弹窗**（用户 2026-09-22 口径：查看是弹窗）。
		// 来由能点开那张单（采购 / 销售自动建、盘点新建；目标由服务端 `origin_open` 给，读不到的不给，12-12）：链接由那一格的
		// `formatter` 画（见 `product_fields`），这里接点击
		function origin_link(dialog, existing) {
			if (!existing.origin_open) return;
			dialog.$wrapper.on("click", "a[data-pearnly-origin]", event => {
				event.preventDefault();
				void p.open_source(existing.origin_open);
			});
		}

		async function open_detail(row, lost = null) {
			const existing = await p.call(api + "api_get_product", { name: row.name });
			const can_write = p.can_edit_master("ERP Product");
			const { fields, state } = product_fields(existing);
			refill(fields, lost);
			const dialog = p.dialog(
				existing.product_name,
				fields,
				t("product.action.submit"),
				async (values, d) => {
					const payload = normalize({ ...values, ...code_changes(state, values) });
					// 没换过的不交：打开以后库存单那边可能已经换了新的，别拿旧的盖回去。清掉的要交空的（取值时空格子会被丢掉）
					for (const key of ["image_url", "stock_card"]) {
						const now = dialog.fields_dict[key]?.get_value() || "", before = existing[key] || "";
						if (!dialog.fields_dict[key] || values.track_serial && key === "stock_card" || now === before) delete payload[key];
						else payload[key] = now;
					}
					await p.call(api + "api_update_product", { name: existing.name, ...payload }, "POST");
					if (p.unit_tracking() && !await toggle_serial(existing.name, existing.track_serial, values.track_serial, values.serial_kind)) return;
					d.hide();
					p.success(t("product.notice.saved", values.product_name), "click");
					await inline?.on_saved?.({...existing, ...values});
					await list?.reload();
				},
			);
			dialog.$wrapper.find(".modal-dialog").addClass("modal-lg");
			p.photo_thumb(dialog.fields_dict.image_url, { url: existing.image_url, thumb: existing.image_thumb });
			if (dialog.fields_dict.stock_card) p.photo_thumb(dialog.fields_dict.stock_card, { url: existing.stock_card, thumb: existing.stock_card_thumb });
			else p.stock_card_view(dialog.fields_dict.stock_card_view.$wrapper, existing.stock_card, existing.stock_card_thumb);
			// 按台管理的商品：看这件的每一台（服务端分页）
			if (existing.track_serial && p.unit_tracking()) dialog.add_custom_action(__("serial.units"), () => open_units(existing));
			origin_link(dialog, existing);
			if (can_write) {
				// 填回的两格图片：那时没动过的照现在的（这期间库存单可能刚加了一张），不然会当成人清掉、换掉的
				const pictures = { image_url: existing.image_url || "", stock_card: existing.stock_card || "" };
				if (lost?.pictures) Object.keys(pictures).forEach(key => {
					if (key in lost.values && (lost.values[key] || "") === lost.pictures[key]) lost.values[key] = pictures[key];
				});
				const placed = lost && put_back(dialog, state, lost);
				keep(dialog, () => ({ kind: "edit", name: existing.name, values: p.form_draft.values(dialog), scanned: state.scanned, pictures }), lost);
				await placed;
			}
			if (!can_write) dialog.get_primary_btn().prop("disabled", true);
			if (can_write && !existing.express_code) attach_scan_icon(dialog, state, existing.name);  // 条码只认 Express
			// 由 Express 同步来的档：Express 里有的栏位只认 Express（服务端 `express.locks` 同一份清单兜底）
			if (existing?.express_code) {
				["product_name", "code", "internal_code", "code_value", "barcode", "base_unit", "unit", "unit_price", "is_active"].forEach(key => dialog.fields_dict[key] && dialog.set_df_property(key, "read_only", 1));
			}
			return dialog;
		}

		// ── 路由 ────────────────────────────────────────────────────────────────

		async function render(rest, current) {
			p.clear_page(page);
			list = null; form = null;
			draft?.away(null); draft?.clear();  // 自己占着时换了页 = 不要了
			if (!rest.length) {
				await open_list();
				const lost = can_create || p.can_edit_master("ERP Product") ? await draft?.take(values => values.kind !== "page") : null;
				if (!lost || !current()) return;
				try {
					if (lost.kind === "edit") await open_detail({ name: lost.name }, lost);
					else if (can_create) await open_quick(lost);
				} catch (error) {  // 填不回来（那件已经不在、看不到了）：原因框架已经说了，存着的删掉，不每次进来都再说一遍
					draft.hold(lost); draft.clear();
					throw error;
				}
				return;
			}
			if (rest[0] !== SECOND || !can_create) { p.redirect_up(root); return; }
			await open_new(current);
		}

		if (inline) return inline.name ? open_detail({name: inline.name}) : open_quick();

		const show = p.routed_page({ wrapper, root, render });
		$(wrapper).on("hide", () => { draft.away(null); draft.clear(); });
		await show();
	};
	p.link_editors["ERP Product"] = async context =>
		p.products(null, await p.texts("product."), null, context);
	p.link_editors["ERP Product"].label = __("Item");

	// 物料分类（`products/categories.py`）：没有自己的页，选择框里「新建」与箭头原地开这张小弹窗。新建要物料修改权或盘点
	// 录入权；改名 / 停用只给物料修改权（服务端判，这里按服务端回的 `can_edit` 置只读）。
	p.link_editors["ERP Product Category"] = async context => {
		const t = await p.texts("product.");
		const api = "pearnly_erp_portal.products.categories.";
		const row = context.name ? await p.call(api + "api_get_category", { name: context.name }) : null;
		const dialog = p.dialog(t("product.field.category"), [
			{ fieldtype: "Data", fieldname: "category_name", label: t("product.field.category"), reqd: 1, length: 140,
				default: row ? row.category_name : (context.initial || "") },
			...(row ? [{ fieldtype: "Check", fieldname: "is_active", label: __("Active"), default: Number(row.is_active) }] : []),
		], __("Save"), async (values, d) => {
			const saved = await p.call(api + (row ? "api_update_category" : "api_create_category"),
				row ? { name: row.name, ...values, is_active: values.is_active ? 1 : 0 } : values, "POST");
			d.hide();
			p.success(__("Saved"), "click");
			await context.on_saved?.(saved);
			// 从分类格里点「新建」建的：建好就选上（同官方快速录入），不用再打一遍
			if (!row && context.control?.set_value) await context.control.set_value(saved.name);
		});
		if (row && !row.can_edit) {
			Object.values(dialog.fields_dict).forEach(field => dialog.set_df_property(field.df.fieldname, "read_only", 1));
			dialog.get_primary_btn().prop("disabled", true);
		}
		return dialog;
	};
	p.link_editors["ERP Product Category"].label = __("product.field.category");
})();
