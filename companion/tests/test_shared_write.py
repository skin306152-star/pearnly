# -*- coding: utf-8 -*-
"""共享增量写（shared_write，12-03 NLT #1 / #4）：操作清单的编码、runner 输出的解析与超时撤回、Python 执行（开发 / 测试）的同一套语义。

runner（Harbour，Windows）本身在测试机上验；这里核 Python 一侧交给它的东西与收回的结果。"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import dbf
import pytest

from companion import cdx_reindex, dbf_schema as S, shared_write as W


@pytest.fixture
def book(tmp_path):
    folder = tmp_path / "BOOK"
    folder.mkdir()
    t = dbf.Table(str(folder / "ARTRN.DBF"), "DOCNUM C(12); NAME C(20); SEQIT C(3); AMOUNT N(12,2); DOCDAT D; FLAG L",
                  dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"DOCNUM": "IV1", "NAME": "ร้าน", "AMOUNT": 100.0, "DOCDAT": dt.date(2026, 11, 10)})
    t.append({"DOCNUM": "IV2", "AMOUNT": 50.0})
    t.close()
    return folder


def _rows(folder, name="ARTRN", live=True):
    t = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [(dbf.is_deleted(r), {f: r[f] for f in t.field_names}) for r in t if not (live and dbf.is_deleted(r))]
    finally:
        t.close()


# ---------------- 清单编码 ----------------


def test_the_plan_encodes_every_value_as_hex_in_the_tables_own_format(book):
    text = W.plan_text(book, [
        W.Append("ARTRN", {"DOCNUM": "RE1", "NAME": "ร้าน", "SEQIT": "2", "AMOUNT": Decimal("12.5"), "DOCDAT": dt.date(2026, 11, 10),
                           "FLAG": True, "MISSING": "x"}),
        W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0)}),
        W.Add("ARTRN", 2, {"AMOUNT": Decimal("-1.25")}),
    ])
    lines = text.splitlines()
    fields = dict(part.split("=") for part in lines[0].split("|")[2].split(";"))
    assert lines[0].startswith("A|ARTRN|") and "MISSING" not in fields          # 这张表没有的栏不写
    assert bytes.fromhex(fields["NAME"]) == "ร้าน".encode(S.CODEPAGE)              # 泰文按 cp874 字节
    assert bytes.fromhex(fields["SEQIT"]) == b"  2"                               # 行号类字段照原生右对齐
    assert bytes.fromhex(fields["AMOUNT"]) == b"12.50"                            # 按这一栏的小数位
    assert bytes.fromhex(fields["DOCDAT"]) == b"20261110" and bytes.fromhex(fields["FLAG"]) == b"T"
    assert lines[1] == f"S|ARTRN|1|AMOUNT={b'100.00'.hex().upper()}>{b'90.00'.hex().upper()}"
    assert lines[2] == f"D|ARTRN|2|AMOUNT={b'-1.25'.hex().upper()}"


def test_a_table_is_opened_once_for_the_plan_however_many_rows_change(book, monkeypatch):
    """一张单改几千行旧单，写入清单要用到的表结构每张表只开一次：逐行开表在网络盘上每次几十毫秒，旁边有人锁着表头还会开不了、整单写不成
    （12-31 服务器测试账套，1,494 处开了 1,494 次）。"""
    opened, real = [], W._structure
    monkeypatch.setattr(W, "_structure", lambda where, table: opened.append(table) or real(where, table))
    ops = [op for n in range(40) for op in (W.Swap("ARTRN", 1 + n % 2, {"AMOUNT": (1.0, float(n))}), W.Append("ARTRN", {"DOCNUM": f"X{n}"}), W.Add("ARTRN", 1, {"AMOUNT": 1}))]
    assert len(W.plan_text(book, ops).splitlines()) == len(ops)
    assert opened == ["ARTRN"]


def test_text_is_stripped_like_the_dbf_library_writes_it(book):
    # 摘要按单据簿 JNLEXP 拼出、客户没有名字时末尾留一个不换行空格：dbf 库写字符栏先 strip()，共享写同样去掉（T7 / T8 / T9ASIAR 回归）
    text = W.plan_text(book, [W.Append("ARTRN", {"NAME": "ร้าน\xa0", "DOCNUM": "  RE1 "})])
    fields = dict(part.split("=") for part in text.splitlines()[0].split("|")[2].split(";"))
    assert bytes.fromhex(fields["NAME"]) == "ร้าน".encode(S.CODEPAGE) and bytes.fromhex(fields["DOCNUM"]) == b"RE1"


def test_a_lot_without_a_date_keeps_its_leading_blanks(book):
    # 批号 = 日期 8 位 + 类别 + 单号 12 位 + 行号：那一批没有日期时原生以 8 个空格打头（12-31 真账副本 200 行单：去掉空格后读回对不上，整单撤回）
    lot = " " * 8 + "1" + " " * 14 + "1"
    t = dbf.Table(str(book / "STLOC.DBF"), "STKCOD C(20); MLOTNUM C(24)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"STKCOD": "A"})
    t.close()
    lines = W.plan_text(book, [W.Swap("STLOC", 1, {"MLOTNUM": (lot, lot)}), W.Append("STLOC", {"STKCOD": " B ", "MLOTNUM": lot + "  "})]).splitlines()
    old, new = lines[0].split("MLOTNUM=")[1].split(">")
    fields = dict(part.split("=") for part in lines[1].split("|")[2].split(";"))
    assert bytes.fromhex(old).decode() == bytes.fromhex(new).decode() == bytes.fromhex(fields["MLOTNUM"]).decode() == lot
    assert bytes.fromhex(fields["STKCOD"]) == b"B"   # 别的字符栏照旧去两头


def test_fields_made_of_positions_keep_their_leading_blanks(book):
    """科目余额的计算状态第几位就是第几期（空格 = 没算过），退货来源头 12 位是单号：去掉打头的空格整串就错位了。"""
    t = dbf.Table(str(book / "GLBAL.DBF"), "ACCNUM C(15); CALSTA C(24)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    t.append({"ACCNUM": "1"})
    t.close()
    old, new = W.plan_text(book, [W.Swap("GLBAL", 1, {"CALSTA": ("   1111", "   0111")})]).strip().split("CALSTA=")[1].split(">")
    assert (bytes.fromhex(old), bytes.fromhex(new)) == (b"   1111", b"   0111")
    assert {"MLOTNUM", "RDOCNUM", "CALSTA"} == set(S.LEADING_BLANK_FIELDS)


def test_a_lot_without_a_date_comes_back_from_below_zero_as_it_was():
    from companion import stock_chain

    lot = " " * 8 + "1" + " " * 14 + "1"
    assert stock_chain.unmark(stock_chain.mark(lot)) == (lot, True) and stock_chain.unmark(lot) == (lot, False)
    assert stock_chain.unmark("-02611132SR691113-017  1")[0].startswith("2026") and stock_chain.unmark("-/F") == ("B/F", True)


def test_a_swap_compares_the_old_value_as_read(book):
    text = W.plan_text(book, [W.Swap("ARTRN", 1, {"NAME": (" 01", "001")})])
    old, new = text.strip().split("NAME=")[1].split(">")
    assert bytes.fromhex(old) == b" 01" and bytes.fromhex(new) == b"001"


def test_a_plain_append_keeps_the_value_as_given(book):
    text = W.plan_text(book, [W.Append("ARTRN", {"SEQIT": "2"}, native=False)])
    assert bytes.fromhex(text.split("SEQIT=")[1].strip()) == b"2"


def test_tables_lists_each_table_once_in_order():
    ops = [W.Swap("ISRUN", 1, {}), W.Append("ARTRN", {}), W.Append("artrn", {}), W.Add("ARMAS", 3, {})]
    assert W.tables(ops) == ("ISRUN", "ARTRN", "ARMAS")


# ---------------- runner 的结果 ----------------


def test_the_runner_result_gives_where_each_row_went():
    ops = [W.Swap("ISRUN", 1, {}), W.Append("ARTRN", {}), W.Append("GLJNLIT", {})]
    result = W._result("applied_step=1\nappended=ARTRN:61\nappended=GLJNLIT:9\napplied=.T.\n", ops)
    assert result.appended == [("ARTRN", 61), ("GLJNLIT", 9)]


@pytest.mark.parametrize("text,kind,undone", [
    ("conflict=ISRUN:1:DOCNUM\nundone=.T.\n", W.Conflict, True),
    ("error=Lock timeout ARMAS:706\nundone=.T.\n", W.ApplyError, True),
    ("error=Open error\nundone=.F.\n", W.ApplyError, False),
    ("", W.ApplyError, False),
])
def test_a_failed_runner_run_says_whether_it_was_undone(text, kind, undone):
    with pytest.raises(kind) as caught:
        W._result(text, [W.Append("ARTRN", {})])
    if isinstance(caught.value, W.ApplyError):
        assert caught.value.undone is undone


def test_a_conflict_that_could_not_be_undone_is_not_a_plain_conflict():
    with pytest.raises(W.ApplyError) as caught:
        W._result("conflict=ISRUN:1:DOCNUM\nundone=.F.\n", [])
    assert caught.value.undone is False


class _FakeRunner:
    """假 runner：APPLY 按给定文字写输出，UNDO 写 undone。``late`` = 超过时限才自己结束（照样写完输出）。记下每次调用的动作。"""

    def __init__(self, apply_text="applied=.T.\n", late=False, undo_text="undone=.T.\n"):
        self.apply_text, self.late, self.undo_text, self.calls = apply_text, late, undo_text, []

    def __call__(self, cmd, action, folder=None):
        plan, undo, out = Path(cmd[3]), Path(cmd[4]), Path(cmd[6])
        assert cmd[1] == action
        self.calls.append((action, plan.read_text(encoding="ascii")))
        if action == "APPLY":
            undo.write_text("A|ARTRN|61\n", encoding="ascii")
            out.write_text(self.apply_text, encoding="ascii")
            return self.late
        out.write_text(self.undo_text, encoding="ascii")
        return False


@pytest.fixture(autouse=True)
def _temp_here(monkeypatch, tmp_path):
    """runner 的写入目录（没撤干净时会留着给下次启动）建在本测试的目录里，不落到本机真的位置：固定位置（A14 起）与旧的临时目录都指这里。"""
    monkeypatch.setattr(W.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(W, "WRITE_ROOT", tmp_path)


@pytest.fixture
def runner(monkeypatch, tmp_path):
    exe = tmp_path / "cdx_reindex_runner.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(cdx_reindex, "runner_path", lambda: exe)
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: True)

    def install(fake):
        monkeypatch.setattr(W, "_run_runner", fake)
        return fake

    return install


def test_the_runner_gets_the_plan_and_a_rollback_undoes_with_the_same_files(book, runner):
    fake = runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.appended == [("ARTRN", 3)]
    assert fake.calls[0][0] == "APPLY" and fake.calls[0][1].startswith("A|ARTRN|DOCNUM=")
    assert applied.rollback() is True
    assert [action for action, _plan in fake.calls] == ["APPLY", "UNDO"]
    assert applied.rollback() is True and len(fake.calls) == 2   # 只撤一次


def test_a_runner_past_the_time_limit_is_not_ended_and_its_own_result_stands(book, runner):
    # 12-04 主会话：到时限不结束 runner（可能落在写页面的半中间），记「结果待定」等它自己结束，按输出定结果
    fake = runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n", late=True))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.late is True and applied.appended == [("ARTRN", 3)]
    assert [action for action, _plan in fake.calls] == ["APPLY"]   # 没有因超时另撤一遍


def test_a_late_runner_that_met_a_conflict_is_a_plain_conflict(book, runner):
    fake = runner(_FakeRunner("conflict=header or index busy GLJNLIT\nundone=.T.\n", late=True))
    with pytest.raises(W.Conflict):
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert [action for action, _plan in fake.calls] == ["APPLY"]


def test_a_late_runner_that_said_nothing_is_undone_from_its_log(book, runner):
    fake = runner(_FakeRunner("", late=True))
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.timeout and caught.value.undone
    assert [action for action, _plan in fake.calls] == ["APPLY", "UNDO"]


def test_a_late_runner_whose_undo_fails_says_so(book, runner):
    runner(_FakeRunner("", late=True, undo_text="error=Open error\n"))
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.undone is False


class _Slow:
    """一直不结束的写入程序：``ends_at`` 秒结束（None = 不结束），``works_until`` 秒之前每看一次都有进展。钟是假的。"""

    pid, returncode = 4321, 0

    def __init__(self, monkeypatch, ends_at=None, works_until=0.0):
        self.now, self.ends_at, self.works_until, self.killed = 0.0, ends_at, works_until, False
        monkeypatch.setattr(W.subprocess, "Popen", lambda *a, **k: self)
        monkeypatch.setattr(W.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(W, "_io_count", lambda _proc: min(self.now, self.works_until))

    def wait(self, timeout=None):
        assert timeout   # 每次都有时限：取任务线程不会卡死在这里
        if self.ends_at is not None and self.now + timeout >= self.ends_at:
            self.now = max(self.now, self.ends_at)
            return 0
        self.now += timeout
        raise W.subprocess.TimeoutExpired("runner", timeout)

    def kill(self):
        self.killed = True

    terminate = kill


@pytest.mark.parametrize("seconds", [61, 151, 290, 3600])
def test_a_runner_that_goes_on_writing_is_waited_for_to_the_end(monkeypatch, seconds):
    """D-281：以前过了 150 秒就不等，写入程序随后自己写完，单先出现、CC 下次启动又撤掉。"""
    slow = _Slow(monkeypatch, ends_at=seconds, works_until=seconds)
    marked = []
    monkeypatch.setattr(W.watchdog, "WRITER", SimpleNamespace(mark=lambda hold_s=0: marked.append(slow.now)))
    assert W._run_runner(["runner", "APPLY"], "APPLY") is True
    assert slow.now == seconds and not slow.killed
    assert marked[0] <= W.APPLY_TIMEOUT_SECONDS and max(after - before for before, after in zip(marked, marked[1:])) <= 30   # 看门狗那边一直看得到它在写


def test_a_runner_inside_the_limit_is_not_called_late(monkeypatch):
    _Slow(monkeypatch, ends_at=59)
    assert W._run_runner(["runner", "APPLY"], "APPLY") is False


@pytest.mark.parametrize("works_until", [0, 200])
def test_a_runner_that_stops_moving_is_no_longer_waited_for_and_never_ended(monkeypatch, works_until):
    """真卡住的（网络盘断了回不来）不无限等：取任务线程会跟着卡住、还持着账套锁（code review 1204 第 6 条）。仍不结束它。"""
    slow = _Slow(monkeypatch, works_until=works_until)
    with pytest.raises(W.RunnerAbandoned):
        W._run_runner(["runner", "APPLY"], "APPLY")
    still = max(works_until, W.APPLY_TIMEOUT_SECONDS)
    assert still + W.RUNNER_STALL_SECONDS <= slow.now <= still + W.RUNNER_STALL_SECONDS + 2 * W.RUNNER_LOOK_SECONDS and not slow.killed


def test_before_an_update_the_screen_does_not_wait_for_a_long_undo(monkeypatch):
    """更新前收拾遗留在托盘界面线程里跑：写入程序还在撤也最多等 150 秒，界面不一直卡着；别的线程照常等到完。"""
    slow = _Slow(monkeypatch, ends_at=600, works_until=600)
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(W, "_yield_to_recalc", lambda: False)
    monkeypatch.setattr(W, "unresolved_leftovers", lambda: ["x: " + W.LEFTOVER_REASONS["runner_running"]])
    seen = []

    def recover(_age):
        with pytest.raises(W.RunnerAbandoned):
            W._run_runner(["runner", "UNDO"], "UNDO")
        seen.append(slow.now)

    monkeypatch.setattr(W, "_recover", recover)
    assert W.leftover_code(W.before_update()) == "runner_running"
    assert seen[0] <= W.RUNNER_SCREEN_SECONDS + W.RUNNER_LOOK_SECONDS and not slow.killed
    slow.now = 0.0
    assert W._run_runner(["runner", "UNDO"], "UNDO") is True and slow.now == 600


def test_the_undo_log_growing_counts_as_progress(tmp_path):
    before = W._runner_progress(object(), tmp_path)
    (tmp_path / "undo.txt").write_text("S|ARTRN|1|1", encoding="ascii")
    assert W._runner_progress(object(), tmp_path) != before == W._runner_progress(object(), tmp_path / "gone")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_counts_what_a_process_reads_and_writes(tmp_path):
    script = "import sys,time\nfor n in range(400):\n    open(sys.argv[1], 'a').write('x'); time.sleep(0.005)"
    proc = W.subprocess.Popen([sys.executable, "-c", script, str(tmp_path / "f")])
    first = W._io_count(proc)
    proc.wait(timeout=60)
    assert W._io_count(proc) > first


def test_the_runner_caps_its_total_lock_wait():
    # runner 一次 APPLY 累计等锁有上限、撤回另给一份（保证 runner 自己会结束；外层到时限不结束它）
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    assert "STATIC s_nBudgetSecs := 30" in text
    assert text.count("   NewBudget()") == 2   # APPLY 开始、撤回开始各一份
    # code review 1204 第 8 条：额度按真正花在等锁上的时间累加，不再是从 APPLY 开始算的墙钟期限
    assert "s_nBudgetEnd" not in text and "RETURN Max(0, Min(s_nLockSecs * 1000, s_nBudgetMs - s_nUsedMs))" in text
    body = lambda name: text.split(f"STATIC FUNCTION {name}(", 1)[1].split("\nSTATIC ", 1)[0]
    assert body("WaitLock").count("Spent(nT0)") == 2 and body("PreLockAll").count("Spent(nT0)") == 2
    assert body("DoAppend").count("Spent(nW)") == 2 and "LockFree(s_cDir" not in text   # 每次探锁都经 ProbeLock 记账
    assert "s_nLockSecs * 1000)" not in text.replace("Min(s_nLockSecs * 1000,", "")   # 每处等锁都走 WaitMs()


def test_the_runner_prefetches_index_pages_before_it_appends():
    # 锁外预读（12-04）：追加前按新值逐标签 SEEK 把路径页读进缓存，锁内只剩写回；读锁前先探，失败就跳过预读、不影响写入
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    body = text[text.index("STATIC FUNCTION DoAppend("):]
    assert body.index("Prefetch(cTable, aVals)") < body.index("dbAppend()")
    pre = text[text.index("STATIC PROCEDURE Prefetch("):text.index("STATIC FUNCTION DoAppend(")]
    assert pre.index("ProbeLock(") < pre.index("IdxHold(cTable, .F.)") and "RECOVER" in pre and "IdxRelease()" in pre


def test_no_runner_and_no_development_switch_refuses(book, monkeypatch):
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.delenv(cdx_reindex.DBF_FALLBACK_ENV)
    with pytest.raises(W.RunnerMissing):
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert len(_rows(book)) == 2


# ---------------- Python 执行：同一套语义 ----------------


def test_append_swap_and_add_then_close(book):
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1", "AMOUNT": 10.0}),
                             W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0), "NAME": ("ร้าน", "ร้านใหม่")}),
                             W.Add("ARTRN", 2, {"AMOUNT": Decimal("2.5")})])
    applied.close()
    rows = [r for _d, r in _rows(book)]
    assert [(r["DOCNUM"].strip(), r["AMOUNT"]) for r in rows] == [("IV1", 90.0), ("IV2", 52.5), ("RE1", 10.0)]
    assert rows[0]["NAME"].strip() == "ร้านใหม่"
    assert applied.appended == [("ARTRN", 3)]


def test_a_changed_row_stops_the_whole_batch_and_keeps_nothing(book):
    before = _rows(book)
    with pytest.raises(W.Conflict):
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"}), W.Add("ARTRN", 2, {"AMOUNT": Decimal("1")}),
                       W.Swap("ARTRN", 1, {"AMOUNT": (99.0, 90.0)})])   # 读到之后别人改成了 100
    assert _rows(book) == before
    assert len(_rows(book, live=False)) == len(before)   # 比对在动手之前（12-04）：连追加都没做，不留删除标记的行


def test_rollback_after_a_readback_mismatch_restores_every_live_value(book):
    before = _rows(book)
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"}), W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 0.0)}),
                             W.Add("ARTRN", 2, {"AMOUNT": Decimal("-50")})])
    assert applied.rollback() is True
    assert _rows(book) == before


def test_a_runner_that_says_nothing_is_undone_from_its_log(book, runner):
    # 崩溃 / 没跑完 / 版本不认这个动作：输出里没说撤没撤 → 照撤销日志撤一遍（这里日志记着一行，UNDO 回撤干净）
    fake = runner(_FakeRunner(apply_text="unknown_action\n"))
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.undone is True
    assert [action for action, _plan in fake.calls] == ["APPLY", "UNDO"]


def test_an_appended_none_number_is_left_out_of_the_plan_so_the_new_row_stays_blank(book):
    """runner 追加新行本来全空白，数字栏传空串会按 Val("") 写成 0（12-04 测试机2：跨年退货复制客户档 TAXRAT 写成 0.00）；
    None 的数字栏不进清单，与 dbf 库旧写法（None = 全空白）逐字节一致。"""
    plan = W.plan_text(book, [W.Append("ARTRN", {"DOCNUM": "RE1", "AMOUNT": None})])
    fields = dict(part.split("=") for part in plan.splitlines()[0].split("|")[2].split(";"))
    assert "AMOUNT" not in fields and "DOCNUM" in fields


def test_a_blank_date_compared_in_a_swap_is_eight_spaces_like_the_runners_dtos(book):
    """runner 比对日期栏用 ``DToS(当前值)``，空日期是 8 个空格（12-04 测试机2：STMAS.LASUPD / STLOC.TAKDAT 是空日期时，旧值传空串一比就判
    「被人改过」整单撤回）；比对用的空日期旧值写 8 个空格，要写的空日期新值仍是空串。"""
    plan = W.plan_text(book, [W.Swap("ARTRN", 1, {"DOCDAT": (None, None)})])
    old, new = plan.splitlines()[0].split("|")[3].split("=")[1].split(">")
    assert bytes.fromhex(old) == b" " * 8 and new == ""


def test_a_closed_write_leaves_no_folder_and_a_leftover_is_undone_at_start(book, runner, tmp_path, monkeypatch):
    """主会话 12-04 第②条：读回无误 close() 删掉 runner 的临时目录；没走完的（目录还在、有撤销日志）在启动时按撤销日志撤回再删。"""
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix, dir=None: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    applied.close()
    assert not list(tmp_path.glob("pearnly-apply-*"))

    left = _mk(tmp_path / "pearnly-apply-2")
    _append_rows(book, {"DOCNUM": "RE1"})   # 上次追加到一半的那一行（第 3 行）
    (left / "plan.txt").write_text(W.plan_text(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})]))
    (left / "undo.txt").write_text("A|ARTRN|3|1\n")
    (left / W.ACCOUNT_FILE).write_text(str(book))
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda account_dir, plan, undo, folder: calls.append(str(account_dir)) or True)
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert W.recover_leftovers(min_age=0) == [f"{book}: undone=True"] and calls == [str(book)]
    assert not left.exists()


def _mk(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


# ---------------- 纯累加栏按增量加、日期取较晚（12-04 照写：Express 同时存同一件品不再整单撤回） ----------------


def test_an_add_with_expect_carries_the_old_and_new_value_like_a_swap(book):
    """增量带「读到的旧值 > 算好的新值」：runner 锁内仍是旧值就照写这个新值（与比对后改逐字节相同），两段编码同 Swap。"""
    text = W.plan_text(book, [W.Add("ARTRN", 1, {"AMOUNT": Decimal("-10")}, {"AMOUNT": (100.0, 90.0)})])
    swap = W.plan_text(book, [W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0)})])
    assert text.strip() == f"D|ARTRN|1|AMOUNT={b'-10'.hex().upper()}@{swap.strip().split('AMOUNT=')[1]}"


def test_a_latest_goes_into_the_plan_as_m(book):
    text = W.plan_text(book, [W.Latest("ARTRN", 2, {"DOCDAT": dt.date(2026, 12, 4)})])
    assert text.strip() == f"M|ARTRN|2|DOCDAT={b'20261204'.hex().upper()}"


def test_the_runner_reports_what_it_wrote_under_the_lock_and_apply_keeps_it():
    ops = [W.Add("STLOC", 7, {"LOCBAL": Decimal(10)}), W.Latest("STLOC", 7, {"LMOVDAT": dt.date(2026, 12, 4)}),
           W.Swap("STMAS", 3, {"UNITPR": (10.0, 11.0)})]
    text = ("set=STLOC:7:LOCBAL:" + b"16.000000000000".hex().upper() + "\n"
            "set=STLOC:7:LMOVDAT:" + b"20261205".hex().upper() + "\n"
            "set=STLOC:7:QTY1:" + b"3".hex().upper() + "\n"          # 清单里没有的栏不认
            "applied=.T.\n")
    result = W._result(text, ops)
    assert result.reported == {("STLOC", 7): {"LOCBAL": 16.0, "LMOVDAT": dt.date(2026, 12, 5)}}
    assert W._result("set=STLOC:7:LMOVDAT:" + b"        ".hex().upper() + "\napplied=.T.\n", ops).reported == \
        {("STLOC", 7): {"LMOVDAT": None}}


def test_apply_puts_the_reported_values_into_swapped_for_the_readback(book, runner):
    runner(_FakeRunner("set=ARTRN:1:AMOUNT:" + b"95.00".hex().upper() + "\napplied=.T.\n"))
    applied = W.apply(book, [W.Add("ARTRN", 1, {"AMOUNT": Decimal(-10)}, {"AMOUNT": (100.0, 90.0)})])
    assert applied.reported == {("ARTRN", 1): {"AMOUNT": 95.0}} and applied.swapped[("ARTRN", 1)]["AMOUNT"] == 95.0
    token = W._verifying.set(applied)
    try:
        assert W.reported("ARTRN", 1, "AMOUNT", 90.0) == 95.0       # 读回期望值取锁内结果
        assert W.reported("ARTRN", 2, "AMOUNT", 50.0) == 50.0       # 不是本批增量写的：照调用方自己算的
        assert W.moved_after_us("ARTRN", 1, "AMOUNT", 95.0)          # 读回又不一样：仍按「我们写的、之后被人改了」解释
    finally:
        W._verifying.reset(token)
    assert W.reported("ARTRN", 1, "AMOUNT", 90.0) == 90.0           # 不在读回期间


def test_the_python_executor_writes_the_expected_value_when_nobody_moved_it(book):
    applied = W.apply_with_dbf(book, [W.Add("ARTRN", 1, {"AMOUNT": Decimal("-10")}, {"AMOUNT": (100.0, 90.0)})])
    assert _rows(book)[0][1]["AMOUNT"] == 90.0 and applied.reported == {("ARTRN", 1): {"AMOUNT": 90.0}}


def test_the_python_executor_adds_on_top_of_what_someone_else_added_and_undoes_only_ours(book):
    _bump(book, 1, 5.0)   # 我们读到 100 之后 Express 加了 5
    applied = W.apply_with_dbf(book, [W.Add("ARTRN", 1, {"AMOUNT": Decimal("-10")}, {"AMOUNT": (100.0, 90.0)})])
    assert _rows(book)[0][1]["AMOUNT"] == 95.0 and applied.reported == {("ARTRN", 1): {"AMOUNT": 95.0}}
    _bump(book, 1, 1.0)   # 之后又被人加了 1：撤回只减回我们那一份
    assert applied.rollback() is True
    assert _rows(book)[0][1]["AMOUNT"] == 106.0


def test_the_python_executor_restores_the_exact_bytes_when_nobody_touched_an_added_row(book):
    before = _raw(book)
    applied = W.apply_with_dbf(book, [W.Add("ARTRN", 1, {"AMOUNT": Decimal("-10")}, {"AMOUNT": (100.0, 90.0)})])
    applied.rollback()
    assert _raw(book) == before


def test_a_latest_only_moves_a_date_forward_and_reports_what_is_there(book):
    applied = W.apply_with_dbf(book, [W.Latest("ARTRN", 1, {"DOCDAT": dt.date(2026, 11, 1)}),     # 早于现有：不动
                                      W.Latest("ARTRN", 2, {"DOCDAT": dt.date(2026, 12, 4)})])    # 空：写
    rows = _rows(book)
    assert rows[0][1]["DOCDAT"] == dt.date(2026, 11, 10) and rows[1][1]["DOCDAT"] == dt.date(2026, 12, 4)
    assert applied.reported == {("ARTRN", 1): {"DOCDAT": dt.date(2026, 11, 10)}, ("ARTRN", 2): {"DOCDAT": dt.date(2026, 12, 4)}}
    assert applied.rollback() is True
    assert _rows(book)[1][1]["DOCDAT"] is None


def test_undoing_a_latest_keeps_a_date_someone_changed_after_us(book):
    applied = W.apply_with_dbf(book, [W.Latest("ARTRN", 2, {"DOCDAT": dt.date(2026, 12, 4)})])
    _set(book, 2, "DOCDAT", dt.date(2026, 12, 6))
    assert applied.rollback() is True
    assert _rows(book)[1][1]["DOCDAT"] == dt.date(2026, 12, 6)


def test_the_recorder_merges_adds_with_expect_and_latest_dates(book):
    rec = W.Recorder(book)
    rec.add("ARTRN", 1, {"AMOUNT": Decimal(5)}, {"AMOUNT": (100.0, 105.0)})
    assert rec.current("ARTRN", 1, "AMOUNT", 100.0) == 105.0          # 带 expect：回算好的新值（同以前的比对后改）
    rec.add("ARTRN", 1, {"AMOUNT": Decimal(2)}, {"AMOUNT": (105.0, 107.0)})
    rec.latest("ARTRN", 1, {"DOCDAT": dt.date(2026, 12, 4)})
    rec.latest("ARTRN", 1, {"DOCDAT": dt.date(2026, 12, 1)})
    add, latest = rec.ops
    assert add == W.Add("ARTRN", 1, {"AMOUNT": Decimal(7)}, {"AMOUNT": (100.0, 107.0)})   # 旧值第一次、新值最后一次
    assert latest == W.Latest("ARTRN", 1, {"DOCDAT": dt.date(2026, 12, 4)})
    assert rec.current("ARTRN", 1, "DOCDAT", dt.date(2026, 11, 10)) == dt.date(2026, 12, 4)
    assert rec.current("ARTRN", 1, "DOCDAT", dt.date(2026, 12, 9)) == dt.date(2026, 12, 9)
    assert rec.current("ARTRN", 1, "DOCDAT", None) == dt.date(2026, 12, 4)
    rec.add("ARTRN", 1, {"AMOUNT": Decimal(1)})                       # 有一次没带 expect：这一栏只按增量加
    assert rec.ops[0] == W.Add("ARTRN", 1, {"AMOUNT": Decimal(8)}, {})
    copy = W.Recorder(book)
    copy.extend(rec.ops)
    assert copy.ops == rec.ops


def _bump(book, number, delta):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        with t[number - 1] as fields:
            fields.AMOUNT = fields.AMOUNT + delta
    finally:
        t.close()


def _set(book, number, name, value):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        with t[number - 1] as fields:
            fields[name] = value
    finally:
        t.close()


def _raw(book):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [bytes(r._data) for r in t]
    finally:
        t.close()


# ---------------- 撤回本身出错（code review 1204 第 2 条） ----------------


class _UndoCannotRun(_FakeRunner):
    """APPLY 照常，UNDO 时 runner 起不来（杀毒软件隔离了没签名的 exe）。"""

    def __call__(self, cmd, action, folder=None):
        if action == "UNDO":
            self.calls.append((action, ""))
            raise FileNotFoundError(cmd[0])
        return super().__call__(cmd, action, folder)


def test_an_undo_whose_runner_cannot_start_is_not_undone(book, runner):
    runner(_UndoCannotRun("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.rollback() is False


def test_an_apply_that_says_nothing_and_cannot_be_undone_is_reported_not_undone(book, runner):
    runner(_UndoCannotRun(apply_text="unknown_action\n"))
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.undone is False


def test_a_failed_readback_whose_undo_raises_is_marked_not_undone(book, runner, monkeypatch):
    runner(_UndoCannotRun("appended=ARTRN:3\napplied=.T.\n"))
    monkeypatch.setattr(W, "check_unique", lambda *a, **k: None)
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "RE1"})

    def wrong(_applied):
        raise ValueError("readback")

    with pytest.raises(ValueError) as caught:
        W.commit(rec, verify=wrong)
    assert caught.value.undone is False


def test_a_master_whose_undo_did_not_finish_is_never_retried_as_waiting():
    """建档读回发现同码（Express 同一刻也建了）、撤回又没撤干净：转人工，不按「等账套」重写一张。"""
    from companion import dbf_writer, master_create
    from companion.express_operator import masters

    exc = master_create.CodeTakenMeanwhile("ARMAS", "C1", [1, 2])
    exc.undone = False
    assert masters._failure_code(exc) == dbf_writer.ERR_UNDO_INCOMPLETE
    exc.undone = True
    assert masters._failure_code(exc) == dbf_writer.ERR_WAITING_LOCK
    assert masters._failure_code(W.ApplyError("x", undone=False)) == dbf_writer.ERR_UNDO_INCOMPLETE
    assert masters._failure_code(W.ApplyError("x", undone=True)) == dbf_writer.ERR_WRITE


# ---------------- 写成后删目录失败（code review 1204 第 4 条） ----------------


def test_a_committed_write_whose_folder_cannot_be_removed_is_never_undone_at_start(book, runner, tmp_path, monkeypatch):
    """读回无误后删撤销日志失败（文件正被杀毒 / 备份软件打开）：目录里留着提交标记，下次启动只清目录、不撤回已写成的单。"""
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix, dir=None: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    real_unlink = Path.unlink

    def held_open(self, *a, **k):
        if self.name == "undo.txt":
            raise PermissionError(self)
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", held_open)
    applied.close()
    left = tmp_path / "pearnly-apply-1"
    assert (left / "undo.txt").exists() and (left / W.COMMITTED_FILE).exists()

    monkeypatch.setattr(Path, "unlink", real_unlink)   # 下次启动：文件不再被占着
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert W.recover_leftovers(min_age=0) == [] and calls == [] and not left.exists()


# ---------------- 撤不干净时撤销日志留着（code review 1204 第 5 条） ----------------

_JOURNAL = ["H|ARTRN|" + "00" * 32, "A|ARTRN|3|1", "D|ARTRN|2|AMOUNT=" + b"50".hex().upper() + ">" + b"55".hex().upper()]


class _Journal(_FakeRunner):
    """APPLY 写一份三行的撤销日志；UNDO 按给定文字回。"""

    def __call__(self, cmd, action, folder=None):
        result = super().__call__(cmd, action, folder)
        if action == "APPLY":
            Path(cmd[4]).write_text("\r\n".join(_JOURNAL) + "\r\n", encoding="ascii")
        return result


def _folders(tmp_path):
    return list(tmp_path.glob(W.LEFTOVER_PREFIX + "*"))


def test_an_unfinished_undo_keeps_only_the_failed_steps_for_the_next_start(book, runner, tmp_path, monkeypatch):
    runner(_Journal("appended=ARTRN:3\napplied=.T.\n", undo_text=f"undo_failed={_JOURNAL[2]} lock\nundone=.F.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.rollback() is False
    [left] = _folders(tmp_path)
    # 已撤成的追加行不再撤第二次；没撤成的增量与写前表头留着
    assert (left / "undo.txt").read_text().split() == [_JOURNAL[0], _JOURNAL[2]]
    assert (left / W.ACCOUNT_FILE).exists() and not (left / W.MANUAL_FILE).exists()
    # 本进程内不再撤第二次；下次启动（新进程）照留下的日志重撤
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert W.recover_leftovers(min_age=0) == [] and calls == []
    monkeypatch.setattr(W, "_kept", set())
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert len(W.recover_leftovers(min_age=0)) == 1 and len(calls) == 1 and not left.exists()


def test_an_undo_that_stops_without_saying_which_steps_failed_is_left_for_a_person(book, runner, tmp_path, monkeypatch):
    runner(_Journal("appended=ARTRN:3\napplied=.T.\n", undo_text=""))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.rollback() is False
    [left] = _folders(tmp_path)
    assert (left / W.MANUAL_FILE).exists() and len((left / "undo.txt").read_text().split()) == 3
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_kept", set())
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert W.recover_leftovers(min_age=0) == [] and calls == [] and left.exists()


def test_an_apply_the_runner_could_not_fully_undo_keeps_its_folder(book, runner, tmp_path):
    runner(_Journal(f"conflict=index busy ARTRN\nundo_failed={_JOURNAL[1]} lock\nundone=.F.\n"))
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.undone is False
    [left] = _folders(tmp_path)
    assert (left / "undo.txt").read_text().split() == [_JOURNAL[0], _JOURNAL[1]]


def test_an_undone_write_leaves_no_folder(book, runner, tmp_path):
    runner(_Journal("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.rollback() is True and _folders(tmp_path) == []


# ---------------- 崩溃恢复撤回前核行（code review 1204 第 3 条） ----------------


def _leftover(tmp_path, book, undo_lines, plan_lines):
    left = _mk(tmp_path / "pearnly-apply-9")
    (left / "plan.txt").write_text("\n".join(plan_lines) + "\n")
    (left / "undo.txt").write_text("\r\n".join(undo_lines) + "\r\n")
    (left / W.ACCOUNT_FILE).write_text(str(book))
    return left


def _append_rows(book, *rows):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    for row in rows:
        t.append(row)
    t.close()


def _recover(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    return W.recover_leftovers(min_age=0), calls


def _head(book) -> str:
    return (book / "ARTRN.DBF").read_bytes()[:32].hex().upper()


@pytest.mark.parametrize("row3", [{"DOCNUM": "RE1", "AMOUNT": 5}, {}])   # 我们写的那一行 / 被打断的空白追加
def test_a_leftover_whose_rows_are_still_ours_is_undone(book, tmp_path, monkeypatch, row3):
    head = _head(book)   # 写前 2 行
    _append_rows(book, row3, {"DOCNUM": "IV7"})   # 我们的第 3 行，之后 Express 又存了一行
    plan = W.plan_text(book, [W.Append("ARTRN", {"DOCNUM": "RE1", "AMOUNT": 5})]).splitlines()
    left = _leftover(tmp_path, book, [f"H|ARTRN|{head}", "A|ARTRN|3|1", "S|ARTRN|2|1"], plan)
    out, calls = _recover(monkeypatch, tmp_path)
    assert out == [f"{book}: undone=True"] and len(calls) == 1 and not left.exists()


def test_a_leftover_whose_row_now_belongs_to_someone_else_is_left_for_a_person(book, tmp_path, monkeypatch):
    """期间 PACK 过：第 3 行已是别人的单。按旧行号撤会盖掉再删掉它，整目录不撤、转人工。"""
    head = _head(book)
    _append_rows(book, {"DOCNUM": "IV8"})
    plan = W.plan_text(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})]).splitlines()
    left = _leftover(tmp_path, book, [f"H|ARTRN|{head}", "A|ARTRN|3|1"], plan)
    out, calls = _recover(monkeypatch, tmp_path)
    assert out == [f"{book}: manual"] and calls == [] and (left / W.MANUAL_FILE).exists()
    assert "DOCNUM" in (left / W.MANUAL_FILE).read_text()
    out, calls = _recover(monkeypatch, tmp_path)   # 下次启动也不动
    assert out == [] and calls == [] and left.exists()


@pytest.mark.parametrize("undo_line", ["S|ARTRN|5|1", "D|ARTRN|4|AMOUNT=31>32", "X|ARTRN|9|1|0"])
def test_a_leftover_naming_a_row_past_the_end_is_not_undone(book, tmp_path, monkeypatch, undo_line):
    _append_rows(book, {"DOCNUM": "RE1"})
    plan = W.plan_text(book, [W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0)})]).splitlines()
    left = _leftover(tmp_path, book, [undo_line], plan)
    out, calls = _recover(monkeypatch, tmp_path)
    assert out == [f"{book}: manual"] and calls == [] and left.exists()


def test_a_leftover_whose_table_shrank_since_the_write_is_not_undone(book, tmp_path, monkeypatch):
    head = bytearray((book / "ARTRN.DBF").read_bytes()[:32])
    head[4:8] = (5).to_bytes(4, "little")   # 写前 5 行，现在只剩 2 行：PACK 过
    plan = W.plan_text(book, [W.Swap("ARTRN", 1, {"AMOUNT": (100.0, 90.0)})]).splitlines()
    left = _leftover(tmp_path, book, [f"H|ARTRN|{bytes(head).hex().upper()}", "S|ARTRN|1|1"], plan)
    out, calls = _recover(monkeypatch, tmp_path)
    assert out == [f"{book}: manual"] and calls == [] and left.exists()


# ---------------- CC 不再等的 runner（code review 1204 第 6 条） ----------------


class _Abandoned(_FakeRunner):
    """APPLY / UNDO 一直不结束：CC 过了上限不再等。"""

    def __init__(self, abandon=("APPLY",), **kw):
        super().__init__(**kw)
        self.abandon = abandon

    def __call__(self, cmd, action, folder=None):
        if action in self.abandon:
            self.calls.append((action, ""))
            if action == "APPLY":
                Path(cmd[4]).write_text("A|ARTRN|3|1\r\n", encoding="ascii")
            raise W.RunnerAbandoned(f"runner {action} still running")
        return super().__call__(cmd, action, folder)


def test_an_apply_no_longer_waited_for_is_not_undone_meanwhile_and_its_folder_is_kept(book, runner, tmp_path):
    fake = runner(_Abandoned())
    with pytest.raises(W.ApplyError) as caught:
        W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert caught.value.undone is False and caught.value.timeout is True
    assert [action for action, _plan in fake.calls] == ["APPLY"]   # APPLY 还在跑：不另起 UNDO
    assert len(_folders(tmp_path)) == 1


def test_an_undo_no_longer_waited_for_is_not_undone(book, runner, tmp_path):
    runner(_Abandoned(abandon=("UNDO",), apply_text="appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    assert applied.rollback() is False and len(_folders(tmp_path)) == 1


def _recover_now(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_rows_moved", lambda *a: None)
    monkeypatch.setattr(W, "_kept", set())
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    return W.recover_leftovers(min_age=0), calls


def test_a_leftover_whose_runner_finished_its_own_undo_is_only_cleared(book, tmp_path, monkeypatch):
    left = _leftover(tmp_path, book, _JOURNAL, ["A|ARTRN|"])
    (left / "undo-out.log").write_text("undone=.T.\n")
    out, calls = _recover_now(monkeypatch, tmp_path)
    assert out == [f"{book}: undone=True"] and calls == [] and not left.exists()


def test_a_leftover_whose_apply_undid_all_but_one_step_redoes_only_that_step(book, tmp_path, monkeypatch):
    left = _leftover(tmp_path, book, _JOURNAL, ["A|ARTRN|"])
    (left / "out.log").write_text(f"conflict=index busy ARTRN\nundo_failed={_JOURNAL[2]} index busy\nundone=.F.\n")
    seen = []
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W, "_rows_moved", lambda *a: None)
    monkeypatch.setattr(W, "_kept", set())
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    monkeypatch.setattr(W, "_undo_with_runner", lambda account_dir, plan, undo, folder: seen.append(undo.read_text().split()) or True)
    assert W.recover_leftovers(min_age=0) == [f"{book}: undone=True"]
    assert seen == [[_JOURNAL[0], _JOURNAL[2]]]


def test_a_leftover_whose_apply_says_it_wrote_is_undone_in_full(book, tmp_path, monkeypatch):
    """APPLY 写完了、CC 没等到 / 没来得及读回：没有回执，照撤销日志整份撤。"""
    left = _leftover(tmp_path, book, _JOURNAL, ["A|ARTRN|"])
    (left / "out.log").write_text("appended=ARTRN:3\napplied=.T.\n")
    out, calls = _recover_now(monkeypatch, tmp_path)
    assert out == [f"{book}: undone=True"] and len(calls) == 1


def test_the_runner_probes_before_every_undo_step_that_touches_an_index():
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    undo = text.split("STATIC FUNCTION Undo(", 1)[1].split("STATIC PROCEDURE UndoClose", 1)[0]
    assert "CLOSE DATABASES" not in undo                       # 关表落盘挪到 undone= 输出之后（UndoClose）
    assert "IF HeadFree(cT) .AND. IdxFree(cT)" in undo and "IF ! IdxFree(cTable)" in undo
    assert "IF HB_ISOBJECT(oErr)" in undo                      # 锁不到时 BREAK 不带错误对象，不再崩
    assert text.count("   UndoClose(cDir, hHeads)\n") == 2       # UNDO 与 APPLY 失败撤回都在输出结果之后关表


# ---------------- A层接手6 code review：撤干净的标记、刚留下的遗留目录 ----------------

def test_a_leftover_already_undone_whose_folder_was_not_removed_is_not_undone_twice(book, tmp_path, monkeypatch):
    """撤干净后删目录没删干净（撤销日志被杀毒软件占着）：下次启动看到「撤干净」标记只清目录，不按日志再撤一遍（按增量的步骤会多减）。"""
    left = _leftover(tmp_path, book, _JOURNAL, ["A|ARTRN|"])
    (left / W.UNDONE_FILE).write_bytes(b"")
    out, calls = _recover_now(monkeypatch, tmp_path)
    assert out == [] and calls == [] and not left.exists()


def test_a_successful_rollback_marks_the_folder_undone_before_removing_it(book, runner, tmp_path, monkeypatch):
    runner(_Journal("appended=ARTRN:3\napplied=.T.\n", undo_text="undone=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    marked = []
    real = W._remove
    monkeypatch.setattr(W, "_remove", lambda folder: marked.append((folder / W.UNDONE_FILE).exists()) or real(folder))
    assert applied.rollback() is True
    assert marked == [True] and _folders(tmp_path) == []


def test_a_leftover_younger_than_min_age_is_waited_for_not_left_for_the_next_start(book, tmp_path, monkeypatch):
    """CC 被杀后马上重启：遗留目录还不满 min_age，等它满了当场撤，不留到下次启动（服务端会重派、再写一张）。"""
    import os

    left = _leftover(tmp_path, book, _JOURNAL, ["A|ARTRN|"])
    slept = []

    def sleep(seconds):   # 「等过去」：把目录时间往前拨
        slept.append(seconds)
        old = time.time() - 120
        os.utime(left, (old, old))

    monkeypatch.setattr(W.time, "sleep", sleep)
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_rows_moved", lambda *a: None)
    monkeypatch.setattr(W, "_kept", set())
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    out = W.recover_leftovers(min_age=60)
    assert len(slept) == 1 and 55 < slept[0] <= 61
    assert out == [f"{book}: undone=True"] and len(calls) == 1 and not left.exists()


def test_the_runner_probes_the_index_lock_before_opening_a_table():
    """打开带 CDX 的表时 Harbour 先加不限时的共享读锁读索引头（12-04 A层接手6 Procmon：别人长占时 APPLY 等 50 秒、撤回等 75 秒）：
    OpenTable 在 USE 之前先探 CDX 锁（计入额度），等不到抛「索引忙」——APPLY 回 conflict=，撤回记 undo_failed=…index busy。"""
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    opener = text.split("STATIC PROCEDURE OpenTable(", 1)[1].split("STATIC FUNCTION WaitMs(", 1)[0]
    assert opener.index('ProbeLock(cDir + "\\" + cTable + ".CDX", WaitMs())') < opener.index("USE (cDir")
    assert 'oErr:Cargo := "busy"' in opener and 'oErr:Description := "index busy"' in opener
    apply_ = text.split("STATIC PROCEDURE SharedWrite(", 1)[1].split("STATIC FUNCTION ReadLines(", 1)[0]
    assert 'cFail := "conflict=index busy " + oErr:Operation' in apply_
    # 撤回各步都在 BEGIN SEQUENCE 里调 OpenTable，抛出的「索引忙」按 RECOVER 记 undo_failed=<步骤> index busy
    undo = text.split("STATIC FUNCTION Undo(", 1)[1].split("STATIC PROCEDURE UndoClose", 1)[0]
    assert 'Out("undo_failed=" + aDone[ i ] + " " + oErr:Description)' in undo


# ---------------- 写成的那一刻就记「这件任务写过了」（code review 1204 原有问题 A） ----------------


class _Killed(BaseException):
    """进程在这里没了：后面的一概不跑。"""


@pytest.fixture
def journal(tmp_path, monkeypatch):
    from companion import task_journal

    monkeypatch.setattr(task_journal, "FILE", tmp_path / "written_tasks.json")
    return task_journal


def _write_for(book, key="LOG-1"):
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "IV9"})
    with W.for_task(key):
        return W.commit(rec)


def test_a_kill_right_after_the_write_does_not_forget_the_task(book, runner, tmp_path, monkeypatch, journal):
    """写成、丢掉撤销日志之后还要核对别人的凭证（等几秒）：在那里被杀，重派时认得写过了、回同一个单号。"""
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix, dir=None: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    monkeypatch.setattr(W, "check_unique", lambda *a, **k: None)
    monkeypatch.setattr(W, "express_missing", lambda *a, **k: (_ for _ in ()).throw(_Killed()))
    with pytest.raises(_Killed):
        _write_for(book)
    assert journal.written("LOG-1")["docnum"] == "IV9" and not _folders(tmp_path)


def test_a_kill_between_the_mark_and_the_journal_is_settled_at_the_next_start(book, runner, tmp_path, monkeypatch, journal):
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix, dir=None: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    monkeypatch.setattr(W, "check_unique", lambda *a, **k: None)
    real = W._remember_task
    monkeypatch.setattr(W, "_remember_task", lambda *a: (_ for _ in ()).throw(_Killed()))
    with pytest.raises(_Killed):
        _write_for(book)
    assert journal.written("LOG-1") is None and _folders(tmp_path)

    monkeypatch.setattr(W, "_remember_task", real)
    calls = []
    monkeypatch.setattr(W, "_undo_with_runner", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(W, "_recovered", __import__("threading").Lock())
    assert W.recover_leftovers(min_age=0) == [] and calls == [] and not _folders(tmp_path)
    assert journal.written("LOG-1")["docnum"] == "IV9"


def test_a_mark_that_cannot_be_made_drops_the_undo_log_before_the_task_is_noted(book, runner, tmp_path, monkeypatch, journal):
    """临时盘满、提交标记建不成：先丢掉撤销日志再记任务。反过来的话在中间被杀，下次启动会撤掉一张已记「写过」的单。"""
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix, dir=None: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    monkeypatch.setattr(W, "check_unique", lambda *a, **k: None)
    monkeypatch.setattr(W, "_mark", lambda *a: False)
    real, left = journal.remember, []
    monkeypatch.setattr(journal, "remember", lambda *a, **k: left.append(_folders(tmp_path)) or real(*a, **k))
    _write_for(book)
    assert left == [[]] and journal.written("LOG-1")["docnum"] == "IV9"


def test_a_write_that_was_undone_or_is_no_task_leaves_no_note(book, runner, tmp_path, monkeypatch, journal):
    monkeypatch.setattr(W.tempfile, "gettempdir", lambda: str(tmp_path))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    rec = W.Recorder(book)
    rec.append("ARTRN", {"DOCNUM": "IV9"})
    with W.for_task("LOG-1"), pytest.raises(ValueError):
        W.commit(rec, verify=lambda applied: (_ for _ in ()).throw(ValueError("readback")))
    monkeypatch.setattr(W, "check_unique", lambda *a, **k: None)
    _write_for(book, key="")   # 代录开工前建主档、后台补齐：不是一件推送任务
    assert not journal.FILE.exists()


def test_the_full_receipt_replaces_the_note_and_is_not_overwritten_by_it(book, runner, tmp_path, monkeypatch, journal):
    folder = _mk(tmp_path / "pearnly-apply-9")
    (folder / W.TASK_FILE).write_text('{"key": "LOG-1", "receipt": {"docnum": "IV9", "meta": {}}}', encoding="utf-8")
    journal.remember("LOG-1", {"docnum": "IV9", "meta": {"party_code": "C1"}})
    W._remember_task(W._task_note(folder), folder.name)
    assert journal.written("LOG-1")["meta"] == {"party_code": "C1"}


def test_the_note_carries_what_the_server_reads_back_by():
    sale = W._receipt_of([W.Append("ARTRN", {"DOCNUM": "IV9", "CUSCOD": "C1 "}),
                          W.Append("STCRD", {"SEQNUM": "  1", "STKCOD": "A", "MREMBAL": 3.0}),
                          W.Append("STCRD", {"SEQNUM": "  2", "STKCOD": "S", "MREMBAL": 0.0}),
                          W.Append("GLJNLIT", {"SEQIT": "5", "TRNTYP": "1", "ACCNUM": "41-01", "AMOUNT": 10.5}),
                          W.Append("GLJNLIT", {"SEQIT": "6", "TRNTYP": "1", "ACCNUM": "21-01", "AMOUNT": 0.7})], "IV9")
    assert sale["meta"] == {"docnum": "IV9", "party_code": "C1", "revenue": [{"acc": "41-01", "amount": "10.50"}]}
    assert [(row["seq"], row["mode"]) for row in sale["line_modes"]] == [(1, "stock_sale"), (2, "non_stock_item")]
    receipt = W._receipt_of([W.Append("ARTRN", {"DOCNUM": "RE1", "CUSCOD": "C1"})], "RE1")
    assert receipt["line_modes"] is None and "revenue" not in receipt["meta"]


def test_used_codes_are_read_from_disk_once_per_write(book, monkeypatch):
    """一张单建几件新物料，已用码只从盘上读一遍；本单先建的照样算用过（12-11 b62 一张单读了 3 遍）。"""
    from companion import master_create

    reads = []
    monkeypatch.setattr(master_create, "_used_on_disk", lambda *a: reads.append(a[1:]) or ["PN00001"])
    rec = W.Recorder(book)
    from companion import product_master

    first = product_master._next_stkcod(book, rec)
    rec.append("STMAS", {"STKCOD": first})
    assert (first, product_master._next_stkcod(book, rec)) == ("PN00002", "PN00003")
    assert reads == [("STMAS", "STKCOD")]
    product_master._next_stkcod(book, W.Recorder(book))   # 换一次尝试：重读
    assert len(reads) == 2


def test_a_result_of_exactly_nothing_is_written_as_plain_zero():
    """算出来是 -0.0 的写成 0.0：双精度栏里两种的字节不同，Express 写的是 0.0。"""
    import math

    rec = W.Recorder(".")
    handle = rec.append("STCRD", {"XTRNVAL": -0.0, "DOCNUM": "A"})
    rec.update(handle, {"MREMVAL": -0.0})
    rec.swap("STMAS", 1, {"TOTVAL": (5.0, -0.0)})
    rec.add("STLOC", 1, {"LOCVAL": Decimal("-5")}, {"LOCVAL": (5.0, -0.0)})
    made, swap, add = rec.ops
    written = [made.values["XTRNVAL"], made.values["MREMVAL"], swap.changes["TOTVAL"][1], add.expect["LOCVAL"][1]]
    assert written == [0, 0, 0, 0] and all(math.copysign(1, value) == 1 for value in written)
