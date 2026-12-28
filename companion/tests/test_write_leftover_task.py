# -*- coding: utf-8 -*-
"""写进账套后、本机还没记下就被杀，同一件再来不写第二张（A14）。

三段窗口（落盘后标记前 / 标记后登记前 / 登记后回执前）各一条，五条残余路径各至少一条：上次的遗留没处理掉重发就来了（写入程序还在跑、
启动时账套锁被别人持着、行号已移、撤回没撤干净）、写入程序不在、留号的位置（新位置建目录、旧位置的仍认得）、已提交而登记失败、登记
文件坏了。假写入程序真的往假账套里追加 / 打删除标记，所以「账套里只有一张」是按表里的行数的。"""

from __future__ import annotations

import datetime as dt
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import dbf
import pytest

from companion import account_write_lock, cdx_reindex, dbf_schema as S, dbf_writer, shared_write as W, task_journal, worker
from companion.write_result import DbfWriteResult


class _Killed(BaseException):
    """进程在这里没了：后面的一概不跑。"""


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


def _docs(book):
    """账套里现在有的单号（带删除标记的不算）。"""
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [str(r["DOCNUM"]).strip() for r in t if not dbf.is_deleted(r)]
    finally:
        t.close()


def _retitle(book, number, docnum):
    """第 ``number`` 行换成别人的单（期间 PACK / 重建过，同一个行号已是别人的行）。"""
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        with t[number - 1] as row:
            row["DOCNUM"] = docnum
    finally:
        t.close()


class _Runner:
    """假写入程序：``APPLY`` 真的把清单里的行追加进 ARTRN 并记撤销日志；``UNDO`` 把日志里追加的行打删除标记（``undo_text`` 给了就
    不撤、只回那段话）。"""

    def __init__(self, undo_text=None):
        self.undo_text, self.calls = undo_text, []

    def __call__(self, cmd, action, folder=None):
        account, plan, undo, out = Path(cmd[2]), Path(cmd[3]), Path(cmd[4]), Path(cmd[6])
        self.calls.append(action)
        if folder is not None:   # 同真的那样记下进程号（这个号早就不在了）
            (Path(folder) / W.RUNNER_PID_FILE).write_text("999999999", encoding="ascii")
        table = dbf.Table(str(account / "ARTRN.DBF"), codepage=S.CODEPAGE)
        if action == "APPLY":
            lines, said = ["H|ARTRN|" + (account / "ARTRN.DBF").read_bytes()[:32].hex().upper()], []
            table.open(dbf.READ_WRITE)
            try:
                for index, line in enumerate(plan.read_text(encoding="ascii").splitlines(), 1):
                    kind, _name, pairs = line.split("|", 2)
                    if kind != "A":
                        continue
                    values = dict(pair.split("=", 1) for pair in pairs.split(";") if pair)
                    table.append({"DOCNUM": bytes.fromhex(values["DOCNUM"]).decode("ascii").strip()})
                    lines.append(f"A|ARTRN|{len(table)}|{index}")
                    said.append(f"appended=ARTRN:{len(table)}")
            finally:
                table.close()
            undo.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
            out.write_text("\n".join(said + ["applied=.T."]) + "\n", encoding="ascii")
            return False
        if self.undo_text is not None:
            out.write_text(self.undo_text, encoding="ascii")
            return False
        table.open(dbf.READ_WRITE)
        try:
            for line in undo.read_text(encoding="ascii").splitlines():
                parts = line.strip().split("|")
                if parts[0] == "A":
                    dbf.delete(table[int(parts[2]) - 1])
        finally:
            table.close()
        out.write_text("undone=.T.\n", encoding="ascii")
        return False


class _Queue:
    def __init__(self, die=False):
        self.acks, self.die = [], die

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        if self.die:
            raise _Killed
        self.acks.append(("success", extracted_invoice_no, meta or {}))
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", error_code, outcome, meta or {}))
        return True


class _Desk:
    """一台电脑上的 CC：假账套、假写入程序、写入目录的新旧两个位置。``push()`` = 服务端把同一件（LOG-1）交下来一次。"""

    def __init__(self, book, tmp_path, monkeypatch):
        self.book, self.monkeypatch, self.writes = book, monkeypatch, []
        self.place, self.temp = tmp_path / "appdata" / "apply", tmp_path / "temp"
        self.temp.mkdir()
        monkeypatch.setattr(W, "WRITE_ROOT", self.place, raising=False)
        monkeypatch.setattr(W.tempfile, "tempdir", str(self.temp))
        exe = tmp_path / "cdx_reindex_runner.exe"
        exe.write_bytes(b"")
        monkeypatch.setattr(cdx_reindex, "runner_path", lambda: exe)
        monkeypatch.setattr(cdx_reindex, "runner_available", lambda: True)
        self.runner = _Runner()
        monkeypatch.setattr(W, "_run_runner", lambda *a, **k: self.runner(*a, **k))
        monkeypatch.setattr(dbf_writer, "write_purchase", self._write)
        monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
            account_dir=str(book), account_set="A", account_company="", has_selection=lambda: True))

    def _write(self, payload, account_dir, **kwargs):
        number = f"IV{9 + len(self.writes)}"   # 重写时重新取号
        self.writes.append(number)
        rec = W.Recorder(account_dir)
        rec.append("ARTRN", {"DOCNUM": number})
        W.commit(rec)
        return DbfWriteResult(True, docnum=number)

    def push(self, queue=None):
        queue = queue or _Queue()
        task = SimpleNamespace(id="LOG-1", payload={"direction": "purchase", "account_set": "A"}, invoice_no="X")
        said = worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue, task)
        return said, queue.acks

    def killed(self, where):
        """交下来一次，在 ``where`` 这一步进程没了；之后那一步恢复正常（进程重启了）。"""
        with self.monkeypatch.context() as patch:
            if where == "before_mark":        # 账套落盘、读回无误，提交标记还没建
                patch.setattr(W, "_commit_folder", lambda folder: (_ for _ in ()).throw(_Killed()))
            elif where == "before_journal":   # 标记建了，本机登记还没记
                patch.setattr(W, "_remember_task", lambda *a: (_ for _ in ()).throw(_Killed()))
            with pytest.raises(_Killed):
                self.push(_Queue(die=where == "before_ack"))   # 登记记了，回执没发出去

    def folders(self):
        return sorted(path for root in (self.place, self.temp) if root.exists() for path in root.glob(W.LEFTOVER_PREFIX + "*"))


@pytest.fixture
def desk(book, tmp_path, monkeypatch):
    return _Desk(book, tmp_path, monkeypatch)


def _unknown(acks):
    """最后一条回执里直写的「结果不明」那一栏（没带回 None）。"""
    kind, _code, _outcome, meta = acks[-1]
    assert kind == "failed"
    # 旧服务端只认代录那种标记：两个要么都带、要么都不带（带漏了会放给别的电脑写第二张）
    assert bool(meta.get("maybe_written")) == ((meta.get("operator") or {}).get("maybe_written") is True)
    return meta.get("maybe_written")


# ---------------- 三段窗口 ----------------


def test_killed_after_the_rows_landed_and_before_the_mark_the_same_task_leaves_one_document(desk):
    """落盘后、提交标记前被杀，启动恢复还没轮到它（这里没跑）重发就来了：先就地按撤销日志撤掉上一张，再照常写。"""
    desk.killed("before_mark")
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and len(desk.folders()) == 1
    said, acks = desk.push()
    assert said is None and acks[-1][0] == "success"
    assert _docs(desk.book) == ["IV1", "IV2", acks[-1][1]] and not desk.folders()
    assert task_journal.written("LOG-1")["docnum"] == acks[-1][1]


def test_killed_after_the_mark_and_before_the_journal_the_same_task_reports_the_first_document(desk):
    """标记后、登记前被杀：重发时凭提交标记补记，照留下的单号回报，不写。"""
    desk.killed("before_journal")
    assert task_journal.written("LOG-1") is None and len(desk.folders()) == 1
    said, acks = desk.push()
    assert said is None and acks == [("success", "IV9", acks[0][2])] and acks[0][2]["duplicate_skipped"] is True
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"] and not desk.folders()
    assert task_journal.written("LOG-1")["docnum"] == "IV9"


def test_killed_after_the_journal_and_before_the_receipt_the_same_task_reports_the_first_document(desk):
    """登记后、回执前被杀：照登记回报，不写。"""
    desk.killed("before_ack")
    _said, acks = desk.push()
    assert acks[-1][:2] == ("success", "IV9") and acks[-1][2]["duplicate_skipped"] is True
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"]


# ---------------- a：遗留没处理掉，重发就来了 ----------------


def test_a_leftover_whose_runner_is_still_running_waits_for_the_book_and_is_written_once_it_has_ended(desk, monkeypatch):
    """上次的写入程序还在跑 = 账套正忙（主会话 12-27）：不问人，按「等账套」回（服务端歇一会儿再派、不计次、仍只回这台），带着
    结果不明那一栏；它结束了，这件照常处理——这里它没写完就没了，撤掉上一张、写成，账套里只有一张。"""
    desk.killed("before_mark")
    (desk.folders()[0] / W.RUNNER_PID_FILE).write_text(str(os.getpid()), encoding="ascii")
    alive = [True]
    monkeypatch.setattr(W, "_runner_alive", lambda folder: alive[0])   # 上次的写入程序还活着（Windows 上按名字认，这里直接说）
    for _round in range(3):
        said, acks = desk.push()
        assert said == "waiting_lock" and acks[-1][1:3] == ("ACCOUNT_BUSY_LOCKED", "waiting_lock")
        assert _unknown(acks) == {"docnum": "IV9", "why": "runner_running"}
        assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"] and len(desk.folders()) == 1
        assert desk.runner.calls == ["APPLY"]   # 也没去撤：它自己会写完或撤回
    alive[0] = False
    said, acks = desk.push()
    assert said is None and acks[-1][0] == "success"
    assert _docs(desk.book) == ["IV1", "IV2", acks[-1][1]] and not desk.folders()


def test_a_runner_that_never_ends_goes_to_a_person_after_the_waits_are_used_up(desk, monkeypatch):
    """等账套有上限：同一件连着等满 ``worker.BUSY_MAX_WAITS`` 次（服务端每次歇 30 秒，约 10 分钟）还在跑，转人工、带上次的单号。"""
    desk.killed("before_mark")
    (desk.folders()[0] / W.RUNNER_PID_FILE).write_text(str(os.getpid()), encoding="ascii")
    monkeypatch.setattr(W, "_runner_alive", lambda folder: True)
    monkeypatch.setattr(worker, "BUSY_MAX_WAITS", 3)
    assert [desk.push()[0] for _ in range(2)] == ["waiting_lock", "waiting_lock"]
    said, acks = desk.push()
    assert said == "needs_review" and acks[-1][2] == "needs_review"
    assert _unknown(acks) == {"docnum": "IV9", "why": "runner_running"}
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"]


def test_a_fresh_leftover_with_no_runner_noted_is_taken_as_still_running_until_it_has_aged(desk, monkeypatch):
    """建目录到记下写入程序的进程号之间被杀：分不清它起没起来，不满一分钟的当它还在跑；满了才按撤销日志撤掉重写。"""
    desk.killed("before_mark")
    (left,) = desk.folders()
    (left / W.RUNNER_PID_FILE).unlink()
    said, acks = desk.push()
    assert said == "waiting_lock" and _unknown(acks) == {"docnum": "IV9", "why": "runner_running"} and desk.writes == ["IV9"]
    old = left.stat().st_mtime - W.YOUNG_SECONDS - 1
    os.utime(left, (old, old))
    _said, acks = desk.push()
    assert acks[-1][0] == "success" and _docs(desk.book) == ["IV1", "IV2", acks[-1][1]]


def test_a_leftover_the_startup_could_not_undo_while_another_computer_held_the_book_is_undone_before_the_rewrite(desk, monkeypatch):
    desk.killed("before_mark")
    real = account_write_lock.held

    class _Busy:
        def __init__(self, path, wait=None):
            pass

        def __enter__(self):
            raise account_write_lock.Busy("held by another computer")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(account_write_lock, "held", _Busy)
    monkeypatch.setattr(W, "_recovered", threading.Lock())
    assert W.recover_leftovers(min_age=0) == [] and len(desk.folders()) == 1   # 启动时锁不到：留着
    monkeypatch.setattr(account_write_lock, "held", real)
    _said, acks = desk.push()
    assert acks[-1][0] == "success" and _docs(desk.book) == ["IV1", "IV2", acks[-1][1]] and not desk.folders()


def test_a_leftover_whose_rows_moved_is_not_undone_not_written_again_and_is_reported_unknown(desk):
    desk.killed("before_mark")
    _retitle(desk.book, 3, "IV7")   # 我们写的第 3 行现在是别人的单
    said, acks = desk.push()
    assert said == "needs_review" and _unknown(acks) == {"docnum": "IV9", "why": "rows_moved"}
    assert _docs(desk.book) == ["IV1", "IV2", "IV7"] and desk.writes == ["IV9"] and desk.runner.calls == ["APPLY"]
    assert (desk.folders()[0] / W.MANUAL_FILE).exists()
    _said, again = desk.push()   # 再来还是不写：转了人工的目录一直在
    assert _unknown(again) == {"docnum": "IV9", "why": "rows_moved"} and desk.writes == ["IV9"]


def test_a_leftover_whose_undo_does_not_finish_is_not_written_again_and_is_reported_unknown(desk):
    desk.killed("before_mark")
    desk.runner.undo_text = "undo_failed=A|ARTRN|3|1 lock\nundone=.F.\n"
    said, acks = desk.push()
    assert said == "needs_review" and _unknown(acks) == {"docnum": "IV9", "why": "undo_failed"}
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"] and len(desk.folders()) == 1


# ---------------- b：写入程序不在 ----------------


def test_a_leftover_with_no_runner_to_undo_it_is_not_written_again_and_is_reported_unknown(desk, monkeypatch):
    """写入程序被杀毒软件隔离：启动恢复整段跳过，重发来了也撤不了——不写（开发回落开着也不写）。"""
    desk.killed("before_mark")
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    said, acks = desk.push()
    assert said == "needs_review" and _unknown(acks) == {"docnum": "IV9", "why": "runner_missing"}
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"] and len(desk.folders()) == 1


def test_a_committed_leftover_is_noted_even_with_no_runner(desk, monkeypatch):
    desk.killed("before_journal")
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    _said, acks = desk.push()
    assert acks[-1][:2] == ("success", "IV9") and desk.writes == ["IV9"] and _docs(desk.book) == ["IV1", "IV2", "IV9"]


# ---------------- c：留号的位置 ----------------


def test_the_write_folder_is_made_in_the_fixed_place_and_the_task_note_is_flushed_to_disk(desk, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(W.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    desk.killed("before_mark")
    (left,) = desk.folders()
    assert left.parent == desk.place and not list(desk.temp.glob(W.LEFTOVER_PREFIX + "*"))
    assert W._task_note(left)["key"] == "LOG-1" and synced


def test_a_place_that_cannot_be_made_falls_back_to_the_temp_folder(desk, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("", encoding="utf-8")
    monkeypatch.setattr(W, "WRITE_ROOT", tmp_path / "file" / "apply")
    desk.killed("before_mark")
    (left,) = desk.folders()
    assert left.parent == desk.temp


def _old_leftover(desk, *, committed):
    """旧版留在系统临时目录里的那种遗留（同一件 LOG-1，单号 IV9，第 3 行）。"""
    desk.killed("before_journal" if committed else "before_mark")
    (left,) = desk.folders()
    moved = desk.temp / left.name
    left.rename(moved)
    assert desk.folders() == [moved]
    return moved


def test_a_committed_leftover_in_the_old_temp_place_is_still_recognised(desk):
    _old_leftover(desk, committed=True)
    _said, acks = desk.push()
    assert acks[-1][:2] == ("success", "IV9") and desk.writes == ["IV9"] and not desk.folders()


def test_an_uncommitted_leftover_in_the_old_temp_place_is_undone_before_the_rewrite(desk):
    _old_leftover(desk, committed=False)
    _said, acks = desk.push()
    assert acks[-1][0] == "success" and _docs(desk.book) == ["IV1", "IV2", acks[-1][1]] and not desk.folders()


def test_startup_recovery_and_the_update_check_see_both_places(desk, monkeypatch):
    old = _old_leftover(desk, committed=False)
    new = desk.place / (W.LEFTOVER_PREFIX + "new")
    new.mkdir(parents=True)
    for name in ("plan.txt", "undo.txt", W.ACCOUNT_FILE):
        (new / name).write_bytes((old / name).read_bytes())
    monkeypatch.setattr(W, "_runner_alive", lambda folder: True)
    assert sorted(text.split(" ")[0] for text in W.unresolved_leftovers()) == sorted([old.name, new.name])
    assert "runner still running" in W.before_update()
    monkeypatch.setattr(W, "_runner_alive", lambda folder: False)
    monkeypatch.setattr(W, "_rows_moved", lambda *a: None)
    monkeypatch.setattr(W, "_recovered", threading.Lock())
    assert len(W.recover_leftovers(min_age=0)) == 2 and not desk.folders()


def test_one_place_named_twice_is_gone_through_once(desk, monkeypatch):
    monkeypatch.setattr(W, "WRITE_ROOT", desk.temp)   # 新旧是同一处（云端那份把临时目录固定住时不会，但不能撤两遍）
    desk.killed("before_mark")
    assert len(W.unresolved_leftovers()) == 1


# ---------------- d：已提交而登记失败 ----------------


def _disk_full(path, data):
    """登记文件存不下（盘满）：同真的那样只记日志、回没存上。"""
    return False


def test_a_committed_write_whose_journal_entry_fails_keeps_its_folder_and_is_noted_later(desk, monkeypatch):
    """盘满：提交标记建上了、登记没记上，回执也没发出去就被杀。目录留着（带提交标记）；同一件再来时凭它补记、照单号回，不写第二张。"""
    with monkeypatch.context() as patch:
        patch.setattr(task_journal, "_save", _disk_full)
        with pytest.raises(_Killed):
            desk.push(_Queue(die=True))
    (left,) = desk.folders()
    assert (left / W.COMMITTED_FILE).exists() and task_journal.written("LOG-1") is None
    _said, acks = desk.push()
    assert acks[-1][:2] == ("success", "IV9") and acks[-1][2]["duplicate_skipped"] is True
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"] and desk.writes == ["IV9"] and not desk.folders()
    assert task_journal.written("LOG-1")["docnum"] == "IV9"


def test_startup_recovery_keeps_a_committed_folder_whose_task_still_cannot_be_noted(desk, monkeypatch):
    desk.killed("before_journal")
    monkeypatch.setattr(W, "_recovered", threading.Lock())
    with monkeypatch.context() as patch:
        patch.setattr(task_journal, "_save", _disk_full)
        assert W.recover_leftovers(min_age=0) == []
    assert len(desk.folders()) == 1 and W.unresolved_leftovers() == []   # 留着等补记；不拦更新
    monkeypatch.setattr(W, "_recovered", threading.Lock())
    assert W.recover_leftovers(min_age=0) == [] and not desk.folders()
    assert task_journal.written("LOG-1")["docnum"] == "IV9"


def test_a_mark_that_cannot_be_made_as_a_new_file_is_made_by_renaming_the_runner_output(desk, monkeypatch):
    """盘满时新建不了文件：把写入程序的输出改名成提交标记（改名不占新空间），登记又没记上时目录照样留着、不会被启动恢复撤掉。"""
    real = Path.write_bytes

    def full(self, data):
        if self.name == W.COMMITTED_FILE:
            raise OSError(28, "No space left on device")
        return real(self, data)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", full)
        patch.setattr(task_journal, "_save", _disk_full)
        with pytest.raises(_Killed):
            desk.push(_Queue(die=True))
    (left,) = desk.folders()
    assert (left / W.COMMITTED_FILE).exists() and (left / "undo.txt").exists()
    monkeypatch.setattr(W, "_recovered", threading.Lock())
    assert W.recover_leftovers(min_age=0) == [] and _docs(desk.book) == ["IV1", "IV2", "IV9"]   # 不撤
    assert task_journal.written("LOG-1")["docnum"] == "IV9" and not desk.folders()


# ---------------- e：登记文件坏了 ----------------


def test_a_damaged_journal_is_kept_aside_and_refilled_from_the_committed_folders(desk):
    desk.killed("before_journal")
    task_journal.FILE.write_text('{"LOG-0": {"docnum": "IV', encoding="utf-8")   # 写到一半断电的样子
    found = task_journal.written("LOG-1")
    assert found["docnum"] == "IV9"
    aside = task_journal.FILE.with_name(task_journal.DAMAGED_NAME)
    assert aside.read_text(encoding="utf-8").startswith('{"LOG-0"')            # 坏的那份改名留着
    assert task_journal.written("LOG-1")["docnum"] == "IV9"                     # 补回的已经存下
    assert task_journal.written("LOG-0") is None                                # 补不回的照实是没有记录
    _said, acks = desk.push()
    assert acks[-1][:2] == ("success", "IV9") and desk.writes == ["IV9"] and _docs(desk.book) == ["IV1", "IV2", "IV9"]


def test_a_journal_that_is_not_a_table_of_tasks_is_damaged_too(desk):
    desk.killed("before_journal")
    task_journal.FILE.write_text("[]", encoding="utf-8")
    assert task_journal.written("LOG-1")["docnum"] == "IV9"
    assert task_journal.FILE.with_name(task_journal.DAMAGED_NAME).exists()


def test_remembering_into_a_damaged_journal_keeps_the_new_entry_and_the_refilled_ones(desk):
    desk.killed("before_journal")
    task_journal.FILE.write_text("", encoding="utf-8")   # 断电留下的空文件
    assert task_journal.remember("LOG-2", {"docnum": "IV3"}) is True
    assert task_journal.written("LOG-1")["docnum"] == "IV9" and task_journal.written("LOG-2")["docnum"] == "IV3"


def test_a_note_that_is_not_a_task_does_not_hold_back_another_task(desk):
    """别的写入目录里的留号读出来不是「任务 + 回执」那种东西（旧格式、被改过）：不归这件管，这件照常写，不被挡成结果不明。"""
    other = desk.temp / (W.LEFTOVER_PREFIX + "other")
    other.mkdir()
    (other / W.TASK_FILE).write_text('["LOG-1"]', encoding="utf-8")
    (other / W.ACCOUNT_FILE).write_text(str(desk.book), encoding="utf-8")
    said, acks = desk.push()
    assert said is None and acks[-1][0] == "success" and _docs(desk.book) == ["IV1", "IV2", "IV9"]
    assert other.exists()                                   # 认不出是哪件的，原样留着


# ---------------- 写进去了、Express 一直占着没读回成（D-193） ----------------


@pytest.fixture
def held(desk, monkeypatch):
    """写完那一刻 Express 占住表；``held.free()`` 放开，``held.right`` 改成 False = 放开后读回也不对。"""
    from companion import account_lock

    state = SimpleNamespace(taken=False, right=True, reads=0)
    clock = [0.0]
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda _dir, names: list(names) if state.taken else [])
    monkeypatch.setattr(W.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + max(seconds, 0.01)))
    monkeypatch.setattr(W.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(worker, "_unread_checks", {})
    monkeypatch.setattr(worker, "_unread_misses", {})

    def write(payload, account_dir, **kwargs):
        desk.writes.append("IV9")
        rec = W.Recorder(account_dir)
        rec.append("ARTRN", {"DOCNUM": "IV9"})

        def verify(applied):
            state.reads += 1
            if state.reads == 1:
                state.taken = True
            if state.taken or not state.right:
                raise ValueError("not found by its index")

        W.commit(rec, verify=verify)
        return DbfWriteResult(True, docnum="IV9")

    monkeypatch.setattr(dbf_writer, "write_purchase", write)
    return state


def test_a_document_that_could_not_be_read_back_is_only_reported_written_once_it_has_been(desk, held):
    """占着：按「结果不明」等，不写第二张、不报成功；放开后补核对了才报成功，单号同一张。"""
    for _ in range(2):
        said, acks = desk.push()
        assert said == "waiting_lock" and acks[-1][2] == "waiting_lock" and _unknown(acks) == {"docnum": "IV9", "why": "not_read_back"}
    reads = held.reads
    held.taken = False
    said, acks = desk.push()
    assert said is None and acks[-1][:2] == ("success", "IV9") and held.reads == reads + 1
    said, acks = desk.push()   # 又来一次：普通的「写过了」
    assert acks[-1][:2] == ("success", "IV9") and held.reads == reads + 1
    assert desk.writes == ["IV9"] and _docs(desk.book) == ["IV1", "IV2", "IV9"]


@pytest.mark.parametrize("why", ["wrong", "restarted"])
def test_a_document_that_does_not_match_or_can_no_longer_be_checked_goes_to_a_person(desk, held, why):
    desk.push()
    held.taken = False
    if why == "wrong":
        held.right = False
    else:
        worker._unread_checks.clear()   # CC 重启过：核对只在内存里
    for _ in range(2):
        said, acks = desk.push()
        assert said == "needs_review" and _unknown(acks) == {"docnum": "IV9", "why": "not_read_back"}
    assert desk.writes == ["IV9"] and _docs(desk.book) == ["IV1", "IV2", "IV9"]


def _wrong_after_express(desk, held, monkeypatch, meanwhile):
    """写完被占、放开后读回不对；``meanwhile`` = 占着那段时间里账套发生了什么。"""
    from companion import account_lock

    looks = []

    def tables(_dir, names):
        if held.taken:
            looks.append(1)
            if len(looks) == 3:
                held.taken, held.right = False, False
                meanwhile()
        return list(names) if held.taken else []

    monkeypatch.setattr(account_lock, "exclusive_tables", tables)
    with pytest.raises(ValueError) as failed:
        dbf_writer.write_purchase({}, desk.book)
    return failed.value.undone


def test_a_wrong_document_is_undone_after_express_let_go_when_the_rows_are_still_ours(desk, held, monkeypatch):
    assert _wrong_after_express(desk, held, monkeypatch, lambda: None) is True
    assert _docs(desk.book) == ["IV1", "IV2"]


def test_rows_that_moved_while_express_held_the_tables_are_not_undone(desk, held, monkeypatch):
    """占着的时候压缩过表：那个行号已是别人的单，撤会删掉别人的（独立复审 12-28）。"""
    assert _wrong_after_express(desk, held, monkeypatch, lambda: _retitle(desk.book, 3, "HP5")) is False
    assert _docs(desk.book) == ["IV1", "IV2", "HP5"]


def test_a_document_someone_changed_meanwhile_is_not_taken_back():
    meta = SimpleNamespace(fields=["DOCNUM", "DOCSTAT", "NETAMT"])
    op = "A|ARTRN|DOCNUM=495639;DOCSTAT=4E;NETAMT=" + b"    107.00".hex().upper()

    class Row(dict):
        _meta = meta

    def why(monkey, **now):
        with monkey.context() as patch:
            patch.setattr(W.dbf, "is_deleted", lambda _r: False)
            return W._changed_head(Row({"DOCNUM": "IV9", "DOCSTAT": "N", "NETAMT": 107.0, **now}), op)

    monkey = pytest.MonkeyPatch()
    assert why(monkey, DOCNUM="", DOCSTAT="", NETAMT=None) is None   # 刚追加、还没填值就断了：是我们的，照撤
    assert why(monkey) is None and "DOCSTAT" in why(monkey, DOCSTAT="C") and "NETAMT" in why(monkey, NETAMT=214.0)


def test_while_it_is_not_read_back_no_other_computer_may_write_it(desk, held, monkeypatch):
    """补核之前账套找不到、出了意外：回执也带「可能已写」，服务端只派回这台。"""
    desk.push()
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: (_ for _ in ()).throw(RuntimeError("boom")))
    said, acks = desk.push()
    assert _unknown(acks) == {"docnum": "IV9", "why": "not_read_back"} and desk.writes == ["IV9"]
    from companion import account_write_lock

    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(desk.book), account_set="A", account_company="", has_selection=lambda: True))
    monkeypatch.setattr(account_write_lock, "held", lambda _dir: (_ for _ in ()).throw(account_write_lock.Busy("x")))
    said, acks = desk.push()
    assert said == "waiting_lock" and _unknown(acks) == {"docnum": "IV9", "why": "not_read_back"} and desk.writes == ["IV9"]


def test_killed_right_after_an_unread_write_it_is_still_not_reported_as_written(desk, held, monkeypatch):
    """没读回成的单，提交标记之后、写账线补记之前断了：登记 / 写入目录里已写明没核成，再来不报成功（复审 12-28）。"""
    real = W._remember_task
    monkeypatch.setattr(W, "_remember_task", lambda *a: (_ for _ in ()).throw(_Killed()))
    with pytest.raises(_Killed):
        desk.push()
    monkeypatch.setattr(W, "_remember_task", real)
    W.take_unread()
    held.taken = False
    for _ in range(2):
        said, acks = desk.push()
        assert acks[-1][0] == "failed" and _unknown(acks) == {"docnum": "IV9", "why": "not_read_back"}
    assert _docs(desk.book) == ["IV1", "IV2", "IV9"]


def test_an_unread_document_nothing_on_disk_remembers_is_still_not_written_twice(desk, held, monkeypatch):
    """登记与写入目录都没存上（盘满）：内存里还留着核对，照样补核、不写第二张（复审 12-28）。"""
    with monkeypatch.context() as full:
        full.setattr(task_journal, "remember", lambda *a, **k: False)
        desk.push()
        for folder in desk.folders():
            W._remove(folder)
        said, acks = desk.push()
        assert said == "waiting_lock" and desk.writes == ["IV9"]
    held.taken = False
    said, acks = desk.push()
    assert said is None and acks[-1][:2] == ("success", "IV9") and _docs(desk.book) == ["IV1", "IV2", "IV9"]


def test_a_table_that_never_opens_though_nobody_holds_it_goes_to_a_person_in_the_end(desk, held, monkeypatch):
    desk.push()
    held.taken = False
    monkeypatch.setattr(W, "read_unread", lambda *_a: None)
    said = [desk.push()[0] for _ in range(worker.BUSY_MAX_WAITS)]
    assert set(said[:-1]) == {"waiting_lock"} and said[-1] == "needs_review" and desk.writes == ["IV9"]


@pytest.mark.parametrize("right", [True, False])
def test_a_void_not_read_back_keeps_its_mark_and_is_done_again_only_after_a_restart(desk, held, monkeypatch, right):
    """作废没核成：再来照样带「可能已写」、放开后补核；CC 重启过才重做一遍（已作废的由 ``dbf_void`` 认出来）。"""
    from companion import dbf_void

    monkeypatch.setattr(dbf_void, "void_stock_entry", dbf_writer.write_purchase)
    monkeypatch.setattr(W, "_note_task", lambda *a: None)   # 作废不追加单头，写入目录里没有任务
    task = SimpleNamespace(id="LOG-1", payload={"direction": "stock", "action": "void", "account_set": "A", "payload_version": 8}, invoice_no="X")

    def push():
        queue = _Queue()
        return worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue, task), queue.acks

    for _ in range(2):
        said, acks = push()
        assert said == "waiting_lock" and _unknown(acks)["why"] == "not_read_back" and task_journal.written("LOG-1") is None
    assert desk.writes == ["IV9"]
    held.taken, held.right = False, right
    if not right:   # 核出不对：服务端重派的每一次都照样说不对，不因为单头已作废就报成功（复审 12-28）
        for _ in range(worker.UNREAD_MISSES):
            said, acks = push()
            assert said == "needs_review" and _unknown(acks)["why"] == "not_read_back" and desk.writes == ["IV9"]
        return
    said, acks = push()
    assert said is None and acks[-1][:2] == ("success", "IV9") and desk.writes == ["IV9"]
