from __future__ import annotations

import threading
import time
import types
from unittest import mock

from src.companion import account_probe, express_locate, master_refresh


def setup_function():
    master_refresh._reset_for_tests()


def test_slow_master_scan_is_non_blocking_and_shared(monkeypatch):
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_sets(root, **_kwargs):
        calls.append(root)
        started.set()
        release.wait(2)
        return [{"path": r"\\server\books\A", "writable": True}]

    monkeypatch.setattr(account_probe, "account_sets_payload", slow_sets)
    monkeypatch.setattr(
        account_probe, "chart_accounts_payload", lambda _path: [{"code": "1100"}]
    )
    monkeypatch.setattr(express_locate, "candidate_roots", lambda: [])

    before = time.monotonic()
    assert master_refresh.request_master(r"\\server\books", r"\\server\books\A") == (
        None,
        0.0,
    )
    assert time.monotonic() - before < 0.2
    assert started.wait(1)
    assert master_refresh.request_master(r"//server/books/", r"//server/books/A/") == (
        None,
        0.0,
    )
    assert calls == [r"\\server\books"]

    release.set()
    deadline = time.time() + 2
    result = (None, 0.0)
    while time.time() < deadline:
        result = master_refresh.request_master(r"\\server\books", r"\\server\books\A")
        if result[0] is not None:
            break
        time.sleep(0.01)
    assert result[0] == {
        "account_sets": [{"path": r"\\server\books\A", "writable": True}],
        "accounts": [{"code": "1100"}],
        "scanned_roots": [r"\\server\books"],
    }
    assert result[1] > 0


def test_consumed_snapshot_does_not_rescan_before_interval(monkeypatch):
    scans = []
    monkeypatch.setattr(
        account_probe, "account_sets_payload", lambda root, **_kwargs: scans.append(root) or []
    )
    monkeypatch.setattr(account_probe, "chart_accounts_payload", lambda _path: [])
    monkeypatch.setattr(express_locate, "candidate_roots", lambda: [])

    master_refresh.request_master("C:/books", "C:/books/A")
    deadline = time.time() + 2
    first = (None, 0.0)
    while time.time() < deadline:
        first = master_refresh.request_master("C:/books", "C:/books/A")
        if first[0] is not None:
            break
        time.sleep(0.01)
    assert first[0] == {"account_sets": [], "accounts": [], "scanned_roots": ["C:/books"]}
    assert master_refresh.request_master(
        "C:/books", "C:/books/A", newer_than=first[1]
    ) == (None, 0.0)
    assert scans == ["C:/books"]


def _wait(call):
    deadline = time.time() + 2
    result = (None, 0.0)
    while time.time() < deadline:
        result = call()
        if result[0] is not None:
            break
        time.sleep(0.01)
    return result


def test_endpoint_refresh_reads_company_names_and_skips_chart(monkeypatch):
    """网页「重新读取」:扫描带公司名(不再有丢公司名的快扫),科目表跟着所选账套另行刷新;
    没要求时不去找新的年度文件夹。"""
    scans = []

    def sets(root, **kwargs):
        scans.append((root, kwargs))
        return [{"path": "C:/books/A", "company": "ACME"}]

    monkeypatch.setattr(account_probe, "account_sets_payload", sets)
    monkeypatch.setattr(
        account_probe,
        "chart_accounts_payload",
        lambda _path: (_ for _ in ()).throw(AssertionError("chart scan must wait")),
    )
    monkeypatch.setattr(
        express_locate,
        "candidate_roots",
        lambda: (_ for _ in ()).throw(AssertionError("discovery was not asked for")),
    )

    kwargs = {"force": True, "account_sets_only": True}
    master_refresh.request_master("C:/books", "C:/books/A", **kwargs)
    result = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A", **kwargs))

    assert result[0] == {"account_sets": [{"path": "C:/books/A", "company": "ACME"}], "scanned_roots": ["C:/books"]}
    # 带详情（不传 include_details）；一次扫描共用一个换算网络路径的 locator（账套行的 uid / share，device_facts）、
    # 一个限 CPU 的节拍器（pace），登记表没变就用本机索引里的行（reuse_registry，2026-10-18）、没读成的记在 unread（12-22）
    assert [root for root, _kwargs in scans] == ["C:/books"]
    assert set(scans[0][1]) == {"locator", "pace", "reuse_registry", "unread"} and scans[0][1]["reuse_registry"] is True


def test_endpoint_refresh_scans_each_authorized_root_once(monkeypatch):
    scans = []

    def sets(root, **kwargs):
        scans.append(root)
        return [{"path": f"{root}/ACME", "root": root}]

    monkeypatch.setattr(account_probe, "account_sets_payload", sets)
    monkeypatch.setattr(
        account_probe,
        "chart_accounts_payload",
        lambda _path: (_ for _ in ()).throw(AssertionError("chart scan must wait")),
    )

    kwargs = {
        "force": True,
        "account_sets_only": True,
        "authorized_roots": ["C:/books", "D:/books-2020", "d:\\books-2020\\"],
    }
    master_refresh.request_master("C:/books", "C:/books/A", **kwargs)
    result = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A", **kwargs))

    assert scans == ["C:/books", "D:/books-2020"]
    assert [row["root"] for row in result[0]["account_sets"]] == [
        "C:/books",
        "D:/books-2020",
    ]


def test_forced_refresh_with_discovery_adds_new_year_folders_once(monkeypatch):
    """「重新读取」+ 全部授权:新建的年度文件夹也扫进来;同一份登记表换个路径看见的只算一次。"""
    stamps = {"C:/books": (1, 1), "E:/70EXP": (2, 2), r"\\server\books": (1, 1), "F:/empty": (3, 3)}
    monkeypatch.setattr(master_refresh, "_sccomp_stamp", lambda root, **_kwargs: stamps.get(root))
    from src.companion import express_machine

    # 新年度只在「Express 位置」下面找（用户 10-24）
    monkeypatch.setattr(
        express_machine,
        "places_roots",
        lambda places: ["C:/books", r"\\server\books", "E:/70EXP", "F:/empty", "G:/missing"],
    )
    monkeypatch.setattr(
        express_locate, "sccomp_company_count", lambda root, **_kwargs: 0 if root == "F:/empty" else 5
    )
    monkeypatch.setattr(
        account_probe, "account_sets_payload", lambda root, **_kwargs: [{"path": f"{root}/A", "root": root}]
    )

    kwargs = {"force": True, "account_sets_only": True, "discover": ("E:/",)}
    master_refresh.request_master("C:/books", "C:/books/A", **kwargs)
    result = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A", **kwargs))

    assert result[0]["roots"] == ["C:/books", "E:/70EXP"]
    assert [row["root"] for row in result[0]["account_sets"]] == ["C:/books", "E:/70EXP"]


def test_unchanged_registry_is_not_rescanned_until_it_changes(monkeypatch):
    """平时只看登记表有没有变:没变不重扫、不出新快照;变了才重扫。"""
    scans = []
    stamp = {"value": (1, 1)}
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    monkeypatch.setattr(master_refresh, "_sccomp_stamp", lambda root, **_kwargs: stamp["value"])
    monkeypatch.setattr(
        account_probe, "account_sets_payload", lambda root, **_kwargs: scans.append(root) or [{"path": "C:/books/A"}]
    )
    monkeypatch.setattr(account_probe, "chart_accounts_payload", lambda _path: [])

    first = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A"))
    assert scans == ["C:/books"]

    for _ in range(5):
        assert master_refresh.request_master("C:/books", "C:/books/A", newer_than=first[1]) == (None, 0.0)
        time.sleep(0.02)
    assert scans == ["C:/books"]

    stamp["value"] = (2, 2)
    second = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A", newer_than=first[1]))
    assert second[1] > first[1]
    assert scans == ["C:/books", "C:/books"]


def test_failed_scan_exposes_request_scoped_error(monkeypatch):
    monkeypatch.setattr(
        account_probe,
        "account_sets_payload",
        lambda _root: (_ for _ in ()).throw(OSError()),
    )
    monkeypatch.setattr(express_locate, "candidate_roots", lambda: [])

    master_refresh.request_master("C:/books", "C:/books/A", force=True)
    deadline = time.time() + 2
    completed_at = 0.0
    while time.time() < deadline and not completed_at:
        _, completed_at = master_refresh.request_master(
            "C:/books", "C:/books/A", force=True
        )
        time.sleep(0.01)

    assert completed_at > 0
    assert (
        master_refresh.refresh_error(
            "C:/books", "C:/books/A", newer_than=completed_at - 1
        )
        == "ERR_MASTER_SCAN_FAILED"
    )


def test_slow_registry_stamp_does_not_hold_back_a_full_scan(monkeypatch):
    """够不到的共享盘读修改时间会卡好几秒(Windows):整套重扫先交结果,修改时间随后再记。"""
    monkeypatch.setattr(master_refresh, "_sccomp_stamp", lambda root, **_kwargs: time.sleep(1.5) or (1, 1))
    monkeypatch.setattr(account_probe, "account_sets_payload", lambda root, **_kwargs: [{"path": f"{root}/A"}])
    kwargs = {"force": True, "account_sets_only": True}

    started = time.monotonic()
    master_refresh.request_master(r"\\server\books", r"\\server\books\A", **kwargs)
    result = _wait(lambda: master_refresh.request_master(r"\\server\books", r"\\server\books\A", **kwargs))

    assert result[0] == {"account_sets": [{"path": r"\\server\books/A"}], "scanned_roots": [r"\\server\books"]}
    assert time.monotonic() - started < 1.0


def test_a_full_rescan_also_looks_for_new_year_folders_without_anyone_clicking(monkeypatch):
    """2026-10-08：启动后第一次整套扫描（之后每天一次）就找新年度文件夹，不用等网页「重新读取」；
    平时只比登记表变没变的那几次不找（不额外跑盘）。"""
    looked = []
    monkeypatch.setattr(master_refresh, "_WATCH_INTERVAL_S", 0.0)
    monkeypatch.setattr(master_refresh, "_sccomp_stamp", lambda root, **_kwargs: (1, 1) if root != "E:/71EXP" else (2, 2))
    from src.companion import express_machine

    monkeypatch.setattr(express_machine, "places_roots", lambda places: looked.append(True) or ["E:/71EXP"])
    monkeypatch.setattr(express_locate, "sccomp_company_count", lambda root, **_kwargs: 5)
    monkeypatch.setattr(account_probe, "account_sets_payload", lambda root, **_kwargs: [{"path": f"{root}/A", "root": root}])
    monkeypatch.setattr(account_probe, "chart_accounts_payload", lambda _path: [])

    first = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A", discover=("E:/",)))
    assert first[0]["roots"] == ["C:/books", "E:/71EXP"]
    assert looked == [True]

    master_refresh.request_master("C:/books", "C:/books/A", newer_than=first[1], discover=("E:/",))
    time.sleep(0.1)
    assert looked == [True]  # 平时的变化检查不找


def test_after_rescan_soon_an_earlier_snapshot_is_never_handed_out_again(monkeypatch):
    """10-20 测试机：设置里「重新查找」重启取任务线程后，头一拍拿到的是进程里缓存的上一遍（账套目录改名时扫的），目录改回
    原名后仍报旧行，直到重启 CC。rescan_soon() 之后之前扫的结果不再交出去，下一次就是新扫的。"""
    scans = []

    def sets(root, **_kwargs):
        scans.append(root)
        return [{"path": "C:/books/A", "scan": len(scans)}]

    monkeypatch.setattr(account_probe, "account_sets_payload", sets)
    monkeypatch.setattr(account_probe, "chart_accounts_payload", lambda _path: [])
    monkeypatch.setattr(express_locate, "candidate_roots", lambda: [])

    first = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A"))
    assert first[0]["account_sets"] == [{"path": "C:/books/A", "scan": 1}]
    # 取任务线程重启（newer_than 从 0 起）：没要求重扫时照旧先交缓存的那一遍
    assert master_refresh.request_master("C:/books", "C:/books/A")[0] == first[0]
    master_refresh.rescan_soon()
    assert master_refresh.request_master("C:/books", "C:/books/A") == (None, 0.0)
    second = _wait(lambda: master_refresh.request_master("C:/books", "C:/books/A"))
    assert second[0]["account_sets"] == [{"path": "C:/books/A", "scan": 2}]
    assert scans == ["C:/books", "C:/books"]


def test_a_year_folder_copied_from_another_is_found(monkeypatch, tmp_path):
    """10-24 验收：整个 71EXP 复制成 72EXP，登记表大小、修改时间原样带过去；原来只比这两项，72EXP 被当成 71EXP 换了个路径而找不进来。
    文件号不同就是另一份；同一个文件经两条路径见到（文件号相同）仍只算一次。"""
    import os
    import shutil

    for name in ("71EXP", "72EXP"):
        (tmp_path / name / "secure").mkdir(parents=True)
    source = tmp_path / "71EXP" / "secure" / "SCCOMP.DBF"
    source.write_bytes(b"x" * 64)
    shutil.copy2(source, tmp_path / "72EXP" / "secure" / "SCCOMP.DBF")
    monkeypatch.setattr(express_locate, "sccomp_path", lambda root: os.path.join(root, "secure", "SCCOMP.DBF"))
    first, copy = (master_refresh._sccomp_stamp(str(tmp_path / name)) for name in ("71EXP", "72EXP"))
    assert first[:2] == copy[:2] and first != copy
    assert master_refresh._sccomp_stamp(str(tmp_path / "71EXP")) == first


def _in_turn(monkeypatch):
    """扫描不另起线程：``request_master`` 是在锁里起线程的，先记下，出来以后用回的那个函数跑。"""
    waiting = []
    monkeypatch.setattr(master_refresh, "threading", types.SimpleNamespace(
        Thread=lambda target, args, name, daemon: types.SimpleNamespace(start=lambda: waiting.append((target, args)))))

    def run():
        while waiting:
            target, args = waiting.pop(0)
            target(*args)

    return run


def test_a_scan_that_failed_is_tried_again_by_itself(monkeypatch):
    """D-206：整遍扫描出错一次后，每次心跳拿到的都是那次空结果，再也不扫；要等人点「重新读取」或重启 CC。现在隔一阵自己再扫。"""
    clock, passes, run = [1_000_000.0], [], _in_turn(monkeypatch)
    monkeypatch.setattr(master_refresh, "time", types.SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
    monkeypatch.setattr(master_refresh, "_signature", lambda *a: ())

    def payload(root, **_kwargs):
        passes.append(clock[0])
        if len(passes) <= 2:
            raise RuntimeError("scan broke")
        return [{"path": root + r"\TEST", "root": root}]

    monkeypatch.setattr(account_probe, "account_sets_payload", payload)

    def beat(after):
        clock[0] += after
        found = master_refresh.request_master(r"C:\69EXP", "", authorized_roots=[r"C:\69EXP"])[0]
        run()
        return found

    assert beat(0) is None and beat(3) is None and len(passes) == 1   # 刚失败：不每拍都重扫
    assert beat(60) is None and len(passes) == 2                      # 第二遍又失败：隔得更久
    assert beat(61) is None and len(passes) == 2
    assert beat(60) is None and len(passes) == 3
    assert [row["root"] for row in beat(1)["account_sets"]] == [r"C:\69EXP"]


def test_a_scan_asked_for_by_a_person_is_still_told_that_it_failed(monkeypatch):
    run = _in_turn(monkeypatch)
    monkeypatch.setattr(account_probe, "account_sets_payload", mock.Mock(side_effect=RuntimeError("scan broke")))
    asked = dict(account_sets_only=True, authorized_roots=[r"C:\69EXP"])
    master_refresh.request_master(r"C:\69EXP", "", force=True, **asked)
    run()
    assert master_refresh.refresh_error(r"C:\69EXP", "", newer_than=0.0, **asked) == "ERR_MASTER_SCAN_FAILED"


def test_a_failed_reread_does_not_hold_back_the_list_the_usual_scan_has_ready(monkeypatch):
    """D-214 审查：平时那遍 100 秒时扫好、还没交；人点的「重新读取」200 秒时出错。下一拍照样交出扫好的那份；再点一次不拿旧错误当结果。"""
    from src.companion import projection_refresh

    ready, asked = {False: ({"account_sets": []}, 100.0), True: (None, 200.0)}, []

    def request(*_args, newer_than, force, **_kwargs):
        asked.append((force, newer_than))
        payload, at = ready[force]
        return (payload, at) if at > newer_than else (None, 0.0)

    monkeypatch.setattr(master_refresh, "request_master", request)
    monkeypatch.setattr(master_refresh, "refresh_error", lambda *_a, newer_than, **_k: "ERR_MASTER_SCAN_FAILED" if newer_than < 200.0 else "")
    state = {"last_master": 50.0, "master_refresh_received_at": 1e12}
    assert projection_refresh.collect_endpoint(state, "R", "", 1e12, True)[2] == "ERR_MASTER_SCAN_FAILED"
    assert projection_refresh.collect_endpoint(state, "R", "", 1e12, False) == ({"account_sets": []}, 100.0, "")
    assert projection_refresh.collect_endpoint(state, "R", "", 1e12, True) == (None, 0.0, "")
    assert asked == [(True, 50.0), (False, 50.0), (True, 200.0)]
