"""流水的来源单据：一条库存流水（或一台的出库记录）→ 点开时打开的那张单（12-12 polymer：流水整行点开单据）。

库存页的流水弹窗、收发存二级页明细、物料按台记录共用这一处；页面只按这里给的 ``{doctype, name}`` 打开（`p.open_source`）。

- 来源类型照 `express.masters.KNOWN_REFS` 全覆盖：出入库 / 调拨 / 物料调整（``stock_entry``）与盘点生成的调整单（``count``，
  流水的 ref_id 就是那张出入库单）→ ERP Stock Entry；``purchase`` → 采购单；``ERP Sales Document`` → 销售单；``sale`` / ``refund``
  → 收银小票。作废冲回（``void``）打开原单：原单的类型取同一 ref_id 的非作废流水。期初、Express 同步调整、按台期初不是单据，不给。
- **能不能打开由服务端定**：每类单据一次原生 ``get_list``（走各自登记的 ``permission_query_conditions``：能力 + 公司 / 仓范围），
  读不到的单不给目标。打开时各单的取单接口照旧再判一次。
"""
import frappe

MOVEMENT = "ERP Stock Movement"
ENTRY = "ERP Stock Entry"
VOID = "void"
DOCTYPES = {"stock_entry": ENTRY, "count": ENTRY, "purchase": "Purchase Document",
            "ERP Sales Document": "ERP Sales Document", "sale": "ERP Sale", "refund": "ERP Sale"}
CHUNK = 500


def _chunks(names):
    names = sorted(names)
    for start in range(0, len(names), CHUNK):
        yield names[start:start + CHUNK]


def _void_origins(ids) -> dict:
    """被作废的单 → 它原来的来源类型（同一 ref_id 的非作废流水）。"""
    found = {}
    for chunk in _chunks(ids):
        rows = frappe.get_all(MOVEMENT, filters={"ref_id": ["in", chunk], "ref_type": ["in", list(DOCTYPES)]},  # loop-query: 按名单分块，每块 500 个一次取回
                              fields=["ref_id", "ref_type"], group_by="ref_id, ref_type", order_by="ref_id asc",
                              limit_page_length=len(chunk) * len(DOCTYPES))
        for row in rows:
            found.setdefault(row.ref_id, row.ref_type)
    return found


def readable(doctype, names) -> set:
    """这些单里当前用户读得到的（原生读权限 + 各自登记的 permission_query_conditions）。别处的「能不能点开」也用它（12-12）。"""
    # 没有这类单据读权限的人（如没有采购岗位的库管）：原生 get_list 会直接拒绝并留一条提示，这里先判、整类不给
    if not frappe.has_permission(doctype, "read"):
        return set()
    readable = set()
    for chunk in _chunks(names):
        readable.update(frappe.get_list(doctype, filters={"name": ["in", chunk]}, pluck="name",  # loop-query: 按名单分块，每块 500 个一次
                                        limit_page_length=len(chunk)))
    return readable


def targets(pairs) -> dict:
    """``[(ref_type, ref_id)]`` → ``{(ref_type, ref_id): {"doctype", "name"}}``；不是单据、单不在了或读不到的不在结果里。"""
    pairs = {(ref_type or "", ref_id) for ref_type, ref_id in pairs if ref_id}
    origins = _void_origins({ref_id for ref_type, ref_id in pairs if ref_type == VOID})
    wanted = {}
    for ref_type, ref_id in pairs:
        doctype = DOCTYPES.get(origins.get(ref_id) if ref_type == VOID else ref_type)
        if doctype:
            wanted[(ref_type, ref_id)] = doctype
    allowed = {doctype: readable(doctype, {ref_id for key, ref_id in wanted if wanted[(key, ref_id)] == doctype})  # loop-query: 至多 4 类单据，每类一次
                for doctype in set(wanted.values())}
    return {key: {"doctype": doctype, "name": key[1]} for key, doctype in wanted.items() if key[1] in allowed[doctype]}


def departments(opens) -> dict:
    """流水行的来源单据（:func:`targets` 的结果）→ ``{(doctype, 单名): 部门名称}``：库存不分部门，流水上看得到是哪个部门的单（12-22）。"""
    wanted = {}
    for target in opens.values():
        if target["doctype"] in (ENTRY, "Purchase Document", "ERP Sales Document"):
            wanted.setdefault(target["doctype"], set()).add(target["name"])
    rows = []
    for doctype, names in wanted.items():
        for chunk in _chunks(names):
            found = frappe.get_all(doctype, filters={"name": ["in", chunk], "department": ["is", "set"]},  # loop-query: 至多 3 类单据，按名单分块一次取回（范围已由 `targets` 判过）
                                   fields=["name", "department"], limit_page_length=len(chunk))
            rows += [{"doctype": doctype, "name": row.name, "department": row.department} for row in found]
    if not rows:
        return {}
    from pearnly_erp_portal.masters import document_department

    return {(row["doctype"], row["name"]): row["department_name"] for row in document_department.attach_names(rows)}


# 物料的来由（`products` 的 origin / origin_name）→ 单据：采购、销售自动建的是那张单，盘点新建的是那份盘点（12-12）
ORIGINS = {"purchase": "Purchase Document", "sales": "ERP Sales Document", "stocktake": "ERP Stock Count"}


def origin_target(origin, name):
    """物料来由能打开的那张单（读不到、不是单据来由的回 None）。"""
    doctype = ORIGINS.get(origin or "")
    if not doctype or not name or name not in readable(doctype, {name}):
        return None
    return {"doctype": doctype, "name": name}


def attach(rows, *, ref_type="ref_type", ref_id="ref_id", field="open") -> list:
    """给每行补上 ``field``（打开目标或 ``None``）。"""
    found = targets((row.get(ref_type), row.get(ref_id)) for row in rows)
    for row in rows:
        row[field] = found.get((row.get(ref_type) or "", row.get(ref_id)))
    return rows
