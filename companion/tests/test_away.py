"""回复完成（12-04 E12 真机：CC 窗口最小化 / 看不见时页面被暂停，回复完成弹不出）：心跳带上「上次收到哪一刻为止」与本机页面
设备编号，服务端回 away / mute_sounds；托盘按编号只弹一次（页面弹过也算），人正看着那段不弹，账户静音时应用通知不响。"""
from types import SimpleNamespace

from src.companion import away


def _reset():
    away._after.clear()
    away.set_device("")
    away.connect(None)


def test_first_heartbeat_asks_the_server_for_its_last_minutes_and_carries_the_page_device():
    _reset()
    away.set_device("dev-1-page")
    fields = away.fields("m1")
    assert fields == {"away_after": away.FIRST, "attention_device": "dev-1-page"}   # 负数：服务端按自己的时钟取，不比两边时钟


def test_received_items_move_the_mark_and_reach_the_tray():
    _reset()
    got = []
    away.connect(lambda site, items, muted: got.append((site, [item["id"] for item in items], muted)))
    away.receive("m1", "https://acme", {"away": [{"id": "reply:s1:1", "session": "s1", "at": 100.0},
                                               {"id": "bad"}, "x"], "mute_sounds": True})
    assert got == [("https://acme", ["reply:s1:1"], True)]
    assert away.fields("m1")["away_after"] == 100.0
    away.receive("m1", "https://acme", {"account_sets_unchanged_ok": True})   # 旧服务端：不带 away，什么都不做
    away.receive("m1", "https://acme", {"away": [], "away_now": 150.0})       # 没有新的：不叫托盘，下次从服务端这一刻取
    assert len(got) == 1
    assert away.fields("m1")["away_after"] == 150.0
    assert away.fields("m2")["away_after"] == away.FIRST                       # 按成员分开记


def test_the_tray_pops_once_skips_the_conversation_being_watched_and_follows_the_mute(monkeypatch):
    from PySide6.QtWidgets import QApplication

    from src.companion import gui_tray
    from src.companion.gui_tray import TrayApp

    QApplication.instance() or QApplication([])
    toasts = []
    monkeypatch.setattr(gui_tray.toast, "show", lambda *args, **kwargs: toasts.append((args[:3], kwargs.get("silent"))) or True)
    app = TrayApp.__new__(TrayApp)
    app.tray = SimpleNamespace(showMessage=lambda *args: None)
    app.open_conversation = lambda *args: None
    app._watching = lambda session: session == "s-watch"
    site = "https://acme"
    app._on_away(site, [{"id": "reply:s1:1", "session": "s1", "title": "T", "text": "done", "at": 1.0}], True)
    assert toasts == [(("T", "done", "reply:s1:1"), True)]
    # 页面弹过的同一条（经窗口转来、tag 相同）不再弹；心跳又带来同一条也不弹
    app._notify("T", "done", None, tag="reply:s1:1")
    app._on_away(site, [{"id": "reply:s1:1", "session": "s1", "title": "T", "text": "done", "at": 1.0}], False)
    # 正看着那段：不弹
    app._on_away(site, [{"id": "reply:s-watch:2", "session": "s-watch", "title": "W", "text": "x", "at": 2.0}], False)
    assert len(toasts) == 1
    # 不静音时照常响；一批合成最新一条
    app._on_away(site, [{"id": "reply:s2:3", "session": "s2", "title": "A", "text": "a", "at": 3.0},
                        {"id": "reply:s3:4", "session": "s3", "title": "B", "text": "b", "at": 4.0}], False)
    assert toasts[-1] == (("(2) B", "b", "reply:s3:4"), False)


def test_the_page_device_comes_through_the_bridge():
    from pathlib import Path

    bridge = (Path(__file__).resolve().parents[1] / "src/companion/tomo_bridge.py").read_text(encoding="utf-8")
    assert 'away.set_device(str(args.get("device")))' in bridge


def test_a_reply_from_the_page_pops_through_the_same_tray_path(monkeypatch):
    # 页面经桥转来的回复完成：站点取页面地址，交 away_arrived（界面线程弹，与心跳带回的同一条按编号去重）
    from PySide6.QtWidgets import QApplication

    from src.companion.gui_tray import TrayApp

    QApplication.instance() or QApplication([])
    app = TrayApp.__new__(TrayApp)
    QObjectInit = __import__("PySide6.QtCore", fromlist=["QObject"]).QObject.__init__
    QObjectInit(app)
    got = []
    app.away_arrived.connect(lambda site, items, muted: got.append((site, items, muted)))
    app._page_url = lambda: "https://acme.example/assistant?session=s1"
    app._reply_from_page({"id": "reply:s1:1", "session": "s1"}, True)
    assert got == [("https://acme.example", [{"id": "reply:s1:1", "session": "s1"}], True)]
