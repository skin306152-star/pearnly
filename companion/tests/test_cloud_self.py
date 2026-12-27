"""云端那份 CC 管自己的安装（段 ③ 不依赖 V1 的两件，``cloud_link/cloud_self.py``）：自升级、断开连带删。

只离线：Windows 上真起 PowerShell 小进程、改快捷方式、删目录要在云端真机验（夜间步骤单）。这里守：
- 「我们装的」判法：路径写死在 ``%LOCALAPPDATA%\\Pearnly\\CC-Cloud``、本进程在它下面一层的版本目录、标记文件内容对，缺一不删；
- 自升级：只在比自己新时备好新版本（拷包、核大小与 sha256、解压），失败的版本不反复试，备好了起小进程、请本进程退出；
- 断开连带删：桥经 ``ctl`` 加密请求 → 云端校验 → 回执同一编号 → 桥等回执（超时照常断开）；
- 小进程的命令只删那一个目录、只动指向它的快捷方式。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from companion import tomo_bridge
from companion.cloud_link import cloud_self, cloud_side, ctl_files
from companion.cloud_link import tunnel_protocol as protocol
from test_cloud_host import HOST, _FakeHost, _bridge, _host, _saved, _wait, vault  # noqa: F401 - vault 是夹具

RUNNING = "1.12.26"


def _layout(tmp_path, version=RUNNING, *, marker=True):
    """假的 %LOCALAPPDATA%：<local>\\Pearnly\\CC-Cloud\\<版本>\\companion.exe。"""
    local = tmp_path / "local"
    base = cloud_self.install_base({"LOCALAPPDATA": str(local)})
    exe = base / version / "companion.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"old")
    if marker:
        (base / cloud_self.MARKER).write_text(cloud_self.MARKER_TEXT, encoding="utf-8")
    return base, exe


def _package(root: Path, version: str, *, files=None, corrupt=False) -> dict:
    """隧道盘 cc\\ 里放一份云端包与 cloud.json（同 cloud_package.place 的样子）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in (files if files is not None else {"companion.exe": b"new", "_internal/x.pyd": b"x"}).items():
            archive.writestr(name, data)
    data = buffer.getvalue()
    cc = root / "cc"
    cc.mkdir(parents=True, exist_ok=True)
    (cc / "CC-Cloud.zip").write_bytes(data)
    sha = hashlib.sha256(b"other" if corrupt else data).hexdigest()
    manifest = {"version": version, "sha256": sha, "size": len(data), "host": HOST}
    (cc / "cloud.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def _link(tmp_path):
    root = tmp_path / "tunnel"
    for sub in ("in", "out", "ctl"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return cloud_side.CloudLink(root, protocol.new_session(), take=lambda r: None)


# ── 我们的目录 ────────────────────────────────────────────────────────────────

def test_the_install_folder_is_fixed_under_local_appdata():
    assert cloud_self.install_base({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"}) == Path(
        r"C:\Users\u\AppData\Local") / "Pearnly" / "CC-Cloud"
    assert cloud_self.install_base({}) is None
    assert cloud_self.install_base({"LOCALAPPDATA": "  "}) is None


def test_only_the_copy_installed_in_a_version_folder_counts_as_ours(tmp_path):
    base, exe = _layout(tmp_path)
    assert cloud_self.installed_dir(base, exe) == exe.parent
    assert cloud_self.ours(base, exe) is True
    # 开发机 / 别处手动跑的：不在 <base>\<版本> 下
    assert cloud_self.installed_dir(base, tmp_path / "elsewhere" / RUNNING / "companion.exe") is None
    assert cloud_self.installed_dir(base, base / "not-a-version" / "companion.exe") is None
    assert cloud_self.installed_dir(base, base / RUNNING / "python.exe") is None
    assert cloud_self.installed_dir(None, exe) is None
    assert cloud_self.ours(base, tmp_path / "elsewhere" / RUNNING / "companion.exe") is False


def test_without_our_marker_nothing_is_ours(tmp_path):
    base, exe = _layout(tmp_path, marker=False)
    assert cloud_self.ours(base, exe) is False
    (base / cloud_self.MARKER).write_text("someone else", encoding="utf-8")
    assert cloud_self.ours(base, exe) is False
    # PowerShell 写的带 BOM / 换行也认
    (base / cloud_self.MARKER).write_bytes(b"\xef\xbb\xbf" + cloud_self.MARKER_TEXT.strip().encode() + b"\r\n")
    assert cloud_self.ours(base, exe) is True


def test_the_installed_copy_adds_the_marker_on_start(tmp_path):
    base, exe = _layout(tmp_path, marker=False)
    assert cloud_self.ensure_marker(base, exe) is True
    assert (base / cloud_self.MARKER).read_text(encoding="utf-8") == cloud_self.MARKER_TEXT
    # 不是我们装的那份：不写
    other = tmp_path / "other"
    assert cloud_self.ensure_marker(other, tmp_path / "x" / RUNNING / "companion.exe") is False
    assert not other.exists()


def test_the_install_script_writes_the_same_marker():
    script = (Path(__file__).resolve().parents[1] / "packaging" / "cloud_install.ps1").read_text(encoding="utf-8-sig")
    assert "'" + cloud_self.MARKER + "'" in script
    assert '"' + cloud_self.MARKER_TEXT.strip() + "`n" + '"' in script


# ── 自升级 ────────────────────────────────────────────────────────────────────

def test_the_placed_manifest_must_be_well_formed(tmp_path):
    root = tmp_path / "t"
    assert cloud_self.placed_manifest(root) is None
    manifest = _package(root, "1.12.27")
    assert cloud_self.placed_manifest(root) == {k: manifest[k] for k in ("version", "sha256", "size")}
    for bad in ({"version": "x", "sha256": "a" * 64, "size": 1}, {"version": "1.2.3", "sha256": "z", "size": 1},
                {"version": "1.2.3", "sha256": "a" * 64, "size": 0}, {"version": "1.2.3", "sha256": "a" * 64, "size": True}, []):
        (root / "cc" / "cloud.json").write_text(json.dumps(bad), encoding="utf-8")
        assert cloud_self.placed_manifest(root) is None


def test_no_upgrade_when_not_installed_or_not_newer(tmp_path):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    spawned = []
    run = dict(running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=4321)
    assert cloud_self.upgrade(link, **run) == cloud_self.NONE                      # 没放包
    _package(link.root, RUNNING)
    assert cloud_self.upgrade(link, **run) == cloud_self.NONE                      # 同版本
    _package(link.root, "1.12.9")
    assert cloud_self.upgrade(link, **run) == cloud_self.NONE                      # 按数字比：1.12.9 < 1.12.26
    _package(link.root, "1.12.27")
    assert cloud_self.upgrade(link, **{**run, "exe": tmp_path / "dev" / RUNNING / "companion.exe"}) == \
        cloud_self.NOT_INSTALLED
    assert spawned == [] and not link.quit.is_set()


def test_a_helper_that_never_swaps_does_not_keep_the_old_version_from_working_for_good(tmp_path):
    """整批审查 C6（12-27）：换版本的小进程没做事时（11-28 真机出过），旧版每次起来都再「升级」再退出，云端一直不领单。
    同一个版本起过 2 次小进程、起来的还是旧版，就不再升、照常领单；发了更新的版本再试。"""
    base, exe = _layout(tmp_path)
    spawned = []

    def start(name, version="1.12.27"):                       # 每次都是一个新起来的旧版进程
        link = _link(tmp_path / name)
        _package(link.root, version)
        return cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=1), link

    assert start("a")[0] == cloud_self.STAGED and start("b")[0] == cloud_self.STAGED and len(spawned) == 2
    code, link = start("c")
    assert code == cloud_self.NONE and len(spawned) == 2 and not link.quit.is_set()
    assert cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=1) == cloud_self.NONE
    assert start("d", "1.12.28")[0] == cloud_self.STAGED and len(spawned) == 3          # 更新的版本：重新数
    assert json.loads((base / cloud_self.TRIED).read_text(encoding="utf-8")) == {"version": "1.12.28", "times": 1}
    (base / cloud_self.TRIED).write_text("not json", encoding="utf-8")                  # 记数读不了：当没试过
    assert start("e", "1.12.28")[0] == cloud_self.STAGED


def test_version_folders_older_than_the_one_before_the_running_one_are_cleared(tmp_path):
    """整批审查 C10（12-27）：每升一版多一个目录、从不删，服务商主机上会越堆越多。起来时只留在跑的、它前一版（回退用）和比它新的
    （刚解压、等着换的）；更旧的先改名再删——里面还有程序在跑的改不动，就留着下次再看。别的东西不碰。"""
    base, exe = _layout(tmp_path)
    for name in ("1.12.9", "1.12.24", "1.12.25", "1.12.27", "not-a-version"):
        (base / name / "_internal").mkdir(parents=True)
        (base / name / "companion.exe").write_bytes(b"x")
    (base / "1.12.20.old-abc").mkdir()                                                  # 上次改了名没删完的
    (base / "notes.txt").write_text("keep")
    left = lambda: sorted(p.name for p in base.iterdir())  # noqa: E731
    assert cloud_self.prune(base, tmp_path / "dev" / RUNNING / "companion.exe") == 0   # 不是装的那份：不动
    assert "1.12.9" in left()
    assert cloud_self.prune(base, exe) == 3
    assert left() == [cloud_self.MARKER, "1.12.25", "1.12.26", "1.12.27", "not-a-version", "notes.txt"]

    def held(source, target):                                                           # 另一个会话里那份还在这个目录里跑
        raise PermissionError(13, "in use")

    (base / "1.12.3").mkdir()
    assert cloud_self.prune(base, exe, rename=held) == 0 and "1.12.3" in left()
    (base / cloud_self.MARKER).write_text("someone else")
    assert cloud_self.prune(base, exe) == 0 and "1.12.3" in left()                     # 标记不对：不是我们的目录，不删


def test_a_newer_package_is_staged_then_the_helper_swaps_and_we_quit(tmp_path):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")
    spawned = []
    generation = link.generation
    code = cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=4321)
    assert code == cloud_self.STAGED
    new_exe = base / "1.12.27" / "companion.exe"
    assert new_exe.read_bytes() == b"new" and (base / "1.12.27" / "_internal" / "x.pyd").exists()
    assert exe.read_bytes() == b"old"                                   # 旧版本目录留着
    assert sorted(p.name for p in base.iterdir()) == [cloud_self.MARKER, cloud_self.TRIED, "1.12.26", "1.12.27"]   # 临时文件收干净
    assert link.quit.is_set() and link.generation == generation + 1
    [command] = spawned
    assert command[:7] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                           command[6]] and "-WindowStyle" not in command
    script = command[6]
    trace = str(base.parent / cloud_self.UPGRADE_TRACE)
    assert script.startswith(f"Add-Content -LiteralPath '{trace}' ") and "upgrade helper started pid=4321" in script
    assert "Wait-Process -Id 4321 -ErrorAction SilentlyContinue; " in script and "-Timeout" not in script
    assert f"$l.TargetPath = '{new_exe}'" in script
    assert f".StartsWith('{base}\\'" in script                                # 只改指向我们目录的快捷方式
    assert (f"Start-Process -FilePath '{new_exe}' -ArgumentList '--cloud' -WorkingDirectory '{new_exe.parent}'; "
            f"Add-Content -LiteralPath '{trace}'") in script


def test_the_upgrade_waits_while_a_document_or_a_request_is_in_progress(tmp_path, caplog):
    # 11-30：升级时进程在两张单之间退出；正在录单或交请求时推迟到下一次看 ctl，不算失败、只记一次
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")
    busy = {"now": True}
    link.busy = lambda: busy["now"]
    spawned = []
    run = dict(running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=4321)
    with caplog.at_level("INFO"):
        assert cloud_self.upgrade(link, **run) == cloud_self.DEFERRED
        assert cloud_self.upgrade(link, **run) == cloud_self.DEFERRED
    assert len([r for r in caplog.records if cloud_self.DEFERRED in r.getMessage()]) == 1
    assert spawned == [] and not link.quit.is_set() and "1.12.27" not in link.upgrade_failed
    assert not (base / "1.12.27").exists()                               # 忙时不拷不解压
    busy["now"] = False
    assert cloud_self.upgrade(link, **run) == cloud_self.STAGED and link.quit.is_set()


def test_work_that_starts_while_staging_still_defers_the_swap(tmp_path):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")
    answers = iter([False, True])          # 开始时不忙，拷包解压期间领了一张
    link.busy = lambda: next(answers, False)
    spawned = []
    run = dict(running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=4321)
    assert cloud_self.upgrade(link, **run) == cloud_self.DEFERRED
    assert spawned == [] and not link.quit.is_set() and (base / "1.12.27" / "companion.exe").exists()
    assert cloud_self.upgrade(link, **run) == cloud_self.STAGED and len(spawned) == 1   # 忙完：不重解压，直接换


def test_a_busy_check_that_fails_counts_as_idle(tmp_path):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")

    def boom():
        raise RuntimeError("x")

    link.busy = boom
    assert cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=lambda c: None, pid=1) == \
        cloud_self.STAGED


@pytest.mark.parametrize("kind", ["checksum", "size", "no_exe", "bad_zip"])
def test_a_bad_package_is_not_installed_and_not_retried(tmp_path, kind):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    manifest = _package(link.root, "1.12.27", corrupt=kind == "checksum",
                        files={"readme.txt": b"x"} if kind == "no_exe" else None)
    if kind == "size":
        manifest["size"] += 1
        (link.root / "cc" / "cloud.json").write_text(json.dumps(manifest), encoding="utf-8")
    if kind == "bad_zip":
        data = b"not a zip"
        (link.root / "cc" / "CC-Cloud.zip").write_bytes(data)
        manifest.update(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
        (link.root / "cc" / "cloud.json").write_text(json.dumps(manifest), encoding="utf-8")
    spawned = []
    run = dict(running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=1)
    expected = cloud_self.CHECKSUM if kind in ("checksum", "size") else cloud_self.BAD_PACKAGE
    assert cloud_self.upgrade(link, **run) == expected
    assert cloud_self.upgrade(link, **run) == cloud_self.NONE        # 同一版本不反复试
    assert spawned == [] and not link.quit.is_set()
    assert sorted(p.name for p in base.iterdir()) == [cloud_self.MARKER, "1.12.26"]


def test_a_copy_already_running_from_the_placed_version_does_not_restart_itself(tmp_path):
    # 包里程序自报 1.12.26、清单写 1.12.27：从 1.12.27 目录起来的那份不再对着同一份包「升级」
    base, exe = _layout(tmp_path, "1.12.27")
    link = _link(tmp_path)
    _package(link.root, "1.12.27")
    spawned = []
    assert cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=1) == cloud_self.NONE
    assert spawned == [] and not link.quit.is_set()


def test_any_unpacking_error_is_recorded_once(tmp_path, monkeypatch):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")

    def unsupported(*_a, **_k):
        raise NotImplementedError("compression type 99")

    monkeypatch.setattr(cloud_self.zipfile.ZipFile, "extractall", unsupported)
    run = dict(running=RUNNING, base=base, exe=exe, spawn=lambda c: pytest.fail("spawned"), pid=1)
    assert cloud_self.upgrade(link, **run) == cloud_self.FAILED
    assert cloud_self.upgrade(link, **run) == cloud_self.NONE
    assert sorted(p.name for p in base.iterdir()) == [cloud_self.MARKER, "1.12.26"]


def test_the_helper_breaks_away_from_a_job_with_a_hidden_console_and_falls_back(monkeypatch):
    # 11-28 真机：DETACHED_PROCESS（无控制台）起的 PowerShell 小进程在本进程退出后什么都没做
    monkeypatch.setattr(cloud_self.os, "name", "nt")
    calls = []

    def popen(command, **kw):
        calls.append(kw["creationflags"])
        if len(calls) == 1:
            raise PermissionError(5, "access denied")   # 作业不许脱出
    cloud_self.spawn_detached(["powershell.exe"], popen=popen)
    assert calls == [0x08000000 | 0x00000200 | 0x01000000, 0x08000000 | 0x00000200]
    assert not any(flags & 0x00000008 for flags in calls)   # 不再用 DETACHED_PROCESS


def test_the_helper_runs_outside_the_install_folder(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cloud_self.subprocess, "Popen", lambda command, **kw: seen.update(kw, command=command))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    cloud_self.spawn_detached(["powershell.exe"])
    assert seen["cwd"] == str(tmp_path / "local" / "Pearnly")
    cloud_self.spawn_detached(["powershell.exe"], cwd=tmp_path)
    assert seen["cwd"] == str(tmp_path)


def test_an_already_unpacked_version_is_reused(tmp_path):
    base, exe = _layout(tmp_path)
    link = _link(tmp_path)
    _package(link.root, "1.12.27")
    (base / "1.12.27").mkdir()
    (base / "1.12.27" / "companion.exe").write_bytes(b"kept")
    spawned = []
    assert cloud_self.upgrade(link, running=RUNNING, base=base, exe=exe, spawn=spawned.append, pid=1) == cloud_self.STAGED
    assert (base / "1.12.27" / "companion.exe").read_bytes() == b"kept" and len(spawned) == 1


# ── 断开连带删：云端 ──────────────────────────────────────────────────────────

def test_uninstall_refuses_anything_that_is_not_ours(tmp_path):
    base, exe = _layout(tmp_path, marker=False)
    spawned = []
    got = cloud_self.uninstall(base=base, exe=exe, spawn=spawned.append, pid=7)
    assert got == {"code": cloud_self.NOT_OURS, "dir": True, "link": None} and spawned == []
    (base / cloud_self.MARKER).write_text(cloud_self.MARKER_TEXT, encoding="utf-8")
    got = cloud_self.uninstall(base=base, exe=tmp_path / "dev" / RUNNING / "companion.exe", spawn=spawned.append, pid=7)
    assert got["code"] == cloud_self.NOT_OURS and spawned == []
    assert cloud_self.uninstall(base=None, exe=exe, spawn=spawned.append)["code"] == cloud_self.NOT_OURS


def test_uninstall_schedules_a_helper_that_only_removes_our_folder(tmp_path):
    base, exe = _layout(tmp_path)
    spawned = []
    got = cloud_self.uninstall(base=base, exe=exe, spawn=spawned.append, pid=7,
                               read_link_target=lambda: str(base / RUNNING / "companion.exe"))
    assert got == {"code": cloud_self.SCHEDULED, "dir": True, "link": True}
    assert base.exists()                                                # 删要等本进程退出后由小进程做
    script = spawned[0][6]
    # 小进程先离开要删的目录，再一直等本进程退出（不设超时：没退出就删会留下半个安装）
    trace = base.parent / cloud_self.TRACE
    assert script.startswith(f"Set-Location -LiteralPath '{base.parent}'; Add-Content -LiteralPath '{trace}' ")
    assert "uninstall helper started pid=7'); Wait-Process -Id 7 -ErrorAction SilentlyContinue; " in script
    assert "-Timeout" not in script
    removes = [part for part in script.split("; ") if "Remove-Item" in part]
    assert removes == [
        f"  if ([string]$l.TargetPath -and ([string]$l.TargetPath).StartsWith('{base}\\', "
        "[System.StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $p -Force }",
        f"if ($ok) {{ Remove-Item -LiteralPath '{base}' -Recurse -Force -ErrorAction SilentlyContinue }}",
    ]
    assert f"$m = Join-Path '{base}' '{cloud_self.MARKER}'" in script
    assert f"-eq '{cloud_self.MARKER_TEXT.strip()}'" in script          # 删前小进程再核一次标记
    assert f"Add-Content -LiteralPath '{base.parent / cloud_self.TRACE}'" in script   # 删后回读写在被删目录外
    assert "$before = Test-Path" in script and "$after = Test-Path" in script


def test_after_removing_the_helper_signs_out_only_an_empty_session(tmp_path):
    # 12-22 云端残留会话：移除后没有 CC 再接回这个会话，留着会挡下一次首装；开着任何程序（Express / Office 不看窗口）就不注销
    script = cloud_self.uninstall_script(7, tmp_path / "CC-Cloud")
    parts = script.split("; ")
    # 12-23 真机：移除时桥先断开，断开状态的会话里不带会话号的 logoff.exe 返回 0 却不生效，要写明会话号
    assert parts[-2] == "if ($leave) { & (Join-Path $env:SystemRoot 'System32\\logoff.exe') $me }"
    assert "$me = (Get-Process -Id $PID).SessionId" in parts
    assert parts[-1].startswith("if ($leave) { Add-Content ") and "' logoff exit=' + $LASTEXITCODE" in parts[-1]
    assert script.count("logoff.exe") == 1
    leave = next(part for part in parts if part.startswith("$leave = "))
    assert leave == "$leave = $ok -and (-not $after) -and ($me -gt 0) -and ($all.Count -gt 0) -and ($open.Count -eq 0)"
    opened = next(part for part in parts if part.startswith("$open = "))
    assert "$work = @('excel','express','winword')" in parts            # PowerShell 的 -contains 不分大小写
    assert "($work -contains $_.ProcessName) -or ($_.ProcessName -like 'ExpressI*')" in opened
    assert "($_.MainWindowHandle -ne 0)" in opened and "$_.SessionId -eq $me" in script
    # 删目录的回读在前、注销在最后：没删干净（$after）不注销
    assert script.index("$after = Test-Path") < script.index("$leave = ") < script.index("logoff.exe")


def test_every_logoff_names_its_session():
    # 12-23 真机：同一写法在移除和安装两处；以后新加的注销也要带会话号（断开状态下不带会话号不生效）
    root = Path(cloud_self.__file__).resolve().parents[3]
    calls = [line for path in [*(root / "src").rglob("*.py"), *(root / "packaging").rglob("*.ps1")]
             for line in path.read_text(encoding="utf-8-sig").splitlines()
             if "logoff.exe')" in line]
    assert len(calls) == 2
    assert all(re.search(r"logoff\.exe'\) (\$me\b|\(Get-Process -Id \$PID\)\.SessionId)", line) for line in calls), calls


@pytest.mark.skipif(sys.platform != "win32", reason="runs the real PowerShell")
def test_the_empty_session_check_runs_on_windows_and_sees_an_open_window():
    # 只跑判断那几句，不注销：脚本写错（语法、过滤条件恒真 / 恒假）在 Windows 检查里就露出来
    def leave(extra="", idle=()):
        script = "; ".join(["$ok = $true", "$after = $false", *cloud_self._session_script(idle)[:2], *([extra] if extra else []),
                            *cloud_self._session_script(idle)[2:], "'leave=' + $leave + ' open=' + $open.Count"])
        done = subprocess.run(cloud_self.helper_command(script), capture_output=True, text=True, timeout=120)
        assert done.returncode == 0 and not done.stderr.strip(), done.stderr
        return done.stdout.strip()

    fake = "([pscustomobject]@{{Id=70;ProcessName='{0}';MainWindowHandle={1};MainWindowTitle='{2}'}})"
    shell = [fake.format("explorer", 5, ""), fake.format("TextInputHost", 6, "x"), fake.format("rdpclip", 0, "")]
    only = "$me = 2; $all = @(" + ",".join(shell)
    assert leave(only + ")") == "leave=True open=0"
    for busy in (("ExpressI-Cloud", 0, ""), ("EXCEL", 0, ""), ("notepad", 9, "a"), ("explorer", 5, "Documents")):
        assert leave(only + "," + fake.format(*busy) + ")") == "leave=False open=1", busy
    # D-162：系统外壳 rdpinit 有窗口也不算；桥前面认出来的自动开的那个 Express（按进程号）不算，别的号照算
    assert leave(only + "," + fake.format("rdpinit", 9, "x") + ")") == "leave=True open=0"
    auto = only + "," + fake.format("ExpressI-Cloud", 9, "BIT9") + ")"
    assert leave(auto, idle=(70,)) == "leave=True open=0" and leave(auto, idle=(71,)) == "leave=False open=1"


def test_removal_and_the_old_session_use_one_list_of_what_does_not_count(tmp_path):
    """两处注销前的判据是一份（D-162：原来各写一份名单，移除那边漏了 rdpinit）。"""
    from companion.cloud_link import own_session

    script = "; ".join(cloud_self._session_script())
    shell = re.search(r"\$shell = @\(([^)]*)\)", script).group(1)
    assert sorted(shell.replace("'", "").split(",")) == sorted(own_session._SHELL)
    work = re.search(r"\$work = @\(([^)]*)\)", script).group(1)
    assert sorted(work.replace("'", "").split(",")) == sorted(own_session._WORK) and "-like 'ExpressI*'" in script


def test_the_bridge_waits_longer_than_the_cloud_can_take_to_answer():
    """云端最多用 IDLE_WAIT 秒才回执，看到请求本身还要几秒：桥要多等 10 秒以上，不然云端删成了这边却写没移除。"""
    from companion.cloud_link import host

    assert cloud_self.WRITING_WAIT < cloud_self.IDLE_WAIT and host.UNINSTALL_SECONDS - cloud_self.IDLE_WAIT >= 10


def test_removal_tells_its_helper_which_express_nobody_uses(tmp_path):
    base, exe = _layout(tmp_path)
    spawned = []
    run = dict(base=base, exe=exe, spawn=spawned.append, pid=7)
    assert cloud_self.uninstall(**run, idle=lambda: {4321})["code"] == cloud_self.SCHEDULED
    assert "$idle = @(4321)" in spawned[0][6]
    assert cloud_self.uninstall(**run, idle=lambda: (_ for _ in ()).throw(OSError("x")))["code"] == cloud_self.SCHEDULED
    assert "$idle = @()" in spawned[1][6]                                  # 认不出来不挡移除，只是不注销会话

    import threading
    stuck = threading.Event()
    now = [0.0]
    assert cloud_self.uninstall(**run, idle=lambda: stuck.wait(30) or set(), idle_wait=0.05, clock=lambda: now[0])["code"] == cloud_self.SCHEDULED
    assert "$idle = @()" in spawned[2][6]                                  # 查得太慢也不等：回执不能超过桥的 20 秒
    stuck.set()


def test_quotes_in_paths_are_escaped_for_powershell(tmp_path):
    base = tmp_path / "O'Brien" / "Pearnly" / "CC-Cloud"
    script = cloud_self.uninstall_script(1, base)
    assert "O''Brien" in script and "O'Brien" not in script.replace("O''Brien", "")


def test_the_cloud_handles_the_sealed_request_and_answers_with_the_same_id(tmp_path):
    link = _link(tmp_path)
    item_id = ctl_files.new_id()
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(link.session, "uninstall", {}, item_id=item_id))
    ran = []

    def run():
        ran.append(1)
        return {"code": cloud_self.SCHEDULED, "dir": True, "link": True}

    assert cloud_self.handle_uninstall(link, run=run) == cloud_self.SCHEDULED
    assert not (link.ctl_dir / ctl_files.UNINSTALL_FILE).exists() and link.quit.is_set() and link.removed
    got = ctl_files.open_((link.ctl_dir / ctl_files.UNINSTALLED_FILE).read_bytes(), link.session, "uninstalled")
    assert got == (item_id, {"code": "scheduled", "dir": True, "link": True})
    # 同一编号再来（重放）：不再做
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(link.session, "uninstall", {}, item_id=item_id))
    assert cloud_self.handle_uninstall(link, run=run) is None and ran == [1]
    assert cloud_self.handle_uninstall(link, run=run) is None            # 没有文件


def test_a_request_from_another_session_or_one_that_failed_does_not_quit(tmp_path):
    link = _link(tmp_path)
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(protocol.new_session(), "uninstall", {}))
    assert cloud_self.handle_uninstall(link, run=lambda: pytest.fail("ran")) == ctl_files.WRONG_EPOCH
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(link.session, "uninstall", {}))
    assert cloud_self.handle_uninstall(link, run=lambda: {"code": cloud_self.FAILED, "dir": True, "link": None}) == cloud_self.FAILED
    assert not link.quit.is_set() and not link.removed


def test_a_copy_that_is_not_the_installed_one_still_drops_the_credentials_when_removed(tmp_path):
    """整批审查 C3（12-27）：不是装在我们目录里的那份（手动跑的）收到「移除」，目录不是它的不删，但它存的 Express 登录与设备密钥
    照样删、照样退出——连接要没了，凭据不能留在服务商主机上。"""
    link = _link(tmp_path)
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(link.session, "uninstall", {}))
    assert cloud_self.handle_uninstall(link, run=lambda: {"code": cloud_self.NOT_OURS, "dir": True, "link": None}) == \
        cloud_self.NOT_OURS
    assert link.quit.is_set() and link.removed


def test_removing_forgets_the_express_login_and_the_device_key_only():
    kept = ["Pearnly CC/MR.ERP/erp.example.com/c-1", "Someone Else"]
    vault = ["Pearnly CC/Express/default", "Pearnly CC/cloud-device/cloud.example.com", *kept]

    def listing(prefix):
        return [(name, "") for name in vault if name.startswith(prefix)]

    assert cloud_self.forget_credentials(listing=listing, remove=vault.remove) == 0 and vault == kept
    assert cloud_self.forget_credentials(listing=listing, remove=vault.remove) == 0 and vault == kept   # 没存过也照常
    vault.append("Pearnly CC/Express/default")
    assert cloud_self.forget_credentials(listing=listing, remove=lambda name: False) == 1               # 删不掉如实回剩几条

    def broken(prefix):
        raise OSError("x")

    assert cloud_self.forget_credentials(listing=broken) == -1                                          # 不挡退出


def test_check_ctl_runs_uninstall_and_upgrade_and_stops_after_quit(tmp_path):
    link = _link(tmp_path)
    calls = []
    common = dict(members=lambda l: None, commands=lambda l: [], status=lambda l, force=False: False)

    def uninstall(l):
        calls.append("uninstall")
        return None

    def upgrade(l):
        calls.append("upgrade")
        l.quit.set()
        return cloud_self.STAGED

    cloud_side.check_ctl(link, uninstall=uninstall, upgrade=upgrade, **common)
    assert calls == ["uninstall", "upgrade"]
    cloud_side.check_ctl(link, uninstall=uninstall, upgrade=upgrade, **common)
    assert calls == ["uninstall", "upgrade"]                            # 要退出了：不再处理别的

    link2 = _link(tmp_path / "2")

    def removed(l):
        l.quit.set()
        return cloud_self.SCHEDULED

    cloud_side.check_ctl(link2, uninstall=removed, upgrade=lambda l: pytest.fail("upgrade after uninstall"), **common)


# ── 断开连带删：桥 ────────────────────────────────────────────────────────────

def test_the_bridge_waits_for_the_receipt_of_its_own_request(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    assert host.uninstall_cloud() == "not_running"
    host.start()
    session = host._session

    def cloud_answers(_seconds):
        data = (host.ctl_dir / ctl_files.UNINSTALL_FILE).read_bytes()
        item_id, _payload = ctl_files.open_(data, session, "uninstall")
        (host.ctl_dir / ctl_files.UNINSTALLED_FILE).write_bytes(
            ctl_files.seal(session, "uninstalled", {"code": "not_ours", "dir": True, "link": None}, item_id="f" * 32))
        (host.ctl_dir / ctl_files.UNINSTALLED_FILE).write_bytes(   # 后写的是同一编号的（前一份别的编号不认）
            ctl_files.seal(session, "uninstalled", {"code": "scheduled", "dir": True, "link": True}, item_id=item_id))

    assert host.uninstall_cloud(sleep=cloud_answers) == "scheduled"
    assert not (host.ctl_dir / ctl_files.UNINSTALLED_FILE).exists()
    host.stop()
    assert not (host.ctl_dir / ctl_files.UNINSTALL_FILE).exists()


def test_the_bridge_gives_up_after_the_timeout_and_clears_its_request(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    host.start()
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    assert host.uninstall_cloud(timeout=3, poll=1, sleep=sleep, clock=lambda: now[0]) == "timeout"
    assert now[0] == 3 and not (host.ctl_dir / ctl_files.UNINSTALL_FILE).exists()
    host.stop()


def test_remove_asks_the_cloud_to_uninstall_before_stopping_and_disconnect_does_not(tmp_path, vault, monkeypatch):
    """「移除」才请云端删安装；「断开」只断开，云端的安装留着（11-30 主会话：以 11-28「断开只断开」为准）。"""
    log, holder = [], {}
    monkeypatch.setattr(_FakeHost, "running", True, raising=False)
    monkeypatch.setattr(_FakeHost, "uninstall_cloud", lambda self: log.append(("uninstall", self.host)) or "scheduled",
                        raising=False)
    bridge = _bridge(tmp_path, holder, log)
    args = json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01"})
    _wait(bridge, bridge.call("cloud_connect", args))
    assert _wait(bridge, bridge.call("cloud_disconnect", "{}")) == {"ok": True}
    assert ("uninstall", HOST) not in log and log[-1] == ("stop", HOST)
    _wait(bridge, bridge.call("cloud_connect", args))
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True}
    assert log[-2:] == [("uninstall", HOST), ("stop", HOST)]
    bridge.shutdown()


def _removal(tmp_path, monkeypatch, answers):
    log, holder = [], {}
    monkeypatch.setattr(_FakeHost, "running", True, raising=False)
    monkeypatch.setattr(_FakeHost, "uninstall_cloud", lambda self: log.append(("uninstall", self.host)) or answers.pop(0), raising=False)
    bridge = _bridge(tmp_path, holder, log)
    _wait(bridge, bridge.call("cloud_connect", json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01"})))
    return bridge, holder, log


def test_a_removal_the_cloud_did_not_carry_out_is_said_so_and_keeps_the_connection_for_another_try(tmp_path, vault, monkeypatch):
    """整批审查 C3 / O1（12-27）：云端没回执、回了没删成，不能照样删本机连接再报成功——那之后没有通道再请云端删，装的东西与凭据
    就留在服务商主机上。照实说没移除，连接留着、不断开，再点一次还能请云端删。"""
    for answer in ("timeout", "failed", "not_running", "", None):
        bridge, holder, log = _removal(tmp_path / str(answer), monkeypatch, [answer, "scheduled"])
        assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}, answer
        assert ("stop", HOST) not in log and [link.host for link in holder["store"].links] == [HOST]
        status = json.loads(bridge.call("cloud_status", "{}"))
        assert status["remove_failed"] is True and status["link"]["host"] == HOST
        assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True}          # 再点：这次云端删了
        assert log.count(("uninstall", HOST)) == 2 and log[-1] == ("stop", HOST) and not holder["store"].links
        assert "remove_failed" not in json.loads(bridge.call("cloud_status", "{}"))
        bridge.shutdown()


def test_a_link_cc_brought_back_by_itself_starts_the_count_again(tmp_path, vault, monkeypatch):
    """说过「没移除」之后 CC 自己重连上了：又有通道，那行收掉；之后再点「移除」没成，仍是头一次——不直接只删本机。"""
    from companion.cloud_link import settings_link

    bridge, holder, log = _removal(tmp_path, monkeypatch, ["timeout", "timeout"])
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    bridge._after_cloud_connect(settings_link, {"ok": True, "host": HOST})
    assert "remove_failed" not in json.loads(bridge.call("cloud_status", "{}"))
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    assert [link.host for link in holder["store"].links] == [HOST]
    bridge.shutdown()


def test_a_removal_that_throws_counts_as_not_carried_out(tmp_path, vault, monkeypatch):
    bridge, holder, log = _removal(tmp_path, monkeypatch, [])                               # answers.pop(0) 抛 IndexError
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    assert [link.host for link in holder["store"].links] == [HOST] and ("stop", HOST) not in log
    bridge.shutdown()


def test_a_cloud_that_holds_nothing_of_ours_counts_as_removed(tmp_path, vault, monkeypatch):
    bridge, holder, log = _removal(tmp_path, monkeypatch, ["not_ours"])
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True}
    assert not holder["store"].links and log[-1] == ("stop", HOST)
    bridge.shutdown()


def test_a_host_that_never_answers_again_can_still_be_taken_off_this_computer(tmp_path, vault, monkeypatch):
    """云端主机再也连不上时连接不能永远删不掉：说过一次「没移除」之后再点，云端还是没删成，就只删本机这边。"""
    bridge, holder, log = _removal(tmp_path, monkeypatch, ["timeout", "timeout"])
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True}
    assert log.count(("uninstall", HOST)) == 2 and not holder["store"].links
    bridge.shutdown()


def test_a_cloud_that_is_busy_writing_never_counts_as_the_one_warning(tmp_path, vault, monkeypatch):
    """云端回「另一份正在写单」（busy）是明确在线、只是这会儿不能删：连接留着、照实写未移除，但不算「说过一次」——人照提示再点，
    它还在写，不能就此只删本机这边把云端那份留成没人管的（12-28 独立审查）。它写完了再点就删成。"""
    bridge, holder, log = _removal(tmp_path / "busy", monkeypatch, ["busy", "busy", "busy", "scheduled"])
    for _ in range(3):
        assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
        assert [link.host for link in holder["store"].links] == [HOST] and ("stop", HOST) not in log
        assert json.loads(bridge.call("cloud_status", "{}"))["remove_failed"] is True
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True} and not holder["store"].links
    bridge.shutdown()
    # busy 之后才第一次没回音：这一次才是「说过一次」，再没回音才只删本机
    bridge, holder, log = _removal(tmp_path / "then", monkeypatch, ["busy", "timeout", "timeout"])
    for _ in range(2):
        assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
        assert [link.host for link in holder["store"].links] == [HOST]
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True} and not holder["store"].links
    bridge.shutdown()


def test_removing_a_link_an_older_version_wrote_while_not_connected_does_not_pass_for_removed(tmp_path, vault, monkeypatch):
    """1.12.49 及以前写的连接没有「云端报到过没有」这一项（读成 None）：说不清云端装没装过，升级后 CC 又不自动连它，人直接点
    「移除」正是没连着。认不清不能当没装过直接删（云端装的东西与凭据就留下了）：照实说没移除，重新连接后再移除（12-28 审查）。"""
    from dataclasses import replace

    bridge, holder, log = _removal(tmp_path, monkeypatch, ["scheduled"])
    assert _wait(bridge, bridge.call("cloud_disconnect", "{}")) == {"ok": True}
    store = holder["store"]
    with store._lock:
        store._put(replace(store.get(HOST), cloud_seen=None))
    assert store.get(HOST).cloud_seen is None
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    assert [link.host for link in holder["store"].links] == [HOST] and ("uninstall", HOST) not in log
    assert json.loads(bridge.call("cloud_status", "{}"))["remove_failed"] is True
    bridge.shutdown()


def test_removing_while_not_connected_does_not_pass_for_removed_when_the_cloud_was_installed(tmp_path, vault, monkeypatch):
    """没连着时没有通道请云端删：云端装过（报到过）就照实说没移除、连接留着，让人先重新连接；重新连接以后那行提示收掉。
    云端从没装上过的连接照旧直接删。"""
    bridge, holder, log = _removal(tmp_path, monkeypatch, ["scheduled"])
    args = json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01"})
    assert _wait(bridge, bridge.call("cloud_disconnect", "{}")) == {"ok": True}
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True} and not holder["store"].links   # 没装过：直接删
    _wait(bridge, bridge.call("cloud_connect", args))
    holder["store"].set_cloud_seen(HOST)
    assert _wait(bridge, bridge.call("cloud_disconnect", "{}")) == {"ok": True}
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": False, "code": "cloud_not_removed"}
    assert [link.host for link in holder["store"].links] == [HOST] and ("uninstall", HOST) not in log
    assert json.loads(bridge.call("cloud_status", "{}"))["remove_failed"] is True
    _wait(bridge, bridge.call("cloud_connect", args))
    assert "remove_failed" not in json.loads(bridge.call("cloud_status", "{}"))
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True} and not holder["store"].links
    assert log.count(("uninstall", HOST)) == 1
    bridge.shutdown()


def test_a_connect_made_while_waiting_for_the_receipt_is_kept(tmp_path, vault, monkeypatch):
    log, holder = [], {}
    args = json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01"})
    bridge = _bridge(tmp_path, holder, log)

    def reconnect_meanwhile(self):
        log.append(("uninstall", self.host))
        bridge._cloud_host = _FakeHost(HOST, None, log)   # 等回执时人又点了「连接」（换了一个宿主）
        return "timeout"

    monkeypatch.setattr(_FakeHost, "running", True, raising=False)
    monkeypatch.setattr(_FakeHost, "uninstall_cloud", reconnect_meanwhile, raising=False)
    _wait(bridge, bridge.call("cloud_connect", args))
    first = bridge._cloud_host
    assert _wait(bridge, bridge.call("cloud_forget", "{}")) == {"ok": True}
    assert bridge._cloud_host is not first and log.count(("stop", HOST)) == 0   # 新起的没被停
    assert [link.host for link in holder["store"].links] == [HOST]              # 连接没被删
    bridge.shutdown()


def test_the_new_ctl_kinds_are_swept_with_the_other_state_files():
    assert ctl_files.UNINSTALL_FILE in ctl_files.FILES and ctl_files.UNINSTALLED_FILE in ctl_files.FILES


def test_removal_ends_the_copy_in_the_other_session_before_deleting_the_folder(tmp_path):
    """会计会话里那份云端 CC 从同一个目录起（12-26）：占着文件目录就删不掉，再绑定时安装脚本又当成已在跑。只结束从我们目录起的。"""
    script = cloud_self.uninstall_script(7, tmp_path / "CC-Cloud")
    ends = script.index("Stop-Process -Force")
    assert script.index("Wait-Process -Id 7") < ends < script.index("-Recurse -Force -ErrorAction SilentlyContinue }")
    assert "Get-Process -Name companion" in script and "$_.Path).StartsWith('" + str(tmp_path / "CC-Cloud") + "\\', " in script


def test_removal_waits_for_a_copy_that_is_writing_and_says_so_when_it_does_not_finish(tmp_path):
    """刚换下来的旧会话里那份还在写最后一张：回执之前先等它写完；等不到什么都不删、也不说删了（12-27 整批审查 C9）。"""
    base, exe = _layout(tmp_path)
    now, spawned = [0.0], []
    mark = base / (cloud_self.WRITING + "999999-ab")
    run = dict(base=base, exe=exe, spawn=spawned.append, pid=7, clock=lambda: now[0])

    def wait(seconds):
        now[0] += seconds

    def finishes(seconds):
        now[0] += seconds
        if now[0] >= 3:
            mark.unlink(missing_ok=True)

    mark.write_bytes(b"")
    assert cloud_self.uninstall(**run, sleep=wait)["code"] == cloud_self.BUSY and spawned == []
    assert cloud_self.WRITING_WAIT <= now[0] < 20                       # 桥等回执 20 秒，这边先回
    now[0] = 0.0
    assert cloud_self.uninstall(**run, sleep=finishes)["code"] == cloud_self.SCHEDULED and len(spawned) == 1
    with cloud_self.writing(base, exe):                                  # 自己正写的那张不等：本进程写完才退出，小进程等着它
        assert cloud_self.uninstall(**run, sleep=lambda _s: pytest.fail("waited for itself"))["code"] == cloud_self.SCHEDULED


def test_a_removal_that_found_a_copy_writing_leaves_the_cloud_running(tmp_path):
    link = _link(tmp_path)
    assert cloud_self.BUSY not in tomo_bridge.CLOUD_REMOVED             # 桥照「云端未移除」办：连接留着，可再点
    (link.ctl_dir / ctl_files.UNINSTALL_FILE).write_bytes(ctl_files.seal(link.session, "uninstall", {}))
    assert cloud_self.handle_uninstall(link, run=lambda: {"code": cloud_self.BUSY, "dir": True, "link": True}) == cloud_self.BUSY
    assert not link.quit.is_set() and not link.removed


def test_the_writing_mark_is_there_only_while_a_sheet_is_written(tmp_path):
    base = tmp_path / "CC-Cloud"
    exe = base / RUNNING / "companion.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    marks = lambda: [path.name for path in base.iterdir() if path.name.startswith(cloud_self.WRITING)]  # noqa: E731
    with cloud_self.writing(base, exe):
        assert len(marks()) == 1
        with cloud_self.writing(base, exe):
            assert len(marks()) == 2
        assert len(marks()) == 1
    assert marks() == []
    with pytest.raises(KeyError):
        with cloud_self.writing(base, exe):
            raise KeyError("write failed")
    assert marks() == []
    with cloud_self.writing(base, tmp_path / "companion.exe"):     # 不是装在我们目录里的那份：不留东西
        assert marks() == []
    with cloud_self.writing(tmp_path / "gone", tmp_path / "gone" / "1.12.70" / "companion.exe"):   # 记不下也照常写账
        pass
