# -*- coding: utf-8 -*-
"""记录式写入（shared_write.Recorder / commit，照写全路径 A 层，12-03 晚）：合并规则、待追加行改值、删除标记、None 写空白、原样字节、
读回失败撤回。runner 侧在测试机上验；这里用开发回落（Python 执行器，同一套语义）。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import dbf
import pytest

from companion import account_lock, cdx_reindex, dbf_schema as S, shared_write as W
from test_shared_write import _rows, book  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: [])


def test_swaps_and_adds_on_one_row_merge_and_appends_can_be_changed_later(book):
    rec = W.Recorder(book)
    h = rec.append("artrn", {"DOCNUM": "RE1", "AMOUNT": 1})
    rec.update(h, {"AMOUNT": 5})
    rec.swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0)})
    rec.swap("ARTRN", 1, {"AMOUNT": (90.0, 80.0), "NAME": ("ร้าน", "X")})
    rec.add("ARTRN", 2, {"AMOUNT": Decimal("1.5")})
    rec.add("ARTRN", 2, {"AMOUNT": Decimal("2")})
    assert rec.pending("ARTRN") == [{"DOCNUM": "RE1", "AMOUNT": 5}] and rec.pending_items("ARTRN")[0][0] == h
    assert rec.current("ARTRN", 1, "AMOUNT", 100.0) == 80.0
    assert rec.current("ARTRN", 2, "AMOUNT", 50.0) == Decimal("53.5")
    ops = rec.ops
    assert len(ops) == 3 and ops[1] == W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 80.0), "NAME": ("ร้าน", "X")})
    applied = W.commit(rec)
    rows = _rows(book)
    assert rows[0][1]["AMOUNT"] == 80.0 and rows[0][1]["NAME"].strip() == "X" and rows[1][1]["AMOUNT"] == 53.5
    assert rows[2][1]["DOCNUM"].strip() == "RE1" and rows[2][1]["AMOUNT"] == 5.0
    assert rec.handles(applied) == {h: 3}


def test_a_delete_marks_the_row_and_a_failed_readback_undoes_everything(book):
    before = _rows(book, live=False)
    rec = W.Recorder(book)
    rec.delete("ARTRN", 2)
    rec.append("ARTRN", {"DOCNUM": "RE9"})

    def wrong(applied):
        raise ValueError("readback")

    with pytest.raises(ValueError):
        W.commit(rec, verify=wrong)
    after = _rows(book, live=False)
    assert [row for deleted, row in after if not deleted] == [row for _d, row in before]


def test_an_exclusive_open_touches_nothing(book, monkeypatch):
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda account_dir, tables: ["ARTRN"])
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE1"})
    before = _rows(book, live=False)
    with pytest.raises(W.Busy):
        W.commit(rec)
    assert _rows(book, live=False) == before


def test_none_numerics_are_blank_and_verbatim_fields_keep_their_bytes(book):
    text = W.plan_text(book, [W.Append("ARTRN", {"AMOUNT": None, "SEQIT": " 1 "}, verbatim=("SEQIT",)),
                              W.Delete("ARTRN", 2)])
    first, second = text.splitlines()
    fields = dict(part.split("=") for part in first.split("|")[2].split(";"))
    assert "AMOUNT" not in fields and bytes.fromhex(fields["SEQIT"]) == b" 1 "   # 追加时 None 数字栏不进清单（新行本来空白）
    assert second == "X|ARTRN|2"


def test_commit_reports_vouchers_someone_saved_unbalanced_while_it_wrote(tmp_path, monkeypatch):
    folder = tmp_path / "BOOK"
    folder.mkdir()
    t = dbf.Table(str(folder / "GLJNLIT.DBF"), "VOUCHER C(12); TRNTYP C(1); AMOUNT N(14,2)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"VOUCHER": "OLD1", "TRNTYP": "0", "AMOUNT": 5.0})   # 写之前就不平的：不算
    t.close()
    real = W.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        x = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
        x.open(dbf.READ_WRITE)
        x.append({"VOUCHER": "RR9", "TRNTYP": "0", "AMOUNT": 42.8})
        x.close()
        return applied

    monkeypatch.setattr(W, "apply", express_saves_meanwhile)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    rec = W.Recorder(folder)
    rec.append("GLJNLIT", {"VOUCHER": "RE1", "TRNTYP": "0", "AMOUNT": 1})   # 我们自己的（单独看也不平）：不算
    applied = W.commit(rec)
    assert applied.notes == {W.NOTE_EXPRESS_UNBALANCED: ["RR9: Dr 42.80 Cr 0.00"]}


def test_the_fallback_writes_verbatim_fields_byte_for_byte(book):
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE1", "SEQIT": "1 "}, verbatim=("SEQIT",))   # 原生「1 」后补空格到栏宽，不右对齐
    W.commit(rec)
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        from dbf.constants import LENGTH, START

        r = t[-1]
        d = r._meta["SEQIT"]
        assert bytes(r._data[d[START]:d[START] + d[LENGTH]]) == b"1  "
    finally:
        t.close()


def test_a_failed_readback_says_whether_the_undo_finished(book):
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE1"})

    def wrong(applied):
        raise ValueError("readback")

    with pytest.raises(ValueError) as caught:
        W.commit(rec, verify=wrong)
    assert caught.value.undone is True


def test_while_recording_readers_take_the_documents_pending_rows_explicitly(book, tmp_path):
    """主会话 12-04 更正：不隐式改 live_rows；读函数在记录期间显式取 ``W.pending(表)``。"""
    rec = W.Recorder(book)
    h = rec.append("ARTRN", {"DOCNUM": "NEW1"})
    assert W.current() is None and W.pending("ARTRN") == []                 # 不在记录期间：空
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        with W.recording(rec):
            assert W.current() is rec
            assert [str(r.DOCNUM).strip() for r in S.live_rows(t)] == ["IV1", "IV2"]   # live_rows 原样（不吐待追加行）
            rows = W.pending("artrn", t)
            assert [(r.DOCNUM, r["AMOUNT"], r.NAME, r.handle, W.recno(r)) for r in rows] == [("NEW1", 0, "", h, None)]
            assert W.pending("ARTRN")[0].AMOUNT is None                        # 没给表结构：没给值的栏回 None
            rec.update(h, {"AMOUNT": 7})
            assert W.pending("ARTRN", t)[0].AMOUNT == 7
            other = W.Recorder(tmp_path / "ELSEWHERE")
            other.append("ARTRN", {"DOCNUM": "X"})
            with W.recording(other):
                assert W.pending("ARTRN", t) == []                             # 别的账套的记录器不串
            assert W.current() is rec
        assert W.current() is None
    finally:
        t.close()


def _raw(book, row: int, field: str) -> bytes:
    from dbf.constants import LENGTH, START

    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        r = t[row - 1]
        d = r._meta[field]
        return bytes(r._data[d[START]:d[START] + d[LENGTH]])
    finally:
        t.close()


def test_the_fallback_swaps_a_line_number_field_right_aligned_and_undoes_to_the_original_bytes(book):
    """W4 报（STTRN.NXTSEQ）：开发回落的 Swap 以前经 dbf 库赋值，行号类字符栏写成左对齐「1  」，与 runner / 旧写法「  1」不同；
    撤回以前写读到的旧值（同样左对齐）。现在 Swap 新值同 runner 右对齐，撤回按写前整行原字节写回。"""
    rec = W.Recorder(book)
    rec.swap("ARTRN", 1, {"SEQIT": ("", "1"), "AMOUNT": (100.0, 90.0)})
    W.commit(rec)
    assert _raw(book, 1, "SEQIT") == b"  1"
    before = _raw(book, 1, "SEQIT"), _rows(book)[0][1]["AMOUNT"]
    rec = W.Recorder(book)
    rec.swap("ARTRN", 1, {"SEQIT": ("  1", "2"), "AMOUNT": (90.0, 80.0)})   # 旧值照 dbf 库读到的原样

    def wrong(applied):
        assert _raw(book, 1, "SEQIT") == b"  2"
        raise ValueError("readback")

    with pytest.raises(ValueError):
        W.commit(rec, verify=wrong)
    assert (_raw(book, 1, "SEQIT"), _rows(book)[0][1]["AMOUNT"]) == before


def test_a_conflict_on_a_later_row_touches_nothing(book):
    """12-04 两台实测：Express 同时存同一件品，逐条做时先改了前一行、到后一行才撞上，撤回前一行时它已被 Express 叠加过、撤不回。
    现在先把本批所有比对后改的行比对完，全对上才动手：后一行对不上时，前一行与追加行一个字节都没动。"""
    before = _rows(book, live=False)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE7"})
    rec.swap("ARTRN", 1, {"AMOUNT": (100.0, 110.0)})
    rec.swap("ARTRN", 2, {"AMOUNT": (999.0, 60.0)})   # 盘上已不是 999（别人改过）
    with pytest.raises(W.Conflict):
        W.commit(rec)
    assert _rows(book, live=False) == before


def test_an_undo_after_someone_else_changed_the_row_takes_back_only_our_part(book):
    """读回失败才撤回时锁早已放开：我们写完后 Express 又在同一行的数字栏加了自己的数，撤回只减回我们那一份。"""
    rec = W.Recorder(book)
    rec.swap("ARTRN", 1, {"AMOUNT": (100.0, 110.0), "NAME": ("ร้าน", "X")})

    reads = []

    def express_saves_then_readback_fails(applied):
        reads.append(applied)
        if len(reads) == 1:   # 读回不对会再读一次（shared_write.read_back），Express 只叠加了一次
            t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
            t.open(dbf.READ_WRITE)
            with t[0] as fields:
                fields.AMOUNT = fields.AMOUNT + 7   # Express 在我们写完之后叠加
            t.close()
        raise ValueError("readback")

    with pytest.raises(ValueError):
        W.commit(rec, verify=express_saves_then_readback_fails)
    row = _rows(book)[0][1]
    assert len(reads) == 2 and row["AMOUNT"] == 107.0 and row["NAME"].strip() == "ร้าน"


def _second_table(book):
    t = dbf.Table(str(book / "STMAS.DBF"), "STKCOD C(10); TOTBAL N(14,2); TOTVAL N(14,2); UNITPR N(14,4)", dbf_type="vfp",
                  codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"STKCOD": "A1", "TOTBAL": 10.0, "TOTVAL": 100.0, "UNITPR": 10.0})
    t.close()


def test_a_conflict_on_the_second_table_touches_nothing_in_the_first(book):
    """主会话 12-04 第 3 条：跨表、第二张表才对不上（同 STMAS 先、STLOC 后的真场景）——第一张表一个字节都没动。"""
    _second_table(book)
    before_ar, before_st = _rows(book, live=False), _rows(book, "STMAS", live=False)
    rec = W.Recorder(book)
    rec.swap("STMAS", 1, {"TOTBAL": (10.0, 15.0), "TOTVAL": (100.0, 150.0)})
    rec.append("ARTRN", {"DOCNUM": "RR1"})
    rec.swap("ARTRN", 2, {"AMOUNT": (49.0, 60.0)})   # 盘上是 50：Express 刚改过
    with pytest.raises(W.Conflict):
        W.commit(rec)
    assert _rows(book, "STMAS", live=False) == before_st and _rows(book, live=False) == before_ar


def test_an_undo_takes_back_our_part_of_a_balance_and_keeps_their_average_price(book):
    """主会话 12-04 第 2 条：撤回时被别人改过的栏分开处理——数量、金额按差额减回；平均单价（派生栏）留对方的值。"""
    _second_table(book)
    rec = W.Recorder(book)
    rec.swap("STMAS", 1, {"TOTBAL": (10.0, 15.0), "TOTVAL": (100.0, 150.0), "UNITPR": (10.0, 10.0)})

    def express_saves_then_readback_fails(applied):
        t = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        with t[0] as fields:   # Express 在我们之上又进了 2 件、20 元，重算平均单价
            fields.TOTBAL, fields.TOTVAL, fields.UNITPR = 17.0, 170.0, 9.5
        t.close()
        raise ValueError("readback")

    with pytest.raises(ValueError):
        W.commit(rec, verify=express_saves_then_readback_fails)
    row = _rows(book, "STMAS")[0][1]
    assert (row["TOTBAL"], row["TOTVAL"], row["UNITPR"]) == (12.0, 120.0, 9.5)


def test_the_plan_marks_derived_fields_and_the_runner_reports_how_long_it_held_the_rows(book, monkeypatch):
    _second_table(book)
    text = W.plan_text(book, [W.Swap("STMAS", 1, {"TOTBAL": (10.0, 15.0), "UNITPR": (10.0, 9.0)})])
    assert "|TOTBAL=" in text and ";UNITPR~=" in text
    applied = W._result("lock_retries=0\nheld_us=310\nhdr=GLJNLIT:3:120:300:90:200\nhdr=STCRD:1:80:80:40:40\napplied=.T.\n", [])
    assert applied.notes["held_us"] == ["310"] and applied.notes["lock_retries"] == ["0"]
    assert applied.notes["hdr"] == ["GLJNLIT:3:120:300:90:200", "STCRD:1:80:80:40:40"]


def test_readback_knows_a_field_we_swapped_was_changed_after_us(book):
    """12-04 两台实测：Express 在我们放锁后又存了同一件品，读回按绝对值比 STLOC.LOCBAL 会误判、把写对的单撤掉。
    读回期间 ``moved_after_us`` 认出「这一栏是本批比对后改写进去的」，调用方不判失败；不是本批改的栏、读回之外都回 False。"""
    _second_table(book)
    rec = W.Recorder(book)
    rec.swap("STMAS", 1, {"TOTBAL": (10.0, 15.0)})
    seen = {}

    def readback(applied):
        seen["ours"] = W.moved_after_us("STMAS", 1, "TOTBAL", 15.0)
        seen["not_what_we_wrote"] = W.moved_after_us("STMAS", 1, "TOTBAL", 16.0)   # 自己算的与写的对不上：照样判失败
        seen["other_field"] = W.moved_after_us("STMAS", 1, "TOTVAL", 100.0)
        seen["other_row"] = W.moved_after_us("STMAS", 2, "TOTBAL", 15.0)

    applied = W.commit(rec, verify=readback)
    assert seen == {"ours": True, "not_what_we_wrote": False, "other_field": False, "other_row": False}
    assert applied.notes["moved_after_us"] == ["STMAS:1:TOTBAL"]
    assert W.moved_after_us("STMAS", 1, "TOTBAL", 15.0) is False   # 读回之外不认


def test_readback_also_knows_a_row_we_appended_was_changed_after_us(book):
    """W4 12-04：本单新追加的行（新建库位）被 Express 紧接着改了，读回同样不判失败。"""
    rec = W.Recorder(book)
    h = rec.append("ARTRN", {"DOCNUM": "RR5", "AMOUNT": 5})
    rec.update(h, {"AMOUNT": 6})
    seen = {}

    def readback(applied):
        number = dict(rec.handles(applied))[h]
        seen["appended"] = W.moved_after_us("ARTRN", number, "AMOUNT", 6)
        seen["not_written"] = W.moved_after_us("ARTRN", number, "NAME", "")

    W.commit(rec, verify=readback)
    assert seen == {"appended": True, "not_written": False}


def _journal(tmp_path):
    folder = tmp_path / "BOOK"
    folder.mkdir()
    t = dbf.Table(str(folder / "GLJNLIT.DBF"), "VOUCHER C(12); TRNTYP C(1); AMOUNT N(14,2)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"VOUCHER": "OLD1", "TRNTYP": "0", "AMOUNT": 5.0})
    t.close()
    return folder


def _express_saves(folder, voucher, amount):
    x = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    x.open(dbf.READ_WRITE)
    x.append({"VOUCHER": voucher, "TRNTYP": "0", "AMOUNT": amount})   # 只有借方：贷方那行被跳过了
    x.close()


def _write_one(folder, docnum):
    rec = W.Recorder(folder)
    rec.append("GLJNLIT", {"VOUCHER": docnum, "TRNTYP": "0", "AMOUNT": 1})
    rec.append("GLJNLIT", {"VOUCHER": docnum, "TRNTYP": "1", "AMOUNT": 1})
    return W.commit(rec)


def test_an_unbalanced_express_voucher_is_reported_once(tmp_path, monkeypatch):
    """主会话 12-04：同一张 Express 凭证只报一次（报过的记进 PEARNLY.DOCNO）。"""
    folder = _journal(tmp_path)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    real = W.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _express_saves(folder, "HP189", 10.7)
        return applied

    monkeypatch.setattr(W, "apply", express_saves_meanwhile)
    assert _write_one(folder, "RR1").notes.get(W.NOTE_EXPRESS_UNBALANCED) == ["HP189: Dr 10.70 Cr 0.00"]
    monkeypatch.setattr(W, "apply", real)
    assert W.NOTE_EXPRESS_UNBALANCED not in _write_one(folder, "RR2").notes


def test_a_voucher_our_write_completes_is_not_reported(tmp_path, monkeypatch):
    """自动补齐补上 Express 丢的那一行（本批追加的就是那张凭证的行）：补平了，写后核对不该报它不平（code review 12-04）。"""
    folder = _journal(tmp_path)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    assert W.NOTE_EXPRESS_UNBALANCED not in _write_one(folder, "RR1").notes
    _express_saves(folder, "IV160", 10.7)   # Express 存的 IV160 只有借方（贷方那行丢了）
    rec = W.Recorder(folder)
    rec.append("GLJNLIT", {"VOUCHER": "IV160", "TRNTYP": "1", "AMOUNT": 10.7})   # 补上丢的贷方
    assert W.NOTE_EXPRESS_UNBALANCED not in W.commit(rec).notes


def test_a_voucher_express_saved_after_our_check_is_reported_by_the_next_write(tmp_path, monkeypatch):
    """核对窗口之后 Express 才存的不平凭证：下一张 CC 单从上次读到的行接着看，报出来。"""
    folder = _journal(tmp_path)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    assert W.NOTE_EXPRESS_UNBALANCED not in _write_one(folder, "RR1").notes
    _express_saves(folder, "HP190", 10.7)   # 两张 CC 单之间
    assert _write_one(folder, "RR2").notes.get(W.NOTE_EXPRESS_UNBALANCED) == ["HP190: Dr 10.70 Cr 0.00"]


# ── 写入时段内别人存的单分录整张缺了（12-04 两台实测：HS0000065 / 66 锁 GLJNLIT 索引 / 表头时 Express 静默丢整张单的分录；
#    HS0000069 / 74 锁 STCRD 索引时 Express 报 -120，只留 ARTRN 单头）──────────────────────────────────────────────


def _heads_book(tmp_path):
    folder = _journal(tmp_path)
    for name, spec, rows in (
            ("GLJNL", "VOUCHER C(12); CREBY C(8)", [{"VOUCHER": "HS0000063", "CREBY": "BIT9"}]),
            ("ARTRN", "DOCNUM C(12); NETAMT N(14,2); VATAMT N(14,2)", [{"DOCNUM": "HS0000063", "NETAMT": 10.7, "VATAMT": 0.7}]),
            ("ISVAT", "DOCNUM C(12); VAT01 N(14,2)", [{"DOCNUM": "HS0000063", "VAT01": 0.7}])):
        t = dbf.Table(str(folder / f"{name}.DBF"), spec, dbf_type="vfp", codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        for row in rows:
            t.append(row)
        t.close()
    x = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    x.open(dbf.READ_WRITE)
    x.append({"VOUCHER": "HS0000063", "TRNTYP": "0", "AMOUNT": 10.7})
    x.append({"VOUCHER": "HS0000063", "TRNTYP": "1", "AMOUNT": 10.7})
    x.close()
    return folder


def _add(folder, name, row, deleted=False):
    t = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append(row)
    if deleted:
        dbf.delete(t[-1])
    t.close()


def test_a_voucher_head_without_lines_and_lines_without_head_are_reported_once(tmp_path, monkeypatch):
    folder = _heads_book(tmp_path)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    real = W.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "ARTRN", {"DOCNUM": "HS0000065", "NETAMT": 10.7})     # 锁 GLJNLIT 索引时存的：头写两次删一次、分录全丢
        _add(folder, "GLJNL", {"VOUCHER": "HS0000065", "CREBY": "BIT9"}, deleted=True)
        _add(folder, "GLJNL", {"VOUCHER": "HS0000065", "CREBY": "BIT9"})
        _add(folder, "ARTRN", {"DOCNUM": "HS0000069", "NETAMT": 0})        # -120 留下的半张单：只有单头
        _add(folder, "ARTRN", {"DOCNUM": "SO0000001", "NETAMT": 5})        # 这本账套不过账的单（GLJNL 里没有 SO 凭证）：不报
        _add(folder, "GLJNL", {"VOUCHER": "HS0000067", "CREBY": "BIT9"})   # 完整的一张：不报
        _add(folder, "ARTRN", {"DOCNUM": "HS0000067", "NETAMT": 10.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000067", "TRNTYP": "0", "AMOUNT": 10.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000067", "TRNTYP": "1", "AMOUNT": 10.7})
        _add(folder, "ISVAT", {"DOCNUM": "HS0000067", "VAT01": 0.7})
        _add(folder, "ARTRN", {"DOCNUM": "HS0000075", "NETAMT": 10.7, "VATAMT": 0.7})   # 锁 GLJNL 表头：分录在、凭证头丢
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000075", "TRNTYP": "0", "AMOUNT": 10.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000075", "TRNTYP": "1", "AMOUNT": 10.7})
        _add(folder, "ISVAT", {"DOCNUM": "HS0000075", "VAT01": 0.7})
        _add(folder, "GLJNL", {"VOUCHER": "HS0000076", "CREBY": "BIT9"})   # 锁 ISVAT 索引：税行丢
        _add(folder, "ARTRN", {"DOCNUM": "HS0000076", "NETAMT": 10.7, "VATAMT": 0.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000076", "TRNTYP": "0", "AMOUNT": 10.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000076", "TRNTYP": "1", "AMOUNT": 10.7})
        return applied

    monkeypatch.setattr(W, "apply", express_saves_meanwhile)
    applied = _write_one(folder, "RR1")
    # HS0000069（只剩 ARTRN 单头）、SO（不过账）、HS0000076（只丢税行）不是头与分录对不上，不报：推断类在真账套上误报
    assert applied.notes.get(W.NOTE_EXPRESS_NO_LINES) == ["HS0000065: no lines", "HS0000075: no head"]
    assert W.NOTE_EXPRESS_UNBALANCED not in applied.notes
    monkeypatch.setattr(W, "apply", real)
    assert W.NOTE_EXPRESS_NO_LINES not in _write_one(folder, "RR2").notes   # 同一张只报一次


def test_express_saving_its_lines_a_moment_later_is_not_reported(tmp_path, monkeypatch):
    """读在 Express 存到一半：先有凭证头、分录还没落；等一下再看一次就齐了，不报。"""
    folder = _heads_book(tmp_path)
    real = W.apply

    def express_saves_head(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "GLJNL", {"VOUCHER": "HS0000070", "CREBY": "BIT9"})
        _add(folder, "ARTRN", {"DOCNUM": "HS0000070", "NETAMT": 10.7})
        return applied

    def lines_land(seconds):
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000070", "TRNTYP": "0", "AMOUNT": 10.7})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000070", "TRNTYP": "1", "AMOUNT": 10.7})

    monkeypatch.setattr(W, "apply", express_saves_head)
    monkeypatch.setattr(W.time, "sleep", lines_land)
    assert W.NOTE_EXPRESS_NO_LINES not in _write_one(folder, "RR1").notes


def test_a_voucher_across_the_window_start_is_completed_by_row_number(tmp_path, monkeypatch):
    """凭证跨过起点：起点前的分录按行号回看取全（不经索引），平的不报。"""
    folder = _journal(tmp_path)
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    _add(folder, "GLJNLIT", {"VOUCHER": "HP191", "TRNTYP": "0", "AMOUNT": 10.7})   # 起点之前落的借方
    real = W.apply

    def credit_lands_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "GLJNLIT", {"VOUCHER": "HP191", "TRNTYP": "1", "AMOUNT": 10.7})
        return applied

    monkeypatch.setattr(W, "apply", credit_lands_meanwhile)
    assert W.NOTE_EXPRESS_UNBALANCED not in _write_one(folder, "RR1").notes


def test_own_and_tail_reads_only_rows_appended_since_the_write_began(tmp_path):
    folder = _journal(tmp_path)
    _add(folder, "GLJNLIT", {"VOUCHER": "RR1", "TRNTYP": "0", "AMOUNT": 3})   # 动手前就有的同号行：不读（写前判重管）
    seen = {}

    def verify(applied):
        t = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            seen["rows"] = [(r.VOUCHER.strip(), r.TRNTYP.strip()) for r in W.own_and_tail(t, "GLJNLIT", "VOUCHER", "RR1")]
        finally:
            t.close()

    rec = W.Recorder(folder)
    rec.append("GLJNLIT", {"VOUCHER": "RR1", "TRNTYP": "0", "AMOUNT": 1})
    rec.append("GLJNLIT", {"VOUCHER": "RR1", "TRNTYP": "1", "AMOUNT": 1})
    W.commit(rec, verify=verify)
    assert seen["rows"] == [("RR1", "0"), ("RR1", "1")]
    t = dbf.Table(str(folder / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        assert W.own_and_tail(t, "GLJNLIT", "VOUCHER", "RR1") is None   # 不在读回期间
    finally:
        t.close()


def test_old_voucher_heads_before_the_window_are_not_reported_and_a_quiet_book_reads_nothing(tmp_path, monkeypatch):
    """提速验收 12-04：复制出的大账套尾部是旧凭证头、分录远在回看段外，不能报「no lines」；别人这段时间没存任何行就不读表。"""
    folder = _heads_book(tmp_path)
    _add(folder, "GLJNL", {"VOUCHER": "Z00000481700", "CREBY": "OLD"})   # 起点之前就有、分录不在 GLJNLIT 尾部
    monkeypatch.setattr(W.time, "sleep", lambda s: pytest.fail("no recheck expected"))
    from companion import docno

    real_mark = docno.mark
    marked = []
    monkeypatch.setattr(docno, "mark", lambda *a, **k: marked.append(a[2]) or real_mark(*a, **k))
    applied = _write_one(folder, "RR1")   # 别人这段时间没存任何行：缺分录检查不开表
    assert W.NOTE_EXPRESS_NO_LINES not in applied.notes and "missing" not in marked
    real = W.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "GLJNL", {"VOUCHER": "HS0000090", "CREBY": "BIT9"})   # 有人存了一张完整的：要读，但旧凭证头不报
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000090", "TRNTYP": "0", "AMOUNT": 1})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000090", "TRNTYP": "1", "AMOUNT": 1})
        return applied

    monkeypatch.setattr(W, "apply", express_saves_meanwhile)
    applied = _write_one(folder, "RR2")
    assert W.NOTE_EXPRESS_NO_LINES not in applied.notes and "missing" in marked


def test_an_old_document_express_edited_is_settled_by_the_index_not_reported(tmp_path, monkeypatch):
    """真账套 TEST RR0000110：Express 改旧单把一行分录追加在 745 行之后；回看 300 行取不全，按索引裁定后是平的，不报。"""
    from companion import cdx_lookup

    folder = _journal(tmp_path)
    _add(folder, "GLJNLIT", {"VOUCHER": "RR110", "TRNTYP": "0", "AMOUNT": 40})
    _add(folder, "GLJNLIT", {"VOUCHER": "RR110", "TRNTYP": "1", "AMOUNT": 42.8})
    for i in range(W.VOUCHER_BACK + 5):
        _add(folder, "GLJNLIT", {"VOUCHER": f"F{i}", "TRNTYP": "0" if i % 2 else "1", "AMOUNT": 1})
        _add(folder, "GLJNLIT", {"VOUCHER": f"F{i}", "TRNTYP": "1" if i % 2 else "0", "AMOUNT": 1})
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    asked = []

    def find_many(account_dir, table, field, values, **kw):
        asked.append((table, tuple(values)))
        return {v: [2, 3, W.row_count(folder, "GLJNLIT")] for v in values}   # 2、3 行在回看段外，最后一行是新追加的税行

    monkeypatch.setattr(cdx_lookup, "find_many", find_many)
    real = W.apply

    def express_edits_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "GLJNLIT", {"VOUCHER": "RR110", "TRNTYP": "0", "AMOUNT": 2.8})
        return applied

    monkeypatch.setattr(W, "apply", express_edits_meanwhile)
    applied = _write_one(folder, "RR1")
    assert W.NOTE_EXPRESS_UNBALANCED not in applied.notes and ("GLJNLIT", ("RR110",)) in asked


def test_lines_whose_head_is_far_back_are_settled_by_the_head_index(tmp_path, monkeypatch):
    from companion import cdx_lookup

    folder = _heads_book(tmp_path)
    for i in range(W.HEAD_BACK + 5):
        _add(folder, "GLJNL", {"VOUCHER": f"H{i}", "CREBY": "X"})
    monkeypatch.setattr(W.time, "sleep", lambda s: None)
    monkeypatch.setattr(cdx_lookup, "find_many", lambda account_dir, table, field, values, **kw: {v: [1] for v in values}
                        if table == "GLJNL" else None)   # 第 1 行就是 HS0000063 的头
    real = W.apply

    def express_adds_lines_to_an_old_voucher(account_dir, ops):
        applied = real(account_dir, ops)
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000063", "TRNTYP": "0", "AMOUNT": 1})
        _add(folder, "GLJNLIT", {"VOUCHER": "HS0000063", "TRNTYP": "1", "AMOUNT": 1})
        return applied

    monkeypatch.setattr(W, "apply", express_adds_lines_to_an_old_voucher)
    assert W.NOTE_EXPRESS_NO_LINES not in _write_one(folder, "RR1").notes
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)   # 用不了索引：往前读到 HEAD_DEEP 行，照样找到头
    monkeypatch.setattr(W, "apply", express_adds_lines_to_an_old_voucher)
    assert W.NOTE_EXPRESS_NO_LINES not in _write_one(folder, "RR2").notes



def test_a_written_document_stands_when_scheduling_the_repair_fails(book, monkeypatch):
    """code review 1204 第 9 条：写成、丢掉撤销日志之后排补齐出错（落盘清单坏了 / 起不了线程）只记日志，不把写成的单报成失败。"""
    from companion import express_repair

    def broken(*_a, **_k):
        raise ValueError("pending file")

    monkeypatch.setattr(express_repair, "schedule", broken)
    monkeypatch.setattr(W, "express_missing", broken)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE1"})
    applied = W.commit(rec)
    assert applied.appended and [row["DOCNUM"].strip() for _d, row in _rows(book)][-1] == "RE1"


def test_a_repair_window_that_cannot_be_read_does_not_stop_the_write(book, monkeypatch):
    from companion import express_repair

    calls = []
    monkeypatch.setattr(express_repair, "window", lambda account_dir: 1 / 0)
    monkeypatch.setattr(express_repair, "schedule", lambda *a, **k: calls.append(a))
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE2"})
    assert W.commit(rec).appended and calls and calls[0][1] == {}


# ---------------- A层接手6：撞上 / 读回不符且已撤干净，也排补齐 ----------------

def _schedule_spy(monkeypatch):
    from companion import express_repair

    calls = []
    monkeypatch.setattr(express_repair, "window", lambda account_dir: {"GLJNLIT": 5})
    monkeypatch.setattr(express_repair, "schedule", lambda *a, **k: calls.append(a))
    return calls


def test_a_write_that_collided_and_was_undone_still_schedules_a_repair(book, monkeypatch):
    """碰撞 D5：两台的第一张反复撞上、11 分钟没写成，这段时间 Express 丢的行没人看。撤干净的尝试也按写前起点排一轮（我们的行已删）。"""
    calls = _schedule_spy(monkeypatch)

    def collide(account_dir, ops):
        raise W.Conflict("STMAS:1:MREMBAL")

    monkeypatch.setattr(W, "apply", collide)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE3"})
    with pytest.raises(W.Conflict):
        W.commit(rec)
    assert calls == [(book, {"GLJNLIT": 5}, {})]


def test_a_write_whose_undo_did_not_finish_schedules_no_repair(book, monkeypatch):
    """没撤干净：自己留下的半张不能当成别人丢的行去补。"""
    calls = _schedule_spy(monkeypatch)

    def half(account_dir, ops):
        raise W.ApplyError("conflict index busy GLJNLIT, undo failed", undone=False)

    monkeypatch.setattr(W, "apply", half)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE4"})
    with pytest.raises(W.ApplyError):
        W.commit(rec)
    assert calls == []


@pytest.mark.parametrize("undone", [True, False])
def test_a_readback_failure_schedules_a_repair_only_when_undone(book, monkeypatch, undone):
    calls = _schedule_spy(monkeypatch)
    monkeypatch.setattr(W.Applied, "rollback", lambda self: undone)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE5"})

    def readback(applied):
        raise ValueError("readback mismatch")

    with pytest.raises(ValueError):
        W.commit(rec, verify=readback)
    assert calls == ([(book, {"GLJNLIT": 5}, {})] if undone else [])
