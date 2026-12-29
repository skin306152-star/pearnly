# -*- coding: utf-8 -*-
"""加 / 删 Express 位置、「重新查找」之后账套清单扫完一份完整快照，心跳不等下一拍（每分钟一拍）就整份上报（11-06 用户：加了位置
要等一分钟网页「添加公司」才有）。只看这个成员自己的扫描键；「进行中」快照、还在扫、已经报过的、离上一拍不到几秒的都不算。"""

from __future__ import annotations

import importlib
import types

import pytest

from src.companion import master_refresh, worker
from src.companion.config import CompanionConfig

ROOT, BOOK = r"\\srv\d$\ACCOUNT\70EXP", r"\\srv\d$\ACCOUNT\70EXP\TEST"


def _cfg(places=(ROOT,)):
    return types.SimpleNamespace(resolved_express_root=lambda: ROOT, account_dir=BOOK, authorized_roots=[ROOT],
                                 express_places=places)


def _put(payload, completed_at, running=False, root=ROOT):
    key = master_refresh._key(root, BOOK, False, [root])
    master_refresh._refreshes[key] = master_refresh._Refresh(running=running, payload=payload, completed_at=completed_at)


def setup_function(_fn):
    master_refresh._reset_for_tests()


def test_a_finished_full_snapshot_newer_than_the_last_report_sends_the_heartbeat_now():
    _put({"account_sets": [{"path": BOOK}]}, completed_at=200.0)
    state = {"last_heartbeat": 1000.0, "last_master": 100.0}
    assert worker._snapshot_waiting(_cfg(), state, now=1006.0) is True
    assert worker._snapshot_waiting(_cfg(), state, now=1003.0) is False   # 离上一拍不到 5 秒
    state["last_master"] = 200.0                                         # 这一份已经报过
    assert worker._snapshot_waiting(_cfg(), state, now=1006.0) is False


def test_partial_running_or_another_members_snapshot_does_not_count():
    state = {"last_heartbeat": 0.0, "last_master": 0.0}
    _put({"account_sets": [], "partial": True}, completed_at=50.0)       # 「进行中」快照
    assert worker._snapshot_waiting(_cfg(), state, now=100.0) is False
    _put({"account_sets": []}, completed_at=50.0, running=True)          # 还在扫
    assert worker._snapshot_waiting(_cfg(), state, now=100.0) is False
    master_refresh._reset_for_tests()
    _put({"account_sets": []}, completed_at=50.0, root=r"\\srv\d$\ACCOUNT\69EXP")  # 别的成员 / 别的根
    assert worker._snapshot_waiting(_cfg(), state, now=100.0) is False
    assert master_refresh.complete_after("", "", 0.0) is False


def test_the_periodic_loop_reports_as_soon_as_the_snapshot_is_ready(monkeypatch):
    """取任务循环每拍调 `_run_periodic`：一分钟没到，但完整快照扫完了 → 这一拍就上报（不等下一分钟）。"""
    calls = []
    monkeypatch.setattr(worker, "_snapshot_waiting", lambda cfg, state, now: True)
    monkeypatch.setattr(worker, "_adopt_machine_roots", lambda cfg: (_ for _ in ()).throw(RuntimeError("reported")))
    cfg = types.SimpleNamespace(kind="express", heartbeat_interval_s=60)
    state = {"last_heartbeat": 10_000_000_000.0}                          # 刚报过（离下一拍还早）
    worker._run_periodic(cfg, types.SimpleNamespace(health=lambda **kw: calls.append(kw)), state)
    assert state["last_heartbeat"] != 10_000_000_000.0                   # 这一拍进了上报（_adopt 之后被替身打断，异常被吞）


A, B = r"\\srv\d$\ACCOUNT\69EXP", r"\\srv\d$\ACCOUNT\70EXP"


def _beats(monkeypatch, state, snapshots, errors=(), account_dir="", saved=None):
    """依次给几份快照、每份跳一拍心跳 → 每拍报了哪些账套（``None`` = 只说「没变」）。"""
    sent, left, failed = [], list(snapshots), [*errors, *([""] * len(snapshots))]
    row = lambda root: {"root": root, "path": root + r"\TEST", "name": root[-5:], "writable": True, "uid": root}  # noqa: E731
    monkeypatch.setattr(worker, "_adopt_machine_roots", lambda cfg: None)
    monkeypatch.setattr(worker, "_remember_roots", lambda *a: None)
    monkeypatch.setattr(worker, "_drop_gone_roots", lambda cfg: None)
    monkeypatch.setattr(worker, "_settle_account", lambda *a: None)
    monkeypatch.setattr(worker.projection_refresh, "load_account_sets", lambda *a, **k: None)
    monkeypatch.setattr(worker.projection_refresh, "save_account_sets", lambda state, _member: saved is not None and saved.append(
        [item["root"] for item in state.get("reported_account_sets") or []]))
    monkeypatch.setattr(worker.projection_refresh, "collect_endpoint", lambda *a, **k: (left.pop(0), 1.0, failed.pop(0)))
    cfg = CompanionConfig(paired=True, profile_id="p", express_root=A, authorized_roots=[A, B], account_dir=account_dir, kind="express")
    qc = types.SimpleNamespace(health=lambda **report: sent.append(report) or {"ok": True})
    for snapshot in snapshots:
        roots = (snapshot or {}).get("roots_read")
        if roots is not None:
            snapshot.update(account_sets=[row(root) for root in roots], scanned_roots=roots)
        state["last_heartbeat"] = 0.0
        worker._run_periodic(cfg, qc, state)
    assert len(sent) == len(snapshots)
    return [report["account_sets"] and [item["root"] for item in report["account_sets"]] for report in sent], sent


def test_a_scan_that_is_half_way_is_not_reported_as_the_whole_list(monkeypatch):
    """D-200 审查（b3-day-2）：刚接上、本机没有上次的清单时，先扫到的那个根被当整份报上去；服务端按整份收，同期两本只剩一本，等着账套的单
    会不问人就写进它。扫完之前只说「没变」，扫完整份报一次。"""
    half, whole = {"roots_read": [A], "partial": True}, {"roots_read": [A, B]}
    listed, sent = _beats(monkeypatch, {}, [None, half, whole])
    assert listed == [None, None, [A, B]]
    assert [report["account_sets_unchanged"] for report in sent] == [True, True, False]


def test_a_first_pass_that_read_nothing_does_not_make_the_next_half_a_whole_list(monkeypatch):
    """第三次独立审查 A：接上时服务器关着，第一遍一个根都没读成；开机后再扫，扫到一半仍不当整份报。"""
    away = {"roots_read": [], "unread_roots": [A, B], "away": [A, B]}
    listed, sent = _beats(monkeypatch, {}, [away, {"roots_read": [A], "partial": True}, {"roots_read": [A, B]}])
    assert listed == [None, None, [A, B]]
    assert [report["account_sets_unchanged"] for report in sent] == [True, True, False]


@pytest.mark.parametrize("scanned", [False, True])
def test_a_list_from_places_no_longer_given_is_nothing_to_stand_on(monkeypatch, scanned):
    """同上 B：有旧清单，但都不在这个成员现在的位置里（换过位置）；换位置之前扫完过也一样。"""
    old = [{"root": r"\\srv\d$\OLD", "path": r"\\srv\d$\OLD\TEST", "name": "old", "writable": True, "uid": "old"}]
    monkeypatch.setattr(worker, "places_scope", lambda cfg, rows: [row for row in rows if row["root"] in (A, B)])
    state = {"reported_account_sets": old, **({"sets_scanned": True, "sets_known": True} if scanned else {})}
    listed, _sent = _beats(monkeypatch, state, [{"roots_read": [A], "partial": True}, {"roots_read": [A, B]}])
    assert listed == [None, [A, B]]


def test_the_routine_catalogue_waits_until_the_list_has_been_reported(monkeypatch):
    """服务端还没有名单时收到的目录认不出是哪本、会丢掉：这边不先记成已报，名单整份报的那一拍带上。"""
    catalog_refresh = importlib.import_module(worker.__package__ + ".catalog_refresh")
    monkeypatch.setattr(worker, "_in_member_places", lambda *a: True)
    monkeypatch.setattr(catalog_refresh, "request_catalog", lambda *a, **k: ({"products": []}, 5.0))
    state = {}
    _listed, sent = _beats(monkeypatch, state, [None, {"roots_read": [A], "partial": True}, {"roots_read": [A, B]}], account_dir=A + r"\TEST")
    assert [report["catalog"] is not None for report in sent] == [False, False, True]
    assert state["last_catalog"] == 5.0


def test_with_the_last_whole_list_to_stand_on_each_part_is_reported_as_before(monkeypatch):
    before = [{"root": root, "path": root + r"\TEST", "name": "old", "writable": True, "uid": root} for root in (A, B)]
    listed, _sent = _beats(monkeypatch, {"reported_account_sets": before}, [None, {"roots_read": [A], "partial": True}])
    assert [sorted(rows) for rows in listed] == [[A, B], [A, B]]  # 没读到的根沿用上次的，名单不缩水


@pytest.mark.parametrize("scope, outcome", [("endpoint", "ready"), ("endpoint", "error"), ("account_set", "ready"), ("account_set", "error")])
def test_a_read_asked_for_while_the_first_scan_is_half_way_is_answered_when_it_is_whole(monkeypatch, scope, outcome):
    """D-200 复审（b3-day-2）：扫到一半时应答读取请求（读完某一本、读出错、超时都算应答），半份名单会跟着当整份报出去。先不读、不答，请求留着，
    扫完那一拍照常答、名单整份报；只有整份重读出错的当拍答失败。"""
    asked, read = {"request_id": "R-1"}, []
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: (asked["request_id"], scope, "K" if scope == "account_set" else ""))
    monkeypatch.setattr(worker.projection_refresh, "clear", lambda state: asked.update(request_id=""))
    error = "ERR_X" if outcome == "error" else ""

    def account(*_args, **_kwargs):
        read.append(1)
        return {"products": []}, [{"code": "1"}], 2.0, error, not error

    monkeypatch.setattr(worker.projection_refresh, "collect_account", account)
    # 半份之后那一拍没有新快照、整遍扫描报超时（endpoint 的错误只会这样来）
    listed, sent = _beats(monkeypatch, {}, [{"roots_read": [A], "partial": True}, None, {"roots_read": [A, B]}],
                          errors=("", error if scope == "endpoint" else ""))
    assert listed == [None, None, [A, B]]
    for report in sent[:2]:
        assert (report["catalog"], report["accounts"], report["account_sets_unchanged"]) == (None, None, True)
    assert sent[0]["master_refresh_request_id"] is None
    if (scope, outcome) == ("endpoint", "error"):   # 整份重读出错：当拍答失败、不带名单（D-214），整份名单照常随下一次扫完报
        assert (sent[1]["master_refresh_request_id"], sent[1]["master_refresh_error"], sent[2]["master_refresh_request_id"] or None) == ("R-1", "ERR_X", None)
        return
    assert sent[1]["master_refresh_request_id"] is None and not sent[1].get("master_refresh_error")
    assert sent[2]["master_refresh_request_id"] == "R-1" and (sent[2].get("master_refresh_error") or "") == (error if scope == "account_set" else "")
    assert (len(read), asked["request_id"]) == (1 if scope == "account_set" else 0, "")


def test_a_scan_that_fails_outright_is_still_answered(monkeypatch):
    """一个根都没读到、整遍扫描就失败：照旧答失败，网页不一直等（test_worker_payload_gate 也守着）。"""
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: ("R-1", "endpoint", ""))
    _listed, sent = _beats(monkeypatch, {}, [None], errors=("ERR_X",))
    assert (sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"]) == ("R-1", "ERR_X")


GAP = {"unread_roots": [B]}


def test_the_first_list_waits_a_little_for_a_root_that_could_not_be_read(monkeypatch):
    """D-205：第一遍扫完了，可有个根没读成（登记表被 Express 占着、服务器没回应），本机又没有上次的清单可补：缺着它整份报，服务端就当没有那几本，
    同期另一本会被不问人就写进去。先只说「没变」，读成了整份报。"""
    saved = []
    state = {}
    listed, _sent = _beats(monkeypatch, state, [{"roots_read": [A], **GAP}, {"roots_read": [A], **GAP}, {"roots_read": [A, B]}], saved=saved)
    assert listed == [None, None, [A, B]]
    assert saved == [[A, B]]   # 缺根的不存成「上次的清单」：重启后会被当成底稿
    assert "sets_short_at" not in state


def test_a_root_that_stays_unread_does_not_keep_the_others_away_for_good(monkeypatch):
    """早就关掉的旧服务器也在授权里：等满时限照报读到的，电脑不能一直没有账套。"""
    state = {}
    first, _sent = _beats(monkeypatch, state, [{"roots_read": [A], **GAP}])
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    saved = []
    later, _sent = _beats(monkeypatch, state, [None], saved=saved)
    assert (first, later, saved) == ([None], [[A]], [[A]])   # 报了就存：每天关机的电脑下次开机不再重等
    again, _sent = _beats(monkeypatch, state, [{"roots_read": [A], **GAP}])
    assert again == [[A]]   # 从此拿它打底


def test_parts_and_gaps_are_one_question(monkeypatch):
    """先交过半份，扫完又缺着根：半份不能被当成「上次的名单」，照样等。"""
    listed, _sent = _beats(monkeypatch, {}, [{"roots_read": [A], "partial": True}, {"roots_read": [A], **GAP}, {"roots_read": [A], "partial": True},
                                             {"roots_read": [A, B]}])
    assert listed == [None, None, None, [A, B]]


def test_an_account_set_without_its_tax_number_waits_too(monkeypatch):
    """ISINFO 被占着：那一行没有税号，服务端认不出是哪家的，和没报一样。"""
    listed, _sent = _beats(monkeypatch, {}, [{"roots_read": [A, B], "refill_paths": [B + r"\TEST"]}, {"roots_read": [A, B]}])
    assert listed == [None, [A, B]]


def test_a_server_that_is_off_makes_the_list_short_too(monkeypatch):
    """只有「位置所在的服务器不在」这一个记号：同样等。"""
    listed, _sent = _beats(monkeypatch, {}, [{"roots_read": [A], "away": [B]}, None, {"roots_read": [A, B]}])
    assert listed == [None, None, [A, B]]


def test_a_half_that_has_nothing_yet_is_not_an_empty_list(monkeypatch):
    """扫完过、名单如今是空的（换了位置），新一遍扫到一半还一本都没读到：这一拍和扫完之前的每一拍都不报空名单。"""
    state = {"sets_scanned": True, "sets_known": True}
    listed, _sent = _beats(monkeypatch, state, [{"roots_read": [], "partial": True}, None, {"roots_read": [A, B]}])
    assert listed == [None, None, [A, B]]
    assert _beats(monkeypatch, {}, [{"roots_read": []}])[0] == [[]]   # 扫完了、确实一本都没有：照报


@pytest.mark.parametrize("before", [[], [{"roots_read": [], "partial": True}], [{"roots_read": [A], "partial": True}],
                                    [{"roots_read": [A], **GAP}], [{"roots_read": [], "unread_roots": [A, B], "away": [A, B]}]])
def test_a_read_that_fails_is_answered_without_a_list(monkeypatch, before):
    """D-214：名单不全或一本都没有时点「重新读取」，整遍出错或超时：当拍答失败，名单只说「没变」；报空的会清掉服务端原有的账套。"""
    asked = {"now": ("", "", "")}
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: asked["now"])
    state = {}
    assert _beats(monkeypatch, state, before)[0] == [None] * len(before)
    asked["now"] = ("R-1", "endpoint", "")
    listed, sent = _beats(monkeypatch, state, [None], errors=("ERR_MASTER_SCAN_FAILED",))
    assert (listed, sent[0]["account_sets_unchanged"]) == ([None], True)
    assert (sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"]) == ("R-1", "ERR_MASTER_SCAN_FAILED")
    asked["now"] = ("", "", "")
    assert _beats(monkeypatch, state, [{"roots_read": [A, B]}])[0] == [[A, B]]


@pytest.mark.parametrize("read", [(None, None, 0.0, "ERR_ACCOUNT_SET_UNAVAILABLE", False), ({"products": []}, [{"code": "9"}], 2.0, "", True), None])
def test_a_read_that_found_no_account_set_at_all_is_a_failure(monkeypatch, read):
    """D-214：扫完了，但服务器不在、一本都没读到。点整份（``None``）或单本：答失败、不带名单，单本读到的目录和科目也不带。"""
    asked = ("R-1", "account_set", "K") if read else ("R-1", "endpoint", "")
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: asked)
    monkeypatch.setattr(worker.projection_refresh, "collect_account", lambda *a, **k: read)
    listed, sent = _beats(monkeypatch, {}, [{"roots_read": [], "unread_roots": [A, B], "away": [A, B]}])
    assert (listed, sent[0]["account_sets_unchanged"], sent[0]["master_refresh_request_id"]) == ([None], True, "R-1")
    assert sent[0]["master_refresh_error"] == (read and read[3] or "ERR_ACCOUNT_SET_EMPTY")
    assert (sent[0]["catalog"], sent[0]["accounts"]) == (None, None)


def test_a_book_still_being_read_is_not_answered_by_the_scan_that_ends_meanwhile(monkeypatch):
    """单本还在读，恰好这拍整份扫完、一本都没读到：不替它答失败，请求留着等它自己读完。"""
    read = [(None, None, 0.0, "", False), ({"products": []}, [], 2.0, "", True)]
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: ("R-1", "account_set", "K"))
    monkeypatch.setattr(worker.projection_refresh, "collect_account", lambda *a, **k: read.pop(0))
    listed, sent = _beats(monkeypatch, {}, [{"roots_read": [], "unread_roots": [A, B], "away": [A, B]}, None])
    assert listed == [None, None]
    assert [(report["master_refresh_request_id"], report["master_refresh_error"]) for report in sent] == [(None, None), ("R-1", "ERR_ACCOUNT_SET_EMPTY")]


def test_a_read_that_finds_there_really_is_none_reports_the_empty_list(monkeypatch):
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: ("R-1", "endpoint", ""))
    listed, sent = _beats(monkeypatch, {}, [{"roots_read": []}])
    assert (listed, sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"]) == ([[]], "R-1", None)


def test_the_wait_starts_when_there_is_something_to_report(monkeypatch):
    """接入时服务器全关着：那段时间不算在等的四分钟里；换到新位置同样重新等。"""
    state = {}
    _beats(monkeypatch, state, [{"roots_read": [], "unread_roots": [A, B]}])
    assert "sets_short_at" not in state
    assert _beats(monkeypatch, state, [{"roots_read": [A], **GAP}])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    monkeypatch.setattr(worker, "places_scope", lambda cfg, rows: [row for row in rows if row["root"] == B])
    assert _beats(monkeypatch, state, [{"roots_read": [B], "unread_roots": [r"\\srv\d$\ACCOUNT\71EXP"]}])[0] == [None]


def test_reads_asked_for_while_it_waits(monkeypatch):
    """等着的时候：单本读取先不答；整份请求出错也不把缺着的名单带出去；整份请求读完就给，之后不再等。"""
    asked = {"now": ("R-1", "account_set", "K")}
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: asked["now"])
    monkeypatch.setattr(worker.projection_refresh, "collect_account", lambda *a, **k: ({"products": []}, [], 2.0, "", True))
    state = {}
    listed, sent = _beats(monkeypatch, state, [{"roots_read": [A], **GAP}])
    assert (listed, sent[0]["master_refresh_request_id"]) == ([None], None)
    asked["now"] = ("R-2", "endpoint", "")
    listed, sent = _beats(monkeypatch, state, [None], errors=("ERR_X",))
    assert (listed, sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"]) == ([None], "R-2", "ERR_X")   # 答失败，不带名单
    listed, sent = _beats(monkeypatch, state, [{"roots_read": [A], **GAP}])
    assert (listed, sent[0]["master_refresh_request_id"]) == ([[A]], "R-2")
    asked["now"] = ("R-3", "account_set", "K")
    assert _beats(monkeypatch, state, [None])[1][0]["master_refresh_request_id"] == "R-3"


def test_someone_asking_for_the_list_gets_what_there_is(monkeypatch):
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: ("R-1", "endpoint", ""))
    listed, sent = _beats(monkeypatch, {}, [{"roots_read": [A], **GAP}])
    assert (listed, sent[0]["master_refresh_request_id"]) == ([[A]], "R-1")


def test_a_root_that_drops_out_later_stands_on_the_last_list(monkeypatch):
    before = [{"root": root, "path": root + r"\TEST", "name": "old", "writable": True, "uid": root} for root in (A, B)]
    listed, _sent = _beats(monkeypatch, {"reported_account_sets": before}, [{"roots_read": [A], **GAP}])
    assert [sorted(rows) for rows in listed] == [[A, B]]


@pytest.mark.parametrize("scope", ["endpoint", "account_set"])
def test_a_read_answered_while_the_servers_are_off_does_not_let_the_next_half_out(monkeypatch, scope):
    """服务器关着时来的读取请求当拍就答；服务器回来先出半份，仍只说「没变」，扫完整份报。"""
    asked = {"now": ("R-1", scope, "K" if scope == "account_set" else "")}
    monkeypatch.setattr(worker.projection_refresh, "command", lambda state: asked["now"])
    monkeypatch.setattr(worker.projection_refresh, "collect_account", lambda *a, **k: (None, None, 0.0, "ERR_ACCOUNT_SET_UNAVAILABLE", False))
    state = {}
    _listed, sent = _beats(monkeypatch, state, [{"roots_read": [], "unread_roots": [A, B]}])
    assert sent[0]["master_refresh_request_id"] == "R-1"
    asked["now"] = ("", "", "")
    listed, _sent = _beats(monkeypatch, state, [{"roots_read": [A], "partial": True}, {"roots_read": [A, B]}])
    assert listed == [None, [A, B]]


C = r"\\srv\d$\COPY\70EXP"


def _old(*roots):
    return [{"root": root, "path": root + r"\TEST", "name": "old", "writable": True, "uid": root} for root in roots]


@pytest.mark.parametrize("gap", [{"partial": True, "waiting_roots": [C]}, {"unread_roots": [C]}, {"unread_paths": [C + r"\TEST"]},
                                 {"refill_paths": [C + r"\TEST"]}, {"away": [r"\\srv\d$\COPY"]}])
def test_a_place_added_to_a_computer_that_already_has_a_list_waits_until_it_is_read(monkeypatch, gap):
    """D-233：早有名单的电脑新加一个位置，里面同期两本分在两个数据根，只读到一本：上次的名单补不出另一本，缺着报上去，等着账套的单会不问人
    就写进先读到的那本。读成之前只说「没变」；等的时候又来一份缺着的，也不能拿前一份当底。"""
    saved, state = [], {"reported_account_sets": _old(A)}
    listed, sent = _beats(monkeypatch, state, [{"roots_read": [A, B], **gap}, {"roots_read": [A, B], **gap}, None, {"roots_read": [A, B, C]}], saved=saved)
    assert listed == [None, None, None, [A, B, C]]
    assert [report["account_sets_unchanged"] for report in sent] == [True, True, True, False]
    assert saved == [[A, B, C]] and not {"sets_short_at", "sets_base"} & set(state)


def test_a_new_place_that_stays_unread_is_waited_for_once(monkeypatch):
    """新位置的服务器一直不在：等满时限照报读到的；之后每一遍、重启以后都不再等。"""
    gap, state = {"unread_roots": [C]}, {"reported_account_sets": _old(A)}
    assert _beats(monkeypatch, state, [{"roots_read": [A, B], **gap}])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    assert _beats(monkeypatch, state, [None, {"roots_read": [A, B], **gap}, {"roots_read": [A], "partial": True, "waiting_roots": [B, C]}])[0] == [[A, B]] * 3
    again = {"reported_account_sets": _old(A, B)}
    worker.projection_refresh._load_settled(again, "p")
    assert _beats(monkeypatch, again, [{"roots_read": [A], "partial": True, "waiting_roots": [B, C]}, {"roots_read": [A, B], **gap}])[0] == [[A, B]] * 2


def test_a_root_known_to_be_empty_does_not_hold_the_list(monkeypatch):
    """读成过、里面本来就没有账套的数据根：下一遍还没读到它时不等。"""
    state = {"reported_account_sets": _old(A)}
    whole = {"account_sets": _old(A), "scanned_roots": [A, C]}   # C 读成了，一本都没有
    assert _beats(monkeypatch, state, [whole])[0] == [[A]]
    assert _beats(monkeypatch, state, [{"roots_read": [A], "partial": True, "waiting_roots": [C]}])[0] == [[A]]


def test_two_places_that_come_back_one_after_the_other_wait_for_each_other(monkeypatch):
    """独立审查 1：服务器不在、等满过一次的两个新数据根，服务器回来先读完一个：另一个虽有过结论，也等它读完。"""
    away, state = {"unread_roots": [B, C]}, {"reported_account_sets": _old(A)}
    assert _beats(monkeypatch, state, [{"roots_read": [A], **away}])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    listed, _sent = _beats(monkeypatch, state, [None, {"roots_read": [A], **away}, {"roots_read": [A, B], "partial": True, "waiting_roots": [C]},
                                                {"roots_read": [A, B], "unread_roots": [C]}, {"roots_read": [A, B, C]}])
    assert listed == [[A], [A], None, None, [A, B, C]]


@pytest.mark.parametrize("before", [[], [A]])
def test_the_end_of_the_wait_never_lets_half_a_list_out(monkeypatch, before):
    """独立审查 2：等满那一拍正好拿到读到一半的：等这一遍扫完再放，有没有上次的名单都一样。"""
    state = {"reported_account_sets": _old(*before)} if before else {}
    assert _beats(monkeypatch, state, [{"roots_read": [A], "unread_roots": [B, C]}])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    listed, _sent = _beats(monkeypatch, state, [{"roots_read": [A, B], "partial": True, "waiting_roots": [C]}, None, {"roots_read": [A, B], "unread_roots": [C]}])
    assert listed == [None, None, [A, B]]


def test_a_server_switched_off_every_night_does_not_bring_the_wait_back(monkeypatch):
    """独立审查 5：一本一直够不着的账套已经等过；它的服务器晚上关机、早上回来，不为它再等。"""
    stuck, state = {"unread_paths": [A + r"\GONE"]}, {"reported_account_sets": _old(A)}
    assert _beats(monkeypatch, state, [{"roots_read": [A], **stuck}])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    assert _beats(monkeypatch, state, [None, {"roots_read": [], "unread_roots": [A]}, {"roots_read": [A], **stuck}])[0] == [[A]] * 3


def test_books_that_were_not_given_are_not_new_ones(monkeypatch):
    """独立审查第二轮：位置只选了 A 里的一本，同根另一本每遍都读到、从不上报；另有服务器一直关着：只等第一次。"""
    monkeypatch.setattr(worker, "places_scope", lambda cfg, rows: [row for row in rows if row["path"] == A + r"\TEST"])
    other, state = {**_old(A)[0], "path": A + r"\OTHER"}, {"reported_account_sets": _old(A)}
    whole = lambda: {"account_sets": [*_old(A), other], "scanned_roots": [A], "unread_roots": [C]}  # noqa: E731
    assert _beats(monkeypatch, state, [whole()])[0] == [None]
    state["sets_short_at"] -= worker._SHORT_WAIT_S + 1
    assert _beats(monkeypatch, state, [None, whole(), whole()])[0] == [[A]] * 3


def test_a_new_request_starts_its_own_clock(monkeypatch):
    refresh, state = worker.projection_refresh, {}
    refresh.remember(state, {"request_id": "R1"})
    refresh.held_account(state, 0.0, 0.0)
    refresh.remember(state, {"request_id": "R2"})
    asked = state["master_refresh_received_at"]
    refresh.release_account(state, asked + 50)
    assert state["master_refresh_received_at"] == asked


def test_a_read_held_by_the_wait_gets_its_full_time_afterwards(monkeypatch):
    """D-234：等名单压住的单本读取，时限从能读那一拍重新算；一直等不到名单的，连等带读过了时限就答超时，不一直挂着。"""
    refresh, clock = worker.projection_refresh, {"now": 1000.0}
    monkeypatch.setattr(worker, "time", types.SimpleNamespace(time=lambda: clock["now"], monotonic=lambda: clock["now"], sleep=lambda _s: None))
    catalog_refresh = importlib.import_module(worker.__package__ + ".catalog_refresh")
    monkeypatch.setattr(catalog_refresh, "request_target_catalog", lambda *a, **k: ({"catalog": {"products": []}, "accounts": []}, 2.0))
    ask = lambda: {"master_refresh_request": {"request_id": "R", "scope_kind": "account_set", "account_set_key": A + r"\TEST"},  # noqa: E731
                   "master_refresh_received_at": 1000.0}
    state = ask()
    assert _beats(monkeypatch, state, [None])[1][0]["master_refresh_request_id"] is None
    clock["now"] += refresh._REFRESH_TIMEOUT_S + 6
    _listed, sent = _beats(monkeypatch, state, [{"roots_read": [A, B]}])
    assert (sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"], sent[0]["catalog"]) == ("R", None, {"products": []})
    clock["now"], stuck = 1000.0, ask()
    _beats(monkeypatch, stuck, [None])
    clock["now"] += refresh._REFRESH_TIMEOUT_S + worker._SHORT_WAIT_S
    listed, sent = _beats(monkeypatch, stuck, [None])
    assert (listed, sent[0]["master_refresh_request_id"], sent[0]["master_refresh_error"]) == ([None], "R", "ERR_MASTER_REFRESH_TIMEOUT")
