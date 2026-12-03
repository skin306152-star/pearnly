"""跨年退货回归的垫数（不是单独的回归类型）：``refund_cross_year`` 造的「原年度账套」里那条新客户档，用记录器 + 真 runner 写进去
（索引随写随更）。dbf 库直接追加不更新 CDX，产品代码按 ARMAS 的 CUSCOD 索引找客户会找不到（真账套的客户档是 Express 建的，本来就在
索引里）。写成回 ``ok=False, code="SEEDED"``（回归主进程据此认成功，免得 ``--one`` 对它做 CALSTA 读回）。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

TABLES = ()
READBACK = ("dbf_refund", "_verify")
SEEDED = "SEEDED"


def plan(acct: Path):
    return None, "seed only"


def write(payload: dict, book: Path):
    import dbf
    from companion import dbf_schema as S
    from companion import shared_write as W

    source = dbf.Table(str(Path(payload["from"]) / "ARMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    source.open(dbf.READ_ONLY)
    try:
        kinds = {name.upper(): chr(source.field_info(name)[0]) for name in source.field_names}
        sample = next((
            {name.upper(): row[name] for name in source.field_names} for row in S.live_rows(source)), {})
    finally:
        source.close()
    row = {key: value for key, value in sample.items() if kinds.get(key) in "CNFBYIDL" and value is not None}
    row.update(payload["values"])
    rec = W.Recorder(book)
    rec.append("ARMAS", row, native=False)
    W.commit(rec)
    return SimpleNamespace(ok=False, docnum=payload["values"]["CUSCOD"], error_code=SEEDED, error="")
