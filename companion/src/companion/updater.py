# -*- coding: utf-8 -*-
"""小助手自动更新:拉云端 latest.json 比对版本,有新版下载安装包静默安装。

发布版本 = `https://pearnly.com/downloads/companion/latest.json`({"version","url"}),全平台一份,
与小助手连哪家租户无关(2026-09-27 起安装包放在我们自己的服务器,见本仓 `companion/README.md`)。
companion 周期拉它(带时间戳参数防缓存),版本更高则提示 + 一键装。安装包静默运行
(Inno /VERYSILENT)会关旧进程→装新→自启,无需用户手动重装。发布流水线写 latest.json。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from . import http_tls, net
from .logger import get_logger
from .version import VERSION, version_tuple

log = get_logger(__name__)

DOWNLOAD_SITE = "https://pearnly.com"
LATEST_PATH = "/downloads/companion/latest.json"   # 发布清单（cloud_link/cloud_package.py 也从这里读云端包那一项）
_LATEST_PATH = LATEST_PATH
# 「下载新版」（自动更新被 Windows 拦下时，update_block.py）：官网与网页「下载 CC 桌面版」同一个固定地址，始终是最新正式版
DOWNLOAD_PAGE = DOWNLOAD_SITE + "/downloads/companion/CC-Setup.exe"
PART = ".part"   # 还没下全的安装包
REPLACE_TRIES = 10
_FILES = threading.Lock()   # 下载与启动清理不同时动安装包文件夹


def check_update(backend_url: str, current_version: str = VERSION, timeout: float = 8.0) -> Optional[dict]:
    """有新版返 {version,url},否则 None。失败返 None(静默·不打扰用户)。"""
    if not backend_url:
        return None
    url = backend_url.rstrip("/") + _LATEST_PATH
    try:
        with net.client(timeout=timeout, follow_redirects=True, verify=http_tls.context()) as c:
            r = c.get(url, params={"t": str(int(time.time()))})  # 时间戳破 CDN 缓存,拿最新发布信息
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        log.debug("check_update failed: %s", e)
        return None
    latest = str(data.get("version") or "").strip()
    rel_url = str(data.get("url") or "").strip()
    if latest and rel_url and version_tuple(latest) > version_tuple(current_version):
        return {"version": latest, "url": rel_url}
    return None


def _update_dir() -> Path:
    from .config import UPDATE_DIR   # 延迟导入：config 一导入就建目录，服务端的约定测试只读本模块的常量

    return UPDATE_DIR


def _installer_name(version: str) -> str:
    return f"CC-Setup_{re.sub(r'[^0-9A-Za-z.-]', '_', str(version or ''))[:40] or 'new'}.exe"


def _published(client, site: str, version: str) -> Optional[tuple]:
    """发布清单里这个版本的 ``(sha256, 大小, 地址)``；清单取不到、说的是别的版本或没带就回 None（那就只按下完整没有判）。
    地址也取这一次读到的：同一个版本号可能从另一个提交重发，先前记下的地址配不上现在的校验值，会一直下、一直对不上。"""
    try:
        r = client.get(site.rstrip("/") + _LATEST_PATH, params={"t": str(int(time.time()))}, timeout=15.0)
        r.raise_for_status()
        data = r.json()
    except Exception as error:  # noqa: BLE001 — 核不了校验值不挡更新
        log.info("取安装包校验值失败：%s", type(error).__name__)
        return None
    if not isinstance(data, dict) or str(data.get("version") or "").strip() != version:
        return None
    sha256, size = str(data.get("sha256") or "").strip().lower(), data.get("size")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256) or type(size) is not int or size <= 0:
        return None
    return sha256, size, str(data.get("url") or "").strip()


def _matches(path: Path, want: tuple) -> bool:
    """盘上这份就是清单里的那一份（先比大小，再算 sha256）。"""
    try:
        if path.stat().st_size != want[1]:
            return False
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest() == want[0]


def _remove(path: Path) -> bool:
    """删一个文件；正被占用（安装程序还没退完、杀毒在扫）就留着，由调用方决定要不要再来。"""
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as error:
        log.info("删不掉 %s：%s", path.name, type(error).__name__)
        return False


def _put(part: Path, target: Path) -> None:
    """下全的改成正式名字。刚写完的文件常被杀毒软件占着，隔一秒再试几次。"""
    for left in range(REPLACE_TRIES, 0, -1):
        try:
            os.replace(part, target)
            return
        except PermissionError:
            if left == 1:
                raise
            time.sleep(1)


def download_installer(backend_url: str, rel_url: str, version: str = "", timeout: float = 180.0) -> str:
    """把新版安装包下到 ``UPDATE_DIR``，返回路径。那里只留待装的这一份：

    - 上次下好还没装的同一版（隔夜关机、没装上等下次再试），按发布清单的 sha256 核过就直接用，不重下；
    - 下之前先删别的版本；边下边写 ``.part``，下全、校验对了才改名，断网 / 校验不对当场删掉半截。
    以前每次下到临时文件夹的新文件、从不删（12-24 只增不减），老的由 ``tidy.py`` 在启动时清。"""
    with _FILES, net.client(timeout=timeout, follow_redirects=True, verify=http_tls.context()) as c:
        folder = _update_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / _installer_name(version)
        part = target.with_name(target.name + PART)
        want = _published(c, backend_url, version)
        if want is not None and _matches(target, want):
            log.info("安装包 v%s 已在本机，不重下", version)
            _clear(folder, keep=target)
            return str(target)
        if want is not None and _matches(part, want):   # 上次下全了、只差改名（被杀毒占着）
            _put(part, target)
            _clear(folder, keep=target)
            return str(target)
        _clear(folder)
        url = (want[2] if want is not None else "") or rel_url
        full = url if url.startswith("http") else backend_url.rstrip("/") + url
        whole = False
        try:
            digest, size = hashlib.sha256(), 0
            with c.stream("GET", full) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    for chunk in r.iter_bytes(chunk_size=262144):
                        f.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            if want is not None and (digest.hexdigest(), size) != want[:2]:
                raise ValueError(f"installer does not match the release manifest ({size} bytes, expected {want[1]})")
            whole = want is not None
            _put(part, target)
        except BaseException:
            if not whole:   # 核过的整份留给下次改名，不重下
                _remove(part)
            raise
    return str(target)


def _clear(folder: Path, keep: Optional[Path] = None) -> int:
    """删 ``folder`` 里我们下的安装包与半截文件（``keep`` 除外），回没删掉的个数。"""
    left = 0
    for path in folder.glob("CC-Setup_*"):
        if path != keep and path.suffix in (".exe", PART) and path.is_file():
            left += not _remove(path)
    return left


def downloading() -> bool:
    return _FILES.locked()


def clear_installed(current: str = VERSION) -> Optional[int]:
    """启动后清 ``UPDATE_DIR``：留比本机新的那一份（还没装上，等再试），其余连半截一起删。回没删掉的个数；正在下载时不动，回 None。"""
    if not _FILES.acquire(blocking=False):
        return None
    try:
        folder = _update_dir()
        if not folder.is_dir():
            return 0
        newer = [(version_tuple(path.stem.removeprefix("CC-Setup_")), path) for path in folder.glob("CC-Setup_*.exe")]
        newer = [item for item in newer if item[0] > version_tuple(current)]
        return _clear(folder, keep=max(newer)[1] if newer else None)
    finally:
        _FILES.release()


def run_installer_silent(installer_path: str) -> "subprocess.Popen":
    """静默运行安装包:Inno CloseApplications=force 会关掉当前 companion → 装新 → 自启。

    本进程随之被安装器关闭,故 detached 起,不等待;返回进程,调用方据此看安装包是否已自己退出(没装上)。
    """
    return subprocess.Popen(
        [installer_path, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )
