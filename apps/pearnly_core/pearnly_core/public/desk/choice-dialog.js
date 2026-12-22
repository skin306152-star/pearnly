/* 要人选的题的网页弹窗：Cowork 与 ERP 共用**这一份**排法（提问重做，用户 12-17「把 ERP 做统一成 Cowork 这样」）。
 *
 * 每题带服务端共用层算好的 ``context``（`pearnly_core.express_rules.push.question_context`）：哪张票（单号 · 对方 · 原件）、
 * 哪一行（数量 × 单价）、问什么（题名「选择商品 / 物料 / 客户…」）、管多久、描述句（``why``）。这里只用 Frappe 原生字段摆出来：
 *   · 标题 = 描述句；几种描述句时标题「这张票有 N 项需要选择」、每种一节（节标题 = 描述句；同税号几个对方档的题排最前）；
 *   · 顶部只读「单据号」「客户 / 供应商」；
 *   · 每题题名「选择… · 品名 · 数量 × 单价 · 管多久」（字段说明在这版 Desk 里收成 ⓘ 悬浮，看不见，写进题名）；
 *   · 「原件」是弹窗底部官方的次要操作按钮（与「保存」同一行），新标签页打开。
 * 各产品自己给的只有：每题的选项（`field(item, index)`）、没有上下文时的题名、原件地址从哪来、弹窗何时出现。
 */
(() => {
	const p = frappe.pearnly;
	const ASK = {customer: "choice.ask.customer", supplier: "choice.ask.supplier", item: "choice.ask.item",
		erp_item: "choice.ask.erp_item", account: "choice.ask.account", payment: "choice.ask.payment",
		location: "choice.ask.location", unit: "choice.ask.unit", department: "choice.ask.department", receipt: "choice.ask.receipt",
		service_vat_sales: "guide.q.service_vat"};  // 销项服务税口径（进项那道题照旧用各产品自己的「服务品进项税」）
	const scope_text = context => {
		if (context?.scope === "party") return __(context.doc?.direction === "sales" ? "choice.scope.customer" : "choice.scope.supplier");
		return ["ticket", "batch", "book"].includes(context?.scope) ? __(`choice.scope.${context.scope}`) : "";
	};
	const line_text = line => (line?.qty && line?.price && !Number.isNaN(Number(line.price))
		? `${String(line.qty).trim()} × ${format_number(Number(line.price), null, 2)}` : "");
	const several = item => Boolean(item.record_subject) || item.context?.scope === "batch";

	// 「物料那题答了新建」才成立的题（``when``，单位题）：紧跟在它那道题后面，没答成那个值时不出、不必填
	const parent = (needed, item) => (item.when
		? needed.find(other => other.kind === item.when.kind && other.subject === item.when.subject) : undefined);

	/** 按描述句分组，同税号几个对方档的题排最前；没有描述句的（旧回包、MR.ERP）归一组、不写节标题。 */
	const groups = needed => {
		const out = [];
		const own = needed.filter(item => !parent(needed, item));
		for (const item of [...own.filter(several), ...own.filter(item => !several(item))]) {
			const key = item.context?.why || "";
			let group = out.find(row => row.key === key);
			if (!group) out.push(group = {key, title: key ? __(key) : "", items: []});
			group.items.push(item, ...needed.filter(other => parent(needed, other) === item));
		}
		return out;
	};

	p.choice_dialog = {
		/** 有条件的题的显示与必填（原生 ``depends_on`` / ``mandatory_depends_on``）；没有条件的回空对象。``name(index)``：那道题的字段名。 */
		when: (needed, item, name) => {
			const other = parent(needed, item);
			if (!other) return {};
			const shown = `eval:doc.${name(needed.indexOf(other))} === ${JSON.stringify(item.when.value)}`;
			return {reqd: 0, depends_on: shown, mandatory_depends_on: shown};
		},
		/** 这道题此刻成不成立（保存时没成立的不交）。``value(index)``：第几题选的值。 */
		applies: (needed, item, value) => {
			const other = parent(needed, item);
			return !other || value(needed.indexOf(other)) === item.when.value;
		},
		/** 弹窗标题：只有一种描述句时就是它，几种时「这张票有 N 项需要选择」，都没有用 ``fallback``。 */
		title: (needed, fallback) => {
			const found = groups(needed || []);
			return found.length > 1 ? __("choice.manyTitle", [needed.length]) : (found[0]?.title || fallback);
		},
		/** 有上下文时的题名（``erp``：ERP 的存货叫物料）；没有上下文回空串，由产品用自己的叫法。 */
		label: (item, {erp = false} = {}) => {
			const ask = item.context?.ask === "item" && erp ? "erp_item" : item.context?.ask;
			if (!ask || !ASK[ask]) return "";
			// 对方名已在顶部，对方档题不再写一遍
			return [__(ASK[ask]), item.kind === "party" ? "" : item.label, line_text(item.context.line), scope_text(item.context)]
				.filter(Boolean).join(" · ");
		},
		/** 全部字段：顶部单号 / 对方 + 按描述句分节的题。``field(item, index)`` 是产品给的一题（``index`` 是在 ``needed`` 里的位置），
		 * 可回一个字段或紧跟着的几个（物料题「新建」下面的「允许负库存」勾选框）。 */
		fields: (needed, field) => {
			const doc = needed.find(item => item.context?.doc?.number || item.context?.doc?.party)?.context?.doc;
			const head = doc ? [
				{fieldtype: "Data", fieldname: "ticket_no", label: __("intake.field.docNo"), read_only: 1, default: doc.number || ""},
				{fieldtype: "Column Break"},
				{fieldtype: "Data", fieldname: "ticket_party", label: __(doc.direction === "sales" ? "choice.ctx.customer" : "choice.ctx.supplier"),
					read_only: 1, default: doc.party || ""},
				{fieldtype: "Section Break"},
			] : [];
			const found = groups(needed);
			return [...head, ...found.flatMap(group => [
				// 没有描述句的那一组（旧回包、MR.ERP）不起空标题的一节，接在前一节里
				...(found.length > 1 && group.title ? [{fieldtype: "Section Break", label: group.title}] : []),
				...group.items.flatMap(item => field(item, needed.indexOf(item)))])];
		},
		/** 原件：弹窗底部官方的次要操作按钮（与「保存」同一行）。``url`` 没给就用题目上下文里的（Cowork 服务端给的原件页）。 */
		original: (dialog, needed, url) => {
			const found = url || (needed || []).find(item => item.context?.doc?.original)?.context?.doc?.original;
			if (!found) return;
			dialog.set_secondary_action_label(__("intake.nav.original"));
			dialog.set_secondary_action(() => window.open(found, "_blank", "noopener"));
		},
	};
})();
