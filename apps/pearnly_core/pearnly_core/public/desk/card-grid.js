/* 多产品共用：列表的「网格」视图（用户 01-01：右上角两个按钮切换列表 / 网格，网格像购物网站，一件一张卡）与看大图。
 *
 * 列表仍是 `p.list` 那一张：搜索、筛选、勾选、分页、点开都走同一套，只把「一行怎么画」换成一张卡。页面给了 `grid` 选项才有切换按钮：
 *   grid: {
 *     slots: row => [{label, photo, thumb, open}],         // 卡片上并排的几格：`photo` 图片地址（`thumb` 小图，有就画它），点它 `open()`；没图写格名
 *     lines: row => [[标签, 值, 列名]],             // 名称下面几行字；这一列在「选择列」里勾掉了就不出
 *     detail: 文字,                                 // 卡片右下「查看详情」（打开同点行）
 *   }
 * 选哪种视图按「本人 × 页面 × 手机 / 电脑」记住（User Settings，键同 `table-columns.js` 的写法），没选过是列表。
 *
 * 原生图片视图（`frappe/views/image/image_view.js`）只能挂在原生 ListView 上、一张卡只画一张图、点开去原生表单，所以不整页用它，
 * 只借它的样式类（`image-view-container` 自适应网格）与看大图的 PhotoSwipe。差异登记见 docs/work/2027-01-01-stock-card.md（ADR-007）。
 */
(() => {
	const p = (frappe.pearnly = frappe.pearnly || {});
	const phone = () => Boolean(frappe.is_mobile?.());
	const view_key = scope => `pearnly-view:${scope}:${phone() ? "phone" : "desktop"}`;
	// 刚存的先记在本页（User Settings 存是异步的，马上重画时读到的还是旧的）
	const recent = new Map();

	const load = (doctype, scope) => {
		if (!scope) return "list";
		const name = view_key(scope);
		return (recent.get(name) || frappe.get_user_settings?.(doctype, name)?.view) === "grid" ? "grid" : "list";
	};
	const save = (doctype, scope, view) => {
		if (!scope) return;
		recent.set(view_key(scope), view);
		frappe.model?.user_settings?.save?.(doctype, view_key(scope), {view});
	};

	const element = (tag, className, text) => {
		const node = document.createElement(tag);
		if (className) node.className = className;
		if (text !== undefined && text !== null) node.textContent = String(text);
		return node;
	};
	// 一张图：滚到才取（`loading` 要在 `src` 之前给，给晚了浏览器已经开始取）；显示不了的换成文件图标（同 `p.photo`）
	const picture = (url, thumb) => {
		const image = p.photo(url, "", thumb).removeAttr("src");
		image.attr("loading", "lazy").attr("decoding", "async").attr("src", thumb || url);
		return image[0];
	};
	function slot(row, {label, photo, thumb}, index) {
		const box = element(photo ? "button" : "span", photo ? "pearnly-card-photo" : "pearnly-card-empty");
		box.title = label;
		if (!photo) { box.appendChild(element("span", "", label)); return box; }
		box.type = "button";
		box.setAttribute("aria-label", label);
		Object.assign(box.dataset, {pearnlyRow: row.name, pearnlySlot: index});
		box.appendChild(picture(photo, thumb));
		return box;
	}

	function card(list, row) {
		const {slots, lines, detail} = list.grid;
		const box = element("div", "list-row-container image-view-item pearnly-card");
		box.tabIndex = 0;
		const strip = element("div", "pearnly-card-photos");
		slots(row).forEach((one, index) => strip.appendChild(slot(row, one, index)));
		box.appendChild(strip);
		const title = element("div", "pearnly-card-title");
		title.appendChild(list.get_subject_element(row, row[list.all_spec[0].fieldname]));
		box.appendChild(title);
		const foot = element("div", "pearnly-card-foot");
		const facts = element("div", "pearnly-card-lines text-muted");
		const hidden = list.column_settings().hidden;
		for (const [label, value, field] of lines(row)) {
			if (hidden.includes(field)) continue;
			if (value === null || value === undefined || value === "") continue;
			const line = element("div", "ellipsis", `${label} ${value}`);
			line.title = String(value);
			facts.appendChild(line);
		}
		foot.appendChild(facts);
		if (detail && list.on_open) foot.appendChild(element("span", "pearnly-card-detail", detail));  // 整张卡都能点开，这里只是写明
		box.appendChild(foot);
		return box;
	}

	p.card_grid = {
		load, save,
		/** 画这一页的卡。没变的卡沿用原来那一张（「加载更多」、存完刷新时已经取到的图不再取一遍）。 */
		render(list) {
			list.$result.find(".list-row-container").not(".pearnly-card").remove();
			const old = list.$result.children(".pearnly-card-grid");
			const kept = new Map(old.children().toArray().map(node => [node.pearnly_key, node]));
			old.detach();
			list.render_header();  // 网格里不显示（product.css）：勾选框照它复制、全选走它那一套
			const grid = element("div", "image-view-container pearnly-card-grid");
			const hidden = list.grid_hidden = list.column_settings().hidden.join();
			for (const row of list.data) {
				const key = hidden + JSON.stringify(row);
				const node = kept.get(key) || card(list, row);
				node.pearnly_key = key;
				grid.appendChild(node);
			}
			list.$result.append(grid);
			this.tools(list);
		},
		/** 网格没有表头：全选与「已加载 / 总数」放在筛选那一行的右边。列表视图不出。 */
		tools(list) {
			list.$grid_tools?.remove();
			list.$grid_tools = null;
			if (list.view_mode !== "grid" || !list.data.length) return;
			const tools = $("<div class='pearnly-grid-tools'></div>").appendTo(list.page.page_form);
			// 全选框就是原生表头那一个的复制件，点它等于点表头那个
			if (list.selectable) list.$result.find(".list-header-subject .list-check-all").first().clone().removeClass("list-check-all").addClass("pearnly-grid-all")
				.attr("aria-label", __("Select All")).prop("checked", false).on("change", event => list.$result.find(".list-header-subject .list-check-all").prop("checked", event.target.checked).trigger("change"))
				.appendTo(tools);
			$("<span class='text-muted'></span>").text(`${list.data.length} / ${list.total}`).appendTo(tools);
			list.$grid_tools = tools;
			this.sync(list);
		},
		sync(list) {
			const all = list.$grid_tools?.find(".pearnly-grid-all")[0], count = list.$checks?.length || 0;
			if (!all) return;
			all.checked = count > 0 && count === list.data.length;
			all.indeterminate = count > 0 && count < list.data.length;
		},
		/** 页头右上的一对按钮。页面重画（`p.clear_page`）与重建列表都会再挂，先去掉旧的。 */
		buttons(list) {
			const bar = list.page.wrapper.find(".page-head .standard-actions").first();
			bar.find(".pearnly-view-switch").remove();
			const group = $("<div class='btn-group pearnly-view-switch' role='group'></div>");
			for (const [view, icon, label] of [["list", "list", __("desk.view.list")], ["grid", "layout-grid", __("desk.view.grid")]]) {
				$("<button type='button' class='btn btn-default icon-btn'></button>").attr({title: label, "aria-label": label, "data-view": view,
					"data-pearnly-declared": "1", "data-pearnly-action": `desk.view.${view}`})  // 页头入口的声明在各产品 `hooks.py`（`actions.js`）
					.html(frappe.utils.icon(icon, "sm")).on("click", () => void list.set_view(view)).appendTo(group);
			}
			bar.prepend(group);
			return group;
		},
	};

	// ── 看大图：框架自带的 PhotoSwipe（原生图片视图同一份），双指、滚轮放大 ──────────────────────────────
	const LIBS = ["assets/frappe/node_modules/photoswipe/src/photoswipe.css", "photoswipe.bundle.js"];
	const measured = url => new Promise(resolve => {  // PhotoSwipe 要先知道多大；取不到回空
		const image = new Image();
		image.onload = () => resolve({src: url, width: image.naturalWidth, height: image.naturalHeight});
		image.onerror = () => resolve(null);
		image.src = url;
	});
	/** 一张缩略图，点开看大图（就在本页，`p.photo_view`）。图片一律用它，不另开页面：存放处对原件回的是下载，LINE 内置浏览器开出来是
	 *  空白页（D-303，01-02 三星实测）。参数同 `p.photo`。 */
	p.photo_link = (url, name = "", thumb = "") => $("<a role='button' tabindex='0'>").attr("aria-label", name || null).append(p.photo(url, name, thumb))
		.on("click keydown", event => {
			if (event.type === "keydown" && event.key !== "Enter") return;
			event.preventDefault();
			void p.photo_view(url);
		});

	let opening = false;
	/** 图取不到时照样打开，写明「无法加载预览」。 */
	p.photo_view = async url => {
		if (!url || opening || document.querySelector(".pswp--open")) return;
		opening = true;
		try {
			await frappe.require(LIBS);
			const found = await measured(url);
			const missing = element("div", "pearnly-photo-missing", __("Unable to load preview"));
			const viewer = new frappe.PhotoSwipe({dataSource: [found || {html: missing.outerHTML}], index: 0, trapFocus: false, returnFocus: false,
				escKey: false, bgOpacity: 0.9, counter: false, arrowPrev: false, arrowNext: false});
			// Esc 只关大图，不让下面的页面、弹窗也收到
			const escape = event => {
				if (event.key !== "Escape") return;
				event.preventDefault();
				event.stopImmediatePropagation();
				// 打开的动画没走完时 `close()` 不理：等它走完再关
				if (viewer.opener.isOpen) viewer.close();
				else viewer.on("openingAnimationEnd", () => viewer.close());
			};
			window.addEventListener("keydown", escape, true);
			viewer.on("destroy", () => window.removeEventListener("keydown", escape, true));
			viewer.init();
		} finally {
			opening = false;
		}
	};
})();
