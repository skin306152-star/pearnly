"""默认收银台、默认公司带上唯一键 ``default_key``（12-03 #11：先查再插，并发首次开班 / 首次取默认公司会建出两台 / 两家默认）。

放在 ``[post_model_sync]``：新列由模型同步建好（全是空，唯一索引允许多个空），这里给存量的默认行填上：每家公司是默认的收银台
里最早建的那台填公司名；默认公司里最早建的那家填 ``default``。已经有两台 / 两家默认的（并发留下的），其余的只取消默认标记
（``is_default = 0``），不删行、不改别的列；取消了几条记一条错误日志。可重复执行（第二次都已填好，什么都不改）。
"""
import frappe

TERMINAL = "ERP POS Terminal"
COMPANY = "ERP Company"


def plan() -> dict:
    """``{"terminals": [(名字, 键或 None)], "companies": [...]}``：每一行要写成的唯一键，None = 取消默认。只读。"""
    out = {"terminals": [], "companies": []}
    seen = set()
    for name, company, key in frappe.db.sql(f"""select name, company, default_key from `tab{TERMINAL}`
            where is_default = 1 order by company, creation, name"""):
        if not company:
            continue  # 没有公司的旧行：不填键（唯一索引只认非空），也不动它的默认标记
        wanted = None if company in seen else company
        seen.add(company)
        if wanted is None or key != wanted:  # 多余的默认（只查 is_default = 1 的行）一律取消标记
            out["terminals"].append((name, wanted))
    first = True
    for name, key in frappe.db.sql(f"""select name, default_key from `tab{COMPANY}`
            where is_default = 1 order by creation, name"""):
        wanted = "default" if first else None
        first = False
        if wanted is None or key != wanted:  # 多余的默认（只查 is_default = 1 的行）一律取消标记
            out["companies"].append((name, wanted))
    return out


def execute():
    if not (frappe.db.has_column(TERMINAL, "default_key") and frappe.db.has_column(COMPANY, "default_key")):
        return
    found = plan()
    dropped = []
    # 先清后填：取消默认的先写空，免得填键时撞上同一家另一行留着的旧键
    for doctype, rows in ((TERMINAL, found["terminals"]), (COMPANY, found["companies"])):
        for name, key in rows:
            if key is None:
                frappe.db.set_value(doctype, name, {"is_default": 0, "default_key": None}, update_modified=False)
                dropped.append(f"{doctype}:{name}")
        for name, key in rows:
            if key is not None:
                frappe.db.set_value(doctype, name, "default_key", key, update_modified=False)
    if dropped:
        frappe.cache.delete_key("bootinfo")
        frappe.log_error(title="ERP duplicate defaults cleared", message=", ".join(dropped)[:2000])
