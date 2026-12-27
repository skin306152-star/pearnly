# -*- coding: utf-8 -*-
"""和被控组件的本机管道通话：一行 JSON 去、一行 JSON 回（组件 ``ServiceIpcRequest`` / ``ServiceIpcResponse``）。

管道只许系统、管理员和安装时登录的那个 Windows 用户连，后者只能用下面 ``COMMANDS`` 里的几条（自编译包里改的）。
连上先核对面是不是装在程序目录里的那个组件：别的程序抢先建一个同名管道，骗不到连接密码。"""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Optional

PIPE = r"\\.\pipe\Pearnly.RemoteHost.v1"
COMMANDS = ("get_status", "start_host", "stop_host", "regenerate_pin", "update_config")
TIMEOUT = 8.0


class PipeError(Exception):
    """组件没装、没在跑，或没有回答。"""


def program_dir() -> Path:
    return Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files") / "CC Remote Control"


def _server_image(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    pid = wintypes.ULONG()
    if not kernel32.GetNamedPipeServerProcessId(wintypes.HANDLE(handle), ctypes.byref(pid)):
        return ""
    kernel32.OpenProcess.restype = wintypes.HANDLE
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return ""
    try:
        size, buffer = wintypes.DWORD(1024), ctypes.create_unicode_buffer(1024)
        found = kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(process), 0, buffer, ctypes.byref(size))
        return buffer.value if found else ""
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(process))


def _talk(line: bytes) -> bytes:
    import msvcrt

    with open(PIPE, "r+b", buffering=0) as pipe:
        image = _server_image(msvcrt.get_osfhandle(pipe.fileno()))
        if not image or Path(image).parent != program_dir():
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
