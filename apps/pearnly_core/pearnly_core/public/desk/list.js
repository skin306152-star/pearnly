/* Native BaseList paging + ListView rendering over scoped product APIs.
 * No report grid, generic DocType RPC, platform actions, or cloned list markup.
 */
(() => {
	const p = frappe.pearnly;
	// 框架的 `FilterGroup.add()` 构造 `frappe.ui.Filter` 时不带 `filter_fields`，于是每行过滤器
	// 的下拉里会列出该 DocType 的**全部**字段（几十个，绝大多数这页根本不支持）。产品列表只
	// 开放本页真正支持的几个，所以在这里把白名单塞进构造参数 —— 用的是官方自己的开关
	// （`field_select.js`：给了 `filter_fields` 就只加这几个）。**只对声明了 `filter_fields`
	// 的列表生效**：别的列表、表单里的过滤器、其它 App 一概不动。
	const NativeFilter = frappe.ui?.Filter;
	const PRODUCT_CONDITIONS = ["=", "!=", "like", "not like", "in", "not in", "is", ">", "<", ">=", "<=", "Between", "Timespan"];
	// 筛选下拉与条件标签显示的词与列表格子同一套（11-28：收款「状态」下拉显示 queued / failed 原码，格子是「录入中 / 失败」）：
	// 页面在 filter_fields 里给 `labels: 原码 → 状态词`（就是格子用的那个函数），这里把元数据字段克隆一份，选项换成官方的
	// [{value: 原码, label: 状态词}]（同 Frappe 自己的 docstatus / Check 筛选；Select 与「在…之中」的 MultiSelect 都认），
	// 条件标签也走同一个词（`frappe.format` 先用 df.formatter）。只换显示：筛选值仍是原码，照旧交服务端。
	const labelled = (df, label) => {
		if (!df || typeof label !== "function" || df.fieldtype !== "Select") return df;
		const values = String(df.options || "").split("\n").filter(value => value !== "");
		return {...df, options: [{value: "", label: ""}, ...values.map(value => ({value, label: label(value) || value}))],
			formatter: value => p.escape(value === undefined || value === null || value === "" ? "" : (label(value) || value))};
	};
	p.filter_labelled = labelled;  // 单测用
	if (NativeFilter && !NativeFilter.pearnly_filter_fields) {
		class Filter extends NativeFilter {
			constructor(options) {
				// ⚠️ 官方的 `FieldSelect` 收的 `filter_fields` 是**字段对象数组**，不是字段名
				// （`field_select.js: add_field_option(df)` 直接读 `df.fieldname`）。传一串字符串
				// 会加出一堆空选项、下拉里什么都没有（实测踩到）。这里从 DocType 的元数据取。
				const names = options?.filter_list?.filter_fields;
				const labels = options?.filter_list?.filter_labels || {};
				// 不落库的虚字段（ERP 单据的「Express 状态」`ledger_word`，只给筛选用、服务端按白名单翻成条件）：官方控件见 `is_virtual`
				// 就把输入框置灰（`base_control.js`），筛选里这份副本去掉这个标记，页面上声明了才这样
				const fields = names?.length
					? names.map(name => labelled(frappe.meta.get_docfield(options.doctype, name), labels[name]))
						.filter(Boolean).map(df => (df.is_virtual ? {...df, is_virtual: 0} : df))
					: null;
				super(fields ? {...options, filter_fields: fields, pearnly_conditions: true} : options);
			}
			// 产品列表：条件下拉只列服务端照 Frappe 原生执行的那些（`pearnly_core.desk.list_filters.OPERATORS`）。
			// 树形（descendants of…）与其它 App 配进来的条件这些列表的服务端不认，不列。
			// 构造参数在 `set_conditions()` 之前已由官方 `$.extend(this, opts)` 放上 `pearnly_conditions`。
			set_conditions() {
				super.set_conditions();
				if (this.pearnly_conditions) {
					this.conditions = this.conditions.filter(([condition]) => PRODUCT_CONDITIONS.includes(condition));
				}
			}
			set_conditions_from_config() {
				if (!this.pearnly_conditions) super.set_conditions_from_config();
			}
		}
		Filter.pearnly_filter_fields = true;
		frappe.ui.Filter = Filter;
	}
	// 官方原生筛选条件分两路交给服务端：「等于」与「介于」→ `p.filter_values` 的 `{字段名: 值}`（`Between` 给 [从, 到]），
	// 各页照旧翻成自己的接口参数；其余运算符（不等于、包含、不包含、在…之中、大于…）→ `p.filter_conditions` 的
	// `[字段, 运算符, 值]`，服务端按本页白名单交给 `frappe.get_list` 原样执行（`pearnly_core.desk.list_filters`）。
	const plain = operator => ["=", "between"].includes(String(operator || "").toLowerCase());
	// 日期字段的「等于」也给 [那天, 那天]：各页都按 [从, 到] 取（D-60，12-23：给一个字符串时取到的是它的第 0、1 个字符）
	const is_date = (doctype, fieldname) => frappe.meta?.get_docfield(doctype, fieldname)?.fieldtype === "Date";
	p.filter_values = list => {
		const out = {};
		for (const [doctype, fieldname, operator, value] of (list?.filter_area?.get() || [])) {
			if (!fieldname || !plain(operator)) continue;
			const range = String(operator).toLowerCase() === "between" ? value : is_date(doctype, fieldname) ? [value, value] : null;
			out[fieldname] = Array.isArray(range) ? [range[0] || "", range[1] || range[0] || ""] : value;
		}
		return out;
	};
	p.filter_conditions = (list, skip = []) => {
		const rows = (list?.filter_area?.get() || [])
			.filter(([doctype, fieldname, operator]) => fieldname && !plain(operator) && !skip.includes(fieldname))
			.map(([doctype, fieldname, operator, value]) => [fieldname, operator, value]);
		return rows.length ? JSON.stringify(rows) : undefined;
	};
	// 第几次换路由（列表条件只在进到页面时取回一次，见 ProductList 构造里 `entering`）
	let navigation = 0;
	frappe.router?.on?.("change", () => { navigation += 1; });
	class ProductList extends frappe.views.BaseList {
		constructor(options) {
			super(options);
			if (options.container) this.page = Object.assign(Object.create(this.page), {main: $(options.container)});
			this.parent = {page: this.page};
			// 勾选框**默认就有**：官方 Desk 列表每行天生带一个 —— `frappe/public/js/frappe/list/list_view.js`
			// 的 `get_subject_element()` 无条件 append 复选框，表头 `get_header_html()` 也无条件给全选框，
			// 整份框架里没有"是否可选"的开关。产品列表照官方，所以默认开；只有明确不要选择的列表
			// （表单里的附件行那种，见 `sales-form.js` / `purchase-form.js`）才传 `selectable: false`。
			Object.assign(this, {view: "List", selectable: options.selectable !== false,
				start: 0, page_length: options.page_length || 20,
				selected_page_count: options.page_length || 20, data: [], total: 0, sequence: 0,
				// 筛选走**官方原生那一套**（那颗 Filter 按钮 + 弹层里的条件行）：页面用 `filters`
				// 声明本页支持的字段，没声明就不出筛选区。排序仍然不开放。
				hide_filters: !options.filter_fields, hide_sort_selector: true, column_max_widths: {},
				link_field_title_fields: {}, list_view_settings: {}});
			// **列头点一下排序**（用户 2026-09-25："点列头我要的是这种，不要那种繁琐的点开、选择"）。
			// 页面用 `sort_fields` 声明哪些字段**服务端认**；只有这些列头可点，其余列头照旧不可点
			// （点了没反应比不给点更糟）。列表是服务端分页的，所以排序参数交给各页的 `load` 回服务端，
			// 不在前端重排这一页（那只会排当前 20 条，是假的）。
			this.sort_fields = new Set(options.sort_fields || []);
			this.sort_by = null;
			this.sort_order = null;
			// 回到列表时条件还在（用户 11-13「应该跳转到上次界面」，评估 docs/work/2026-11-23-list-keep-filters-评估.md）：照原生
			// `list_view.js` —— 每次取数前把条件存进本人的 User Settings（`frappe.model.user_settings`，刷新、下次登录都在），建列表时取回；
			// 链接带来的条件（`frappe.route_options`）优先，这次不取回。按页面路由 × 当前公司分存（换公司不带仓库、客户这类条件）；
			// 嵌在表单里的列表（`container`）不存。比原生多存页头字段（搜索框、日期、仓库…），`routed_page` 每次显示都重建它们。
			this.memory = options.container ? null
				: `pearnly:${(frappe.get_route?.() || [])[0] || ""}:${frappe.boot?.pearnly_company || ""}`;
			// 只在**进到这一页**时取回一次（每次换路由算一次）：人在页面上改了个会整张重建列表的字段（库存页「显示方式」），
			// 重建出来的列表不能再把旧的存档盖回去。取回过程中引起的重建（填回「显示方式」→ 重建）只再取回筛选与排序。
			const entering = this.page?.pearnly_restored_nav !== navigation;
			this.restore_fields = entering;
			this.remembered = this.memory && !Object.keys(frappe.route_options || {}).length
				&& (entering || this.page?.pearnly_restoring) ? null : undefined;  // null = 等 DocType 载入后去取；undefined = 不取
			if (this.remembered === null && entering) this.page.pearnly_restored_nav = navigation;
			// 代人加的条件（点开一行下钻：库存「按物料」点一行 → 只看这件；别页一个按钮带着预选进来：录入「查看待处理」→ 失败）
			// 只在这次停留、以及浏览器后退 / 前进回到这一条历史时保留，**不写进跨次进入的记忆**；人自己在搜索框、筛选、视图、日期里
			// 选的才记住（11-24 主会话定：昨天点开过某件物料，今天从菜单进库存只看到这一件、再搜别的就是空表，会以为库存没了）。
			// 记在当前这一条浏览历史上（`history.state`）：后退 / 前进回到这一条会带回，菜单、侧栏、链接进来是新的一条，自然没有。
			// 页面用 `drill` 选项（建列表时就有的页头字段值 / 条件）或 `list.drill(条件)`（列表画好后再加），不直接 `filter_area.add`。
			const kept = this.memory ? globalThis.history?.state?.pearnly_drill?.[this.memory] : null;
			this.drilled = {fields: {...(kept?.fields || {}), ...(options.drill?.fields || {})}, filters: []};
			for (const row of [...(kept?.filters || []), ...(options.drill?.filters || [])]) this.note_drilled(row);
			if (options.drill) this.save_drilled();
			this.settings = {formatters: {}, button: options.button};
			// 白名单：只列这些字段（见上面包 `frappe.ui.Filter` 的那段）。注意 `filter_fields`
			// 是给 `FieldSelect` 看的**字段名数组**；页面声明写成 `filter_fields: [{fieldname…}]`
			// 是为了同时带着标签与类型，这里取名字。别叫 `filters` —— 那个名字框架自己用着
			// （初始条件列表），撞上会让筛选区初始化去解析一堆对象而抛错。
			this.filter_fields = options.filter_fields
				? options.filter_fields.map(column => column.fieldname) : null;
			// 带 `labels` 的筛选字段：下拉与条件标签显示状态词（见文件开头 `labelled`）
			this.filter_labels = Object.fromEntries((options.filter_fields || [])
				.filter(column => typeof column.labels === "function").map(column => [column.fieldname, column.labels]));
			this.spec = options.columns;
			this.columns = options.columns.map((column, i) => {
				// The framework measures each cell with `$(column_html)`, so a formatter
				// must return markup: plain text like "ops@example.test" is parsed as a
				// selector and throws. Escape the value, then wrap it.
				this.settings.formatters[column.fieldname] = (value, df, row) => {
					const text = column.format ? column.format(value, row) : value;
					// 这一层只出**转义后的文本**，所以列不能从 `format` 里塞 HTML（会被显示成一串标记）。
					// 要按格上样式就交给 `cell_class`：类名挂在我们自己这个 wrapper 上，颜色在皮肤里定义。
					const extra = typeof column.cell_class === "function"
						? column.cell_class(value, row) : column.cell_class;
					const klass = String(extra ?? "").split(/\s+/).filter(Boolean)
						.map(name => p.escape(name)).join(" ");
					// 悬浮提示默认就是格子里的字；列可以给 `title(value, row)` 换成别的（例如失败原因）。
					const tip = typeof column.title === "function" ? column.title(value, row) || text : text;
					// 图片列（`image: true`，值是地址；`thumb`：放小图地址的那个字段，有就画它、取不到再取大图）：滚到才取。点它做这一列的 `press(row)`，不开整行
					if (column.image) {
						return text && row ? `<button type="button" class="pearnly-thumb" data-pearnly-press="${p.escape(column.fieldname)}" data-pearnly-row="${p.escape(row.name ?? "")}" title="${p.escape(__(column.label))}" aria-label="${p.escape(__(column.label))}">`
							+ `<img loading="lazy" decoding="async" alt="" ${row[column.thumb] ? `data-full="${p.escape(text)}" ` : ""}src="${p.escape(row[column.thumb] || text)}"></button>` : "<span></span>";
					}
					// 列给了 `open(row)`（回一个打开函数或空）：这一格是原生链接，点它只打开这一格指向的东西、不开整行（12-12：
					// 收银小票的班次号）。能不能开由调用方按服务端给的标记定；开不了的格子照旧是文字
					if (row && value && typeof column.open === "function" && column.open(row)) {
						return `<a href="#" class="ellipsis${klass ? ` ${klass}` : ""}" data-pearnly-open="${p.escape(column.fieldname)}" `
							+ `data-pearnly-row="${p.escape(row.name ?? "")}" title="${p.escape(tip ?? "")}">${p.escape(text ?? "")}</a>`;
					}
					return `<span class="ellipsis${klass ? ` ${klass}` : ""}" title="${p.escape(tip ?? "")}">${p.escape(text ?? "")}</span>`;
				};
				return {type: i === 0 ? "Subject" : "Field", df: {fieldtype: "Data", ...column}};
			});
			// 选列（「Select Columns」）：全部列留着，本页按本人的选择只画显示的那几列
			this.all_spec = this.spec;
			this.all_columns = this.columns;
			this.page.main.addClass("layout-main-list list-view");
			this.ready = frappe.model.with_doctype(this.doctype).then(() => {
				// 框架的筛选区/标准筛选要读 DocType 的字段定义（`meta.fields`、`title_field`），
				// 那一步在 ListView 的 `setup_meta` 里；产品列表不是 ListView，自己补上。
				this.meta = frappe.get_meta(this.doctype);
				if (this.remembered === null) {
					const saved = frappe.get_user_settings?.(this.doctype, this.memory) || {};
					this.remembered = saved;
					// 同原生 `validate_filters`：只认本页白名单里的字段，别的（字段改名、撤掉）丢掉
					this.filters = (Array.isArray(saved.filters) ? saved.filters : [])
						.filter(row => Array.isArray(row) && this.filter_fields?.includes(row[1]));
				}
				// 代加的条件盖过记住的同一字段（后退回到下钻那一条：仍只看那件）
				const drilled = this.drilled.filters.filter(row => this.filter_fields?.includes(row[1]));
				if (drilled.length) this.filters = [...(this.filters || []).filter(row => !drilled.some(d => d[1] === row[1])),
					...drilled.map(row => [this.doctype, ...row.slice(1)])];
				this.use_column_settings();
				this.view_mode = this.grid ? p.card_grid.load(this.doctype, this.columns_scope()) : "list";
				if (!this.destroyed) return this.setup_main_section();
			}).then(() => {
				if (this.destroyed) return;
				this.$frappe_list.toggleClass("pearnly-list-with-actions", Boolean(this.row_actions));
				this.$frappe_list.toggleClass("pearnly-compact-list", Boolean(this.compact_columns));
				// `wrap_subject`：第一列（名称）放不下就换行完整显示、行跟着变高（样式见 product.css）；其它列按内容定宽（`apply_column_widths`）。
				this.$frappe_list.toggleClass("pearnly-wrap-subject", Boolean(this.wrap_subject));
				if (this.selectable) this.setup_check_events();
				this.setup_columns_menu();
				if (this.grid) { this.$view_switch = p.card_grid.buttons(this); this.show_view(); }
				this.setup_photos();
				this.$result.on("click keydown", ".list-row-container", event => {
					if (!this.on_open) return;
					if (event.type === "keydown" &&
						(event.key !== "Enter" || event.target !== event.currentTarget)) return;
					if (event.type === "click" && (event.button > 0 || window.getSelection()?.toString())) return;
					// Keep native selection and embedded controls independent from opening a row.
					if ($(event.target).closest(
						"button, input, select, textarea, label, .select-like, [contenteditable], a:not([data-product-row])"
					).length) return;
					const name = $(event.currentTarget).find("a[data-product-row]").attr("data-product-row");
					const row = this.data.find(item => item.name === name);
					if (!row) return;
					event.preventDefault();
					this.on_open(row);
				});
				// 列里的原生链接（`open(row)`）：只开这一格指向的东西。整行的点击（上面）碰到这种链接本来就不处理
				this.$result.on("click", "a[data-pearnly-open]", event => {
					event.preventDefault();
					const link = event.currentTarget;
					const row = this.data.find(item => String(item.name) === link.dataset.pearnlyRow);
					const column = this.spec.find(col => col.fieldname === link.dataset.pearnlyOpen);
					const open = row && typeof column?.open === "function" ? column.open(row) : null;
					if (typeof open === "function") open();
				});
				this.$result.on("click", ".btn-action", event => {
					event.preventDefault();
					this.settings.button?.action(this.data[Number(event.currentTarget.dataset.idx)]);
				});
				this.$result.on("click", "[data-product-action]", async event => {
					event.preventDefault();
					event.stopPropagation();
					const button = event.currentTarget;
					const row = this.data.find(item => item.name === button.dataset.productRow);
					if (!row) return;
					const action = this.row_actions?.(row).find(item => item.id === button.dataset.productAction);
					if (!action || action.disabled || button.disabled) return;
					button.disabled = true;
					try { await action.action(row); }
					catch (error) { globalThis.pearnlyCaught?.(error, "list");
						if (!error?._server_messages && !error?.responseJSON) console.error(error);
					} finally { button.disabled = false; }
				});
				// 列头排序：升序 → 倒序 → 恢复本页默认顺序（与服务端"没给排序参数"一致）。
				this.$result.on("click", "[data-sort-by]", event => {
					event.preventDefault();
					const fieldname = event.currentTarget.getAttribute("data-sort-by");
					if (!this.sort_fields.has(fieldname)) return;
					if (this.sort_by !== fieldname) { this.sort_by = fieldname; this.sort_order = "asc"; }
					else if (this.sort_order === "asc") { this.sort_order = "desc"; }
					else { this.sort_by = null; this.sort_order = null; }
					return this.reload();
				});
				// BaseList normally does this in refresh() and via cur_list. Product Pages
				// use scoped APIs, so retain its sizing on refresh, resize and return navigation.
				this.layout_handler = frappe.utils.debounce(() => this.resize_list(), 300);
				$(window).on("resize", this.layout_handler);
				this.page.wrapper.on("show", this.layout_handler);
				return this.restore_page_state().then(() => this.refresh());
			});
		}
		setup_filter_area() {
			if (this.hide_filters) return;
			super.setup_filter_area();
			// 只要"筛选按钮 + 弹层里的条件行"这一套。框架还会按 DocType 的 `in_standard_filter`
			// 再铺一排常驻输入框（公司/名称…）—— 它们不在本页的参数映射里，出现了就是"看着能筛、
			// 其实不生效"（用户 2026-09-23：筛选字段按页删减，不必要这么多），整块收掉。
			this.page.page_form.find(".standard-filter-section").hide();
			// 框架那个「+ 添加筛选」默认加的是 `name`（ID）那一行 —— 它不在本页白名单里，加出来
			// 是一行**空白的选区**（截图实测）。改成加本页第一个筛选字段：走的还是官方同一个
			// `add_filter`，事件也挂在官方那颗按钮上。
			const first = this.filter_fields?.[0];
			if (!first || !this.filter_area) return;
			this.filter_area.filter_button.on("shown.bs.popover", () => {
				const group = this.filter_area.filter_list;
				if (!group?.wrapper) return;
				group.wrapper.find(".add-filter").off("click").on("click", () => {
					group.toggle_empty_filters(false);
					group.add_filter(this.doctype, first);
				});
				// 首次弹开时框架已经加过一行 `name`：它不是本页的字段，换掉。
				for (const row of group.filters.filter(row => !this.filter_fields.includes(row.fieldname))) {
					row.remove();
				}
				if (!group.filters.some(row => row.field)) group.add_filter(this.doctype, first);
			});
		}
		get_subject_element(doc, value) {
			const wrapper = document.createElement("span");
			if (this.selectable) {
				// Clone the installed ListView's checkbox and spacing, then attach the
				// native row-selection hooks. No platform document link is introduced.
				const select = this.$result.find(".list-header-subject .select-like")[0].cloneNode(true);
				const checkbox = select.querySelector("input");
				checkbox.className = "list-row-checkbox";
				checkbox.dataset.name = doc.name;
				checkbox.dataset.doctype = this.doctype;
				checkbox.title = String(value ?? "");
				checkbox.setAttribute("aria-label", String(value ?? ""));
				wrapper.appendChild(select);
			}
			// `can_open(row)`：只有能打开的行是链接（12-12：按台记录里在库的台没有可开的单，不显示成能点）
			const openable = Boolean(this.on_open) && (typeof this.can_open !== "function" || Boolean(this.can_open(doc)));
			const element = document.createElement(openable ? "a" : "span");
			element.textContent = value;
			element.title = String(value ?? "");
			element.className = "level-item ellipsis";
			if (openable) {element.href = "#"; element.dataset.productRow = doc.name;}
			wrapper.appendChild(element);
			return wrapper;
		}
		render_header() {
			const header = $(this.get_header_html());
			// 勾选框默认保留（官方列表就是这样）；只有 `selectable: false` 的列表才摘掉。
			// "点赞"仍然不开放。
			header.find(".list-liked-by-me").remove();
			if (!this.selectable) header.find(".select-like, .checkbox-actions").remove();
			// 排序：页面声明过的列（`sort_fields`，服务端同样认这几项）保留官方的 `data-sort-by`
			// 与"点击排序"提示，并在当前排序列后面挂 ↑ / ↓ —— 框架的列表本身没有列头箭头
			// （它把箭头画在排序控件里，而那个控件在我们这里是隐藏的）。没声明的列照旧摘掉属性，
			// 免得点上去什么都没发生还以为坏了。
			header.find("[data-sort-by]").each((_, el) => {
				const fieldname = el.getAttribute("data-sort-by");
				const label = el.textContent.trim();
				if (!this.sort_fields.has(fieldname)) {
					el.title = label;
					el.removeAttribute("data-sort-by");
					return;
				}
				el.title = __("Click to sort by {0}", [label]);
				el.textContent = fieldname === this.sort_by
					? `${label} ${this.sort_order === "desc" ? "↓" : "↑"}` : label;
			});
			// 框架那套"已选 N 项"条（`.checkbox-actions`）我们不用：产品的选中反馈是右上角那颗
			// 按钮（`p.selection_action`），表头要一直看得见。这两个引用留着 null 也有个用途 ——
			// 框架的 `update_checkbox()` 一见 `$checkbox_actions` 为空就直接返回。
			this.$list_head_subject = this.$checkbox_actions = null;
			header.find(".list-count").text(`${this.data.length} / ${this.total}`);
			// 原生表头给名称以外的列都加 `hidden-xs`（手机上藏起来）：产品列表手机上照样显示全部列（11-30）
			header.find(".list-row-col[data-fieldname]").removeClass("hidden-xs");
			this.$result.prepend(header);
			this.set_trailing_width();
		}
		// 表头右区放的是**计数**、行右区放的是**动作按钮**，两边必须一样宽 —— 否则列与内容
		// 对不齐（用户 2026-09-23 报的"列和内容位置对不上，歪了"）。宽度取两者更宽的那个：
		// 既容得下按钮（采购/销售的「付款 / 收款」），也容得下「20 / 47」这类计数。
		// 计数那格是 `nowrap`（皮肤里写死），所以量到的就是整句的宽度，不会因为格子窄而变短。
		set_trailing_width() {
			const list = this.$frappe_list?.[0];
			if (!list) return;
			const buttons = this.$result.find(".pearnly-row-actions").get();
			const count = this.$frappe_list.find(".list-row-head .list-count")[0];
			// 窄屏下框架把计数设成 `display: contents`（自己没有框，量出来是 0）：量里面文字的宽（手机上整行横滑后右区
			// 钉在右边，量成 0 就只剩内边距，计数压到列头上）
			const counted = el => {
				const width = el.getBoundingClientRect().width;
				if (width || !document.createRange) return width;
				const range = document.createRange();
				range.selectNodeContents(el);
				return range.getBoundingClientRect().width;
			};
			list.style.setProperty("--pearnly-actions-width", `${Math.max(
				buttons.length ? Math.max(...buttons.map(el => el.scrollWidth)) : 0,
				count ? Math.ceil(counted(count)) : 0,
			)}px`);
		}
		// 勾选状态变化时只做两件事：记下当前勾了哪些行、把结果交给页面自己的选中动作。
		// **必须覆盖框架那一版**：它会把表头整行藏起来换成它自己的"已选 N 项"条，还会写
		// `this.$list_head_subject.find(...)` —— 而产品列表的表头是我们自绘的、上面那两个
		// 引用是 null，于是它在 `clear_checked_items()` 里抛 TypeError，把真正的失败原因
		// 一起盖掉（实测踩到过）。
		on_row_checked() {
			this.$checks = this.$result.find(".list-row-checkbox:checked");
			if (this.$grid_tools) p.card_grid.sync(this);
			this.on_selection?.(this.get_checked_items());
		}
		toggle_actions_menu_button() {
			// 选中动作由 `on_row_checked` 一个口子出去，这里什么都不做（框架会在
			// `on_row_checked` 里再调它一次，重复触发会让按钮闪）。
		}
		toggle_workflow_actions() {
			// Product selection only exposes its explicitly supplied action.
		}
		apply_column_widths() {
			if (!this.compact_columns) {
				return frappe.views.ListView.prototype.apply_column_widths.call(this);
			}
			// `wrap_subject`（物料 / 库存一览）：名称以外的列按本页最长的值（含列头）定宽、不截断、不再收窄
			// （11-22 用户定：内部编码、条码要完整显示）；富余宽度按 名称 2 : 其它各 1 分，名称不独占右边
			// 一大片；窗口窄时名称先收到 `min_width`、放不下就换行（11-20），还不够其它列才收到各自的 `min_width`
			// （名称收缩系数 100，几乎独自先收；其它列按「量到的宽度超出 `min_width` 的那段」分摊——flex 按
			// 系数 × 基准宽度分摊，系数取 (宽 − 底线) / 宽，空列和短列不收、长编码先收）。
			const fit = this.wrap_subject ? this.measure_fit_widths() : null;
			for (const [i, col] of this.spec.entries()) {
				const $cells = this.$result.find(`[data-fieldname="${col.fieldname}"]`);
				if (fit && i > 0) {
					const shrink = Math.max(0, fit[i] - (col.min_width || 0)) / fit[i];
					$cells.css({width: fit[i], flex: `1 ${shrink.toFixed(4)} ${fit[i]}px`, minWidth: col.min_width});
					continue;
				}
				$cells.css({width: col.width, flex: `${fit ? "2 100" : "1 1"} ${col.width}px`, minWidth: col.min_width});
			}
		}
		measure_fit_widths() {
			// 先让各列按内容自然展开（不换行的最长宽度），一次量完再按量到的值定宽。
			const widths = this.spec.map(() => 0);
			for (const [i, col] of this.spec.entries()) {
				if (i === 0) continue;
				const cells = this.$result.find(`[data-fieldname="${col.fieldname}"]`).toArray();
				for (const el of cells) Object.assign(el.style, {width: "auto", flex: "0 0 auto", minWidth: "0", maxWidth: "none"});
				for (const el of cells) widths[i] = Math.max(widths[i], Math.ceil(el.getBoundingClientRect().width));
				for (const el of cells) el.style.maxWidth = "";
				widths[i] = Math.max(widths[i], col.min_width || 0);
			}
			return widths;
		}
		// ── 手机与电脑同一张表、冻结列（11-30 polymer 反馈「手机上看不全」；用户定：内容区左右滑动、长按任意列冻结、三个产品共用）──
		// 原生 ListView 在手机上把名称以外的列加 `hidden-xs`、第 3/4 列挤进名称下面的 `mobile-layout`、也不量列宽
		// （`list_view.js` get_left_html / get_column_html）。产品列表按电脑那样画全部列：行内照原生画、只是不走手机分支。
		get_left_html(doc) {
			const mobile = frappe.is_mobile;
			frappe.is_mobile = () => false;
			try { return frappe.views.ListView.prototype.get_left_html.call(this, doc); }
			finally { frappe.is_mobile = mobile; }
		}
		get_column_html(col, doc) {
			return frappe.views.ListView.prototype.get_column_html.call(this, col, doc, true);
		}
		// ── 选列与冻结（11-30 用户：不要长按；岳父：客户自己选显示哪些列）：逻辑在共用小模块 `table-columns.js`（与页面无关，
		// 三个产品的表格共用），列表只给出列、格子与宽度。入口照原生报表 Report View：页面菜单「Select Columns」。
		// 记忆按「本人 × 页面路由 × 手机 / 电脑」；嵌在表单里的列表（container）不记、不出入口。
		columns_scope() {
			return this.container ? "" : ((frappe.get_route?.() || [])[0] || "");
		}
		// 手机、电脑各记一份：宽度在两者之间切换（横屏进来再转竖屏、平板分屏）时按此刻的宽度重读那一份（12-02 三星：横屏进列表再转竖屏，
		// 手机的冻结列与冻结表头都不生效、「选择列」全不勾，这时点「保存」把电脑那份存进了手机那份）
		column_settings() {
			const key = p.table_columns.key(this.columns_scope());
			if (!this.chosen || this.chosen_key !== key) {
				this.chosen = p.table_columns.load({doctype: this.doctype, scope: this.columns_scope(),
					fields: this.all_spec.map(col => col.fieldname), subject: this.all_spec[0]?.fieldname,
					optional: this.optional_columns()});
				this.chosen_key = key;
			}
			return this.chosen;
		}
		// 默认不显示的列（列声明 `optional`）
		optional_columns() { return this.all_spec.filter(col => col.optional).map(col => col.fieldname); }
		// 这一列此刻显不显示（页面据此决定要不要多取它的数据）；网格用不着列
		shows_column(fieldname) { return this.view_mode !== "grid" && this.spec.some(col => col.fieldname === fieldname); }
		// 按选择定本页画哪几列（`spec` / `columns` 与原生渲染同序同下标；第一列总在）
		use_column_settings() {
			const shown = new Set(p.table_columns.visible(this.all_spec.map(col => col.fieldname), this.column_settings(),
				this.all_spec[0]?.fieldname));
			const keep = this.all_spec.map((col, i) => i === 0 || shown.has(col.fieldname));
			this.spec = this.all_spec.filter((_, i) => keep[i]);
			this.columns = this.all_columns.filter((_, i) => keep[i]);
		}
		// phone：存进哪一份（选列对话框打开时那一份；不给就按此刻宽度）。对话框开着时转屏 / 拖窄拖宽，存进打开时那一份，
		// 此刻画的是另一份就不动它（下次跨回去时读到存好的）
		save_column_settings(hidden, frozen, header = false, phone = Boolean(frappe.is_mobile?.())) {
			const chosen = {hidden, frozen, header};
			const optional = this.optional_columns();
			if (optional.length) chosen.shown = optional.filter(name => !hidden.includes(name));
			p.table_columns.save({doctype: this.doctype, scope: this.columns_scope()}, chosen, phone);
			if (phone !== Boolean(frappe.is_mobile?.())) return Promise.resolve();
			this.chosen = chosen;
			this.chosen_key = p.table_columns.key(this.columns_scope());
			// 正按某列排序又把它藏了：取消这个排序（表头上看不到箭头，就没法看出 / 取消）
			if (this.sort_by && hidden.includes(this.sort_by)) { this.sort_by = null; this.sort_order = null; }
			this.use_column_settings();
			return this.refresh();
		}
		// ── 列表 / 网格（`grid` 选项，见 `card-grid.js`）────────────────────────────────────────────────
		async set_view(view) {
			if (view === this.view_mode) return;
			this.view_mode = view;
			p.card_grid.save(this.doctype, this.columns_scope(), view);
			this.show_view();
			return this.refresh();
		}
		// 按钮亮哪一颗。「选择列」两种视图都有（用户 01-01）：网格里勾掉哪一列，卡片上就不出那一行字
		show_view() {
			const grid = this.view_mode === "grid";
			this.$view_switch?.find("button").each((_, el) => {
				el.classList.toggle("active", el.dataset.view === this.view_mode);
				el.setAttribute("aria-pressed", String(el.dataset.view === this.view_mode));
			});
			this.$frappe_list?.toggleClass("pearnly-grid-view", grid);
		}
		// 小图、卡片上的格：点了做它自己的事，不开整行。图取不到的换成文件图标（`error` 不冒泡，挂在捕获阶段）
		setup_photos() {
			const on = (selector, act) => this.$result.on("click", selector, event => {
				event.preventDefault();
				const row = this.data.find(item => String(item.name) === event.currentTarget.dataset.pearnlyRow);
				if (row) void act(row, event.currentTarget);
			});
			on("[data-pearnly-slot]", (row, el) => this.grid?.slots(row)[Number(el.dataset.pearnlySlot)]?.open?.());
			on("[data-pearnly-press]", (row, el) => this.spec.find(col => col.fieldname === el.dataset.pearnlyPress)?.press?.(row));
			this.$result[0]?.addEventListener?.("error", event => {
				if (!event.target?.matches?.(".pearnly-thumb img")) return;
				const full = event.target.dataset.full;
				if (full) { delete event.target.dataset.full; event.target.src = full; } else $(event.target).replaceWith(frappe.utils.icon("file", "sm"));
			}, true);
		}
		render_list() {
			if (this.view_mode === "grid") return p.card_grid.render(this);
			if (this.grid) { this.$result.children(".pearnly-card-grid").remove(); p.card_grid.tools(this); }
			return frappe.views.ListView.prototype.render_list.call(this);
		}
		// 页面菜单里的「Select Columns」：每次建列表都挂（页面重画时 `p.clear_page` 会清菜单）；原生 `add_menu_item` 按文字去重，
		// 同一页重建列表（库存页切「显示方式」）不会多出一项；点时找这一页当前的那张列表
		setup_columns_menu() {
			if (this.container || !this.page?.add_menu_item) return;
			// 同一页面对象上别的表格（盘点明细 `p.table_pick`）也挂这一项：菜单只调页面当前登记的动作，谁最后建谁生效
			this.page.pearnly_pick_columns = () => this.open_column_settings();
			const page = this.page;
			this.page.add_menu_item(__("Select Columns"), () => page.pearnly_pick_columns?.());
		}
		open_column_settings() {
			const box = this.$frappe_list?.find(".result-container")[0];
			// 网格里两张图固定显示，默认不勾的图片列只管列表：不列出来，存的时候照原样带回
			const grid = this.view_mode === "grid", chosen = this.column_settings();
			const kept = grid ? this.optional_columns().filter(name => chosen.hidden.includes(name)) : [];
			return p.table_columns.open({columns: grid ? this.all_spec.filter(col => !col.optional) : this.all_spec, chosen,
				// 冻结合计的上限（手机 40% / 电脑 60%）只按列宽算（不含列间距）；贴边位置（apply_frozen）才含间距
				width_of: name => this.column_width(name, false), room: p.table_columns.room(box?.clientWidth || window.innerWidth),
				// 手机布局「冻结」组第一项「表头」（电脑列表结果区本来就自带滚动、表头钉顶，不出这项）
				header_item: Boolean(frappe.is_mobile?.()),
				on_save: (next, opened) => {
					const images = grid ? this.optional_columns().filter(name => !kept.includes(name) && chosen.frozen.includes(name)) : [];
					const frozen = images.length ? this.all_spec.map(col => col.fieldname).filter(name => next.frozen.includes(name) || images.includes(name)) : next.frozen;
					return this.save_column_settings([...next.hidden, ...kept], frozen, next.header, opened?.phone);
				}});
		}
		// 一列此刻的宽度（表头那格；没显示的按设定宽度估）；`gap` 连右边的列间距一起算（贴边位置要用）
		column_width(fieldname, gap = true) {
			const cell = this.$result?.find(`.list-row-head .list-row-col[data-fieldname="${fieldname}"]`)[0];
			if (cell) return cell.getBoundingClientRect().width + (gap ? parseFloat(getComputedStyle(cell).marginRight) || 0 : 0);
			const col = this.all_spec.find(item => item.fieldname === fieldname);
			return col?.width || col?.min_width || 120;
		}
		apply_frozen() {
			if (!this.$result) return;
			// 右区（表头的计数、行的按钮）原生就 `position: sticky; right: 0` 钉在右边；表头那块原生没有底色，横滑时压在列头字上：
			// 给它表头实际的底色（同冻结的格子取法）
			const right = this.$result.find(".list-row-head .level-right")[0];
			if (right) { right.style.backgroundColor = ""; right.style.backgroundColor = p.table_columns.background(right); }
			p.table_columns.stick({order: this.spec.map(col => col.fieldname), frozen: this.column_settings().frozen,
				cells: name => this.$result.find(`.list-row-col[data-fieldname="${name}"]`).toArray(),
				all: this.$result.find(".list-row-col[data-fieldname]").toArray(), width_of: name => this.column_width(name),
				// 行的平时底色取结果区的（画表时手指 / 鼠标正停在某行上，那行此刻是悬停灰，不能记成它的底色）；表头取表头自己的
				base: el => p.table_columns.background(el.closest(".list-row-head") ? el : this.$result[0])});
		}
		get_no_result_message() {
			// Keep upstream SVG/layout; expose only a caller-provided working action.
			return frappe.views.ListView.prototype.get_no_result_message.call({
				doctype: this.doctype, meta: {description: __("Nothing to show")},
				can_create: Boolean(this.empty_action), get_documentation_link: () => "",
			});
		}
		get_right_html(doc) {
			if (!this.row_actions) return "";
			const actions = document.createElement("span");
			actions.className = "pearnly-row-actions";
			for (const action of this.row_actions(doc)) {
				const button = document.createElement("button");
				button.type = "button";
				button.className = "btn btn-default btn-xs";
				button.textContent = action.label;
				button.disabled = Boolean(action.disabled);
				button.dataset.productAction = action.id;
				button.dataset.productRow = doc.name;
				actions.appendChild(button);
			}
			return actions.outerHTML;
		}
		resize_list() {
			if (this.destroyed) return;
			// 弹窗里的列表看弹窗显不显示（物料「按台记录」画好时页面主区不算显示，以前就此返回，手机布局、冻结列一直没上，12-01）：
			// 弹窗还没打开完时等它打开再排。别的列表（整页、嵌在表单里的）照旧看页面主区
			const modal = this.container ? this.$frappe_list?.closest(".modal") : null;
			if (modal?.length) {
				if (!this.$frappe_list.is(":visible")) {
					modal.off("shown.bs.modal.pearnly-list").one("shown.bs.modal.pearnly-list", this.layout_handler);
					return;
				}
			} else if (!this.page.main.is(":visible")) return;
			if (this.grid) {  // 手机、电脑各记各的视图：宽度跨过去时换成那一份
				const view = p.card_grid.load(this.doctype, this.columns_scope());
				if (view !== this.view_mode) { this.view_mode = view; this.show_view(); return this.refresh(); }
				if (view === "grid") {
					// 这一份里勾掉的列不同：卡片上的字跟着重画（没变的卡沿用原来那张）
					if (this.data.length && this.column_settings().hidden.join() !== this.grid_hidden) p.card_grid.render(this);
					this.set_result_height();
					return;
				}
			}
			// 宽度跨过手机 / 电脑：换用那一份设置；显示的列不同就按新的一份重画（重画完会再回到这里）
			const columns = this.spec.map(col => col.fieldname).join();
			this.use_column_settings();
			if (this.spec.map(col => col.fieldname).join() !== columns) {
				// 正按的那一列在这一份里藏了：取消这个排序（同 save_column_settings）
				if (this.sort_by && !this.spec.some(col => col.fieldname === this.sort_by)
					&& this.all_spec.some(col => col.fieldname === this.sort_by)) { this.sort_by = null; this.sort_order = null; }
				return this.refresh();
			}
			if (this.compact_columns) this.apply_column_widths();
			const phone = Boolean(frappe.is_mobile?.());
			if (phone) this.phone_column_widths();
			else {
				this.clear_phone_columns();
				this.fit_date_columns();
			}
			this.set_trailing_width();
			if (phone) this.$result.children(".list-row-container").css({width: "fit-content", minWidth: "100%"});
			else if (this.compact_columns && this.data.length) {
				const row = this.$result.find(".list-row")[0];
				const px = (el, property) => parseFloat(getComputedStyle(el)[property]) || 0;
				const columns = Array.from(row.querySelectorAll("[data-fieldname]"));
				const minColumns = columns.reduce((sum, el, i) => sum + Math.max(this.spec[i].min_width || 0, this.date_widths[this.spec[i].fieldname] || 0) + px(el, "marginRight"), 0);
				const right = row.querySelector(".level-right");
				const minWidth = minColumns + right.getBoundingClientRect().width
					+ px(row.parentElement, "paddingLeft") + px(row.parentElement, "paddingRight");
				// 电脑：整行 100%、窗口窄时名称先收再换行（11-20）；手机见上（行宽随各列，放不下在结果区里横滑）
				this.$result.children(".list-row-container").css({width: "100%", minWidth});
			}
			this.apply_frozen();
			if (this.container) {
				// Embedded home ledger shares native rendering/paging, but is not the
				// full-page list whose height Frappe derives from the viewport top.
				this.$frappe_list.find(".result-container").css({height: "auto", maxHeight: "60vh"});
			} else this.set_result_height();
		}
		// 手机上每列的宽（11-30 用户：「手机端太长的字段建议换行，这样能给出多一点位置显示其它字段」）：名称列见 product.css（32vw、折行）；
		// 其余列按类（`table_columns.kind`：列声明 `wrap` → DocType 字段类型 → 本页的值）——文本列宽 = 本页最长内容，最多约 7.5 个字宽，
		// 放不下折行、行跟着变高；数字 / 金额 / 日期 / 选项这类短列按内容宽、不换行。表头与各行同一宽度，列才对得齐。电脑不走这里。
		phone_column_widths() {
			const columns = p.table_columns;
			const cap = columns.text_width();
			for (const [i, col] of this.spec.entries()) {
				if (i === 0) continue;
				const cells = this.$result.find(`.list-row-col[data-fieldname="${col.fieldname}"]`).toArray();
				if (!cells.length) continue;
				const text = columns.kind({declared: col.wrap, fieldtype: frappe.meta?.get_docfield?.(this.doctype, col.fieldname)?.fieldtype,
					values: this.data.map(doc => doc[col.fieldname])}) === "text";
				for (const el of cells) {
					el.classList.remove("pearnly-wrap-col");
					Object.assign(el.style, {width: "auto", flex: "0 0 auto", minWidth: "0", maxWidth: "none"});
				}
				const natural = Math.max(...cells.map(el => Math.ceil(el.getBoundingClientRect().width)));
				const width = `${text ? Math.min(natural, cap) : natural}px`;
				for (const el of cells) {
					el.classList.toggle("pearnly-wrap-col", text);
					Object.assign(el.style, {width, flex: `0 0 ${width}`, minWidth: width, maxWidth: width});
				}
			}
		}
		// 电脑上日期时间列最窄也放得下本页最宽的那个日期（12-23）：数字宽窄不一，列的最小宽度写死时有的时间会比格子宽几个像素、被截掉。
		// 只抬最小宽度，不改列怎么分富余宽度；手机上短列本来就按内容宽
		fit_date_columns() {
			this.date_widths = {};
			const date = /^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}.*)?$/;
			for (const col of this.spec) {
				const values = this.data.map(doc => doc[col.fieldname]).filter(value => value != null && value !== "");
				if (!values.length || !values.every(value => date.test(String(value)))) continue;
				const cells = this.$result.find(`.list-row-col[data-fieldname="${col.fieldname}"]`).toArray();
				if (!cells.length) continue;
				const rows = cells.filter(el => !el.closest(".list-row-head"));
				const kept = rows.map(el => el.style.cssText);
				for (const el of rows) Object.assign(el.style, {width: "auto", flex: "0 0 auto", minWidth: "0", maxWidth: "none"});
				const natural = Math.max(...rows.map(el => Math.ceil(el.getBoundingClientRect().width)));
				rows.forEach((el, i) => { el.style.cssText = kept[i]; });
				for (const el of cells) el.style.minWidth = col.min_width ? `${col.min_width}px` : "";
				const width = Math.max(natural, parseFloat(getComputedStyle(cells[0]).minWidth) || 0);
				for (const el of cells) el.style.minWidth = `${width}px`;
				this.date_widths[col.fieldname] = width;
			}
		}
		// 窗口从手机宽度变回电脑宽度（没重建列表）：去掉手机上写的列宽上限与换行标记、结果区的最高限制，回到电脑的画法
		clear_phone_columns() {
			if (!this.$result) return;
			for (const el of this.$result.find(".list-row-col.pearnly-wrap-col, .list-row-col[style*='max-width']").toArray()) {
				el.classList.remove("pearnly-wrap-col");
				el.style.maxWidth = "";
			}
			const box = this.$result.parent(".result-container")[0];
			if (box) box.style.maxHeight = "";
		}
		// 原生把结果区定成「从它顶上到分页之上」的整块高度（base_list.js `set_result_height`），行多时结果区自己上下滚、表头在里面钉顶。
		// 手机上结果区随各行长、跟页面一起上下滚，不再自带纵向滚动（12-01 用户截图：表在页面里再滚一层，表头压住滑到底下的第一行、
		// 右边多一条内层滚动条；行少时横向滚动条也离表格很远，11-30）。横滑照旧在结果区里（手指在任何一行上左右滑）。电脑、弹窗里的列表照旧。
		// 例外：勾了「冻结表头」（「选择列」里「冻结表头与列」组第一项，12-01 用户）——照原生，结果区就是这块整高、上下左右都在里面滚，
		// 表头用原生的 sticky 钉在结果区顶上、冻结列 sticky 贴左，两个方向都由浏览器自己合成，不挂任何滚动监听（12-01 三星真机：
		// 用脚本跟着页面滚动挪表头，快甩时跟不上）；滚动条不显示（`pearnly-own-scroll`，product.css）。
		set_result_height() {
			frappe.views.BaseList.prototype.set_result_height.call(this);
			if (this.container || !this.$result?.length) return;
			const box = this.$result.parent(".result-container")[0];
			if (!box) return;
			if (!frappe.is_mobile?.()) { box.classList.remove("pearnly-own-scroll"); return; }  // 窗口从手机宽度变回电脑：照原生
			const own = this.view_mode !== "grid" && Boolean(this.column_settings().header);
			box.classList.toggle("pearnly-own-scroll", own);
			if (own) {
				// 高度交给 CSS：一屏（`dvh`，地址栏伸缩、转屏、安卓键盘弹出时浏览器自己跟着变）减去结果区上方那一段与下方分页栏，
				// 分页、「加载更多」总在屏内；上方那一段只在画表时量一次（页面此刻没滚，就是它离视口顶的距离），不挂任何监听
				const above = Math.max(0, Math.round(box.getBoundingClientRect().top + (this.page.main.closest(".main-section")[0]?.scrollTop || 0)));
				const below = Math.ceil(this.$paging_area?.[0]?.getBoundingClientRect().height || 0) + 8;
				box.style.height = `calc(100dvh - ${above + below}px)`;
				box.style.maxHeight = "";
				return;
			}
			box.style.height = "auto";
			box.style.maxHeight = "";
			this.$result[0].style.height = "auto";
		}
		destroy() {
			this.destroyed = true;
			++this.sequence;
			$(window).off("resize", this.layout_handler);
			this.page.wrapper.off("show", this.layout_handler);
			this.$result?.find("[data-original-title]").tooltip("dispose");
			this.$frappe_list?.remove();
			this.$view_switch?.remove();
			this.$grid_tools?.remove();
			// 原生 FilterArea 往页头追加了自己的「筛选」区（`.filter-section` 与 `.standard-filter-section`）：列表拆掉时一并拆，
			// 不然同一页重建列表（库存页切「显示方式」）页头会多出一颗「筛选」，越切越多。
			this.$filter_section?.remove();
			this.filter_area?.standard_filters_wrapper?.remove();
		}
		// 页头那几格（`page.add_field`）：有值的输入类控件，按钮、说明之类不算
		page_fields() {
			return Object.values(this.page?.fields_dict || {}).filter(control => control?.df?.fieldname
				&& typeof control.get_value === "function" && typeof control.set_value === "function"
				&& !["Button", "HTML", "Heading", "Section Break", "Column Break"].includes(control.df.fieldtype));
		}
		async restore_page_state() {
			const saved = this.remembered || (Object.keys(this.drilled.fields).length ? {} : null);
			if (!saved) return;
			if (this.sort_fields.has(saved.sort_by)) {
				this.sort_by = saved.sort_by;
				this.sort_order = saved.sort_order === "desc" ? "desc" : "asc";
			}
			if ([20, 100, 500, 2500].includes(saved.page_length)) this.selected_page_count = this.page_length = saved.page_length;
			// 代加的页头字段值盖过记住的（录入页从「查看待处理」进来：仍是失败，不被上次记住的状态盖掉）
			const values = {...(saved.fields && typeof saved.fields === "object" ? saved.fields : {}), ...this.drilled.fields};
			// 有的页头字段一改就整张列表重建（库存页「显示方式」→ `build_list`）：重建出来的新列表只取回筛选与排序，
			// 页头字段由最先那张列表填一遍就够，否则填回 → 重建 → 再填回，没完没了。标记挂在页面上（新旧列表共用）。
			if (!this.restore_fields || this.page.pearnly_restoring) return;
			// 填回时页面字段的 change 会叫 reload：先停住，填完由下面那一次 refresh 按全部条件取一次
			this.restoring = true;
			this.page.pearnly_restoring = true;
			try {
				for (const control of this.page_fields()) {
					const value = values[control.df.fieldname];
					if (value === undefined || value === null) continue;
					// Select 的值已不在选项里（选项随公司 / 数据变）就不填
					if (control.df.fieldtype === "Select") {
						const options = Array.isArray(control.df.options) ? control.df.options.map(o => o?.value ?? o)
							: String(control.df.options || "").split("\n");
						if (!options.includes(value)) continue;
					}
					if (control.get_value() === value) continue;
					await control.set_value(value);
				}
			} finally {
				this.restoring = false;
				this.page.pearnly_restoring = false;
			}
		}
		// 下钻：页面替人加的条件（见构造里 `drilled`）。先记下再加，加条件引起的那次取数存档时就不带它
		async drill(filters) {
			for (const row of filters) this.note_drilled(row);
			this.save_drilled();
			await this.filter_area?.add(filters);
		}
		note_drilled(row) {
			if (!Array.isArray(row) || row.length < 4) return;
			const key = JSON.stringify(row.slice(1));
			if (!this.drilled.filters.some(d => JSON.stringify(d.slice(1)) === key)) this.drilled.filters.push(row);
		}
		save_drilled() {
			if (!this.memory) return;
			try {
				const state = {...(globalThis.history?.state || {})};
				const all = {...(state.pearnly_drill || {})};
				if (this.drilled.filters.length || Object.keys(this.drilled.fields).length) all[this.memory] = this.drilled;
				else delete all[this.memory];
				state.pearnly_drill = all;
				globalThis.history?.replaceState(state, "", globalThis.location?.href);
			} catch (error) { globalThis.pearnlyCaught?.(error, "list"); }
		}
		remember() {
			if (!this.memory || !frappe.model?.user_settings?.save) return;
			const key = row => JSON.stringify(row.slice(1));
			const current = this.filter_area?.get?.() || [];
			// 人把代加的条件去掉或改了值，它就不再是代加的：从这一条历史里也去掉
			const before = JSON.stringify(this.drilled);
			this.drilled.filters = this.drilled.filters.filter(row => current.some(c => key(c) === key(row)));
			const fields = {};
			for (const control of this.page_fields()) {
				const name = control.df.fieldname, value = control.get_value();
				if (name in this.drilled.fields) {
					// 代选的值不记：沿用人上次自己选的（没有就不记）
					if (value === this.drilled.fields[name]) {
						const own = this.remembered?.fields?.[name];
						if (own !== undefined && own !== null && own !== "") fields[name] = own;
						continue;
					}
					delete this.drilled.fields[name];
				}
				if (value !== undefined && value !== null && value !== "") fields[name] = value;
			}
			if (JSON.stringify(this.drilled) !== before) this.save_drilled();
			const drilled = new Set(this.drilled.filters.map(key));
			// 只去掉代加的那几行；代加条件的那个字段上人上次自己选的条件沿用（后退回到下钻那一条时它被下钻盖过、不在当前里）
			const drilled_fields = new Set(this.drilled.filters.map(row => row[1]));
			const kept = current.filter(row => !drilled.has(key(row)));
			const own = (this.remembered?.filters || []).filter(row => Array.isArray(row) && drilled_fields.has(row[1])
				&& !kept.some(c => key(c) === key(row)));
			frappe.model.user_settings.save(this.doctype, this.memory, {
				filters: kept.concat(own), sort_by: this.sort_by, sort_order: this.sort_order,
				page_length: this.selected_page_count, fields});
		}
		async reload() {
			if (this.restoring) return;
			this.start = 0;
			this.page_length = this.selected_page_count;
			return this.refresh();
		}
		async refresh() {
			if (this.destroyed) return;
			// 结果区还没建好（DocType 定义还在加载）时页面就要刷新（例如日期框给默认值触发 change → reload）：并进首次刷新，
			// 它在建好后按当时的条件取数。原来照常往下走，`$result` 未定义先抛错、catch 里再抛一次，成了未处理的拒绝
			// （库存卡页偶发 `reading 'parent'`，验收 10-25 从报错回传拿到的堆栈：toggle_result_area ← refresh）。
			if (!this.$result) return this.ready;
			const request = ++this.sequence;
			const start = this.start, length = this.page_length;
			// 同原生 `before_render`：每次取数前存一次（原生在框架里合并去抖后写服务端）
			try { this.remember(); } catch (error) { globalThis.pearnlyCaught?.(error, "list"); }
			this.freeze(true);
			try {
				// 排序参数一并交给页面自己的 `load`：列表是服务端分页的，排序必须回服务端。
				const result = await this.load({start, page_length: length,
					sort_by: this.sort_by, sort_order: this.sort_order});
				if (request !== this.sequence) return;
				// 翻页时服务端可以不再数总数（回 null / 不回）：沿用第一页的总数（2026-10-02 m6：每次都数一遍全部可见行太慢）。
				if (result.total !== null && result.total !== undefined) this.total = result.total;
				// The framework renders the first column as the row subject and skips its
				// formatter, so format that column here instead.
				const subject = this.columns[0];
				const subjectFormat = this.spec[0]?.format;
				const rows = subjectFormat
					? result.items.map(row => ({...row,
						[subject.df.fieldname]: subjectFormat(row[subject.df.fieldname], row)}))
					: result.items;
				const checked = this.selectable ? this.get_checked_items(true) : [];
				this.prepare_data({message: rows});
				this.$result.find("[data-original-title]").tooltip("dispose");
				this.render_list();
				// 打不开的行（`can_open` 回假）不出手形与悬停底色：原生 `.list-row` 一律当可点画，样式在共用皮肤 product.css
				if (typeof this.can_open === "function") {
					this.$result.find(".list-row-container").each((_, el) => {
						if (el.querySelector(".list-row-head")) return;
						el.classList.toggle("pearnly-row-static", !el.querySelector("a[data-product-row]"));
					});
				}
				this.$result.find("[data-fieldname] [title]:not(input)").tooltip({
					container: "body", trigger: "hover", html: false, delay: {show: 300, hide: 0},
				});
				if (this.selectable) {
					this.$result.find(".list-row-checkbox").each((_, el) => {
						el.checked = checked.includes(el.dataset.name);
					});
					this.on_row_checked();
				}
				// A working LINE action must also be reachable on a small display.
				this.$result.find(".btn-action").parent().removeClass("hidden-xs");
				this.toggle_result_area();
				this.$paging_area.find(".btn-more").toggle(this.data.length < this.total);
				this.$no_result.html(this.get_no_result_message());
				if (this.empty_action) this.$no_result.find(".btn-new-doc")
					.text(this.empty_action.label).on("click", this.empty_action.action);
				this.resize_list();
				this.reset_defaults();
			} catch (error) {
				if (request === this.sequence) {
					this.data = [];
					if (this.grid) p.card_grid.tools(this);  // 没取到就不留着上一次的计数
					this.toggle_result_area();
					this.$no_result.text(__("Unable to load this page. Please reload."));
					// 清选择放在最后，而且自己兜住异常：这一步失败不该把真正的失败原因吞掉。
					try {
						if (this.selectable) this.clear_checked_items();
					} catch (cleanup) { globalThis.pearnlyCaught?.(cleanup, "list");
						console.error(cleanup);
					}
				}
				throw error;
			} finally {
				if (request === this.sequence) this.freeze(false);
			}
		}
	}
	// Call the installed Frappe renderer directly, so layout and future fixes stay upstream.
	for (const method of ["get_header_html", "get_header_html_skeleton",
		"get_list_row_html", "get_list_row_html_skeleton",
		"generate_button_html", "generate_dropdown_html", "update_listview_classes",
		"setup_check_events", "get_checked_items", "update_checkbox", "clear_checked_items"]) {
		ProductList.prototype[method] = frappe.views.ListView.prototype[method];
	}
	p.list = options => new ProductList(options);
	// **整批取回来**的列表（客户 / 供应商 / 仓库 / 团队 / 收发存 / 交班那种一次拿全的）
	// 就在页面里排：整套数据都在手上，排序结果与服务端分页那几张一致。
	// 口径与服务端 `pearnly_erp_portal.listing` 对齐：只认白名单字段、空值排最后、
	// 能当数字看就按数值比（`1,204` 这种带千分位的也不会按字符排）。
	// `fields` 是**列名**（点的是列头），`keys` 只给"列名和行里的键不一样"的列用
	// （团队那列叫 `status`，值其实在 `row.enabled` 上）—— 不这么写就会点半天顺序不动。
	p.sort_rows = (rows, {sort_by, sort_order, fields = [], keys = {}} = {}) => {
		if (!sort_by || !fields.includes(sort_by)) return rows;
		const key = keys[sort_by] || sort_by;
		const value = row => row[key];
		const as_number = item => {
			const text = String(item ?? "").replace(/[,\s\u00a0]/g, "");
			const number = Number(text);
			return text !== "" && Number.isFinite(number) ? number : null;
		};
		const filled = rows.filter(row => value(row) != null && value(row) !== "");
		const empty = rows.filter(row => value(row) == null || value(row) === "");
		filled.sort((a, b) => {
			const left = as_number(value(a)), right = as_number(value(b));
			if (left != null && right != null) return left - right;
			return String(value(a)).localeCompare(String(value(b)), frappe.boot.lang || "en",
				{numeric: true, sensitivity: "base"});
		});
		if (sort_order === "desc") filled.reverse();
		return filled.concat(empty);
	};

	// 选中若干行 → 右上角出现那颗动作按钮。每个列表页都要同一套行为，所以放在共享列表层：
	// 选择状态、忙碌时禁用、确认、失败保留选择、做完刷新并清空 —— 各页自己写一份必然走样。
	//
	// `when(row)` 决定这一行能不能做（服务端也有同样的闸，这里只是别让人白点一次）：
	// 选中里只要有一行不满足，按钮就禁用，原因写在按钮 title 上。
	//
	// 返回的就是 `p.list({ on_selection })` 要的那个回调。
	// `empty` 给"没选中时右上角本来就有主按钮"的页面用（商品页的"新建商品"、盘点页的"新建盘点"）：
	// 不传就按惯例清掉那颗按钮。
	// `sound` 按动作取官方那一声（见 `product.js` 的 `p.success`）：删除 `"delete"`、作废 `"cancel"`、
	// 启用停用这类保存 `"click"`；不传是 `submit`。
	// `success(rows, result)` 拿得到服务端的返回（例如「删了几条、跳过几条」），返回空就不弹成功提示——
	// 一条都没做成时不能说"已删除"（用户 2026-10-08：录入工作台推送过的记录删不掉，却一直提示已删除）。
	// 注意：确认文案那个参数收下来就改名成 confirm_text —— 架构检查拦的是裸的浏览器
	// confirm 调用，参数也叫 confirm 的话会被它的正则误伤（连注释里的字面量都算）。
	p.selection_action = ({ page, list, label, when, reason, confirm: confirm_text, run, success,
		empty, sound }) => {
		const rows_now = () => (list()?.get_checked_items?.() || []);
		const eligible = (row, rows) => (when ? Boolean(when(row, rows)) : true);
		let busy = false, confirming = false;

		function paint() {
			const rows = rows_now();
			if (!rows.length) return empty ? empty() : page.clear_primary_action();
			// entry: selection （勾选后的批量操作，文字由各页调用方给，如「导出选中的 N 项」）
			page.set_primary_action(label(rows), () => void execute());
			if (!page.btn_primary) return;
			const blocked = rows.filter(row => !eligible(row, rows));
			page.btn_primary.prop("disabled", busy || confirming || blocked.length > 0);
			page.btn_primary.attr("title", blocked.length && reason ? reason(blocked[0]) : "");
		}

		async function perform(rows) {
			busy = true; paint();
			try {
				const result = await run(rows);
				const message = success ? success(rows, result) : "";
				if (message) p.success(message, sound);
				list()?.clear_checked_items?.();
				await list()?.reload?.();
			} catch (error) { globalThis.pearnlyCaught?.(error, "list");
				// 服务端已经用 msgprint 说明了原因；这里只负责把选择留着，让人能改完再试。
				if (!error?._server_messages && !error?.responseJSON) console.error(error);
			} finally {
				busy = false; confirming = false; paint();
			}
		}

		async function execute() {
			if (busy || confirming) return;
			const rows = rows_now();
			if (!rows.length || rows.some(row => !eligible(row, rows))) return;
			if (!confirm_text) return void perform(rows);
			confirming = true; paint();
			// 确认框关掉而没确认时要恢复可点状态；确认后按钮保持禁用（busy），避免重复提交。
			const dialog = frappe.confirm(p.escape(confirm_text(rows)), () => void perform(rows));
			if (dialog) dialog.onhide = () => { if (!confirming) return; confirming = false; paint(); };
		}

		return () => paint();
	};
})();
