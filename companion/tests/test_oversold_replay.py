"""卖超后再进货：四种账套（平均 / 先进先出 × 不分仓 / 分仓）的回放。期望值 = 真机第 3 组 n0（Express 1.0.1.94，12-26，平均 A2EN1、先进先出 A2FF1，
``~/pearnly-devtools/1226/device-line-2c/a1/3``）：12-01 进 5×100 → 12-05 出库 8 → 12-10 进 10×200 → 12-12 出库 2。

- 放进 ``companion/tests/`` 跑。计价方法先核真的设上了（``stock_chain.methods`` 与仓链在用），没设上直接红，不会拿平均成本冒充先进先出。
- 「卖光」那条真机没录，是按「数量 0 就不该剩货值」推的。真机那本账是不分仓（ISINFO.LOC_COST = N，已核），**分仓两种的期望是照同一组数推的**，没有真机样本。
- VALCHG：合成账套的 STCRD 没有这一栏，有了才核。
"""
import pytest
from account_rules_fixture import cost_method, isinfo
from companion import stock_chain
from test_dbf_stock import COGS_ACC, _chain, _entry, _hold, _line, _write, book  # noqa: F401
from test_stock_location import INVENTORY_ACC, _buy, _item, _purchase, _rows, _stloc, acct  # noqa: F401


@pytest.fixture(params=[("A", False), ("A", True), ("F", False), ("F", True)], ids=["平均-不分仓", "平均-分仓", "先进先出-不分仓", "先进先出-分仓"])
def oversold(request, book):
    method, by_place = request.param
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y" if by_place else "N")
    cost_method(book, method)
    _hold(book, "ICE01", 0.0, 0.0)
    _chain(book, "ICE01", "01", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    want = stock_chain.FIFO if method == "F" else stock_chain.AVERAGE
    assert stock_chain.methods(book, {"ICE01"}) == {"ICE01": want}, "计价方法没设上"
    assert bool(stock_chain.applies(book)) == by_place, "分仓计价没设上"
    docs = {}
    for key, day, qty, price in (("进5", "691201", 5, 100.0), ("出8", "691205", 8, None), ("进10", "691210", 10, 200.0), ("出2", "691212", 2, None)):
        docs[key] = _move(book, key, day, qty, price)
    return book, method, by_place, docs


def _move(book, key, day, qty, price):
    res = _buy(book, _purchase([_item("ICE01", qty, qty * price, "stock_item")], docdate=day, ref_no=key)) if price else \
        _write(book, _entry("OU", [_line("ICE01", qty)], docdate_be=day))
    assert res.ok, (key, res.error)
    return res.docnum


def _gl(book, account, **match):
    return round(sum((1 if str(r["TRNTYP"]).strip() == "0" else -1) * float(r["AMOUNT"] or 0)
                     for r in _rows(book, "GLJNLIT", **match) if str(r["ACCNUM"]).strip() == account), 2)


def _state(book, by_place):
    master = _rows(book, "STMAS", STKCOD="ICE01")[0]
    return {"结存": master["TOTBAL"], "总货值": master["TOTVAL"], "链": (master["MREMBAL"], master["MREMVAL"]),
            **({"仓值": _stloc(book, "ICE01", "01")["LOCVAL"]} if by_place else {})}


def test_the_card_the_master_and_the_vouchers_are_what_express_recorded(oversold):
    book, method, by_place, docs = oversold
    card = {key: _rows(book, "STCRD", DOCNUM=number)[0] for key, number in docs.items()}
    seen = {"出8 货值": card["出8"]["XTRNVAL"], "出2 货值": card["出2"]["XTRNVAL"], "出8 凭证存货": _gl(book, INVENTORY_ACC, VOUCHER=docs["出8"]),
            "进10 凭证存货": _gl(book, INVENTORY_ACC, VOUCHER=docs["进10"]), "进10 凭证销货成本": _gl(book, COGS_ACC, VOUCHER=docs["进10"]),
            "出2 写前链": (card["出2"]["MREMBAL"], card["出2"]["MREMVAL"]), **_state(book, by_place)}
    average = method == "A"
    want = {"出8 货值": 500.0 if average else 1100.0, "出2 货值": 400.0, "出8 凭证存货": -500.0 if average else -1100.0,
            "进10 凭证存货": 1400.0 if average else 2000.0, "进10 凭证销货成本": 600.0 if average else 0,
            "出2 写前链": (7.0, 1400.0), "结存": 5.0, "总货值": 1000.0, "链": (5.0, 1000.0), **({"仓值": 1000.0} if by_place else {})}
    if "VALCHG" in card["进10"]:
        seen["进10 VALCHG"], want["进10 VALCHG"] = card["进10"]["VALCHG"], -600.0 if average else 0.0
    assert seen == want


def test_nothing_is_left_when_the_last_piece_goes_out(oversold):
    """推的（真机没录这一步）：数量 0 时货值 0。"""
    book, _method, by_place, _docs = oversold
    _move(book, "出5", "691220", 5, None)
    assert _state(book, by_place) == {"结存": 0.0, "总货值": 0.0, "链": (0.0, 0.0), **({"仓值": 0.0} if by_place else {})}


def test_the_stock_account_and_the_stock_value_agree(oversold):
    book, _method, by_place, docs = oversold
    assert sum(_gl(book, INVENTORY_ACC, VOUCHER=number) for number in docs.values()) == pytest.approx(_state(book, by_place)["总货值"])
