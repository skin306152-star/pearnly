# -*- coding: utf-8 -*-
"""一个数据根没读成，它的账套不从名单里消失（12-22 限制整改 M4）。

整套扫描的完整名单会整份替掉上一份，服务端把名单里没有的账套当成没有了。以前一个数据根没读成（服务器断开、读到一半卡住、
登记表被 Express 占着、读途中断网）就按「0 份账套」交上去，只有全部数据根都空时才沿用上一份——两个根断一个，那个根的账套全丢。
现在：没读成的沿用上一份，读成了的照报（真删了的照样消失）。
"""

from __future__ import annotations

import builtins
import os
import time
from pathlib import Path

import dbf
import pytest

from companion import dbf_schema, express_locate, express_machine, master_refresh, projection_refresh, scan_pace
from test_account_index import _bump, _complete, _data_root, _isinfo


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(express_locate, "candidate_roots", lambda: [])
    master_refresh._reset_for_tests()
    yield
    master_refresh._reset_for_tests()


class _Books:
    """两个数据根（69EXP 有 X、Y、Z，70EXP 有 A、B）与一份「上次报的」；``rescan`` = 整套重扫一遍并交给心跳那一层。"""

    def __init__(self, tmp_path):
        self.old = _data_root(tmp_path / "69EXP", ["X", "Y", "Z"])
        self.new = _data_root(tmp_path / "70EXP", ["A", "B"])
        self.state: dict = {}
        self.rescan()
        assert self.codes() == ["A", "B", "X", "Y", "Z"]

    def rescan(self, *, roots=None):
        master_refresh.rescan_soon()
        payload, version = _complete(self.new, self.new / "A", authorized_roots=[str(r) for r in roots or [self.old]])
        projection_refresh.apply_endpoint_snapshot(self.state, payload, version)
        return payload

    def codes(self):
        return sorted(row["code"] for row in self.state["reported_account_sets"])

    def row(self, code):
        return next(row for row in self.state["reported_account_sets"] if row["code"] == code)


@pytest.fixture
def books(tmp_path):
    return _Books(tmp_path)


def _registry(root: Path, change) -> None:
    path = root / "secure" / "SCCOMP.DBF"
    table = dbf.Table(str(path), codepage="cp874")
    table.open(dbf.READ_WRITE)
    change(table)
    table.close()
    _bump(path)


def _drop(root: Path, code: str) -> None:
    def change(table):
        for record in table:
            if record.COMPCOD.strip() == code:
                dbf.delete(record)

    _registry(root, change)


def _add(root: Path, code: str) -> None:
    _registry(root, lambda table: table.append({"COMPNAM": f"9.{code}", "COMPCOD": code, "PATH": code, "CANDEL": "Y"}))
    _isinfo(root / code, f"บริษัท {code}")


class _Locked:
    """这份文件被 Express 独占打开：开它就报共享冲突。"""

    def __init__(self, monkeypatch, path: Path):
        self.on = True
        real, target = dbf.Table.open, str(path).lower()

        def opening(table, *args, **kwargs):
            if self.on and str(table.filename).lower() == target:
                raise PermissionError(13, "sharing violation")
            return real(table, *args, **kwargs)

        monkeypatch.setattr(dbf.Table, "open", opening)
        plain = builtins.open

        def reading(file, *args, **kwargs):
            if self.on and str(file).lower() == target:
                raise PermissionError(13, "sharing violation")
            return plain(file, *args, **kwargs)

        monkeypatch.setattr(dbf_schema, "open", reading, raising=False)   # 读取层按字节打开的那一处


def test_a_server_out_of_reach_keeps_its_account_sets(books, monkeypatch):
    real = scan_pace.GATE.reachable
    down = {"on": True}
    monkeypatch.setattr(scan_pace.GATE, "reachable",
                        lambda path, **kw: not (down["on"] and "69EXP" in str(path)) and real(path, **kw))
    books.rescan()
    assert books.codes() == ["A", "B", "X", "Y", "Z"]

    down["on"] = False                                    # 连上了：照常重扫，这期间删的、加的都跟上
    _drop(books.old, "Y")
    _add(books.old, "W")
    books.rescan()
    assert books.codes() == ["A", "B", "W", "X", "Z"]


def test_a_server_back_before_the_scan_ends_is_read_at_the_next_look(books, monkeypatch):
    """扫的时候 69EXP 所在服务器不在，整套扫完时已经回来：下一次每分钟那一眼就重扫，不等每天一次的。"""
    answers = {"down": True}
    real_publish = master_refresh._snapshot

    def snapshot(*args, **kwargs):
        answers["down"] = False
        return real_publish(*args, **kwargs)

    monkeypatch.setattr(master_refresh, "_snapshot", snapshot)
    monkeypatch.setattr(scan_pace.GATE, "reachable", lambda path, **kw: not (answers["down"] and "69EXP" in str(path)))
    _drop(books.old, "Y")
    books.rescan()
    assert books.codes() == ["A", "B", "X", "Y", "Z"]
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    assert sorted(row["code"] for row in _next(books)["account_sets"]) == ["A", "B", "X", "Z"]


def test_a_root_that_stalled_in_a_routine_scan_is_read_again_once_the_server_is_back(books, monkeypatch):
    """登记表变了触发的平时重扫（登记表标记在扫之前就算好）读到一半卡住：服务器回来后下一眼照样重扫。"""
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    real, stalled = scan_pace.Pace.account, []

    def stall(self, root, started):
        if "69EXP" in str(root) and not stalled:
            stalled.append(root)
            raise scan_pace.HostStalled("nas")
        return real(self, root, started)

    monkeypatch.setattr(scan_pace.Pace, "account", stall)
    _add(books.old, "W")
    first = _next(books)
    assert stalled and first["unread_roots"] == [str(books.old)]
    projection_refresh.apply_endpoint_snapshot(books.state, first, books.state["last_master"] + 1e-6)
    books.state["last_master"] = master_refresh.request_master(
        str(books.new), str(books.new / "A"), authorized_roots=[str(books.old)])[1]
    assert sorted(row["code"] for row in _next(books)["account_sets"]) == ["A", "B", "W", "X", "Y", "Z"]


def _next(books):
    deadline = time.time() + 10
    while time.time() < deadline:
        payload, _version = master_refresh.request_master(
            str(books.new), str(books.new / "A"), newer_than=books.state["last_master"], authorized_roots=[str(books.old)])
        if payload is not None:
            return payload
        time.sleep(0.01)
    raise AssertionError("没有自己重读")


def test_a_root_that_stalls_half_way_keeps_what_was_not_reached(books, monkeypatch):
    _isinfo(books.old / "X", "บริษัท ใหม่")
    _bump(books.old / "X" / "ISINFO.DBF")
    real = scan_pace.Pace.account

    def stall(self, root, started):
        if "69EXP" in str(root):
            raise scan_pace.HostStalled("nas")
        return real(self, root, started)

    monkeypatch.setattr(scan_pace.Pace, "account", stall)
    books.rescan()
    assert books.codes() == ["A", "B", "X", "Y", "Z"]
    assert books.row("X")["company"] == "บริษัท ใหม่"       # 卡住之前读到的用新的
    assert books.row("Y")["company"] == "บริษัท Y"


def test_a_registry_held_open_by_express_keeps_its_account_sets_and_is_tried_again_soon(books, monkeypatch):
    lock = _Locked(monkeypatch, books.old / "secure" / "SCCOMP.DBF")
    monkeypatch.setattr(master_refresh, "_UNREAD_RETRY_S", (0.0,))
    _bump(books.old / "secure" / "SCCOMP.DBF")            # 有改动，索引里那份不算数，得现读
    books.rescan()
    assert books.codes() == ["A", "B", "X", "Y", "Z"]

    # 不等登记表再变、也不等每天一次的重扫：隔一会儿自己再读
    lock.on = False
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    payload = _next(books)
    assert not payload.get("unread_roots")
    assert sorted(row["code"] for row in payload["account_sets"]) == ["A", "B", "X", "Y", "Z"]


def test_a_server_lost_while_reading_does_not_look_like_deleted_folders(books, monkeypatch):
    """断网时 Windows 报 53（找不到网络路径），Python 当成 FileNotFoundError：以前剩下的账套都按「目录不在」不报。"""
    real = os.stat

    def stat(path, *args, **kwargs):
        if str(path).startswith((str(books.old / "Y"), str(books.old / "Z"))):
            error = FileNotFoundError(2, "network path not found")
            error.winerror = 53
            raise error
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    books.rescan()
    assert books.codes() == ["A", "B", "X", "Y", "Z"]
    assert books.row("Y")["company"] == "บริษัท Y"


def test_a_company_file_held_open_keeps_the_name_and_accounts(books, monkeypatch):
    lock = _Locked(monkeypatch, books.old / "Y" / "ISINFO.DBF")
    _bump(books.old / "Y" / "ISINFO.DBF")
    before = dict(books.row("Y"))
    payload = books.rescan()
    assert {k: books.row("Y").get(k) for k in ("company", "tax_id", "mapping", "branch")} == \
        {k: before.get(k) for k in ("company", "tax_id", "mapping", "branch")}
    assert before["company"] == "บริษัท Y" and before["mapping"]
    assert not [key for row in payload["account_sets"] for key in row if key.startswith("_")]   # 内部记号不报上去

    lock.on = False                                       # 文件没再变也要重读：没读成的不记进本机索引
    books.rescan()
    assert books.row("Y")["company"] == "บริษัท Y"


def test_what_was_read_and_is_not_there_still_goes(books, tmp_path):
    _drop(books.old, "Y")                                 # 登记里删了一本
    (books.old / "Z").rename(tmp_path / "moved")          # 目录挪走了一本
    books.rescan()
    assert books.codes() == ["A", "B", "X"]

    other = _data_root(tmp_path / "71EXP", ["N"])
    books.rescan(roots=[other])                           # 这台不再授权 69EXP：它的账套不留
    assert books.codes() == ["A", "B", "N"]


def test_a_year_folder_that_is_gone_takes_its_account_sets_with_it(books, tmp_path):
    books.old.rename(tmp_path / "gone")
    books.rescan()
    assert books.codes() == ["A", "B"]


def test_a_year_folder_whose_registry_was_deleted_has_no_account_sets(books):
    (books.old / "secure" / "SCCOMP.DBF").unlink()        # 文件夹还在、登记表真删了：读成了，就是没有
    payload = books.rescan()
    assert books.codes() == ["A", "B"] and not payload.get("unread_roots")


def test_a_partial_snapshot_keeps_a_root_that_was_not_read(books, monkeypatch):
    monkeypatch.setattr(master_refresh, "_PARTIAL_AFTER_S", 0.0)
    third = _data_root(books.new.parent / "71EXP", ["N"])
    seen = []
    monkeypatch.setattr(master_refresh, "_publish_partial", lambda key, payload: seen.append(payload))
    lock = _Locked(monkeypatch, books.old / "secure" / "SCCOMP.DBF")
    _bump(books.old / "secure" / "SCCOMP.DBF")
    monkeypatch.setattr(master_refresh, "_PARTIAL_EVERY_S", 0.0)
    books.rescan(roots=[books.old, third])
    assert lock.on and [Path(root).name for root in seen[-1]["scanned_roots"]] == ["70EXP"]
    state = {"reported_account_sets": [{"path": str(books.old / "X"), "root": str(books.old), "code": "X"}]}
    projection_refresh.apply_endpoint_snapshot(state, seen[-1], 9.0)
    assert sorted(row["code"] for row in state["reported_account_sets"]) == ["A", "B", "X"]


class _Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def test_three_stalls_on_one_server_never_shorten_the_list_and_it_catches_up_by_itself(tmp_path, monkeypatch):
    """12-27 真机（D-132）：七个年度都在一台服务器上，四分钟里重扫连卡三次，每次卡在不同的年度、后面的整台跳过。1.12.49 把读到的那几份当成
    整份报，161 份一路掉到 2 份，服务器好了也不重扫。两个站点的成员（一个多一个年度）都核：每一遍报的都是全的；服务器一好，下一眼就把
    这期间新加的账套读进来，不等每天一次的。"""
    clock = _Clock()
    gate = scan_pace.HostGate(lambda path: True, clock=clock)
    monkeypatch.setattr(scan_pace, "GATE", gate)
    monkeypatch.setattr(scan_pace, "host_of", lambda path, **kw: "\\\\nas\\account")
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    roots = [_data_root(tmp_path / f"{year}EXP", [f"T{year}A", f"T{year}B"]) for year in range(70, 63, -1)]
    stall_at = {"root": ""}
    real = scan_pace.Pace.account

    def account(self, root, started):
        if stall_at["root"] and stall_at["root"] in str(root):
            gate.fail(root)
            raise scan_pace.HostStalled("nas")
        return real(self, root, started)

    monkeypatch.setattr(scan_pace.Pace, "account", account)
    members = [{"roots": roots, "state": {}}, {"roots": roots[:-1], "state": {}}]

    def look(member):
        """心跳那一拍：等这一遍看完，有新快照就换上。"""
        first, others = member["roots"][0], [str(root) for root in member["roots"][1:]]
        ask = lambda: master_refresh.request_master(  # noqa: E731
            str(first), str(first / "T70A"), newer_than=member["state"].get("last_master", 0.0), authorized_roots=others)
        ask()
        identity = master_refresh._key(str(first), str(first / "T70A"), False, others)
        deadline = time.time() + 20
        while master_refresh._refreshes[identity].running and time.time() < deadline:
            time.sleep(0.005)
        refresh = master_refresh._refreshes[identity]
        if refresh.payload is not None and refresh.completed_at > member["state"].get("last_master", 0.0):
            projection_refresh.apply_endpoint_snapshot(member["state"], refresh.payload, refresh.completed_at)
        return {row["code"] for row in member["state"]["reported_account_sets"]}

    full = [{f"T{root.name[:2]}{letter}" for root in member["roots"] for letter in "AB"} for member in members]
    assert [look(member) for member in members] == full

    for year in ("65EXP", "70EXP", "66EXP"):
        clock.now += 1000                       # 上一次的退避过了，又去读
        stall_at["root"] = year
        master_refresh.rescan_soon()
        assert [look(member) for member in members] == full, year
        stall_at["root"] = ""
        assert [look(member) for member in members] == full, year   # 还在退避里：不读，也不当成没有

    _add(roots[3], "NEW")                        # 卡着的时候 67EXP 新加了一本
    clock.now += 1000
    for member in members:
        look(member)
    assert [look(member) for member in members] == [codes | {"NEW"} for codes in full]


def test_a_place_whose_registry_is_held_open_is_still_a_year_folder(tmp_path, monkeypatch):
    """D-242（真机 CF-6）：头一次连站时一个位置的登记表正被 Express 占着，找位置就把它当成「没有账套」丢掉：不进授权、也不算没读成，
    剩下的那一处被当成整份名单报。选的是它自己、它的上一级、它里面的一本，都要认出来；读得开而不是登记表的照旧不认。"""
    old, new = _data_root(tmp_path / "69EXP", ["X"]), _data_root(tmp_path / "70EXP", ["A"])
    junk = tmp_path / "BAD" / "secure"
    junk.mkdir(parents=True)
    (junk / "SCCOMP.DBF").write_bytes(b"not a table")
    lock = _Locked(monkeypatch, new / "secure" / "SCCOMP.DBF")
    for places in ([str(old), str(new)], [str(tmp_path)], [str(old), str(new / "A")]):
        assert express_machine.places_roots(places) == [str(old), str(new)]   # 默认的主根取读得开的
    assert express_machine.places_roots([str(junk.parent)]) == []
    assert express_machine.places_roots([str(new)]) == [str(new)]             # 只有它一个也认
    lock.on = False
    assert express_machine.places_roots([str(old), str(new)]) == [str(new), str(old)]


def test_a_registry_freed_between_two_looks_is_not_lost(tmp_path, monkeypatch):
    """独立审查 4：数账套时占着、紧接着看是否占着时刚好放开：不能两次都不算。"""
    root = _data_root(tmp_path / "70EXP", ["A"])
    lock = _Locked(monkeypatch, root / "secure" / "SCCOMP.DBF")
    real = express_locate.registry_shut
    monkeypatch.setattr(express_locate, "registry_shut", lambda path: setattr(lock, "on", False) or real(path))
    assert express_locate.year_folder(root) == 1


def test_the_first_default_place_does_not_leave_a_held_one_behind(tmp_path, monkeypatch):
    """独立审查 2：第一次装、没设过位置，两处不在同一个上级，一处正被占着：两处都作默认位置；都读得开时照旧只取一处。"""
    from types import SimpleNamespace

    old, new = _data_root(tmp_path / "C" / "69EXP", ["X"]), _data_root(tmp_path / "S" / "70EXP", ["A"])
    monkeypatch.setattr(express_machine, "candidate_roots", lambda: [str(old), str(new)])
    store = SimpleNamespace(profiles=[], global_settings=SimpleNamespace(express_places=()))
    monkeypatch.setattr(express_machine, "place_of", lambda root: str(Path(root).parent))
    lock = _Locked(monkeypatch, new / "secure" / "SCCOMP.DBF")
    assert express_machine.default_places(store) == [str(old.parent), str(new.parent)]
    real = express_machine.rank_roots
    monkeypatch.setattr(express_machine, "rank_roots", lambda found: (real(found), setattr(lock, "on", False))[0])
    assert express_machine.default_places(store) == [str(old.parent), str(new.parent)]   # 排完次序才放开的也不漏
    assert express_machine.default_places(store) == [str(new.parent)]                    # 都读得开：照旧只取一处


def test_a_held_older_year_is_not_added_next_to_a_year_in_full_use(tmp_path, monkeypatch):
    """独立审查第二轮：选中的那年账套够多、占着的那处年度更旧，读得开也轮不到它：不放进默认位置；占着的更新才放。"""
    from types import SimpleNamespace

    used = _data_root(tmp_path / "C" / "70EXP", [f"A{n}" for n in range(12)])
    store = SimpleNamespace(profiles=[], global_settings=SimpleNamespace(express_places=()))
    monkeypatch.setattr(express_machine, "place_of", lambda root: str(Path(root).parent))
    for name, expected in (("69EXP", ["C"]), ("71EXP", ["C", "S71EXP"])):
        held = _data_root(tmp_path / f"S{name}" / name, ["X"])
        monkeypatch.setattr(express_machine, "candidate_roots", lambda held=held: [str(used), str(held)])
        _Locked(monkeypatch, held / "secure" / "SCCOMP.DBF")
        assert [Path(place).name for place in express_machine.default_places(store)] == expected


def test_a_held_place_found_during_a_scan_counts_as_unread_and_is_read_once_it_is_free(tmp_path, monkeypatch):
    """同上，走到名单那一层：扫描途中在位置下找到的占着的年度，记成没读成、记进授权名单；放开后下一遍读进来。"""
    old, new = _data_root(tmp_path / "69EXP", ["X"]), _data_root(tmp_path / "70EXP", ["A"])
    lock = _Locked(monkeypatch, new / "secure" / "SCCOMP.DBF")
    ask = {"discover": (str(tmp_path),)}
    payload, version = _complete(old, old / "X", **ask)
    assert payload["unread_roots"] == [str(new)] and payload["roots"] == [str(old), str(new)]
    assert projection_refresh.gaps(payload, payload["account_sets"], []) == [str(new)]
    lock.on = False
    master_refresh.rescan_soon()
    payload, _version = _complete(old, old / "X", newer_than=version, authorized_roots=[str(new)])
    assert sorted(row["code"] for row in payload["account_sets"]) == ["A", "X"] and "unread_roots" not in payload
