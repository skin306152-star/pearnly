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
OLD = lambda: 1577836800.0  # noqa: E731 — 2020-01-01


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
    E.Evidence(tmp_path / "evidence", "done", batch_date="2020-01-01", now=OLD).save("d1", PNG)
    H.startup_tidy(tmp_path)
    assert {name: store.path(name).read_bytes() for name in store.ids()} == before and len(before) == 3
    assert E.Evidence(tmp_path / "evidence", "done").state("d1") == E.EXPIRED   # 截图照原来的 30 天


def test_pictures_of_an_unclear_result_stay_until_it_is_settled(tmp_path):
    """结果不明的那张满 30 天也留（核对用的证据），同一批有结论的照删；有结论后下一次清理删掉。"""
    store = BatchStore(tmp_path / "batches")
    root = tmp_path / "evidence"
    clear = {"saved": {"status": K.SAVED}, "voided": {"status": K.VOIDED, "recheck": True}, "refused": {"status": K.WAITING},
             "skipped": {"status": K.SKIPPED}}
    unclear = {"entering": {"status": K.ENTERING}, "recheck": {"status": K.WAITING, "recheck": True},
               "stopped": {"status": K.SKIPPED, "recheck": True}, "held": {"status": K.WAITING, "held": True},
               "late": {"status": K.WAITING, "late_ack": "a1"},
               "blank": {"status": K.WAITING, "placeholders": ["RR5"]},
               "half": {"status": K.WAITING, "partial": {"docnum": "RR6"}}}
    state = BatchState("b1", "x", "TEST", "d", [DocState(name, "RR", {}, **f) for name, f in {**clear, **unclear}.items()])
    store.save(state)
    evidence = E.Evidence(root, "b1", batch_date="2020-01-01", now=OLD)
    for name in [*clear, *unclear]:
        evidence.save(name, PNG)
        evidence.save(name + E.NEED_HUMAN, PNG)
    evidence.append("trail", "trail.jsonl", "{}")
    assert E.prune(root) == []
    assert sorted(p.name for p in evidence.dir.iterdir()) == sorted(
        [f"{n}{tail}.png" for n in unclear for tail in ("", E.NEED_HUMAN)] + ["trail.jsonl", E.MANIFEST])
    assert evidence.state("entering") == E.KEPT and evidence.state("saved") == E.EXPIRED
    for doc in state.docs:
        doc.status = K.SAVED
    store.save(state)
    assert E.prune(root) == ["b1"] and [p.name for p in evidence.dir.iterdir()] == [E.MANIFEST]


def test_pictures_stay_when_the_batch_cannot_be_read_and_go_when_it_was_deleted(tmp_path):
    (tmp_path / "batches").mkdir()
    (tmp_path / "batches" / "b1.json").write_text("{", encoding="utf-8")
    E.Evidence(tmp_path / "evidence", "b1", batch_date="2020-01-01", now=OLD).save("d1", PNG)
    assert E.prune(tmp_path / "evidence") == []
    (tmp_path / "batches" / "b1.json").unlink()
    assert E.prune(tmp_path / "evidence") == ["b1"]


def test_a_new_picture_in_an_old_batch_gets_its_own_thirty_days(tmp_path):
    """旧批次的那张过了 30 天才又交来重录、存好：新截的不跟着旧日期当场删，满它自己的 30 天再删。"""
    for name, cleared in (("b1", False), ("b2", True)):
        E.Evidence(tmp_path, name, batch_date="2020-01-01", now=OLD).save("old", PNG)
        if cleared:
            assert "b2" in E.prune(tmp_path)   # 已清过、记了「已过期」的也一样
        E.Evidence(tmp_path, name).save("new", PNG)
    E.prune(tmp_path)
    assert sorted(p.name for p in tmp_path.rglob("*.png")) == ["new.png", "new.png"]
    assert sorted(E.prune(tmp_path, now=lambda: time.time() + 31 * DAY)) == ["b1", "b2"]
    assert not list(tmp_path.rglob("*.png"))


def test_recent_batches_come_newest_first(tmp_path):
    store = BatchStore(tmp_path / "batches")
    assert store.recent(5) == []
    for name, days in (("a", 3), ("b", 1), ("c", 2)):
        _batch(store, name, days=days)
    (store.root / "d.tmp").write_text("{}")
    assert store.recent(2) == ["b", "c"]


def test_a_screenshot_in_use_does_not_stop_the_others_and_goes_next_time(tmp_path, monkeypatch):
    for name in ("b1", "b2", "b3"):
        evidence = E.Evidence(tmp_path, name, batch_date="2020-01-01", now=OLD)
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
