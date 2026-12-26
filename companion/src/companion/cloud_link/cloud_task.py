# -*- coding: utf-8 -*-
r"""云端那份 CC 停了以后，「重新连接」时把它拉起来的那条计划任务（D-64 ③，用户 2026-12-26 同意）。

云端 CC 只在新登录时由启动文件夹的 ``CC.lnk`` 拉起；它停了而会话还在时，重连接回同一个会话，启动项不跑。所以给**连接所用的那个
Windows 账号**建一条、也只建这一条任务：

- 名字 ``Pearnly CC (<域>-<用户>)``：任务名整台主机共用，同一台主机上别的账号也可能装 CC，带账号名才不撞；说明里带 :data:`MARK`，
  名字相同而没有这个标记的不是我们的，不碰；
- 什么时候跑：本账号「远程连接到会话」；做什么：只打开启动文件夹里现有的 ``CC.lnk``（经资源管理器，任务本身随即结束，CC 不在任务的
  进程组里）。CC 已在这个会话里跑着时，多起的那份由单实例锁挡掉、自己退出；
- 普通权限、只在本人登录着时跑、不存密码，不动别的任务和系统设置。

云端 CC 起来后在后台补建（:func:`ensure`，已有就不动，主机管理员停用了也不改回来）；建不成只记日志，其余照旧。
「移除」时先删任务再删快捷方式（:func:`removal_lines`，``cloud_self.uninstall_script``）；配对失败删掉快捷方式时安装脚本也删它
（``packaging/cloud_install.ps1``，名字与标记同这里，测试核对）。
"""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from ..logger import get_logger

log = get_logger(__name__)

MARK = "pearnly-cc-cloud-task v1"
DESCRIPTION = "Opens CC when this account connects to its remote desktop session. Removed together with the connection in CC. " + MARK
TIMEOUT = 60

# 本账号那条任务的名字（$tn）、任务计划根文件夹（$tf）、已有的同名任务（$tt，没有是 $null）
FIND = (
    "$tn = 'Pearnly CC (' + [Security.Principal.WindowsIdentity]::GetCurrent().Name.Replace('\\', '-') + ')'",
    "$ts = New-Object -ComObject Schedule.Service; $ts.Connect(); $tf = $ts.GetFolder('\\')",
    "$tt = $null; try { $tt = $tf.GetTask($tn) } catch { }",
    "$tm = $tt -and ([string]$tt.Definition.RegistrationInfo.Description).Contains('" + MARK + "')",
)

CREATED, PRESENT, OTHER, NO_LINK, FAILED, NOT_INSTALLED = "created", "present", "other", "no_link", "failed", "not_installed"
UNNEEDED = "unneeded"


def creation_script(base: Path) -> str:
    """没有就建；最后一行输出 ``task=<结果>``。常量出处：微软 taskschd.h（触发 11 = 会话状态变化、状态 3 = 远程连接、动作 0 = 执行、
    登录方式 3 = 本人登录着时、权限 0 = 普通、2 = 只新建不覆盖 / 已在跑就不再起）。"""
    from .cloud_self import _link_lines

    build = "; ".join((
        "$d = $ts.NewTask(0)",
        "$d.RegistrationInfo.Description = '" + DESCRIPTION + "'",
        "$d.Principal.LogonType = 3; $d.Principal.RunLevel = 0",
        "$d.Settings.MultipleInstances = 2; $d.Settings.ExecutionTimeLimit = 'PT0S'; $d.Settings.Priority = 5",
        "$d.Settings.DisallowStartIfOnBatteries = $false; $d.Settings.StopIfGoingOnBatteries = $false",
        "$g = $d.Triggers.Create(11); $g.StateChange = 3",
        "$g.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name",
        "$a = $d.Actions.Create(0); $a.Path = Join-Path $env:SystemRoot 'explorer.exe'",
        "$a.Arguments = [string][char]34 + $p + [char]34",
        "[void]$tf.RegisterTaskDefinition($tn, $d, 2, $null, $null, 3)",
        "'task=" + CREATED + "'",
    ))
    # _link_lines：启动文件夹的 CC.lnk（$p）指向我们目录才算数
    body = "; ".join(("$mine = $false", *_link_lines(base, "$mine = $true"), *FIND,
                      "if (-not $mine) { 'task=" + NO_LINK + "' } elseif ($tm) { 'task=" + PRESENT + "' }"
                      " elseif ($tt) { 'task=" + OTHER + "' } else { " + build + " }"))
    return "try { " + body + " } catch { 'task=" + FAILED + " 0x{0:X8}' -f $_.Exception.HResult }"


def removal_lines() -> list:
    """移除小进程里删任务的几句：只删带我们标记的；删不掉就停用（快捷方式随后就没了，不能让它每次连接都去打开）。
    ``$task`` 留下「还在不在」，写进移除记录。"""
    return ["$task = '?'",
            "try { " + "; ".join((*FIND, "if ($tm) { try { $tf.DeleteTask($tn, 0) } catch { $tt.Enabled = $false } }",
                                  "$tt = $null; try { $tt = $tf.GetTask($tn) } catch { }", "$task = [bool]$tt")) + " } catch { }"]


def _run(command: list) -> str:
    flags = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW
    done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT, **flags)  # noqa: S603
    return done.stdout.decode("ascii", "replace")


def ensure(base: Optional[Path] = None, exe=None, run: Callable[[list], str] = _run) -> str:
    """装在我们目录里的那份才补建；回结果码，从不抛。建不成的主机上每次起来试一次，不重试、不提示。"""
    from . import cloud_self, own_session

    base = cloud_self.install_base() if base is None else base
    if cloud_self.installed_dir(base, exe) is None:
        return NOT_INSTALLED
    if own_session.in_app():   # CC 自己的会话每次连上主机都会拉起云端 CC：不要这条任务，之前建过的删掉，不在云端多留东西
        try:
            run(cloud_self.helper_command("; ".join(removal_lines())))
        except Exception as exc:  # noqa: BLE001 - 删不掉只是多留一条，拉起来的那份会自己退出
            log.info("云端重连拉起任务删除失败：%s", type(exc).__name__)
        log.info("云端重连拉起任务 · 结果=%s", UNNEEDED)
        return UNNEEDED
    try:
        said = [line.strip()[5:] for line in run(cloud_self.helper_command(creation_script(base))).splitlines()
                if line.strip().startswith("task=")]
        result = said[-1] if said else FAILED
    except Exception as exc:  # noqa: BLE001 - 服务商禁了 PowerShell / 任务计划、超时：照没有这条任务的样子跑
        result = f"{FAILED} {type(exc).__name__}"
    log.info("云端重连拉起任务 · 结果=%s", result)
    return result.split(" ")[0]


def ensure_later() -> threading.Thread:
    """后台补建，不挡取任务。"""
    thread = threading.Thread(target=ensure, name="cloud-connect-task", daemon=True)
    thread.start()
    return thread


__all__ = ["CREATED", "DESCRIPTION", "FAILED", "FIND", "MARK", "NOT_INSTALLED", "NO_LINK", "OTHER", "PRESENT", "creation_script",
           "ensure", "ensure_later", "removal_lines"]
