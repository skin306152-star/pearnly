"""写成的这一张在 MR.ERP 里实际用了哪些代码（纯函数）：对方与各行物料，新建的、本来就有的都算（12-24 D-71）。

产品据此把代码挂回自己那边随单建的档（ERP `express.push.link_party` / `link_products`，与写 Express 同一条规则）：不挂的话主档同步读回来
认不出，会另建一件同名的。取码与生成导入表同一组函数，导入时建档注入的映射（`autocreate`）已在 ``mappings`` 里。"""
from __future__ import annotations

from typing import Any, Dict, Mapping

from pearnly_core.mrerp import new_units
from pearnly_core.mrerp.push.xlsx.lookups import MRERP_CASH_CUSTOMER, _build_product_lookup, _resolve_product_code, resolve_customer_code
from pearnly_core.mrerp.push.xlsx.purchase import _supplier_code


def of(history: Mapping[str, Any], mappings: Mapping[str, Any]) -> Dict[str, Any]:
    """→ ``{"party": 代码, "items": [{"name", "code", "created"}]}``。现金客户 / 供应商是通用档，不回；配了通用销售商品的行不回
    （那不是这一件的代码）。``created``：这次按品名自动建的那个码。"""
    sales = str(history.get("direction") or "") == "sales"
    party = resolve_customer_code(history, mappings) if sales else _supplier_code(history, mappings)
    lookup, generic = _build_product_lookup(dict(mappings or {})), str((mappings or {}).get("_mrerp_generic_product") or "").strip()
    items, seen = [], set()
    for item in new_units.items_of(history):
        name = new_units.line_name(item)
        code = _resolve_product_code(name, lookup) or ""
        if name and code and code != generic and name not in seen:
            seen.add(name)
            items.append({"name": name, "code": code, "created": code == new_units.product_code(name)})
    return {"party": "" if party == MRERP_CASH_CUSTOMER else str(party or ""), "items": items}


__all__ = ["of"]
