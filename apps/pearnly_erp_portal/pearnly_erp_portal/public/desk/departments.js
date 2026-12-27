/* 部门：**当前公司**名下的部门主档（`/desk/pearnly-departments`，2026-12-22）。
 *
 * 照 Express 的部门表：代码、名称、第二名称、简称。部门属于公司，换公司（左上角那颗）整页跟着换。
 * 接了账本的公司（Express / MR.ERP）部门从账本读回：这里不给「新建」，账本里有的栏位只读（服务端
 * `masters.departments` 与 `express.locks` 同一口径）；没接账本的公司自己建、改、停用。没有删除（被单据引用的只停用）。
 * 按页取、在服务端排序与搜索：部门多的账套有两千多个。
 */
(() => {
	const p = frappe.pearnly;

	p.departments = async (page, t, wrapper, inline = null) => {
		const api = "pearnly_erp_portal.masters.departments.";
		const can_manage = () => Boolean(frappe.model.can_write("ERP Department"));
		// 归不归账本管以列表带回的为准，回来之前当成归：先当成不归、或照可能是旧的启动数据（刚接上账本、没刷新过页面），
		// 接了账本的公司「新建」会闪一下（D-127、D-154）
		let list = null, managed = true, ledger = "";
		const can_create = () => can_manage() && !managed;

		const status_options = () => [t("company.status.active"), t("company.status.inactive")].join("\n");
		const status_value = label => (label === t("company.status.inactive") ? 0 : 1);
		function editor(row) {
			const is_new = !row;
			// 账本读回的、或自己没有维护权：各栏只读、保存键不可点（服务端同一口径）
			const locked = Boolean(row?.ledger) || !can_manage();
			// 接了账本的公司里没接账本时自己建的那几条：代码与名称也不能改（服务端同一口径），只剩停用
			const named = locked || (!is_new && p.department.managed());
			const field = (fieldname, label, options = {}) => ({fieldname, label: t(label), fieldtype: "Data",
				default: row?.[fieldname] || "", read_only: named ? 1 : 0, ...options});
			const dialog = p.dialog(is_new ? t("company.newDepartment") : row.department_name, [
				field("department_code", "company.col.departmentCode", {reqd: 1, length: 20}),
				field("department_name", "company.col.department", {reqd: 1, length: 140,
					default: row?.department_name || inline?.initial || ""}),
				field("name_alt", "company.col.departmentNameAlt", {length: 140}),
				field("short_name", "company.col.shortName", {length: 30}),
				{fieldname: "is_active", label: t("company.col.status"), fieldtype: "Select", options: status_options(),
					read_only: locked ? 1 : 0,
					default: Number(row ? row.is_active : 1) ? t("company.status.active") : t("company.status.inactive")},
			], is_new ? t("company.newDepartment") : __("Save"), async (values, dialog) => {
				const body = {department_code: values.department_code, department_name: values.department_name,
					name_alt: values.name_alt || "", short_name: values.short_name || "",
					is_active: status_value(values.is_active)};
				const saved = await p.call(api + (is_new ? "api_create_department" : "api_update_department"),
					is_new ? {company: frappe.boot.pearnly_company, ...body} : {name: row.name, ...body}, "POST");
				dialog.hide();
				p.success(t(is_new ? "company.notice.created" : "company.notice.saved"), "click");
				await inline?.on_saved?.({...row, ...body, ...saved});
				await list?.reload();
			});
			if (locked) dialog.get_primary_btn().prop("disabled", true);
			return dialog;
		}

		if (inline) {
			// 单据、筛选里部门选择框的「新建」与箭头：原地开同一份弹窗（照仓库，`warehouses.js`）。接了账本的公司选择框里不出
			// 「新建」（下面的 `creatable`）；启动数据还是旧的（刚接上账本没重新登录）时点得到，就说服务端那同一句
			if (!inline.name) {
				const {create_in} = await p.call(api + "api_list_departments", {company: frappe.boot.pearnly_company, limit: 1});
				if (create_in) return frappe.msgprint(create_in);
			}
			return editor(inline.name ? await p.call("frappe.client.get", {doctype: "ERP Department", name: inline.name}) : null);
		}

		page.set_title(__("nav.departments"));
		p.breadcrumbs({label: __("nav.departments"), route: p.subroute("pearnly-departments")});
		const search = page.add_field({fieldname: "q", label: __("Search"), fieldtype: "Data",
			change: () => void list?.reload()});
		const selection = p.selection_action({
			page, list: () => list, sound: "click", empty: restore_new,
			label: rows => (rows.every(row => !Number(row.is_active))
				? t("company.action.bulkEnable", rows.length)
				: t("company.action.bulkDisable", rows.length)),
			// 账本读回的部门启停只认账本
			when: () => can_manage() && !managed,
			reason: () => (can_manage() ? (ledger === "mrerp" ? __("Maintained in MR.ERP") : __("Maintained in Express")) : t("company.onlyAdmin")),
			run: async rows => {
				const enabling = rows.every(row => !Number(row.is_active));
				for (const row of rows) {
					await p.call(api + "api_update_department", {name: row.name, is_active: enabling ? 1 : 0}, "POST");
				}
			},
			success: rows => t("company.notice.updated", rows.length),
		});

		function restore_new() {
			if (!can_create()) return page.clear_primary_action();
			page.set_primary_action(t("company.newDepartment"), () => editor(null));
		}

		list = p.list({page, doctype: "ERP Department", compact_columns: true, selectable: true, on_selection: selection,
			columns: [
				{fieldname: "department_code", label: t("company.col.departmentCode"), width: 120, min_width: 90},
				{fieldname: "department_name", label: t("company.col.department"), width: 240, min_width: 150},
				{fieldname: "name_alt", label: t("company.col.departmentNameAlt"), width: 200, min_width: 130},
				{fieldname: "short_name", label: t("company.col.shortName"), width: 140, min_width: 100},
				{fieldname: "is_active", label: t("company.col.status"), width: 100, min_width: 80,
					format: value => (Number(value) ? t("company.status.active") : t("company.status.inactive")),
					cell_class: value => (Number(value) ? "" : "pearnly-payment-due")},
			],
			on_open: row => editor(row),
			sort_fields: ["department_code", "department_name", "name_alt", "short_name", "is_active"],
			load: async ({start, page_length, sort_by, sort_order}) => {
				const found = await p.call(api + "api_list_departments", {company: frappe.boot.pearnly_company,
					include_inactive: 1, start, limit: page_length, search: search.get_value() || "",
					sort_by: sort_by || "department_code", sort_order: sort_order || "asc"});
				managed = Boolean(found.managed);
				ledger = found.ledger || "";
				// 单据页按这个标记出不出「部门」一栏（`p.department.used`）：刚建第一个部门不用重新登录
				const current = (frappe.boot.pearnly_companies || []).find(row => row.is_current);
				if (current) current.departments = Boolean(found.used);
				if (current) current.departments_managed = managed;
				restore_new();
				return {items: found.items, total: found.total};
			},
			empty_action: null});
		restore_new();
		await list.ready;
		return () => list?.destroy();
	};
	p.link_editors["ERP Department"] = async context => p.departments(null, await p.texts("company."), null, context);
	p.link_editors["ERP Department"].label = __("Department");
	// 接了账本的公司部门只从账本读回：所有部门选择框（采购、销售、出入库、筛选）都不出「新建部门」
	p.link_editors["ERP Department"].creatable = () => !p.department.managed();
})();
