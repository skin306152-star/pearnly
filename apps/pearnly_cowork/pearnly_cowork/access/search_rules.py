"""Cowork 各搜索框认哪些字段（纯声明，不依赖框架）：只在这里定义一次，各入口不自己写（12-22 S4；闸门
`scripts/check-search-fields.py` 守着）。对象与 ERP 不同，各产品自己声明、不跨产品共用（ADR-009）。"""

from pearnly_core.desk import text_search

# 收单记录（CC 找单据）：记录号、票号、双方名称、文件名；税号另按数字比（:data:`DOCUMENT_TAX`）
DOCUMENT = ("name", "invoice_no", "seller_name", "buyer_name", "filename")
DOCUMENT_TAX = ("seller_tax", "buyer_tax", "invoice_no")
# 盘点单（引导选盘点单）：编号、标题
STOCKTAKE_TASK = ("name", "title")
# 盘点行（录入框打字找、盘点明细 `public/desk/stocktake.js`，12-12 S1）：Cowork 没有内部编码、特性
STOCKTAKE_ITEM = ("product_name", "product_code", "barcode", "category", "warehouse", "location")


# 打几个词怎么算搜到：共用层一条规则（ERP、Cowork 同一份）
pattern, word_patterns = text_search.pattern, text_search.word_patterns


def sql_conditions(fields, text, prefix="") -> tuple:
    """SQL 条件 ``(按先后, 不论先后, 参数)``：第二段自带 `` OR ``，不到两个词是空串；怎么拼由调用方定。"""
    values = {"like": pattern(text)}
    ordered = " OR ".join(f"{prefix}`{field}` LIKE %(like)s" for field in fields)
    parts = []
    for at, like in enumerate(word_patterns(text)):
        values[f"like_{at}"] = like
        parts.append("(" + " OR ".join(f"{prefix}`{field}` LIKE %(like_{at})s" for field in fields) + ")")
    return ordered, " OR (" + " AND ".join(parts) + ")" if parts else "", values


def loose_document_filters(text):
    """收单记录不论先后那一步：每个词都要出现在任一列（原生嵌套条件）；不到两个词没有这一步，回 None。"""
    out = []
    for like in word_patterns(text):
        group = []
        for field in DOCUMENT:
            group += (["or"] if group else []) + [[field, "like", like]]
        out += (["and"] if out else []) + [group]
    return out or None


def document_filters(text):
    """打的字 → 收单记录的 ``or_filters``；没打字回 None。含 5 位以上数字的另按数字比税号与票号（横线、空格不论）。"""
    text = str(text or "").strip()
    if not text:
        return None
    found = [[field, "like", pattern(text)] for field in DOCUMENT]
    digits = "".join(ch for ch in text if ch.isdigit())
    return found + ([[field, "like", f"%{digits}%"] for field in DOCUMENT_TAX] if len(digits) >= 5 else [])
