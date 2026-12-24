"""识别用的「本公司」税号与名称（采购、销售、原文核对共用，12-24）：公司档的；没填税号时用它接着的 MR.ERP 账套上报的（取法与 Cowork
同一份 `targets.own_tax`）。接 Express 的公司靠税号认账套，没填就认不出是哪本，拿不到，照没有税号处理（写账时另有原因提示）。"""
import re

import frappe


def of(company) -> tuple:
    """``(只留数字的税号, 名称)``；没有回空串。"""
    from pearnly_core.express_rules.targets import own_tax

    row = frappe.db.get_value("ERP Company", company, ["tax_id", "company_name", "mrerp_enabled", "mrerp_connection", "mrerp_account_set"],
                              as_dict=True) if company else None
    if not row:
        return "", ""
    reported = []
    if not str(row.get("tax_id") or "").strip() and row.get("mrerp_enabled"):
        from pearnly_erp_portal.mrerp import catalog

        reported = catalog.reported_tax(row.get("mrerp_connection"), row.get("mrerp_account_set"))
    return re.sub(r"\D", "", own_tax.for_reading(row.get("tax_id"), reported)), str(row.get("company_name") or "")
