"""审 980cc116a（cc-b3-integ-5）。随机次序的进、出、销、作废，写完整本核：
① 总货值 = 总账存货累计；凭证借贷平、没有负数；② 数量 0 时不剩货值；③ 回执没说「没重算」时，每一行的成本 = 从头按 Express 规则重算一遍的数。"""
import datetime as dt, os, random, time
from decimal import Decimal as D
import pytest
from companion import stock_chain, stock_recost, stock_replay
from test_cost_recalc_samples import CODE, _open_book, _lot
import itertools
_N = itertools.count(1)


def _do(book, kind, day, qty, amount):
    """同 test_cost_recalc_samples._do，参考号每张不同：原来用「动作 + 日期」，同一天两张销货会撞单号。"""
    ref = f"{'P' if kind == '0' else 'S'}{next(_N):05d}"
    if kind == "0": res = _buy(book, _purchase([_item(CODE, qty, float(amount), "stock_item")], docdate=day, ref_no=ref))
    elif kind == "9": res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale")], docdate=day, ref_no=ref))
    else: res = _write(book, _entry("OU", [_line(CODE, qty)], docdate_be=day))
    assert res.ok, (kind, day, res.error)
    return res
from test_dbf_stock import book, _set_row, _write, _entry, _line  # noqa: F401
from test_stock_location import COGS_ACC, INVENTORY_ACC, _append, _buy, _item, _purchase, _rows, _sale, _sell, _stloc, acct  # noqa: F401
from test_void_rechain import _void
SEEDS = range(int(os.environ.get("SEEDS", "12")))


def _signed(r): return (1 if str(r["TRNTYP"]).strip() == "0" else -1) * D(str(r["AMOUNT"] or 0))


def _books(book, by_place, code=CODE):
    m = _rows(book, "STMAS", STKCOD=code)[0]
    gl = sum((_signed(r) for r in _rows(book, "GLJNLIT") if str(r["ACCNUM"]).strip() == INVENTORY_ACC), D(0))
    return {"结存": D(str(m["TOTBAL"])), "总货值": D(str(m["TOTVAL"])), "总账": gl, **({"仓值": D(str(_stloc(book, code, "01")["LOCVAL"]))} if by_place else {})}


def _vouchers(book):
    by = {}
    for r in _rows(book, "GLJNLIT"):
        if r["AMOUNT"] is None: continue
        assert D(str(r["AMOUNT"])) >= 0, r
        by[r["VOUCHER"]] = by.get(r["VOUCHER"], D(0)) + _signed(r)
    assert not {k: v for k, v in by.items() if v}, by


def _full(book, method):
    rows = _rows(book, "STCRD", STKCOD=CODE); moves = []
    for r in rows:
        up = str(r["POSOPR"]).strip() in ("0", "1"); q = D(str(r["XTRNQTY"])); v = D(str(r["XTRNVAL"]))
        moves.append(stock_replay.Move(_lot(r), q if up else -q, v if up else D(0), D(str(r["LUNITPR"] or 0)) if up else D(0), _lot(r)))
    seen, end, lots = stock_replay.walk(moves, stock_chain.Chain("", D(0), D(0)), method=method, digits=2)
    want = {s.move.ref: s.cost for s in seen if s.move.qty < 0}
    got = {_lot(r): D(str(r["XTRNVAL"])) for r in rows if _lot(r) in want}
    return {k: (got[k], want[k]) for k in want if abs(got[k] - want[k]) > D("0.01")}


@pytest.mark.parametrize("method", ["A", "F"])
@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
@pytest.mark.parametrize("seed", SEEDS)
def test_random_books(book, method, by_place, seed):
    rnd = random.Random(seed); _open_book(book, method, by_place); left, log, issues = [], [], []
    _do(book, "0", "691001", rnd.randint(3, 9), rnd.randint(1, 9) * 100); held = True
    for n in range(9):
        day = f"69{rnd.choice((10, 11, 12))}{rnd.randint(1, 28):02d}"; kind = rnd.choice(("0", "0", "6", "6", "9", "V"))
        if kind == "V":
            if not issues: continue
            number, qty = issues.pop(rnd.randrange(len(issues))); res = _void(book, number, "OU", [{"code": CODE, "qty": str(qty)}]); assert res.ok, res.error; step = ("作废", number)
        else:
            qty = rnd.randint(1, 8); amount = qty * rnd.choice((100, 200, 333)) + rnd.choice((0, 0, 1))
            res = _do(book, kind, day, qty, amount); step = (kind, day, qty, amount if kind == "0" else "")
            if kind == "6": issues.append((res.docnum, qty))
        why = [x["why"] for x in (res.notes or {}).get(stock_recost.NOTE_LEFT, ())]; left += why; log.append((*step, *why))
        _vouchers(book); b = _books(book, by_place)
        assert abs(b["总货值"] - b["总账"]) <= D("0.01"), (b, log)
        if by_place: assert abs(b["总货值"] - b["仓值"]) <= D("0.01"), (b, log)
        if not left: assert not _full(book, method), (_full(book, method), log)
    b = _books(book, by_place); q = int(b["结存"])
    if q > 0: _do(book, "6", "691230", q, 0)
    elif q < 0: _do(book, "0", "691230", -q, -q * 150)
    b = _books(book, by_place); print("@@", method, by_place, seed, "没重算:", ",".join(sorted(set(left))) or "-", "残值", b["总货值"])
    assert b["结存"] == 0 and abs(b["总货值"]) <= D("0.02"), (b, log)


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
@pytest.mark.parametrize("method", ["A", "F"])
def test_sold_before_the_first_receipt(book, method, by_place):
    """先卖后进（账上从没有货）：卖的那张没有成本分录。"""
    _open_book(book, method, by_place); _do(book, "9", "691205", 8, 0); r = _do(book, "0", "691210", 10, 2000); print("@@", (r.notes or {}))
    _do(book, "6", "691220", 2, 0); b = _books(book, by_place); assert (b["结存"], b["总货值"]) == (0, 0), b


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
@pytest.mark.parametrize("method", ["A", "F"])
def test_a_hand_edited_row_in_an_oversold_book(book, method, by_place):
    """卖超那张被人手改过、算不出来：退回旧写法也不能把货值永远剩在账上。"""
    _open_book(book, method, by_place); _do(book, "0", "691201", 5, 500); r = _do(book, "6", "691205", 8, 0)
    _set_row(book, "STCRD", "DOCNUM", r.docnum, MREMVAL=499.0); r = _do(book, "0", "691210", 10, 2000); print("@@", r.notes)
    _do(book, "6", "691220", 7, 0); b = _books(book, by_place); assert (b["结存"], b["总货值"]) == (0, 0), b


def test_two_items_whose_cost_accounts_changed_share_one_voucher_line(book):
    """一张销货两件货的成本合在一行；之后两件货的科目组改成不同的成本科目，再补录进货改旧单：那一行要加两份差额。"""
    _open_book(book, "A", False)
    _append(book / "ISACC.DBF", [{"ACCTYP": "S", "ACCCOD": "SY", "METHOD": "A", "ACCNUM01": INVENTORY_ACC, "ACCNUM02": COGS_ACC}])
    _append(book / "STMAS.DBF", [{"STKCOD": "ZZ9", "STKDES": "ZZ9", "STKTYP": "0", "ACCCOD": "SY", "QUCOD": "ถง", "STKCLASS": "A"}])
    two = lambda q, a, d, ref: _buy(book, _purchase([_item(CODE, q, a, "stock_item"), _item("ZZ9", q, a, "stock_item")], docdate=d, ref_no=ref))
    assert two(10, 1000.0, "691201", "A").ok
    s = _sell(book, _sale([_item(CODE, 2, 900.0, "stock_sale"), _item("ZZ9", 2, 900.0, "stock_sale")], docdate="691210", ref_no="S")); assert s.ok, s.error
    _set_row(book, "ISACC", "ACCCOD", "SY", ACCNUM02="51-09-00-00")
    r = two(10, 3000.0, "691205", "B"); assert r.ok, r.error
    print("@@", r.notes, [(x["SEQIT"], x["ACCNUM"], x["TRNTYP"], x["AMOUNT"]) for x in _rows(book, "GLJNLIT", VOUCHER=s.docnum)])
    _vouchers(book); total = sum(_books(book, False, c)["总货值"] for c in (CODE, "ZZ9")); assert total == _books(book, False)["总账"]


def test_long_chain_time(book):
    _open_book(book, "A", False); _do(book, "0", "691001", 9999, 999900)
    for n in range(60): _do(book, "6", f"69{11 + n // 28 % 2}{n % 28 + 1:02d}", 1, 0)
    t = time.time(); r = _do(book, "0", "691005", 10, 5000); print("@@ 改旧单", r.notes[stock_recost.NOTE_DONE]["count"], "张", round(time.time() - t, 2), "秒"); _vouchers(book); assert not _full(book, "A")


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
def test_a_late_issue_after_a_receipt_that_filled_an_oversell(book, by_place):
    """先进先出：12-10 那批 10 个先补了卖超的 3 个，只剩 7 个；再补录 12-15 出 8 个，只该有 7 个的成本（1,400）。"""
    _open_book(book, "F", by_place)
    for step in (("0", "691201", 5, 500), ("6", "691205", 8, 0), ("0", "691210", 10, 2000), ("6", "691220", 2, 0)): _do(book, *step)
    r = _do(book, "6", "691215", 8, 0); print("@@ 回执", r.notes, "成本", _rows(book, "STCRD", DOCNUM=r.docnum)[0]["XTRNVAL"], "账", _books(book, by_place)); assert not _full(book, "F"), _full(book, "F")
