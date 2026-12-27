# -*- coding: utf-8 -*-
"""Express 丢行自动补齐（express_repair，12-04）：三类确定缺失判出并按 Express 规则补上；正常单（服务税未到期、作废、不过账、
CC 自己写的）不动；存到一半不补；同一张只补一次；分录前缀没自证不补。写入走 shared_write 开发回落（同一套语义）。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import dbf
import pytest

from companion import account_lock, dbf_schema as S, express_repair as R

DAY = dt.date(2026, 12, 4)
SCHEDULE = R.schedule   # conftest 默认把它换成空的（别的用例不排补齐）；测时机的用例换回真的

SPECS = {
    "GLJNL": "JNLTYP C(2); VOUDAT D; VOUCHER C(12); DESCRP C(50); TRNSTAT C(1); DOCSTAT C(1); CREBY C(8); CREDAT D; USERID C(8); "
             "CHGDAT D; PRNCNT N(2,0)",
    "GLJNLIT": "VOUCHER C(12); SEQIT C(2); VOUDAT D; ACCNUM C(15); DEPCOD C(4); JOBCOD C(6); PHASE C(4); COSCOD C(4); DESCRP C(50); "
               "TRNTYP C(1); AMOUNT N(13,2); CHGDAT D; CHGTIM C(4)",
    "ISVAT": "VATREC C(1); RECTYP C(1); VATPRD D; VATDAT D; DOCDAT D; DOCNUM C(12); REFNUM C(15); DEPCOD C(4); DESCRP C(60); "
             "AMT01 N(14,2); VAT01 N(14,2); AMT02 N(14,2); VAT02 N(14,2); AMTRAT0 N(14,2); SELF_ADDED C(1); HAD_MODIFY C(1); "
             "DOCSTAT C(1); TAXID C(15); ORGNUM N(5,0); PRENAM C(15)",
    "ARTRN": "RECTYP C(1); DOCNUM C(12); DOCDAT D; CUSCOD C(10); DEPCOD C(4); NETAMT N(14,2); NETVAL N(14,2); VATAMT N(14,2); "
             "AMTRAT0 N(14,2); DOCSTAT C(1); VATDAT D; SRV_VATTYP C(1); USERID C(8); CHGDAT D; ORGNUM N(5,0)",
    "APTRN": "RECTYP C(1); DOCNUM C(12); DOCDAT D; SUPCOD C(10); REFNUM C(15); DEPCOD C(4); NETAMT N(14,2); NETVAL N(14,2); "
             "VATAMT N(14,2); AMTRAT0 N(14,2); DOCSTAT C(1); VATDAT D; VATPRD D; SRV_VATTYP C(1); USERID C(8); CHGDAT D; ORGNUM N(5,0)",
    "ISINFO": "ACCNUM06 C(15); ACCNUM09 C(15); ACCNUM10 C(15); ACCNUM27 C(15); ACCNUM28 C(15); CSHSALJNL C(2); CRESALJNL C(2); "
              "CSHPURJNL C(2); CREPURJNL C(2)",
    "ISRUN": "PREFIX C(2); JNLTYP C(2)",
    "ARMAS": "CUSCOD C(10); PRENAM C(15); CUSNAM C(60); TAXID C(15); ORGNUM N(5,0)",
    "APMAS": "SUPCOD C(10); PRENAM C(15); SUPNAM C(60); TAXID C(15); ORGNUM N(5,0)",
    "STCRD": "DOCNUM C(12); STKCOD C(20); XTRNVAL N(14,2)",
}


@pytest.fixture(autouse=True)
def no_exclusive(monkeypatch):
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: [])


def _add(folder, name, row, deleted=False):
    t = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append(row)
    if deleted:
        dbf.delete(t[-1])
    t.close()


def _all(folder, name):
    t = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [(dbf.is_deleted(r), {n.upper(): r[n] for n in t.field_names}) for r in t]
    finally:
        t.close()


@pytest.fixture
def book(tmp_path):
    folder = tmp_path / "BOOK"
    folder.mkdir()
    for name, spec in SPECS.items():
        t = dbf.Table(str(folder / f"{name}.DBF"), spec, dbf_type="vfp", codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.close()
    _add(folder, "ISINFO", {"ACCNUM06": "11-05-04-01", "ACCNUM09": "21-03-03-00", "ACCNUM10": "11-05-04-02",
                            "ACCNUM27": "11-05-04-03", "ACCNUM28": "11-05-04-04",
                            "CSHSALJNL": "03", "CRESALJNL": "03", "CSHPURJNL": "04", "CREPURJNL": "04"})
    _add(folder, "ISRUN", {"PREFIX": "HS", "JNLTYP": "03"})
    _add(folder, "ISRUN", {"PREFIX": "RR", "JNLTYP": "04"})
    _add(folder, "ARMAS", {"CUSCOD": "C01", "PRENAM": "บริษัท", "CUSNAM": "ลูกค้า จำกัด", "TAXID": "0105500000001", "ORGNUM": 0})
    _add(folder, "APMAS", {"SUPCOD": "S01", "PRENAM": "บริษัท", "SUPNAM": "ผู้ขาย จำกัด", "TAXID": "0105500000002", "ORGNUM": 1})
    return folder


def _sale(folder, number, *, head=True, lines=True, vat=True, user="BIT9", srv="1", status="N", item="A1", cost=50,
          revenue="41-01-00-00"):
    """Express 原样存一张现销 HS：单据、库存卡、凭证头、5 行分录（成本 8/9 在前）、税行。"""
    descr = f"ขายสดให้ ลูกค้า จำกัด"
    _add(folder, "ARTRN", {"RECTYP": "1", "DOCNUM": number, "DOCDAT": DAY, "CUSCOD": "C01", "NETAMT": 107, "NETVAL": 100,
                           "VATAMT": 7, "DOCSTAT": status, "VATDAT": DAY, "SRV_VATTYP": srv, "USERID": user, "CHGDAT": DAY})
    _add(folder, "STCRD", {"DOCNUM": number, "STKCOD": item, "XTRNVAL": -cost})
    if lines:
        for seq, acc, side, amt in (("8", "51-01-00-00", "0", cost), ("9", "14-01-03-00", "1", cost),
                                    ("2", "11-01-01-00", "0", 107), ("5", revenue, "1", 100),
                                    ("6", "21-03-03-00" if srv != "2" else "11-05-04-03", "1", 7)):
            _add(folder, "GLJNLIT", {"VOUCHER": number, "SEQIT": seq, "VOUDAT": DAY, "ACCNUM": acc, "DESCRP": descr,
                                     "TRNTYP": side, "AMOUNT": amt, "CHGDAT": DAY, "CHGTIM": "1001"})
    if head:
        _add(folder, "GLJNL", {"JNLTYP": "03", "VOUDAT": DAY, "VOUCHER": number, "DESCRP": descr, "TRNSTAT": "P",
                               "DOCSTAT": status, "CREBY": user, "CREDAT": DAY, "USERID": user, "CHGDAT": DAY})
    if vat:
        _add(folder, "ISVAT", {"VATREC": "S", "RECTYP": "1", "VATPRD": DAY.replace(day=1), "VATDAT": DAY, "DOCDAT": DAY,
                               "DOCNUM": number, "REFNUM": number, "DESCRP": "ลูกค้า จำกัด", "AMT01": 100, "VAT01": 7,
                               "SELF_ADDED": "N", "HAD_MODIFY": "N", "DOCSTAT": status, "TAXID": "0105500000001",
                               "PRENAM": "บริษัท", "ORGNUM": 0})


def _window(folder):
    return R.window(folder)


def _run(folder, since, monkeypatch, *, between=None):
    monkeypatch.setattr(R, "_absent", lambda *a, **k: True)   # 合成表没有 CDX：回看段之外当作没有
    return R.run(folder, since, {}, sleep=lambda s: between() if between else None)


def test_a_lost_voucher_head_is_written_back_as_express_writes_it(book, monkeypatch):
    _sale(book, "HS0000001")
    since = _window(book)
    _sale(book, "HS0000002", head=False)          # 锁 GLJNL 表头时存的：分录在、头丢
    assert _run(book, since, monkeypatch) == ["HS0000002: head"]
    heads = [v for d, v in _all(book, "GLJNL") if v["VOUCHER"].strip() == "HS0000002"]
    assert len(heads) == 1
    h = heads[0]
    assert (h["JNLTYP"], h["VOUDAT"], h["TRNSTAT"], h["DOCSTAT"], h["CREBY"].strip(), h["USERID"].strip(), h["CREDAT"]) == \
           ("03", DAY, "P", "N", "BIT9", "BIT9", DAY)
    assert h["DESCRP"].strip() == "ขายสดให้ ลูกค้า จำกัด"
    assert _run(book, since, monkeypatch) == []    # 同一张只补一次（补完也不再缺）


def test_a_lost_vat_row_is_written_back_from_the_document_and_the_party(book, monkeypatch):
    since = _window(book)
    _sale(book, "HS0000003", vat=False)           # 锁 ISVAT 索引：税行丢
    assert _run(book, since, monkeypatch) == ["HS0000003: vat"]
    rows = [v for d, v in _all(book, "ISVAT") if v["DOCNUM"].strip() == "HS0000003"]
    assert len(rows) == 1
    v = rows[0]
    assert (v["VATREC"], v["RECTYP"], v["VATPRD"], v["REFNUM"].strip(), v["DESCRP"].strip(), v["TAXID"].strip()) == \
           ("S", "1", DAY.replace(day=1), "HS0000003", "ลูกค้า จำกัด", "0105500000001")
    assert (Decimal(str(v["AMT01"])), Decimal(str(v["VAT01"])), v["SELF_ADDED"], v["DOCSTAT"]) == (Decimal(100), Decimal(7), "N", "N")


def test_ordinary_documents_without_a_vat_row_are_left_alone(book, monkeypatch):
    since = _window(book)
    _sale(book, "HS0000004", vat=False, srv="2")              # 服务税未到期：税记在未到期科目，本来就没有税行
    _sale(book, "HS0000005", vat=False, status="C")           # 作废
    _sale(book, "HS0000006", vat=False, head=False, lines=False)   # 不过账的单（或 -120 半张单）：判不准，不动
    _sale(book, "HS0000007", vat=False, user="PEARNLY")       # CC 自己写的
    _sale(book, "HS0000008", vat=False)
    _add(book, "ISVAT", {"DOCNUM": "HS0000008", "VATREC": "S"}, deleted=True)   # 有人删过它的税行：不替人补回
    assert _run(book, since, monkeypatch) == []


def test_a_document_express_is_still_saving_is_not_touched(book, monkeypatch):
    since = _window(book)
    _sale(book, "HS0000009", head=False, vat=False)            # 第一遍：分录在、头和税行还没落
    finish = lambda: (_add(book, "GLJNL", {"JNLTYP": "03", "VOUDAT": DAY, "VOUCHER": "HS0000009", "TRNSTAT": "P", "DOCSTAT": "N",
                                           "CREBY": "BIT9"}),
                      _add(book, "ISVAT", {"DOCNUM": "HS0000009", "VATREC": "S"}))
    assert _run(book, since, monkeypatch, between=finish) == []
    assert len([1 for d, v in _all(book, "GLJNL") if v["VOUCHER"].strip() == "HS0000009"]) == 1


def test_lost_lines_are_left_alone_until_the_prefix_proves_itself(book, monkeypatch):
    for i in range(1, 4):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000200", lines=False)           # 锁 GLJNLIT：分录整张丢
    assert _run(book, since, monkeypatch) == []     # 只有 3 张历史，不够自证：只记日志、不提示、不写
    assert not [1 for d, v in _all(book, "GLJNLIT") if v["VOUCHER"].strip() == "HS0000200"]


def test_lost_lines_are_written_from_the_books_own_history_once_the_prefix_is_proven(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000200", lines=False)
    assert _run(book, since, monkeypatch) == ["HS0000200: lines"]
    got = sorted((v["SEQIT"].strip(), v["ACCNUM"].strip(), v["TRNTYP"], Decimal(str(v["AMOUNT"])))
                 for d, v in _all(book, "GLJNLIT") if v["VOUCHER"].strip() == "HS0000200")
    assert got == sorted([("8", "51-01-00-00", "0", Decimal(50)), ("9", "14-01-03-00", "1", Decimal(50)),
                          ("2", "11-01-01-00", "0", Decimal(107)), ("5", "41-01-00-00", "1", Decimal(100)),
                          ("6", "21-03-03-00", "1", Decimal(7))])


def test_a_prefix_with_one_wrong_answer_in_its_history_is_not_proven(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    _sale(book, "HS0000150", revenue="41-02-00-00")   # 同对方同物料、借贷平，但这张 Express 记的收入科目换了 → 回放会答错
    since = _window(book)
    _sale(book, "HS0000200", lines=False)
    assert _run(book, since, monkeypatch) == []


def test_no_lines_are_rebuilt_for_a_party_and_items_never_booked_twice(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}", item=f"X{i}")   # 每张物料不同：没有「同对方同物料」的两张一致历史
    since = _window(book)
    _sale(book, "HS0000200", lines=False, item="NEW")
    assert _run(book, since, monkeypatch) == []


def test_a_document_someone_holds_open_is_left_for_the_next_round_and_the_lock_is_taken_only_to_write(book, monkeypatch):
    import contextlib

    since = _window(book)
    _sale(book, "HS0000301", head=False)
    _sale(book, "HS0000302", vat=False)
    monkeypatch.setattr(R, "_absent", lambda *a, **k: True)
    monkeypatch.setattr(R, "row_locked", lambda account_dir, table, recno: table == "ARTRN" and recno == 1)   # 第一张单被锁着
    events = []

    @contextlib.contextmanager
    def lock(account_dir):
        events.append("lock")
        yield
        events.append("unlock")

    with pytest.raises(R.Later) as later:
        R.run(book, since, {}, sleep=lambda s: events.append("wait"), lock=lock)
    assert later.value.args[0] == ["HS0000301: head"]
    assert events == ["wait", "lock", "unlock"]              # 扫描与等待都在锁外
    assert [v["DOCNUM"].strip() for d, v in _all(book, "ISVAT")] == ["HS0000301", "HS0000302"]   # 另一张的税行照补
    assert not [1 for d, v in _all(book, "GLJNL") if v["VOUCHER"].strip() == "HS0000301"]


def test_nothing_is_written_when_the_document_changed_between_planning_and_the_lock(book, monkeypatch):
    import contextlib

    since = _window(book)
    _sale(book, "HS0000303", head=False)
    monkeypatch.setattr(R, "_absent", lambda *a, **k: True)

    @contextlib.contextmanager
    def lock(account_dir):   # 拿锁之前 Express 把头补上了
        _add(book, "GLJNL", {"JNLTYP": "03", "VOUDAT": DAY, "VOUCHER": "HS0000303", "TRNSTAT": "P", "DOCSTAT": "N", "CREBY": "BIT9"})
        yield

    assert R.run(book, since, {}, sleep=lambda s: None, lock=lock) == []
    assert len([1 for d, v in _all(book, "GLJNL") if v["VOUCHER"].strip() == "HS0000303"]) == 1


def _drop_line(folder, number, seqit):
    t = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for r in t:
            if r["VOUCHER"].strip() == number and r["SEQIT"].strip() == seqit:
                dbf.delete(r)
        t.pack()
    finally:
        t.close()


def test_one_lost_line_is_written_back_when_the_rebuilt_voucher_differs_by_exactly_that_line(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000200")
    _drop_line(book, "HS0000200", "8")              # 碰撞统计 IV0000108：只丢了「借 销货成本」一行，凭证不平
    assert _run(book, since, monkeypatch) == ["HS0000200: line"]
    got = sorted((v["SEQIT"].strip(), v["ACCNUM"].strip(), Decimal(str(v["AMOUNT"])))
                 for d, v in _all(book, "GLJNLIT") if v["VOUCHER"].strip() == "HS0000200" and not d)
    assert ("8", "51-01-00-00", Decimal(50)) in got and len(got) == 5


def test_an_unbalanced_voucher_that_is_not_one_line_short_is_left_alone(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000201")
    _drop_line(book, "HS0000201", "8")
    _drop_line(book, "HS0000201", "6")              # 丢了两行：不补
    _sale(book, "HS0000202")
    _add(book, "GLJNLIT", {"VOUCHER": "HS0000202", "SEQIT": "2", "ACCNUM": "11-01-01-00", "TRNTYP": "0", "AMOUNT": 3})   # 多一行人手记的：不补
    assert _run(book, since, monkeypatch) == []


def test_a_voucher_express_rolled_back_is_written_back_from_its_deleted_head_and_the_proven_lines(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000300", head=False, lines=False)   # 12-04 晚 RR0000529：头写了又删、分录没有，单据 / 库存卡 / 税行都在
    _add(book, "GLJNL", {"JNLTYP": "03", "VOUDAT": DAY, "VOUCHER": "HS0000300", "DESCRP": "ขายสดให้ ลูกค้า จำกัด", "TRNSTAT": "P",
                         "DOCSTAT": "N", "CREBY": "BIT9", "CREDAT": DAY, "USERID": "BIT9", "CHGDAT": DAY}, deleted=True)
    assert _run(book, since, monkeypatch) == ["HS0000300: voucher"]
    heads = [v for d, v in _all(book, "GLJNL") if v["VOUCHER"].strip() == "HS0000300" and not d]
    assert len(heads) == 1 and heads[0]["DESCRP"].strip() == "ขายสดให้ ลูกค้า จำกัด"
    assert len([1 for d, v in _all(book, "GLJNLIT") if v["VOUCHER"].strip() == "HS0000300" and not d]) == 5


def test_a_rolled_back_voucher_whose_stock_card_is_gone_too_is_a_half_document_and_left_alone(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000301", head=False, lines=False)
    _add(book, "GLJNL", {"VOUCHER": "HS0000301", "CREBY": "BIT9", "DOCSTAT": "N"}, deleted=True)
    t = dbf.Table(str(book / "STCRD.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    for r in t:
        if r["DOCNUM"].strip() == "HS0000301":
            dbf.delete(r)
    t.close()
    assert _run(book, since, monkeypatch) == []


def test_a_balanced_voucher_whose_first_line_lies_before_the_window_is_not_one_line_short(book, monkeypatch):
    for i in range(1, R.CERTIFY + 3):
        _sale(book, f"HS00001{i:02d}")
    since = _window(book)
    _sale(book, "HS0000210")
    since["GLJNLIT"] += 1                             # 这张的第一行（借 成本）在水位之前，回看 0 行：尾部只见到其余 4 行、借贷不平
    monkeypatch.setattr(R, "BACK", 0)
    assert _run(book, since, monkeypatch) == []       # 修之前会把那一行再补一遍
    assert len([1 for d, v in _all(book, "GLJNLIT") if v["VOUCHER"].strip() == "HS0000210" and not d]) == 5


def test_two_documents_with_the_same_number_are_left_alone(book, monkeypatch):
    since = _window(book)
    _sale(book, "HS0000220", vat=False)
    _add(book, "ARTRN", {"RECTYP": "1", "DOCNUM": "HS0000220", "DOCDAT": DAY, "CUSCOD": "C01", "NETAMT": 107, "NETVAL": 100,
                         "VATAMT": 7, "DOCSTAT": "N", "VATDAT": DAY, "SRV_VATTYP": "1", "USERID": "PEARNLY", "CHGDAT": DAY})
    assert _run(book, since, monkeypatch) == []       # 撞号：两张的凭证混在一起，不判


# ── 时机与落盘（主会话 12-04：CC 中途退出不能永久漏补；D-145 12-27：不卡在写完半分钟、一次只开一张表、不叠着跑） ───────────


class _Timer:
    made: list = []

    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args, self.daemon, self.cancelled = delay, fn, args, False, False
        _Timer.made.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.fn(*self.args)


@pytest.fixture
def pending(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "PENDING_FILE", tmp_path / "express_repair_pending.json")
    monkeypatch.setattr(R, "schedule", SCHEDULE)
    monkeypatch.setattr(R.threading, "Timer", _Timer)
    for name in ("_timers", "_marks", "_last_round"):
        monkeypatch.setattr(R, name, {})
    monkeypatch.setattr(R, "_running", set())
    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])
    _Timer.made = []
    return clock


def _live():
    return [t for t in _Timer.made if not t.cancelled]


def test_a_write_only_notes_where_to_look_and_nothing_reads_the_book_half_a_minute_later(book, pending, monkeypatch):
    """D-145：写完约 30 秒正是人去按「重算结存」的时候。写单只记清单、排一个「静下来再补」的定时器，不排 30 秒的。"""
    scans = []
    monkeypatch.setattr(R, "run", lambda *a, **k: scans.append((a, k)) or [])
    R.schedule(book, {"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202}})
    assert R._pending_load()[str(book)]["since"] == {"GLJNL": 40, "GLJNLIT": 200}
    assert [t.delay for t in _live()] == [R.QUIET_SECONDS] and scans == []


def test_five_writes_in_a_row_leave_one_timer_and_one_round(book, pending, monkeypatch):
    """连写几张：以前每张的重试各起一轮、叠着跑。现在同一本账只有一个定时器，到点只跑一轮，起点取最早的。"""
    scans = []
    monkeypatch.setattr(R, "run", lambda account_dir, since, mine, **k: scans.append((since, mine, k)) or [])
    for n in range(5):
        pending[0] += 5
        R.schedule(book, {"GLJNL": 40 + n}, {"GLJNL": {41 + n}})
    assert len(_live()) == 1 and len(R._timers) == 1 and scans == []
    for timer in list(_Timer.made):     # 被换掉、来不及取消的旧定时器到点：什么都不做
        timer.fire()
    assert scans == [({"GLJNL": 40}, {"GLJNL": {41, 42, 43, 44, 45}}, {})]
    assert R._pending_load() == {} and R._timers == {}


def test_the_next_write_looks_only_as_far_as_a_write_made_long_enough_ago(book, pending, monkeypatch):
    """下一次写同一本账时顺带看：只看到「至少 SETTLE_SECONDS 之前那次照写的起点」为止，这次前后才存的单留给下一轮；
    看完起点往前推，条目留着（后面的还没看）。"""
    scans = []
    monkeypatch.setattr(R, "run", lambda account_dir, since, mine, **k: scans.append((since, k.get("until"))) or [])
    R.schedule(book, {"GLJNL": 40}, {"GLJNL": {41}})                  # 第一张
    pending[0] += R.SETTLE_SECONDS - 1
    R.schedule(book, {"GLJNL": 50}, {"GLJNL": {51}})                  # 不到半分钟的第二张：不顺带看
    assert [t for t in _Timer.made if t.delay == 0.0] == []
    pending[0] += R.SETTLE_SECONDS
    R.schedule(book, {"GLJNL": 60}, {"GLJNL": {61}})                  # 第三张：前两张都够久了，看到第二张的起点为止
    runner = [t for t in _Timer.made if t.delay == 0.0]
    assert len(runner) == 1
    runner[0].fire()
    assert scans == [({"GLJNL": 40}, {"GLJNL": 50})]
    entry = R._pending_load()[str(book)]
    assert entry["since"] == {"GLJNL": 50} and len(_live()) == 2      # 静下来的那一个还排着（另一个是刚跑的这一轮）
    pending[0] += 1
    R.schedule(book, {"GLJNL": 70}, {})                               # 紧接着又一张：上一轮刚开始，不再起
    assert len([t for t in _Timer.made if t.delay == 0.0]) == 1


def test_writes_coming_every_second_for_minutes_still_get_a_round(book, pending, monkeypatch):
    """持续碰撞：每秒重排一次、几分钟不停。「够久以前」的起点一直挑得出来，每隔 SETTLE_SECONDS 左右顺带看一轮
    （以前靠 MAX_DEFER_SECONDS；code review 1205）。"""
    rounds = []
    monkeypatch.setattr(R, "run", lambda account_dir, since, mine, **k: rounds.append(k.get("until")) or [])
    for n in range(300):
        pending[0] += 1
        R.schedule(book, {"GLJNL": 40 + n}, {})
        for timer in [t for t in _Timer.made if t.delay == 0.0]:
            _Timer.made.remove(timer)
            timer.fire()
    assert len(rounds) >= 300 // (2 * int(R.SETTLE_SECONDS)) and all(rounds)
    assert len(R._marks[str(book)]) <= R.MARKS and len(_live()) == 1


def test_a_round_already_running_is_not_joined_by_another(book, pending, monkeypatch):
    inside = []

    def run(account_dir, since, mine, **k):
        inside.append(1)
        R._round(str(book), None)          # 这一轮还没完，定时器又到点
        return []

    monkeypatch.setattr(R, "run", run)
    R.schedule(book, {"GLJNL": 40}, {})
    _live()[-1].fire()
    assert inside == [1] and R._running == set()


def test_a_book_express_holds_exclusively_ends_the_round_at_once_and_arms_nothing(book, pending, monkeypatch, caplog):
    """D-145：打不开（Express 重算独占、或本机 Express 停在重算画面）就马上让开，不隔一阵再试——再试只会多撞几次。"""
    def refused(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(R, "run", refused)
    R.schedule(book, {"GLJNL": 40}, {})
    _live()[-1].fire()
    assert _live() == [_Timer.made[0]] and R._timers == {}            # 没有排新的
    assert str(book) in R._pending_load()                             # 清单还在：下次写单 / 启动接着补
    assert not [r for r in caplog.records if r.exc_info]
    from companion import shared_write as W

    monkeypatch.setattr(R, "run", lambda *a, **k: (_ for _ in ()).throw(W.Busy(["STCRD"])))
    _Timer.made = []
    assert R.resume(delay=0) == [str(book)]
    _Timer.made[-1].fire()
    assert len(_Timer.made) == 1 and str(book) in R._pending_load()


def test_an_account_out_of_reach_is_looked_at_again_later_with_the_one_timer_and_kept(book, pending, monkeypatch, caplog):
    """12-20 晚办公室断网：打开账套抛 OSError 不是没接住的异常；隔一阵再看（仍是这本账那一个定时器），几次都够不着就留在
    落盘清单里，下次照写 / 启动再补。"""
    tries = []

    def unreachable(*_a, **_k):
        tries.append(1)
        raise OSError(53, "The network path was not found")

    monkeypatch.setattr(R, "run", unreachable)
    R.schedule(book, {"GLJNL": 0}, {})
    for _ in range(R.RETRIES + 2):
        if not R._timers:
            break
        assert len(R._timers) == 1
        timer = next(iter(R._timers.values()))
        assert timer.delay == R.QUIET_SECONDS
        timer.fire()
    assert len(tries) == R.RETRIES and str(book) in R._pending_load() and R._timers == {}
    assert "out of reach" in caplog.text and not [r for r in caplog.records if r.exc_info]


def test_a_document_held_open_or_another_computer_writing_is_looked_at_again_later(book, pending, monkeypatch):
    from companion import account_write_lock

    outcomes = [R.Later(["IV1: lines"]), account_write_lock.Busy("other computer"), None]
    seen = []

    def run(*a, **k):
        seen.append(1)
        outcome = outcomes[len(seen) - 1]
        if outcome is not None:
            raise outcome
        return []

    monkeypatch.setattr(R, "run", run)
    R.schedule(book, {"GLJNL": 40}, {})
    while R._timers:
        next(iter(R._timers.values())).fire()
    assert len(seen) == 3 and R._pending_load() == {}


def test_a_repair_still_waiting_when_cc_exits_is_done_after_the_restart_and_only_once(book, pending, monkeypatch):
    scans = []
    monkeypatch.setattr(R, "run", lambda account_dir, since, mine, **k: scans.append((since, mine)) or ["IV0000162: lines"])
    R.schedule(book, {"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202}})
    R._timers.clear()                       # CC 退出：排着的计时器没了，文件还在
    R._marks.clear()
    _Timer.made = []
    assert R.resume(delay=0) == [str(book)]
    _Timer.made[-1].fire()
    assert scans == [({"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202}})]
    assert R._pending_load() == {}          # 补完删条目
    _Timer.made = []
    assert R.resume(delay=0) == [] and _Timer.made == []   # 再启动不重复


def test_the_next_write_merges_with_what_was_left_on_disk(book, pending, monkeypatch):
    R.schedule(book, {"GLJNL": 40}, {"GLJNL": {41}})
    R._timers.clear()                       # 退出没补
    R._marks.clear()
    R.schedule(book, {"GLJNL": 90}, {"GLJNL": {91}})   # 重启后下一次照写
    entry = R._pending_load()[str(book)]
    assert entry["since"] == {"GLJNL": 40} and entry["mine"] == {"GLJNL": [41, 91]}


def test_a_round_overtaken_by_a_new_write_keeps_the_entry(book, pending, monkeypatch):
    def run(account_dir, since, mine, **k):
        R.schedule(book, {"GLJNL": 50}, {})        # 这一轮跑着的时候又有照写并进来（序号变了）
        return []

    monkeypatch.setattr(R, "run", run)
    R.schedule(book, {"GLJNL": 40}, {})
    _live()[-1].fire()
    assert R._pending_load()[str(book)]["seq"] == 2 and len(R._timers) == 1    # 旧的一轮做完：不删新并进来的
    monkeypatch.setattr(R, "run", lambda *a, **k: [])
    next(iter(R._timers.values())).fire()
    assert R._pending_load() == {}


def test_what_was_looked_at_is_dropped_from_the_list_so_it_does_not_grow(book, pending):
    R._remember(str(book), {"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202, 2000}})
    R._advance(str(book), {"GLJNL": 900, "GLJNLIT": 2500})
    entry = R._pending_load()[str(book)]
    assert entry["since"] == {"GLJNL": 900, "GLJNLIT": 2500} and entry["mine"] == {"GLJNLIT": []}
    R._remember(str(book), {"GLJNLIT": 2600}, {"GLJNLIT": {2601}})
    R._advance(str(book), {"GLJNLIT": 2400})                          # 上限比起点早：起点不往回退
    assert R._pending_load()[str(book)]["since"]["GLJNLIT"] == 2500


# ── 一次只开一张表、打不开时手上什么都没有（D-145） ─────────────────────────────────────────────────────────────


@pytest.fixture
def opens(monkeypatch):
    """记下每张表的开与关：同时开着几张、有没有没关的。"""
    state = {"open": [], "most": 0, "log": [], "refuse": None}
    plain = R._open

    def opened(account_dir, table):
        if state["refuse"] == table:
            raise PermissionError(13, "Permission denied", table)
        t = plain(account_dir, table)
        if t is None:
            return None
        state["open"].append(table)
        state["most"] = max(state["most"], len(state["open"]))
        state["log"].append(table)
        close = t.close

        def closing():
            state["open"].remove(table)
            return close()

        t.close = closing
        return t

    monkeypatch.setattr(R, "_open", opened)
    return state


def test_a_round_never_has_two_tables_of_the_book_open_at_once(book, opens, monkeypatch):
    since = _window(book)
    for n in range(R.CERTIFY + 2):
        _sale(book, f"HS{n + 1:07d}")
    _sale(book, "HS0000900", head=False)
    _sale(book, "HS0000901", vat=False)
    _sale(book, "HS0000902", lines=False)
    done = _run(book, since, monkeypatch)
    assert sorted(done) == ["HS0000900: head", "HS0000901: vat", "HS0000902: lines"]
    assert opens["most"] == 1 and opens["open"] == []
    assert {"GLJNL", "GLJNLIT", "ISVAT", "STCRD", "ARTRN", "APTRN"} <= set(opens["log"])


@pytest.mark.parametrize("refused", ["GLJNL", "GLJNLIT", "ISVAT", "STCRD", "ARTRN", "APTRN"])
def test_when_any_table_is_refused_nothing_is_left_open(book, opens, monkeypatch, refused):
    since = _window(book)
    _sale(book, "HS0000910", head=False)
    opens["refuse"] = refused
    with pytest.raises(PermissionError):
        R._tail(book, since)
    assert opens["open"] == [] and opens["most"] <= 1


def test_only_documents_stirred_before_the_mark_are_looked_at_but_what_came_later_still_counts_as_there(book, monkeypatch):
    """``until``：之后才存的单留给下一轮（可能还没存完）；单头在上限之前、分录落在之后的不算缺。"""
    since = _window(book)
    _sale(book, "HS0000920", head=False)                      # 上限之前丢了头
    until = _window(book)
    _sale(book, "HS0000921", head=False)                      # 上限之后才存的：这一轮不看
    monkeypatch.setattr(R, "_absent", lambda *a, **k: True)
    assert [(m.kind, m.number) for m in R.find(book, since, {}, until=until)] == [("head", "HS0000920")]
    assert {m.number for m in R.find(book, since, {})} == {"HS0000920", "HS0000921"}
    _add(book, "GLJNL", {"JNLTYP": "03", "VOUDAT": DAY, "VOUCHER": "HS0000920", "TRNSTAT": "P", "DOCSTAT": "N", "CREBY": "BIT9"})
    assert R.find(book, since, {}, until=until) == []         # 头后来补上了（落在上限之后）：不缺
    assert R.run(book, since, {}, sleep=lambda s: None, until=until) == []


# ── 本机 Express 停在重算画面：一张表都不开（D-145） ─────────────────────────────────────────────────────────────


def test_while_express_shows_its_recalculation_screen_no_file_of_the_book_is_opened(book, pending, monkeypatch):
    from companion import express_busy

    monkeypatch.setattr(S, "_local_copy", lambda filename: False)    # 测试账套在临时目录里：当它是真账套
    monkeypatch.setattr(express_busy, "PROBE", lambda: ["Express Accounting - คำนวณยอดสะสม/คงเหลือ/ลงบัญชีสินค้า"])
    touched = []
    plain = dbf.Table

    def table(*a, **k):
        touched.append(a[0])
        return plain(*a, **k)

    monkeypatch.setattr(S.dbf, "Table", table)
    since = {"GLJNL": 0, "GLJNLIT": 0}
    with pytest.raises(PermissionError):
        R.run(book, since, {}, sleep=lambda s: None)
    with pytest.raises(PermissionError):
        S.open_raw(book / "GLJNL.DBF")
    assert touched == []
    assert R.row_locked(book, "ARTRN", 1) in (True, False)            # 非 Windows 恒 False；Windows 上不去开文件、当作占着
    assert account_lock.exclusive_tables.__name__                      # （写前探测另有用例，见 test_express_busy）
    R.schedule(book, since, {})
    _live()[-1].fire()                                                # 整轮：让开、不排新的、清单还在
    assert R._timers == {} and str(book) in R._pending_load()
    monkeypatch.setattr(express_busy, "PROBE", lambda: ["Express Accounting - บันทึกขายสด"])
    assert R.run(book, since, {}, sleep=lambda s: None) == []        # 画面关了自己恢复
