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


def test_the_background_round_runs_under_the_account_writer_lock_and_retries_when_busy(book, monkeypatch):
    from companion import account_write_lock

    seen = []

    def fake_run(account_dir, since, mine):
        seen.append((str(account_dir), since))
        if len(seen) == 1:
            raise account_write_lock.Busy("other computer")
        return []

    monkeypatch.setattr(R, "run", fake_run)
    timers = []

    class Now:
        def __init__(self, delay, fn, args):
            timers.append(delay)
            self.fn, self.args, self.daemon = fn, args, True

        def start(self):
            self.fn(*self.args)

    monkeypatch.setattr(R.threading, "Timer", Now)
    R._fire(book, {"GLJNL": 0}, {}, 0)
    assert len(seen) == 2 and timers == [R.SETTLE_SECONDS * 2]


def test_an_account_out_of_reach_is_retried_and_kept_for_next_time(book, monkeypatch, tmp_path, caplog):
    """12-20 晚办公室断网：打开账套抛 OSError 以前当成没接住的异常、这一轮就此结束；现在同「占着」一样隔一阵再试，仍够不着就留在落盘
    清单里，下次照写 / 启动再补。"""
    monkeypatch.setattr(R, "PENDING_FILE", tmp_path / "pending.json")
    seq = R._remember(str(book), {"GLJNL": 0}, {})
    tries = []

    def unreachable(*_a):
        tries.append(1)
        raise OSError(53, "The network path was not found")

    class Now:
        def __init__(self, _delay, fn, args):
            self.fn, self.args, self.daemon = fn, args, True

        def start(self):
            self.fn(*self.args)

    monkeypatch.setattr(R, "run", unreachable)
    monkeypatch.setattr(R.threading, "Timer", Now)
    R._fire(book, {"GLJNL": 0}, {}, 0, seq)
    assert len(tries) == R.RETRIES and str(book) in R._pending_load()
    assert "out of reach" in caplog.text and not [r for r in caplog.records if r.exc_info]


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


# ── 排着的补齐落盘（主会话 12-04：CC 中途退出不能永久漏补） ───────────────────────────────────────────────


class _Timer:
    made: list = []

    def __init__(self, delay, fn, args=()):
        self.delay, self.fn, self.args, self.daemon = delay, fn, args, False
        _Timer.made.append(self)

    def start(self):
        pass

    def cancel(self):
        pass

    def fire(self):
        self.fn(*self.args)


@pytest.fixture
def pending(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "PENDING_FILE", tmp_path / "express_repair_pending.json")
    monkeypatch.setattr(R.threading, "Timer", _Timer)
    monkeypatch.setattr(R, "_timers", {})
    _Timer.made = []
    return tmp_path / "express_repair_pending.json"


def test_a_repair_still_waiting_when_cc_exits_is_done_after_the_restart_and_only_once(book, pending, monkeypatch):
    scans = []
    monkeypatch.setattr(R, "run", lambda account_dir, since, mine, **k: scans.append((since, mine)) or ["IV0000162: lines"])
    R._schedule(book, {"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202}})
    assert R._pending_load()[str(book)]["since"] == {"GLJNL": 40, "GLJNLIT": 200}
    R._timers.clear()                       # CC 退出：排着的计时器没了，文件还在
    _Timer.made = []
    assert R.resume(delay=0) == [str(book)]
    _Timer.made[-1].fire()
    assert scans == [({"GLJNL": 40, "GLJNLIT": 200}, {"GLJNLIT": {201, 202}})]
    assert R._pending_load() == {}          # 补完删条目
    _Timer.made = []
    assert R.resume(delay=0) == [] and _Timer.made == []   # 再启动不重复


def test_the_next_write_merges_with_what_was_left_on_disk(book, pending, monkeypatch):
    R._schedule(book, {"GLJNL": 40}, {"GLJNL": {41}})
    R._timers.clear()                       # 退出没补
    R._schedule(book, {"GLJNL": 90}, {"GLJNL": {91}})   # 重启后下一次照写
    timer = _Timer.made[-1]
    assert timer.args[1] == {"GLJNL": 40} and timer.args[2] == {"GLJNL": {41, 91}}


def test_a_round_that_gives_up_or_was_overtaken_keeps_the_entry(book, pending, monkeypatch):
    def busy(*a, **k):
        raise R.Later(["IV1: lines"])

    monkeypatch.setattr(R, "run", busy)
    R._schedule(book, {"GLJNL": 40}, {})
    R._fire(book, {"GLJNL": 40}, {}, R.RETRIES - 1, 1)   # 最后一次也被人占着：留给下一轮
    assert str(book) in R._pending_load()
    monkeypatch.setattr(R, "run", lambda *a, **k: [])
    R._schedule(book, {"GLJNL": 50}, {})                  # 又有照写并进来（序号变了）
    R._fire(book, {"GLJNL": 40}, {}, 0, 1)               # 旧的那一轮做完：不删新并进来的
    assert R._pending_load()[str(book)]["seq"] == 2
    _Timer.made[-1].fire()
    assert R._pending_load() == {}


def test_back_to_back_schedules_never_push_the_repair_past_the_cap(book, pending, monkeypatch):
    # 持续碰撞：每次撞上撤回都并进来重排（以前每次重新等 30 秒，碰撞不停补齐就一直不跑；code review 1205）
    clock = [1000.0]
    monkeypatch.setattr(R.time, "monotonic", lambda: clock[0])
    R._schedule(book, {"GLJNL": 40}, {})
    assert _Timer.made[-1].delay == R.SETTLE_SECONDS
    for _ in range(int(R.MAX_DEFER_SECONDS // 5) + 3):
        clock[0] += 5
        R._schedule(book, {"GLJNL": 50}, {})
    timer = _Timer.made[-1]
    assert timer.delay == 0.0 and timer.args[1] == {"GLJNL": 40}   # 到上限：马上跑，起点取最早
    fired_at = clock[0] + timer.delay
    assert fired_at - 1000.0 <= R.MAX_DEFER_SECONDS + 15
    R._timers.clear()                                  # 这一轮跑过：下一串重新从 delay 起算
    clock[0] += 1
    R._schedule(book, {"GLJNL": 60}, {})
    assert _Timer.made[-1].delay == R.SETTLE_SECONDS
