"""单据上的部门（2026-12-22）：采购、销售、入库 / 出库 / 调拨 / 物料调整单单头一栏，照 Express 一张单一个部门、可以留空。

所有入口（网页表单、LINE、CC、接口）存单时都经 :func:`settle`：

- 载荷里给了这一栏（含空串）就是人定的，照它存；给的部门必须是这家公司启用的（原单 / 草稿上本来就挂着的停用部门照旧留着）；
- 没给这一栏（LINE、CC、接口没问的）按 :func:`offered` 取建议值，没有建议就留空——不出必答题。

建议值只来自账本（CC 桌面版读主档时报来的 ``facts``），依次是：仓库绑定的部门（``warehouses[].department``）→ 这类单近一年固定用的那个
（``department_usage``，口径在共用层 `express_rules.push.department_usage`，与 Cowork 按批预选同一份；平时基本不填的预填「不记部门」，到此为止）→ 单据簿的默认部门
（``department_books``，这类单的几本簿都一样才给）。没报的（旧版、没接 Express 的公司）没有建议。表单打开时预填的也是它
（`warehouses.api_prefill`），看得见、可以改。

写进账本带什么见 :func:`wire`：选了的带账本部门码；有建议、人清空的明确不记；没有建议又空着的不带，照旧交给单据簿默认。

调拨单的部门要认得载荷 29 的 CC 桌面版才写得进 Express（`express.stock_entry.TRANSFER_DEPARTMENT_PAYLOAD_VERSION`）；没选部门的照旧。
"""
import frappe
from frappe import _

DOCTYPE = "ERP Department"  # 主档的维护在 `masters.departments`
UNAVAILABLE = "This department is not available"
PURCHASE, SALES, STOCK_IN, STOCK_OUT, STOCK_ADJUST, TRANSFER = \
    "purchase", "sales", "stock_in", "stock_out", "stock_adjust", "transfer"
# 单据种类 → 它在 Express 里会写成的单别 / 簿
PREFIXES = {PURCHASE: ("RR", "HP"), SALES: ("IV", "HS"), STOCK_IN: ("PI",), STOCK_OUT: ("OU", "ZZ", "XS", "PD"),
            STOCK_ADJUST: ("JU", "TK"), TRANSFER: ("RL",)}
FILTER = {"column": "department", "link": (DOCTYPE, "department_name")}  # 列表原生筛选的白名单写法（`list_filters.conditions`）
NOT_GIVEN = object()  # 载荷里没有这一栏（与人清空的空串分开）


def kind_of(direction) -> str:
    """出入库单的方向 → 部门用的单据种类（同 `warehouses.KINDS`）。"""
    return {"in": STOCK_IN, "out": STOCK_OUT, "adjust": STOCK_ADJUST, "transfer": TRANSFER}.get(str(direction or ""), "")


def used(company) -> bool:
    """这家公司有启用的部门（没有就不出这一栏）。"""
    return bool(company and frappe.db.exists(DOCTYPE, {"company": company, "is_active": 1}))


def choose(company, value, keep=None):
    """人给的部门 → 档名；空回 None。认档名，也认这家公司的部门编号。不是这家公司启用的拒收；``keep``（单上原来的）停用了也留。"""
    value = str(value or "").strip()
    if not value:
        return None
    row = frappe.db.get_value(DOCTYPE, value, ["name", "company", "is_active"], as_dict=True) \
        or frappe.db.get_value(DOCTYPE, {"company": company, "department_code": value}, ["name", "company", "is_active"],
                               as_dict=True)
    if not row or row.company != company or not (row.is_active or row.name == keep):
        frappe.throw(_(UNAVAILABLE))
    return row.name


def _by_code(company, code):
    code = str(code or "").strip()
    return frappe.db.get_value(DOCTYPE, {"company": company, "express_code": code, "is_active": 1}, "name") if code else None


def offered(company, kind, day=None, warehouse=None):
    """建议用哪个部门（档名）；没有回 None。只读账本报来的资料。"""
    return advice(company, kind, day, warehouse)[0]


def advice(company, kind, day=None, warehouse=None) -> tuple:
    """``(建议的部门档名或 None, 空着算不算明确不记)``。平时基本不填部门的账套预填「不记部门」，不取单据簿默认（同 Cowork 按批预选，
    用户 12-22 定）。"""
    if kind not in PREFIXES or not used(company):
        return None, False
    from pearnly_core.express_rules.push import department_usage
    from pearnly_erp_portal.express import book_match, contracts, facts

    book = book_match.book_for(company, day)
    data = book_match.data_of(book) if book else None
    if not data:
        return None, False
    if warehouse:
        code = frappe.db.get_value("ERP Warehouse", warehouse, "express_code")
        bound = next((row.get("department") for row in contracts.rows(data.get("warehouses"))
                      if code and str(row["code"]).strip() == code), None)
        if bound:
            return _by_code(company, bound), False
    found = facts.departments(data)
    codes = [str(row["code"]).strip() for row in contracts.rows(data.get("departments"))]
    usage = department_usage.counts(found["usage"], PREFIXES[kind])
    state, code = department_usage.usual(usage, codes)
    if state == department_usage.FIXED:
        return _by_code(company, code), False
    if state == department_usage.UNUSED:
        return None, True
    # 没有固定用的（张数太少、在几个里换）：同 Express 新建单据，照单据簿默认
    defaults = {found["books"][prefix] for prefix in PREFIXES[kind] if prefix in found["books"]}  # 账套里没有的簿不影响
    return (_by_code(company, next(iter(defaults))) if len(defaults) == 1 else None), False


def settle(company, kind, value=NOT_GIVEN, *, keep=None, day=None, warehouse=None, was_cleared=None) -> dict:
    """存单时单头写的两栏 ``{"department", "department_cleared"}``。``value``：载荷里的值，没有这一栏给 :data:`NOT_GIVEN`；``keep``：单上
    原来的。``department_cleared``：存单这一刻有建议、人却交了空的，或这份账套平时基本不填——明确不记，写账时不再取账本默认（:func:`wire`）。只在存单时定：
    账套资料可能单据存下之后才读到，那时才有的建议不算人清空过。``was_cleared``：再存一张已有的单（草稿再存、「修改」原单）时给它原来的
    ``department_cleared``：部门原来空着、这次交的还是空的，照原来的算，不按这一刻有没有建议重算（12-23）。"""
    if kind not in PREFIXES:
        return {"department": None, "department_cleared": 0}
    department = keep if value is NOT_GIVEN else choose(company, value, keep)
    if department:
        return {"department": department, "department_cleared": 0}
    found, none = advice(company, kind, day, warehouse)
    if value is NOT_GIVEN and found:
        return {"department": found, "department_cleared": 0}
    if value is not NOT_GIVEN and not keep and was_cleared is not None:
        return {"department": None, "department_cleared": int(bool(was_cleared))}
    return {"department": None, "department_cleared": int(bool(found) or none)}


def wire(doc):
    """写账规则要的部门（`express_rules.push.choices.resolve` 的 ``fixed["department"]``）：账本部门码；人清空了建议的 → 「不记部门」；
    只是空着、或挂的部门账本里没有 → 空串（不带，照旧由账本自己的默认定）。"""
    from pearnly_core.express_rules.push.choices import DEPARTMENT_NONE

    if doc.get("department"):
        return ledger_code(doc.get("department"))
    return DEPARTMENT_NONE if doc.get("department_cleared") else ""


def ledger_code(department) -> str:
    """这个部门在账本里的码（没接账本时自己建的没有）；停用的（账本里已没有了）回空串。"""
    row = frappe.db.get_value(DOCTYPE, department, ["express_code", "is_active"], as_dict=True) if department else None
    return str(row.express_code or "") if row and row.is_active else ""


def options(company) -> list:
    """这家公司启用的部门 ``[{"code": 档名, "name": "编号 · 名称"}]``，按编号排（CC 引导卡的下拉；网页走原生 Link 的服务端搜索）。"""
    rows = frappe.get_all(DOCTYPE, filters={"company": company, "is_active": 1}, order_by="department_code asc, name asc",  # bounded: 一家公司的部门
                          fields=["name", "department_code", "department_name"], limit_page_length=0) if company else []
    return [{"code": row.name, "name": _joined(row)} for row in rows]


def _joined(row) -> str:
    return " · ".join(dict.fromkeys(part for part in (row.department_code, row.department_name) if part))


def labels(names) -> dict:
    """``{档名: 「编号 · 名称」}``（打印、导出用；同仓库 `warehouses.label` 的写法），一次查回。"""
    names = sorted({name for name in names if name})
    rows = frappe.get_all(DOCTYPE, filters={"name": ["in", names]},  # bounded: 单据上用到的部门
                          fields=["name", "department_code", "department_name"], limit_page_length=0) if names else []
    return {row.name: _joined(row) for row in rows}


def label(department) -> str:
    return labels([department]).get(department, "")


def attach_names(rows) -> list:
    """列表这一页各行补上 ``department_name``（一次查回）。"""
    names = sorted({row.get("department") for row in rows if row.get("department")})
    found = dict(frappe.get_all(DOCTYPE, filters={"name": ["in", names]}, fields=["name", "department_name"],  # bounded: 这一页用到的部门
                                as_list=True)) if names else {}
    for row in rows:
        row["department_name"] = found.get(row.get("department")) or ""
    return rows
