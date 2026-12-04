# -*- coding: utf-8 -*-
"""共享增量写（shared_write，12-03 NLT #1 / #4）：操作清单的编码、runner 输出的解析与超时撤回、Python 执行（开发 / 测试）的同一套语义。

runner（Harbour，Windows）本身在测试机上验；这里核 Python 一侧交给它的东西与收回的结果。"""

from __future__ import annotations

import datetime as dt
import subprocess
from decimal import Decimal
from pathlib import Path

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


def test_text_is_stripped_like_the_dbf_library_writes_it(book):
    # 摘要按单据簿 JNLEXP 拼出、客户没有名字时末尾留一个不换行空格：dbf 库写字符栏先 strip()，共享写同样去掉（T7 / T8 / T9ASIAR 回归）
    text = W.plan_text(book, [W.Append("ARTRN", {"NAME": "ร้าน\xa0", "DOCNUM": "  RE1 "})])
    fields = dict(part.split("=") for part in text.splitlines()[0].split("|")[2].split(";"))
    assert bytes.fromhex(fields["NAME"]) == "ร้าน".encode(S.CODEPAGE) and bytes.fromhex(fields["DOCNUM"]) == b"RE1"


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

    def __call__(self, cmd, action):
        plan, undo, out = Path(cmd[3]), Path(cmd[4]), Path(cmd[6])
        assert cmd[1] == action
        self.calls.append((action, plan.read_text(encoding="ascii")))
        if action == "APPLY":
            undo.write_text("A|ARTRN|61\n", encoding="ascii")
            out.write_text(self.apply_text, encoding="ascii")
            return self.late
        out.write_text(self.undo_text, encoding="ascii")
        return False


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


def test_the_runner_is_waited_for_past_the_limit_and_never_ended(monkeypatch):
    events = []

    class _Proc:
        returncode = 0

        def wait(self, timeout=None):
            events.append(timeout)
            if timeout is not None:
                raise W.subprocess.TimeoutExpired("runner", timeout)

        def kill(self):   # pragma: no cover - 不该被调用
            events.append("kill")

        terminate = kill

    monkeypatch.setattr(W.subprocess, "Popen", lambda *a, **k: _Proc())
    assert W._run_runner(["runner", "APPLY"], "APPLY") is True
    assert events == [W.APPLY_TIMEOUT_SECONDS, None]


def test_the_runner_caps_its_total_lock_wait():
    # runner 一次 APPLY 累计等锁有上限、撤回另给一份（保证 runner 自己会结束；外层到时限不结束它）
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    assert "STATIC s_nBudgetSecs := 30" in text
    assert text.count("s_nBudgetEnd := hb_MilliSeconds() + s_nBudgetSecs * 1000") == 2   # APPLY 开始、撤回开始
    assert "s_nLockSecs * 1000)" not in text.replace("Min(s_nLockSecs * 1000,", "")   # 每处等锁都走 WaitMs()


def test_the_runner_prefetches_index_pages_before_it_appends():
    # 锁外预读（12-04）：追加前按新值逐标签 SEEK 把路径页读进缓存，锁内只剩写回；读锁前先探，失败就跳过预读、不影响写入
    text = (Path(__file__).resolve().parents[1] / "packaging" / "native" / "cdx_reindex_runner.prg").read_text(encoding="utf-8")
    body = text[text.index("STATIC FUNCTION DoAppend("):]
    assert body.index("Prefetch(cTable, aVals)") < body.index("dbAppend()")
    pre = text[text.index("STATIC PROCEDURE Prefetch("):text.index("STATIC FUNCTION DoAppend(")]
    assert pre.index("LockFree(") < pre.index("IdxHold(cTable, .F.)") and "RECOVER" in pre and "IdxRelease()" in pre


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
    monkeypatch.setattr(W.tempfile, "mkdtemp", lambda prefix: str(_mk(tmp_path / f"{prefix}1")))
    runner(_FakeRunner("appended=ARTRN:3\napplied=.T.\n"))
    applied = W.apply(book, [W.Append("ARTRN", {"DOCNUM": "RE1"})])
    applied.close()
    assert not list(tmp_path.glob("pearnly-apply-*"))

    left = _mk(tmp_path / "pearnly-apply-2")
    (left / "plan.txt").write_text("A|ARTRN|\n")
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
