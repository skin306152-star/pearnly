# -*- coding: utf-8 -*-
"""和被控组件的本机管道通话：一行 JSON 去、一行 JSON 回（组件 ``ServiceIpcRequest`` / ``ServiceIpcResponse``）。

管道只许系统、管理员和安装时登录的那个 Windows 用户连，后者只能用下面 ``COMMANDS`` 里的几条（自编译包里改的）。
连上先核这条管道是不是系统或管理员建的：组件以系统账号运行，普通程序建的管道所有者只能是它自己（写成别人系统不许，
错误 1307），抢先建一个同名管道骗不到连接密码。不能去开组件的进程看程序路径：普通权限的 CC 打不开系统账号的进程（D-194）。"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Optional

PIPE = r"\\.\pipe\Pearnly.RemoteHost.v1"
PROGRAM = "CC-Remote-Control.exe"   # 组件的主程序（remote-host/apply.py 定；手机页面 lib/remote-link.ts 的锁定、重启也用它）
COMMANDS = ("get_status", "start_host", "stop_host", "regenerate_pin", "update_config")
TIMEOUT = 8.0
OWNERS = ("S-1-5-18", "S-1-5-32-544")   # 系统账号、管理员组（系统账号建的东西默认归管理员组）


class PipeError(Exception):
    """组件没装、没在跑，或没有回答。"""


def program_dir() -> Path:
    return Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files") / "CC Remote Control"


def _owner(handle: int) -> str:
    """这条管道是谁建的（所有者的 SID）；问不出来回空串。"""
    import ctypes
    from ctypes import wintypes

    advapi32, kernel32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sid, descriptor, text = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.LPWSTR()
    # SE_KERNEL_OBJECT、OWNER_SECURITY_INFORMATION
    if advapi32.GetSecurityInfo(wintypes.HANDLE(handle), 6, 1, ctypes.byref(sid), None, None, None, ctypes.byref(descriptor)):
        return ""
    try:
        if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            return ""
        found = text.value or ""
        kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return found
    finally:
        kernel32.LocalFree(descriptor)


def _talk(line: bytes) -> bytes:
    import msvcrt

    with open(PIPE, "r+b", buffering=0) as pipe:
        if _owner(msvcrt.get_osfhandle(pipe.fileno())) not in OWNERS:
            raise PipeError("unexpected pipe owner")
        pipe.write(line)
        found = b""
        while not found.endswith(b"\n"):
            piece = pipe.read(65536)
            if not piece:
                break
            found += piece
        return found


def call(cmd: str, *, timeout: float = TIMEOUT, talk=None, **values) -> dict:
    """回组件的 ``status``；不行抛 :class:`PipeError`。读管道没有自带的超时，放在旁路线程里等。"""
    if cmd not in COMMANDS:
        raise ValueError(cmd)
    if talk is None and sys.platform != "win32":
        raise PipeError("not on Windows")
    box: dict = {}

    def run() -> None:
        try:
            box["reply"] = (talk or _talk)(json.dumps({"cmd": cmd, **values}).encode("utf-8") + b"\n")
        except Exception as error:  # noqa: BLE001 — 换到调用方线程上抛
            box["error"] = error

    worker = threading.Thread(target=run, name="pearnly-remote-pipe", daemon=True)
    worker.start()
    worker.join(timeout)
    if "reply" not in box:
        raise PipeError(type(box.get("error")).__name__ if box.get("error") else "timeout")
    try:
        reply = json.loads(box["reply"].decode("utf-8-sig"))
    except ValueError as error:
        raise PipeError("bad reply") from error
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise PipeError(str((reply or {}).get("error") or "refused")[:200] if isinstance(reply, dict) else "refused")
    status = reply.get("status")
    return status if isinstance(status, dict) else {}


def refused(talk=None) -> bool:
    """组件在跑，但没给这个 Windows 用户开（这台电脑上的另一个人装的）。"""
    try:
        call("get_status", timeout=3.0, talk=talk)
    except PipeError as error:
        return str(error) == "PermissionError"
    return False


def running(talk=None) -> Optional[dict]:
    try:
        return call("get_status", timeout=3.0, talk=talk)
    except PipeError:
        return None
