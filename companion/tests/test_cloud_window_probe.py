# -*- coding: utf-8 -*-
"""云端连接窗口尺寸试验（试验分支专用）：本机开关、会话宽高、等比居中、SmartSizing、远端缩放、注册表开关。"""
from __future__ import annotations

import json

import pytest

from companion.cloud_link import nonscriptable as ns
from companion.cloud_link import window, window_probe
from companion.cloud_link.window_probe import ProbeConfig

from test_cloud_window_session import FakeAx, _fake_window, qt_app  # noqa: F401 - qt_app 是夹具


def test_default_is_stretch_with_the_default_session():
    config = window_probe.parse(None)
    assert config == ProbeConfig("stretch", None, False)
    assert config.smart_sizing and config.scale == 0
    assert window_probe.session_size(config, (2560, 1440)) == (1280, 800)


@pytest.mark.parametrize("data,expected", [
    ({"mode": "FIXED"}, ProbeConfig("fixed")),
    ({"mode": "screen", "size": [1366, 768]}, ProbeConfig("screen", (1366, 768))),
    ({"mode": "nope", "size": "x", "suppress_when_minimized": "true"}, ProbeConfig()),
    ({"suppress_when_minimized": True}, ProbeConfig(suppress_when_minimized=True)),
])
def test_parse_takes_only_known_values(data, expected):
    assert window_probe.parse(data) == expected


def test_load_reads_the_local_file_and_falls_back(tmp_path):
    path = tmp_path / window_probe.FILE_NAME
    assert window_probe.load(path) == ProbeConfig()
    path.write_text(json.dumps({"mode": "screen", "size": [1920, 1080]}), encoding="utf-8")
    assert window_probe.load(path) == ProbeConfig("screen", (1920, 1080))
    path.write_text("{bad", encoding="utf-8")
    assert window_probe.load(path) == ProbeConfig()


@pytest.mark.parametrize("config,screen,expected", [
    (ProbeConfig("screen"), (1920, 1080), (1920, 1080)),
    (ProbeConfig("screen"), (1024, 600), (1280, 768)),        # 下限 1280×768
    (ProbeConfig("screen"), (5120, 2880), (3840, 2160)),      # 控件上限
    (ProbeConfig("screen"), None, (1280, 800)),               # 拿不到屏幕
    (ProbeConfig("fixed"), (1920, 1080), (1280, 800)),
    (ProbeConfig("stretch", (2560, 1440)), None, (2560, 1440)),   # 指定宽高：任何模式都生效
    (ProbeConfig("screen", (100, 100)), (1920, 1080), (640, 640)),
])
def test_session_size(config, screen, expected):
    assert window_probe.session_size(config, screen) == expected


def test_scale_is_only_set_for_the_screen_mode():
    assert ProbeConfig("screen").scale == 100
    assert ProbeConfig("stretch").scale == 0 and ProbeConfig("fixed").scale == 0
    assert not ProbeConfig("fixed").smart_sizing


def test_registry_is_written_only_when_switched_on():
    wrote = []
    assert window_probe.apply_registry(ProbeConfig(), write=lambda: wrote.append(1)) is False and wrote == []
    assert window_probe.apply_registry(ProbeConfig(suppress_when_minimized=True), write=lambda: wrote.append(1))
    assert wrote == [1]

    def boom():
        raise OSError("denied")

    assert window_probe.apply_registry(ProbeConfig(suppress_when_minimized=True), write=boom) is False


@pytest.mark.parametrize("client,expected", [
    ((1280, 800), (0, 0, 1280, 800)),
    ((1281, 801), (0, 0, 1281, 801)),          # 取整多出的 1 像素也铺满（不再露白线）
    ((1920, 1080), (96, 0, 1728, 1080)),       # 宽屏：高占满、左右留边
    ((1280, 1000), (0, 100, 1280, 800)),       # 高窗：宽占满、上下留边
    ((400, 250), (0, 0, 400, 250)),
    ((0, 0), (0, 0, 1, 1)),
])
def test_content_rect_keeps_the_aspect_and_centres(client, expected):
    assert window.content_rect(client[0], client[1], 1280, 800) == expected


def test_connect_params_carry_smart_sizing_and_scale():
    params = window.ConnectParams.make(host="198.51.100.7", port=3390, user="u", domain="d", tunnel_drive="x",
                                       width=1920, height=1080, smart_sizing=True, scale=100)
    assert (params.width, params.height, params.smart_sizing, params.scale) == (1920, 1080, True, 100)
    with pytest.raises(window.rdp.RdpValueError):
        window.ConnectParams.make(host="h", port=1, user="u", domain="", tunnel_drive="x", scale=50)


def test_apply_settings_turns_on_smart_sizing_and_passes_the_scale():
    params = window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="x",
                                       smart_sizing=True, scale=100)
    ax, seen = FakeAx(), []
    window.apply_settings(ax, params, "pw", nonscriptable=lambda c, n: seen.append(n))
    assert ax.subs["AdvancedSettings9"].props["SmartSizing"] is True
    assert seen == [window.NonScriptable(enable_credssp=True, drive="X", scale=100)]
    plain = window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="x")
    ax = FakeAx()
    window.apply_settings(ax, plain, "pw", nonscriptable=lambda c, n: None)
    assert "SmartSizing" not in ax.subs["AdvancedSettings9"].props


def test_stretch_window_can_grow_and_places_the_control_centred(qt_app, monkeypatch):  # noqa: F811
    params = window.ConnectParams.make(host="198.51.100.7", port=3390, user="u", domain="d", tunnel_drive="x",
                                       smart_sizing=True)
    w, host, _ = _fake_window(monkeypatch, params=params)
    w.show()
    w.resize(1600, 800)
    qt_app.processEvents()
    assert w.minimumSize() != w.maximumSize()           # 可拉大
    ratio = float(w.devicePixelRatioF() or 1.0)
    client = (round(w.width() * ratio), round(w.height() * ratio))
    assert host.places[-1] == window.content_rect(client[0], client[1], 1280, 800)
    assert host.sizes == []                              # 不再按一比一摆
    w.close()


class ScaleCalls:
    def __init__(self, fail=0):
        self.log, self.fail = [], fail

    def query(self, ptr, iid):
        self.log.append(("query", ptr, iid))
        return 0x7000

    def put_property_ulong(self, ptr, index, name, value):
        self.log.append(("put", ptr, index, name, value))
        return self.fail

    def release(self, ptr):
        self.log.append(("release", ptr))


def test_set_scale_sets_both_factors_and_releases():
    calls = ScaleCalls()
    assert ns.set_scale(0x1000, 100, calls=calls) == []
    assert calls.log == [("query", 0x1000, ns.IID_EXTENDED_SETTINGS),
                         ("put", 0x7000, ns.V_PUT_PROPERTY, "DesktopScaleFactor", 100),
                         ("put", 0x7000, ns.V_PUT_PROPERTY, "DeviceScaleFactor", 100),
                         ("release", 0x7000)]
    failed = ns.set_scale(0x1000, 100, calls=ScaleCalls(fail=0x80070057))
    assert failed == ["DesktopScaleFactor 80070057", "DeviceScaleFactor 80070057"]


@pytest.mark.parametrize("data,depth,cache", [
    ({}, None, None),
    ({"color_depth": 32, "bitmap_persistence": False}, 32, False),
    ({"color_depth": 24, "bitmap_persistence": True}, 24, True),
    ({"color_depth": 8, "bitmap_persistence": "yes"}, None, None),
    ({"color_depth": True}, None, None),
])
def test_colour_depth_and_bitmap_cache_switches(data, depth, cache):
    config = window_probe.parse(data)
    assert (config.color_depth, config.bitmap_persistence) == (depth, cache)


def test_defaults_keep_sixteen_bit_colour_and_leave_the_bitmap_cache_alone():
    params = window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="x")
    ax = FakeAx()
    window.apply_settings(ax, params, "pw", nonscriptable=lambda c, n: None)
    adv = ax.subs["AdvancedSettings9"].props
    assert ax.props["ColorDepth"] == 16
    assert "BitmapPersistence" not in adv and "BitmapPeristence" not in adv


def test_colour_depth_and_bitmap_cache_go_into_the_control():
    params = window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="x", color_depth=32,
                                       bitmap_persistence=False)
    ax = FakeAx()
    window.apply_settings(ax, params, "pw", nonscriptable=lambda c, n: None)
    assert ax.props["ColorDepth"] == 32 and ax.subs["AdvancedSettings9"].props["BitmapPersistence"] == 0
    old = FakeAx(refuse={"BitmapPersistence"})   # 旧控件只认旧拼法
    params = window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="x", bitmap_persistence=True)
    window.apply_settings(old, params, "pw", nonscriptable=lambda c, n: None)
    assert old.subs["AdvancedSettings9"].props["BitmapPeristence"] == 1
    with pytest.raises(window.rdp.RdpValueError):
        window.ConnectParams.make(host="h", port=1, user="u", domain="", tunnel_drive="x", color_depth=8)
