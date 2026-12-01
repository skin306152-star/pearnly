/* 多产品共用：表格的「选列 + 冻结 + 按人记住」（11-30 用户：「三个产品共用，全部做成一样的，所有产品所有界面都可以通用」）。
 * 与页面无关：任何表格（产品列表是第一个使用方，`list.js`）给出列、怎么取一列的格子与宽度，就能
 *   - 按「本人 × 表格 × 手机 / 电脑」记住隐藏哪几列、冻结哪几列（User Settings，键 `pearnly-columns:<表格>:<phone|desktop>`）；
 *   - 打开选列对话框（照原生报表 Report View 的选列：原生 Dialog + 两组 MultiCheck「Show」「Freeze」）；
 *   - 把冻结的列贴在横向滚动区左边（照原生 DataTable `setColumnSticky` / `setStickyColumnStyle`：`position: sticky`，
 *     left = 左边已冻结列的宽度和，不挪列；最后一列冻结列加 `pearnly-frozen-last`，样式见 product.css）。
 * 横向滚动由表格自己的容器负责（`overflow-x: auto`），这里不碰滚动。
 * 约定：第一列（subject）总显示；没显示的不冻结；冻结的只能是从第一列起连着的几列（12-01）；冻结的合计超过滚动区宽度的上限（`room`：手机 40%、电脑 60%）后其余冻结项置灰；
 * 新加的列默认显示（只记隐藏的）；
 * 没记过时手机冻结第一列、电脑不冻结；`scope` 为空（嵌在表单里的表格）不记、不出入口。ADR-007 登记见 docs/work/2026-11-30-mobile-list-scroll.md。
 */
(() => {
	const p = (frappe.pearnly = frappe.pearnly || {});
	const mobile = () => Boolean(frappe.is_mobile?.());
	const key = scope => (scope ? `pearnly-columns:${scope}:${mobile() ? "phone" : "desktop"}` : null);
	const escape = value => (p.escape ? p.escape(value) : String(value ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`));

	// 刚存的选择先记在本页（原生 user_settings 存是异步的，存完马上重画时读到的还是旧的）
	const recent = new Map();
	const recent_key = (doctype, scope) => `${doctype}\u0000${key(scope)}`;

	// 记住的选择 → {hidden, frozen}（只留本表格还有的列；第一列不隐藏；隐藏的不冻结）
	function load({doctype, scope, fields, subject}) {
		const saved = scope ? (recent.get(recent_key(doctype, scope)) || frappe.get_user_settings?.(doctype, key(scope))) : null;
		const known = new Set(fields.filter(name => name !== subject));
		const hidden = Array.isArray(saved?.hidden) ? saved.hidden.filter(name => known.has(name)) : [];
		const fallback = mobile() && subject ? [subject] : [];
		const header = saved?.header === true;  // 冻结表头（12-01 用户：往下滚表头停在顶部；默认不勾）
		if (!Array.isArray(saved?.frozen)) return {hidden, frozen: fallback, header};
		// 冻结的只能是从第一列起连着的几列（同表格软件的冻结）：sticky 的格子要滑到左边缘才停住，前面没冻的列让它停不到
		// （12-01 真机：名称不冻、只冻「仓库」，整表一起滑）。记着的不是连着的（旧设置）就回到默认
		const wanted = new Set(saved.frozen);
		const frozen = leading(fields.filter(name => name === subject || !hidden.includes(name)), wanted);
		return {hidden, header, frozen: saved.frozen.length && frozen.length !== saved.frozen.filter(name => fields.includes(name) && !hidden.includes(name)).length
			? fallback : frozen};
	}

	// 显示的列里从第一列起连着勾了冻结的那几列
	function leading(shown, wanted) {
		const out = [];
		for (const name of shown) { if (!wanted.has(name)) break; out.push(name); }
		return out;
	}

	function save({doctype, scope}, chosen) {
		if (!scope) return;
		recent.set(recent_key(doctype, scope), chosen);
		if (frappe.model?.user_settings?.save) frappe.model.user_settings.save(doctype, key(scope), chosen);
	}

	// 冻结的列合计最多占滚动区多宽（11-30 主会话看截图：手机上冻结列太宽、右边只看得到一两列 → 手机 40%，右边一屏还能看到两三列；
	// 电脑 60%）。选列对话框置灰、表格把冻结列收窄（`p.table`）都按这一个数
	const room = width => width * (mobile() ? 0.4 : 0.6);

	// ── 手机上文本列换行（11-30 用户：「手机端太长的字段建议换行，这样能给出多一点位置显示其它字段」）──
	// 哪列是「文本列」：列声明 `wrap: true / false` 优先；否则按 DocType 字段类型（文字、链接类 = 文本，数字 / 金额 / 日期 / 选项 / 勾选 = 短列）；
	// 字段不在 DocType 里（页面算出来的列）就看本页的值：全是数字、日期或空 = 短列，否则文本。不按列名逐页写死。
	// 文本列在手机上最宽 `text_width()`（约 7.5 个字宽），放不下就折行、行跟着变高，不出省略号；短列按内容宽、不换行。电脑宽度不用这些。
	const TEXT_TYPES = new Set(["Data", "Link", "Dynamic Link", "Small Text", "Text", "Long Text", "Text Editor", "Read Only"]);
	const SHORT_TYPES = new Set(["Int", "Float", "Currency", "Percent", "Date", "Datetime", "Time", "Duration", "Select", "Check", "Rating"]);
	const SHORT_VALUE = /^[-+]?[\d.,\s฿$%:/—–-]*$/;  // 数字、金额、百分比、日期时间、破折号
	function kind({declared, fieldtype, values = []}) {
		if (declared === true) return "text";
		if (declared === false) return "short";
		if (TEXT_TYPES.has(fieldtype)) return "text";
		if (SHORT_TYPES.has(fieldtype)) return "short";
		return values.every(value => SHORT_VALUE.test(String(value ?? "").trim())) ? "short" : "text";
	}
	const text_width = () => Math.round(7.5 * (parseFloat(getComputedStyle(document.body).fontSize) || 14));

	// 显示的列（照原顺序）
	const visible = (fields, chosen, subject) => fields.filter(name => name === subject || !chosen.hidden.includes(name));

	// 选列对话框。columns: [{fieldname, label}]（第一项是 subject）；width_of(fieldname) 量一列此刻的宽；room = 可冻结的最大宽度
	// header_item：「冻结」组第一项放「表头」（手机布局；组标题随之改为「冻结表头与列」，12-01 用户定）。词条用自己的「Table header」，
	// 不沿用 Frappe 的「Header」（那条的译文一改，打印格式页眉、信头等处跟着变，12-01 主会话定）
	const HEADER = "__pearnly_header__";
	function open({columns, chosen, width_of, room, on_save, header_item = false}) {
		const subject = columns[0].fieldname;
		const fields = columns.map(col => col.fieldname);
		const options = picked => columns.map(col => ({label: escape(__(col.label || col.fieldname)), value: col.fieldname,
			checked: picked(col.fieldname)}));
		const freeze_options = header_item
			? [{label: escape(__("Table header")), value: HEADER, checked: Boolean(chosen.header)}, ...options(name => chosen.frozen.includes(name))]
			: options(name => chosen.frozen.includes(name));
		const dialog = new frappe.ui.Dialog({
			title: __("Select Columns"),
			fields: [
				{fieldtype: "MultiCheck", fieldname: "shown", label: __("Show"), sort_options: false, columns: 1,
					options: options(name => !chosen.hidden.includes(name)), on_change: () => lock()},
				{fieldtype: "MultiCheck", fieldname: "frozen", label: header_item ? __("Freeze header and column") : __("Freeze"),
					sort_options: false, columns: 1, options: freeze_options, on_change: () => lock()},
			],
			primary_action_label: __("Save"),
			primary_action: values => {
				const shown = new Set([subject, ...(values.shown || [])]);
				const next = {hidden: fields.filter(name => !shown.has(name)),
					frozen: leading(fields.filter(name => shown.has(name)), new Set(values.frozen || [])),
					header: header_item ? (values.frozen || []).includes(HEADER) : Boolean(chosen.header)};
				dialog.hide();
				frappe.utils.play_sound?.("click");
				return on_save(next);
			},
		});
		const boxes = name => dialog.fields_dict[name].$wrapper.find(":checkbox").toArray();
		// 冻结只能从第一列起连着勾：前面有显示的列没勾，后面的就勾不上（已勾的取消）；合计到上限后其余置灰
		const lock = () => {
			const shown = new Set([subject, ...(dialog.get_value("shown") || [])]);
			const frozen = leading(fields.filter(name => shown.has(name)), new Set(dialog.get_value("frozen") || []));
			const used = frozen.reduce((sum, name) => sum + width_of(name), 0);
			const next = fields.filter(name => shown.has(name))[frozen.length];  // 唯一还能接着勾的那一列
			for (const el of boxes("shown")) if (el.dataset.unit === subject) { el.checked = true; el.disabled = true; }
			for (const el of boxes("frozen")) {
				const name = el.dataset.unit;
				if (name === HEADER) continue;  // 表头与各列互不影响
				if (el.checked && !frozen.includes(name)) { el.checked = false; $(el).trigger("change"); }
				el.disabled = !el.checked && (name !== next || used + width_of(name) > room);
			}
		};
		dialog.show();
		lock();
		return dialog;
	}

	// 冻结的格子要盖住底下滑过去的列：取它所在那一行实际的底色，透明就往上找
	function background(el) {
		for (let node = el; node && node !== document.body; node = node.parentElement) {
			const color = getComputedStyle(node).backgroundColor;
			if (color && color !== "transparent" && !/rgba\(\s*0,\s*0,\s*0,\s*0\s*\)/.test(color)) return color;
		}
		return getComputedStyle(document.body).backgroundColor;
	}

	// 贴住冻结的列。order: 显示的列（照顺序）；cells(fieldname) → 这一列的全部格子（表头与各行）；all = 全部可能冻结过的格子（先清）；
	// base(el) → 这一格平时的底色（不给就取它所在那一行此刻的底色）。
	// 底色写成 `var(--pearnly-frozen-fill, 平时底色)`：表格自己的样式在悬停 / 选中时换 `--pearnly-frozen-fill`，冻结格跟着整行变色
	// （12-01 真机：画表那一刻写死白底，悬停的灰行里冻结格留一块白）；右侧列间距的遮盖用同一个颜色。
	function stick({order, frozen, cells, all, width_of, base = background}) {
		for (const el of all) {
			el.classList.remove("pearnly-frozen", "pearnly-frozen-last");
			Object.assign(el.style, {position: "", left: "", zIndex: "", backgroundColor: "", boxShadow: ""});
		}
		const wanted = new Set(frozen);
		let left = 0, last = null;
		for (const name of order) {
			if (!wanted.has(name)) continue;
			for (const el of cells(name)) {
				el.classList.add("pearnly-frozen");
				Object.assign(el.style, {position: "sticky", left: `${left}px`, zIndex: "1",
					backgroundColor: `var(--pearnly-frozen-fill, ${base(el)})`});
			}
			left += width_of(name);
			last = name;
		}
		// 格子右边的列间距（原生列表 `margin-right`）也要盖住，不然滑过去的列在这条缝里露出一截；最后一列冻结列的分隔线贴着格子右边
		// （同 DataTable `dt-cell--sticky-last`），间距里铺底色
		for (const name of order) {
			if (!wanted.has(name)) continue;
			for (const el of cells(name)) {
				const gap = parseFloat(getComputedStyle(el).marginRight) || 0;
				const cover = gap ? `${gap}px 0 0 ${el.style.backgroundColor}` : "";
				const line = name === last ? "1px 0 0 var(--border-color)" : "";
				el.style.boxShadow = [line, cover].filter(Boolean).join(", ");
				if (name === last) el.classList.add("pearnly-frozen-last");
			}
		}
	}

	// 冻结表头（12-01 用户：往下滚表头停在顶部，左右滑和现在一样）。表格外层为横滑是 `overflow-x: auto`，浏览器把它当成纵向 sticky 的
	// 参照，`position: sticky; top` 停不住（实测下滚 700px 表头跑到 −504px）：表头留在横滑容器里（左右滑照旧、冻结列头照旧 sticky left），
	// 页面上下滚时按滚动量把表头整行往下平移、停在 `top_of()` 给的那条线下（页头下沿 / 弹窗顶），到表格最后一行为止。
	// 滚动监听 passive + requestAnimationFrame 合帧，滚动时只读 scrollTop、只写 transform；几何量一次缓存，`measure()` 重量（重画、转屏、页头变高）。
	// head：表头那一行的容器；scroller：上下滚动的那个元素；last()：表格最后一行；top_of()：停的那条线（视口坐标）；返回 {measure, detach}
	function pin_header({head, scroller, last, top_of}) {
		let geo = null, frame = 0;
		const place = () => {
			frame = 0;
			if (!head.isConnected) { detach(); return; }
			if (!geo) return;
			const shift = Math.min(Math.max(0, scroller.scrollTop - geo.start), geo.room);
			head.style.transform = shift ? `translateY(${shift}px)` : "";
			head.classList.toggle("pearnly-head-pinned", shift > 0);
		};
		const on_scroll = () => { if (!frame) frame = requestAnimationFrame(place); };
		const measure = () => {
			if (!head.isConnected) { detach(); return; }  // 宿主被拆掉了（没再建表）：自己解绑，不留监听
			head.style.transform = "";
			head.classList.remove("pearnly-head-pinned");
			if (!head.offsetParent) { geo = null; return; }
			const top = head.getBoundingClientRect().top, end = last()?.getBoundingClientRect().bottom ?? top;
			// 滚到 scrollTop = start 时表头上沿碰到停线；最多平移到表头底边贴住最后一行底边
			geo = {start: scroller.scrollTop + top - top_of(), room: Math.max(0, end - top - head.getBoundingClientRect().height)};
			place();
		};
		function detach() {
			scroller.removeEventListener("scroll", on_scroll);
			window.removeEventListener("resize", measure);
			window.removeEventListener("orientationchange", measure);
			if (frame) cancelAnimationFrame(frame);
			geo = null;
			head.style.transform = "";
			head.classList.remove("pearnly-head-pinned");
		}
		scroller.addEventListener("scroll", on_scroll, {passive: true});
		window.addEventListener("resize", measure);
		window.addEventListener("orientationchange", measure);
		measure();
		return {measure, detach};
	}

	p.table_columns = {pin_header, key, load, save, visible, open, stick, background, room, kind, text_width, mobile};
})();
