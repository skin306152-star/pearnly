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
		location: "choice.ask.location", department: "choice.ask.department", receipt: "choice.ask.receipt",
		service_vat_sales: "guide.q.service_vat"};  // 销项服务税口径（进项那道题照旧用各产品自己的「服务品进项税」）
	const scope_text = context => {
		if (context?.scope === "party") return __(context.doc?.direction === "sales" ? "choice.scope.customer" : "choice.scope.supplier");
		return ["ticket", "batch", "book"].includes(context?.scope) ? __(`choice.scope.${context.scope}`) : "";
	};
	const line_text = line => (line?.qty && line?.price && !Number.isNaN(Number(line.price))
		? `${String(line.qty).trim()} × ${format_number(Number(line.price), null, 2)}` : "");
	const several = item => Boolean(item.record_subject) || item.context?.scope === "batch";

	/** 按描述句分组，同税号几个对方档的题排最前；没有描述句的（旧回包、MR.ERP）归一组、不写节标题。 */
	const groups = needed => {
		const out = [];
		for (const item of [...needed.filter(several), ...needed.filter(item => !several(item))]) {
			const key = item.context?.why || "";
			let group = out.find(row => row.key === key);
			if (!group) out.push(group = {key, title: key ? __(key) : "", items: []});
			group.items.push(item);
		}
		return out;
	};

	/** 这一题等哪几题（``when``，服务端 `choices._expense_only` / `_after_items`；费用科目等物料题，12-22）：它们在同一个弹窗里的位置，
	 *  不等、或都不在这里时空。等几题的（``subjects``）都答完才算，有 ``value`` 的还要有一题答成它。 */
	const waits_for = (needed, item) => (!item.when ? [] : needed.flatMap((other, at) => (other.kind === item.when.kind
		&& (item.when.subjects || [item.when.subject]).includes(other.subject) ? [at] : [])));

	const MARKER = /^__.+__$/;  // 「新建」「记费用」这类动作项：不是主档里的一行，总排在结果末尾、不参与筛选
	const PAGES = "pearnly_core.write_precheck.choice_pages.options";

	p.choice_dialog = {
		/** 挂了条件的题的字段属性（官方 ``depends_on``：没轮到时不出、不必填）；``name``：第几题的字段名。没有条件回空。 */
		depends: (needed, item, name) => {
			const waits = waits_for(needed, item);
			if (!waits.length) return {};
			const chosen = item.when.value ? waits.map(at => `doc.${name(at)} === ${JSON.stringify(item.when.value)}`).join(" || ") : "";
			const all = waits.length > 1 || !chosen ? waits.map(at => `doc.${name(at)}`).join(" && ") : "";
			const when = `eval:${all && chosen ? `${all} && (${chosen})` : all || chosen}`;
			return {reqd: 0, depends_on: when, mandatory_depends_on: when};
		},
		/** 这一题这次有没有问到（没有条件的都问到；有条件的看它等的那题答成了没有）。答案只收问到的，没问到的下一轮照问。 */
		asked: (needed, item, value_at) => {
			const values = waits_for(needed, item).map(value_at);
			return !values.length || (values.every(Boolean) && (!item.when.value || values.includes(item.when.value)));
		},
		/** 选项多的题（服务端只给了 ``choice_token``，`write_precheck/choice_pages.py`）：原生 Autocomplete，打字到服务端按页取。
		 * ``label(row)``：产品给一项的说法；``renew()``：重新取一次要选的题（令牌过期、缓存被清时自己接着搜，人看不到）。
		 * 没有令牌的回 null，照旧用产品自己的字段。 */
		long: (item, label, renew) => {
			if (!item.choice_token) return null;
			const as_option = row => ({value: row.code, label: label(row)});
			const first = item.options.filter(row => !MARKER.test(row.code));
			const actions = item.options.filter(row => MARKER.test(row.code));
			let token = item.choice_token;
			const page = txt => p.call(PAGES, {token, txt}, "POST");
			const search_rows = async txt => {
				let found = await page(txt);
				if (found?.expired) {
					const again = (await renew() || []).find(row => row.kind === item.kind && row.subject === item.subject);
					// 重取后这题的选项变少了（整张给回来、没有令牌）：就在这几条里
					if (again && !again.choice_token) return again.options.map(as_option);
					if (again) {
						token = again.choice_token;
						found = await page(txt);
					}
				}
				const rows = found?.options || [];
				const top = txt ? [] : first;  // 没打字时先列预选与建议的那几项
				return [...top, ...rows.filter(row => !top.some(shown => shown.code === row.code)), ...actions].map(as_option);
			};
			return {fieldtype: "Autocomplete", options: [...first, ...actions].map(as_option), get_query: () => ({}), search_rows};
		},
		/** 弹窗标题：只有一种描述句时就是它，几种时「这张票有 N 项需要选择」，都没有用 ``fallback``。 */
		title: (needed, fallback) => {
			const now = (needed || []).filter(item => !waits_for(needed, item).length);  // 要等别的题的先不算进项数
			const found = groups(now);
			return found.length > 1 ? __("choice.manyTitle", [now.length]) : (found[0]?.title || fallback);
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
			return [...head, ...found.flatMap(group => {
				const items = group.items.map(item => [field(item, needed.indexOf(item))].flat());
				// 一节里全是没轮到的题：节跟着它们一起出。官方布局只在整张刷新时算「空节」，题后来出来了、节还当空的藏着
				const waits = items.map(([pick]) => pick?.depends_on);
				const depends = waits.length && waits.every(Boolean)
					? {depends_on: `eval:${[...new Set(waits)].map(when => `(${when.replace(/^eval:/, "")})`).join(" || ")}`} : {};
				return [
					// 没有描述句的那一组（旧回包、MR.ERP）不起空标题的一节，接在前一节里
					...(found.length > 1 && group.title ? [{fieldtype: "Section Break", label: group.title, ...depends}] : []),
					...items.flat()];
			})];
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
