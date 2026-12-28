"""一张 Express 单的载荷实际用到的那几行主档（ADR-021，方案 2.5「准备证据 v2」，D5）。纯函数。

排队的单在电脑来领时不再整份重算比对准备时的全部资料（日期、电脑、版本、整张科目表……），只核与这张单有关的：
服务端事实，加上这里挑出的主档行。挑法：

- 科目：分录行的 ``acc``、明细挂的 ``items_account``、存货科目 ``stock_acccod``、POS 收款科目（载荷里任何叫 ``acc``
  的值）；
- 对方档（供应商 / 客户）：只按代码。没有代码（要新建）的不取任何行：写的那台电脑写时按税号 + 分店（没有税号按名字）
  先找、找不到才建（CC 桌面版 `master_create.ensure_supplier` / `ensure_customer`，12-04 起人确认新建的也复用已建的那条），
  重复由写入端挡住。以前按税号取行（10-23），同一张图拆出的几张同一新对方：第 1 张写成、建出对方后，其余在电脑来领时
  判「用到的变了」转人工，显示「推送目标已变更」（12-14 G）；ERP 领取时不做这道核对，一直是写入端复用。
- 存货：明细行有代码按代码；没有代码（按名字找、找不到才新建，`product_master.ensure_stock_item`）的不取，同上；
- 部门：``depcod``；存货科目组：``stock_acccod``。

每一类取主档里匹配的整行（按代码排好），一行都没匹配上也记一个空表：后来出现了同样算变。行里由账本里的单据数出来的几栏
（:data:`COUNTED`：存货科目组「N 个商品在用」、仓库用没用过、对方的税口径历史）不取：它们只在准备时拿来推荐，载荷已按人定的冻结；
同一批前一张单写成就会变（12-23 D-29：第 1 张新建了一件库存品，后面要新建库存品的单都判「推送目标已变更」）。

服务端事实也只取本单用到的（:func:`used_facts`，第 3 批审查）：科目映射只取映射到本单载荷里那几个科目的行（本站的映射表
不分工作空间，排队几小时里改一条无关映射不该把整队单转人工）；客户映射本就只取这条连接的客户那一行、供应商画像本就只取
本单卖方那一条，原样；银行流水窗口不核（方案第 8 节第 30 条：D5 不含银行流水，载荷已冻结）。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

_ACCOUNT_FIELDS = frozenset(("acc", "items_account", "stock_acccod"))
# 主档行里由账本单据数出来的栏（见文件头），按 :func:`used_masters` 的类别。逐栏为什么变了也不停：
# - ``used_by``（科目组「N 个商品在用」）：准备时给人选组时看，也定要不要由服务端带上组（`stock_acc_group`：挂得最多的就是合格组时不带，由
#   写入端照抄，那种单这一类本来就不比）。带了组的，组还在、仍合格（``fit``）就照写，组没了 / 不合格 / 改名照旧停
# - ``used``（仓库在本账用过没有）：只定准备时要不要出「选仓库」那道题；载荷里的仓码已是人选好的，仓没了 / 改名照旧停
# - ``srv``（对方在本账的服务品税口径历史）：只定准备时要不要问、销项带哪一种，定下的冻结在载荷里。进项没带的：直写由写入端写那一刻
#   按账本历史自己定，代录按默认钮（权责发生），都不看这里这份
# - ``ivt``（供应商小票税额抵不抵的历史）：只定准备时要不要问「抵不抵」，答案已算进冻结的分录与税额；对方改名、换税号、换分店照旧停
# 客户在本账的现销张数（:data:`CASH_SALES`，1.12.78 起报，D-199）：只定准备时散客那一题要不要问、推荐谁，答案已写进载荷；每录一张现销都会变，
# 桌面版一更新还会多出这一栏。同下，永远不取
# 物料的单位与换算（12-23 起心跳目录也报，`cc_desktop.wire.report_rules.PRODUCT_UNIT_KEYS`）：只在准备时拿来问「按哪个单位记」，答案已写进
# 载荷，写入时电脑按当时的主档核。永远不取：取了的话，桌面版一更新、目录多出这几栏，正排着的单就全被判「推送目标已变更」
UNIT_COLUMNS = frozenset(("unit", "sale_unit", "sale_factor", "purchase_unit", "purchase_factor", "count_unit", "count_factor"))
COUNTED = {"stock_acc_groups": ("used_by",), "warehouses": ("used",), "supplier": ("srv", "ivt"), "customer": ("srv",)}
CASH_SALES = "cash"


def _text(value) -> str:
    return str(value or "").strip()


def _name(value) -> str:
    return " ".join(_text(value).casefold().split())


def _rows(masters: Mapping[str, Any], key: str) -> list:
    rows = (masters or {}).get(key)
    return [row for row in rows if isinstance(row, Mapping)] if isinstance(rows, list) else []


def _account_codes(value, found: set) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _ACCOUNT_FIELDS and isinstance(item, (str, int)) and _text(item):
                found.add(_text(item))
            else:
                _account_codes(item, found)
    elif isinstance(value, list):
        for item in value:
            _account_codes(item, found)


def _pick(rows: Iterable[Mapping], match) -> list:
    picked = [dict(row) for row in rows if match(row)]
    return sorted(picked, key=lambda row: (_text(row.get("code") or row.get("acccod")), repr(sorted(row.items()))))


def _party(block: Mapping[str, Any], rows: list, watch_new: bool = False) -> list:
    """有代码的对方档那一行；要新建的（没有代码）不取：写入端按税号 / 名字先找再建（见文件头，12-14 G）。``watch_new``：来领的
    电脑早于写入端复用的那一版（CC 桌面版 1.12.27 以前，调用方判），照旧按税号（没有按名字）盯着，后来出现同一对方就转人工，
    不让旧版再建一份重复的。"""
    code, tax, name = _text(block.get("code")), _text(block.get("tax_id")), _name(block.get("name"))
    if code:
        return _pick(rows, lambda row: _text(row.get("code")) == code)
    if watch_new and tax:
        return _pick(rows, lambda row: _text(row.get("tax_id")) == tax)
    if watch_new and name:
        return _pick(rows, lambda row: _name(row.get("name")) == name)
    return []


def used_masters(payload: Mapping[str, Any], masters: Mapping[str, Any], *, watch_new: bool = False,
                 counted: bool = False) -> dict:
    """``payload`` 用到的 ``masters``（账套资料，`connections.pool.facts`）里的行：``{类别: [行…]}``，键固定。``watch_new`` 见
    :func:`_party`（存货同样按名字盯）。准备时要新建的对方 / 存货本来就匹配不到行，两种算法给的指纹相同。``counted``：连 :data:`COUNTED` 几栏一起取，只给
    12-23 以前准备的单对旧指纹用。"""
    payload = payload if isinstance(payload, Mapping) else {}
    accounts: set = set()
    _account_codes(payload, accounts)
    result = {"accounts": _pick(_rows(masters, "reported_accounts"), lambda row: _text(row.get("code")) in accounts)}
    for side, key in (("supplier", "reported_suppliers"), ("customer", "reported_customers")):
        block = payload.get(side)
        result[side] = _party(block, _rows(masters, key), watch_new) if isinstance(block, Mapping) else []
    result["customer"] = [{key: value for key, value in row.items() if key != CASH_SALES} for row in result["customer"]]
    # 存货只按代码（没有代码的按名字找、找不到才新建，写入端挡重复，同对方档）；旧版来领（watch_new）照旧按名字盯
    codes = {_text(item.get("code")) for item in payload.get("items") or []
             if isinstance(item, Mapping) and _text(item.get("code"))}
    names = {_name(item.get("name")) for item in payload.get("items") or []
             if watch_new and isinstance(item, Mapping) and not _text(item.get("code")) and _name(item.get("name"))}
    result["products"] = _pick(_rows(masters, "reported_products"),
                               lambda row: _text(row.get("code")) in codes or _name(row.get("name")) in names)
    result["products"] = [{key: value for key, value in row.items() if key not in UNIT_COLUMNS} for row in result["products"]]
    department = _text(payload.get("depcod"))
    result["departments"] = _pick(_rows(masters, "reported_departments"),
                                  lambda row: bool(department) and _text(row.get("code")) == department)
    locations = {_text(item.get("loccod")) for item in payload.get("items") or []
                 if isinstance(item, Mapping) and _text(item.get("loccod"))}
    if locations:
        # 库存行带了仓码（多仓账套选的仓，11-08）才加这一类：不带的单键与以前相同，已准备好的单领取时的指纹不变
        result["warehouses"] = _pick(_rows(masters, "reported_warehouses"), lambda row: _text(row.get("code")) in locations)
    stock = _text(payload.get("stock_acccod"))
    result["stock_acc_groups"] = _pick(_rows(masters, "reported_stock_acc_groups"),
                                       lambda row: bool(stock) and _text(row.get("acccod")) == stock)
    if not counted:
        for category, columns in COUNTED.items():
            if category in result:
                result[category] = [{key: value for key, value in row.items() if key not in columns} for row in result[category]]
    return result


def used_mappings(payload: Mapping[str, Any], mappings: Mapping[str, Any]) -> dict:
    """``mappings``（`masters.push_inputs.mappings` 的投影）里本单用得上的：科目映射只留 ``erp_code`` 是载荷里某个科目的行
    （映射改到别的科目、删掉，或者又有一条映射到同一科目，都算变）；客户映射原样（本就只有这条连接的客户那一行）。"""
    payload = payload if isinstance(payload, Mapping) else {}
    mappings = mappings if isinstance(mappings, Mapping) else {}
    codes: set = set()
    _account_codes(payload, codes)
    accounts = [row for row in mappings.get("accounts") or [] if isinstance(row, Mapping)]
    clients = [dict(row) for row in mappings.get("clients") or [] if isinstance(row, Mapping)]
    picked = [dict(row) for row in accounts if _text(row.get("erp_code")) in codes]
    return {"accounts": sorted(picked, key=lambda row: repr(sorted(row.items()))),
            "clients": sorted(clients, key=lambda row: repr(sorted(row.items())))}


# ``used_masters`` 的每一类取自哪一张主档表
CATEGORY_LISTS = {"accounts": "reported_accounts", "supplier": "reported_suppliers", "customer": "reported_customers",
                  "products": "reported_products", "departments": "reported_departments",
                  "warehouses": "reported_warehouses", "stock_acc_groups": "reported_stock_acc_groups"}
MASTER_LISTS = tuple(CATEGORY_LISTS.values())


def unread_lists(masters: Mapping[str, Any]) -> list:
    """准备时这份账套还没读到的主档表（12-15 a）：不是表的（没报过）；科目表是空表也算没读到（Express 账套总有科目表）。"""
    masters = masters if isinstance(masters, Mapping) else {}
    found = [key for key in MASTER_LISTS if not isinstance(masters.get(key), list)]
    if "reported_accounts" not in found and not masters.get("reported_accounts"):
        found.insert(0, "reported_accounts")
    return found


def _unread(masters_unread) -> set:
    if masters_unread is True:
        return set(MASTER_LISTS)
    return {str(key) for key in masters_unread or () if str(key) in MASTER_LISTS}


def used_facts(payload: Mapping[str, Any], facts: Mapping[str, Any], *, watch_new: bool = False,
               masters_unread=(), counted: bool = False) -> dict:
    """电脑来领时要核的那一份（准备证据 v2 的 ``basis_hash`` 按它算）：本单用到的映射、本单卖方的供应商画像、本单用到的
    主档行。``facts`` 是准备时收集的服务端事实（`connections.preparation.collect`）。键固定。

    ``masters_unread``：准备时这份账套还没读到的主档表（:func:`unread_lists`，12-15 a；True = 全部）：这几类不进指纹（记 None）——
    电脑上线读回主档是系统自己造成的变化，不该让排着的单「目标已变」；读回后本单用到的码在不在由领单把关逐类核
    （:func:`unread_mismatch`，`native.service.masters_gate`）。空 = 全部照旧核。``counted`` 见 :func:`used_masters`。"""
    facts = facts if isinstance(facts, Mapping) else {}
    profiles = facts.get("supplier_profiles")
    masters = used_masters(payload, facts.get("reported_config") or {}, watch_new=watch_new, counted=counted)
    unread = _unread(masters_unread)
    for category, key in CATEGORY_LISTS.items():
        if key in unread and category in masters:
            masters[category] = None
    return {"mappings": used_mappings(payload, facts.get("mappings") or {}),
            "supplier_profiles": dict(profiles) if isinstance(profiles, Mapping) else {},
            "masters": masters}


def account_codes(payload: Mapping[str, Any]) -> set:
    """载荷里用到的全部科目码（分录 ``acc``、明细 ``items_account``、存货科目 ``stock_acccod``）。"""
    found: set = set()
    _account_codes(payload if isinstance(payload, Mapping) else {}, found)
    return found


def _required(payload: Mapping[str, Any], category: str) -> set:
    """本单在这一类里点名要用的码（没有码、要新建的不算：写入端先找再建）。"""
    items = [item for item in payload.get("items") or [] if isinstance(item, Mapping)]
    if category == "accounts":
        return account_codes(payload)
    if category in ("supplier", "customer"):
        block = payload.get(category)
        code = _text(block.get("code")) if isinstance(block, Mapping) else ""
        return {code} if code else set()
    if category == "products":
        return {_text(item.get("code")) for item in items if _text(item.get("code"))}
    if category == "departments":
        return {_text(payload.get("depcod"))} - {""}
    if category == "warehouses":
        return {_text(item.get("loccod")) for item in items if _text(item.get("loccod"))}
    if category == "stock_acc_groups":
        return {_text(payload.get("stock_acccod"))} - {""}
    return set()


def unread_mismatch(payload: Mapping[str, Any], masters: Mapping[str, Any], masters_unread, *,
                    watch_new: bool = False) -> list:
    """准备时没读到、此刻读到了的那几类主档（``masters_unread``，同 :func:`used_facts`）：本单点名要用的码都在读回的表里吗。
    回对不上的类别（空 = 都在，可以照常交）。此刻仍没读到的那一类不核（读不到就核不了，同以前两边都是空表）。

    ``watch_new``（来领的电脑早于写入端复用已建档的那一版）：要新建的对方 / 存货此刻在读回的表里已有同税号 / 同名的档，也算对不上
    （旧版会再建一份重复的，同 :func:`_party`）。"""
    payload = payload if isinstance(payload, Mapping) else {}
    masters = masters if isinstance(masters, Mapping) else {}
    unread = _unread(masters_unread)
    coded = used_masters(payload, masters)
    watched = used_masters(payload, masters, watch_new=True) if watch_new else coded
    wrong = []
    for category, key in CATEGORY_LISTS.items():
        if key not in unread or not isinstance(masters.get(key), list):
            continue
        rows = coded.get(category) or []
        have = {_text(row.get("acccod") if category == "stock_acc_groups" else row.get("code")) for row in rows}
        if not _required(payload, category) <= have or (watch_new and (watched.get(category) or []) != rows):
            wrong.append(category)
    return wrong


__all__ = ["CATEGORY_LISTS", "COUNTED", "MASTER_LISTS", "account_codes", "unread_lists", "unread_mismatch", "used_facts", "used_mappings",
           "used_masters"]
