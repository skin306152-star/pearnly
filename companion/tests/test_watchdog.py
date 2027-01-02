# -*- coding: utf-8 -*-
"""看门狗纯逻辑:存活信标卡死判定 + 自愈退避封顶(用假时钟,确定性无 sleep)。"""
from companion import watchdog


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, s: float) -> None:
        self.now += s


def test_stall_limit_floor_and_scale():
    # 心跳 60s → 3× = 180s;心跳很小时不低于 90s 地板。
    assert watchdog.stall_limit_seconds(60) == 180.0
    assert watchdog.stall_limit_seconds(1) == 90.0
    assert watchdog.stall_limit_seconds(0) == 90.0


def test_is_stalled_threshold():
    assert not watchdog.is_stalled(90.0, 90.0)  # 恰等阈值不算卡(严格大于才判)
    assert watchdog.is_stalled(90.1, 90.0)


def test_liveness_tick_resets_stall():
    clk = _FakeClock()
    live = watchdog.Liveness(clock=clk)
    assert live.stall_seconds() == 0.0
    clk.advance(120)
    assert live.stall_seconds() == 120.0  # 一直没 tick → 停顿累积
    live.tick()
    assert live.stall_seconds() == 0.0  # tick 后归零(循环还在转)


def test_liveness_never_negative():
    clk = _FakeClock()
    live = watchdog.Liveness(clock=clk)
    clk.now -= 5  # 时钟倒退(理论不该发生)也不返负值
    assert live.stall_seconds() == 0.0


def test_heal_backoff_caps_within_window():
    clk = _FakeClock()
    bo = watchdog.HealBackoff(max_heals=3, window_s=300.0, clock=clk)
    for _ in range(3):
        assert bo.allowed()
        bo.record()
    assert not bo.allowed()  # 窗口内第 4 次被封顶 → 停手改报错


def test_heal_backoff_recovers_after_window():
    clk = _FakeClock()
    bo = watchdog.HealBackoff(max_heals=2, window_s=300.0, clock=clk)
    bo.record()
    bo.record()
    assert not bo.allowed()
    clk.advance(301)  # 旧事件滑出窗口 → 重新允许自愈
    assert bo.allowed()


def test_operator_progress_stays_fresh_only_while_marked():
    """代录进展时标（12-04 706）：引擎每次动作 / 等待一拍就 mark；一段时间不 mark（卡在某个调用里不回）就过期。
    要做一件本身有时限、但久一点的事（一轮 AI 请求）前按那件事的时限 mark。"""
    clock = _FakeClock()
    progress = watchdog.Progress(fresh_s=60.0, clock=clock)
    assert progress.fresh()
    clock.advance(59)
    assert progress.fresh()
    clock.advance(2)
    assert not progress.fresh()
    progress.mark()
    clock.advance(30)
    assert progress.fresh()
    progress.mark(hold_s=200)
    clock.advance(150)
    assert progress.fresh()
    clock.advance(60)
    assert not progress.fresh()


def test_the_operator_side_beat_stops_when_the_engine_makes_no_progress(monkeypatch):
    """录单期间旁路每秒替取任务线程报活，只在引擎真有进展时报：卡死时看门狗看得见（原来无条件报活，12-04 一张单卡了约
    4 分钟，所有成员心跳停了，看门狗却没看见）。"""
    import time

    from companion.gui_tray_workers import PollWorker

    for fresh_s, stalled in ((0.0, True), (60.0, False)):
        monkeypatch.setattr(watchdog, "OPERATOR", watchdog.Progress(fresh_s=fresh_s))
        pw = PollWorker([])
        pw._beating(lambda: time.sleep(1.3))
        assert (pw.stall_seconds() >= 1.2) is stalled, fresh_s


def test_the_batch_runners_own_waits_keep_the_operator_progress_fresh(monkeypatch):
    """批次自己的等待（暂停、等服务器恢复）也刷新代录进展时标（审查第 1 条：只 sleep 不刷新，约 150 秒被判卡死重启）。"""
    from companion.express_operator.batch import BatchState, BatchStore, Runner

    clock = _FakeClock()
    monkeypatch.setattr(watchdog, "OPERATOR", watchdog.Progress(fresh_s=60.0, clock=clock))
    seen = []

    def sleep(seconds):
        clock.advance(seconds)
        seen.append(watchdog.OPERATOR.fresh())

    state = BatchState.new("x", "TEST", "/tmp/book", [])
    r = Runner(state, BatchStore(__import__("pathlib").Path("/nonexistent")), None, None, None, sleep=sleep)
    clock.advance(500)
    r.sleep(300)  # 等服务器恢复的一拍（net_poll_s 可能很长）
    assert seen == [True] and watchdog.OPERATOR.fresh()


def test_mrerp_desk_calls_keep_the_operator_progress_fresh_but_window_peeks_do_not(monkeypatch):
    """MR.ERP 代录每次 desk 调用都刷新进展时标（审查第 2 条）；CC 窗口来要实时画面（带 ``wait``）不算录单在动。"""
    from companion.mrerp_operator.web_desk import ProcessDesk

    clock = _FakeClock()
    monkeypatch.setattr(watchdog, "OPERATOR", watchdog.Progress(fresh_s=60.0, clock=clock))

    class Desk(ProcessDesk):
        alive = True

        def _call(self, op, timeout, wait, args):
            clock.advance(timeout)  # 一问用了这么久
            return {"ok": True, "fresh": watchdog.OPERATOR.fresh()}

    desk = Desk(command=["x"], cwd=".")
    clock.advance(500)
    assert desk.call("state", timeout=100)["fresh"] is True and watchdog.OPERATOR.fresh()
    clock.advance(500)
    assert desk.call("shot", timeout=1, wait=0.5)["fresh"] is False and not watchdog.OPERATOR.fresh()


def test_a_write_still_going_on_is_not_a_stuck_worker(monkeypatch):
    """D-281：热门物料一张写几十分钟也不重启取任务线程；写入程序不动了，看门狗照常管。"""
    from types import SimpleNamespace

    from companion import gui_tray

    clock = _FakeClock()
    monkeypatch.setattr(watchdog, "WRITER", watchdog.Progress(fresh_s=30.0, clock=clock))
    restarted = []
    tray = SimpleNamespace(worker=SimpleNamespace(isRunning=lambda: True, _stop=False, stall_seconds=lambda: 5000.0), configs=[],
                           _heal=watchdog.HealBackoff(), lang="zh", _restart_worker=lambda: restarted.append(1))
    monkeypatch.setattr(gui_tray, "activity", lambda *_a, **_k: None)
    check = next(one for one in vars(gui_tray).values() if isinstance(one, type) and "_watchdog_check" in vars(one))._watchdog_check
    check(tray)
    assert restarted == []
    clock.advance(31)
    check(tray)
    assert restarted == [1]
