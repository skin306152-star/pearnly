# -*- coding: utf-8 -*-
"""云端那份 CC 起来时没会话（11-30 真机：自升级后新进程等不到会话，旧会话读后即删、只在旧进程内存里）→ 在 ctl 放空标记请桥换会话；
桥看到就删标记、换新会话，30 秒内最多响应一次。标记里不带任何秘密。"""
from __future__ import annotations

from companion.cloud_link import cloud_side, dir_watch
from companion.cloud_link import tunnel_protocol as protocol

from test_cloud_host import _host, _saved
from test_cloud_side import _tunnel, _write_session


def _wanted(root):
    return root / "ctl" / protocol.SESSION_WANTED_FILE


def test_the_cloud_asks_for_a_session_with_an_empty_marker_and_takes_the_new_one(tmp_path):
    root = _tunnel(tmp_path)
    watcher = dir_watch.ManualWatcher()
    rounds = []

    def factory(path):
        rounds.append(path)
        if len(rounds) == 1:
            assert _wanted(root).exists() and _wanted(root).read_bytes() == b""   # 空的：不带会话号、密钥或别的
        if len(rounds) == 2:   # 桥看到标记：删标记、写新会话
            _wanted(root).unlink()
            _write_session(root, protocol.new_session())
            watcher.notify()
        return watcher

    link = cloud_side.connect(lambda: False, find=lambda: root, sleep=lambda _s: None, watch_factory=factory, most=0.2)
    assert link is not None and len(rounds) == 2


def test_a_session_that_arrives_another_way_takes_back_the_marker(tmp_path):
    # 放了标记后桥因为别的原因（人点重新连接）写来会话：拿到会话就收回标记，桥不会再对着旧标记换一次
    root = _tunnel(tmp_path)
    watcher = dir_watch.ManualWatcher()

    def factory(path):
        _write_session(root, protocol.new_session())
        watcher.notify()
        return watcher

    link = cloud_side.connect(lambda: False, find=lambda: root, sleep=lambda _s: None, watch_factory=factory, most=0.2)
    assert link is not None and not _wanted(root).exists()


def test_the_marker_is_not_put_again_while_it_waits_or_within_the_gap(tmp_path):
    root = _tunnel(tmp_path)
    assert cloud_side.want_session(root, None, 100.0) == 100.0 and _wanted(root).read_bytes() == b""
    _wanted(root).unlink()
    assert cloud_side.want_session(root, 100.0, 110.0) == 100.0 and not _wanted(root).exists()   # 不到 30 秒
    assert cloud_side.want_session(root, 100.0, 131.0) == 131.0 and _wanted(root).exists()
    stamp = _wanted(root).stat().st_mtime_ns
    assert cloud_side.want_session(root, 100.0, 200.0) == 200.0 and _wanted(root).stat().st_mtime_ns == stamp  # 还在：不重写


def test_without_the_drive_the_marker_is_skipped_quietly(tmp_path):
    missing = tmp_path / "gone"
    assert cloud_side.want_session(missing, None, 1.0) is None


def _running_host(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    host.start()
    clock = {"now": 1000.0}
    host._clock = lambda: clock["now"]
    host.ctl_file.unlink()   # 云端取走了 start 时写的会话
    return host, clock


def test_the_bridge_answers_with_a_new_session_and_removes_the_marker(tmp_path):
    host, clock = _running_host(tmp_path)
    before = host._session
    _wanted(host.root).write_bytes(b"")
    host.pump()
    assert not _wanted(host.root).exists()
    assert host.ctl_file.exists() and host._session is not before
    assert protocol.decode_session(host.ctl_file.read_bytes()) == host._session
    host.stop()


def test_the_bridge_answers_at_most_once_in_thirty_seconds(tmp_path):
    host, clock = _running_host(tmp_path)
    _wanted(host.root).write_bytes(b"")
    assert host.pump_session_wanted() is True
    host.ctl_file.unlink()
    first = host._session
    clock["now"] += 10
    _wanted(host.root).write_bytes(b"")
    assert host.pump_session_wanted() is False and _wanted(host.root).exists() and host._session is first  # 留着下轮看
    clock["now"] += 25
    assert host.pump_session_wanted() is True and host._session is not first
    host.stop()


def test_an_untaken_session_file_is_kept_instead_of_rotating(tmp_path):
    host, clock = _running_host(tmp_path)
    _wanted(host.root).write_bytes(b"")
    host._rotate()   # 桥刚写了会话、云端还没取
    current = host._session
    assert host.pump_session_wanted() is False
    assert not _wanted(host.root).exists() and host._session is current
    host.stop()


def test_a_stopped_host_ignores_the_marker(tmp_path):
    host, clock = _running_host(tmp_path)
    host.stop()
    _wanted(host.root).parent.mkdir(parents=True, exist_ok=True)
    _wanted(host.root).write_bytes(b"")
    assert host.pump_session_wanted() is False


def test_a_new_session_forgets_the_old_cloud_status(tmp_path):
    # 旧状态可能属于已经不在的云端进程：换会话后要等云端用新会话重新报（「云端安装命令」兜底据此出现）
    host, clock = _running_host(tmp_path)
    host.cloud_state = {"version": "1.12.26"}
    _wanted(host.root).write_bytes(b"")
    assert host.pump_session_wanted() is True
    assert host.cloud_state is None
    host.stop()
