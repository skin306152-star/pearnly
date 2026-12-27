# -*- coding: utf-8 -*-
r"""云端那份 CC 管自己的安装（段 ③ 里不依赖 V1 的两件，2026-11-25 主会话批）：

- **自升级**（:func:`upgrade`）：桥每次起宿主都 ``cloud_package.refresh``——发布的云端包版本变了就重放隧道盘 ``cc\``
  （``CC-Cloud.zip`` + ``cloud.json``）。云端这边每次看 ``ctl``（:func:`cloud_side.check_ctl`）顺带读 ``cc\cloud.json``：
  版本比自己新、自己是装在 ``%LOCALAPPDATA%\Pearnly\CC-Cloud\<版本>\companion.exe`` 的那份，就把包拷到本机、核 sha256、
  解压到 ``CC-Cloud\<新版本>``（与在跑的不是同一个目录，不怕占用），再起一个隐藏的 PowerShell 小进程：等本进程退出 →
  启动文件夹里**指向我们目录的** ``CC.lnk`` 改指新版本 → 启动新版本 ``companion.exe --cloud``；本进程随即退出（:attr:`CloudLink.quit`）。
  旧版本目录只留在跑的前一个（回退用），更旧的起来时清掉（:func:`prune`）。失败只记日志，同一版本不反复试（直到 ``cloud.json``
  换了版本）；小进程起过 :data:`UPGRADE_TRIES` 次、起来的还是旧版，这一版也不再试（记在安装目录的 :data:`TRIED` 里）。
- **断开连带删**（:func:`handle_uninstall`）：桥「断开」时经 ``ctl\uninstall.json``（当前会话加密，``ctl_files``）请云端删掉我们装的
  东西。只删三样，删前各自校验：
  1. 安装目录：路径**写死**为 ``%LOCALAPPDATA%\Pearnly\CC-Cloud``，且本进程的 exe 就在它下面一层的版本目录里，且目录里有我们的
     标记文件 ``.pearnly-cc-cloud``（内容固定）——三条都对才删；
  2. 本账号那条重连拉起的计划任务（``cloud_task``，只删带我们标记的），先于快捷方式删；
  3. 启动文件夹的 ``CC.lnk``：只有指向上面那个目录的才删（同 ``cloud_install.ps1`` 配对失败时的判法）。
  另删本用户凭据管理器里我们存的 Express 登录与设备密钥（:func:`forget_credentials`，12-23）。
  别的（配置、已写登记、日志、别人的快捷方式）一概不碰。删前回读一次（回执里写目录与快捷方式在不在），删要等本进程退出后由
  小进程做，删后小进程再回读一次，结果写一行到 ``%LOCALAPPDATA%\Pearnly\cc-cloud-uninstall.txt``（在被删目录外，夜间真机核对用）。
  回执 ``ctl\uninstalled.json``（同一编号）写完本进程退出。

本模块不导入 Qt、不导入 ``cloud_package``（云端精简包里都没有）；Windows 以外只做到「备好命令」为止（测试注入 ``spawn``）。
日志只有事件名、版本与原因码。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Mapping, Optional

from ..logger import get_logger

log = get_logger(__name__)

CC_DIR = "cc"                      # 同 cloud_side.CC_DIR / cloud_package.CC_DIR
MANIFEST = "cloud.json"            # 同 cloud_package.MANIFEST
PACKAGE = "CC-Cloud.zip"           # 同 cloud_package.PACKAGE
EXE = "companion.exe"
LINK = "CC.lnk"
MARKER = ".pearnly-cc-cloud"
MARKER_TEXT = "pearnly-cc-cloud v1\n"
TRACE = "cc-cloud-uninstall.txt"
UPGRADE_TRACE = "cc-cloud-upgrade.txt"
TRIED = ".upgrade-tried"           # 在安装目录里：换到哪个版本的小进程起过几次（只记最近一个版本，覆盖着写）
UPGRADE_TRIES = 2                  # 同一个版本起过这么多次小进程、起来的还是旧版：不再升，照常领单
WRITING = ".writing-"              # 在安装目录里：正在写一张单的那份云端 CC 握着的文件（写完、退出、崩了都随之消失）
WRITING_WAIT = 12.0                # 「移除」回执之前，最多等别的会话里那份写完这么多秒
IDLE_WAIT = 17.0                   # 从收到「移除」算起，最多等「谁开着账套」查完这么多秒（和上面那段同时走；桥等回执 30 秒）
KEEP_OLDER = 1                     # 比在跑的旧的版本目录留几个（回退用）
_VERSION = re.compile(r"^\d{1,4}(\.\d{1,4}){2,3}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
MAX_PACKAGE = 200 * 1024 * 1024

# 结果码
NONE = "none"                      # 不用升级（没放包 / 不比自己新 / 这一版试过失败）
NOT_INSTALLED = "not_installed"    # 本进程不是装在我们目录里的那份（开发机、手动跑），不动
STAGED = "staged"                  # 新版本已解压、小进程已起，本进程要退出
DEFERRED = "deferred"              # 有新版本，但写账线或按需请求正忙：下一次看 ctl 再升（不算失败）
CHECKSUM = "checksum"
BAD_PACKAGE = "bad_package"
FAILED = "failed"
SCHEDULED = "scheduled"            # 删的小进程已起，本进程要退出
BUSY = "busy"                      # 别的会话里那份云端 CC 正写着一张单：什么都没删，桥照「没移除」办，再点一次
NOT_OURS = "not_ours"              # 目录 / 标记对不上，什么都没删


# ── 我们的目录 ────────────────────────────────────────────────────────────────

def install_base(env: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    r"""写死的安装目录 ``%LOCALAPPDATA%\Pearnly\CC-Cloud``；没有 ``LOCALAPPDATA``（不是 Windows 用户会话）回 None。"""
    env = os.environ if env is None else env
    local = str(env.get("LOCALAPPDATA") or "").strip()
    return Path(local) / "Pearnly" / "CC-Cloud" if local else None


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def installed_dir(base: Optional[Path], exe=None) -> Optional[Path]:
    r"""本进程的 exe 是 ``<base>\<版本>\companion.exe`` 时回那个版本目录，否则 None（开发机、别处手动跑的不算我们装的）。"""
    if base is None:
        return None
    exe = Path(exe if exe is not None else sys.executable)
    folder = exe.parent
    if exe.name.lower() != EXE or not _VERSION.match(folder.name) or _norm(folder.parent) != _norm(base):
        return None
    return folder


def ensure_marker(base: Optional[Path], exe=None) -> bool:
    """装在我们目录里的那份启动时补标记文件（11-25 之前装的没有）；写不进只记日志。回标记是否就位。"""
    if installed_dir(base, exe) is None:
        return False
    marker = Path(base) / MARKER
    try:
        if _marker_ok(marker.read_text(encoding="utf-8-sig")):
            return True
    except (OSError, UnicodeDecodeError):
        pass
    try:
        marker.write_text(MARKER_TEXT, encoding="utf-8")
        return True
    except OSError as exc:
        log.warning("云端安装标记写入失败 · 原因=%s", type(exc).__name__)
        return False


def ours(base: Optional[Path], exe=None) -> bool:
    """可以删：路径写死对得上、本进程在它下面、标记文件内容对。"""
    if installed_dir(base, exe) is None:
        return False
    try:
        return _marker_ok((Path(base) / MARKER).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return False


def _marker_ok(text: str) -> bool:
    return str(text).strip() == MARKER_TEXT.strip()


# ── 自升级 ────────────────────────────────────────────────────────────────────

def version_key(text: str) -> tuple:
    return tuple(int(part) for part in str(text).split("."))


def placed_manifest(root: Path) -> Optional[dict]:
    r"""桥放进隧道盘的 ``cc\cloud.json`` → ``{version, sha256, size}``；没有或不合规回 None。"""
    try:
        with open(Path(root) / CC_DIR / MANIFEST, "rb") as handle:
            data = json.loads(handle.read(64 * 1024).decode("utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    version = str(data.get("version") or "").strip()
    sha256 = str(data.get("sha256") or "").strip().lower()
    size = data.get("size")
    if not _VERSION.match(version) or not _SHA256.match(sha256):
        return None
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_PACKAGE:
        return None
    return {"version": version, "sha256": sha256, "size": size}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stage(root: Path, base: Path, manifest: dict) -> Path:
    r"""把 ``cc\CC-Cloud.zip`` 拷到本机、核 sha256、解压到 ``<base>\<版本>``（已有 companion.exe 就不重解压）；回新 exe。
    校验不对抛 ``ValueError(CHECKSUM)``，包里没有 companion.exe 抛 ``ValueError(BAD_PACKAGE)``；临时文件一律收掉。"""
    base = Path(base)
    dest = base / manifest["version"]
    exe = dest / EXE
    token = uuid.uuid4().hex
    local = base / f"CC-Cloud-{token}.zip"
    staging = base / f"{manifest['version']}.partial-{token}"
    try:
        shutil.copyfile(Path(root) / CC_DIR / PACKAGE, local)
        if local.stat().st_size != manifest["size"] or _sha256(local) != manifest["sha256"]:
            raise ValueError(CHECKSUM)
        if not exe.is_file():
            with zipfile.ZipFile(local) as archive:
                archive.extractall(staging)   # extractall 会去掉绝对路径与 ..（不会写到 staging 外）
            if not (staging / EXE).is_file():
                raise ValueError(BAD_PACKAGE)
            if dest.exists():
                shutil.rmtree(dest)
            os.replace(staging, dest)
        return exe
    except zipfile.BadZipFile:
        raise ValueError(BAD_PACKAGE) from None
    finally:
        for path in (local, staging):
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                elif path.exists():
                    path.unlink()
            except OSError:
                pass


def _ps(text: str) -> str:
    """PowerShell 单引号字面量。"""
    return "'" + str(text).replace("'", "''") + "'"


def _link_lines(base: Path, then: str) -> list:
    """启动文件夹的 CC.lnk 指向我们目录时执行 ``then``（拿 ``$l`` 当快捷方式对象）；别人的不碰。"""
    return [
        "$p = Join-Path ([Environment]::GetFolderPath('Startup')) " + _ps(LINK),
        "if (Test-Path -LiteralPath $p) {",
        "  $s = New-Object -ComObject WScript.Shell; $l = $s.CreateShortcut($p)",
        "  if ([string]$l.TargetPath -and ([string]$l.TargetPath).StartsWith(" + _ps(str(base) + "\\")
        + ", [System.StringComparison]::OrdinalIgnoreCase)) { " + then + " }",
        "}",
    ]


def _trace_line(trace: Path, text: str) -> str:
    """小进程往目录外的 trace 文件追一行（夜间真机核对：小进程起没起来、走到哪一步）。"""
    return "Add-Content -LiteralPath " + _ps(trace) + " -Value ((Get-Date).ToString('s') + ' " + text + "')"


def upgrade_script(pid: int, base: Path, exe: Path) -> str:
    """小进程：等 ``pid`` 退出 → 指向我们目录的 CC.lnk 改指 ``exe`` → 起 ``exe --cloud``；起止各写一行到目录外的 trace。"""
    folder = Path(exe).parent
    trace = Path(base).parent / UPGRADE_TRACE
    lines = [
        _trace_line(trace, "upgrade helper started pid=" + str(int(pid))),
        f"Wait-Process -Id {int(pid)} -ErrorAction SilentlyContinue",
        *_link_lines(base, "$l.TargetPath = " + _ps(exe) + "; $l.Arguments = '--cloud'; $l.WorkingDirectory = "
                     + _ps(folder) + "; $l.Save()"),
        "Start-Process -FilePath " + _ps(exe) + " -ArgumentList '--cloud' -WorkingDirectory " + _ps(folder),
        _trace_line(trace, "upgrade helper started the new version"),
    ]
    return "; ".join(lines)


# 移除后要不要注销本会话（12-22，云端残留会话）：移除之后没有 CC 会再接回这个会话，留着就挡住下一次首次安装（服务商会把新登录接回它，
# 安装启动程序不跑）。只在会话里什么都没开着时注销：有 Express / Excel / Word 进程（不看有没有窗口），或任何程序开着窗口（资源管理器
# 只算开着的文件夹，输入法宿主不算），或读不到进程列表，都不注销——绝不能注销用户的工作会话（11-30 主会话）。
# 注销要写明会话号：移除时桥先断开，这时会话已是断开状态，不带会话号的 logoff.exe 返回 0 却什么都不做，旧会话留着，
# 下次重连接回它、云端 CC 起不来（12-23 真机实测；带会话号在断开状态下有效）
# 名单与旧会话注销自己用的是同一份（``own_session``，D-162：原来各写一份，这边漏了 rdpinit）；服务商随会话自动开、没人用的那个
# Express 由本进程先认出来（``own_session.idle_express``），按进程号交进来（12-27 真机：它一直开着，移除后会话从没注销成）
def _session_script(idle=()) -> tuple:
    from .own_session import _SHELL, _WORK

    listed = lambda names: "@(" + ",".join(_ps(name) for name in sorted(names)) + ")"  # noqa: E731
    return (
        "$me = (Get-Process -Id $PID).SessionId",
        "$all = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $me })",
        "$idle = @(" + ",".join(str(int(pid)) for pid in sorted(idle)) + ")",
        "$work = " + listed(_WORK),
        "$shell = " + listed(_SHELL),
        "$open = @($all | Where-Object { ($idle -notcontains $_.Id) -and (($work -contains $_.ProcessName) -or"
        " ($_.ProcessName -like 'ExpressI*') -or"
        " (($_.ProcessName -eq 'explorer') -and $_.MainWindowTitle) -or"
        " (($_.MainWindowHandle -ne 0) -and ($_.ProcessName -ne 'explorer') -and ($shell -notcontains $_.ProcessName))) })",
        "$leave = $ok -and (-not $after) -and ($me -gt 0) -and ($all.Count -gt 0) -and ($open.Count -eq 0)",
    )


def uninstall_script(pid: int, base: Path, idle=()) -> str:
    """小进程：等 ``pid`` 退出 → 删重连拉起的计划任务（``cloud_task``）→ 删指向我们目录的 CC.lnk → 标记文件还对才删 ``base`` → 回读一次，结果写一行到目录外的 trace →
    删干净了、本会话里什么都没开着就注销本会话（:func:`_session_script`；``idle``：不算有人在用的进程号）。"""
    from .cloud_task import removal_lines

    trace = Path(base).parent / TRACE
    lines = [
        "Set-Location -LiteralPath " + _ps(Path(base).parent),   # 小进程自己不待在要删的目录里
        _trace_line(trace, "uninstall helper started pid=" + str(int(pid))),
        f"Wait-Process -Id {int(pid)} -ErrorAction SilentlyContinue",
        "$before = Test-Path -LiteralPath " + _ps(base),
        *removal_lines(),
        # 会计那个会话里也有一份从这个目录起的（own_session：它只等着）：不结束它，目录删不掉、再绑定时安装脚本又当成「已在跑」
        "Get-Process -Name companion -ErrorAction SilentlyContinue | Where-Object { $_.Path -and ([string]$_.Path).StartsWith("
        + _ps(str(base) + "\\") + ", [System.StringComparison]::OrdinalIgnoreCase) } | Stop-Process -Force -ErrorAction SilentlyContinue",
        "Start-Sleep -Seconds 1",
        *_link_lines(base, "Remove-Item -LiteralPath $p -Force"),
        "$m = Join-Path " + _ps(base) + " " + _ps(MARKER),
        "$ok = (Test-Path -LiteralPath $m) -and ([string](Get-Content -LiteralPath $m -Raw)).Trim() -eq " + _ps(MARKER_TEXT.strip()),
        "if ($ok) { Remove-Item -LiteralPath " + _ps(base) + " -Recurse -Force -ErrorAction SilentlyContinue }",
        "$after = Test-Path -LiteralPath " + _ps(base),
        "$lnk = Test-Path -LiteralPath $p",
        "Add-Content -LiteralPath " + _ps(trace) + " -Value ((Get-Date).ToString('s') + ' marker=' + $ok + ' before=' + $before"
        " + ' after=' + $after + ' link=' + $lnk + ' task=' + $task)",
        *_session_script(idle),
        "Add-Content -LiteralPath " + _ps(trace) + " -Value ((Get-Date).ToString('s') + ' logoff=' + $leave + ' open='"
        " + (@($open | ForEach-Object { $_.ProcessName }) -join ','))",
        "if ($leave) { & (Join-Path $env:SystemRoot 'System32\\logoff.exe') $me }",
        # 注销成了这一句多半来不及写；退出码不是 0 就是没注销掉（出现 0 不能当没注销，要看会话还在不在）
        "if ($leave) { Add-Content -LiteralPath " + _ps(trace) + " -Value ((Get-Date).ToString('s') + ' logoff exit=' + $LASTEXITCODE) }",
    ]
    return "; ".join(lines)


def helper_command(script: str) -> list:
    """一次性 PowerShell（``-Command`` 内联，不跑脚本文件）；窗口由 :func:`spawn_detached` 的 CREATE_NO_WINDOW 藏，
    不再用 ``-WindowStyle Hidden``（11-28 真机：小进程起来后什么都没做）。"""
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]


# CREATE_NO_WINDOW：给小进程一个看不见的控制台（PowerShell 要控制台；以前的 DETACHED_PROCESS 没有控制台）；
# CREATE_NEW_PROCESS_GROUP；CREATE_BREAKAWAY_FROM_JOB：本进程若在作业对象里，小进程脱出去，本进程退出时不被一起结束
# （11-28 真机：自升级与卸载的小进程在本进程退出后都没做事，同一段脚本手动跑能成）
_CREATE_NO_WINDOW, _NEW_GROUP, _BREAKAWAY = 0x08000000, 0x00000200, 0x01000000


def spawn_detached(command: list, cwd: Optional[Path] = None, *, popen=None) -> None:
    """起一个不随本进程退出的小进程（Windows：CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB；
    作业不许脱出时去掉最后一项再起一次）。工作目录放在安装目录外（``cwd``，默认 ``%LOCALAPPDATA%\\Pearnly``）：本进程是在
    版本目录里起的，小进程继承它就删不掉那个目录。"""
    popen = popen or subprocess.Popen
    if cwd is None:
        base = install_base()
        cwd = base.parent if base is not None else None
    options = dict(close_fds=True, cwd=str(cwd) if cwd is not None else None,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name != "nt":
        popen(command, **options)  # noqa: S603
        return
    try:
        popen(command, creationflags=_CREATE_NO_WINDOW | _NEW_GROUP | _BREAKAWAY, **options)  # noqa: S603
    except OSError:   # 作业对象不许脱出（拒绝访问）：照常起
        log.info("小进程不能脱出作业，照常起")
        popen(command, creationflags=_CREATE_NO_WINDOW | _NEW_GROUP, **options)  # noqa: S603


def _tried(base: Path, version: str) -> int:
    """换到 ``version`` 的小进程已经起过几次；没记过、记的是别的版本、读不了都是 0。"""
    try:
        data = json.loads((Path(base) / TRIED).read_text(encoding="utf-8"))
        times = data.get("times") if isinstance(data, dict) and data.get("version") == version else 0
        return times if isinstance(times, int) and not isinstance(times, bool) and times > 0 else 0
    except (OSError, ValueError):
        return 0


def _note_try(base: Path, version: str) -> None:
    try:
        (Path(base) / TRIED).write_text(json.dumps({"version": version, "times": _tried(base, version) + 1}), encoding="utf-8")
    except OSError as exc:
        log.info("云端自升级次数没记下：%s", type(exc).__name__)


def prune(base: Optional[Path] = None, exe=None, *, rename: Callable = os.rename) -> int:
    r"""删掉用不着的旧版本目录，回删了几个。只在本进程是装在我们目录里的那份、标记对得上时做；只看名字是版本号的目录：留在跑的、
    比它旧的最近 :data:`KEEP_OLDER` 个（回退用）、比它新的（刚解压等着换的）。要删的先改名成 ``<版本>.old-<随机>``——Windows 上
    目录里还有程序在跑就改不动（别的会话里那份旧版），那就不删，下次再看；改了名的再删，没删完的下次接着删。从不抛。"""
    base = install_base() if base is None else base
    current = installed_dir(base, exe)
    if current is None or not ours(base, exe):
        return 0
    removed = 0
    try:
        folders = [path for path in Path(base).iterdir() if path.is_dir()]
        older = sorted((path for path in folders if _VERSION.match(path.name) and version_key(path.name) < version_key(current.name)),
                       key=lambda path: version_key(path.name))
        doomed = older[:-KEEP_OLDER] if KEEP_OLDER else older
        for path in doomed:
            aside = path.with_name(f"{path.name}.old-{uuid.uuid4().hex[:8]}")
            try:
                rename(path, aside)
            except OSError:
                log.info("云端旧版本目录还在用，先不删 · 版本=%s", path.name)
                continue
            folders.append(aside)
        for path in folders:
            version, mark, _token = path.name.partition(".old-")
            if mark and _VERSION.match(version):
                shutil.rmtree(path, ignore_errors=True)
                if not path.exists():
                    removed += 1
                    log.info("云端旧版本目录已删 · 版本=%s", version)
    except Exception as exc:  # noqa: BLE001 - 清不掉不挡领单
        log.info("清云端旧版本目录失败：%s", type(exc).__name__)
    return removed


@contextmanager
def writing(base: Optional[Path] = None, exe=None):
    """写一张单期间在安装目录里握着一个 :data:`WRITING` 文件（名字带进程号），「移除」看到别的进程握着的就先等（:func:`uninstall`）。
    临时文件，关掉就删；Windows 上随句柄一起消失，进程崩了也不会留下。不是装在我们目录里的那份不记；记不下照常写账。"""
    base = install_base() if base is None else base
    mark = None
    try:
        if installed_dir(base, exe) is not None:
            mark = tempfile.NamedTemporaryFile(prefix=f"{WRITING}{os.getpid()}-", dir=base)
    except OSError as exc:
        log.info("云端写单标记没记下：%s", type(exc).__name__)
    try:
        yield
    finally:
        if mark is not None:
            try:
                mark.close()
            except OSError as exc:
                log.info("云端写单标记没收掉：%s", type(exc).__name__)


def _others_writing(base: Path) -> bool:
    """别的云端 CC（刚换下来的旧会话里那份）正写着一张单；本进程自己那张不算，它写完才退出。读不了当没有。"""
    try:
        return any(path.name.startswith(WRITING) and not path.name.startswith(f"{WRITING}{os.getpid()}-") for path in Path(base).iterdir())
    except OSError:
        return False


def _busy(link) -> bool:
    """写账线或按需请求此刻在做事（``CloudLink.busy``，由 ``main.step_cloud_loop`` 接上）；读不到当作不忙。"""
    try:
        return bool(getattr(link, "busy", lambda: False)())
    except Exception:  # noqa: BLE001
        return False


def upgrade(link, *, running: Optional[str] = None, base: Optional[Path] = None, exe=None,
            spawn: Callable[[list], None] = spawn_detached, pid: Optional[int] = None) -> str:
    """看隧道盘 ``cc\\`` 里有没有比自己新的云端包，有就备好新版本、起小进程、请本进程退出（:attr:`CloudLink.quit`）。回结果码。"""
    if running is None:
        from ..version import VERSION as running
    base = install_base() if base is None else base
    current = installed_dir(base, exe)
    if current is None:
        return NOT_INSTALLED
    manifest = placed_manifest(link.root)
    # 也比本进程所在的版本目录名：包里程序自报的版本比清单旧时（发布出错），新进程不会对着同一份包一直「升级」重启
    have = max(version_key(running), version_key(current.name))
    if manifest is None or version_key(manifest["version"]) <= have:
        return NONE
    if manifest["version"] in link.upgrade_failed:
        return NONE
    if _tried(base, manifest["version"]) >= UPGRADE_TRIES:
        # 小进程起过了、起来的还是旧版（11-28 真机出过小进程不做事）：再「升级」再退出只会让云端一直不领单
        link.upgrade_failed.add(manifest["version"])
        log.warning("云端自升级 · 到=%s 试过 %d 次没换成，这一版不再试，照常领单", manifest["version"], UPGRADE_TRIES)
        return NONE
    if _busy(link):
        if getattr(link, "upgrade_deferred", None) != manifest["version"]:
            log.info("云端自升级 · 到=%s 结果=%s（正在录单或交请求，录完再升）", manifest["version"], DEFERRED)
            link.upgrade_deferred = manifest["version"]
        return DEFERRED
    try:
        new_exe = stage(link.root, base, manifest)
        if _busy(link):
            # 拷包解压要几分钟，期间又领了单 / 请求：已解压的留着（下次不重解压），等忙完下一次再起小进程
            log.info("云端自升级 · 到=%s 结果=%s（解压后又在忙，下次再换）", manifest["version"], DEFERRED)
            link.upgrade_deferred = manifest["version"]
            return DEFERRED
        spawn(helper_command(upgrade_script(os.getpid() if pid is None else pid, base, new_exe)))
        _note_try(base, manifest["version"])
    except ValueError as error:
        code = str(error) if str(error) in (CHECKSUM, BAD_PACKAGE) else FAILED
        link.upgrade_failed.add(manifest["version"])
        log.warning("云端自升级失败 · 版本=%s 原因=%s", manifest["version"], code)
        return code
    except Exception as exc:  # noqa: BLE001 - OSError、zipfile 的 NotImplementedError / RuntimeError 等：记下这一版、不再反复试
        link.upgrade_failed.add(manifest["version"])
        log.warning("云端自升级失败 · 版本=%s 原因=%s", manifest["version"], type(exc).__name__)
        return FAILED
    ensure_marker(base, exe)
    log.info("云端自升级 · 从=%s 到=%s 结果=%s", running, manifest["version"], STAGED)
    link.quit.set()
    link.bump()
    return STAGED


# ── 断开连带删 ────────────────────────────────────────────────────────────────

def _link_points_into(base: Path, read_target: Optional[Callable[[], str]]) -> Optional[bool]:
    """启动文件夹 CC.lnk 是否指向我们目录（只为回执；读不了回 None）。"""
    if read_target is None:
        return None
    try:
        target = str(read_target() or "")
    except Exception:  # noqa: BLE001 - 只为回执
        return None
    return bool(target) and _norm(target).startswith(_norm(base) + os.sep)


def _idle_express() -> set:
    from .own_session import idle_express

    return idle_express()


def _in_background(ask: Callable[[], set]) -> Callable[[float], set]:
    """另起一条线程去问；回来的函数最多再等给定的秒数。没等到、出错都回空（按有人在用算，只是不注销会话）。"""
    got: list = []

    def run() -> None:
        try:
            got.append(set(ask() or ()))
        except Exception as exc:  # noqa: BLE001
            log.info("认不出 Express 是不是自动开的：%s", type(exc).__name__)

    worker = threading.Thread(target=run, name="cloud-idle-express", daemon=True)
    worker.start()

    def result(seconds: float) -> set:
        worker.join(seconds)
        return got[0] if got else set()

    return result


def uninstall(*, base: Optional[Path] = None, exe=None, spawn: Callable[[list], None] = spawn_detached,
              pid: Optional[int] = None, read_link_target: Optional[Callable[[], str]] = None,
              sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
              idle: Optional[Callable[[], set]] = None, idle_wait: float = IDLE_WAIT) -> dict:
    """校验后起删的小进程；回 ``{code, dir, link}``（``dir`` / ``link`` 是删前回读：在不在 / 指不指向我们目录）。

    小进程会结束目录下别的会话里的那几份：有一份正写着一张单就先等它写完，等不到回 :data:`BUSY`、什么都不删（切断了账套里会留下写到
    一半的修复记录）。在回执之前等：回了「已安排删」人就可能马上重新连接，那时目录必须很快删掉（12-27 整批审查 C9）。"""
    base = install_base() if base is None else base
    before = {"dir": bool(base is not None and Path(base).is_dir()), "link": _link_points_into(base, read_link_target)
              if base is not None else None}
    if not ours(base, exe):
        log.info("云端卸载 · 结果=%s 目录在=%s", NOT_OURS, before["dir"])
        return {"code": NOT_OURS, **before}
    began = clock()
    unused = _in_background(idle or _idle_express)   # 查谁开着账套要几秒：和下面的等待同时做，合起来不超过 IDLE_WAIT
    end = began + WRITING_WAIT
    while _others_writing(base):
        if clock() >= end:
            log.info("云端卸载 · 结果=%s（另一个会话里那份正在写单）", BUSY)
            return {"code": BUSY, **before}
        sleep(0.5)
    try:
        spawn(helper_command(uninstall_script(os.getpid() if pid is None else pid, base,
                                              unused(max(0.0, idle_wait - (clock() - began))))))
    except OSError as exc:
        log.warning("云端卸载失败 · 原因=%s", type(exc).__name__)
        return {"code": FAILED, **before}
    log.info("云端卸载 · 结果=%s 目录在=%s 快捷方式指向本目录=%s", SCHEDULED, before["dir"], before["link"])
    return {"code": SCHEDULED, **before}


def forget_credentials(*, listing: Optional[Callable[[str], list]] = None, remove: Optional[Callable[[str], object]] = None) -> int:
    """「移除」时删云端本用户凭据管理器里我们存的两种：Express 登录（``Pearnly CC/Express/<连接>``，与「取消授权」删的是同一条）和
    配对的设备密钥（``Pearnly CC/cloud-device/<主机>``）。直写循环停下之后才调（正在写的那张要读录入人）。回删后还剩几条，从不抛；
    已写登记、没做完的修复、日志留着。"""
    try:
        from ..express_operator import credentials
        from .device_pairing import DEVICE_PREFIX

        listing, remove = listing or credentials.targets, remove or credentials.forget

        def names() -> list:
            return [str(item[0]) for prefix in (credentials.PREFIX, DEVICE_PREFIX) for item in listing(prefix)
                    if str(item[0]).startswith(prefix)]

        found = names()
        for name in found:
            remove(name)
        left = len(names())
    except Exception as exc:  # noqa: BLE001 - 删不掉不挡退出，小进程还等着本进程退出删目录
        log.warning("云端移除：删凭据失败 · 原因=%s", type(exc).__name__)
        return -1
    log.info("云端移除：删凭据 · 原有=%d 剩=%d", len(found), left)
    return left


def handle_uninstall(link, *, run: Optional[Callable[[], dict]] = None) -> Optional[str]:
    r"""``ctl\uninstall.json`` 在就读（读后删除）、用当前会话解开、核编号没做过，校验后起删的小进程，写回执
    ``ctl\uninstalled.json``（同一编号、``{code, dir, link}``）；要删（或这份不是装的那份）就请本进程退出。回结果码；没有文件回 None。"""
    from . import cloud_side
    from . import cred_handoff as handoff
    from . import ctl_files

    data = handoff.take(link.ctl_dir / ctl_files.UNINSTALL_FILE, 16 * 1024)
    if data is None:
        return None
    try:
        item_id, _payload = cloud_side.open_ctl(link, data, "uninstall")
    except ctl_files.CtlError as error:
        log.warning("云端卸载文件不对 · 原因=%s", error.code)
        return error.code
    if item_id in link.commands_seen:
        return None
    link.commands_seen.add(item_id)
    result = (run or uninstall)()
    try:
        handoff.write_atomic(link.ctl_dir / ctl_files.UNINSTALLED_FILE,
                             ctl_files.seal(link.session, "uninstalled", dict(result), item_id=item_id))
    except OSError as exc:
        log.warning("云端卸载回执写入失败 · 原因=%s", type(exc).__name__)
    # NOT_OURS（这份不是装在我们目录里的）：目录不是它的不删，但连接要没了，它存的凭据照删（main.step_cloud_loop 退出时
    # forget_credentials）、照样退出——不留在服务商主机上（12-27 整批审查 C3）
    if result.get("code") in (SCHEDULED, NOT_OURS):
        link.removed = True
        link.quit.set()
        link.bump()
    return str(result.get("code") or "")


__all__ = ["BAD_PACKAGE", "BUSY", "CHECKSUM", "FAILED", "MARKER", "MARKER_TEXT", "NONE", "NOT_INSTALLED", "NOT_OURS", "SCHEDULED",
           "STAGED", "ensure_marker", "forget_credentials", "handle_uninstall", "helper_command", "install_base", "installed_dir", "ours",
           "placed_manifest", "prune", "spawn_detached", "stage", "uninstall", "uninstall_script", "upgrade", "upgrade_script",
           "version_key"]
