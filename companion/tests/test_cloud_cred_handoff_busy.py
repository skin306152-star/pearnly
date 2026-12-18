"""隧道交接文件在 Windows 上的共享冲突（11-30 GitHub Windows 跑测：配对测试偶发 PermissionError 退出码 7）：读时对面正在改名 /
删除 → 当作还没好；改名时对面正开着 → 稍等重试。"""
import builtins
import os

from companion.cloud_link import cred_handoff as handoff


def test_take_treats_a_busy_file_as_not_ready(tmp_path, monkeypatch):
    path = tmp_path / "pair-resp.json"
    path.write_bytes(b"{}")
    real_open = builtins.open

    def busy(file, *args, **kwargs):
        if str(file) == str(path):
            raise PermissionError(13, "sharing violation")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", busy)
    assert handoff.take(path) is None
    monkeypatch.setattr(builtins, "open", real_open)
    assert handoff.take(path) == b"{}" and not path.exists()


def test_write_atomic_retries_a_rename_refused_for_a_moment(tmp_path, monkeypatch):
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) < 3:
            raise PermissionError(13, "sharing violation")
        return real(src, dst)

    monkeypatch.setattr(handoff.os, "replace", flaky)
    monkeypatch.setattr(handoff, "REPLACE_WAIT", 0)
    handoff.write_atomic(tmp_path / "pair-ack.json", b"ok")
    assert len(calls) == 3 and (tmp_path / "pair-ack.json").read_bytes() == b"ok"
    assert not (tmp_path / "pair-ack.json.part").exists()


def test_write_atomic_gives_up_and_cleans_the_part_file(tmp_path, monkeypatch):
    def refused(src, dst):
        raise PermissionError(13, "sharing violation")

    monkeypatch.setattr(handoff.os, "replace", refused)
    monkeypatch.setattr(handoff, "REPLACE_WAIT", 0)
    try:
        handoff.write_atomic(tmp_path / "x.json", b"1")
    except PermissionError:
        pass
    else:
        raise AssertionError("should raise")
    assert not (tmp_path / "x.json.part").exists()


def test_a_file_that_stays_busy_is_logged_once_a_minute_and_still_read_every_time(tmp_path, monkeypatch):
    """隧道盘不通时（12-17 真机：云端 CC 留在别人登录的会话里）同一份文件每 0.5 秒读一次都读不到：一分钟只记一行，每次照样去读。"""
    path, other = tmp_path / "cred-forget.json", tmp_path / "session.json"
    real_open, opened, lines = builtins.open, [], []

    def busy(file, *args, **kwargs):
        if str(file) in (str(path), str(other)):
            opened.append(str(file))
            raise PermissionError(5, "access denied")
        return real_open(file, *args, **kwargs)

    clock = [1000.0]
    monkeypatch.setattr(builtins, "open", busy)
    monkeypatch.setattr(handoff.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(handoff, "_busy_logged", {})
    monkeypatch.setattr(handoff.log, "info", lambda msg, *args: lines.append(msg % args))
    for _ in range(120):                       # 一分钟内每 0.5 秒一次
        assert handoff.take(path) is None
        clock[0] += 0.5
    assert len(opened) == 120                  # 读照旧
    assert lines == ["云端凭据交接 · 事件=busy 原因=PermissionError 文件=cred-forget.json"]
    assert handoff.take(other) is None         # 别的文件各记各的
    assert len(lines) == 2 and lines[1].endswith("文件=session.json")
    clock[0] += 0.5                            # 满一分钟后再记一行
    assert handoff.take(path) is None and len(lines) == 3
