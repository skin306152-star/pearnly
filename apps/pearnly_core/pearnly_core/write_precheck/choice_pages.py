"""网页选择弹窗里的长选项（多产品共用；ERP 单据的 Express / MR.ERP 弹窗、提交前弹窗，Cowork 提交弹窗）：整张选项留在服务端，
弹窗打字时按页取（AGENTS「列表、选择、搜索先用服务端分页，不一次取全在浏览器里筛」；12-02 真机：887 件物料的下拉只画前 99 项，选不到「新建」）。

为什么不用 `api.search`：提交前弹窗的单还没存、没有单号；Cowork 弹窗按页面此刻选的连接与账套问，和票上记的可能不同；对方题还按票面
分店缩过范围。这里留的就是弹窗打开时算好、保存时也按它核对的那一份。

缓存（生产内存紧）：
- 内容存一份（键 = 本人 + 内容摘要，压缩），同样的科目表 / 物料表几题几张票共用，不各存一份；
- 每题记一个「现在用哪一份」（键 = 本人 + ``scope`` + 题）：同一张单同一题重开时内容变了，旧的那份当场删掉；
- 都只留 :data:`TTL`，用着就续期。过期、被清、换了一份都回 ``expired``，页面自己重新取一次接着搜（`choice-dialog.js` 的 ``renew``），不报错。

答的值照旧由各产品保存时按这一题能选的值核，这里只管看。
"""
import hashlib
import json
import zlib

import frappe

from pearnly_core.express_rules.push.choices import EXPENSE, NEW
from pearnly_core.write_precheck import contracts

PAGE = 20              # 一页几条（同引导卡「其他」、收款选客户、单据的对方 / 物料格）
TTL = 30 * 60
ACTIONS = (NEW, EXPENSE)  # 「新建」「记费用」不是主档里的一行：一直随题带着、排在结果末尾（12-16 各入口同一位置），不参与筛选


def _data_key(token) -> str:
    return f"pearnly:choice-rows:{frappe.session.user}:{token}"


def _slot_key(scope, item) -> str:
    named = json.dumps([str(scope), str(item.get("kind") or ""), str(item.get("subject") or "")], ensure_ascii=False)
    return f"pearnly:choice-slot:{frappe.session.user}:{hashlib.sha256(named.encode()).hexdigest()[:32]}"


def paged(needed, scope, guard) -> list:
    """弹窗的题：选项超过 ``contracts.SMALL_LIST`` 条的只带要先显示的几项（现在的值、预选、建议）与动作项，另回 ``choice_token``；
    不超过的整张照给。``scope``：这张单（重开同一张单同一题认得回旧的那份）；``guard``：取选项前再核一次权限的函数点路径
    （产品自己的判断，弹窗开着时权限被收回就取不到）。"""
    out, saved = [], set()
    for item in needed or ():
        rows = [row for row in item.get("options") or () if isinstance(row, dict)]
        if len(rows) <= contracts.SMALL_LIST:
            out.append(item)
            continue
        body = [row for row in rows if row.get("code") not in ACTIONS]
        packed = json.dumps([guard, str(item.get("kind") or ""), body], ensure_ascii=False, sort_keys=True).encode()
        token = hashlib.sha256(packed).hexdigest()[:32]
        slot = _slot_key(scope, item)
        before = frappe.cache.get_value(slot)
        if before and before != token and before not in saved:
            frappe.cache.delete_value(_data_key(before))
        if token not in saved:
            frappe.cache.set_value(_data_key(token), zlib.compress(packed), expires_in_sec=TTL)
            saved.add(token)
        frappe.cache.set_value(slot, token, expires_in_sec=TTL)
        first = [item.get("current"), (item.get("preselect") or {}).get("value"),
                 *(row.get("code") for row in rows if row.get("hint")),  # 按 Express 历史推荐、不预选的（散客记到哪个客户档，D-199）
                 *(row.get("code") for row in item.get("suggested") or () if isinstance(row, dict))]
        by_code = {str(row.get("code") or ""): row for row in body}
        shown = [by_code[code] for code in dict.fromkeys(str(code) for code in first if code) if code in by_code]
        out.append({**item, "options": shown + [row for row in rows if row.get("code") in ACTIONS], "choice_token": token})
    return out


@frappe.whitelist(methods=["POST"])
def options(token, txt="", start=0):
    """弹窗里一题的可选值，一页 :data:`PAGE` 条：``{"options": [...], "more": bool}``（不含动作项）；这份已经不在了回
    ``{"expired": True}``。怎么算对上、谁在前同引导卡与 LINE
    （`contracts.searched` / `contracts.search_order`）。"""
    key = _data_key(str(token or "")[:64])
    packed = frappe.cache.get_value(key)
    if not packed:
        return {"expired": True}
    guard, kind, rows = json.loads(zlib.decompress(packed))
    frappe.get_attr(guard)()
    frappe.cache.set_value(key, packed, expires_in_sec=TTL)
    # 「编码 · 名称」是页面上的写法：在选好的文字上改几个字再找时，点两边各自要对得上
    parts = [part for part in (" ".join(part.split()).casefold() for part in str(txt or "")[:200].split("·")) if part]
    start = max(0, frappe.utils.cint(start))
    if parts:
        for part in parts:
            rows = contracts.searched(rows, part, kind == "party")
        rows = contracts.search_order(rows, parts[0])
    return {"options": rows[start:start + PAGE], "more": len(rows) > start + PAGE}


__all__ = ["ACTIONS", "PAGE", "TTL", "options", "paged"]
