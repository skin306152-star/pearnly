"""按需请求做得久时的续租（M25，12-24）：有进展才续、到点才续；服务端收回了就停下；续不上不影响读；没在做按需请求时什么都不做。"""

from __future__ import annotations

import base64

import pytest

import test_request_worker as base
from companion import dbf_schema, express_read, request_progress, request_worker
from companion.request_contract import RequestFailed, Result


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_renews_only_after_progress_and_only_when_due():
    clock, asked = Clock(), []
    with request_progress.renewing(lambda: asked.append(clock.now) or True, 300, clock=clock):
        for at in (10, 299, 300, 301, 599, 600, 2000):
            clock.now = at
            request_progress.tick()
    assert asked == [300, 600, 2000]
    clock.now = 9000
    request_progress.tick()   # 出来以后（写账、代录的线程）不续
    assert asked == [300, 600, 2000]


def test_a_network_error_does_not_stop_the_reading_and_is_tried_again_soon():
    clock, replies = Clock(), [OSError("down"), True]

    def renew():
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    with request_progress.renewing(renew, 300, clock=clock):
        for at in (300, 310, 316):
            clock.now = at
            request_progress.tick()
    assert replies == []


def _worker(client, handler):
    return request_worker.RequestWorker(lambda: [base._cfg()], client_factory=client, handlers={"express_read": handler})


def test_the_worker_renews_with_an_empty_piece_and_then_hands_the_result_over(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(request_progress.renewing.__wrapped__, "__kwdefaults__", {"clock": clock})

    def handler(_cfg, _params):
        clock.now += 300   # 租约 900 秒的三分之一
        request_progress.tick()
        return Result(b"ab", {})

    client = base.FakeClient(base._request("express_read", lease_seconds=900))
    assert _worker(client, handler).round(base._cfg()) is True
    renewed, final = client.completes()
    assert (renewed["ok"], renewed["offset"], renewed["content"], renewed["final"]) == (True, 0, "", False)
    assert (final["offset"], base64.b64decode(final["content"]), final["final"]) == (0, b"ab", True)


def test_a_request_the_server_took_back_is_dropped_without_an_answer(monkeypatch):
    clock, after = Clock(), []
    monkeypatch.setattr(request_progress.renewing.__wrapped__, "__kwdefaults__", {"clock": clock})

    def handler(_cfg, _params):
        clock.now += 300
        try:
            request_progress.tick()
        except Exception:  # noqa: BLE001 — 读表的各处这样兜底：收回的件要穿过它
            after.append("swallowed")
        after.append("went on")
        return Result(b"ab", {})

    client = base.FakeClient(base._request("express_read", lease_seconds=900),
                             replies=[{"ok": False, "code": request_worker.STALE_CODE}])
    assert _worker(client, handler).round(base._cfg()) is True
    assert after == [] and len(client.completes()) == 1


def _folder(tmp_path, size=100):
    folder = tmp_path / "BOOK"
    folder.mkdir()
    (folder / "GLACC.DBF").write_bytes(b"x" * size)
    return folder


def test_a_computer_without_room_says_so_before_copying(tmp_path, monkeypatch):
    folder, copied, free = _folder(tmp_path), [], [199]
    real = express_read._copy
    monkeypatch.setattr(express_read, "_copy", lambda *args: copied.append(args) or real(*args))
    monkeypatch.setattr(express_read.shutil, "disk_usage", lambda _path: type("U", (), {"free": free[0]})())
    with express_read.Snapshot(folder, tables=("GLACC",)) as snap:
        with pytest.raises(RequestFailed) as caught:
            snap.refresh()
        assert caught.value.code == "disk_full" and copied == []
        free[0] = 200   # 小账套只要再留同样大小，不要求 512 MB
        assert snap.refresh()[0] is True
        free[0] = 0     # 盖掉同样大小的旧副本不多占
        (folder / "GLACC.DBF").write_bytes(b"y" * 100)
        assert snap.refresh()[0] is True
    monkeypatch.setattr(express_read, "SPARE_BYTES", 10)
    free[0] = 110
    with express_read.Snapshot(folder, tables=("GLACC",)) as snap:
        assert snap.refresh()[0] is True   # 大账套最多留 SPARE_BYTES


def test_copying_ticks_per_block_and_a_disk_filled_meanwhile_is_not_retried(tmp_path, monkeypatch):
    folder, ticks, waited = _folder(tmp_path), [], []
    monkeypatch.setattr(express_read, "COPY_BLOCK", 40)
    monkeypatch.setattr(express_read.request_progress, "tick", lambda: ticks.append(1))
    with express_read.Snapshot(folder, tables=("GLACC",), sleep=waited.append) as snap:
        assert snap.refresh() == (True, False)
        assert (snap.target / "GLACC.DBF").read_bytes() == b"x" * 100
    assert len(ticks) == 3

    def full():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(express_read.request_progress, "tick", full)
    with express_read.Snapshot(folder, tables=("GLACC",), sleep=waited.append) as snap, \
            pytest.raises(RequestFailed) as caught:
        snap.refresh()
    assert caught.value.code == "disk_full" and waited == []


def test_reading_a_table_by_blocks_ticks(tmp_path, monkeypatch):
    import dbf

    path, ticks = tmp_path / "T.DBF", []
    table = dbf.Table(str(path), "A C(5)", codepage=dbf_schema.CODEPAGE, dbf_type=dbf_schema.DBF_TYPE)
    table.open(dbf.READ_WRITE)
    table.append({"A": "x"})
    table.close()
    monkeypatch.setattr(request_progress, "tick", lambda: ticks.append(1))
    opened = dbf_schema.Table(str(path), codepage=dbf_schema.CODEPAGE)
    opened.open(dbf.READ_ONLY)
    try:
        assert len(list(dbf_schema.block_rows(opened))) == 1
    finally:
        opened.close()
    assert ticks == [1]


def test_a_server_that_stays_away_is_asked_less_and_less(monkeypatch):
    """续租连不上时每次都要等几秒：隔 15、30、60 秒再试，之后每分钟一次：不拖住读账套，服务器恢复了也赶在租约到期前续上。"""
    clock, asked = Clock(), []

    def renew():
        asked.append(clock.now)
        raise OSError("down")

    with request_progress.renewing(renew, 300, clock=clock):
        for at in range(300, 1300):
            clock.now = at
            request_progress.tick()
    assert asked == [300, 315, 345, *range(405, 1300, 60)]


def test_renewing_gives_up_within_seconds():
    from companion import request_client
    sent = {}
    client = request_client.RequestClient.__new__(request_client.RequestClient)
    client._complete = "/x"
    client._post = lambda path, body, timeout=None: sent.update(timeout=timeout) or {}
    client.renew({})
    assert sent["timeout"] <= 5
