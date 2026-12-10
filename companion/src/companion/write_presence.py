# -*- coding: utf-8 -*-
"""写单期间照常报在线（12-10，1.12.27）。

写账线按「心跳 → 领单 → 写单」一拍一拍走，写一张单的这段时间心跳不发。大账套、慢网络上一张单可以超过 3 分钟
（BIGA 全条件实测：升级后第一张 POS 131 秒），服务端判在线的窗口是 180 秒：

- Cowork 的电脑在线（网页显示、新单派给谁，``credentials.pool_peers``）只看心跳，超过 180 秒就把正在写单的这台当离线；
- ERP 判在线看按需请求线程的报到，按需请求线程正忙一件长请求（读账本最长 900 秒）时也会停报到。

所以写单期间另起一条旁路线程，用单独的连接每 :data:`INTERVAL_S` 秒发一次与空闲时相同的「瘦身心跳」（只说账套名单没变、
带所选账套与科目映射、版本；不扫 Express、不读账套、不带目录）。服务端没给过「没变」许可（``unchanged_ok``，刚启动 / 刚配对）
就不发——那时整份上报由写账线下一拍做。写账线只有一条，这台电脑上没暂停的每个成员（ERP / Cowork / MR.ERP）都要各报。
绝不抛、不拖慢写单。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from .logger import get_logger

log = get_logger(__name__)

INTERVAL_S = 60.0


def _fields(cfg) -> dict:
    """与空闲时同形的轻量报到（只从配置取，不扫账套）：Express 成员同 ``worker._run_periodic`` 的瘦身心跳；MR.ERP 成员同
    ``worker._operator_heartbeat``（只报版本与能代录的目标，MR.ERP 连接不带，服务端保留上次）。"""
    from . import worker
    from .payload_contract import SUPPORTED_PAYLOAD_VERSIONS, operator_targets
    from .version import VERSION

    base = {"companion_version": VERSION, "max_payload_version": max(SUPPORTED_PAYLOAD_VERSIONS),
            "operator_targets": list(operator_targets())}
    if getattr(cfg, "kind", "express") == "folder":
        return base
    root = cfg.resolved_express_root()
    own = worker._in_member_places(cfg, cfg.account_dir or "")
    selected = {
        "account_set": cfg.account_set or "",
        "account_dir": cfg.account_dir or "",
        "account_company": cfg.account_company or "",
        "account_set_row": int(cfg.account_set_row or 0),
        "express_root": root or "",
    } if own else {"account_set": "", "account_dir": "", "account_company": "", "account_set_row": 0, "express_root": ""}
    mapping = {k: (getattr(cfg, k, "") or "") for k in
               ("revenue_acc", "ar_acc", "vat_output_acc", "fallback_acc", "ap_acc", "vat_input_acc")}
    return {**base, "account_sets_unchanged": True, "method": cfg.method, "selected": selected, "mapping": mapping}


def _client(cfg):
    from .queue_client import QueueClient, QueueClientConfig

    return QueueClient(QueueClientConfig(backend_url=cfg.backend_url, bearer_token=cfg.bearer_token,
                                         companion_id=cfg.companion_id))


def _wanted(cfg, state) -> bool:
    """这个成员要不要报：Express 成员要服务端给过「没变」许可（没给过时整份上报由写账线下一拍做）；MR.ERP 成员照常报。"""
    return getattr(cfg, "kind", "express") == "folder" or bool((state or {}).get("unchanged_ok"))


@contextmanager
def keep_present(members, *, interval: float = INTERVAL_S, factory: Optional[Callable] = None) -> Iterator[None]:
    """包住一张单的写入：期间每 ``interval`` 秒给 ``members``（``[(cfg, 心跳状态), …]``：这台电脑上没暂停的各成员——写账线只有
    一条，写一个成员的单时其余成员的心跳同样停着）各报一次在线（第一次在 ``interval`` 秒后，短单一次都不发）。一张单一条线程；
    某个成员回 401（密钥被撤）就不再给它报。"""
    members = [(cfg, state) for cfg, state in members if _wanted(cfg, state)]
    if not members:
        yield
        return
    stop = threading.Event()

    def run() -> None:
        clients, dropped = {}, set()
        try:
            while not stop.wait(interval):
                for index, (cfg, _state) in enumerate(members):
                    if index in dropped or stop.is_set():
                        continue
                    try:
                        if index not in clients:
                            clients[index] = (factory or _client)(cfg)
                        clients[index].health(**_fields(cfg))
                        log.info("[heartbeat] 写单中报在线 · %s", getattr(cfg, "profile_id", ""))
                    except Exception as exc:  # noqa: BLE001 —— 报不上下一次再报，写单照常
                        if getattr(getattr(exc, "response", None), "status_code", None) == 401:
                            dropped.add(index)   # 密钥被撤：写账线下一拍的正常心跳会处理，这里不再报
                        log.warning("[heartbeat] 写单中报在线失败(忽略) · %s: %s", getattr(cfg, "profile_id", ""), exc)
        finally:
            for client in clients.values():
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass

    thread = threading.Thread(target=run, name="write-presence", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)
        if thread.is_alive():
            log.info("[heartbeat] 写单中报在线：上一次报到还没回，线程报完即停")
