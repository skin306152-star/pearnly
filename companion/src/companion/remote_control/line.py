# -*- coding: utf-8 -*-
"""只能远程控制的电脑自己的一条小线（ADR-030，服务端 ``pearnly_core.remote.machine``）。

登录 CC 的人没有写账权限时，这台电脑在产品的机器通道上登记不了，就在站点上登记成「只能远程控制」。它有自己的密钥（``prc_``）、自己的
三个接口、自己的一条线程，和写账的成员（``profile_store``）完全分开：不进成员列表，不碰账套，两条机器通道都不认它的密钥。

- 只有真登记过才有这条线程；3 秒问一次有没有「开 / 关远程控制」（能写账的电脑本来就 3 秒领一次单，搭在那上面，不走这里）；
- 站点说「这台已经按正常办法登记好了」（以后有写账权限的人登录过）、或密钥不认了：删掉密钥、线程结束；
- 密钥用当前 Windows 用户加密后存本机。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable, Optional

from .. import config, http_tls, net
from ..logger import get_logger
from ..request_contract import RequestFailed
from ..version import VERSION

log = get_logger(__name__)

HEADER = "X-Pearnly-Remote"
TOKEN_PREFIX = "prc_"
PATH = "/api/method/pearnly_core.remote.machine."
ASK_SECONDS = 3.0
WAIT_MAX_SECONDS = 300.0   # 连不上站点时越问越慢，到这么久为止


class Gone(Exception):
    """站点不认这把密钥了（作废、转正、站点关了这个功能）。"""


def _protector():
    from ..token_protector import WindowsCurrentUserProtector

    return WindowsCurrentUserProtector()


class Store:
    """``remote_link.json``：站点地址 + 加密后的密钥。"""

    def __init__(self, path: Optional[Path] = None, protector: Callable = _protector) -> None:
        self.path, self._protector = path or config.APPDATA_DIR / "remote_link.json", protector

    def load(self) -> Optional[tuple]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return str(data["site"]), self._protector().unprotect(data["token"])
        except FileNotFoundError:
            return None
        except Exception:
            log.exception("读不出远程控制的本机登记，当没有")
            return None

    def save(self, site: str, token: str) -> None:
        self.path.write_text(json.dumps({"site": site, "token": self._protector().protect(token)}), encoding="utf-8")

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


class Site:
    """和站点说话：一条连接一直用，不每 3 秒重新握手。"""

    def __init__(self, site: str, token: str) -> None:
        self._client = net.client(base_url=site, headers={HEADER: token}, timeout=15.0, verify=http_tls.context(), limits=http_tls.limits())

    def __call__(self, method: str, body: dict) -> dict:
        response = self._client.post(PATH + method, json=body)
        if response.status_code in (401, 403, 404):
            raise Gone(str(response.status_code))
        response.raise_for_status()
        found = response.json().get("message")
        return found if isinstance(found, dict) else {}

    def close(self) -> None:
        self._client.close()


class Line:
    def __init__(self, *, handle: Callable, store: Optional[Store] = None, connect: Callable = Site) -> None:
        self._handle, self._store, self._connect = handle, store or Store(), connect
        self._lock = threading.Lock()
        self._stop: Optional[threading.Event] = None   # 正在跑的那条线程的停止标记

    def start(self) -> bool:
        """本机登记过就起线程；CC 启动时、刚登记完时叫。已经在跑的换成新的（密钥换过）。"""
        found = self._store.load()
        with self._lock:
            if self._stop is not None:
                self._stop.set()
                self._stop = None
            if not found:
                return False
            self._stop = stop = threading.Event()
        threading.Thread(target=self.run, args=(*found, stop), name="pearnly-remote-line", daemon=True).start()
        return True

    def join(self, site: str, token: str) -> dict:
        """对话页刚在站点上登记好，把密钥交过来。"""
        if not token.startswith(TOKEN_PREFIX) or not site.startswith(("https://", "http://")):
            return {"ok": False}
        self._store.save(site.rstrip("/"), token)
        return {"ok": self.start()}

    def leave(self) -> None:
        """停用远程控制：告诉站点作废密钥（告诉不了也照样删本机的，那把密钥没人有了）。"""
        found = self._store.load()
        self.stop()
        self._store.clear()
        if found:
            try:
                site = self._connect(*found)
                try:
                    site("leave", {})
                finally:
                    site.close()
            except Exception as error:
                log.info("没能告诉站点停用远程控制：%r", error)

    def stop(self) -> None:
        with self._lock:
            if self._stop is not None:
                self._stop.set()
                self._stop = None

    def run(self, site: str, token: str, stop: threading.Event) -> None:
        said = self._connect(site, token)
        try:
            self._loop(said, stop)
        finally:
            said.close()

    def _loop(self, site: Callable, stop: threading.Event) -> None:
        failed = 0
        while not stop.is_set():
            try:
                again = self.ask(site)
                failed = 0
            except Gone as gone:
                log.info("远程控制的本机登记不用了：%s", gone)
                if not stop.is_set():   # 被换成新密钥的那条线程不删新的
                    self._store.clear()
                return
            except Exception as error:
                failed += 1
                if failed == 1:
                    log.info("问不到远程控制的请求，慢慢再试：%r", error)
                again = False
            if not again:
                stop.wait(min(WAIT_MAX_SECONDS, ASK_SECONDS * 2 ** min(failed, 7)))

    def ask(self, site: Callable) -> bool:
        """问一次，有就做；做了一件回 True（马上再问一次）。"""
        said = site("next", {"version": VERSION})
        if said.get("leave"):
            raise Gone("registered properly")
        request = said.get("request")
        if not isinstance(request, dict) or not isinstance(request.get("params"), dict):
            return False
        try:
            content, code = self._handle(None, request["params"]).content.decode("ascii"), ""
        except RequestFailed as error:
            content, code = "", error.code
        except Exception:
            log.exception("远程控制请求处理失败")
            content, code = "", "failed"
        site("complete", {"request": request.get("id"), "content": content, "code": code})
        return True


def _host_handle(cfg, params):
    from .host import HOST

    return HOST.handle(cfg, params)


LINE = Line(handle=_host_handle)
