"""收银跨年退货 SR（照写全路径通用回归插件，W3；已知问题 #1）：原单在上一年度的账套、这本没有那个客户档 → CC 桌面版从原年度账套
复制客户档（余额从 0 起，退货再冲减）、明细挂「AVGPR」按平均成本回冲、货回仓。

做法：在工作副本旁边建一份「原年度账套」——只抄这本的 ISINFO（同一家公司）、ISPRD（各期起止日前移一年）、ARMAS（另加一个这本没有的
客户档，带分店号，核复制时分店号照样写进单头与销项税）；载荷 ``refund.cross_year`` + ``against_book`` 指向它。原年度账套只读，
新旧两写都从同一份副本开始，结果逐字节比（见 ``express-shared-write-regression.py``）。没有库存品 / 现金科目 / 4 字头科目 / SR 单别
/ 会计期间的账套跳过并记原因。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("regtype_refund_base", Path(__file__).resolve().parent / "refund.py")
_BASE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_BASE)

TABLES = _BASE.TABLES
READBACK = _BASE.READBACK
write = _BASE.write
CUSTOMER = "REGXY001"
BRANCH = 3
_CENT = Decimal("0.01")


def _year_back(value):
    try:
        return value.replace(year=value.year - 1)
    except ValueError:   # 2 月 29 日
        return value.replace(year=value.year - 1, day=28)


def _last_year(acct: Path, sample: dict, customer: str = CUSTOMER) -> Path:
    import dbf
    from companion import dbf_schema as S

    folder = acct.parent / f"{acct.name}__LASTYEAR"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for path in acct.iterdir():
        if path.is_file() and path.stem.upper() in ("ISINFO", "ISPRD", "ARMAS"):
            shutil.copy2(path, folder / path.name)
    table = dbf.Table(str(folder / "ISPRD.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_WRITE)
    try:
        dates = [name for name in table.field_names if chr(table.field_info(name)[0]) == "D"]
        for row in table:
            with row as fields:
                for name in dates:
                    if fields[name]:
                        fields[name] = _year_back(fields[name])
    finally:
        table.close()
    values = {"CUSCOD": customer, "CUSNAM": "REG CROSS YEAR", "ORGNUM": BRANCH, "BALANCE": 160.5}
    runner = os.environ.get("PEARNLY_REGRESSION_RUNNER") or _BASE._argv("--runner")
    companion = _BASE._argv("--new")
    if runner and companion:
        # 真 runner：用记录器写进原年度 ARMAS，索引随写随更（产品代码按 CUSCOD 索引找客户；dbf 库直接追加不更新 CDX 会找不到）
        payload_file = folder.parent / f"{folder.name}.party.json"
        payload_file.write_text(json.dumps({"from": str(acct), "values": values}, ensure_ascii=False), encoding="utf-8")
        harness = Path(__file__).resolve().parent.parent / "express-shared-write-regression.py"
        done = subprocess.run([sys.executable, "-I", str(harness), "--one", "--type", "refund_seed_party", "--companion", companion,
                               "--book", str(folder), "--payload", str(payload_file), "--runner", runner],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        last = (done.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            got = json.loads(last)
        except ValueError:
            got = {}
        if got.get("code") != "SEEDED":
            raise RuntimeError(f"writing the original-year customer failed: {got or (done.stderr or done.stdout)[-300:]}")
        return folder
    # 没有 runner（开发 / 合成表，没有 CDX）：dbf 库直接追加
    table = dbf.Table(str(folder / "ARMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_WRITE)
    try:
        names = {name.upper(): name for name in table.field_names}
        kinds = {name.upper(): chr(table.field_info(name)[0]) for name in table.field_names}
        row = {names[key]: value for key, value in sample.items() if key in names and kinds[key] in "CNFBYIDL"}
        row.update({names[key]: value for key, value in values.items() if key in names})
        table.append(row)
    finally:
        table.close()
    return folder


def plan(acct: Path):
    from companion import account_rules, fiscal_period

    for prefix in ("SR",):
        if not account_rules.book(acct, prefix):
            return None, f"no ISRUN book {prefix}"
    calendar = fiscal_period.load(acct)
    if not calendar:
        return None, "no ISPRD"
    cash, refund_acc, vat_acc = _BASE._accounts(acct)
    if not cash or not refund_acc:
        return None, f"no postable cash ({cash or '-'}) or 4xxx account"
    customers = [r for r in _BASE._rows(acct, "ARMAS", ("CUSCOD", "CUSNAM", "ORGNUM", "BALANCE", "TAXID", "PRENAM", "STATUS"))]
    # 这本里还没有的客户码（同一本上连写几张时上一张已把 REGXY001 复制进来：每张换下一个号，每张都走「从原年度复制客户档」）
    taken = {_BASE._text(r["CUSCOD"]) for r in customers}
    customer = next((f"REGXY{n:03d}" for n in range(1, 1000) if f"REGXY{n:03d}" not in taken), "")
    if not customer:
        return None, "REGXY001-999 all in ARMAS"
    sample = _full_row(acct) if customers else {}
    stock = [r for r in _BASE._rows(acct, "STMAS", ("STKCOD", "STKDES", "STKTYP", "TOTBAL", "TOTVAL"))
             if _BASE._text(r["STKTYP"]) == "0" and _BASE._text(r["STKCOD"])]
    if not stock:
        return None, "no stock item"
    master = stock[0]
    code = _BASE._text(master["STKCOD"])
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days - 1))
    folder = _last_year(acct, sample, customer)
    rate = Decimal(7) if vat_acc else Decimal(0)
    base = Decimal("100.00")
    vat = (base * rate / 100).quantize(_CENT, ROUND_HALF_UP)
    total = base + vat
    be = _BASE._be(day)
    lines = [{"acc": refund_acc, "side": "D", "amount": format(base, "f"), "desc": "ลดหนี้/รับคืน", "role": "refund"}]
    if vat:
        lines.append({"acc": vat_acc, "side": "D", "amount": format(vat, "f"), "desc": "ภาษีขาย", "role": "output_vat"})
    lines.append({"acc": cash, "side": "C", "amount": format(total, "f"), "desc": customer, "role": "cash"})
    loccod = account_rules.main_location(acct)
    ref = "REG-SRX-000001"
    return {"payload_version": 11, "direction": "sales", "doctype": "SR", "account_set": acct.name, "docdate_be": be,
            "vat_period_be": be[:4] + "01", "ref_no": ref,
            "customer": {"code": customer, "name": "REG CROSS YEAR", "tax_id": "", "prename": "", "customer_new": False},
            "vat_rate": float(rate), "base_amount": format(base, "f"), "vat_amount": format(vat, "f"),
            "total_amount": format(total, "f"), "lines": lines,
            "items": [{"name": _BASE._text(master["STKDES"]) or code, "code": code, "unit": _BASE._unit_name(acct, code), "qty": "1",
                       "unit_price": format(base, "f"), "amount": format(base, "f"), "item_mode": "stock_sale", "loccod": loccod}],
            "items_status": "ok", "items_account": refund_acc,
            "pos": {"first": ref, "last": ref, "count": 1, "docnum": "auto", "cash": format(total, "f"), "transfers": []},
            "refund": {"against": "HS9912-0001", "against_total": format(total, "f"), "cntyp": 3, "retstk": "Y",
                       "cross_year": True, "against_book": str(folder)}}, ""


def _full_row(acct: Path) -> dict:
    """这本第一条客户档的整行（栏位齐全、值合法），给原年度那条新客户档当底子。"""
    import dbf
    from companion import dbf_schema as S

    table = dbf.Table(str(Path(acct) / "ARMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        for row in S.live_rows(table):
            return {name.upper(): row[name] for name in table.field_names}
        return {}
    finally:
        table.close()
