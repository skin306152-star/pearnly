"""LINE 识别后按行追问存货对照用到的推送侧四件事（11-06 按行选物料与库存，评估 docs/work/2026-11-06-erp-line-item-stock-choice-评估.md 第 15 节 C7）。

LINE 域不导入推送 / 单据域（`architecture-policy.json` 的 `cowork_domain_dependencies`），经钩子 ``cowork_line_items`` 取本模块
（同对账经 ``cowork_recon_known_numbers`` 取推送记录的做法）。判定、记法与复核页「要选的项」、CC 卡片是同一套：

- :func:`rows`：这张票推往的 Express 账套里定不了的行（共用写账规则 ``needed`` 里 ``kind = item`` 且 ``expense``）；多仓账套还没记过
  默认仓时末尾跟一项 ``kind = location``（同一段追问里接着问一次仓，11-08；没有要问的行就不单为仓问）；
- :func:`title`：提问开头的「对方 · 单号」；
- :func:`save`：答案记进这份账套的记忆（`service.save_choices`）；
- :func:`search`：「选已有存货」打字找（这份账套的库存品与非库存品，按编码或名称包含）。

都按当前会话用户判权限（调用方已切成绑定的这个账号）；只看的几件做完回滚（读推送目标时锁了连接）。
"""
import json

import frappe

from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.express_rules.push.new_item_negallow import QUESTION_FLAG as NO_NEGALLOW
from pearnly_cowork.history import storage
from pearnly_cowork.push.application import service


def rows(history) -> list:
    """``[{kind, subject, label, preselect}]``（``preselect``：这一行的推荐 ``__new__`` / ``__expense__`` / 空；仓库那一项另带 ``options`` ``[{code, name}]``，照账套顺序、不推荐）；不是 Express 去向、账套主档还没读到、
    判不了的回空（不问，照推送时的规则走）。"""
    doc = storage.read(history)
    if (doc.get("intake_target") or "") != "express" or not doc.get("push_connection"):
        return []
    try:
        view = service.choices_view(history, doc.push_connection, doc.get("push_account_set") or None)
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.clear_messages()
        return []
    finally:
        frappe.db.rollback()  # 判定只看不写；识别结果在发卡片前已提交
    if not isinstance(view, dict) or view.get("wait"):
        return []
    needed = view.get("needed") or []
    # 每行带推荐（``preselect``：`service._choices` 经共用分派给的，同卡片存货对照题；LINE 把推荐按钮排第一，12-04）
    # 提问重做（12-16）：没声明过账类型的行（``non_stock``，两个方向都问）；「记费用」只给进项（``expense``）；每行带票面数量单价、
    # 管多久（``scope``，按这家对方记），LINE 照摆、不预选
    found = [{"kind": "item", "subject": item["subject"], "label": str(item.get("label") or "")[:50],
              "preselect": str((item.get("preselect") or {}).get("value") or ""), "expense": bool(item.get("expense")),
              "line": _line_text((item.get("context") or {}).get("line")),
              "scope": str((item.get("context") or {}).get("scope") or ""),
              "direction": str(((item.get("context") or {}).get("doc") or {}).get("direction") or ""),
              # 「新建」建的不是库存品（销售服务行）：选了新建不追问「允许负库存」（12-19 真机 B6）
              **({NO_NEGALLOW: True} if item.get(NO_NEGALLOW) else {}),
              # 写明只记账的行：打字找时也只找非库存品（:func:`search`，12-23）
              **({choice_rules.SERVICE_ONLY: True} if item.get(choice_rules.SERVICE_ONLY) else {})}
             for item in needed if item.get("kind") == "item" and (item.get("non_stock") or item.get("expense"))]
    location = next((item for item in needed if item.get("kind") == "location"), None)
    if found and location:
        # 多仓不推荐默认仓（用户 12-04「都不推荐默认仓」）：照账套里的顺序列，不把主仓排第一
        options = location.get("options") or []
        found.append({"kind": "location", "subject": location["subject"], "label": "",
                      "options": [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")}
                                  for row in options if row.get("code")]})
    return found


def _line_text(line) -> str:
    """一行的「数量 × 单价」（票面原样的数，单价两位小数）；缺一个就不写。"""
    if not isinstance(line, dict) or not line.get("qty") or not line.get("price"):
        return ""
    try:
        price = f"{float(line['price']):,.2f}"
    except (TypeError, ValueError):
        price = str(line["price"])
    return f"{str(line['qty']).strip()} × {price}"


def title(history) -> str:
    doc = storage.read(history)
    pages = json.loads(doc.get("pages") or "[]") if isinstance(doc.get("pages"), str) else doc.get("pages") or []
    fields = next((page.get("fields") or {} for page in pages if isinstance(page, dict) and not page.get("is_copy")), {})
    party = fields.get("buyer_name") if fields.get("direction") == "sales" else fields.get("seller_name")
    return " · ".join(str(part) for part in (party, fields.get("invoice_number")) if part)


def card_head(history) -> dict:
    """卡片抬头要的几样（`line.ask` 卡片「保存」时接着问的那张，出卡时记的已不在会话里，D-116）：去向、方向、付款方式（按人定的 > 票面）。"""
    doc = storage.read(history)
    pages = json.loads(doc.get("pages") or "[]") if isinstance(doc.get("pages"), str) else doc.get("pages") or []
    fields = next((page.get("fields") or {} for page in pages if isinstance(page, dict) and not page.get("is_copy")), {})
    return {"target": str(doc.get("intake_target") or ""), "direction": str(fields.get("direction") or ""),
            "payment": str(fields.get("posting_payment_manual") or fields.get("payment_method") or "")}


def save(history, items) -> None:
    """``items`` = ``[{kind: item | location, subject, value, label}]``：记进这张票推往的账套（同复核页「要选的项」）。"""
    doc = storage.read(history)
    service.save_choices(history, doc.push_connection, doc.get("push_account_set") or None, json.dumps(items))
    frappe.db.commit()


def search(history, text, limit, line=None) -> list:
    """这份账套的存货里（只列 ``line`` 这一行能选的）编码或名称包含 ``text`` 的，最多 ``limit`` 条 ``[{code, name, similar?}]``
    （``similar``：靠容错字才对上的）。只看不写。"""
    from pearnly_cowork.connections import service as connections

    doc = storage.read(history)
    if not doc.get("push_connection"):
        return []
    try:
        loaded = connections.read_for_push(doc.push_connection, doc.workspace, doc.client, lock=True)
        found = service._express_context(doc, loaded, doc.get("push_account_set") or None)
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.clear_messages()
        return []
    finally:
        frappe.db.rollback()
    from pearnly_core.desk import text_search

    rows_ = choice_rules.items_in(found["selected"]["config"].get("reported_products"), choice_rules.ITEMS_SERVICE
                                  if (line or {}).get(choice_rules.SERVICE_ONLY) else choice_rules.ITEMS_ALL)
    matched = [{"code": str(row.get("code") or ""), "name": str(row.get("name") or "")} for row in rows_
               if isinstance(row, dict) and row.get("code")]
    rows_, similar = text_search.picked(matched, text, lambda row: (row["code"], row["name"]))
    return [{**row, "similar": True} if similar else row for row in rows_[:limit]]


__all__ = ["card_head", "rows", "save", "search", "title"]
