/* 盘点：任务（快照 + 追加式记录 + 差异过账）。
 *
 * 形状照旧项目 Cowork/LINE 那套盘点搬：开一份任务把账面冻结成快照行，员工扫一次记一条
 * （可改可撤销，实盘合计 = 未撤销之和），结束盘点锁住记录，最后过账把差异落成流水。
 * 手机那一侧（LINE）走 `/stocktake` 那个页面，提交进的是同一批接口。
 *
 * 仅任务列表/盘点工作台两级路由；记录用原生弹窗。结束与库存调整在同一事务完成。
 */
(() => {
	const p = frappe.pearnly;
	const root = "pearnly-stock-count";
	const url = (name) => "/desk/" + [root, name]
		.filter(Boolean).map(encodeURIComponent).join("/");

	// 多级面包屑那套（含窄屏 `menu_items`）在共享层 `p.breadcrumbs`，商品/出入库/收发存
	// 用的是同一份；这里只把盘点自己的路径拼出来。
	p.stockCountBreadcrumbs = ({ name, title, entries = false, report = false } = {}) => {
		const trail = [];
		if (name) trail.push({
			label: title || name,
			route: entries || report ? url(name) : "",
		});
		if (entries) trail.push({ label: __("stock.count.entries"), route: "" });
		if (report) trail.push({ label: __("stock.board.title"), route: "" });
		p.breadcrumbs({ label: __("nav.stockCount"), route: url(), trail });
	};

	p.stockCount = async (page, t, wrapper) => {
		const api = "pearnly_erp_portal.inventory.api.";
		const w = (key, ...args) => t(`stock.workbench.${key}`, ...args);
		let list, table, count, state, table_host, conflict;
		let sequence = 0, refresh_sequence = 0, item_filter = "all", search, filter;
		// 多人分区盘点（用户 2026-10-15："a 在 a 仓库盘某类商品，b 在某仓库盘某类商品"）：
		// 每人选自己负责的「仓库 / 类别」，表格与进度只看这一片；没选时上面列出各区进度和谁在盘。
		let scope_warehouse, scope_category, area_host, area_table, scoping = false, shown_screen;
		// 自己刚保存过：服务端也会推给本人（另一台设备要刷新），这一页 3 秒内就不再重取一遍。
		let saved_at = 0;
		const own_refresh = () => { saved_at = Date.now(); return refresh(); };
		const BLANK = "\u0000";
		const area_of = row => row.warehouse_name || BLANK;
		// 分类是物料分类主档的名称（服务端 `list_items` 给名称，岳父 11-01 起可以是文字，例如尺寸）；没设分类的归「空」。
		const category_label = value => value === BLANK ? t("stock.count.blank") : value;
		const scope = () => ({ warehouse: scope_warehouse?.get_value() || "", category: scope_category?.get_value() || "" });
		const in_scope = row => {
			const chosen = scope();
			return (!chosen.warehouse || area_of(row) === chosen.warehouse)
				&& (!chosen.category || (row.category || BLANK) === chosen.category);
		};
		// 手机竖屏只留四列；横屏 / 平板收成六列按比例铺满；电脑上全列。转屏跨档就重画。
		const screen = () => window.matchMedia("(max-width: 575px)").matches ? "phone"
			: window.matchMedia("(max-width: 991px)").matches ? "compact" : "full";
		// 已结束（还没调整）/ 已过账（物料调整单已提交入账，岳父 11-06）
		const status_text = task => task.status === "Active" ? t("stock.count.statusActive")
			: task.status === "Posted" ? t("stock.count.statusPosted") : t("stock.count.statusClosed");
		const open_detail = name => frappe.set_route(root, name);
		const qty = value => value == null ? "—" : p.number(value);
		// 有差异的地方标红：色值与差异看板、导出表同一个红（框架的 `--red-600`），
		// 桌面表格与 Excel 因此看到的是同一处红（用户 2026-09-22 口径）。
		const danger = value => `<span style="color: var(--red-600)">${value}</span>`;
		// 表格选项：列头菜单只留排序（"移除栏 / 冻结"由 core `p.table_menu` 去掉），
		// 所以这里不再需要给 Freeze/Unfreeze 补译文。
		const table_options = () => ({
			language: frappe.boot.lang,
			translations: frappe.utils.datatable.get_translations(),
		});
		const active = () => state?.task.status === "Active" && state.can_write;
		function clear() {
			list?.destroy(); table?.destroy(); area_table?.destroy();
			list = table = area_table = null;
			// Page owns the native filter row inside main; retain it across routes.
			page.page_form.detach();
			page.main.empty().append(page.page_form).removeClass("layout-main-list list-view");
			page.clear_fields(); page.fields_dict = {};
			page.hide_form();
			p.clear_actions(page); page.clear_indicator();
		}
		async function show_route() {
			const route = frappe.get_route();
			if (route[0] !== root) return;
			if (route.length > 2) { frappe.set_route(root, route[1]); return; }
			const request = ++sequence; ++refresh_sequence;
			count = route[1] || null;
			state = null; item_filter = "all";
			clear(); p.stockCountBreadcrumbs({ name: count });
			if (!count) { open_list(); return; }
			await frappe.require("report.bundle.js");
			if (request !== sequence) return;
			search = page.add_field({ fieldtype: "Data", fieldname: "search", label: t("stock.field.search"),
				change: () => render_data() });
			filter = page.add_field({ fieldtype: "Select", fieldname: "only", label: t("stock.count.filter"),
				options: ["all", "uncounted", "differences"].map(value => ({ value, label: t(`stock.count.filter.${value}`) })),
				change: () => { item_filter = filter.get_value(); render_data(); } });
			scope_warehouse = page.add_field({ fieldtype: "Select", fieldname: "scope_warehouse",
				label: t("stock.col.warehouse"), change: () => choose_scope() });
			scope_category = page.add_field({ fieldtype: "Select", fieldname: "scope_category",
				label: t("stock.col.category"), change: () => choose_scope() });
			// 库存被别的业务改过时要重盘：这条警告原先挂在汇总卡片里，卡片删掉后直接排在表格上方
			// （空字符串时不留任何痕迹）。
			conflict = $("<p class='text-danger'></p>").appendTo(page.main);
			// 手机上框架把表格滚动区强制成一整屏高，这张小表在 product.css 里按行数定高。
			area_host = $("<div class='report-wrapper pearnly-stock-areas mb-4'>").hide().appendTo(page.main);
			area_host.on("click", ".dt-row", event => {
				const key = $(event.currentTarget).find("[data-count-area]").attr("data-count-area");
				if (key == null) return;
				event.preventDefault();
				const [warehouse, category] = JSON.parse(key);
				void pick_scope(warehouse, category);
			});
			table_host = $("<div class='report-wrapper'>").appendTo(page.main);
			table_host.on("click", ".dt-row", event => {
				if ($(event.target).closest(".dt-dropdown, input, select, button").length || window.getSelection()?.toString()) return;
				const name = $(event.currentTarget).find("[data-count-row]").attr("data-count-row");
				if (!name) return;
				event.preventDefault();
				const row = state.items.find(r => r.name === name);
				if (row) void records(row);
			});
			await refresh();
			// 从 LINE 普通内置浏览器转到 LIFF 时带着 `pearnly_liff=scan`：接着开扫码（LINE 会弹原生相机授权）。
			// 开了就改回 `pearnly_liff=1`（还在 LIFF 里，刷新不再自动开、也不再转）。
			const params = new URLSearchParams(window.location.search);
			if (params.get("pearnly_liff") === "scan" && request === sequence && active()) {
				params.set("pearnly_liff", "1");
				window.history.replaceState(null, "", window.location.pathname + (params.size ? `?${params}` : ""));
				void entry_form(null, true, null, true);
			}
		}
		function open_list() {
			// 选中若干个**进行中**的盘点 → 右上角出现"删除选中"。已结束/已过账的盘点只能查看
			// （服务端 `delete_count` 也只在 Active 时放行），所以那几行会让按钮禁用并说明原因。
			const selection = p.selection_action({
				page, list: () => list,
				// 只在**列表那一级**挂这颗主按钮：列表的异步刷新有可能在我们已经切进任务页之后
				// 才落地，那一笔 paint 会把"新建盘点"挂到只读的任务页右上角（实测抓到过）。
				empty: () => {
					if (frappe.get_route().length !== 1) return;
					page.set_primary_action(t("stock.count.new"), open_new);
				},
				label: rows => t("stock.count.deleteSelected", rows.length),
				when: row => row.status === "Active",
				reason: () => t("stock.count.deleteBlocked"),
				confirm: rows => t("stock.count.deleteConfirm", rows.length),
				run: async rows => {
					for (const row of rows) {
						await p.call(api + "api_stock_count_delete", { name: row.name }, "POST");
					}
				},
				success: rows => t("stock.count.deleted", rows.length),
				// 删除这一声和"保存成功"不同（官方批量删除也是 `delete` 那一声）。
				sound: "delete",
			});
			list = p.list({ page, doctype: "ERP Stock Count", selectable: true, on_selection: selection,
				compact_columns: true,
				on_open: row => open_detail(row.name),
				empty_action: { label: t("stock.count.new"), action: open_new },
				// 列头点一下排序（`sort_fields` 声明服务端认的字段，见 core `p.list`）。
				// 仓库列显示的是仓库名（由 link 名翻出来），排 link 名没意义，所以它不在这里。
				sort_fields: ["title", "status", "item_total", "counted_total",
					"difference_total", "creation"],
				load: async ({ start, page_length, sort_by, sort_order }) => {
					const [items, total] = await Promise.all([
						p.call(api + "api_list_stock_counts",
							{ start, limit: page_length, sort_by, sort_order }),
						p.call(api + "api_stock_count_total"),
					]); return { items, total };
				}, columns: [
					// `compact_columns` + 每列 width/min_width：框架默认给每列 `min-width: 150px`
					// 且不收缩，七列就要 1050px —— 窗口窄一点，最右边那列（创建时间）就被挤出
					// 可视区、只剩一串省略号（用户 2026-09-22："那个时间被截断了"）。这里的写法
					// 与花名册那份列表一致：给出宽度与下限，让列能收缩到都看得见。
					{ fieldname: "title", width: 220, min_width: 160, label: t("stock.count.name") },
					{ fieldname: "status", width: 100, min_width: 80, label: t("stock.col.status"),
						format: (_v, row) => status_text(row) },
					{ fieldname: "warehouse_name", width: 130, min_width: 100, label: t("stock.col.warehouse") },
					{ fieldname: "item_total", width: 80, min_width: 64, label: t("stock.count.rows") },
					{ fieldname: "counted_total", width: 90, min_width: 72, label: t("stock.count.countedRows") },
					// 有差异的任务把这格标红（同一处红：差异看板 / 工作台 / 导出表）。
					// 列表这一层只出转义文本（塞 HTML 会被显示成标记），颜色走 `cell_class`。
					{ fieldname: "difference_total", width: 90, min_width: 72, label: t("stock.count.differenceRows"),
						cell_class: value => Number(value) ? "pearnly-difference" : "" },
					// 创建时间是库里的 datetime（带秒与微秒），直接显示会被截成一串省略号 ——
					// 按"日期 时:分"显示（用户 2026-09-22 口径："那个时间格式不对"）。
					{ fieldname: "creation", width: 160, min_width: 148, label: t("stock.count.createdAt"),
						format: value => p.datetime_text(value) },
				] });
			page.set_primary_action(t("stock.count.new"), open_new);
		}
		async function refresh() {
			const request = ++refresh_sequence, name = count;
			const result = await p.call(api + "api_stock_count_review", { name });
			if (request !== refresh_sequence || count !== name || frappe.get_route()[0] !== root) return;
			state = result;
			p.stockCountBreadcrumbs({ name, title: state.task.title });
			p.clear_actions(page);  // 页内切单：连「⋯」菜单里的旧按钮一起清（验收 10-27）
			await scope_options();
			headline();
			// 进行中的任务只留结束盘点 + 右边那颗开始盘点（用户 2026-09-22 口径；10-07 起所有界面不放刷新按钮）。
			// 已结束的是只读态 —— 之前定过"结束后只可查看和导出"，所以那一档只留导出。
			// 打印（打印第二批）：进行中打点数表（盲盘，不印账面数），结束后打结果表
			page.add_inner_button(__("Print"), () => print_options(name));
			if (active()) {
				page.set_primary_action(t("stock.count.start"), () => entry_form(null, true));
				page.add_inner_button(t("stock.count.close"), finish);
			} else {
				page.add_inner_button(t("stock.action.export"), () => void p.export_dialog({title: t("stock.action.export"),
					method: `${api}api_stock_count_export`, args: params => ({name, ...params}), fields: range_fields}));
				// 结束后差异生成物料调整单草稿，人改完提交才入账（岳父 11-06）；有了就打开那一张
				if (state.task.adjustment)
					page.add_inner_button(__("nav.stockAdjust"), () => frappe.set_route("pearnly-stock-adjust", state.task.adjustment));
				else if (state.task.status === "Closed" && state.can_write)
					page.add_inner_button(t("stock.count.adjust"), adjust_products);
				// 以前的盘点（整份轧差写进 Express 的盘点调整 TK）：同采购 / 出入库单同一个 Express 弹窗（状态、单号、原因、再写一次）
				if (state.task.ledger_state)
					page.add_inner_button(__("Express"), () => p.express("ERP Stock Count", name, () => void show_route()));
			}
			await render_data();
		}
		// 打印 / PDF / Excel 按同一份筛选出（用户 10-29）：只看全部 / 未盘 / 有差异、仓库、库位；进行中默认点数表（盲盘），
		// 有库存管理权的可选核对表（账面 / 实点 / 差异，服务端 `count_mode` 同样核权限）
		// 两处同一份：结束后的「导出」弹窗、打印弹窗
		function range_fields() {
			const warehouses = [...new Map(state.items.map(row => [row.warehouse, row.warehouse_name || row.warehouse])).entries()];
			return [
				p.export_dialog.choice("only", t("stock.board.only"), [{ value: "", label: t("stock.count.filter.all") },
					{ value: "uncounted", label: t("stock.count.rowUncounted") }, { value: "differences", label: t("stock.count.rowDifference") }]),
				...(warehouses.length > 1 ? [p.export_dialog.choice("warehouse", t("stock.col.warehouse"),
					[{ value: "", label: t("stock.count.filter.all") }, ...warehouses.map(([value, label]) => ({ value, label }))])] : []),
			];
		}
		function print_options(name) {
			const fields = [
				...(active() && state.can_check ? [{ fieldtype: "Select", fieldname: "mode", label: __("Print Format"), default: "",
					options: [{ value: "", label: t("stock.print.sheet") }, { value: "check", label: t("stock.print.check") }] }] : []),
				...range_fields(),
			];
			const chosen = d => Object.fromEntries(["mode", "only", "warehouse"].map(key => [key, d.get_value(key)])
				.filter(([, value]) => value && value !== "all"));
			const d = p.dialog(__("Print"), fields, __("Print"), async values => {
				p.trade.print("ERP Stock Count", name, "Pearnly Stock Count", chosen(d));
				d.hide();
			});
			d.add_custom_action(__("PDF"), () => p.trade.print("ERP Stock Count", name, "Pearnly Stock Count", chosen(d), { pdf: true }));
			d.add_custom_action(t("stock.action.export"), () => void p.export_dialog.request(d, `${api}api_stock_count_export`, { name, ...chosen(d) }));
		}
		// 进度那一行：选了范围就只算这一片（数法与服务端的任务合计相同：有实盘且数量不等才算差异）。
		function headline() {
			const rows = state.items.filter(in_scope);
			const chosen = scope().warehouse || scope().category;
			const counted = chosen ? rows.filter(r => r.counted).length : state.task.counted_total;
			const total = chosen ? rows.length : state.task.item_total;
			const differences = chosen ? rows.filter(r => r.counted && Number(r.difference) !== 0).length
				: state.task.difference_total;
			page.set_indicator(t("stock.count.headline", status_text(state.task), counted, total, differences),
				active() ? "orange" : "green");
		}
		// 范围选项来自这份盘点自己的行；只有一个值时不出现。上次在这份盘点上选的范围记在本机。
		const scope_key = () => `pearnly-stocktake-scope:${count}`;
		async function scope_options() {
			const label = value => value === BLANK ? t("stock.count.blank") : value;
			const fill = async (control, values, chosen, name = label) => {
				const options = [...new Set(values)].sort((a, b) => name(a).localeCompare(name(b), undefined, { numeric: true }));
				// 「不限」那一项就显示字段名（仓库 / 类别），一眼看得出这一格在选什么。
				control.df.options = [{ value: "", label: control.df.label },
					...options.map(value => ({ value, label: name(value) }))];
				control.df.hidden = options.length > 1 ? 0 : 1;
				control.refresh();
				await control.set_value(options.length > 1 && options.includes(chosen) ? chosen : "");
			};
			let saved = {};
			try { saved = JSON.parse(localStorage.getItem(scope_key()) || "{}") || {}; } catch (_error) { /* Private mode. */ }
			const chosen = scope().warehouse || scope().category ? scope() : saved;
			scoping = true;
			try {
				await fill(scope_warehouse, state.items.map(area_of), chosen.warehouse);
				await fill(scope_category, state.items.map(r => r.category || BLANK), chosen.category, category_label);
			} finally { scoping = false; }
		}
		function choose_scope() {
			if (scoping || !state) return;
			try { localStorage.setItem(scope_key(), JSON.stringify(scope())); } catch (_error) { /* Private mode. */ }
			headline();
			void render_data();
		}
		async function pick_scope(warehouse, category) {
			scoping = true;
			try {
				if (!scope_warehouse.df.hidden) await scope_warehouse.set_value(warehouse);
				if (!scope_category.df.hidden) await scope_category.set_value(category);
			} finally { scoping = false; }
			choose_scope();
		}
		// 各区进度：按「仓库 · 类别」分组，已盘 / 行数、差异、谁在盘（从有效记录推出，不另设指派）。
		// 只在没选范围、而且不止一个区时出现；点一行就把范围切到那个区。
		async function render_areas() {
			area_table?.destroy(); area_table = null;
			area_host.empty().hide();
			const chosen = scope();
			const by_category = !scope_category.df.hidden;
			const by_warehouse = !scope_warehouse.df.hidden;
			if (chosen.warehouse || chosen.category) return;
			const owner = new Map(state.items.map(r => [r.name, r]));
			const areas = new Map();
			for (const row of state.items) {
				const key = JSON.stringify([area_of(row), by_category ? row.category || BLANK : ""]);
				if (!areas.has(key)) areas.set(key, { rows: 0, counted: 0, differences: 0, people: new Set() });
				const area = areas.get(key);
				area.rows += 1;
				if (row.counted) area.counted += 1;
				if (row.counted && Number(row.difference) !== 0) area.differences += 1;
			}
			for (const entry of state.entries) {
				const row = owner.get(entry.item);
				if (!row || entry.voided) continue;
				areas.get(JSON.stringify([area_of(row), by_category ? row.category || BLANK : ""]))?.people.add(entry.counted_by_name);
			}
			if (areas.size < 2) return;
			const label = value => value === BLANK ? t("stock.count.blank") : value;
			const size = screen();
			// 按行数 × 行高给这张小表定高：手机上框架会用 `!important` 把它盖成一整屏（见 product.css）。
			// 先按常见行高预设（表格按容器高度决定画几行，0 高就一行都不画），画完再按实际行高校正。
			const fit = height => area_host[0].style.setProperty("--pearnly-areas-height", `${Math.ceil(height * areas.size) + 2}px`);
			fit(40);
			area_host.show();
			area_table = await p.table(area_host, [
				{ name: w("area"), width: size === "full" ? 260 : 4, format: value => value },
				{ name: t("stock.count.countedRows"), width: size === "full" ? 110 : 2 },
				{ name: t("stock.count.differenceRows"), width: size === "full" ? 110 : 2, format: value => value },
				// 手机上也照电脑四列（11-30 第二步：手机与电脑同列同序，放不下由表格自己横滑，`p.table` 手机版式）
				{ name: t("stock.count.countedBy"), width: size === "full" ? 260 : 3 },
			], [...areas].map(([key, area]) => {
				const [warehouse, category] = JSON.parse(key);
				// 只有一个仓时区名只写类别，只有一种类别时只写仓库（手机上不被截断）。
				const name = [by_warehouse || !category ? label(warehouse) : "", category ? category_label(category) : ""]
					.filter(Boolean).join(" · ");
				const cells = [`<a href="#" data-count-area="${p.escape(key)}">${p.escape(name)}</a>`,
					`${area.counted} / ${area.rows}`, area.differences ? danger(area.differences) : "0"];
				cells.push(p.escape([...area.people].join(", ")));
				return cells;
			}), { ...table_options(), ...(size === "full" ? {} : { layout: "ratio" }) });
			const row = area_host.find(".dt-body .dt-row")[0]?.getBoundingClientRect().height;
			if (row) fit(row);
		}
		function entry_form(row = null, continuous = false, entry = null, scan = false) {
			return p.stockCountEntry({ count, t, row, entry, continuous, scan, on_saved: own_refresh,
				on_done: () => filter?.set_value("differences") });
		}
		// 明细表的列键（选列 / 冻结按键记，见 render_data）；第一列物料名称总显示
		const COLUMN_KEYS = ["name", "code", "barcode", "book_position", "actual_positions", "unit", "book", "sheet_book", "counted", "diff", "diff_value", "status"];
		const DETAIL_PICK = { doctype: "ERP Stock Count Item", scope: "pearnly-stock-count:detail" };
		// 明细搜索框：口径同服务端 `count._row_found`（字段同全部物料搜索框 `masters.search_rules`）——行上几格、实际仓位与物料现在的
		// 可搜字段（`search_values`）连成一串，按顺序含全部词（以前整串包含能搜到的照样搜到）；售卖单位条码（`unit_barcodes`）完全相同
		const in_order = (value, words) => {
			const hay = String(value || "").toLowerCase();
			let at = 0;
			for (const word of words) { at = hay.indexOf(word, at); if (at < 0) return false; at += word.length; }
			return true;
		};
		function detail_found(r, q) {
			const words = q.split(/\s+/).filter(Boolean);
			// 规则同服务端 `count._row_found`：每个词都要有，不论先后；同一个值只接一次
			const joined = [...new Set([r.product_name, r.code, r.barcode, r.category, r.attribute, r.actual_positions, ...(r.search_values || [])]
				.filter(Boolean).map(String))].join(" ");
			return in_order(joined, words) || words.every(word => joined.toLowerCase().includes(word))
				|| (r.unit_barcodes || []).some(code => String(code).toLowerCase() === words.join(" "));
		}
		async function render_data() {
			if (!state || !table_host || !table_host[0].isConnected) return;
			// 最上面那张四格汇总卡片已按用户口径删掉；任务进度仍在页面指示器上
			// （`进行中 · 已盘点 x / y · 差异 z`），每个数字与差异明细在明细表里。
			conflict.text(state.conflicts.length ? w("stockChanged") : "");
			await render_areas();
			if (!table_host[0].isConnected) return;
			const q = (search?.get_value() || "").trim().toLowerCase();
			const rows = state.items.filter(r => in_scope(r) && (!q || detail_found(r, q))
				&& (item_filter !== "uncounted" || !r.counted)
				&& (item_filter !== "differences" || r.counted && (Number(r.difference) || r.location_difference)));
			table?.destroy(); table = null;
			if (!rows.length) {
				const empty = $(frappe.views.ListView.prototype.get_no_result_message.call({ doctype: "ERP Stock Count Item",
					meta: { description: __("Nothing to show") }, can_create: active(), get_documentation_link: () => "" }));
				empty.find(".btn-new-doc").text(w("record")).on("click", () => entry_form());
				table_host.empty().append(empty); return;
			}
			// 手机上（用户 2026-09-26：11 列挤成一堆看不了）只留盘点时要看的四列：物料、账面、实际、差异；
			// 编码 / 条码 / 仓位 / 单位 / 金额 / 状态点物料名进去看。仍是同一张官方表格，只是列少了，
			// 并按比例铺满屏宽（ERP 录制问题 #22：五列定宽加起来比手机屏宽，物料名被挤得只剩两个字）。
			// 横屏 / 平板（用户 2026-10-15："旋转横屏后表格也没显示完整"）以前直接给电脑版 11 列定宽，
			// 现在收成六列（物料、账面位置、账面、实际、差异、状态）按比例铺满；转屏跨档时重画。
			// 状态并进物料名：这一行有问题（差异、位置不对、要重盘）物料名标红。
			const size = screen();
			shown_screen = size;
			const narrow = size === "phone";
			// `fit`：[电脑定宽, 横屏比例, 竖屏比例]，null 表示这一档不显示。
			// 上传来的盘点多一列「表格账面数量」：差异按系统库存算，两边不一样时看得到（用户 12-31）
			const from_sheet = state.items.some(row => row.sheet_qty != null);
			const columns = [
				{ name: t("stock.col.name"), fit: [210, 4, 5], format: value => value },
				{ name: t("stock.col.code"), fit: [100, null, null] }, { name: t("stock.col.barcode"), fit: [140, null, null] },
				{ name: w("bookPosition"), fit: [160, 3, null] },
				// 这几列会自己拼红字（差异那几格），所以不走默认的 `p.escape`。
				{ name: w("actualPositions"), fit: [230, null, null], format: value => value },
				{ name: t("stock.col.unit"), fit: [70, null, null] }, { name: t("stock.count.book"), short: t("stock.count.bookShort"), fit: [90, 2, 2] },
				...(from_sheet ? [{ name: t("stock.count.sheetBook"), fit: [130, 2, null] }] : []),
				{ name: t("stock.count.counted"), short: t("stock.count.countedShort"), fit: [90, 2, 2] },
				{ name: w("quantityDiff"), short: t("stock.count.diffShort"), fit: [90, 2, 2], format: value => value },
				...(state.can_view_costs ? [{ name: t("stock.count.differenceValue"), fit: [110, null, null], format: value => value }] : []),
				{ name: t("stock.col.status"), fit: [140, 3, null], format: value => value },
			];
			// 11-30 用户：手机上也要看全（「这张表手机上肯定显示不全」）——各档都给电脑那套列与列宽，放不下由表格自己左右滑动；
			// 显示哪几列、冻结哪几列各人在页面菜单「Select Columns」里选（`p.table` 的 `pick`，共用 `table-columns.js`），
			// 按「本人 × 盘点明细 × 手机 / 电脑」记住，手机默认冻结物料名称。以前手机只留四列、横屏六列的裁剪（09-26 / 10-15）取消。
			columns.forEach((column, index) => { column.key = COLUMN_KEYS.filter(key =>
				(key !== "diff_value" || state.can_view_costs) && (key !== "sheet_book" || from_sheet))[index]; });
			const slot = 0;
			// 手机竖屏列窄，数量三列用短列名（账面 / 实盘 / 差异），不被截成「账…」。
			const shown = columns.map((column, index) => [{ ...column, width: column.fit[slot],
				name: size === "phone" && column.short ? column.short : column.name }, index])
				.filter(([column]) => column.width != null);
			const pick = cells => shown.map(([_column, index]) => cells[index]);
			table = await p.table(table_host, shown.map(([c])=>({ ...c, format: c.format || p.escape })), rows.map(r=>{
				// 有差异的三处：数量差异、差异金额、以及盘到别的仓时的实际位置 —— 标红（账面只到仓库，仓位只记录不比，11-19）；
				// 状态列在这一行有问题时一起标红（"未盘点"不算差异，保持原色）。
				const quantity_diff = Boolean(r.counted) && Number(r.difference) !== 0;
				const value_diff = quantity_diff && Boolean(Number(r.difference_value));
				const moved = Boolean(r.location_difference);
				const status = r.stock_changed ? w("needsRecount") : !r.counted ? t("stock.count.rowUncounted")
					: moved || quantity_diff ? t("stock.count.rowDifference") : t("stock.count.rowMatch");
				const flagged = quantity_diff || moved || r.stock_changed;
				// 红色要写在链接自己身上：包在外面会被链接的颜色盖掉。
				const red = narrow && flagged ? ' style="color: var(--red-600)"' : "";
				// 品名后接「分类 · 特性/颜色」（岳父 11-01：同名不同色 / 尺寸分得开）
				const spec = [r.category, r.attribute].filter(Boolean).join(" · ");
				const name = `<a href="#" data-count-row="${p.escape(r.name)}"${red}>${p.escape(r.product_name)}</a>${spec ? ` <span class="text-muted">${p.escape(spec)}</span>` : ""}`;
				return pick([
					name, r.code || "", r.barcode || "",
					p.escape(r.warehouse_name),
					moved ? danger(p.escape(r.actual_positions || "—")) : p.escape(r.actual_positions || "—"),
					r.unit || "",
					qty(r.book_qty), ...(from_sheet ? [qty(r.sheet_qty)] : []), r.counted ? qty(r.counted_qty) : "—",
					r.counted ? (quantity_diff ? danger(qty(r.difference)) : qty(r.difference)) : "—",
					...(state.can_view_costs ? [value_diff ? danger(qty(r.difference_value)) : qty(r.difference_value)] : []),
					quantity_diff || moved || r.stock_changed ? danger(p.escape(status)) : p.escape(status),
				]);
			}), { ...table_options(), pick: DETAIL_PICK, ...(size === "full" ? {} : { layout: "fixed" }) });
			p.table_pick(page, DETAIL_PICK, shown.map(([c]) => ({ key: c.key, label: c.name, width: c.width })), () => render_data());
		}
		async function records(row) {
			const entries = state.entries.filter(e=>e.item===row.name);
			const d = new frappe.ui.Dialog({ title: t("stock.count.entriesTitle", row.product_name), size: "extra-large", fields: [
				{ fieldtype: "HTML", fieldname: "hint", options: `<p class="text-muted">${p.escape(w("bookPosition"))}: ${p.escape(row.warehouse_name)} · ${qty(row.book_qty)} ${p.escape(row.unit || "")}</p>` },
				{ fieldtype: "HTML", fieldname: "entries" },
				// 表格下面单独一片看照片：结束盘点之后也在这里看（用户 2026-09-22 口径：
				// "除了导出能看图片，盘点结束的有没有什么办法查看图片"）。
				{ fieldtype: "HTML", fieldname: "photos" },
			] });
			let detail;
			d.onhide = () => detail?.destroy();
			const later = action => { d.$wrapper.one("hidden.bs.modal", action); d.hide(); };
			if (active()) {
				d.set_primary_action(w("record"), () => later(()=>entry_form(row)));
				d.set_secondary_action_label(w("recount"));
				d.set_secondary_action(() => frappe.confirm(w("recountConfirm"), async () => {
					await p.call(api + "api_stock_count_recount", { count, product: row.product }, "POST");
					await own_refresh(); later(()=>entry_form(row));
				}));
			}
			// 记录弹窗里每条记录的状态 / 操作那一格（撤销了的写已撤销；进行中可改、可撤销）
			const status_cell = e => e.voided ? p.escape(t("stock.count.entryVoided")) : active()
				? `<button class="btn btn-default btn-xs" data-edit-count-entry="${p.escape(e.name)}">${p.escape(w("editEntry"))}</button> <button class="btn btn-default btn-xs" data-void-count-entry="${p.escape(e.name)}">${p.escape(t("stock.count.void"))}</button>`
				: p.escape(t("stock.count.entryLive"));
			d.on_page_show = async () => {
				if (detail) return;
				// 状态 / 操作那一格按实际要显示的字定宽（12-10 polymer 泰文：「แก้ไขรายการ」较长，同一格的「ยกเลิก」被挤成省略号点不到）：
				// 表格组件铺满布局时把超出弹窗的宽度平摊扣到每个可拉宽的列、格子不折行，按钮字长的语言就会被截掉：量出这一列最宽的那格定宽，并且不参与平摊（`resizable: false`）
				const cells = entries.map(status_cell);
				const probe = $("<div class='dt-cell__content' style='position:absolute;visibility:hidden;white-space:nowrap'>").appendTo(d.$wrapper);
				const fit = Math.max(...cells.map(html => probe.html(html)[0].scrollWidth)) + 24;
				probe.remove();
				detail = await p.table(d.fields_dict.entries.$wrapper, [
					// 实盘仓库与账面不同的那一格标红（与工作台、导出表同一条规矩；仓位只是记录）。
					{ name: w("actualWarehouse"), format: value => value },
					{ name: w("actualLocation"), format: value => value },
					t("stock.count.qty"), t("stock.count.note"),
					t("stock.count.countedBy"), t("stock.count.countedAt"),
					{ name: t("stock.col.status"), format: value=>value, width: Math.max(fit, 120), resizable: false },
				], entries.map(e=>{
					// 仓库不同标仓库（和导出明细同一条规矩）
					return [e.warehouse_name !== row.warehouse_name ? danger(p.escape(e.warehouse_name)) : p.escape(e.warehouse_name),
						p.escape(e.location || "—"),
					// 时间一律走 `p.datetime_text`（库里带微秒，界面上只看到分钟）：
					// 产品里所有时间显示都用这一个入口，别再一处一处报。
					qty(e.qty), e.note || "", e.counted_by_name, p.datetime_text(e.counted_at),
					status_cell(e)];
				}), table_options());
				await render_photos();
			};
			// 该商品在本任务里的照片：点开看原图（私有文件，按当前登陆身份取）。
			async function render_photos() {
				const host = d.fields_dict.photos?.$wrapper;
				if (!host) return;
				const photos = await p.call(api + "api_stock_count_item_photos", { count, item: row.name });
				if (!host[0]?.isConnected) return;
				host.empty();
				if (!photos.length) return;
				$("<p class='text-muted'>").text(`${w("photos")} ${photos.length}`).appendTo(host);
				const strip = $("<div class='pearnly-count-photos'>").appendTo(host);
				for (const photo of photos) {
					const cell = $("<div class='pearnly-count-photo'>").appendTo(strip);
					$("<a>").attr({ href: photo.file_url, target: "_blank", rel: "noopener" })
						.append(p.photo(photo.file_url, photo.file_name || ""))
						.appendTo(cell);
					$("<span class='text-muted'>").text([
						`${photo.warehouse_name || ""} / ${photo.location || t("stock.count.blank")}`,
						// 说明行只留"哪里、多少"，时间不放了（用户 2026-09-22：底部那排字太占位置、
						// 不雅观）。时间在弹窗上面的记录表里已经有。
						qty(photo.qty),
						photo.voided ? t("stock.count.entryVoided") : "",
					].filter(Boolean).join(" · ")).appendTo(cell);
				}
			}
			d.fields_dict.entries.$wrapper.on("click", "[data-edit-count-entry]", event => {
				const entry = entries.find(e=>e.name===event.currentTarget.dataset.editCountEntry);
				later(()=>entry_form(row, false, entry));
			}).on("click", "[data-void-count-entry]", event => {
				const entry = entries.find(e=>e.name===event.currentTarget.dataset.voidCountEntry);
				frappe.confirm(t("stock.count.voidConfirm", qty(entry.qty)), async () => {
					await p.call(api + "api_stock_count_edit_entry", { entry: entry.name, version: entry.version, voided: 1 }, "POST");
					d.hide(); await own_refresh();
				});
			});
			d.show();
		}
		async function finish() {
			await refresh();
			if (!active()) return;
			if (state.conflicts.length) { frappe.msgprint(w("stockChanged")); return; }
			const reviewed = state.review_token;
			frappe.confirm(w("finishConfirm", state.task.counted_total, state.task.item_total-state.task.counted_total), async () => {
				await p.call(api + "api_stock_count_close", { name: count, review_token: reviewed }, "POST");
				p.success(t("stock.count.closed")); await refresh();
			});
		}
		async function adjust_products() {
			const result = await p.call(api + "api_stock_count_adjust", { name: count }, "POST");
			frappe.set_route("pearnly-stock-adjust", result.name);
		}
		function open_new() {
			let file_url = "";
			let dialog;
			const pick = (field) => () => {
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
						dialog.set_value(field, file.file_name);
					},
				});
			};
			dialog = p.dialog(
				t("stock.count.new"),
				[
					{ fieldtype: "Data", fieldname: "title", label: t("stock.count.name"), reqd: 1 },
					{ fieldtype: "Select", fieldname: "mode", label: t("stock.count.mode"),
						options: [t("stock.count.modeStock"),
							t("stock.count.modeImport")].join("\n"),
						default: t("stock.count.modeStock"),
						change: () => toggle_import() },
					// 仓库：官方原生 Link（只列当前公司的仓库），不是自由填写。
					{ fieldtype: "Link", options: "ERP Warehouse", fieldname: "warehouse",
						label: t("stock.col.warehouse"), get_query: p.warehouse_query(), only_select: true },
					{ fieldtype: "Small Text", fieldname: "notes", label: t("stock.count.notes") },
					{ fieldtype: "Button", fieldname: "pick", label: t("stock.count.importPick"),
						hidden: 1, click: pick("file_name") },
					{ fieldtype: "Data", fieldname: "file_name", label: t("stock.count.importFile"),
						read_only: 1, hidden: 1 },
					{ fieldtype: "Button", fieldname: "template",
						label: t("stock.count.template"), hidden: 1, click: () => {
							void p.export_file(`${api}api_stock_count_template`, { warehouse: dialog.get_value("warehouse") });
						} },
					{ fieldtype: "HTML",
						options: `<p class="text-muted">${p.escape(t("stock.count.newHint"))}</p>` },
				],
				t("stock.count.new"),
				async (values, d) => {
					const importing = values.mode === t("stock.count.modeImport");
					if (importing && !file_url) {
						frappe.msgprint({
							title: t("stock.count.modeImport"),
							indicator: "orange",
							message: t("stock.count.importMissing"),
						});
						return;
					}
					// 等的时候用原生等待层，不让弹窗看着像没反应（12-31）
					frappe.dom.freeze();
					let created;
					try {
						created = await p.call(api + "api_create_stock_count", {
							title: values.title,
							warehouse: values.warehouse || undefined,
							notes: values.notes || undefined,
							file_url: importing ? file_url : undefined,
						}, "POST");
					} finally { frappe.dom.unfreeze(); }
					d.hide();
					if (created.job) created = { ...created, ...await import_progress(created) };
					// 关了进度条或去了别的页的人，做完只告诉结果，不把人拉回来
					const here = !created.away && frappe.get_route()[0] === root && frappe.get_route().length === 1;
					if (created.status !== "failed") {
						p.success(t("stock.count.created", created.rows), "click");
						report_problems(created.problems);
					}
					if (frappe.get_route()[0] === root && frappe.get_route().length === 1) await list.reload();
					if (here) open_detail(created.name);
				},
			);
			dialog.$wrapper.find(".modal-dialog").addClass("modal-lg");
			// 仓库按服务端 `warehouses.prefill` 预填（唯一仓；多仓空着 = 必须选）
			// 不看 `dialog.display`：它要等弹窗动画完才为真，取仓常常先回来，单仓公司就一直空着（12-24 实验栈实测）
			void p.place.prefill("count").then(warehouse => p.place.put(dialog, "warehouse", warehouse, { notify: true }));

			// 只有"上传导入"才需要文件与模版两件事，选"盘点在库"时收起来。
			function toggle_import() {
				const importing = dialog.get_value("mode") === t("stock.count.modeImport");
				for (const name of ["pick", "file_name", "template"]) {
					const field = dialog.get_field(name);
					field.df.hidden = importing ? 0 : 1;
					field.refresh();
				}
			}
			toggle_import();
		}

		// 大表在后台进：原生进度条，数字是真进了几行（服务端每写完一段记一次）。关掉进度条不影响导入。
		async function import_progress({ job, total }) {
			const title = t("stock.count.modeImport");
			let shown, closed = false, missed = 0;
			const draw = done => {
				if (closed) return;
				const bar = frappe.show_progress(title, done, total, `${p.number(done)} / ${p.number(total)}`);
				if (bar !== shown) { shown = bar; bar.$wrapper.one("hide.bs.modal", () => { closed = true; }); }
			};
			draw(0);
			try {
				for (;;) {
					await new Promise(resolve => setTimeout(resolve, 1000));
					let state;
					try {
						state = await p.call(api + "api_stock_count_import_state", { job });
						missed = 0;
					} catch (error) {
						// 断网一两下接着问；服务端明确拒绝、或一直连不上才停
						if (error?.status && error.status < 500 || ++missed >= 10) throw error;
						continue;
					}
					if (state.status === "failed") frappe.msgprint({ title, indicator: "red", message: p.escape(state.error) });
					if (state.status === "done" || state.status === "failed") return { rows: 0, ...state, away: closed };
					draw(state.done);
				}
			} finally {
				if (!closed) frappe.hide_progress();
			}
		}

		// 表里认不出的行逐条列出来（坏行只跳过自己，别的照进）—— 不悄悄吞掉。
		function report_problems(problems) {
			if (!problems || !problems.length) return;
			const reasons = {
				code_not_found: t("stock.count.problemCode"),
				not_product_code: __("This is not a product barcode"),
				no_identifier: t("stock.count.problemIdentifier"),
				warehouse_not_found: t("stock.count.problemWarehouse"),
				unit_by_unit: __("Count products tracked by unit one unit at a time"),
				unit_not_found: __("Unit not found"),
				"book_qty:not_a_number": t("stock.count.problemNumber"),
				"book_qty:invalid": t("stock.count.problemNumber"),
				"counted_qty:not_a_number": t("stock.count.problemNumber"),
				"counted_qty:invalid": t("stock.count.problemNumber"),
			};
			// 同一个原因、同一个仓名的并成一行、带行数：几百行因同一个仓名没进时，一眼看得到是哪几个名字（其余逐行列）
			const lines = [], groups = new Map();
			for (const row of problems) {
				const reason = reasons[row.reason] || row.reason;
				if (!row.value) { lines.push(`${row.row}: ${reason}`); continue; }
				const key = `${reason}: ${row.value}`;
				groups.set(key, (groups.get(key) || 0) + 1);
			}
			const listed = [...[...groups].map(([key, count]) => `${key} (${t("stock.count.rows")}: ${p.number(count)})`), ...lines];
			frappe.msgprint({
				title: t("stock.count.importTitle"),
				indicator: "orange",
				message: t("stock.count.importSkipped", problems.length) + "<br>" + listed.slice(0, 20).map(p.escape).join("<br>"),
			});
		}

		// 多人同时盘点：别人记了 / 改了 / 结束了，服务端只推盘点号，这里按本人权限重新取
		// （原生 socket.io；连不上时照常手动刷新）。列表页上就刷新列表里的进度数。
		const live = frappe.utils.debounce(data => {
			const route = frappe.get_route();
			if (route[0] !== root) return;
			if (!route[1]) void list?.reload?.();
			else if (data?.count === count && Date.now() - saved_at > 3000) void refresh();
		}, 800);
		frappe.realtime.off("pearnly_stocktake_changed");
		frappe.realtime.on("pearnly_stocktake_changed", data => live(data));
		$(window).off("resize.pearnlyStocktake").on("resize.pearnlyStocktake", frappe.utils.debounce(() => {
			if (state && count && frappe.get_route()[0] === root && screen() !== shown_screen) void render_data();
		}, 200));
		wrapper.on_page_show = () => { p.restore_sidebar(); void p.guard_route(show_route()); };
		$(wrapper).on("hide", () => { ++sequence; ++refresh_sequence; table?.destroy(); table = null; });
		await show_route();
	};
})();
