/* One native Autocomplete per transaction party/item, with the existing scanner. */
(() => {
	const p = frappe.pearnly;
	p.entry_choice_field = (label, editable) => ({fieldname: "entry_choice", label: __(label),
		fieldtype: "Autocomplete", ignore_validation: true, options: [], read_only: !editable});
	p.bind_entry_choice = (form, {kind, context, reference, title, editable, on_select, on_clear, company}) => {
		const control = form.fields_dict.entry_choice;
		const doctype = {product: "ERP Product", supplier: "ERP Supplier", customer: "ERP Customer"}[kind];
		const create_value = "pearnly_create__link_option";
		let arrow;
		const update_arrow = () => {
			const available = Boolean(form.get_value(reference));
			arrow?.toggle(available);
			$(control.input_area).toggleClass("pearnly-has-link-actions", available);
		};
		let choices = [], listed_for = null, revision = 0, value_revision = 0, sync_revision = 0, applied = "", pending = Promise.resolve();
		// 同税号几个对方档（12-14）：栏空着时下拉按这个税号列出那几个档（`require`）
		let hint = "";
		let printed = ""; // 物料没定的行（`ask`）：票面品名，选了物料也留在行上，下次同名的票才认得
		// Search/focus refreshes must not cancel a valid scan. Only a changed value,
		// a new scan, an OCR refill or a master refresh supersedes its result.
		const current = own => own === value_revision && control.$wrapper[0].isConnected;
		const field = kind === "product" ? "product_name" : kind === "supplier" ? "supplier_name" : "customer_name";
		// 物料带「分类 · 特性/颜色」（服务端 `spec`，岳父 11-01）：同名不同色 / 尺寸在下拉里分得开
		const label = row => `${row[field]}${row.spec ? " · " + row.spec : ""} · ${row.code || row.express_code || row.tax_id || row.name}${row.branch_no ? " / " + row.branch_no : ""} · ${row.name}`;
		const sync = async () => {
			if (!editable || !control.$wrapper[0].isConnected) return;
			const value = String(control.$input?.val() || "").trim();
			if (value === applied) return pending;
			const own = ++sync_revision;
			const valid = () => own === sync_revision && control.$wrapper[0].isConnected;
			++revision; ++value_revision;
			applied = value;
			const row = choices.find(item => label(item) === value);
			pending = pending.catch((caughtError) => { globalThis.pearnlyCaught?.(caughtError, "entry-choice"); return (() => {})(caughtError); }).then(async () => {
				if (!valid()) return;
				const was_linked = Boolean(form.get_value(reference));
				await form.set_values({[reference]: row?.name || "", [title]: row?.[field] || value});
				if (!valid()) return;
				if (row) {
					await on_select(row);
					if (valid() && printed) await form.set_value(title, printed);
					if (valid()) {
						applied = row[field];
						await control.set_value(applied);
					}
				} else if (!value || was_linked) {
					// OCR/free text has its own document details. Correcting its spelling
					// must not erase those details unless the field is actually cleared.
					await on_clear?.();
				}
				update_arrow();
			});
			return pending;
		};
		const set_rows = rows => {
			choices = rows;
			control.set_data([...rows.map(row => ({label: label(row), value: label(row)})),
				...(editable && p.link_can_create(doctype) ? [{value: create_value,
					label: __("Create a new {0}", [p.link_editors[doctype]?.label || __(doctype)])}] : [])]);
		};
		if (editable) {
			// Keep the Link's title/detail and plus-action presentation. Autocomplete
			// only permits unbound OCR text; it does not need a different visual style.
			// Master data stays textContent, never executable HTML.
			control.awesomplete.filter = () => true;
			control.awesomplete.item = item => {
				const node = document.createElement("li");
				node.setAttribute("role", "option");
				node.setAttribute("aria-selected", "false");
				const content = document.createElement("p");
				if (item.value === create_value) {
					const action = document.createElement("span");
					action.className = "link-option pearnly-link-option";
					const icon = document.createElement("i");
					icon.className = "fa fa-plus mr-1";
					icon.setAttribute("aria-hidden", "true");
					action.append(icon, document.createTextNode(" " + item.label));
					content.append(action);
				} else {
					const row = choices.find(choice => label(choice) === item.value);
					const name = document.createElement("strong");
					name.textContent = row?.[field] || item.label;
					content.append(name);
					if (row) {
						const detail = document.createElement("span");
						detail.className = "small";
						// 供应商 / 客户再带账本编码：同名同税号的 ERP 档与 Express 档第二行分得开（12-10 走查 O3，同 LINE `masters.labels`）
						// 没有编号、税号的不拿内部编号顶（12-24）
						detail.textContent = [[row.code || row.tax_id, row.branch_no].filter(Boolean).join(" / "),
							kind !== "product" && row.express_code].filter(Boolean).join(" · ");
						if (detail.textContent) content.append(document.createElement("br"), detail);
					}
				}
				node.append(content);
				return node;
			};
			const search = frappe.utils.debounce(async () => {
				const own = ++revision, text = control.$input.val();
				const selected = form.get_value(reference) && text === form.get_value(title);
				const rows = await p.call("pearnly_erp_portal.masters.selection.api_choices",
					{kind, context, txt: selected || !text ? hint : text, company: company?.() || undefined});
				if (own !== revision || !control.$wrapper[0].isConnected || !control.$input.is(":focus")) return;
				listed_for = selected ? "" : text;
				set_rows(rows); control.awesomplete.evaluate();
			}, 180);
			// 回车时下拉还是没按这串字刷新过的旧列表（扫码枪打完码立刻补回车、网慢时都会这样）：不认旧列表里高亮的那项，
			// 按这串字查（物料按编码 / 条码 / 二维码 / 单位条码准确查，同扫码按钮）；只有一个就填上，否则只刷新下拉、不替人选
			// （10-24 验收：扫一个条码填成了列表首项的另一件物料）。下拉已经是按这串字查出来的，照原生回车选高亮项。
			control.input.addEventListener("keydown", event => {
				if (event.key !== "Enter") return;
				const text = String(control.$input.val() || "").trim();
				const chosen = form.get_value(reference) && text === String(form.get_value(title) || "").trim();
				if (!text || text === listed_for || chosen) return;
				event.preventDefault(); event.stopImmediatePropagation();
				const own = ++value_revision;
				++revision;
				control.awesomplete.close();
				void p.call("pearnly_erp_portal.masters.selection.api_choices",
					{kind, context, txt: text, scan: kind === "product" ? 1 : undefined, company: company?.() || undefined})
					.then(async rows => {
						if (!current(own)) return;
						listed_for = text;
						set_rows(rows);
						// 按码 / 名称完全相同查的没有 certain；打字找的只有不靠容错的才替人填
						if (rows.length === 1 && rows[0].certain !== 0) {
							await control.set_value(label(rows[0])); await sync();
						} else if (control.$input.is(":focus")) {
							control.awesomplete.evaluate();
						}
					});
			}, true);
			control.input.addEventListener("awesomplete-select", event => {
				if (event.text?.value !== create_value) return;
				event.preventDefault(); event.stopImmediatePropagation();
				control.awesomplete.close();
				p.open_link_create(doctype, control.$input, control);
			}, true);
			control.$input.on("input.entry-choice", () => {++revision; void sync(); search();});
			control.$input.on("focus.entry-choice click.entry-choice", search);
			control.$input.on("change.entry-choice awesomplete-selectcomplete.entry-choice", () => void sync());
			// Only product choices carry the scanner: suppliers and customers have no code to
			// scan. Same declaration as the shared Link fields (`p.scan_doctypes`, scan.js).
			const button = (p.scan_doctypes || []).includes(doctype)
				? $('<button type="button" class="btn btn-default btn-xs pearnly-link-scan"></button>')
					.attr({title: __("Scan"), "aria-label": __("Scan")}).html(frappe.utils.icon("scan-barcode", "sm"))
				: null;
			const holder = $(control.input_area).addClass("pearnly-link-scan-input").append(button || []);
			arrow = $('<span class="link-btn"><a class="btn-open" href="#"></a></span>').appendTo(holder);
			arrow.find("a").attr({title: __("Open Link"), "aria-label": __("Open Link")})
				.html(frappe.utils.icon("arrow-right", "xs")).on("click", event => {
					event.preventDefault(); event.stopPropagation();
					p.open_link_record(doctype, form.get_value(reference), control.$input, control);
				});
			update_arrow();
			p.watch_master_control(control, doctype, () => {++revision; ++value_revision; set_rows([]);});
			button?.on("click", () => {
				const own = ++value_revision;
				++revision;
				return p.scan({kind: "all", on_result: async code => {
					if (!current(own)) return;
					const rows = await p.call("pearnly_erp_portal.masters.selection.api_choices", {kind, context, txt: code, scan: 1, company: company?.() || undefined});
					if (!current(own)) return;
					++revision;
					listed_for = code;
					set_rows(rows);
					if (rows.length === 1) {
						await control.set_value(label(rows[0])); await sync();
					} else {
						// Unknown scans remain search text, never a fabricated master reference.
						await control.set_value(code); await sync(); control.$input.trigger("focus");
						if (!rows.length) frappe.show_alert({message: __("No results found"), indicator: "orange"});
					}
				}});
			});
		}
		return {
			sync,
			async show() {
				++revision; ++value_revision; ++sync_revision; choices = [];
				applied = form.get_value(title) || "";
				await control.set_value(applied);
				update_arrow();
			},
			// 服务端没定下物料的行（`pick_item`，D-271）：票面品名留着，栏里空着、原生必填，下拉按品名列；不选、不打字交不了。
			// `optional`（只记账的行）：不带物料也能交，栏里照旧显示品名。行上原来挂着物料的，它的编码、条码一起去掉——留着会按编码认回去；
			// 识别来的行没挂物料，编码是票面印的，留着
			async ask({optional = false} = {}) {
				const text = form.get_value(title) || "", linked = Boolean(form.get_value(reference));
				hint = printed = text;
				++revision; ++value_revision; ++sync_revision; choices = [];
				applied = optional ? text : "";
				if (!optional) form.set_df_property("entry_choice", "reqd", 1);
				await form.set_values({[reference]: "", ...(linked ? Object.fromEntries(["code", "barcode"].filter(key => form.fields_dict[key]).map(key => [key, ""])) : {})});
				await control.set_value(applied);
				update_arrow();
			},
			// 同税号几个对方档、没选（识别后 / LINE 卡片「编辑」打开，服务端 `party_several`）：栏留空、原生必填、聚焦，
			// 下拉列出这个税号的那几个档；提交时服务端同样拒（`masters.selection.require_pick`）
			async require(on, tax) {
				hint = on ? String(tax || "") : "";
				form.set_df_property("entry_choice", "reqd", on ? 1 : 0);
				if (!on) return;
				await form.set_values({[reference]: "", [title]: ""});
				await this.show();
				control.$input.trigger("focus");
			},
		};
	};
})();
