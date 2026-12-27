"""原生文件列表按所挂单据收窄（D-47，12-23）。

框架只看「这类单据能不能读」：只看自己的员工列不出同事的采购 / 销售 / 收款，却列得出它们附件的文件名与地址（打开被单据权限拒），
别家公司的也一样。这里让 File 的列表条件跟着所挂单据自己的列表条件走（hooks ``permission_query_conditions``），不另写一份范围。
任务卡片的附件另按看板判（`work.access.file_query`）。
"""
import frappe

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.masters import company as companies

# 产品往上挂附件的单据。新的一种在这里加；要登记了自己的列表条件（没登记等于不收窄，`tests/test_erp_file_scope.py` 逐个核）
ATTACHED = ("Purchase Document", "ERP Sales Document", "ERP Collection", "ERP LINE Intake", "ERP Stock Entry",
            "ERP Stock Count Entry", "ERP Product",
            # 盘点任务删了、照片等后台删的那一会儿挂在任务名下（`originals.attached`）：任务已经没有，谁也列不出
            "ERP Stock Count",
            # 产品自己不往上挂，但「看全部记录」与只看自己的也管它们（12-24 核漏）：直接写库或以后加了附件也不漏
            "ERP Sale", "ERP Shift")
# 列表条件里没有公司、靠原生 User Permission 按公司收窄的（框架列单据时另加，不在登记的条件里）：这里补上，否则列得出别家公司的（12-24）
BY_COMPANY = ("ERP LINE Intake",)
# 列表条件带副作用的另给一份只取条件的：物料列表会顺手请账本核一次主档，列文件不该触发
QUIET = {"ERP Product": ["pearnly_erp_portal.masters.access.product_scope"]}


def _scope(doctype, user, allowed) -> str:
    """这类单据的列表条件，加上原生 If Owner（框架列父单时另加的那一条：有一行不带的就不加）。``allowed``：本人能用的公司。"""
    paths = QUIET.get(doctype) or (frappe.get_hooks("permission_query_conditions", {}) or {}).get(doctype, [])
    try:
        found = [frappe.call(frappe.get_attr(path), user, doctype=doctype) for path in paths]
        if doctype in BY_COMPANY:
            places = ", ".join(frappe.db.escape(name) for name in ("", *allowed))
            found.append(f"ifnull(`tab{doctype}`.`company`, '') in ({places})")  # 没填公司的同原生：不按公司挡
    except frappe.PermissionError:
        frappe.clear_last_message()
        return "1=0"  # 一家能用的公司都没有：这类附件一个都不列，别的文件（任务卡片等）照常
    if guard.own_only(doctype, user):
        found.append(f"`tab{doctype}`.`owner` = {frappe.db.escape(user)}")
    return " and ".join(f"({condition})" for condition in found if condition)


def file_query(user=None) -> str:
    user = user or frappe.session.user
    if user == "Administrator":
        return ""
    names = ", ".join(frappe.db.escape(doctype) for doctype in ATTACHED)
    parts = [f"COALESCE(`tabFile`.attached_to_doctype, '') not in ({names})"]
    allowed = companies.allowed_companies(user)
    for doctype in ATTACHED:
        condition = _scope(doctype, user, allowed)
        kind = f"`tabFile`.attached_to_doctype = {frappe.db.escape(doctype)}"
        parts.append(f"({kind} and `tabFile`.attached_to_name in (select `tab{doctype}`.name from `tab{doctype}` where {condition}))"
                     if condition else f"({kind})")
    return f"({' or '.join(parts)})"
