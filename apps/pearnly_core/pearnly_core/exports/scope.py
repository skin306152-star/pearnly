"""发起导出时这个人能看到多少，取文件时有没有变窄（D-66，12-23）：管理员取消了「看全部记录」、把人移出某家公司，之前打好的那份不再给他。

三个产品「能看谁的、哪几家公司的」都落在两样原生的东西上，所以只比这两样，各产品的导出不用各写一份：

- 角色：「看全部记录」与各岗位都是角色（只看自己的 = 角色在那张表上带 If Owner，`desk.own_records`）；
- User Permission：限定在哪几家公司。一条都没有 = 不限。

少了任何一样就算变窄。收掉的若是与这份导出无关的岗位也会拒：重新导出一次就有，不去猜哪个岗位管哪份导出。
"""
import json

import frappe


def snapshot(user=None) -> str:
    """``{"roles": […], "only": {DocType: [值…]}}`` 的文本；同样的权限写出来一样（分段导出拿它认「同一条任务」）。"""
    user = user or frappe.session.user
    only = {}
    for row in frappe.get_all("User Permission", filters={"user": user}, fields=["allow", "for_value"],  # bounded: 一个人的公司限定
                              limit_page_length=0):
        only.setdefault(row.allow, set()).add(row.for_value)
    return json.dumps({"roles": sorted(set(frappe.get_roles(user))), "only": {key: sorted(values) for key, values in only.items()}},
                      ensure_ascii=False, sort_keys=True)


def narrowed(before, user=None) -> bool:
    """现在比发起时（:func:`snapshot`）窄了吗。没记下的（换上这一版之前发起的）按变窄算：最多一小时，重新导出一次。"""
    if not before:
        return True
    before, now = json.loads(before), json.loads(snapshot(user))
    if set(before["roles"]) - set(now["roles"]):
        return True
    for doctype, allowed in now["only"].items():
        had = before["only"].get(doctype)
        if not had or set(had) - set(allowed):  # 原来不限、现在限定了；或原来的某一家没了
            return True
    return False


__all__ = ["narrowed", "snapshot"]
