/* 要人选的题的网页弹窗：Cowork 与 ERP 共用**这一份**排法（提问重做，用户 12-17「把 ERP 做统一成 Cowork 这样」）。
 *
 * 每题带服务端共用层算好的 ``context``（`pearnly_core.express_rules.push.question_context`）：哪张票（单号 · 对方 · 原件）、
 * 哪一行（数量 × 单价）、问什么（题名「选择商品 / 物料 / 客户…」）、管多久、描述句（``why``）。这里只用 Frappe 原生字段摆出来：
 *   · 标题 = 描述句；几种描述句时标题「这张票有 N 项需要选择」、每种一节（节标题 = 描述句；同税号几个对方档的题排最前）；
 *   · 顶部只读「单据号」「客户 / 供应商」；
 *   · 每题题名「选择… · 品名 · 数量 × 单价 · 管多久」（字段说明在这版 Desk 里收成 ⓘ 悬浮，看不见，写进题名）；
 *   · 「原件」是弹窗底部官方的次要操作按钮（与「保存」同一行），新标签页打开。
 * 物料题在弹窗里一选（不等「保存」），就把这几项暂答交服务端按写账规则再判一遍，仓库题、科目题（ERP 的物料「新建」是存货科目组）在同一个弹窗里接着出（`follow`，
 * 用户 12-22 W8，同 CC 引导卡）；暂答不记，点「保存」才算。
 * 各产品自己给的只有：每题的选项（`field(item, index)`）、没有上下文时的题名、原件地址从哪来、弹窗何时出现。
 */
(() => {
	const p = frappe.pearnly;
	const ASK = {customer: "choice.ask.customer", supplier: "choice.ask.supplier", item: "choice.ask.item",
		erp_item: "choice.ask.erp_item", account: "choice.ask.account", payment: "choice.ask.payment",
		location: "choice.ask.location", unit: "choice.ask.unit", department: "choice.ask.department", receipt: "choice.ask.receipt",
		pay_method: "choice.ask.payment",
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

	const drives = item => item.kind === "item";  // 物料定了才判得出仓库、科目的题（同 CC 引导卡的 ``drives``）
	/** 几题各自的条件合成一节的条件：有一题直接问的回空（节总在），全是没轮到的跟着它们一起出。官方布局只在整张刷新时算「空节」，
	 *  题后来出来了、节还当空的藏着。 */
	const together = waits => (waits.length && waits.every(Boolean)
		? `eval:${[...new Set(waits)].map(when => `(${when.replace(/^eval:/, "")})`).join(" || ")}` : "");
	/** 一种描述句的一节：节标题 + 各题的字段。没有描述句的那一组（旧回包、MR.ERP）不起空标题的一节，接在前一节里。 */
	const section = (group, needed, field, titled) => {
		const at = group.items.map(item => needed.indexOf(item));
		const items = at.map(index => [field(needed[index], index)].flat());
		const depends_on = together(items.map(([pick]) => pick?.depends_on));
		return [...(titled && group.title ? [{fieldtype: "Section Break", label: group.title, choices: at, ...(depends_on ? {depends_on} : {})}] : []),
			...items.flat()];
	};

	const MARKER = /^__.+__$/;  // 「新建」「记费用」这类动作项：不是主档里的一行，总排在结果末尾、不参与筛选
	const PAGES = "pearnly_core.write_precheck.choice_pages.options";

	p.choice_dialog = {
		/** 挂了条件的题的字段属性（官方 ``depends_on``：没轮到时不出、不必填）；``name``：第几题的字段名。没有条件回空。 */
		depends: (needed, item, name) => {
			if (item.off) return {reqd: 0, depends_on: "eval:0", mandatory_depends_on: "eval:0"};
			const waits = waits_for(needed, item);
			if (!waits.length) return {};
			const chosen = item.when.value ? waits.map(at => `doc.${name(at)} === ${JSON.stringify(item.when.value)}`).join(" || ") : "";
			const all = waits.length > 1 || !chosen ? waits.map(at => `doc.${name(at)}`).join(" && ") : "";
			const when = `eval:${all && chosen ? `${all} && (${chosen})` : all || chosen}`;
			return {reqd: 0, depends_on: when, mandatory_depends_on: when};
		},
		/** 这一题这次有没有问到（没有条件的都问到；有条件的看它等的那题答成了没有）。答案只收问到的，没问到的下一轮照问。 */
		asked: (needed, item, value_at) => {
			if (item.off) return false;  // 物料改选后不用再问的（`follow`）
			const values = waits_for(needed, item).map(value_at);
			return !values.length || (values.every(Boolean) && (!item.when.value || values.includes(item.when.value)));
		},
		/** 推荐的那一项（``hint``，不预选）：名称后面写明依据。与票面同名的（``"name"``，D-271、D-290）和按 Express 历史的分开说。 */
		why: row => (row.hint === "name" ? __("guide.why.same_name") : row.hint ? __("guide.why.history") : ""),
		/** 选项多的题（服务端只给了 ``choice_token``，`write_precheck/choice_pages.py`）：原生 Autocomplete，打字到服务端按页取。
		 * ``label(row)``：产品给一项的说法；``renew()``：重新取一次要选的题（令牌过期、缓存被清时自己接着搜，人看不到）。
		 * 没有令牌的回 null，照旧用产品自己的字段。 */
		long: (item, label, renew) => {
			if (!item.choice_token) return null;
			const as_option = row => ({value: row.code, label: label(row)});
			const first = item.options.filter(row => !MARKER.test(row.code));
			const actions = item.options.filter(row => MARKER.test(row.code));
			let token = item.choice_token;
			// 推荐那一项的名称后面带着依据：在它上面改几个字再找时，依据那一段不拿去搜（代码审查 12-28）
			const page = txt => p.call(PAGES, {token, txt: ["guide.why.same_name", "guide.why.history"].reduce((typed, why) => typed.replace(` · ${__(why)}`, ""), String(txt || ""))}, "POST");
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
				// 可以自己打的题（``typed``：推 MR.ERP 的客户，12-23）：没有同名的，把打的列成一项——控件只收列出来的值
				const said = String(txt || "").trim();
				const typed = item.typed && said && !rows.some(row => [row.code, row.name].some(value => String(value || "").toLowerCase() === said.toLowerCase()))
					? [{code: said, name: ""}] : [];
				return [...top, ...rows.filter(row => !top.some(shown => shown.code === row.code)), ...typed, ...actions].map(as_option);
			};
			return {fieldtype: "Autocomplete", options: [...first, ...actions].map(as_option), get_query: () => ({}), search_rows};
		},
		/** 选它还要填一个数的选项（``entry``：填换算「1 กล่อง = ? ชิ้น」）：紧跟一格原生数字，选了这种才出、才必填；没有这种选项回空。
		 * ``name``：这一题的字段名。收答案用 `entered`：选了这种的交「编码:数」，其余原样。 */
		entry: (item, name) => {
			const codes = (item.options || []).filter(option => option.entry).map(option => option.code);
			if (!codes.length) return [];
			// 这一题自己收起来了（改选了别的物料，`follow`）：数字格跟着收，不拦「保存」
			const when = `eval:${JSON.stringify(codes)}.includes(doc.${name}) && !window.cur_dialog?.fields_dict?.${name}?.df?.hidden_due_to_dependency`;
			return [{fieldtype: "Float", fieldname: `${name}_number`, label: __("guide.option.unit.factor"), precision: 4,
				depends_on: when, mandatory_depends_on: when}];
		},
		entered: (item, values, name) => ((item.options || []).some(option => option.entry && option.code === values[name])
			? `${values[name]}:${values[`${name}_number`] ?? ""}` : values[name]),
		/** 弹窗标题：只有一种描述句时就是它，几种时「这张票有 N 项需要选择」，都没有用 ``fallback``。 */
		title: (needed, fallback) => {
			const now = (needed || []).filter(item => !item.off && !waits_for(needed, item).length);  // 要等别的题的先不算进项数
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
			// 只有一种描述句时标题就是它、不起节；有物料题的例外：选了物料会再出别的节，先起好、节标题由 `follow` 收着
			const titled = found.length > 1 || needed.some(drives);
			return [...head, ...found.flatMap(group => section(group, needed, field, titled))];
		},
		/** 物料题一选就接着出后面的题（W8）：``fetch(picked)`` 拿这几项暂答（``[{kind, subject, value}]``，没选的不在内）问服务端，回这时
		 * 要问的全部题（取不到回空，弹窗不动、照旧存完再问）。新题用官方 ``add_fields`` 接在后面，不用再问的收起来（``off``），
		 * 别的题上已填的不动；``needed`` 就地更新，位置不变，保存时照它收答案。``name(at)`` 第几题的字段名，``field`` 同 `fields`。
		 * 回 ``{picked, settled}``：``picked()`` 此刻的暂答；``settled()`` 点「保存」时先等这一遍判完，题变了回 true（弹窗留着接着答）。 */
		follow: (dialog, needed, {name, field, fetch, fallback}) => {
			const value_at = at => dialog.fields_dict[name(at)]?.value;
			const picked = () => needed.flatMap((item, at) => {
				const value = drives(item) ? value_at(at) : "";  // 只认选定的值：框里正打着的字不算
				return value ? [{kind: item.kind, subject: item.subject, value}] : [];
			});
			if (!needed.some(drives)) return {picked: () => [], settled: async () => false};
			const first = needed.map(item => ({...item}));  // 一件都没选时的题就是打开时这些，清空了不用再问服务端
			let seen = "[]", running = null, version = 0;
			const heads = () => {  // 只剩一种描述句时节标题收着（弹窗标题就是它）
				const many = groups(needed.filter(item => !item.off && !waits_for(needed, item).length)).length > 1;
				Object.values(dialog.sections_dict).filter(part => part.df.choices).forEach(part => part.head?.toggle(many));
				dialog.set_title(p.choice_dialog.title(needed, fallback));
			};
			const shown = () => needed.filter(item => p.choice_dialog.asked(needed, item, value_at)).map(item => `${item.kind}|${item.subject}`).join("\n");
			const listen = item => { if (drives(item)) dialog.fields_dict[name(needed.indexOf(item))].df.onchange = () => { void check(); }; };
			const apply = found => {
				const before = shown();
				const same = (a, b) => a.kind === b.kind && a.subject === b.subject;
				const changed = new Set();
				needed.forEach((item, at) => {
					if (drives(item)) return;
					const now = found.find(row => same(row, item));
					if (Boolean(item.off) === !now && JSON.stringify(item.when) === JSON.stringify(now?.when)) return;
					item.off = !now;
					if (now) item.when = now.when;
					changed.add(at);
				});
				const more = found.filter(row => !needed.some(item => same(row, item)));
				const known = new Set(needed.map(item => item.context?.why || ""));
				needed.push(...more);
				if (more.length) {
					const added = groups(more).flatMap(group => section(group, needed, field, !known.has(group.key)));
					dialog.add_fields(added);
					more.forEach(listen);
					void dialog.set_values(Object.fromEntries(added.filter(df => df.default).map(df => [df.fieldname, df.default])));
				}
				for (const at of changed) {
					const depends = p.choice_dialog.depends(needed, needed[at], name);
					const df = dialog.fields_dict[name(at)].df;
					df.depends_on = depends.depends_on || "eval:1";
					df.mandatory_depends_on = depends.mandatory_depends_on || "eval:1";
				}
				for (const {df} of Object.values(dialog.sections_dict)) {
					if (df.choices) df.depends_on = together(df.choices.map(at => dialog.fields_dict[name(at)].df.depends_on)) || "eval:1";
				}
				dialog.refresh_dependency();
				dialog.refresh_sections();
				heads();
				if (before !== shown()) version += 1;  // 问到的题变了（新出的、收起的、条件去掉露出来的）
			};
			const check = () => {
				const now = JSON.stringify(picked());
				if (now === seen) return running;
				seen = now;
				running = (async () => {
					const found = now === "[]" ? first : await fetch(JSON.parse(now)).catch(error => { globalThis.pearnlyCaught?.(error, "choice-dialog"); return null; });
					if (found && now === seen && dialog.display !== false) apply(found);  // 又改选了、弹窗关了：这一份作废
				})();
				return running;
			};
			needed.forEach(listen);
			heads();
			void check();  // 带着预选打开的：照预选先判一遍
			return {picked, settled: async () => {
				const before = version;
				for (let run = check(); run; run = check() === run ? null : running) await run;
				return version !== before;
			}};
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
