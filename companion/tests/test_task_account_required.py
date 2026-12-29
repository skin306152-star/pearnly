# -*- coding: utf-8 -*-
"""写账任务必须带账套（用户 12-01：「不带账套的写账任务，一律拒绝」，docs/work/2026-12-02-write-needs-ledger-评估.md）。

任何成员（本地、云端）收到没带 ``account_set`` 的 Express 写账件：不写、回 ``NO_ACCOUNT_SELECTION`` 转人工，不落到成员默认账套；
只带文件号 ``account_uid`` 的也一样，且不走「文件号不符退回队列」。带了账套的照旧按授权根 + 登录清单核对。"""

from types import SimpleNamespace

import pytest

from companion import task_journal, worker


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append(("success", task_id, extracted_invoice_no, None, meta))
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", task_id, error_code, outcome, meta))
        return True


def _member(profile_id="P1"):
    """一个设了默认账套的成员（以前没带账套的件就写进这本）。"""
    return SimpleNamespace(
        profile_id=profile_id, method="dbf", express_root="S:\\2569", express_exe="",
        account_dir="S:\\2569\\HOME", account_company="HOME CO", account_set="S:\\2569\\HOME",
        account_set_row=1, authorized_roots=["S:\\2568"], default_depcod="", ui_lang="en",
    )


@pytest.fixture
def writes(monkeypatch):
    from companion import dbf_writer
    from companion.write_result import DbfWriteResult

    done = []

    def write_purchase(payload, account_dir, **kwargs):
        done.append(account_dir)
        return DbfWriteResult(True, docnum="RR-1")

    monkeypatch.setattr(dbf_writer, "write_purchase", write_purchase)
    monkeypatch.setattr(worker, "uid_mismatch", lambda expected, account_dir, uid_of=None: False)
    return done


def _handle(cfg, payload, task_id="T-1"):
    queue = _Queue()
    outcome = worker._handle_dbf_task(cfg, queue, SimpleNamespace(id=task_id, payload=payload, invoice_no="X"))
    return outcome, queue.acks


@pytest.mark.parametrize("profile_id", ["P1", "cloud-1"])
def test_a_task_without_an_account_set_is_never_written_into_the_member_default(writes, profile_id):
    outcome, acks = _handle(_member(profile_id), {"direction": "purchase"})
    assert writes == []
    assert outcome == "failed"
    assert acks == [("failed", "T-1", "NO_ACCOUNT_SELECTION", None, None)]


def test_a_task_with_only_a_file_id_is_refused_and_not_sent_back_to_the_queue(writes):
    outcome, acks = _handle(_member(), {"direction": "purchase", "account_uid": "abc"})
    assert writes == []
    assert outcome == "failed"
    assert acks[0][2] == "NO_ACCOUNT_SELECTION" and acks[0][3] is None   # 不是 ERR_ACCOUNT_UID_MISMATCH / waiting_lock


def test_operator_entry_into_express_without_an_account_set_is_refused_too(writes, monkeypatch):
    monkeypatch.setattr(worker, "_handle_operator_task", lambda *a, **k: pytest.fail("operator must not run"))
    outcome, acks = _handle(_member(), {"direction": "purchase", "entry_mode": "operator"})
    assert outcome == "failed" and acks[0][2] == "NO_ACCOUNT_SELECTION"


def test_operator_entry_into_another_target_does_not_need_an_express_account_set(writes, monkeypatch):
    seen = []
    monkeypatch.setattr(worker, "_handle_operator_task", lambda cfg, qc, task, st, since=None: seen.append(st) or None)
    payload = {"direction": "purchase", "entry_mode": "operator", "operator": {"target": "mrerp"}}
    outcome, acks = _handle(_member(), payload)
    assert seen == [None] and acks == []


def test_a_task_already_written_still_answers_with_its_receipt(writes):
    task = SimpleNamespace(id="T-done", payload={"direction": "purchase"}, invoice_no="X")
    task_journal.remember(task_journal.key_of(task), {"docnum": "RR-9", "line_modes": None, "meta": {}})
    queue = _Queue()
    worker._handle_dbf_task(_member(), queue, task)
    assert writes == [] and queue.acks[0][0] == "success" and queue.acks[0][2] == "RR-9"


def test_a_task_naming_the_member_default_without_a_root_is_written_there(writes):
    outcome, acks = _handle(_member(), {"direction": "purchase", "account_set": "s:/2569/home/"})
    assert outcome is None and writes == ["S:\\2569\\HOME"] and acks[0][0] == "success"


def test_a_task_naming_another_set_without_a_root_is_refused(writes):
    outcome, acks = _handle(_member(), {"direction": "purchase", "account_set": "S:\\2569\\OTHER"})
    assert writes == [] and acks[0][2] == "NO_ACCOUNT_SELECTION"


def test_the_resolvers_never_fall_back_to_the_member_default():
    cfg = _member()
    for payload in ({}, {"account_uid": "abc"}, {"account_root": "S:\\2569"}, {"account_set": "  "}):
        assert worker._task_settings(cfg, payload) is None
        assert worker.task_account_dir(cfg, payload) == ""


@pytest.mark.parametrize("payload, code, line", [
    ({"direction": "stock"}, "STOCK_INSUFFICIENT", "库存单未写入 Express：Express 库存不足"),
    ({"direction": "sales", "pos": {"cash": 1}}, "PERIOD_LOCKED", "收银日汇总未写入 Express：会计期间已在 Express 关账"),
    ({}, "SOMETHING_NEW", "采购发票未写入 Express。"),
])
def test_the_activity_log_names_the_document_and_the_reason_in_the_users_language(monkeypatch, payload, code, line):
    """以前一律「发票录入失败：<英文原文>」（12-11 记）：写哪种单、为什么；没有对应说法的码不露码。"""
    from companion import i18n, worker

    said = []
    monkeypatch.setattr(worker, "activity", lambda key, lang, **fmt: said.append(i18n.t(key, lang, **fmt)))
    worker._note_failed(payload, code, "zh")
    assert said == [line]


@pytest.mark.parametrize("error, line", [
    ("deferred input VAT account '1155-02' (ISINFO.ACCNUM28) is not postable",
     "采购发票未写入 Express：未到期进项税科目 1155-02 在 Express 中不能记账，请在 Express 中改为可记账的科目"),
    ("customer 'C001' has no receivable account and ISINFO.ACCNUM02 is empty",
     "采购发票未写入 Express：应收科目 在 Express 中不能记账，请在 Express 中改为可记账的科目"),
    ("cash account '11-01' is not a postable account", "采购发票未写入 Express：所选科目 11-01 在 Express 中不能记账，请另选科目"),
    ("something new", "采购发票未写入 Express：所选科目在 Express 中不能记账，请另选科目"),
])
def test_an_account_that_cannot_be_posted_is_named_in_the_log(monkeypatch, error, line):
    """W11（用户 12-22 定，12-24）：日志与网页同一句，说清是哪个科目、自己选的还是账套设置的。回报服务端的原文不变。"""
    from companion import i18n, worker

    said = []
    monkeypatch.setattr(worker, "activity", lambda key, lang, **fmt: said.append(i18n.t(key, lang, **fmt)))
    worker._note_failed({}, "ACCOUNT_NOT_POSTABLE", "zh", error)
    assert said == [line]
