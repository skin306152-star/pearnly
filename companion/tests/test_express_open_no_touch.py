# -*- coding: utf-8 -*-
"""Express 开着这本账套时照写（12-03 照写，替换 11-12 的「开着就一字节不动」）。

旧做法：worker 写前把本次要写的表逐张独占试开（``account_lock.busy_tables``），Express 单据窗口共享开着也判占用、整单等——
因为旧写法要整表备份、独占重建索引、失败整表拷回（拷回会抹掉 Express 同时存的单，11-12 事故）。
照写起各写路都走共享增量写（``shared_write.commit``：不备份、不重建索引，按撤销日志只撤自己写的行）：worker 不再先探，
共享打开着照写；只有表被**独占**（Express 重算 / 期末 / 重建索引）时，写路自己在写前探到（``account_lock.exclusive_tables``）、
一字节不动、回「等账套」（各写路单测与 ``test_recorder.py::test_an_exclusive_open_touches_nothing``）。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import dbf
import pytest

from companion import account_lock, dbf_schema as S, dbf_writer as W, worker, write_retry
import party_present
from test_dbf_writer import _payload, _rows, datat  # noqa: F401  合成账套夹具与载荷

EXPRESS_DOC = "RR581231-777"   # Express 里的人在我们写的同时保存的那张单


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append({"ok": True, "docnum": extracted_invoice_no})
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append({"ok": False, "error_code": error_code, "outcome": outcome})
        return True


def _held_by_express(*names):
    """假装这几张表被别处占着（DBF 与 CDX 都打不开，共享冲突 32）；别的文件都能打开。monkeypatch 到 ``account_lock._shared_error``
    即「独占打开」（照写只拦这种）。"""
    held = {name.upper() for name in names}

    def error(path):
        return 32 if Path(path).stem.upper() in held else 0

    return error


def _snapshot(account_dir) -> dict:
    return {path.name: path.read_bytes() for path in sorted(Path(account_dir).iterdir()) if path.is_file()
            and path.name not in ("PEARNLY.LCK", "PEARNLY.DOCNO")}   # CC 自己的旁路文件（写者锁、发号水位），不是账


def _run(monkeypatch, account_dir, *, attended, direction="purchase"):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(account_dir), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    cfg = SimpleNamespace(default_depcod="", ui_lang="en")
    task = SimpleNamespace(id="CWP-OPEN-1", payload={**_payload(), "direction": direction}, invoice_no="INV-9001",
                           attended=attended)
    party_present.ensure(account_dir, task.payload, direction)
    outcome = worker._handle_dbf_task(cfg, queue, task)
    return outcome, queue.acks



_WRITERS = {   # 方向 → (模块, 写函数, 载荷补充)
    "purchase": ("companion.dbf_writer", "write_purchase", {}),
    "sales": ("companion.dbf_sales", "write_sale", {}),
    "stock": ("companion.dbf_stock", "write_stock_entry", {"doctype": "OU"}),
    "transfer": ("companion.dbf_transfer", "write_transfer", {"doctype": "RL"}),
    "void": ("companion.dbf_void", "void_stock_entry", {"doctype": "OU", "action": "void"}),
    "receipt": ("companion.dbf_receipt", "write_receipt", {}),
}


def _no_probe(*a, **k):
    raise AssertionError("worker 不应在写前探占用（照写：独占检测在 shared_write.commit 里）")


@pytest.mark.parametrize("kind", sorted(_WRITERS))
def test_every_direction_goes_to_its_writer_without_a_probe_first(datat, monkeypatch, kind):
    """Express 共享开着（旧探法会判占用）：worker 一律直接交给写路，不先探、不先等。"""
    import importlib

    module, name, extra = _WRITERS[kind]
    monkeypatch.setattr(account_lock, "is_account_busy", _no_probe)
    monkeypatch.setattr(account_lock, "exclusive_tables", _no_probe)   # 写路自己在 commit 里探；这里换掉写路，worker 不该碰
    written = []
    monkeypatch.setattr(importlib.import_module(module), name,
                        lambda payload, account_dir, **k: written.append(k) or W.DbfWriteResult(True, docnum="X0000001"))
    direction = {"transfer": "stock", "void": "stock"}.get(kind, kind)
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(datat), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    task = SimpleNamespace(id=f"CWP-OPEN-{kind}", payload={**_payload(), "direction": direction, **extra},
                           invoice_no="INV-9001", attended=False)
    party_present.ensure(datat, task.payload, direction)
    outcome = worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue, task)
    assert outcome is None and len(written) == 1 and queue.acks[-1]["ok"] is True
    assert "index_batch" not in written[0]          # 批末重建主档索引已去掉


def test_a_writer_that_finds_the_tables_held_exclusively_is_reported_as_waiting(datat, monkeypatch):
    """写路在 commit 写前探到独占（``W.Busy`` → ``ERR_WAITING_LOCK``）：worker 按「等账套」回报，不烧重试次数。"""
    monkeypatch.setattr(W, "write_purchase", lambda payload, account_dir, **k: W.DbfWriteResult(
        False, error="the account set is held exclusively", error_code=W.ERR_WAITING_LOCK))
    outcome, acks = _run(monkeypatch, datat, attended=False)
    assert outcome == "waiting_lock"
    assert acks[-1] == {"ok": False, "error_code": W.ERR_WAITING_LOCK, "outcome": "waiting_lock"}


# ---------------- 独占检测（保留）：只在表被独占打开时等 ----------------


def test_exclusive_tables_names_only_tables_that_cannot_be_opened_shared(tmp_path, monkeypatch):
    """以共享增量写自己的方式（读写 + 共享读写）试开：Express 单据窗口共享打开着的表开得了（不报），独占打开的报。"""
    for name in ("ISRUN.DBF", "ISRUN.CDX", "ARTRN.DBF", "ARTRN.CDX", "GLJNLIT.DBF"):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(account_lock, "_shared_error", lambda path: {"ARTRN.CDX": 32, "GLJNLIT.DBF": 33}.get(Path(path).name, 0))
    assert account_lock.exclusive_tables(tmp_path, ("ISRUN", "ARTRN", "GLJNLIT", "ARRCPIT")) == ["ARTRN", "GLJNLIT"]
    monkeypatch.setattr(account_lock, "_shared_error", lambda path: 2)       # 别的错误（找不到等）不算
    assert account_lock.exclusive_tables(tmp_path, ("ISRUN", "ARTRN")) == []
    assert account_lock.exclusive_tables("", ("ISRUN",)) == []


def test_an_undo_keeps_what_express_saved_meanwhile(datat, monkeypatch):
    """以前的风险（写前整表备份之后别人存的行，整表回滚会抹掉）随进货改记录式写入消失：写进去之后读回不符，按撤销日志只撤我们这一笔，
    Express 里的人同时存的那张单留着（W1）。"""
    from companion import shared_write as SW

    real = SW.apply

    def express_saves_first(account_dir, ops):
        table = dbf.Table(str(Path(account_dir) / "APTRN.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            table.append({"DOCNUM": EXPRESS_DOC, "SUPCOD": "S001"})
        finally:
            table.close()
        return real(account_dir, ops)

    monkeypatch.setattr(SW, "apply", express_saves_first)
    monkeypatch.setattr(W, "_verify", lambda *a, **k: (_ for _ in ()).throw(W._WriteError("readback", W.ERR_VERIFY)))
    res = W.write_purchase(_payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat))
    assert not res.ok and res.error_code == W.ERR_VERIFY
    assert [r for r in _rows(datat, "APTRN", DOCNUM=EXPRESS_DOC) if not dbf.is_deleted(r)]
    assert not [r for r in _rows(datat, "APTRN") if not dbf.is_deleted(r) and r.DOCNUM.strip() != EXPRESS_DOC]


# ---------------- 撞在单号上：本机立即重新计划重试（12-04 自动补齐连录：一张最多撞 10 轮约 5 分钟） ----------------


def _number_taken(text="the account set changed while writing (ISRUN:25:DOCNUM)"):
    return W.DbfWriteResult(False, error=text, error_code=W.ERR_WAITING_LOCK)


@pytest.mark.parametrize("text", [
    "ISRUN:25:DOCNUM",                                                    # 计数器比对后改撞上
    "the account set changed while writing (ARTRN:812:DOCNUM taken), nothing kept",   # 取号之后别人用了同号
    "ARTRN:813:DOCNUM pending",                                           # 别人正在存（空白行）
    "the receipt number was used by another writer meanwhile (ARTRN:9:DOCNUM taken RE0000072), nothing kept",
    "GLJNL:40:VOUCHER taken",                                             # POS 凭证号
])
def test_a_number_taken_meanwhile_is_replanned_here_at_once(datat, monkeypatch, text):
    calls, pauses = [], []
    results = iter([_number_taken(text), _number_taken(text), W.DbfWriteResult(True, docnum="IV0000135")])
    monkeypatch.setattr(W, "write_purchase", lambda payload, account_dir, **k: calls.append(1) or next(results))
    monkeypatch.setattr(write_retry.time, "sleep", pauses.append)
    outcome, acks = _run(monkeypatch, datat, attended=False)
    assert outcome is None and acks == [{"ok": True, "docnum": "IV0000135"}]   # 一次回执，不回服务端歇 30 秒
    assert len(calls) == 3 and len(pauses) == 2 and all(1.0 <= p <= 3.0 for p in pauses)


def test_quick_retries_stop_after_three_and_then_wait_for_the_server(datat, monkeypatch):
    calls = []
    monkeypatch.setattr(W, "write_purchase", lambda payload, account_dir, **k: calls.append(1) or _number_taken())
    monkeypatch.setattr(write_retry.time, "sleep", lambda s: None)
    outcome, acks = _run(monkeypatch, datat, attended=False)
    assert len(calls) == 1 + write_retry.QUICK_RETRIES
    assert outcome == "waiting_lock" and acks[-1]["error_code"] == W.ERR_WAITING_LOCK


@pytest.mark.parametrize("text", [
    "the account set is held exclusively in Express (ARTRN), nothing touched",   # 被独占：等 Express 做完，本机重试无用
    "row busy STMAS:1",                                                         # 这一行正被人锁着（Express 打开在改）
])
def test_other_waits_are_not_retried_here(datat, monkeypatch, text):
    calls = []
    monkeypatch.setattr(W, "write_purchase", lambda payload, account_dir, **k: calls.append(1) or _number_taken(text))
    monkeypatch.setattr(write_retry.time, "sleep", lambda s: pytest.fail("must not wait here"))
    outcome, _acks = _run(monkeypatch, datat, attended=False)
    assert len(calls) == 1 and outcome == "waiting_lock"


def test_a_balance_changed_meanwhile_is_re_planned_here(datat, monkeypatch):
    """结存 / 批次链被改（比对后改撞上）：同单号撞上一样本机立即重新计划（A层接手6，主会话 12-05），到上限才回服务端。"""
    calls = []
    monkeypatch.setattr(W, "write_purchase", lambda payload, account_dir, **k: calls.append(1) or _number_taken("STMAS:1:MREMBAL"))
    monkeypatch.setattr(write_retry.time, "sleep", lambda s: None)
    outcome, acks = _run(monkeypatch, datat, attended=False)
    assert len(calls) == 1 + write_retry.QUICK_RETRIES
    assert outcome == "waiting_lock" and acks[-1]["error_code"] == W.ERR_WAITING_LOCK


def test_only_the_last_attempts_unmarked_balances_go_back(datat, monkeypatch):
    from companion import glbal_mark

    results = iter([_number_taken(), W.DbfWriteResult(True, docnum="RR0000001")])

    def write(payload, account_dir, **k):
        res = next(results)
        glbal_mark._note("1111|A|1: attempt " + ("ok" if res.ok else "taken"))
        return res

    monkeypatch.setattr(W, "write_purchase", write)
    monkeypatch.setattr(write_retry.time, "sleep", lambda s: None)
    seen = {}
    real = worker._push_meta
    monkeypatch.setattr(worker, "_push_meta", lambda res, *a, **k: seen.setdefault("meta", real(res, *a, **k)))
    _run(monkeypatch, datat, attended=False)
    assert seen["meta"].get("glbal_unmarked") == ["1111|A|1: attempt ok"]
