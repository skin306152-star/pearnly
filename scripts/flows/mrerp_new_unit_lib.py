"""两产品「推往 MR.ERP 的票，新物料单位让人选一次」流程共用的合成主档：单位表两个单位、已有一件物料，其余各项都只有一个或已有最常用的
（不问；单位没有最常用的，也不该多问「默认单位」），菜单各类只有一个已关联的（不问）。编造，不连真 MR.ERP。"""
from __future__ import annotations

UNITS = [{"code": "PCS", "name": "ชิ้น"}, {"code": "BOX", "name": "กล่อง"}]
CHOSEN = {field: {"code": "1000-01", "name": "Account"} for field in ("expense_account", "bank_account")}
KNOWN = "Flow item MR.ERP already has"

MASTERS = f'''
from pearnly_core.mrerp import new_units as _new_units
_one = lambda code, name: [{{"code": code, "name": name}}]
MR_FIELDS = {{"branch": _one("00000", "HQ"), "dept": _one("D1", "Dept"), "job": _one("J1", "Job"), "store": _one("S1", "Store"),
    "employee": _one("E1", "Flow Staff"), "area": _one("000001", "Area"), "delivery": _one("000001", "Own"),
    "customer_type": _one("C1", "AR"), "supplier_type": _one("P1", "AP"), "product_group": _one("01", "Goods"),
    "unit": {UNITS!r}, "chart": _one("1000-01", "Account"), "head_branch": "00000",
    "suggested": {{"ar_account": "1000-01", "ap_account": "1000-01"}},
    "items": _new_units.item_marks({{"inpdupdata": [[1, "OLD-1", {KNOWN!r}]]}})}}
MR_CHOSEN = {CHOSEN!r}
_menu = lambda code, label: [{{"idmenu": code, "label": label, "linked": True}}]
def mr_boxed(name):
    """MR.ERP 里另有一件按「กล่อง」买卖的物料，单位推送时读到过（D-80）。"""
    MR_FIELDS["items"] = _new_units.item_marks({{"inpdupdata": [[1, "OLD-1", {KNOWN!r}], [2, "OLD-2", name]]}})
    MR_FIELDS["item_units"] = {{"OLD-2": {{"std": "BOX", "buy": "BOX", "buy_factor": "1", "sell": "BOX", "sell_factor": "1",
                                         "names": {{"BOX": "กล่อง"}}, "name": name}}}}
MR_PAGES = {{"impaptran": _menu("68", "ซื้อ"), "impartran": _menu("119", "ขายเชื่อ"), "imparse": _menu("126", "ใบขายเงินสด")}}
'''
