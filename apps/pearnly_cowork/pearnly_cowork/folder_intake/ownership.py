"""定时任务与它读进来的单归谁（用户 12-15：员工与管理员只看自己的，勾了「看全部记录」与主账号看全部；评估
`docs/work/2026-12-15-cowork-own-records-评估.md` 第 14 节第 6 步）。

- 任务归负责人（``rule_owner``）。改任务、重新启用不换负责人（:func:`owner_after`），只有原负责人用不了了才由动手的人接。
- 任务读进来的单挂在负责人名下，列表、计数、单条都按识别记录的所有者走（`access.scope`）。
- 待处理 / 代录可选单（「待录」）只有自己的；看全部的人只是能看，同事上传的不进他的待录，定时任务读进来的进（负责人不在时有人接手）。

定时任务的单在识别记录上没有单独的标记（``request_key`` 存的是散列），只能按原件（``source_file``）对回
「Cowork Folder Intake File」的文件行（:func:`task_histories`，自动推扫描与待处理共用这一个判据）。
"""

import frappe

from pearnly_cowork.access import scope

HISTORY = "Cowork OCR History"
FILE = "Cowork Folder Intake File"
RULE = "Cowork Folder Intake Rule"


def rule_filters(user=None) -> dict:
    """列定时任务的查询要并上的条件：看全部的回空。"""
    user = user or frappe.session.user
    return {"rule_owner": user} if scope.own_only(user) else {}


def owner_after(rule) -> str:
    """存 / 重新启用任务后的负责人：保持原来那位；新任务，或原负责人跑不了了（停用、没有录入权限、不在这条连接的名单上，同到点
    运行前核的那一道 `machine.owner_ready`），才是现在动手的人。"""
    from pearnly_cowork.folder_intake import machine

    kept = rule.get("rule_owner")
    if kept and machine.owner_ready(rule):
        return kept
    if kept:
        frappe.clear_messages()  # `owner_ready` 判不过时吞了异常，提示还留着：不清会跟着保存成功的回包弹「没有权限」
    return frappe.session.user


def task_histories(names):
    """钩子 ``cowork_push_task_histories``：这几张票里出自定时任务的（原件登记在任务的文件行里）。网页上传 / LINE 的自动推扫描
    据此不碰它们（定时任务的票由 `folder_intake.push.push_one` 自己判）。只读。"""
    names = [name for name in dict.fromkeys(names or ()) if name]
    if not names:
        return set()
    rows = frappe.get_all(HISTORY, filters={"name": ["in", names]}, fields=["name", "source_file"],  # bounded: 传进来的几张
                          ignore_permissions=True, limit_page_length=len(names))
    sources = sorted({row.source_file for row in rows if row.source_file})
    if not sources:
        return set()
    known = set(frappe.get_all(FILE, filters={"source_file": ["in", sources]}, pluck="source_file",  # bounded: 上面那几张的原件
                               ignore_permissions=True, limit_page_length=0))
    return {row.name for row in rows if row.source_file in known}


def owners(user=None) -> list:
    """取待录候选时按所有者先粗筛：本人；看全部的人再加各定时任务读进来的单挂过名的人（历次负责人），细判在 :func:`keep`。"""
    user = user or frappe.session.user
    if scope.own_only(user):
        return [user]
    actors = frappe.get_all(FILE, filters={"actor": ["is", "set"]}, pluck="actor", distinct=True,  # bounded: 历次负责人，几个人
                            ignore_permissions=True, limit_page_length=0)
    return list(dict.fromkeys([user, *actors]))


def keep(names, user=None) -> set:
    """这些识别记录里哪几张进 ``user`` 的待录：本人的；看全部的人另加定时任务读进来的（不论负责人是谁）。只读。"""
    user = user or frappe.session.user
    names = [name for name in dict.fromkeys(names or ()) if name]
    if not names:
        return set()
    mine = set(frappe.get_all(HISTORY, filters={"name": ["in", names], "owner": user}, pluck="name",  # bounded: 传进来的几张
                              limit_page_length=len(names)))
    if scope.own_only(user):
        return mine
    return mine | task_histories([name for name in names if name not in mine])


def only_mine(filters, user=None) -> dict:
    """在识别记录的查询条件 ``filters``（已含公司、月份等范围）上加「进 ``user`` 待录的」：判据同 :func:`keep`，在库里筛，页、起点与
    总数都是筛过的（取回再筛会整页变空、翻页错位，12-22 复查）。任务负责人自己上传的那几张按单号排除。只读。"""
    user = user or frappe.session.user
    others = [name for name in owners(user) if name != user]
    if not others:
        return {**filters, "owner": user}
    names = frappe.get_all(HISTORY, filters={**filters, "owner": ["in", others]}, pluck="name",  # bounded: 调用方给的公司 + 月份范围
                           limit_page_length=0)
    foreign = sorted(set(names) - keep(names, user))
    return {**filters, "owner": ["in", [user, *others]], **({"name": ["not in", foreign]} if foreign else {})}
