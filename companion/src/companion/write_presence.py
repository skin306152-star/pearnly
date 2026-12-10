# -*- coding: utf-8 -*-
"""写单期间照常报在线（12-10，1.12.27）。

写账线按「心跳 → 领单 → 写单」一拍一拍走，写一张单的这段时间心跳不发。大账套、慢网络上一张单可以超过 3 分钟
（BIGA 全条件实测：升级后第一张 POS 131 秒），服务端判在线的窗口是 180 秒：

- Cowork 的电脑在线（网页显示、新单派给谁，``credentials.pool_peers``）只看心跳，超过 180 秒就把正在写单的这台当离线；
- ERP 判在线看按需请求线程的报到，按需请求线程正忙一件长请求（读账本最长 900 秒）时也会停报到。

所以写单期间另起一条旁路线程，用单独的连接每 :data:`INTERVAL_S` 秒发一次与空闲时相同的「瘦身心跳」（只说账套名单没变、
带所选账套与科目映射、版本；不扫 Express、不读账套、不带目录）。服务端没给过「没变」许可（``unchanged_ok``，刚启动 / 刚配对）
就不发——那时整份上报由写账线下一拍做。MR.ERP 代录的成员（``kind == "folder"``）不经这里。绝不抛、不拖慢写单。"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Callable, Iterator, Optional

from .logger import get_logger

log = get_logger(__name__)

INTERVAL_S = 60.0


def _fields(cfg) -> dict:
    """与 ``worker._run_periodic`` 瘦身心跳同样的几项（只从配置取，不扫账套）。"""
    from . import worker
    from .payload_contract import SUPPORTED_PAYLOAD_VERSIONS, operator_targets
    from .version import VERSION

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
    return {"account_sets_unchanged": True, "method": cfg.method, "selected": selected, "mapping": mapping,
            "companion_version": VERSION, "max_payload_version": max(SUPPORTED_PAYLOAD_VERSIONS),
            "operator_targets": list(operator_targets())}


def _client(cfg):
    from .queue_client import QueueClient, QueueClientConfig

    return QueueClient(QueueClientConfig(backend_url=cfg.backend_url, bearer_token=cfg.bearer_token,
                                         companion_id=cfg.companion_id))


@contextmanager
def keep_present(cfg, state: dict, *, interval: float = INTERVAL_S,
                 factory: Optional[Callable] = None) -> Iterator[None]:
    """包住一张单的写入：期间每 ``interval`` 秒报一次在线（第一次在 ``interval`` 秒后，短单一次都不发）。"""
    if getattr(cfg, "kind", "express") == "folder" or not (state or {}).get("unchanged_ok"):
        yield
        return
    stop = threading.Event()

    def run() -> None:
        try:
            with (factory or _client)(cfg) as qc:
                while not stop.wait(interval):
                    try:
                        qc.health(**_fields(cfg))
                        log.info("[heartbeat] 写单中报在线")
                    except Exception as exc:  # noqa: BLE001 —— 报不上下一次再报，写单照常
                        log.warning("[heartbeat] 写单中报在线失败(忽略): %s", exc)
        except Exception:  # noqa: BLE001
            log.exception("[heartbeat] 写单中报在线线程出错(忽略)")

    thread = threading.Thread(target=run, name="write-presence", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)
