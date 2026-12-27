/* 导出弹窗：各产品的列表导出共用**这一份**外壳（用户 12-27「其它导出能做成通用就做成通用」）。
 *
 * 规矩只在这里写一次：每次打开都是默认值，不带列表上的搜索与筛选（列表条件会跨登录记住，人不一定记得自己筛着）；导出的范围只由弹窗里
 * 看得见的几格决定，服务端也只收这几格（`pearnly_core.exports.choices`）；一条都没有在弹窗里说、不出空文件；服务端收下就关弹窗，
 * 小的当场下载、大的后台做完再下（`p.export_file`）。
 * **新页面有导出一律用它**（用户 12-27「筛选的这个规则和这个导出的规则，它们之间应该是没有相连的」，docs/DESIGN.md 第 3 节第 9 条），
 * 不要再把列表的条件交给导出接口。不带范围的（打开的那一份、当场勾选的几行）不用。
 * 各页自己声明的：有哪几格、默认值、选项用哪套词、导出哪个接口。
 */
(() => {
	const p = frappe.pearnly;
	const ALL = "all";

	/** 下拉：选项取 DocType 那一栏的（同列表筛选），第一项「全部」。几个码是同一个词的合成一项，交上去时几个码都带上。 */
	const select = (doctype, fieldname, label, word) => {
		const codes = (frappe.meta.get_docfield(doctype, fieldname)?.options || "").split("\n").filter(Boolean);
		const words = new Map();
		for (const code of codes) words.set(word(code), [...(words.get(word(code)) || []), code]);
		const same = new Map([...words.values()].map(found => [found[0], found]));
		return {fieldtype: "Select", fieldname, label, default: ALL,
			options: [{value: ALL, label: __("All")}, ...[...words].map(([text, found]) => ({value: found[0], label: text}))],
			export_value: value => (same.get(value)?.length > 1 ? same.get(value) : value)};
	};
	/** 下拉：选项由页面给，第一项是「全部」那一项（页头筛选里它的值是空的，空值在弹窗里显示成一片空白，这里换成 `all`）。 */
	const choice = (fieldname, label, options) => ({fieldtype: "Select", fieldname, label, default: ALL,
		options: options.map((option, at) => (at ? option : {...option, value: ALL}))});
	/** 选一条主档：空着是全部。 */
	const link = (doctype, fieldname, label, extra = {}) => ({fieldtype: "Link", fieldname, options: doctype, label,
		placeholder: __("All"), only_select: true, ...extra});

	/** 填了的几格 → 交给服务端的条件；「全部」与空着的不带（必填的那格没有「全部」这个意思，照交）。 */
	const chosen = (fields, values) => {
		const out = {};
		for (const df of fields) {
			const value = df.fieldname ? values[df.fieldname] : undefined;
			if (value === undefined || value === null || value === "" || (value === ALL && !df.reqd)) continue;
			out[df.fieldname] = df.export_value ? df.export_value(value) : value;
		}
		return out;
	};

	/** 在弹窗里要文件：一条都没有就在弹窗里说。等到服务端答复为止（弹窗的按钮停用到那时），不等后台做完；`accepted`：收下时叫一次。 */
	const request = (dialog, method, args, accepted) => new Promise(resolve => {
		dialog.clear_alert();
		p.export_file(method, args, {accepted: () => {accepted?.(); resolve();}}).then(result => {
			if (result?.status === "empty") dialog.set_alert(p.escape(__("Nothing to show")), "warning");
		}).catch(error => {
			globalThis.pearnlyCaught?.(error, "exports");
			frappe.msgprint({message: p.escape(__("intake.error.poll_unreachable")), indicator: "red"});
		}).finally(resolve);
	});

	/** `fields()`：这一页的几格（`doctype` 的字段定义取到之后才叫，下拉要用）；`method`：导出接口；`args(条件)`：接口的参数，默认
	 *  `{params: 条件}`。回弹窗。 */
	p.export_dialog = async ({title, label = title, doctype = "", fields: build, method, args = params => ({params})}) => {
		if (doctype) await frappe.model.with_doctype(doctype);
		const fields = build();
		const dialog = p.dialog(title, fields, label, values =>
			request(dialog, method, args(chosen(fields, values)), () => dialog.hide()));
		dialog.no_focus = true;  // 一打开不聚焦：聚焦到下拉或选择框会把它展开
		return dialog;
	};
	p.export_dialog.select = select;
	p.export_dialog.choice = choice;
	p.export_dialog.link = link;
	p.export_dialog.request = request;
})();
