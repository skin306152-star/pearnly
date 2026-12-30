"""这一件写账新建的主档行（供应商 / 客户 / 物料），随写成回执报回服务端（``meta.new_masters``，12-05）。

服务端的对方档 / 物料目录（``reported_suppliers / reported_customers / reported_products``）原来只靠定时读回刷新：刚写进去
新建的档要等下一次读回才看得到，这段窗口里同名 / 相似判定（``express_rules.push.choices``）看不到它，出卡前判不出「相似」，
到电脑写时才按 *_DUP_SUSPECTED 拒写（真机 12-04：网页刚推两家相近的新供应商，几秒后 LINE 再推一家被拦）。

做法（照写之后，12-05 变基到 main）：主档行都经记录式写入（``shared_write``）追加——建档函数（``master_create.ensure_supplier /
ensure_customer``、``product_master.ensure_item / ensure_account_item / ensure_stock_item``）与退货从原年度复制客户档（``dbf_refund``）
只把行记进记录器，一次交 runner。所以在**交成之后**（``shared_write.commit`` 读回通过、丢掉撤销日志之后）按这次真正追加进
``APMAS / ARMAS / STMAS``（和新建单位的 ``ISTAB``）的行记下（:func:`note_appended`），没交成（撞上、读回不符撤回、快速重试的前几轮）一行都不记。写账线在一件
写账外面套 :func:`recording`，写成后把记下的行放进回执。行的形状与定时读回上报的目录同一种（``catalog_probe.probe_suppliers /
probe_customers / probe_products``：供应商、客户 ``{code, name, tax_id, branch}``，物料 ``{code, name, kind}``，库存品另带单位），服务端用同一套净化、
按编码并进已上报的目录。

只在套着 :func:`recording` 时记（别处交记录器什么都不记）；写账线一件一件写，单线程。直写只在写成时报；代录开工前建的档单独提交、
不随单回滚，成败都报。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

from . import dbf_schema as S

META_KEY = "new_masters"
# 回执里的三张表（与心跳目录 catalog 的键同名）
SUPPLIERS = "suppliers"
CUSTOMERS = "customers"
PRODUCTS = "products"
UNITS = "units"   # 随新物料一起建的单位（``unit_code.create_missing``，12-30）
SIDES = (SUPPLIERS, CUSTOMERS, PRODUCTS, UNITS)
# 每张表最多报几行（同服务端 ``report_rules.MAX_NEW_MASTERS``，服务端也只收这么多）：一件写账建得再多，回执 meta 也不被撑大到
# 存不下（ERP 回执 meta 超长截断会丢掉整份 meta）；多出的等定时读回
MAX_ROWS = 500

_local = threading.local()


class Recorder:
    """一件写账里新建的主档行，按种类、编码去重（同一张单两行同一件新物料只记一次）。"""

    def __init__(self) -> None:
        self._rows: Dict[str, Dict[str, dict]] = {side: {} for side in SIDES}

    def add(self, side: str, row: dict) -> None:
        code = str(row.get("code") or "").strip()
        rows = self._rows.get(side)
        if rows is not None and code and (code in rows or len(rows) < MAX_ROWS):
            rows.setdefault(code, row)

    def payload(self) -> dict:
        """回执里的 ``new_masters``：只带有行的种类；什么都没建是空字典（调用方不放这个键）。"""
        return {side: list(rows.values()) for side, rows in self._rows.items() if rows}


@contextmanager
def recording() -> Iterator[Recorder]:
    """在这一段里新建的主档行记进返回的记录器。已在记（外层套过）就沿用外层那一个。"""
    current: Optional[Recorder] = getattr(_local, "recorder", None)
    if current is not None:
        yield current
        return
    current = _local.recorder = Recorder()
    try:
        yield current
    finally:
        _local.recorder = None


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def party_row(code, name, tax_id, orgnum) -> dict:
    """供应商 / 客户一行（同 ``catalog_probe.probe_suppliers``：分店按 ORGNUM 归一 5 位，总店 ``00000``）。"""
    return {"code": _text(code), "name": _text(name), "tax_id": _text(tax_id), "branch": S.orgnum_to_branch5(orgnum)}


def product_row(row: dict) -> dict:
    """物料一行（同 ``catalog_probe.probe_products``：STKTYP 是 ``0`` 为库存品）。``row`` 是刚追加进 STMAS 的那一行。
    库存品另带建出的「允许负库存」``negallow``（STMAS.NEGALLOW，12-17）：服务端拿它比载荷要的值（写后读回核对）；也带自己的单位（同目录，
    12-23）：下一次读回之前再来这件物料的票，票面单位对不上照样会问。"""
    from .catalog_probe import item_units

    out = {"code": _text(row.get("STKCOD")), "name": _text(row.get("STKDES")),
           "kind": "stock" if _text(row.get("STKTYP")) == "0" else "non_stock"}
    if out["kind"] == "stock":
        out["negallow"] = _text(row.get("NEGALLOW")).upper()
        out.update(item_units(lambda field: _text(row.get(field))))
    return out


def _note(side: str, row: dict) -> None:
    current: Optional[Recorder] = getattr(_local, "recorder", None)
    if current is not None:
        current.add(side, row)


def note_party(table: str, code, name, tax_id, orgnum) -> None:
    """记一条供应商（``APMAS``）/ 客户（``ARMAS``）档：正在记就记下，没在记什么都不做。"""
    _note(SUPPLIERS if table == "APMAS" else CUSTOMERS, party_row(code, name, tax_id, orgnum))


def note_product(row: dict) -> None:
    """记一件物料（追加进 STMAS 的那一行）：正在记就记下，没在记什么都不做。"""
    _note(PRODUCTS, product_row(row))


# 主档表 → 编码栏、名称栏（物料另走 :func:`product_row`）
_PARTY_FIELDS = {"APMAS": ("SUPCOD", "SUPNAM"), "ARMAS": ("CUSCOD", "CUSNAM")}


def note_appended(appends: Iterable[Tuple[str, dict]]) -> None:
    """``shared_write.commit`` 交成之后叫：这次真正追加的行 ``[(表, 值)]`` 里主档表（``APMAS / ARMAS / STMAS``）的那几行记下；
    别的表不管。没在记什么都不做。"""
    if getattr(_local, "recorder", None) is None:
        return
    for table, values in appends:
        table = str(table or "").upper()
        row = {str(k).upper(): v for k, v in (values or {}).items()}
        if table in _PARTY_FIELDS:
            code, name = _PARTY_FIELDS[table]
            note_party(table, row.get(code), row.get(name), row.get("TAXID"), row.get("ORGNUM"))
        elif table == "STMAS":
            note_product(row)
        elif table == "ISTAB" and str(row.get("TABTYP")) == "20":
            _note(UNITS, {"code": _text(row.get("TYPCOD")), "name": _text(row.get("TYPDES")), "short": _text(row.get("SHORTNAM"))})


def rows_of(payload: dict) -> List[dict]:
    """回执里的全部行（测试与日志用）。"""
    return [row for side in SIDES for row in (payload or {}).get(side) or []]
