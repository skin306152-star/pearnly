# -*- coding: utf-8 -*-
"""安装包真装一遍（windows-latest，打包之后跑；只用标准库）。**会装、换、卸这台机器上的 CC，只在用完就扔的机器上跑。**

1. 静默安装（同自动更新的参数）：退出码 0，CC 在后台起来；
2. 有文件被占着时再装（D-328）：两种占法——别人打开着不许删、``unins000.exe`` 被系统当程序映射着（同卸载时没人点的「是否允许」框）。
   都要：安装程序自己停下（退出码不是 0）、程序文件一个不少一个不变、CC 重新在后台起来；
3. 占用放开后再装：退出码 0；
4. 卸载（同 Windows「设置 → 应用」）：程序文件清空。

用法：``python packaging/install_check.py dist/CC-Setup.exe``。不符合就打出原因，退出码 1。
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FLAGS = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]   # 同 src/companion/updater.py
ROOT = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "CC"


def running() -> bool:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq companion.exe", "/NH", "/FO", "CSV"], capture_output=True, text=True, errors="replace")
    return "companion.exe" in out.stdout


def wait(check, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return bool(check())


def tree() -> dict:
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in ROOT.rglob("*") if path.is_file() and path.name != "unins000.dat"}


def install(setup: Path, log: Path) -> int:
    return subprocess.run([str(setup), *FLAGS, f"/LOG={log}"], timeout=300).returncode


def held_open():
    """打开着不许别人删：Python 的 open 就是这样（只共享读写）。"""
    handle = open(ROOT / "_internal" / "base_library.zip", "rb")
    return handle.close


def held_as_program():
    """当程序映射着（LOAD_LIBRARY_AS_IMAGE_RESOURCE）：改名可以，替换、删除不行。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LoadLibraryExW.restype = ctypes.c_void_p
    module = kernel.LoadLibraryExW(str(ROOT / "unins000.exe"), None, 0x20)
    if not module:
        raise OSError(ctypes.get_last_error(), "cannot map unins000.exe")
    return lambda: kernel.FreeLibrary(ctypes.c_void_p(module))


def main() -> int:
    if len(sys.argv) != 2 or sys.platform != "win32":
        print("usage (Windows only): python packaging/install_check.py dist/CC-Setup.exe")
        return 2
    setup, logs = Path(sys.argv[1]).resolve(), Path(tempfile.mkdtemp(prefix="cc-install-"))

    def fail(why: str, log: Path) -> int:
        print(f"FAIL: {why}")
        if log.is_file():
            print("\n".join(log.read_text(encoding="utf-8-sig", errors="replace").splitlines()[-40:]))
        return 1

    log = logs / "first.log"
    code = install(setup, log)
    if code != 0 or not wait(running, 60):
        return fail(f"first install exited with {code}, CC running: {running()}", log)
    print(f"ok: installed {len(tree())} files and CC started in the background")

    for name, hold in (("open", held_open), ("program", held_as_program)):
        before, log = tree(), logs / f"{name}.log"
        release = hold()
        try:
            code = install(setup, log)
        finally:
            release()
        if code == 0:
            return fail(f"{name}: the installer went ahead although a file was in use", log)
        if tree() != before:
            return fail(f"{name}: the installed files changed although nothing was installed ({len(before)} -> {len(tree())})", log)
        if not wait(running, 60):
            return fail(f"{name}: CC was not started again after the installer stopped", log)
        print(f"ok: file in use ({name}): the installer stopped with {code}, kept every file and started CC again")

    log = logs / "again.log"
    code = install(setup, log)
    if code != 0 or not wait(running, 60):
        return fail(f"install after the file was released exited with {code}, CC running: {running()}", log)
    print("ok: installed once the file was released")

    log = logs / "uninstall.log"
    subprocess.run([str(ROOT / "unins000.exe"), "/SILENT", "/SUPPRESSMSGBOXES", f"/LOG={log}"], timeout=300)
    if not wait(lambda: not ROOT.exists() or not any(path.is_file() for path in ROOT.rglob("*")), 60):
        return fail(f"files left after uninstall: {sorted(tree())[:10]}", log)
    print("ok: uninstalled, no program files left")
    return 0


if __name__ == "__main__":
    sys.exit(main())
