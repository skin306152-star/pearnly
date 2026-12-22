"""Cowork 各搜索框认哪些字段（纯声明，不依赖框架）：只在这里定义一次，各入口不自己写（12-22 S4；闸门
`scripts/check-search-fields.py` 守着）。对象与 ERP 不同，各产品自己声明、不跨产品共用（ADR-009）。"""

# 收单记录（CC 找单据）：记录号、票号、双方名称、文件名；税号另按数字比（:data:`DOCUMENT_TAX`）
DOCUMENT = ("name", "invoice_no", "seller_name", "buyer_name", "filename")
DOCUMENT_TAX = ("seller_tax", "buyer_tax", "invoice_no")
# 盘点单（引导选盘点单）：编号、标题
STOCKTAKE_TASK = ("name", "title")
# 盘点行（录入框打字找、盘点明细 `public/desk/stocktake.js`，12-12 S1）：Cowork 没有内部编码、特性
STOCKTAKE_ITEM = ("product_name", "product_code", "barcode", "category", "warehouse", "location")


def pattern(text) -> str:
    """``like`` 用的串：几个词按顺序都要有（「%甲%乙%」），每个词按字面量（``%`` ``_`` 不当通配符）。"""
    words = [word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for word in str(text or "").split()]
    return "%" + "%".join(words) + "%"


def document_filters(text):
    """打的字 → 收单记录的 ``or_filters``；没打字回 None。含 5 位以上数字的另按数字比税号与票号（横线、空格不论）。"""
    text = str(text or "").strip()
    if not text:
        return None
    found = [[field, "like", pattern(text)] for field in DOCUMENT]
    digits = "".join(ch for ch in text if ch.isdigit())
    return found + ([[field, "like", f"%{digits}%"] for field in DOCUMENT_TAX] if len(digits) >= 5 else [])
