# -*- coding: utf-8 -*-
"""本机 Express 停在「重算结存」画面时 CC 不开账套文件（D-145，12-27）：Express 按下后逐张独占，那一刻有人开着就崩。
读取层（``dbf_schema.Table`` / ``open_raw``）抛真独占时的同一种错，写前探测把要写的表全报成被独占（走现有「等账套」）。"""
from __future__ import annotations

import dbf
import pytest

from companion import account_lock, dbf_schema as S, express_busy

RECALC = "Express Accounting - คำนวณยอดสะสม/คงเหลือ/ลงบัญชีสินค้า"   # 12-27 测试机 2 按键日志实录


@pytest.fixture
def screen(monkeypatch):
    titles = []
    monkeypatch.setattr(express_busy, "PROBE", lambda: list(titles))
    return titles


@pytest.fixture
def real_book(tmp_path, monkeypatch):
    """临时目录里的表当真账套文件（读取层本来不拦本机临时副本）。"""
    t = dbf.Table(str(tmp_path / "STCRD.DBF"), "DOCNUM C(12)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"DOCNUM": "HS0000001"})
    t.close()
    monkeypatch.setattr(S, "_local_copy", lambda filename: False)
    return tmp_path


def test_the_recorded_title_is_recognised_and_other_screens_are_not(screen):
    assert not express_busy.showing()
    screen.append("Express Accounting - บันทึกขายสด")
    assert not express_busy.showing()
    screen.append(RECALC)
    assert express_busy.showing()


@pytest.mark.parametrize("title, held", [   # 12-28 测试机 2 实录（弹窗自己的标题，主窗口此时只叫 Express Accounting）
    ("ระบบจัดการแฟ้มข้อมูล", True),                                        # 重排索引
    ("ปิดประมวลผลสิ้นปี", True),                                             # 年结
    ("นำข้อมูลสำรองมาใช้", True),                                             # 恢复备份
    ("สำรองข้อมูล", False),                                                  # 备份：只读账套
    ("คำนวณยอดสั่งซื้อ/สั่งขาย ใหม่", False),                                  # 重算订购 / 待售量：执行时仍是共享打开
    ("Express Accounting - คำนวณยอดเปลี่ยนแปลง", False),                      # 总账重算变动额：同上
    ("Express Accounting - กำหนดรอบบัญชี", False),
])
def test_other_screens_recorded_on_the_device_hold_the_book_or_do_not(screen, title, held):
    screen.append(title)
    assert express_busy.showing() is held


def test_a_failing_look_at_the_windows_does_not_stop_reads_and_writes(monkeypatch):
    monkeypatch.setattr(express_busy, "PROBE", lambda: 1 / 0)
    assert not express_busy.showing()


def test_no_table_is_built_opened_or_read_raw_while_the_screen_is_up(screen, real_book, monkeypatch):
    built = []
    plain = dbf.Table
    monkeypatch.setattr(S.dbf, "Table", lambda *a, **k: built.append(a) or plain(*a, **k))
    table = S.Table(str(real_book / "STCRD.DBF"), codepage=S.CODEPAGE)     # 画面没开：照常
    screen.append(RECALC)
    with pytest.raises(PermissionError) as refused:
        table.open(dbf.READ_ONLY)                                           # 表对象建好之后画面才开：打开时也看
    assert refused.value.errno == 13
    with pytest.raises(PermissionError):
        S.Table(str(real_book / "STCRD.DBF"), codepage=S.CODEPAGE)
    with pytest.raises(PermissionError):
        S.open_raw(real_book / "STCRD.DBF")
    assert len(built) == 1
    screen.clear()
    table.open(dbf.READ_ONLY)                                               # 画面关了自己恢复
    assert len(table) == 1
    table.close()


def test_local_copies_in_the_temp_folder_are_still_read(screen, tmp_path):
    t = dbf.Table(str(tmp_path / "COPY.DBF"), "DOCNUM C(12)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.close()
    screen.append(RECALC)
    copy = S.Table(str(tmp_path / "COPY.DBF"), codepage=S.CODEPAGE)
    copy.open(dbf.READ_ONLY)
    copy.close()
    S.open_raw(tmp_path / "COPY.DBF").close()


def test_the_probe_before_a_write_reports_every_table_held_without_touching_a_file(screen, tmp_path, monkeypatch):
    def no_listing(folder):
        raise OSError("the folder must not be listed")

    monkeypatch.setattr(account_lock, "_files", no_listing)                 # 连目录都不列
    assert account_lock.exclusive_tables(tmp_path, ["stcrd", "GLJNL", "STCRD"]) == []   # 没画面：列目录出错照旧不算
    screen.append(RECALC)
    assert account_lock.exclusive_tables(tmp_path, ["stcrd", "GLJNL", "STCRD"]) == ["STCRD", "GLJNL"]


def test_a_write_is_told_to_wait_for_the_book(screen, tmp_path):
    from companion import shared_write as W

    screen.append(RECALC)
    rec = W.Recorder(tmp_path)
    rec.append("STCRD", {"DOCNUM": "HS0000002"})
    with pytest.raises(W.Busy) as busy:
        W.commit(rec)
    assert busy.value.tables == ("STCRD",)


def test_a_read_refused_once_keeps_the_write_from_landing_even_after_the_screen_closed(screen, real_book):
    """读表出错被吞成缺省值的地方不少（科目、日记账、部门）：这件事里被拦过一次，画面刚关也不落笔，等下一次整张重来。"""
    from companion import shared_write as W

    express_busy.forgive()
    screen.append(RECALC)
    with pytest.raises(PermissionError):
        S.Table(str(real_book / "STCRD.DBF"), codepage=S.CODEPAGE)
    screen.clear()
    assert express_busy.refused()
    rec = W.Recorder(real_book)
    rec.append("STCRD", {"DOCNUM": "HS0000003"})
    with pytest.raises(W.Busy):
        W.commit(rec)
    express_busy.forgive()                                                  # 下一件事从头算
    assert not express_busy.refused() and account_lock.exclusive_tables(real_book, ["STCRD"]) == []


def test_a_task_is_put_back_to_wait_before_anything_of_the_book_is_read(screen, monkeypatch):
    from types import SimpleNamespace

    from companion import worker

    acks = []
    qc = SimpleNamespace(ack_failure=lambda task_id, detail, **k: acks.append((task_id, detail, k)))
    monkeypatch.setattr(worker, "_note_failed", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_held_waits", {})
    monkeypatch.setattr(worker, "_held_tables", {})
    task = SimpleNamespace(id="t1")
    cfg = SimpleNamespace(ui_lang="th")
    assert worker._yield_to_recalc(cfg, qc, task, {"direction": "sales"}) is None and acks == []
    screen.append(RECALC)
    assert worker._yield_to_recalc(cfg, qc, task, {"direction": "sales"}) == "waiting_lock"
    assert acks[0][2]["outcome"] == "waiting_lock" and acks[0][2]["error_code"] == "ACCOUNT_BUSY_LOCKED"
    assert worker._held_tables["t1"] == worker._tables_of({"direction": "sales"}, "sales")


def test_the_leftover_undo_at_start_is_put_off_while_the_screen_is_up_and_done_before_the_next_document(screen, monkeypatch):
    from companion import shared_write as W

    ran = []
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    monkeypatch.setattr(W, "_deferred", False)
    monkeypatch.setattr(W, "unresolved_leftovers", lambda: ["pearnly-apply-1 X: account busy"])
    monkeypatch.setattr(W, "_recover", lambda min_age: ran.append(min_age) or ["X: undone=True"])
    screen.append(RECALC)
    assert W.recover_leftovers() == [] and ran == [] and W.recover_deferred()
    assert W.before_update() != "" and ran == []                             # 更新前那一次也不去开
    screen.clear()
    assert W.recover_leftovers(min_age=0.0) == ["X: undone=True"] and ran == [0.0] and not W.recover_deferred()


def test_reading_back_a_document_already_written_is_not_refused(screen, real_book):
    """已经写进账套、正在读回核对时人打开了重算画面：读回照做完。让开的话写好的单要撤掉，撤回又要开表写一遍。"""
    from companion import shared_write as W

    seen = []

    def readback(applied):
        screen.append(RECALC)                                               # 写完、读回之前画面开了
        table = S.Table(str(real_book / "STCRD.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_ONLY)
        seen.append(len(table))
        table.close()

    rec = W.Recorder(real_book)
    rec.append("STCRD", {"DOCNUM": "HS0000009"})
    applied = W.commit(rec, verify=readback)
    assert seen == [2] and len(applied.appended) == 1 and not express_busy.refused()
    with pytest.raises(PermissionError):                                    # 读回之外照拦
        S.Table(str(real_book / "STCRD.DBF"), codepage=S.CODEPAGE)


def _written_then_held(screen, book, monkeypatch, *, closes_after, right=True):
    """写一行进去，读回那一刻人在 Express 里按下重算：读不到。``closes_after`` 秒后放开；``right`` 放开后读回对不对。"""
    from companion import shared_write as W

    waited, looks = [0], []
    monkeypatch.setattr(W.time, "sleep", lambda seconds: (waited.__setitem__(0, waited[0] + seconds), screen.clear() if waited[0] >= closes_after else None))
    monkeypatch.setattr(W.time, "monotonic", lambda: float(waited[0]))

    def verify(applied):
        looks.append(waited[0])
        if len(looks) == 1:
            screen.append(RECALC)
        if screen or not right:
            raise ValueError("the document cannot be found by its index")

    rec = W.Recorder(book)
    rec.append("STCRD", {"DOCNUM": "HS0000004"})
    return W, rec, verify, looks


def _live(book):
    table = dbf.Table(str(book / "STCRD.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [row.DOCNUM.strip() for row in table if not dbf.is_deleted(row)]
    finally:
        table.close()


def test_a_finished_write_is_read_back_again_once_express_lets_go_instead_of_being_undone(screen, real_book, monkeypatch):
    """12-28 真机：刚写完人就按了重算，读回查不到就去撤，撤到一半也被挡住，账套里剩半张单。拿掉就红。"""
    W, rec, verify, looks = _written_then_held(screen, real_book, monkeypatch, closes_after=5)
    W.commit(rec, verify=verify)
    assert looks == [0, 6] and _live(real_book) == ["HS0000001", "HS0000004"]   # 连着两次没被占才算放开
    assert not W.take_unread()


def test_a_write_that_is_wrong_is_still_undone_after_express_lets_go(screen, real_book, monkeypatch):
    W, rec, verify, _looks = _written_then_held(screen, real_book, monkeypatch, closes_after=5, right=False)
    with pytest.raises(ValueError) as failed:
        W.commit(rec, verify=verify)
    assert failed.value.undone is True and _live(real_book) == ["HS0000001"]


def test_a_write_express_keeps_held_stands_and_is_handed_to_a_person(screen, real_book, monkeypatch):
    """等满还没放开：单作数、核对留着放开后补做；不留撤销日志，否则下次启动会把人已经看到的单悄悄撤掉（独立审查 12-28）。"""
    W, rec, verify, looks = _written_then_held(screen, real_book, monkeypatch, closes_after=10 ** 6)
    applied = W.commit(rec, verify=verify)
    assert looks == [0] and _live(real_book) == ["HS0000001", "HS0000004"]
    assert W.take_unread() and not W.take_unread() and applied._undo is None


def test_express_taking_the_tables_a_second_time_is_waited_out_too(screen, real_book, monkeypatch):
    W, rec, verify, looks = _written_then_held(screen, real_book, monkeypatch, closes_after=5)
    again = []

    def twice(applied):
        verify(applied)
        if not again:
            again.append(1)
            screen.append(RECALC)
            raise ValueError("held once more")

    W.commit(rec, verify=twice)
    assert len(looks) == 3 and _live(real_book) == ["HS0000001", "HS0000004"]


def test_a_number_taken_by_someone_else_is_not_left_standing(screen, real_book, monkeypatch):
    W, rec, verify, _looks = _written_then_held(screen, real_book, monkeypatch, closes_after=5)

    def taken(applied):
        try:
            verify(applied)
        except ValueError as error:
            raise W.Conflict(str(error)) from error
        raise W.Conflict("the number is used twice")

    with pytest.raises(W.Conflict):
        W.commit(rec, verify=taken)
    assert _live(real_book) == ["HS0000001"]


def test_figures_express_recalculated_after_us_are_not_our_mistake(screen, real_book, monkeypatch):
    """放开后结存、批次与我们写的不同：它重算过，以它的为准，不撤；没被占过的照旧算不对。"""
    from companion import shared_write as W, stock_location as L

    waited = [0]
    monkeypatch.setattr(W.time, "sleep", lambda seconds: (waited.__setitem__(0, waited[0] + seconds), screen.clear()))
    monkeypatch.setattr(W.time, "monotonic", lambda: float(waited[0]))
    t = dbf.Table(str(real_book / "STLOC.DBF"), "STKCOD C(20); LOCCOD C(4); LOCBAL N(14,2)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"STKCOD": "A", "LOCCOD": "01", "LOCBAL": 7.0})
    t.close()

    def verify(_applied, seen=[0]):
        seen[0] += 1
        if held and seen[0] == 1:
            screen.append(RECALC)
            raise ValueError("held")
        L.verify(real_book, {("A", "01"): {"LOCBAL": 9.0}})

    for held in (True, False):
        rec = W.Recorder(real_book)
        rec.append("STCRD", {"DOCNUM": f"HS000001{int(held)}"})
        if held:
            W.commit(rec, verify=verify)
        else:
            with pytest.raises(L.LocationVerifyError):
                W.commit(rec, verify=lambda a: L.verify(real_book, {("A", "01"): {"LOCBAL": 9.0}}))
    assert _live(real_book) == ["HS0000001", "HS0000011"]


def test_a_write_cut_off_half_way_by_express_is_undone_to_the_end_once_it_lets_go(real_book, monkeypatch, tmp_path):
    from companion import shared_write as W

    settled = []
    folder = tmp_path / "pearnly-apply-x"
    folder.mkdir()

    def cut(_dir, _ops):
        error = W.ApplyError("STCRD is held", undone=False)
        error.folder = folder
        W._kept.add(str(folder))
        raise error

    monkeypatch.setattr(W, "apply", cut)
    monkeypatch.setattr(W.time, "sleep", lambda _s: None)
    monkeypatch.setattr(W, "_settle", lambda where, book: settled.append((where, str(where) in W._kept)) or "")
    rec = W.Recorder(real_book)
    rec.append("STCRD", {"DOCNUM": "HS0000005"})
    with pytest.raises(W.ApplyError) as failed:
        W.commit(rec)
    assert failed.value.undone is True and settled == [(folder, False)]


def test_a_table_let_go_just_before_the_probe_is_still_waited_out(screen, real_book, monkeypatch):
    """别的电脑逐张重算：读回撞上那张、探的时候刚放开。打不开表的错不当成读回不对去撤（独立复审 12-28）。"""
    W, rec, _verify, _looks = _written_then_held(screen, real_book, monkeypatch, closes_after=5)
    reads = []

    def verify(applied):
        reads.append(1)
        if len(reads) <= 3:
            raise dbf.DbfError("unable to open: [Errno 13] Permission denied: 'STCRD.DBF'")

    W.commit(rec, verify=verify)
    assert len(reads) == 4 and not W.take_unread() and _live(real_book) == ["HS0000001", "HS0000004"]


def test_a_code_express_created_at_the_same_moment_is_never_taken_as_written(screen, real_book, monkeypatch):
    from companion.master_create import CodeTakenMeanwhile

    W, rec, _verify, _looks = _written_then_held(screen, real_book, monkeypatch, closes_after=10 ** 6)

    def verify(applied):
        screen.append(RECALC)
        raise CodeTakenMeanwhile("ARMAS", "C001", [1, 2])

    with pytest.raises(CodeTakenMeanwhile) as failed:
        W.commit(rec, verify=verify)
    # 不当成「写进去了、等着核」；这里画面一直开着撤不动，如实回没撤干净（放开了就撤，见上面几条）
    assert not W.take_unread() and failed.value.undone is False


def test_an_unread_document_is_read_as_soon_as_the_screen_is_closed(screen, real_book, monkeypatch):
    """画面开着时读表被拦过：关了就能补核，不再按「刚被拦过」当占着等两分钟（12-28 真机）。"""
    W, rec, _verify, _looks = _written_then_held(screen, real_book, monkeypatch, closes_after=10 ** 6)

    def verify(applied):
        if not screen and not verify.once:
            verify.once = True
            screen.append(RECALC)
        if screen:
            raise ValueError("not found")

    verify.once = False
    W.commit(rec, verify=verify)
    checks = W.take_unread()
    assert W.read_unread(real_book, checks) is False
    with pytest.raises(PermissionError):   # 开着时别处读表被拦一次
        express_busy.refuse(real_book / "STCRD.DBF")
    screen.clear()
    assert express_busy.refused() and W.read_unread(real_book, checks) is True
