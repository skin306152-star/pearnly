"""待录归谁（用户 12-04「同事没确认的单不进别人的待录」；主会话 12-15 定第 3 步口径）：本人上传的归本人；文件夹定时任务读进来的单
**暂不按人分**，谁的待处理 / 代录可选单里都有。

为什么定时任务的单先不收：这些单的所有者是任务负责人，而负责人会随最后保存 / 启用任务的人变（`rules.py` 保存时改
``rule_owner``），现在按人收会让办公室里原来处理这些单的人的待处理突然空掉。**解除条件**：评估第 14 节第 6 步把负责人改成
「保存时保留原负责人」上线后，去掉这里的例外，定时任务的单也只归负责人。评估见
`docs/work/2026-12-15-cowork-own-records-评估.md` 第 3.2 节，本步记录 `docs/work/2026-12-15-cowork-own-cards-step3.md`。

定时任务的单在识别记录上没有单独的标记（``request_key`` 存的是散列），只能按原件（``source_file``）对回
「Cowork Folder Intake File」的文件行（同 `push.source_rules`）。
"""

import frappe

HISTORY = "Cowork OCR History"
FILE = "Cowork Folder Intake File"
RULE = "Cowork Folder Intake Rule"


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
    rows = frappe.get_all(HISTORY, filters={"name": ["in", names]}, fields=["name", "owner", "source_file"],  # bounded: 传进来的几张
                          limit_page_length=len(names))
    mine = {row.name for row in rows if row.owner == user}
    sources = {row.source_file for row in rows if row.name not in mine and row.source_file}
    from_tasks = set(frappe.get_all(FILE, filters={"source_file": ["in", sorted(sources)]}, pluck="source_file",  # bounded: 上面那几张的原件
                                    limit_page_length=len(sources))) if sources else set()
    return mine | {row.name for row in rows if row.name not in mine and row.source_file in from_tasks}
