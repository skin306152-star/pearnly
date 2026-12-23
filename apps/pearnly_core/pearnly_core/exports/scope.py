"""发起导出时这个人能看到多少，取文件时有没有变窄（D-66，12-23）：管理员取消了「看全部记录」、把人移出某家公司，之前打好的那份不再给他。

三个产品「能看谁的、哪几家公司的」都落在两样原生的东西上，所以只比这两样，各产品的导出不用各写一份：

- 角色：「看全部记录」与各岗位都是角色（只看自己的 = 角色在那张表上带 If Owner，`desk.own_records`）；
- User Permission：限定在哪几家公司。一条都没有 = 不限。

少了任何一样就算变窄。收掉的若是与这份导出无关的岗位也会拒：重新导出一次就有，不去猜哪个岗位管哪份导出。

一起记下的还有是在哪家公司导出的（:func:`made_in`）：它不参加「变窄」的比较，只给从 LINE 打开的下载地址用（`exports.link`，D-73）。
"""
import json

import frappe


def company(page=True) -> str:
    """本人此刻在哪家公司：分公司的产品在 hooks ``pearnly_export_company`` 点名一个函数；不分公司的（Cowork、DMS）没有，回空串。
    ``page=False`` 不认请求自己带的公司（页面级当前公司的请求头），给没登录就能调的下载口用。"""
    for path in frappe.get_hooks("pearnly_export_company"):
        return str(frappe.get_attr(path)(page=page) or "")
    return ""


def made_in(seen):
    """``seen``（:func:`snapshot`）是在哪家公司导出的；没记下的回 ``None``。"""
    return json.loads(seen or "{}").get("company")


def snapshot() -> str:
    """发起那一刻的 :func:`_seen` 加上公司，``{"roles": […], "only": {DocType: [值…]}, "company": 公司}`` 的文本；同样的权限、同一家公司
    写出来一样（分段导出拿它认「同一条任务」）。"""
    return json.dumps({**_seen(), "company": company()}, ensure_ascii=False, sort_keys=True)


def _seen(user=None) -> dict:
    user = user or frappe.session.user
    only = {}
    for row in frappe.get_all("User Permission", filters={"user": user}, fields=["allow", "for_value"],  # bounded: 一个人的公司限定
                              limit_page_length=0):
        only.setdefault(row.allow, set()).add(row.for_value)
    return {"roles": sorted(set(frappe.get_roles(user))), "only": {key: sorted(values) for key, values in only.items()}}


def narrowed(before, user=None) -> bool:
    """现在比发起时（:func:`snapshot`）窄了吗。没记下的（换上这一版之前发起的）按变窄算：最多一小时，重新导出一次。"""
    if not before:
        return True
    before, now = json.loads(before), _seen(user)
    if set(before["roles"]) - set(now["roles"]):
        return True
    for doctype, allowed in now["only"].items():
        had = before["only"].get(doctype)
        if not had or set(had) - set(allowed):  # 原来不限、现在限定了；或原来的某一家没了
            return True
    return False


__all__ = ["company", "made_in", "narrowed", "snapshot"]
