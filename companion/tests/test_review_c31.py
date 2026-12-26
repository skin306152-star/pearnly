import pytest
from test_cost_recalc_samples import *   # noqa
from test_cost_recalc_samples import _open_book, _do, _rows, _write, _entry, _line, _oversold, _cost_lines
from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP
def gl(book, doc):
    r = _cost_lines(book, doc); return r, round(sum(a if s == "0" else -a for _c, s, a, _t in r), 2)
def inv(book):
    t = 0
    for r in _rows(book, "GLJNLIT"):
        if str(r["ACCNUM"]).strip() == INVENTORY_ACC: t += float(r["AMOUNT"] or 0) * (1 if str(r["TRNTYP"]).strip() == "0" else -1)
    m = _rows(book, "STMAS", STKCOD=CODE)[0]; return round(t, 2), round(m["TOTVAL"], 2), m["TOTBAL"]
CASES = {
 "平-调增-成本科目": [("JU", 3, "200", COGS_ACC)], "平-调增-别的科目": [("JU", 3, "200", AP)], "平-盘盈-不给科目": [("TK", 3, "200", "")],
 "盘盈-不给科目": [("TK", 10, "200", "")], "分两次-第二次没价": [("JU", 1, "200", COGS_ACC), ("TK", 10, None, "")],
 "分两次-第二次没价-给别的科目": [("JU", 1, "200", AP), ("TK", 10, None, AP)],
 "分两次": [("JU", 1, "200", COGS_ACC), ("JU", 10, "300", AP)], "不够补": [("JU", 2, "200", COGS_ACC)],
}
@pytest.mark.parametrize("name", CASES)
def test_edges(book, name):
    _oversold(book); a0 = inv(book); out = []
    for i, (dt, q, cost, acc) in enumerate(CASES[name]):
        r = _write(book, _entry(dt, [_line(CODE, q, **({"unit_cost": cost} if cost else {}))], docdate_be=f"69121{i}", **({"account": acc} if acc else {})))
        if not r.ok: out.append(("没写成", r.error)); continue
        c = _rows(book, "STCRD", DOCNUM=r.docnum)[0]; out.append((dt, c["XTRNVAL"], c["VALCHG"], gl(book, r.docnum)))
    a1 = inv(book); print("\n", name, a0, a1, *out, sep="\n   ")
    assert round(a1[0]-a0[0], 2) == round(a1[1]-a0[1], 2), "凭证存货变动 ≠ 总货值变动"
    if name == "平-调增-别的科目": assert out[0][3][0], "对方是别的科目、恰好补平：缺凭证（对方贷 600、销货成本借 600）"
    assert all(o[0] == "没写成" or (o[3][1] == 0 and all(x[2] for x in o[3][0])) for o in out), "凭证不平或有 0.00 行"

@pytest.mark.parametrize("dt,acc", [("JU", COGS_ACC), ("JU", AP), ("TK", "")])
def test_void(book, dt, acc):
    from test_dbf_void import _void
    _oversold(book); a0 = inv(book); extra = {"account": acc} if acc else {}
    r = _write(book, _entry(dt, [_line(CODE, 10, unit_cost="200")], docdate_be="691210", **extra)); assert r.ok, r.error
    a1 = inv(book)
    v = _void(book, r.docnum, dt, [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    a2 = inv(book); print("\n", dt, acc, a0, a1, a2, v.ok, v.error, v.notes, _rows(book, "STMAS", STKCOD=CODE)[0]["MREMBAL"], _rows(book, "STMAS", STKCOD=CODE)[0]["MREMVAL"], sep="\n   ")
    assert not v.ok or a2 == a0
