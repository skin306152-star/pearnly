"""主数据接口层。业务与权限在 services，这里只做参数解析。"""

import frappe

from pearnly_erp_portal.masters import company, customers


def _clean(kwargs):
    kwargs.pop("cmd", None)
    return kwargs


# ── 公司主档 / 公司资料 ─────────────────────────────────────────────────────
#
# 同一张表两个页面：列表页（公司主档）看登记过哪些公司；资料页（公司资料）看默认那条
# 的详细资料。不带 `name` 的读取与写入都落在默认公司上 —— 资料页不需要先知道公司名。


@frappe.whitelist()
def api_list_companies(**kwargs):
    return company.list_companies(**_clean(kwargs))


@frappe.whitelist()
def api_count_companies(**kwargs):
    return company.count_companies(**_clean(kwargs))


@frappe.whitelist()
def api_company_context():
    """页面启动要的两件事：我能用哪些公司、当前是哪家（切换公司那颗按钮用）。"""
    return {"companies": company.company_options(), "current": company.active_company()}


@frappe.whitelist(methods=["POST"])
def api_set_active_company(name):
    """切换当前公司（写自己的用户默认值，官方同一个键）。"""
    return company.set_active_company(name)


@frappe.whitelist(methods=["POST"])
def api_create_company(**kwargs):
    return company.create_company(**_clean(kwargs))


@frappe.whitelist()
def api_get_profile(**kwargs):
    kwargs = _clean(kwargs)
    return company.get_profile(kwargs.get("name"))


@frappe.whitelist()
def api_company_warehouses(company_name=None, include_inactive=1, start=0, limit=20, search="", sort_by=None, sort_order=None):
    """仓库页的一页：某家公司名下的仓库，默认看当前公司。"""
    from pearnly_erp_portal.inventory import warehouses

    return warehouses.page_warehouses(company=company_name, include_inactive=bool(int(include_inactive)), start=start,
                                      limit=limit, search=search, sort_by=sort_by, sort_order=sort_order)


# ── 公司页的「收银台 / 收款方式」那一节 ──────────────────────────────────────
# 判据是 `company.manage`（不是收银岗位）：建公司时就要把这些配好，那会儿还不一定有人
# 已经拿到收银岗位。收银**业务**接口（开班、卖货）仍旧判 `cashier.*`，见 `cashier/api.py`。

@frappe.whitelist(methods=["POST"])
def api_set_payment_methods(**kwargs):
    kwargs = _clean(kwargs)
    return company.set_payment_methods(kwargs.pop("company_name", None),
                                       kwargs.pop("methods", None))


@frappe.whitelist(methods=["POST"])
def api_save_company_terminals(**kwargs):
    """公司页「收银台」那张表一次提交（新增 / 改名 / 换仓 / 启停）。"""
    kwargs = _clean(kwargs)
    return company.save_terminals(kwargs.pop("company_name", None), kwargs.pop("rows", None))


@frappe.whitelist(methods=["POST"])
def api_update_profile(**kwargs):
    return company.update_profile(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_update_company(**kwargs):
    kwargs = _clean(kwargs)
    return company.update_company(kwargs.pop("name", None), **kwargs)


@frappe.whitelist(methods=["POST"])
def api_disconnect_express(name=None, **kwargs):
    return company.disconnect_express(name)


# ── 从连接添加（公司接入重做第 2 批）：同 CC 选公司弹窗同一份目录与建法（`cc_service`）──────────────


@frappe.whitelist(methods=["GET"])
def api_connection_choices(search=None, adapter=None, start=0, limit=None):
    from pearnly_erp_portal.masters import cc_service

    return cc_service.connection_list(search, adapter, start, limit or cc_service.PAGE_MAX)


@frappe.whitelist(methods=["POST"])
def api_connection_rescan():
    from pearnly_erp_portal.masters import cc_service

    return cc_service.rescan()


@frappe.whitelist()
def api_connection_rescan_pending(devices=None):
    from pearnly_erp_portal.masters import cc_service

    return cc_service.rescan_pending(devices)


@frappe.whitelist(methods=["POST"])
def api_add_from_connections(items=None):
    from pearnly_erp_portal.masters import cc_service, ledger_prompt

    made = cc_service.create_many(items)
    ledger_prompt.mark_seen()
    frappe.db.commit()
    return made


@frappe.whitelist(methods=["POST"])
def api_new_ledgers_seen():
    from pearnly_erp_portal.masters import cc_service, ledger_prompt

    cc_service.require_build()
    ledger_prompt.mark_seen()
    frappe.db.commit()
    return {"ok": True}


# ── 客户 ────────────────────────────────────────────────────────────────────


@frappe.whitelist()
def api_list_customers(**kwargs):
    return customers.list_customers(**_clean(kwargs))


@frappe.whitelist()
def api_count_customers(**kwargs):
    return customers.count_customers(**_clean(kwargs))


@frappe.whitelist()
def api_get_customer(**kwargs):
    kwargs = _clean(kwargs)
    return customers.get_customer(kwargs.get("name"))


@frappe.whitelist(methods=["POST"])
def api_create_customer(**kwargs):
    return customers.create_customer(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_lookup_tax(tax_id, branch=0):
    """按税号查泰国税务局（RD）的官方登记信息（旧项目同一条路，落点在本仓）。

    建供应商/客户时用：填税号 → 点查询 → 抬头/地址/分支/邮编自动带出来。
    **失败不抛异常**（外部接口连不上不该拦住建档），由界面按 `error` 出提示。
    """
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.masters import rd

    guard.require("tax.lookup")
    return rd.lookup(tax_id, branch)


@frappe.whitelist(methods=["POST"])
def api_update_customer(**kwargs):
    kwargs = _clean(kwargs)
    return customers.update_customer(kwargs.pop("name", None), **kwargs)
