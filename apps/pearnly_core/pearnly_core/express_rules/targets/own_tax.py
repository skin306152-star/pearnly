"""识别时的「本公司税号」取哪个（12-24，ERP 与 Cowork 共用）：公司档填了就用公司档的（与账套不一致也以它为准）；公司档空着，用账套自己上报的；
两处都没有回空，照没有税号处理。只管识别怎么认买方，不写回公司档，也不改写账时的本方税号。"""
from typing import Iterable

from pearnly_core.tax_documents.amounts import digits, valid_tax_id


def for_reading(company_tax, reported: Iterable) -> str:
    """``company_tax``：公司档原样的值；``reported``：这家公司的账套上报的税号（几本几个）。几本报得不一样的说不准是哪个，不用。"""
    if str(company_tax or "").strip():
        return str(company_tax)
    found = {tax for tax in (digits(value) for value in reported or ()) if len(tax) == 13 and tax != "0" * 13 and valid_tax_id(tax)}
    return found.pop() if len(found) == 1 else ""


__all__ = ["for_reading"]
