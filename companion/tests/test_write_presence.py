# -*- coding: utf-8 -*-
"""写单期间照常报在线（12-10，1.12.27）：写一张单超过服务端在线窗口（180 秒）时，旁路线程按间隔发与空闲时同形的瘦身心跳；
服务端没给「没变」许可、MR.ERP 成员不发；报不上不影响写单；写完线程停。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from companion import write_presence


class _Client:
    def __init__(self, sent, fail=False, tag=""):
        self.sent, self.fail, self.tag = sent, fail, tag

    def close(self):
        pass

    def health(self, **fields):
        self.sent.append(dict(fields, _to=self.tag))
        if self.fail == 401:
            raise _Rejected()
        if self.fail:
            raise OSError("network down")


class _Rejected(Exception):
    response = SimpleNamespace(status_code=401)


def _cfg(**extra):
    base = dict(kind="express", account_set="BIG", account_dir="C:/acct/BIG", account_company="X", account_set_row=3,
                method="direct", revenue_acc="4100", ar_acc="1130", vat_output_acc="2150", fallback_acc="", ap_acc="2100",
                vat_input_acc="1150", backend_url="https://x", bearer_token="t", companion_id="c",
                resolved_express_root=lambda: "C:/acct", places=None)
    base.update(extra)
    return SimpleNamespace(**base)


def test_a_long_write_keeps_reporting_slim_heartbeats_and_stops_after(monkeypatch):
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    with write_presence.keep_present([(_cfg(), {"unchanged_ok": True})], interval=0.05, factory=lambda cfg: _Client(sent)):
        time.sleep(0.32)
    count = len(sent)
    assert count >= 3
    time.sleep(0.15)
    assert len(sent) == count   # 写完即停
    beat = sent[0]
    assert beat["account_sets_unchanged"] is True and "account_sets" not in beat and "catalog" not in beat
    assert beat["selected"]["account_dir"] == "C:/acct/BIG" and beat["mapping"]["ar_acc"] == "1130"
    assert beat["companion_version"] and beat["max_payload_version"] >= 1
    assert not [t for t in threading.enumerate() if t.name == "write-presence"]


def test_nothing_is_sent_without_the_unchanged_permit():
    sent = []
    for cfg, state in ((_cfg(), {}), (_cfg(), {"unchanged_ok": False})):
        with write_presence.keep_present([(cfg, state)], interval=0.01, factory=lambda c: _Client(sent)):
            time.sleep(0.05)
    with write_presence.keep_present([], interval=0.01, factory=lambda c: _Client(sent)):
        time.sleep(0.03)
    assert sent == []


def test_a_failing_report_never_breaks_the_write(monkeypatch):
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    with write_presence.keep_present([(_cfg(), {"unchanged_ok": True})], interval=0.02, factory=lambda c: _Client(sent, fail=True)):
        time.sleep(0.1)
        done = "written"
    assert done == "written" and len(sent) >= 2


def test_a_short_write_sends_nothing(monkeypatch):
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    with write_presence.keep_present([(_cfg(), {"unchanged_ok": True})], interval=5, factory=lambda c: _Client(sent)):
        pass
    assert sent == []


def test_every_member_on_the_computer_reports_while_one_of_them_writes(monkeypatch):
    """写账线只有一条：写 Cowork 成员的单时 ERP 成员、MR.ERP 成员的心跳同样停着，各自都要报（code review 12-10）；
    MR.ERP 成员只报版本与能代录的目标；回 401 的成员不再报。"""
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    members = [(_cfg(profile_id="cowork"), {"unchanged_ok": True}), (_cfg(profile_id="erp"), {"unchanged_ok": True}),
               (_cfg(profile_id="mrerp", kind="folder"), {}), (_cfg(profile_id="gone"), {"unchanged_ok": True})]
    with write_presence.keep_present(members, interval=0.05,
                                     factory=lambda c: _Client(sent, fail=401 if c.profile_id == "gone" else False,
                                                               tag=c.profile_id)):
        time.sleep(0.28)
    by = {}
    for beat in sent:
        by.setdefault(beat["_to"], []).append(beat)
    assert len(by["cowork"]) >= 3 and len(by["erp"]) >= 3 and len(by["mrerp"]) >= 3
    assert len(by["gone"]) == 1   # 401 之后不再报
    folder = by["mrerp"][0]
    assert "account_sets_unchanged" not in folder and "selected" not in folder and folder["operator_targets"] is not None


def test_the_single_member_loop_reports_online_while_it_writes(monkeypatch):
    """单成员写账循环（``worker.run_poll_loop``）同样把写单包在报在线里（code review 12-10 第二轮）。"""
    import functools

    from companion import worker

    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    real = write_presence.keep_present
    monkeypatch.setattr(write_presence, "keep_present", functools.partial(real, interval=0.05,
                                                                          factory=lambda c: _Client(sent)))
    monkeypatch.setattr(worker, "_run_periodic", lambda cfg, qc, state, cb=None: state.update(unchanged_ok=True))
    monkeypatch.setattr(worker, "startup_recovery", lambda: None)
    monkeypatch.setattr(worker, "operator_controls", lambda qc: None)
    tasks = ["T1"]

    class _Queue:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def poll(self):
            return tasks.pop() if tasks else None

    monkeypatch.setattr(worker, "QueueClient", _Queue)
    written, rounds = [], {"n": 0}

    def handle(qc, task):
        time.sleep(0.3)
        written.append(task)

    def stop():
        rounds["n"] += 1
        return rounds["n"] > 3

    worker.run_poll_loop(_cfg(poll_interval_ms=1), handle_task=handle, should_stop=stop)
    assert written == ["T1"] and len(sent) >= 3 and sent[0]["account_sets_unchanged"] is True
