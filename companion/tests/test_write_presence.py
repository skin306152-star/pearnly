# -*- coding: utf-8 -*-
"""写单期间照常报在线（12-10，1.12.27）：写一张单超过服务端在线窗口（180 秒）时，旁路线程按间隔发与空闲时同形的瘦身心跳；
服务端没给「没变」许可、MR.ERP 成员不发；报不上不影响写单；写完线程停。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from companion import write_presence


class _Client:
    def __init__(self, sent, fail=False):
        self.sent, self.fail = sent, fail

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def health(self, **fields):
        self.sent.append(fields)
        if self.fail:
            raise OSError("network down")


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
    with write_presence.keep_present(_cfg(), {"unchanged_ok": True}, interval=0.05, factory=lambda cfg: _Client(sent)):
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


def test_nothing_is_sent_without_the_unchanged_permit_or_for_mrerp_members():
    sent = []
    for cfg, state in ((_cfg(), {}), (_cfg(), {"unchanged_ok": False}), (_cfg(kind="folder"), {"unchanged_ok": True})):
        with write_presence.keep_present(cfg, state, interval=0.01, factory=lambda c: _Client(sent)):
            time.sleep(0.05)
    assert sent == []


def test_a_failing_report_never_breaks_the_write(monkeypatch):
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    with write_presence.keep_present(_cfg(), {"unchanged_ok": True}, interval=0.02, factory=lambda c: _Client(sent, fail=True)):
        time.sleep(0.1)
        done = "written"
    assert done == "written" and len(sent) >= 2


def test_a_short_write_sends_nothing(monkeypatch):
    monkeypatch.setattr("companion.worker._in_member_places", lambda cfg, path: True)
    sent = []
    with write_presence.keep_present(_cfg(), {"unchanged_ok": True}, interval=5, factory=lambda c: _Client(sent)):
        pass
    assert sent == []
