"""待录归谁（用户 12-04「同事没确认的单不进别人的待录」；主会话 12-15 定第 3 步口径）：本人上传的归本人；文件夹定时任务读进来的单
**暂不按人分**，谁的待处理 / 代录可选单里都有。

为什么定时任务的单先不收：这些单的所有者是任务负责人，而负责人会随最后保存 / 启用任务的人变（`rules.py` 保存时改
``rule_owner``），现在按人收会让办公室里原来处理这些单的人的待处理突然空掉。**解除条件**：评估第 14 节第 6 步把负责人改成
「保存时保留原负责人」上线后，去掉这里的例外，定时任务的单也只归负责人。评估见
`docs/work/2026-12-15-cowork-own-records-评估.md` 第 3.2 节，本步记录 `docs/work/2026-12-15-cowork-own-cards-step3.md`。

定时任务的单在识别记录上没有单独的标记（``request_key`` 存的是散列），只能按原件（``source_file``）对回
「Cowork Folder Intake File」的文件行（:func:`task_histories`，自动推扫描与待处理共用这一个判据）。
"""

import frappe

HISTORY = "Cowork OCR History"
FILE = "Cowork Folder Intake File"
RULE = "Cowork Folder Intake Rule"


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
    """取待录候选时按所有者先粗筛：本人 + 各定时任务的负责人（定时任务的单挂在负责人名下），细判在 :func:`keep`。"""
    user = user or frappe.session.user
    task_owners = frappe.get_all(RULE, filters={"rule_owner": ["is", "set"]}, pluck="rule_owner")  # bounded: 本租户的定时任务条数
    return list(dict.fromkeys([user, *task_owners]))


def keep(names, user=None) -> set:
    """这些识别记录里哪几张进 ``user`` 的待录：本人上传的，加上文件夹定时任务读进来的（不论负责人是谁）。只读。"""
    user = user or frappe.session.user
    names = [name for name in dict.fromkeys(names or ()) if name]
    if not names:
        return set()
    mine = set(frappe.get_all(HISTORY, filters={"name": ["in", names], "owner": user}, pluck="name",  # bounded: 传进来的几张
                              limit_page_length=len(names)))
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
