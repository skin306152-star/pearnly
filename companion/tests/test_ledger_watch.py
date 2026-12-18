# -*- coding: utf-8 -*-
"""账本变化即时同步（11-22）：CC 桌面版盯账套、报「哪本、变了哪几张表」。系统调用那层用替身，Mac / Linux 上跑纯逻辑；
Win32 句柄那段在 Windows 检查机上由 test_win32_directory_notifies_a_change 实测。"""
import sys
import threading
import time

import pytest

import src.companion.ledger_watch as lw


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def entry(name, last=True):
    raw = name.encode("utf-16-le")
    size = 12 + len(raw)
    padded = size + (-size % 4)
    head = (0 if last else padded).to_bytes(4, "little") + (3).to_bytes(4, "little") + len(raw).to_bytes(4, "little")
    return (head + raw).ljust(padded, b"\0")


def test_notify_buffer_parses_names_and_overflow():
    buffer = entry("ARMAS.DBF", last=False) + entry("lis1122.tmp")
    assert lw.parse_notify(buffer, len(buffer)) == ["ARMAS.DBF", "lis1122.tmp"]
    assert lw.parse_notify(b"", 0) is None  # 缓冲溢出：系统丢了事件


def test_only_agreed_tables_count():
    assert lw.table_of("armas.cdx") == "ARMAS"
    assert lw.table_of(r"S:\70EXP\T9\STLOC.DBF") == "STLOC"
    assert lw.table_of("ISRUN.DBF") == ""     # 每写一张单都变，不进（同 express_masters.MARK_TABLES）
    assert lw.table_of("PEARNLY.LCK") == ""
    assert lw.table_of("ARMAS.BAK") == ""


def test_changes_settle_then_ride_one_heartbeat_and_return_if_it_fails():
    clock = Clock()
    watcher = lw.Watcher(clock=clock, enabled=False)
    watcher.note("k1", ["ARMAS.DBF", "ARMAS.CDX", "junk.tmp"])
    watcher.note("k2", ["STCRD.DBF"])
    assert not watcher.ready()               # 还在变：不报
    clock.now += lw.SETTLE_S
    watcher.note("k2", ["STLOC.DBF"])         # k2 又变了：这次只报静下来的 k1
    assert watcher.ready()
    assert watcher.take() == [{"key": "k1", "tables": ["ARMAS"]}]
    watcher.done(False)                       # 心跳没报上：放回去
    clock.now += lw.SETTLE_S
    assert sorted(watcher.take(), key=lambda item: item["key"]) == [
        {"key": "k1", "tables": ["ARMAS"]}, {"key": "k2", "tables": ["STCRD", "STLOC"]}]
    watcher.done(True)
    assert watcher.take() == [] and not watcher.ready()


def test_a_report_is_logged_once_it_is_accepted(caplog):
    clock = Clock()
    watcher = lw.Watcher(clock=clock, enabled=False)
    watcher.note("k1", ["ARMAS.DBF"])
    clock.now += lw.SETTLE_S
    watcher.take()
    with caplog.at_level("INFO", logger=lw.log.name):
        watcher.done(False)                   # 没报上：不记
        assert "已报" not in caplog.text
        watcher.take()
        watcher.done(True)
    assert "[ledger-watch] 已报 k1: ARMAS" in caplog.text


def test_unknown_changes_are_reported_as_all():
    clock = Clock()
    watcher = lw.Watcher(clock=clock, enabled=False)
    watcher.note("k1", ["ARMAS.DBF"])
    watcher.note("k1", None)
    watcher.note("k3", ["noise.tmp"])          # 全是不认识的：不报
    clock.now += lw.SETTLE_S
    assert watcher.take() == [{"key": "k1", "tables": ["*"]}]


class FakeDir:
    """一个目录句柄替身：read 从队列取一批名字；None = 溢出；Exception 实例 = 断开。"""

    def __init__(self, script):
        self.script = script
        self.cancelled = threading.Event()
        self.closed = False

    def read(self):
        while True:
            if self.cancelled.is_set():
                raise OSError(995, "cancelled")
            if self.script:
                item = self.script.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            time.sleep(0.01)

    def cancel(self):
        self.cancelled.set()

    def close(self):
        self.closed = True


def wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_books_follow_the_heartbeat_list_and_threads_stop(monkeypatch):
    monkeypatch.setattr(lw, "SETTLE_S", 0.0)
    opened = {}

    def opener(path):
        opened[path] = FakeDir([["STMAS.DBF"]])
        return opened[path]

    watcher = lw.Watcher(opener=opener, enabled=True)
    watcher.sync([{"key": "k1", "path": r"S:\A"}, {"key": "k2", "path": r"S:\B"}, {"key": "", "path": "x"}, "bad"])
    assert watcher.watching() == {"k1": r"S:\A", "k2": r"S:\B"}
    seen = []
    assert wait_for(lambda: seen.extend(watcher.take()) or {item["key"] for item in seen} == {"k1", "k2"})
    assert all(item["tables"] == ["STMAS"] for item in seen)
    watcher.sync([{"key": "k2", "path": r"S:\B2"}])     # k1 没了、k2 换了路径
    assert watcher.watching() == {"k2": r"S:\B2"}
    assert wait_for(lambda: opened[r"S:\A"].closed)
    watcher.close()
    assert watcher.watching() == {}
    assert wait_for(lambda: opened[r"S:\B2"].closed)


def test_a_broken_handle_reports_all_and_is_opened_again(monkeypatch):
    monkeypatch.setattr(lw, "SETTLE_S", 0.0)
    monkeypatch.setattr(lw, "RETRY_S", (0.01, 0.01, 0.01))
    handles = []

    def opener(path):
        if len(handles) == 1:
            handles.append(None)
            raise OSError(53, "network path not found")   # 重挂第一次也失败（文件服务器关机）
        handle = FakeDir([OSError(64, "network name deleted")] if not handles else [["APMAS.DBF"]])
        handles.append(handle)
        return handle

    watcher = lw.Watcher(opener=opener, enabled=True)
    watcher.sync([{"key": "k1", "path": r"S:\A"}])
    seen = []
    assert wait_for(lambda: len(handles) == 3 and handles[2].script == [])   # 断了、重挂失败一次、第三次挂上并读到改动
    assert wait_for(lambda: seen.extend(watcher.take()) or bool(seen))
    assert seen == [{"key": "k1", "tables": ["*"]}]   # 断开期间看不到的改动：报「全部」（重挂后读到的 APMAS 并进去）
    watcher.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 change notification")
def test_win32_directory_notifies_a_change(tmp_path, monkeypatch):
    monkeypatch.setattr(lw, "SETTLE_S", 0.0)
    watcher = lw.Watcher(enabled=True)
    watcher.sync([{"key": "k1", "path": str(tmp_path)}])
    time.sleep(0.3)
    (tmp_path / "ARMAS.DBF").write_bytes(b"x" * 32)
    seen = []
    assert wait_for(lambda: seen.extend(watcher.take()) or any("ARMAS" in item["tables"] for item in seen), 10)
    watcher.close()


def test_books_under_one_root_share_one_handle_and_events_go_to_their_book(monkeypatch):
    monkeypatch.setattr(lw, "SETTLE_S", 0.0)
    opened = []

    def opener(path):
        handle = FakeDir([["TEST\\ARMAS.DBF", "test2\\ISTAB.CDX", "OTHER\\APMAS.DBF", "TEST\\noise.tmp"]])
        opened.append((path, handle))
        return handle

    watcher = lw.Watcher(opener=opener, enabled=True)
    root = r"\\fileserver\d$\ACCOUNT\69EXP"
    watcher.sync([{"key": "t1", "path": root + r"\TEST", "root": root},
                  {"key": "t2", "path": root + r"\TEST2", "root": root}])
    assert [path for path, _ in opened] == [root]          # 两本同一个根：只开一个句柄
    seen = []
    assert wait_for(lambda: seen.extend(watcher.take()) or {item["key"] for item in seen} == {"t1", "t2"})
    by_key = {}
    for item in seen:
        by_key.setdefault(item["key"], set()).update(item["tables"])
    assert by_key == {"t1": {"ARMAS"}, "t2": {"ISTAB"}}   # OTHER 不在名单、noise 不是约定表：不报
    watcher.close()


def test_an_overflow_on_a_root_reports_all_for_every_book_under_it(monkeypatch):
    monkeypatch.setattr(lw, "SETTLE_S", 0.0)
    watcher = lw.Watcher(opener=lambda path: FakeDir([None]), enabled=True)
    root = r"S:\2569\EXP69"
    watcher.sync([{"key": "a", "path": root + r"\A", "root": root}, {"key": "b", "path": root + r"\B", "root": root}])
    seen = []
    assert wait_for(lambda: seen.extend(watcher.take()) or {item["key"] for item in seen} == {"a", "b"})
    assert all(item["tables"] == ["*"] for item in seen)
    watcher.close()


def test_the_watch_list_is_not_cut_short():
    watcher = lw.Watcher(enabled=False)
    root = r"S:\2569\EXP69"
    watcher.sync([{"key": f"k{i}", "path": rf"{root}\B{i}", "root": root} for i in range(600)])
    opened = []
    watcher.opener = lambda path: opened.append(path) or FakeDir([])
    watcher.enabled = True
    watcher.sync([{"key": f"k{i}", "path": rf"{root}\B{i}", "root": root} for i in range(600)])
    assert len(watcher.watching()) == 600
    assert wait_for(lambda: opened == [root])
    watcher.close()


def test_a_book_outside_its_reported_root_is_watched_on_its_own(monkeypatch):
    opened = []
    watcher = lw.Watcher(opener=lambda path: opened.append(path) or FakeDir([]), enabled=True)
    watcher.sync([{"key": "k1", "path": r"C:\PearnlyExpress\70EXP\T7EXCP", "root": r"\\fileserver\d$\ACCOUNT\70EXP"}])
    assert wait_for(lambda: opened == [r"C:\PearnlyExpress\70EXP\T7EXCP"])
    watcher.close()


def test_new_watch_tables_include_chart_stock_groups_and_doc_books():
    assert {"GLACC", "ISACC"} <= lw.WATCH_TABLES and "ISRUN" not in lw.WATCH_TABLES
    assert lw.table_of(r"TEST\GLACC.DBF") == "GLACC"


def test_a_settings_change_asks_for_one_list_rescan_at_a_time(monkeypatch):
    """12-18：盯着的账套 ISINFO 变了（默认科目在里面）→ 请下一拍整套重扫，新科目随账套行报上去；「说不清」的 ``*``、别的表不触发；
    一刻钟内只触发一次（扫的途中再触发会把那一遍作废）。"""
    import src.companion.master_refresh as master_refresh
    import src.companion.worker as worker

    asked = []
    monkeypatch.setattr(master_refresh, "rescan_soon", lambda: asked.append(1))
    state = {}
    assert not worker._rescan_on_settings([{"key": "k", "tables": ["*"]}, {"key": "j", "tables": ["ARMAS"]}], state, 1000.0)
    assert worker._rescan_on_settings([{"key": "k", "tables": ["GLACC", "ISINFO"]}], state, 1000.0)
    assert not worker._rescan_on_settings([{"key": "k", "tables": ["ISINFO"]}], state, 1000.0 + worker._ISINFO_RESCAN_S - 1)
    assert worker._rescan_on_settings([{"key": "k", "tables": ["ISINFO"]}], state, 1000.0 + worker._ISINFO_RESCAN_S)
    assert asked == [1, 1]
    assert not worker._rescan_on_settings(None, state, 99999.0)
