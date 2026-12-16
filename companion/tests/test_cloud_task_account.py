# -*- coding: utf-8 -*-
"""云端成员不写没带账套的写账件（主会话 12-01）：既没 account_set 也没 account_uid → 不落到成员默认账套（那本是 CC 自动挑的）；
带 account_uid 不符 → 退回队列；本地成员照旧兜底到默认账套。"""
from __future__ import annotations

from types import SimpleNamespace

from companion import device_facts, worker
from companion.secret_store import ExpressSettings

DEFAULT = ExpressSettings(method="dbf", express_root="D:\\u\\ExpressI-Cloud", express_exe="",
                          account_dir="D:\\u\\ExpressI-Cloud\\NBP2568", account_company="Other Co",
                          account_set="D:\\u\\ExpressI-Cloud\\NBP2568", account_set_row=1)


def _cfg(profile_id):
    return SimpleNamespace(profile_id=profile_id, method="dbf", express_root=DEFAULT.express_root, express_exe="",
                           account_dir=DEFAULT.account_dir, account_company=DEFAULT.account_company,
                           account_set=DEFAULT.account_set, account_set_row=1, authorized_roots=[],
                           default_depcod="", ui_lang="en")


CLOUD, LOCAL = _cfg("cloud-testerp.pearnly.com"), _cfg("profile-1")


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, **kw):
        self.acks.append(("success", task_id))
        return True

    def ack_failure(self, task_id, error, error_code="", outcome="failed", **kw):
        self.acks.append(("failed", task_id, error_code, outcome))
        return True


def _handle(monkeypatch, cfg, payload, uid="0c9a53f6-0000000000000005"):
    from companion import dbf_writer
    from companion.write_result import DbfWriteResult

    writes = []
    monkeypatch.setattr(dbf_writer, "write_purchase",
                        lambda payload, account_dir, **kw: writes.append(account_dir) or DbfWriteResult(True, docnum="RR-1"))
    monkeypatch.setattr(device_facts, "file_uid", lambda path, api=None: uid)
    queue = _Queue()
    outcome = worker._handle_dbf_task(cfg, queue, SimpleNamespace(id="T-1", payload={"direction": "purchase", **payload},
                                                                   invoice_no="X"))
    return outcome, queue.acks, writes


def test_a_cloud_member_never_writes_a_job_without_account_set_or_uid(monkeypatch):
    assert worker._task_settings(CLOUD, {}) is None
    assert worker.task_account_dir(CLOUD, {}) == ""
    outcome, acks, writes = _handle(monkeypatch, CLOUD, {})
    assert writes == [] and acks == [("failed", "T-1", "NO_ACCOUNT_SELECTION", "failed")] and outcome == "failed"


def test_a_cloud_member_with_only_a_different_uid_sends_the_job_back(monkeypatch):
    outcome, acks, writes = _handle(monkeypatch, CLOUD, {"account_uid": "c8d5876c-0000000000002a3b"})
    assert writes == [] and outcome == "waiting_lock" and acks[0][2] == worker.ERR_ACCOUNT_UID_MISMATCH


def test_a_cloud_member_with_the_matching_uid_writes_as_before(monkeypatch):
    outcome, acks, writes = _handle(monkeypatch, CLOUD, {"account_uid": "0C9A53F6-0000000000000005"})
    assert writes == [DEFAULT.account_dir] and acks == [("success", "T-1")]


def test_a_local_member_still_falls_back_to_its_default_account_set(monkeypatch):
    assert worker._task_settings(LOCAL, {}).account_dir == DEFAULT.account_dir
    assert worker.task_account_dir(LOCAL, {}) == DEFAULT.account_dir
    outcome, acks, writes = _handle(monkeypatch, LOCAL, {})
    assert writes == [DEFAULT.account_dir] and acks == [("success", "T-1")]
