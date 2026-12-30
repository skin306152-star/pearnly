"""每家公司每一本账套上次落库时，每个编码用的是 ERP 哪一条档（12-29 D-260）。

档上只有一栏记号（``express_claimed_from``），只记得住最近让出编码的那一本：几本账套轮着当现用的、一本里又有同名几件时，后一本的记号盖掉前一本的，
换回来认不出，每轮多建几条。这里按「公司 × 账套」各存一份对照，换回来先照它认（:meth:`express.book_switch.Landing.recorded`）：同一本的同一个编码
永远回到同一条，新建的档不会多过各本的编码数。

存在站点私有目录 ``private/erp_express_records/``，挨着账套资料（`facts`）。每次落库整份覆盖，一家公司最多留 :data:`BOOKS` 本；只有一本账套、没换过的公司
不存。丢了、和库对不上（档已不在、同名的编号给了另一条）都不要紧：那几条照记号与名称认，同没有这份时。
"""
import gzip
import hashlib
import json
import os

import frappe

from pearnly_erp_portal.express import facts
from pearnly_erp_portal.masters import access as master_access

FOLDER = "erp_express_records"
BOOKS = 12
COLUMNS = 5   # 每个编码记几栏（:func:`load`）
# 表 → (档, 名称那一栏, 归属公司那一栏, 另取的几栏)
TABLES = {"products": ("ERP Product", "product_name", master_access.OWNER, ("base_unit", "express_claimed_from")),
          "customers": ("ERP Customer", "customer_name", master_access.OWNER, ("tax_id", "express_claimed_from")),
          "suppliers": ("ERP Supplier", "supplier_name", master_access.OWNER, ("tax_id", "express_claimed_from")),
          "warehouses": ("ERP Warehouse", "warehouse_name", "company", ()),
          "departments": ("ERP Department", "department_name", "company", ())}


def _prefix(company) -> str:
    return hashlib.sha1(str(company).encode("utf-8")).hexdigest()[:16] + "-"


def _path(company, book_key):
    if not facts.valid_key(book_key):
        return None
    return frappe.get_site_path("private", FOLDER, _prefix(company) + book_key + ".json.gz")


def exists(company, book_key) -> bool:
    path = _path(company, book_key)
    return bool(path) and os.path.exists(path)


def load(company, book_key) -> dict:
    """``{表: {编码: [档名, 建档时刻, 名称, 库存单位, 税号]}}``；没有、读不出回空。"""
    path = _path(company, book_key)
    try:
        with open(path or "", "rb") as handle:
            found = json.loads(gzip.decompress(handle.read()))
    except (OSError, ValueError, EOFError):
        return {}
    # 栏数不对的（开发中的旧格式、写坏的）当没有：照记号认，不让落库因它失败，落完就换成现在的格式
    return {table: {code: row for code, row in codes.items() if isinstance(row, list) and len(row) == COLUMNS}
            for table, codes in (found if isinstance(found, dict) else {}).items() if isinstance(codes, dict)}


def note(company, book_key) -> None:
    """:func:`_note`；存不下（磁盘满、没权限）只记日志：主档已经落好，不因它算同步失败，少了这份照记号认。"""
    try:
        _note(company, book_key)
    except OSError:
        frappe.log_error(title="ERP Express records not kept", message=frappe.get_traceback()[-1500:])


def _note(company, book_key) -> None:
    """照现在的档存下这一本的对照：在用的、编码是这一本的。写入前从别的那本认领来的不算。"""
    path = _path(company, book_key)
    if not path:
        return
    found = {}
    for table, (doctype, title, owner, more) in TABLES.items():
        codes = found.setdefault(table, {})
        rows = frappe.get_all(doctype, filters={owner: company, "express_code": ["is", "set"], "is_active": 1},  # bounded: 一家公司的主档，后台落库要整份比对；loop-query: 五类档各取一次
                              fields=["name", "creation", "express_code", title, *more], order_by="creation asc, name asc", limit_page_length=0)
        for row in rows:
            if str(row.get("express_claimed_from") or "") in ("", book_key):
                codes.setdefault(str(row.express_code), [row.name, str(row.creation), row.get(title) or "", row.get("base_unit") or "", row.get("tax_id") or ""])
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    temporary = f"{path}.{os.getpid()}.part"
    with open(temporary, "wb") as handle:
        handle.write(gzip.compress(json.dumps(found, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    os.replace(temporary, path)
    mine = [os.path.join(folder, name) for name in os.listdir(folder) if name.startswith(_prefix(company)) and name.endswith(".json.gz")]
    for old in sorted(mine, key=os.path.getmtime)[:-BOOKS]:
        os.remove(old)


def _other(company) -> str:
    return frappe.get_site_path("private", FOLDER, _prefix(company) + "other-ledger")


def other_ledger_landed(company) -> None:
    """落了别种账本（MR.ERP）的主档：那边按编码认，可能把同一条档写成了另一件。这之前存的几份对照都不能只凭编码信，要再核名称（:func:`doubted`）。"""
    try:
        if any(name.startswith(_prefix(company)) for name in os.listdir(os.path.dirname(_other(company)))):
            with open(_other(company), "w", encoding="utf-8"):
                pass
            os.utime(_other(company))
    except OSError:   # 没存过对照的不用记
        pass


def doubted(company, book_key) -> bool:
    """这一本的对照存下以后，落过别种账本。"""
    try:
        return os.path.getmtime(_path(company, book_key) or "") <= os.path.getmtime(_other(company))
    except OSError:
        return False


def before_leaving(company, last_key) -> None:
    """要离开 ``last_key`` 那本、它还没有对照（之前一直只有这一本）：动手之前先存下。已经有的不重存——换到一半断了重来时，档已经动过了。"""
    if last_key and not exists(company, last_key):
        note(company, last_key)


__all__ = ["BOOKS", "TABLES", "before_leaving", "doubted", "exists", "load", "note", "other_ledger_landed"]
