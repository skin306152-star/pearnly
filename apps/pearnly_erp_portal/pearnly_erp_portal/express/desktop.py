"""ERP 接 CC 桌面版共用机器通道的声明实现（hooks `pearnly_cc_desktop`，ADR-025）。

- 谁能把自己的电脑连上 ERP：在职员工、有开采购或销售单的权限（CC 窗口里用 ERP 账号登录 ERP 站点时，对话页登记这台电脑）。
  电脑以登记人的身份领单；写谁的单按「在这台电脑上登录过 CC 的人」（用户 10-16「谁的活谁的电脑做」）。
- 写账有了新状态：写回 ERP 单据（`push.job_changed`）；收款记录交给 `collection.push.job_changed`。
"""
import frappe

from pearnly_erp_portal.access import guard


def allowed(user) -> bool:
    if not user or user in ("Guest", "Administrator"):
        return False
    if frappe.db.get_value("User", user, "user_type") != "System User":
        return False
    return guard.has("sales.write", user=user) or guard.has("purchase.write", user=user)


def still_wanted(view) -> bool:
    """领单前兜底（共用层 ``still_wanted``）：收款记录照旧；单据交给 `push.still_wanted`。"""
    if view.get("source_doctype") == "ERP Collection":
        return True
    from pearnly_erp_portal.express import push

    return push.still_wanted(view)


def stand_in(user, view) -> bool:
    """``user`` 能不能用自己登录 CC 的电脑替这件写（共用层 ``stand_in``，用户 11-17 定稿）：对这件所属公司有权限、签发有效
    （`push.may_write`）。收款记录按收款记录上的公司。"""
    from pearnly_erp_portal.express import push

    doctype, name = view.get("source_doctype"), view.get("source_name")
    if not doctype or not name:
        return False
    company = frappe.db.get_value(doctype, name, "company") if doctype == "ERP Collection" else push.company_of(doctype, name)
    return push.may_write(user, company)


def _note_book(view):
    """写成了（直写、代录，单据与收款同一处）：记下这家这一年写的是哪本（`target.wrote`，D-309）。作废那一件不算。"""
    if view.get("status") != "success" or not view.get("book_key") or not view.get("source_name"):
        return
    from pearnly_erp_portal.express import own_book, push, stock_entry, target

    doctype, name = view.get("source_doctype"), view["source_name"]
    if doctype == "ERP Collection":
        row = frappe.db.get_value(doctype, name, ["company", "doc_date"], as_dict=True)
        company, day = (row.company, row.doc_date) if row else ("", "")
    elif doctype in push.DIRECTIONS and not str(view.get("request_key") or "").startswith(stock_entry.VOID_REQUEST):
        day = frappe.db.get_value(doctype, name, own_book.DATES[doctype])
        company = push.company_of(doctype, name) if day else ""
    else:
        return
    target.wrote(company, view["book_key"], day)


def job_changed(view):
    if view.get("new_masters") and view.get("book_key"):
        # 电脑这一件新建的主档行（写成回执 meta.new_masters，12-05）：先并进这份账套的资料，同名 / 相似判定不等定时读回。直写只在写成时
        # 报；代录开工前建的档录没录成都留在账套里，转人工的回执也带
        from pearnly_core.transaction import conflicts
        from pearnly_erp_portal.express import facts

        try:
            facts.add_new_masters(view["book_key"], view["new_masters"])
        except Exception as error:
            # 并目录只是让判定早一点看见刚建的档，下一次定时读回本来就会带上：出什么错都只记日志，不挡这件回执本身（单据状态、单号、
            # 账套记忆照常写回）。数据库冲突照常往外交给整笔重来（`conflicts`，并目录本身不碰数据库，只防万一）
            if conflicts.is_conflict(error):
                raise
            frappe.log_error(title="ERP CC receipt new masters merge failed",
                             message=frappe.get_traceback()[-3000:])
    _note_book(view)
    if view.get("source_doctype") == "ERP Collection":
        from pearnly_erp_portal.collection import push as collection_push

        collection_push.job_changed(view)  # 收款（RE）：记回收款记录
        return
    from pearnly_erp_portal.express import push

    push.job_changed(view)
