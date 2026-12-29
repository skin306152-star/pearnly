# -*- coding: utf-8 -*-
"""写前现查：载荷给了对方代码，这个码此刻还在不在账套里（12-16 主会话，账套盯守「写完马上再用」核对）。

进项 / 销项载荷带了供应商 / 客户代码时，写路直接用这个码挂单（``dbf_writer`` / ``dbf_sales``：给了码就不再按税号、名字找）。
码来自服务端的主档资料或人选过的答案；Express 里刚删掉一个没用过的对方、而服务端还没重读到时（盯守约 10–25 秒内、旧版 CC、
不在盯的账套），会写出一张挂在已不存在代码上的单（写后核对只能事后标「对方档对不上」）。这里在写账线持着账套写者锁、调写路之前
现查一次：不在就整单不写，按已有出口「对方不在账套里」回（``SUPPLIER_NOT_IN_APMAS`` / ``CUSTOMER_NOT_IN_ARMAS``，服务端停下问人）。

只看「给了码」的：没给码的写路本来就按税号 / 名字现查或新建。现金客户（``master_create.CASH_CUSTOMER``）照旧由写路认这套账自己的或建一个；
有好几个、或程序定了自动建而账套里已经有现销时不另建，也按这个出口停下问人（``master_create.cash_customer_unclear``，12-29）。
同类已有的现读核对（不在这里重复）：收款单的客户（``dbf_receipt``）、库存品（``stock_sale.StockItemNotFound`` / 库存单）、
引导录入新键的单位 / 物料组 / 现金科目（``guided.invalid_values``）、仓库（``ERR_LOCATION``）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from .logger import get_logger

log = get_logger(__name__)


def gone(payload: Dict[str, Any], account_dir, direction: str):
    """进项 / 销项载荷给的对方代码不在账套里 → 回不写的 :class:`DbfWriteResult`；在、没给、别的方向、载荷拼不出 → None（交写路照旧）。"""
    from . import master_create
    from .dbf_writer import DbfWriteResult

    try:
        if direction == "sales":
            from .dbf_sales import ERR_NEW_CUSTOMER as code_err
            from .sales_adapter import build_sales_entry

            code = str(build_sales_entry(payload).customer_code or "").strip()
            table, field, who = "ARMAS", "CUSCOD", "customer"
            if code == master_create.CASH_CUSTOMER:
                if not master_create.cash_customer_unclear(account_dir, payload):
                    return None
                log.info("which customer keeps walk-in sales is not clear in Express, not written: a person chooses")
                return DbfWriteResult(False, error_code=code_err, error="which customer keeps walk-in sales is not clear in Express, choose one")
        elif direction not in ("stock", "receipt"):  # 写账线别的方向都走进项写路（`worker._handle_dbf_task`）
            from .dbf_writer import ERR_NEW_SUPPLIER as code_err
            from .purchase_adapter import build_purchase_entry

            code = str(build_purchase_entry(payload).supplier_code or "").strip()
            table, field, who = "APMAS", "SUPCOD", "supplier"
        else:
            return None
    except Exception:  # noqa: BLE001 — 载荷拼不出交给写路按原样拒
        return None
    if not code or master_create._code_exists(Path(account_dir), table, field, code):
        return None
    log.info("%s %s is not in Express any more, not written", who, code)
    return DbfWriteResult(False, error_code=code_err, error=f"{who} {code!r} is not in Express")
