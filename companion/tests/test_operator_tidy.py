# -*- coding: utf-8 -*-
"""代录在本机留下的批次与截图（12-24）：批次记录不清；截图一张删不掉不挡别的。"""
from __future__ import annotations

import os
import time
from pathlib import Path

from companion.express_operator import contract as K
from companion.express_operator import evidence as E
from companion.express_operator import host as H
from companion.express_operator.batch import BatchState, BatchStore, DocState

DAY = 86400.0
PNG = "iVBORw0KGgo="


def _batch(store, name, *, status=K.BATCH_FINISHED, days=200.0, doc=None):
    fields = {"status": K.SAVED, "docnum": "RR1", **(doc or {})}
    store.save(BatchState(name, "x", "TEST", "d", [DocState("d1", "RR", {}, **fields)], status=status))
    at = time.time() - days * DAY
    os.utime(store.path(name), (at, at))


def test_batch_records_are_never_cleared(tmp_path):
    """作废过的空单号、自动处理过的事只有本机这一份（Cowork 的回执净化后不留），结果不明的再交来还要靠它先核账套。"""
    store = BatchStore(tmp_path / "batches")
    _batch(store, "done", days=900, doc={"voided": ["RR2"], "reports": [{"reason": "voided"}]})
    _batch(store, "unread", days=900, status=K.BATCH_STOPPED, doc={"status": K.SKIPPED, "recheck": True})
    _batch(store, "late", days=900, doc={"status": K.WAITING, "late_ack": "a1"})
    before = {name: store.path(name).read_bytes() for name in store.ids()}
    E.Evidence(tmp_path / "evidence", "done", batch_date="2020-01-01").save("d1", PNG)
    H.startup_tidy(tmp_path)
    assert {name: store.path(name).read_bytes() for name in store.ids()} == before and len(before) == 3
    assert E.Evidence(tmp_path / "evidence", "done").state("d1") == E.EXPIRED   # 截图照原来的 30 天


def test_recent_batches_come_newest_first(tmp_path):
    store = BatchStore(tmp_path / "batches")
    assert store.recent(5) == []
    for name, days in (("a", 3), ("b", 1), ("c", 2)):
        _batch(store, name, days=days)
    (store.root / "d.tmp").write_text("{}")
    assert store.recent(2) == ["b", "c"]


def test_a_screenshot_in_use_does_not_stop_the_others_and_goes_next_time(tmp_path, monkeypatch):
    for name in ("b1", "b2", "b3"):
        evidence = E.Evidence(tmp_path, name, batch_date="2020-01-01")
        evidence.save("d1", PNG)
        evidence.save("d2", PNG)
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.parent.name == "b2" and self.name == "d1.png":
            raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    assert sorted(E.prune(tmp_path)) == ["b1", "b3"]
    assert [p.parent.name for p in tmp_path.rglob("*.png")] == ["b2"]
    monkeypatch.setattr(Path, "unlink", real)
    assert E.prune(tmp_path) == ["b2"] and not list(tmp_path.rglob("*.png"))
