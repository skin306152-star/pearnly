# -*- coding: utf-8 -*-
"""对话页「远程控制」（被控端）要的本机状态与动作（``tomo_bridge`` 的 ``remote_*``）。"""
from __future__ import annotations

import threading
from typing import Callable

from ..logger import get_logger
from . import component, host, line, service_pipe

log = get_logger(__name__)


class Panel:
    def __init__(self, *, parts=component, controller=None, alive=service_pipe.running, refused=service_pipe.refused, own_line=line.LINE, changed: Callable[[], None] = lambda: None) -> None:
        self._parts, self._host, self._alive, self._refused, self._line, self._changed = parts, controller or host.HOST, alive, refused, own_line, changed
        self._lock = threading.Lock()
        self._stage = {"stage": "", "done": 0, "size": 0}

    def state(self) -> dict:
        """``sites``：登记成只能远程控制、正在问着的站点；对话页拿它对站点说的，本机的密钥丢了就重新登记。``status``：off（没启用）/ downloading / installing / on / stopped（装着但服务没答话）。"""
        stage = dict(self._stage)
        if stage["stage"]:
            return {"ok": True, "status": stage["stage"], "done": stage["done"], "size": stage["size"], "active": None}
        version = self._parts.installed_version()
        # 另一个 Windows 用户装的：对这个人来说还没启用，点「启用」是把他也加进去，原来那个人不受影响
        status = "off" if not version else "on" if self._alive() is not None else "off" if self._refused() else "stopped"
        return {"ok": True, "status": status, "version": version, "update": self._parts.waiting_version() if status == "on" else "",
                "active": self._host.active(), "sites": self._line.sites()}

    def enable(self) -> dict:
        """慢（下载、等人点「是」）：由桥放后台做。"""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "code": "busy"}
        shown = [-1]

        def progress(stage: str, done: int, size: int) -> None:
            self._stage = {"stage": stage, "done": done, "size": size}
            step = done * 100 // size if size else 0
            if step != shown[0]:   # 每 1% 才让页面重取一次
                shown[0] = step
                self._changed()

        try:
            if not self._parts.media_ready():
                return {"ok": False, "code": "no_media"}
            return {"ok": True, "version": self._parts.install(progress)}
        except self._parts.ComponentError as error:
            log.info("启用远程控制没成：%s", error.code)
            return {"ok": False, "code": error.code}
        finally:
            self._stage = {"stage": "", "done": 0, "size": 0}
            self._lock.release()

    def disable(self) -> dict:
        self._host.close()
        try:
            self._parts.uninstall()
        except self._parts.ComponentError as error:
            return {"ok": False, "code": error.code}
        except OSError:
            log.exception("卸载远程控制组件失败")
            return {"ok": False, "code": "failed"}
        self._line.leave()
        return {"ok": True}

    def join(self, site: str, token: str) -> dict:
        """登录的人没有写账权限：这台电脑在站点上登记成只能远程控制，密钥从对话页交过来。"""
        return self._line.join(site, token)

    def disconnect(self) -> dict:
        self._host.refuse()
        return {"ok": True}
