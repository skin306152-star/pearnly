# -*- coding: utf-8 -*-
"""本机残留只减不增（12-24）：安装包只留待装的一份、旧的自动清；读账副本满一天才清；恢复要用的一样不碰；清完线程就结束。"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

import pytest

from src.companion import config, tidy, updater

BODY = b"MZ" + b"installer" * 1000
SHA = hashlib.sha256(BODY).hexdigest()
SITE = "https://pearnly.com"


class _Reply:
    def __init__(self, data=None, chunks=(), error=None):
        self._data, self._chunks, self._error = data, chunks, error

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def raise_for_status(self):
        return None

    def json(self):
        return self._data

    def iter_bytes(self, chunk_size=0):
        yield from self._chunks
        if self._error:
            raise self._error


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    """假的下载站：``latest`` 是发布清单，``body`` / ``error`` 是安装包怎么下来，``got`` 记下了几次。"""
    monkeypatch.setattr(config, "UPDATE_DIR", tmp_path / "updates")

    class Cloud:
        latest = {"version": "9.0.0", "url": "/x.exe", "sha256": SHA, "size": len(BODY)}
        body, error, got = BODY, None, 0

    site = Cloud()

    class Client:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def get(self, *_a, **_k):
            if site.latest is None:
                raise OSError("offline")
            return _Reply(data=site.latest)

        def stream(self, *_a, **_k):
            site.got += 1
            site.asked = _a[1]
            return _Reply(chunks=[site.body[:100], site.body[100:]], error=site.error)

    monkeypatch.setattr(updater.net.httpx, "Client", Client)
    return site


def _names(folder: Path):
    return sorted(path.name for path in folder.iterdir())


def test_only_the_waiting_installer_is_kept(cloud, tmp_path):
    first = updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert Path(first).read_bytes() == BODY and _names(tmp_path / "updates") == ["CC-Setup_9.0.0.exe"]
    cloud.latest = dict(cloud.latest, version="9.0.1")
    updater.download_installer(SITE, "/x.exe", "9.0.1")
    assert _names(tmp_path / "updates") == ["CC-Setup_9.0.1.exe"]


def test_a_downloaded_installer_is_used_again_only_when_it_matches_the_release(cloud, tmp_path):
    path = updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert updater.download_installer(SITE, "/x.exe", "9.0.0") == path and cloud.got == 1   # 重开 CC：不重下
    Path(path).write_bytes(BODY[:-1] + b"?")   # 坏了：大小一样、内容不对
    assert Path(updater.download_installer(SITE, "/x.exe", "9.0.0")).read_bytes() == BODY and cloud.got == 2
    cloud.latest = None   # 核不了：不拿来历不明的旧文件去装，重下
    updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert cloud.got == 3


def test_the_address_comes_with_the_checksum(cloud):
    """同一个版本号从另一个提交重发：按现在的清单取，不用先前记下的地址去配新的校验值。"""
    cloud.latest = dict(cloud.latest, url="/releases/9.0.0/b/CC-Setup.exe")
    updater.download_installer(SITE, "/releases/9.0.0/a/CC-Setup.exe", "9.0.0")
    assert cloud.asked == SITE + "/releases/9.0.0/b/CC-Setup.exe"
    cloud.latest = None
    updater.download_installer(SITE, "/releases/9.0.0/a/CC-Setup.exe", "9.0.0")
    assert cloud.asked == SITE + "/releases/9.0.0/a/CC-Setup.exe"


def test_a_broken_download_leaves_nothing_behind(cloud, tmp_path):
    cloud.error = OSError("network down")
    with pytest.raises(OSError):
        updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert _names(tmp_path / "updates") == []
    cloud.error, cloud.body = None, BODY + b"extra"
    with pytest.raises(ValueError):
        updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert _names(tmp_path / "updates") == []
    assert not updater._FILES.locked()


def test_a_scanner_holding_the_finished_file_does_not_cost_another_download(cloud, tmp_path, monkeypatch):
    real, held, slept = os.replace, [3], []

    def replace(source, target):
        if held[0]:
            held[0] -= 1
            raise PermissionError("in use")
        return real(source, target)

    monkeypatch.setattr(updater.os, "replace", replace)
    monkeypatch.setattr(updater.time, "sleep", slept.append)
    path = updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert Path(path).read_bytes() == BODY and len(slept) == 3 and cloud.got == 1
    Path(path).unlink()
    held[0] = updater.REPLACE_TRIES   # 一直占着：这次算没下成，下全的那份留着，下次只改名
    with pytest.raises(PermissionError):
        updater.download_installer(SITE, "/x.exe", "9.0.0")
    assert cloud.got == 2 and _names(tmp_path / "updates") == ["CC-Setup_9.0.0.exe.part"]
    assert updater.download_installer(SITE, "/x.exe", "9.0.0") == path
    assert cloud.got == 2 and _names(tmp_path / "updates") == ["CC-Setup_9.0.0.exe"]


def test_after_the_update_the_installer_goes_but_a_waiting_one_stays(cloud, tmp_path):
    folder = tmp_path / "updates"
    folder.mkdir()
    for name in ("CC-Setup_1.0.0.exe", "CC-Setup_1.0.1.exe", "CC-Setup_1.0.2.exe", "CC-Setup_1.0.2.exe.part", "notes.txt"):
        (folder / name).write_bytes(b"x")
    assert updater.clear_installed("1.0.1") == 0
    assert _names(folder) == ["CC-Setup_1.0.2.exe", "notes.txt"]   # 比本机新的还没装上：没装成要再试，留着
    assert updater.clear_installed("1.0.2") == 0
    assert _names(folder) == ["notes.txt"]
    with updater._FILES:
        assert updater.clear_installed("1.0.2") is None   # 正在下载：不动


@pytest.fixture
def temp(tmp_path, monkeypatch, cloud):
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tidy.tempfile, "gettempdir", lambda: str(folder))
    logs = tmp_path / "logs"
    logs.mkdir()
    monkeypatch.setattr(config, "LOG_DIR", logs)
    return folder


def _aged(path: Path, days: float):
    at = time.time() - days * 86400
    for each in [*path.rglob("*"), path]:
        os.utime(each, (at, at))


def test_startup_clears_what_piled_up_and_nothing_needed_for_recovery(temp, tmp_path):
    for name in ("CC-Setup_ab12_xyz.exe", "PearnlyCompanionSetup_ab12_xyz.exe"):
        (temp / name).write_bytes(b"x" * 10)
    kept = ["CC-Setup.exe", "CC-Setup_1.2.3.exe", "CC-Setup_ab12_xyz.exe.bak", "CC-Setup_ab12_xy9"]
    for name in kept[:3]:
        (temp / name).write_bytes(b"theirs")
    (temp / kept[3]).mkdir()
    old = ["pearnly-readback-ab12_xyz", "pearnly-posting-ab12_xyz", "pearnly-rows-ab12_xyz"]
    needed = ["pearnly-apply-ab12_xyz", "pearnly-readback-fresh_12", "pearnly-write-backups"]
    for name in old + needed:
        (temp / name).mkdir()
        (temp / name / "GLJNL.DBF").write_bytes(b"x")
        _aged(temp / name, 40)
    os.utime(temp / "pearnly-readback-fresh_12" / "GLJNL.DBF")   # 目录是旧的，里面的文件刚写过：还在抄
    (tmp_path / "logs" / "stock_diag.log").write_text("x")
    assert tidy.run() == 0
    assert _names(temp) == sorted(kept + needed)
    assert (temp / "pearnly-apply-ab12_xyz" / "GLJNL.DBF").exists()
    assert _names(tmp_path / "logs") == []


def test_settings_written_tasks_and_backups_stay(temp, tmp_path, monkeypatch):
    """更新退回后还要用的配置、已写入的任务记录、写账前备份：清理前后逐字节相同。"""
    home = tmp_path / "home"
    monkeypatch.setattr(config, "APPDATA_DIR", home)
    monkeypatch.setattr(config, "UPDATE_DIR", home / "updates")
    files = ["companion.json", "cloud_link.json", "written_tasks.json", "update_state.json", "express_repair_pending.json",
             "folder_intake/a.json", "operator/batches/b1.json", "operator/evidence/b1/_batch.json",
             "write-backups/NLT_1/GLJNL.DBF", "pack_backups/NLT_1/GLJNL.DBF", "updates/CC-Setup_99.0.0.exe"]
    for name in files:
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_bytes(name.encode())
    _aged(home, 900)
    monkeypatch.setattr(tidy, "_started", False)
    thread = tidy.start(wait=lambda _s: None)
    thread.join(10)
    assert sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file()) == sorted(files)
    assert all((home / name).read_bytes() == name.encode() for name in files)


@pytest.mark.parametrize("what", ["update", "operator"])
def test_nothing_is_cleared_while_an_update_downloads_or_the_operator_runs(temp, monkeypatch, what):
    from src.companion.express_operator import host

    old = temp / "CC-Setup_ab12_xyz.exe"
    old.write_bytes(b"x")
    monkeypatch.setattr(host, "_HOST", type("Host", (), {"runners": {"b1": object()} if what == "operator" else {}})())
    if what == "update":
        with updater._FILES:
            assert tidy.run() == 1 and old.exists()
    else:
        assert tidy.run() == 1 and old.exists()
        host._HOST.runners.clear()
    assert tidy.run() == 0 and not old.exists()   # 忙完了照清


def test_a_link_is_never_followed(temp, tmp_path):
    book = tmp_path / "book"
    book.mkdir()
    (book / "GLJNL.DBF").write_bytes(b"x")
    _aged(book, 40)
    try:
        (temp / "pearnly-readback-ab12_xyz").symlink_to(book, target_is_directory=True)
    except OSError:
        pytest.skip("no permission to make links")
    tidy.run()
    assert (book / "GLJNL.DBF").exists()


def test_a_file_in_use_is_tried_again_and_then_the_thread_ends(temp, monkeypatch):
    held = temp / "CC-Setup_ab12_xyz.exe"
    held.write_bytes(b"x")
    real, tries, waited = Path.unlink, [], []

    def unlink(self, *args, **kwargs):
        if self.name == held.name:
            tries.append(1)
            if len(tries) < 2:
                raise PermissionError("in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(tidy, "_started", False)
    thread = tidy.start(wait=waited.append)
    thread.join(10)
    assert not thread.is_alive() and not held.exists() and waited == list(tidy.WAITS[:2])
    assert tidy.start(wait=waited.append) is None   # 一个进程只起一次


def test_a_file_that_never_goes_does_not_keep_the_thread(temp, monkeypatch):
    (temp / "CC-Setup_ab12_xyz.exe").write_bytes(b"x")
    monkeypatch.setattr(tidy, "run", lambda: 1)
    monkeypatch.setattr(tidy, "_started", False)
    waited = []
    thread = tidy.start(wait=waited.append)
    thread.join(10)
    assert not thread.is_alive() and waited == list(tidy.WAITS)
    assert not [t for t in threading.enumerate() if t.name == "cc-tidy"]
