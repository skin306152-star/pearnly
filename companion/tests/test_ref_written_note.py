"""票号超出 Express 参考号栏、缩过才写进去的（M22，12-24）：回执与活动日志说写成了什么；没缩过的一个字不多。"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import test_operator_host as host_base
from companion import ref_numbers, worker
from test_dbf_writer import _payload, datat  # noqa: F401  合成账套夹具与载荷
from test_write_timeout_busy import _fresh, _run  # noqa: F401

LONG, SHORT = "G0012-69-0045871", "G0012690045871"


@pytest.mark.parametrize("payload,operator,expected", [
    ({"ref_no": LONG}, False, {LONG: SHORT}),                                   # 没写方向 = 进项
    ({"direction": "purchase", "ref_no": f" {LONG} "}, True, {LONG: SHORT}),
    ({"direction": "purchase", "ref_no": "INV-9001"}, False, {}),
    ({"direction": "stock", "doctype": "OU", "ref_no": LONG}, False, {LONG: SHORT}),
    ({"direction": "stock", "doctype": "TK", "ref_no": LONG}, False, {}),       # 盘点、调拨的参考号栏留空
    ({"direction": "stock", "doctype": "RL", "ref_no": LONG}, False, {}),
    ({"direction": "stock", "action": "void", "doctype": "OU", "ref_no": LONG}, False, {}),
    ({"direction": "sales", "ref_no": LONG}, False, {}),                        # 直写销项超长不写，走不到写成
    ({"direction": "sales", "ref_no": LONG}, True, {}),                         # 代录销项进 30 字节的栏，放得下
    ({"direction": "sales", "ref_no": "INV-2569/12-000124-ABCDEFGH-01234"}, True,
     {"INV-2569/12-000124-ABCDEFGH-01234": "INV256912000124ABCDEFGH01234"}),
    ({"direction": "receipt", "ref_no": LONG}, False, {}),
    ({}, False, {}),
])
def test_what_was_written_instead(payload, operator, expected):
    assert ref_numbers.written_note(payload, operator=operator) == expected


def _direct(monkeypatch, account_dir, ref_no):
    seen, said = [], []
    monkeypatch.setattr(worker, "activity", lambda key, **fmt: said.append((key, fmt.get("written"))))
    monkeypatch.setattr("test_write_timeout_busy._payload", lambda: {**_payload(), "ref_no": ref_no})
    monkeypatch.setattr("test_express_open_no_touch._Queue.ack_success",
                        lambda self, _id, meta=None, **_k: seen.append(meta) or self.acks.append({"ok": True}))
    assert _run(monkeypatch, account_dir, f"CWP-REF-{ref_no[:4]}")[0] is None
    return seen[-1], said


def test_a_direct_purchase_reports_the_number_express_holds(datat, monkeypatch):
    meta, said = _direct(monkeypatch, datat, LONG)
    assert meta["notes"]["ref_written"] == {LONG: SHORT}
    assert ("log_ref_written", SHORT) in said


def test_a_number_that_fits_says_nothing(datat, monkeypatch):
    meta, said = _direct(monkeypatch, datat, "INV-9001")
    assert "ref_written" not in (meta.get("notes") or {}) and all(key != "log_ref_written" for key, _w in said)


def test_operator_entry_reports_it_only_when_saved(monkeypatch, tmp_path):
    from companion.express_operator import host as host_module

    results = iter([{"status": "saved", "docnum": "RR0000007", "meta": {}},
                    {"status": "human", "reason": "negative_stock", "detail": "x", "meta": {}}])
    monkeypatch.setattr(host_module, "host", lambda notify=None: SimpleNamespace(settle_book=lambda *_a: None, handle=lambda *_a, **_k: next(results)))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(worker.task_journal, "remember", lambda *_a: None)
    said = []
    monkeypatch.setattr(worker, "activity", lambda key, **_k: said.append(key))
    qc = host_base.Queue()
    st = host_base.express_settings(str(tmp_path), exe=r"\\s\ExpressI.exe")
    task = SimpleNamespace(id="t1", payload={"direction": "purchase", "ref_no": LONG}, invoice_no="")
    for _ in range(2):
        worker._handle_operator_task(SimpleNamespace(ui_lang="zh"), qc, task, st)
    assert qc.acks[0][3]["notes"] == {"ref_written": {LONG: SHORT}} and said == ["log_ref_written", "log_recorded"]
    assert len(qc.acks) == 2
