/* Product selects use Frappe's searchable popup, not the browser's built-in select menu. */
(() => {
	if (!frappe.boot.pearnly_product) return;
	// Labels may come from master data, so render them as text. An option's
	// description stays the official second line (small), also as text.
	const text_item = function(item) {
		const li = document.createElement("li");
		li.setAttribute("aria-selected", "false");
		const a = document.createElement("a");
		a.textContent = item.label || item.value;
		const description = this.get_item?.(item.value)?.description;
		if (description) {
			const small = document.createElement("span");
			small.className = "small text-muted";
			small.textContent = description;
			a.append(document.createElement("br"), small);
		}
		li.appendChild(a);
		return li;
	};
	/* `df.search_rows(txt)` (a promise of [{value, label}]): a long list stays on the server and every input asks for one
	 * page, through the native get_query hook. Native alone falls short in three ways: a slow earlier answer overwrites a
	 * later one, the browser filters the server's page again, and a chosen value is lost once its row leaves the page. */
	class ProductAutocomplete extends frappe.ui.form.ControlAutocomplete {
		make_input() {
			super.make_input();
			if (!this.df.search_rows) return;
			this.$input.attr("autocomplete", "off");
			// A field with a value: native asks only when the input is empty, so opening it again shows nothing
			this.$input.on("focus", () => {
				const term = this.$input.val();
				// The chosen option's own label is not a search: show the list from the top
				if (term) this.ask_rows(this.value && term === this.format_for_input(this.value) ? "" : term);
			});
		}
		get_awesomplete_settings() {
			const settings = super.get_awesomplete_settings();
			if (this.df.search_rows) {
				// Until the page for this very input is here, narrow the rows already shown: Enter must never take the first
				// row of an earlier search
				settings.filter = (item, input) => input === this.shown_for
					|| String(item.label).toLowerCase().includes(String(input).trim().toLowerCase());
				settings.item = text_item;
			}
			return settings;
		}
		execute_query_if_exists(term) {
			return this.df.search_rows ? this.ask_rows(term) : super.execute_query_if_exists(term);
		}
		ask_rows(txt) {
			const asked = this.search_asked = (this.search_asked || 0) + 1;
			const typed = this.$input.val();
			this.df.search_rows(txt).then(rows => {
				if (asked !== this.search_asked || !this.$input.is(":focus") || this.$input.val() !== typed) return;
				this.shown_for = typed;
				this.set_data(rows);
			}, error => globalThis.pearnlyCaught?.(error, "select"));
		}
		set_data(data) {
			super.set_data(data);
			if (!this.df.search_rows) return;
			const seen = new Map((this.seen_rows || []).map(row => [row.value, row]));
			for (const row of this._data) seen.set(row.value, row);
			this.seen_rows = [...seen.values()];
		}
		format_for_input(value) {
			return this.df.search_rows && this.seen_rows?.find(row => row.value === value)?.label || super.format_for_input(value);
		}
		get_input_value() {
			const label = this.df.search_rows && this.$input?.val();
			return label && this.seen_rows?.find(row => row.label === label)?.value || super.get_input_value();
		}
		// A read-only native Autocomplete never builds its input, so it has no option list (awesomplete);
		// the framework's validate still reads that list and a set_value on it throws, stopping the page
		// (2026-10-26: the location field of a submitted document). Read-only has no options to check against:
		// keep the value. Fields that can be read-only still use a read-only Data field.
		validate(value) {
			if (this.df.search_rows) return this.seen_rows?.some(row => row.value === value) ? value : "";
			return this.awesomplete ? super.validate(value) : value;
		}
	}
	frappe.ui.form.ControlAutocomplete = ProductAutocomplete;
	class ProductSelect extends ProductAutocomplete {
		// A native Select lists every option; native Autocomplete stops at 99 unless typed into.
		// Keep the Select behaviour: the popup is as long as the option list (an explicit max_items still wins).
		option_limit() {
			const options = this.df.options;
			const count = Array.isArray(options) ? options.length : String(options || "").split("\n").length;
			return this.df.max_items || Math.max(99, count);
		}
		set_formatted_input(value) {
			// Dialogs can replace options after lookup. Refresh the native autocomplete
			// data before formatting, otherwise IDs appear and choices stay stale.
			const options = JSON.stringify(this.df.options);
			if (this.pearnly_options !== options) {
				this.set_options();
				this.pearnly_options = options;
				if (this.awesomplete) this.awesomplete.maxItems = this.option_limit();
			}
			super.set_formatted_input(value);
		}
		get_awesomplete_settings() {
			const settings = super.get_awesomplete_settings();
			settings.maxItems = this.option_limit();
			const filter = settings.filter;
			const control = this;
			settings.filter = function(item, input) {
				return filter.call(this, item, input === control.format_for_input(control.value) ? "" : input);
			};
			settings.item = text_item;
			return settings;
		}
		make_input() {
			super.make_input();
			this.$input.attr("autocomplete", "off");
			this.$input.on("focus click", () => this.awesomplete.evaluate());
		}
	}
	frappe.ui.form.ControlSelect = ProductSelect;
})();

/* 弹窗里的下拉放不下就向上展开（三个产品共用，2026-12-20 用户：Cowork 新建录入「部门」的下拉被弹窗底边截住）。
 * 官方选择框（awesomplete：Link、Select、Autocomplete，表单格与 Grid 行内格同一个）只会往输入框下方展开，
 * 弹窗最后几格的列表就伸出可见区被截掉。这里不重做控件，只接官方组件自己的 `awesomplete-open` 事件：
 *   · 下方（到可见区底、以及外层滚动容器底）放得下整张列表：照官方往下，一行都不改；
 *   · 下方放不下、上方放得下：加 `pearnly-awesomplete-up`，列表贴在输入框上方（样式在 `product.css`）；
 *   · 两边都放不下：取空间大的一边，列表限高、在里面滚（官方本来就是限高滚动）。
 * 每次打开（含打字筛选后列表变了）都重新量；打开期间窗口缩放、手机键盘弹收、弹窗滚动也重新量。
 * 只管弹窗（`.modal`）里的；页面上的、控制面站点（不加载本段）照旧。浏览器原生的下拉框由浏览器自己摆。 */
(() => {
	if (!frappe.boot.pearnly_product) return;
	const UP = "pearnly-awesomplete-up";
	const GAP = 8;  // 列表离可见区边缘至少留这么多
	const LEAST = 96;  // 两边都很挤时列表至少这么高（约两行），宁可贴边也不缩没
	const opened = new Set();
	const own_list = el => [...el.children].find(kid => kid.getAttribute("role") === "listbox" || kid.tagName === "UL");
	const list_of = input => {
		const box = input.closest?.(".awesomplete");
		if (!box) return null;
		let ul = own_list(box);
		// Grid 行内格：官方聚焦时把列表搬到 `.grid-field` 下一个单独的 `.awesomplete` 里、按格子位置绝对定位
		// （`frappe/form/grid_row.js` 的 focusin，避开表格 `overflow-y: hidden`），按列表 id 找回来
		const id = input.getAttribute("aria-owns") || input.getAttribute("aria-controls");
		if (!ul && id) ul = [...box.closest(".grid-field")?.querySelectorAll(":scope > .awesomplete > *") || []].find(el => el.id === id);
		return ul ? {box, ul} : null;
	};
	// 可见区：布局视口（安卓键盘弹起时整页变矮）与外层滚动容器求交。iOS 键盘弹起时 `.modal.show` 已被摆进可见区
	// （`keyboard.js` + `product.css`），与弹窗求交即得；不读 visualViewport 的偏移（App 内嵌浏览器里它与元素坐标不同原点）。
	// 只认会滚的容器（auto / scroll）：官方 `.form-grid` 是 `overflow-y: hidden`，把它当边界会把 Grid 行内的列表压扁。
	const visible = holder => {
		let top = 0;
		let bottom = window.innerHeight;
		for (let node = holder.parentElement; node && node !== document.body; node = node.parentElement) {
			if (!/(auto|scroll)/.test(getComputedStyle(node).overflowY)) continue;
			const rect = node.getBoundingClientRect();
			top = Math.max(top, rect.top + node.clientTop);
			bottom = Math.min(bottom, rect.top + node.clientTop + node.clientHeight);
		}
		return {top, bottom};
	};
	const reset = ul => {
		ul.classList.remove(UP);
		ul.style.removeProperty("max-height");
		ul.style.removeProperty("bottom");
	};
	const place = input => {
		const found = list_of(input);
		if (!found) return;
		const {box, ul} = found;
		reset(ul);
		if (ul.hidden || !box.closest(".modal")) return;
		const need = ul.offsetHeight;
		const field = input.getBoundingClientRect();
		// 从列表实际挂的地方往外量：搬出去的 Grid 列表已不在表格里，表格自己的滚动框不再裁它
		const area = visible(ul.parentElement);
		const below = area.bottom - ul.getBoundingClientRect().top - GAP;
		const above = field.top - area.top - GAP;
		if (need <= below) return;
		const up = need <= above || above > below;
		if (up) {
			ul.classList.add(UP);
			// 搬出去的 Grid 列表：外层容器在格子下方，往上要多抬「容器顶到输入框顶」这一段
			if (ul.parentElement !== box) ul.style.bottom = `${Math.round(ul.parentElement.getBoundingClientRect().top - field.top)}px`;
		}
		const room = up ? above : below;
		if (need > room) ul.style.maxHeight = `${Math.floor(Math.max(room, LEAST))}px`;
	};
	let frame = 0;
	const again = event => {
		// 列表自己里面滚动不算（量的时候会先还原限高，滚动位置会跳）
		if (event?.type === "scroll" && event.target?.closest?.(".awesomplete")) return;
		if (!opened.size || frame) return;
		frame = requestAnimationFrame(() => {
			frame = 0;
			for (const input of opened) {
				if (input.isConnected && input.getAttribute("aria-expanded") === "true") place(input);
				else opened.delete(input);
			}
		});
	};
	document.addEventListener("awesomplete-open", event => {
		opened.add(event.target);
		place(event.target);
	}, true);
	document.addEventListener("awesomplete-close", event => {
		opened.delete(event.target);
		const found = list_of(event.target);
		if (found) reset(found.ul);
	}, true);
	window.addEventListener("resize", again);
	document.addEventListener("scroll", again, true);
	window.visualViewport?.addEventListener("resize", again);
	window.visualViewport?.addEventListener("scroll", again);
})();
