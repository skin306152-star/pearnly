# -*- coding: utf-8 -*-
"""云端 Express 核公司的替代依据（主会话 12-16）：状态栏读不到字（BCGPStatusBar）时按进程占用判是不是进对了账套。

覆盖：占对 / 占了别的目录 / 两个目录都占 / 没占 / 查询失败或超时；本地状态栏（msctls_statusbar）照旧读字、不查占用。
"""
from __future__ import annotations

import time

import pytest
from _fake_express import FakeExpress

from companion.express_operator import book_holders as H
from companion.express_operator import recipe as R
from companion.express_operator.engine import NeedHuman
from companion.express_operator.session import Session

RECIPE = R.load()
PID = 4242


def _books(tmp_path):
    root = tmp_path / "ExpressI-Cloud"
    for name in ("TEST", "DAT", "secure", "Help"):
        (root / name).mkdir(parents=True)
    for name in ("TEST", "DAT", "secure"):
        (root / name / "STMAS.DBF").write_bytes(b"")
    (root / "ExpressI-Cloud.exe").write_bytes(b"")
    return root


def test_other_books_lists_sibling_account_folders_only(tmp_path):
    root = _books(tmp_path)
    found = H.other_books(str(root / "TEST"), str(root))
    assert [p.split("\\")[-1].split("/")[-1] for p in found] == ["DAT"]   # 系统表 secure、没有表的 Help、目标自己都不算


@pytest.mark.parametrize("holders, expected", [
    ({"T": [PID], "D": []}, H.OK),                 # 占对
    ({"T": [], "D": [PID]}, H.OTHER),              # 占了别的目录
    ({"T": [PID], "D": [PID]}, H.OTHER),           # 两个目录都占
    ({"T": [], "D": []}, H.NONE),                  # 没占
    ({"T": [77], "D": []}, H.NONE),                # 占着的是别的进程（人开的 Express）
])
def test_verdict(holders, expected):
    assert H.verdict(PID, holders, "T") == expected


def test_verdict_without_a_pid_is_never_ok():
    assert H.verdict(None, {"T": [PID]}, "T") == H.NONE


def test_query_fails_on_error_and_on_timeout(tmp_path):
    root = _books(tmp_path)
    assert H.query([str(root / "TEST")], holders_of=lambda files: [PID] if files else []) == {str(root / "TEST"): [PID]}

    def boom(_files):
        raise OSError("RmGetList 5")

    with pytest.raises(OSError):
        H.query([str(root / "TEST")], holders_of=boom)
    with pytest.raises(OSError):
        H.query([str(root / "TEST")], timeout=0.05, holders_of=lambda _f: time.sleep(1) or [])


class CloudMain:
    """云端 Express 进了公司后的主窗：状态栏是 BCGPStatusBar、读不到任何字（12-01 真机）；占用查询按给定的回。"""

    def __init__(self, sim, holders=None, fail=False, status_cls="BCGPStatusBar:400000:8:10003:10"):
        self.sim, self.holders, self.fail, self.status_cls = sim, holders or {}, fail, status_cls
        self.asked = []

    def act(self, actions, windows=True):
        if actions and actions[0].get("do") == "book_holders":
            self.asked.append(list(actions[0]["dirs"]))
            if self.fail:
                return {"results": [{"ok": False, "error": "book holders query timed out", "refused": True}]}
            return {"results": [{"ok": True, "holders": self.holders}]}
        reply = self.sim.act(actions, windows)
        if actions and actions[0].get("do") == "windows":
            reply["results"][0]["windows"] = [
                dict(w, texts=[], kids=[[self.status_cls, 0, 780, 1280, 20], ["MDIClient", 0, 40, 1280, 740]])
                if not w["owned"] else w for w in reply["results"][0]["windows"]]
        return reply


def _session(desk, account_dir, exe=""):
    s = Session(desk, RECIPE, express_exe=exe, account_dir=account_dir, company_name="บริษัท Pearnly จำกัด",
                credential_target="t", account_open=lambda _d: False, sleep=lambda _s: None)
    s.pid = PID   # CC 自己起的那个 Express（已绑定）
    return s


def _cloud(tmp_path, **kw):
    root = _books(tmp_path)
    target, other = str(root / "TEST"), str(root / "DAT")
    sim = FakeExpress(RECIPE.data, company=r"บริษัท Pearnly จำกัด (D:\x\ExpressI-Cloud\TEST) by BIT9")
    holders = {k: v for k, v in (kw.pop("holders", {}) or {}).items()}
    desk = CloudMain(sim, holders={target if k == "T" else other: v for k, v in holders.items()}, **kw)
    return desk, _session(desk, target, str(root / "ExpressI-Cloud.exe")), target, other


def test_cloud_main_window_held_by_our_express_is_the_right_book(tmp_path):
    desk, s, target, other = _cloud(tmp_path, holders={"T": [PID], "D": []})
    s.ensure_open()
    assert s.attached and s.holder_verdict == H.OK
    assert desk.asked and desk.asked[0] == [target, other]   # 目标在前，同一数据根下其余账套目录跟着查


def test_cloud_main_window_holding_another_book_stops_as_the_wrong_company(tmp_path):
    for holders in ({"T": [], "D": [PID]}, {"T": [PID], "D": [PID]}):
        desk, s, *_ = _cloud(tmp_path / str(len(holders["T"])), holders=holders)
        with pytest.raises(NeedHuman) as e:
            s.ensure_open()
        assert e.value.reason == "company_mismatch" and not s.attached


def test_cloud_main_window_holding_no_book_defers_the_check_to_the_document_window(tmp_path):
    """12-22 真机：云端这版 Express 停在主窗时一个表文件都不开，主窗上按占用核永远是 none。等一小会儿仍查不到（没出错）就先
    放行、记「推迟」，单据窗口打开后再核：开着目标账套才清掉；开着别的 → 开错公司；一直查不到 → 认不出的画面。都不写。"""
    desk, s, target, other = _cloud(tmp_path / "a", holders={"T": [], "D": []})
    s.ensure_open()
    assert s.attached and s.company_deferred and len(desk.asked) >= 2
    desk.holders = {target: [PID], other: []}          # 单据窗口打开后 Express 才开这本账套的表
    s.confirm_company()
    assert not s.company_deferred and s.holder_verdict == H.OK
    asked = len(desk.asked)
    s.confirm_company()                                # 每一张点新增之前都再查一次（D-252）：开着以后可能被人换到别的公司
    assert len(desk.asked) == asked + 1
    desk.holders = {target: [], other: [PID]}
    with pytest.raises(NeedHuman) as e:
        s.confirm_company()
    assert e.value.reason == "company_mismatch" and s.hands_off

    desk, s, target, other = _cloud(tmp_path / "b", holders={"T": [], "D": []})
    s.ensure_open()
    desk.holders = {target: [], other: [PID]}
    with pytest.raises(NeedHuman) as e:
        s.confirm_company()
    assert e.value.reason == "company_mismatch" and s.company_deferred

    desk, s, *_ = _cloud(tmp_path / "c", holders={"T": [], "D": []})
    s.ensure_open()
    with pytest.raises(NeedHuman) as e:
        s.confirm_company()
    assert e.value.reason == "unknown_screen" and "document window open" in e.value.detail and \
        "book holders: none" in e.value.detail and s.company_deferred


def test_holders_showing_up_a_moment_after_the_document_window_are_waited_for(tmp_path):
    """占用比窗口晚 1–2 秒出现：单据窗口打开后的核对接着查，不在第一次 none 时下结论；主窗上 none 的那一小会儿也不判成开错公司。"""
    desk, s, target, other = _cloud(tmp_path, holders={"T": [], "D": []})
    s.ensure_open()                     # 主窗上 none：没有 company_mismatch，推迟
    late = {"n": 0}
    plain = desk.act

    def act(actions, windows=True):
        if actions and actions[0].get("do") == "book_holders":
            late["n"] += 1
            desk.holders = {target: [PID] if late["n"] >= 3 else [], other: []}
        return plain(actions, windows)

    desk.act = act
    s.confirm_company()
    assert late["n"] == 3 and not s.company_deferred and s.holder_verdict == H.OK


def test_cloud_main_window_unqueryable_ends_as_an_unknown_screen(tmp_path):
    desk, s, *_ = _cloud(tmp_path / "b", fail=True)
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "unknown_screen" and "timed out" in e.value.detail and not s.attached


def test_a_query_that_fails_is_not_the_wrong_company(tmp_path):
    """主窗已经有字、不算刚启动时，占用查询出错原来落到「开错公司」、整批停（12-27 整批审查 O3）：查不出来不等于开错了，接着查；
    查得到就照常进，等满时限按认不出的画面停，带上出错原因。"""
    desk, s, target, other = _cloud(tmp_path / "a", fail=True)
    s._starting = lambda: False
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "unknown_screen" and "timed out" in e.value.detail and not s.attached and len(desk.asked) > 2

    for holders, reason in (({"T": [PID], "D": []}, ""), ({"T": [], "D": [PID]}, "company_mismatch")):
        desk, s, *_ = _cloud(tmp_path / ("b" + reason), holders=holders, fail=True)
        s._starting = lambda: False
        plain = desk.act

        def act(actions, windows=True, desk=desk, plain=plain):
            desk.fail = len(desk.asked) < 2                       # 前两次出错，之后查得到
            return plain(actions, windows)

        desk.act = act
        if reason:
            with pytest.raises(NeedHuman) as e:
                s.ensure_open()
            assert e.value.reason == reason and not s.attached
        else:
            s.ensure_open()
            assert s.attached and s.holder_verdict == H.OK


def test_a_query_that_keeps_failing_stops_by_the_clock(tmp_path, monkeypatch):
    """云端查一次可能要好几秒：时限也按真钟算，不按假定的等待秒数一直查下去。"""
    from companion.express_operator import session as session_module

    now = [0.0]
    monkeypatch.setattr(session_module.time, "monotonic", lambda: now[0])
    desk, s, *_ = _cloud(tmp_path, fail=True)
    s._starting = lambda: False
    plain = desk.act

    def slow(actions, windows=True):
        if actions and actions[0].get("do") == "book_holders":
            now[0] += 10
        return plain(actions, windows)

    desk.act = slow
    with pytest.raises(NeedHuman) as e:
        s.ensure_open()
    assert e.value.reason == "unknown_screen" and now[0] <= session_module.OPEN_SECONDS + 40


def test_a_readable_status_bar_never_falls_back_to_file_holders(tmp_path):
    # 本地 Express：状态栏是通用控件，字读不出来就是没核对上，不改用占用（只给云端那种读不到字的控件用）
    desk, s, *_ = _cloud(tmp_path, holders={"T": [PID]}, status_cls="msctls_statusbar32")
    with pytest.raises(NeedHuman):
        s.ensure_open()
    assert desk.asked == [] and not s.attached


def test_each_change_of_the_holders_verdict_is_logged_once_with_what_was_found(tmp_path, caplog):
    """云端真机上这一步只能靠日志定因：进程号、比了几个目录、目标目录表文件数、谁开着哪个目录；等待中每 2 秒查一次，结论不变不重复记。"""
    import logging

    desk, s, *_ = _cloud(tmp_path / "a", holders={"T": [], "D": []})
    with caplog.at_level(logging.INFO):
        s.ensure_open()   # 一直查不到：推迟到单据窗口再核（不抛）
    lines = [r.getMessage() for r in caplog.records if "operator book holders" in r.getMessage()]
    assert len(desk.asked) > 1 and len(lines) == 1 and s.company_deferred
    assert f"pid={PID}" in lines[0] and "dirs=2" in lines[0] and "target=TEST" in lines[0] and "verdict=none" in lines[0]

    desk, s, *_ = _cloud(tmp_path / "b", holders={"T": [PID], "D": [7]})
    with caplog.at_level(logging.INFO):
        caplog.clear()
        s.ensure_open()
    line = next(r.getMessage() for r in caplog.records if "operator book holders" in r.getMessage())
    assert "verdict=ok" in line and f"TEST=[{PID}]" in line and "DAT=[7]" in line

    desk, s, *_ = _cloud(tmp_path / "c", fail=True)
    with caplog.at_level(logging.INFO):
        caplog.clear()
        with pytest.raises(NeedHuman):
            s.ensure_open()
    assert any("error='book holders query timed out'" in r.getMessage() for r in caplog.records)
