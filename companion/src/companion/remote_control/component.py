# -*- coding: utf-8 -*-
"""被控组件的下载与安装。

- 清单 ``/downloads/companion/remote.json``：``{version, url, sha256, size}``，与 CC 安装包同一处下载；
- 后台预先下好（:func:`prefetch`）：只留一份、新版盖旧版；磁盘剩余不够、或 Windows 标为按流量计费的网络时不下，等人点了再下；
- 安装要管理员同意一次（组件是系统服务）。装的时候核一遍 SHA256：下完以后文件被换掉的不装；
- 被杀毒或应用控制拦下就如实说 ``blocked``，不绕开，也不影响 CC 自己。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

from .. import http_tls, net
from ..logger import get_logger
from ..update_block import blocked_code
from ..updater import DOWNLOAD_SITE
from ..version import version_tuple
from . import service_pipe

log = get_logger(__name__)

MANIFEST = DOWNLOAD_SITE + "/downloads/companion/remote.json"
MIN_FREE = 2 * 1024 ** 3
MAX_SIZE = 200 * 1024 ** 2
INSTALL_SECONDS = 180.0
_LOCK = threading.Lock()   # 预先下载与人点的下载不同时写一份


class ComponentError(Exception):
    """``code``：offline（取不到清单、下载断了）/ no_space / mismatch / declined / blocked / failed。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def folder() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".pearnly")
    return Path(base) / "Pearnly" / "remote"


def installed_version() -> str:
    """装着的版本（安装包写在程序目录里）；没装回空串。"""
    try:
        return str(json.loads((service_pipe.program_dir() / "version.json").read_text(encoding="utf-8-sig")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def waiting_version() -> str:
    """已经下好、比装着的新的那一版（装上要人同意一次）；没有回空串。"""
    current = installed_version()
    if not current:
        return ""
    found = [path.stem.removeprefix("CC-Remote-Control-") for path in folder().glob("CC-Remote-Control-*.exe")]
    return max((value for value in found if version_tuple(value) > version_tuple(current)), key=version_tuple, default="")


def _manifest(timeout: float = 8.0) -> dict:
    try:
        with net.client(timeout=timeout, follow_redirects=True, verify=http_tls.context()) as client:
            response = client.get(MANIFEST, params={"t": str(int(time.time()))})
            response.raise_for_status()
            data = response.json()
    except Exception as error:
        raise ComponentError("offline") from error
    version, url, digest, size = (data.get(key) for key in ("version", "url", "sha256", "size"))
    if (not isinstance(version, str) or version_tuple(version) == (0,) or not isinstance(url, str) or not url.startswith("https://")
            or not isinstance(digest, str) or len(digest) != 64 or type(size) is not int or not 0 < size <= MAX_SIZE):
        raise ComponentError("offline")
    return {"version": version, "url": url, "sha256": digest.lower(), "size": size}


def _digest(path: Path) -> str:
    found = hashlib.sha256()
    with open(path, "rb") as handle:
        for piece in iter(lambda: handle.read(1024 * 1024), b""):
            found.update(piece)
    return found.hexdigest()


def _file(manifest: dict) -> Path:
    return folder() / f"CC-Remote-Control-{manifest['version']}.exe"


def _ready(manifest: dict) -> bool:
    path = _file(manifest)
    try:
        return path.stat().st_size == manifest["size"] and _digest(path) == manifest["sha256"]
    except OSError:
        return False


def _free(path: Path) -> int:
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


def download(manifest: dict, progress: Callable[[int, int], None] = lambda _done, _size: None) -> Path:
    """下好并核过才改成正式名字；别的版本随后删掉（只留一份）。已经有了就直接用。"""
    with _LOCK:
        path = _file(manifest)
        if _ready(manifest):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        if _free(path.parent) < manifest["size"] * 2:
            raise ComponentError("no_space")
        part = path.with_suffix(".part")
        done = 0
        try:
            with net.client(timeout=60.0, follow_redirects=True, verify=http_tls.context()) as client:
                with client.stream("GET", manifest["url"]) as response:
                    response.raise_for_status()
                    with open(part, "wb") as handle:
                        for piece in response.iter_bytes(chunk_size=262144):
                            done += len(piece)
                            if done > manifest["size"]:
                                raise ComponentError("mismatch")
                            handle.write(piece)
                            progress(done, manifest["size"])
            if done != manifest["size"] or _digest(part) != manifest["sha256"]:
                raise ComponentError("mismatch")
            os.replace(part, path)
        except ComponentError:
            part.unlink(missing_ok=True)
            raise
        except Exception as error:
            part.unlink(missing_ok=True)
            raise ComponentError("blocked" if blocked_code(error) is not None else "offline") from error
        for other in path.parent.glob("CC-Remote-Control-*"):
            if other != path:
                try:
                    other.unlink()
                except OSError:
                    log.info("远程控制组件的旧文件删不掉，下次再删：%s", other.name)
        return path


def media_ready() -> bool:
    """Windows 的媒体组件在不在。N 版没有：组件出不了画面，装上也没用，要先装 Windows 的「媒体功能包」。"""
    if sys.platform != "win32":
        return True
    return (Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "mfplat.dll").exists()


def metered() -> bool:
    """这条网络是不是按流量计费（Windows 的设置）；问不出来当是，宁可不预先下。"""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        import comtypes
        import comtypes.client

        class CostManager(comtypes.IUnknown):
            _iid_ = comtypes.GUID("{DCB00008-570F-4A9B-8D69-199FDBA5723B}")
            _methods_ = [comtypes.COMMETHOD([], comtypes.HRESULT, "GetCost", (["out"], ctypes.POINTER(ctypes.c_ulong), "cost"),
                                            (["in"], ctypes.c_void_p, "address"))]

        comtypes.CoInitialize()
        try:
            manager = comtypes.client.CreateObject(comtypes.GUID("{DCB00C01-570F-4A9B-8D69-199FDBA5723B}"), interface=CostManager)
            cost = manager.GetCost(None)
            del manager
        finally:
            comtypes.CoUninitialize()
        return cost != 1  # NLM_CONNECTION_COST_UNRESTRICTED，不带漫游 / 超限的标记
    except Exception as error:
        log.info("问不出网络是否按流量计费，不预先下载：%r", error)
        return True


def prefetch(*, is_metered: Callable[[], bool] = metered) -> str:
    """后台先下好：回 ``ready`` / ``skipped`` / 失败码。从不抛。装着的已是这一版就不用下。"""
    try:
        manifest = _manifest()
        if installed_version() == manifest["version"] or _ready(manifest):
            return "ready"
        if not media_ready() or _free(folder()) < MIN_FREE or is_metered():
            return "skipped"
        download(manifest)
        log.info("远程控制组件已预先下好：%s", manifest["version"])
        return "ready"
    except ComponentError as error:
        return error.code
    except Exception:
        log.exception("预先下载远程控制组件失败")
        return "failed"


def _elevated(path: str, arguments: str, timeout: float) -> int:
    """以管理员身份运行并等它做完（系统会问一次「是否允许」）。回退出码；人点了「否」抛 declined。"""
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    shell32, kernel32 = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x40 | 0x400, lpVerb="runas", lpFile=path, lpParameters=arguments, nShow=0)
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        if code == 1223:   # ERROR_CANCELLED
            raise ComponentError("declined")
        raise ctypes.WinError(code)
    try:
        if kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000)) != 0:
            raise ComponentError("failed")
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


@contextmanager
def _kept(path: Path):
    """占住这个文件：别的程序可以读，不能改、删、换（核过校验值到以管理员身份运行之间，不给人调包）。"""
    if sys.platform != "win32":
        yield
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), 0x80000000, 0x1, None, 3, 0, None)  # GENERIC_READ、只许别人读、OPEN_EXISTING
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))


def _user_sid() -> str:
    """当前 Windows 用户的 SID：安装包据此只给这个人开管道。提权以后的「当前用户」可能是另一个管理员账号，所以由这边交过去。"""
    found = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    sid = found.strip().rsplit(",", 1)[-1].strip().strip('"')
    if not sid.startswith("S-1-"):
        raise ComponentError("failed")
    return sid


def install(progress: Callable[[str, int, int], None] = lambda _stage, _done, _size: None, *, run=_elevated, sid=_user_sid) -> str:
    """下好（通常已经预先下好）→ 装上 → 等服务能答话。回版本号，不行抛 :class:`ComponentError`。"""
    progress("downloading", 0, 0)
    manifest = _manifest()
    path = download(manifest, lambda done, size: progress("downloading", done, size))
    progress("installing", 0, 0)
    try:
        arguments = f"/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /ALLOWSID={sid()}"
        with _kept(path):
            if not _ready(manifest):
                raise ComponentError("mismatch")
            code = run(str(path), arguments, INSTALL_SECONDS)
    except ComponentError:
        raise
    except OSError as error:
        raise ComponentError("blocked" if blocked_code(error) is not None or not path.exists() else "failed") from error
    if code != 0:
        log.warning("远程控制组件没装上，安装包退出码 %s", code)
        raise ComponentError("failed")
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if service_pipe.running() is not None:
            try:
                path.unlink(missing_ok=True)   # 装好了，安装包不留在电脑上
            except OSError:
                log.info("远程控制的安装包删不掉，下次再删")
            return installed_version() or manifest["version"]
        time.sleep(0.5)
    # 装完服务却起不来：多半是文件被杀毒移走了
    raise ComponentError("blocked" if not (service_pipe.program_dir() / service_pipe.PROGRAM).exists() else "failed")


def uninstall(*, run=_elevated) -> None:
    program = service_pipe.program_dir() / "unins000.exe"
    if not program.exists():
        return
    if run(str(program), "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART", INSTALL_SECONDS) != 0:
        raise ComponentError("failed")
