"""销货 HS（照写全路径通用回归插件，W2）：现销给一位随单新建的客户（带分店号），一件随单新建的库存品卖两行（同单只建一次、待追加行
上改结存）+ 一行服务。账套不许负库存时（与写单同一个核法）新品卖不出去，只留服务行。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _sales():
    spec = importlib.util.spec_from_file_location("regtype_sales_base", Path(__file__).resolve().parent / "sales.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_S = _sales()
TABLES = _S.TABLES
READBACK = _S.READBACK
write = _S.write


def usable_group(acct: Path):
    """新品的存货科目组：现场由服务端问会计、选好的组随行键 ``acccod`` 下发（账套众数组的存货科目判不出是存货时 CC 按设计拒建、
    要人选，12-04 TEST 系列账套的 ST01 即如此）。回归里照这个口径替会计选：账套里第一个能过建档检查的组（同一判据
    ``stock_template.assert_usable_group``）；一个都没有回 None（跳过，不算通过）。新旧两写拿到同一个组。"""
    import dbf
    from companion import dbf_schema as S, stock_template

    t = dbf.Table(str(Path(acct) / "ISACC.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        codes = [str(r["ACCCOD"] or "").strip() for r in t if not dbf.is_deleted(r)]
    finally:
        t.close()
    for code in codes:
        if not code:
            continue
        try:
            stock_template.assert_usable_group(acct, code)
        except Exception:   # noqa: BLE001 — 不合格就看下一个组
            continue
        return code
    return None


def new_item_unit(acct: Path) -> str:
    """随单新建的库存品票面没有可用单位时，现场由人选一次（12-22 起 CC 不再猜、不选就停在 ``UNIT_CHOICE``）。回归里替人选账套单位表的
    第一个；单位表是空的回空串（那本就该停）。新旧两写拿到同一个单位。"""
    from companion import unit_code

    return next(iter(unit_code.legal_codes(acct)), "")


def plan(acct: Path):
    got, why = _S.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, _customer = got
    service = _S.line("ค่าบริการทดสอบ W2", "", 1, "50.00", "direct_account")
    group = usable_group(acct)
    if group is None:
        return None, "no stock account group passes the inventory check (the server would ask the accountant)"
    unit = new_item_unit(acct)
    items = [_S.line("น้ำแข็งทดสอบ W2 ใหม่", "", 2, "40.00", "stock_sale", acccod=group, unit=unit),
             _S.line("น้ำแข็งทดสอบ W2 ใหม่", "", 1, "20.00", "stock_sale", acccod=group, unit=unit), service]
    customer = {"code": "", "name": "ร้านทดสอบ W2 ใหม่", "tax_id": "0105599000019", "prename": "ร้าน",
                "customer_new": True, "branch": "00002"}
    out = _S.payload(acct, "HS", day, accounts, cash, customer, items, ref="REG-W2N")
    if _S.short(acct, out):   # 新品结存 0：不许负库存的账套（含要批准、按仓核）卖不出去，只留服务行
        out = _S.payload(acct, "HS", day, accounts, cash, customer, [service], ref="REG-W2N")
    return out, ""
