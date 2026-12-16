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
