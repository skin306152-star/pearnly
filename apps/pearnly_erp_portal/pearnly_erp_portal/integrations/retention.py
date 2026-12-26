"""没生成票的原图留 180 天，之后每天清（用户 12-26；一轮怎么跑见 `pearnly_core.originals.retention`）。识别失败、取消的当场就删
（`intake._drop`），这里清剩下的两种：

- 识别成了没提交、拒绝了没撤回的收单记录（`ready` / `rejected`）：从最后一次动静（记录的 ``modified``：识别完成、答题、编辑、点卡、
  拒绝、撤回，`intake.touch`）起满 180 天。**只删原图，记录留着**：同一份附件再交时靠它认出已识别过、不重新扣费（`intake.receive_chat`），
  撤回拒绝也靠它不重识别。记录上不留指着已删文件的编号；识别来的票仍按 ``file_hash`` 认（写账前照样核票面合计，`intake.recognized`）。
- 传了没挂到任何单上的附件、凭证（原件层的登记文件 ``ERO-….bin``）。存在本机的旧文件分不清是不是票，不动。
"""
import json

import frappe

from pearnly_core.originals import registered, retention
from pearnly_erp_portal.integrations import intake

UNRECORDED = (intake.READY, intake.REJECTED)


def _stale(cutoff):
    return frappe.get_all(intake.DOCTYPE, filters={"status": ["in", UNRECORDED], "modified": ["<", cutoff],
                                                   "source_file_name": ["is", "set"]},
                          pluck="name", order_by="modified asc, name asc", limit_page_length=retention.CANDIDATES)


def drop_images(name, cutoff) -> bool:
    """锁住这条记录重新判一遍，仍到期才删它的原图（网页多票的连同一批其余几份），清掉记录上的编号。"""
    doc = frappe.db.get_value(intake.DOCTYPE, name, ["name", "status", "modified", "source", "source_file_name", "result"],
                              as_dict=True, for_update=True)
    if not doc or doc.status not in UNRECORDED or doc.modified >= cutoff or not doc.source_file_name:
        return False
    for file in [doc.source_file_name, *intake._web_files(doc)]:
        attached = frappe.db.get_value("File", file, ["name", "attached_to_name"], as_dict=True)  # loop-query: 一次上传的几份，张数有界
        if attached and not attached.attached_to_name:
            registered.discard(file)  # loop-query: 同上
    values = {"source_file": None, "source_file_name": None}
    result = json.loads(doc.result or "{}")
    if result.pop("web_files", None):
        values["result"] = json.dumps(result, ensure_ascii=False, default=str)
    frappe.db.set_value(intake.DOCTYPE, name, values, update_modified=False)
    return True


def _loose(cutoff):
    return frappe.db.sql(f"""SELECT name FROM `tabFile` WHERE file_name LIKE 'ERO-%%.bin' AND is_private = 1
        AND IFNULL(attached_to_name, '') = '' AND modified < %s ORDER BY creation, name LIMIT {retention.CANDIDATES}""",
                         (cutoff,), pluck=True)


def _batch_files() -> set:
    """网页多票另建的记录在识别结果里记着的其余原件（不是 Link 字段，Frappe 的引用检查看不到）。"""
    rows = frappe.db.sql(f"SELECT result FROM `tab{intake.DOCTYPE}` WHERE source = %s AND result LIKE %s",
                         (intake.SOURCE_WEB, '%"web_files"%'), pluck=True)
    return {file for row in rows for file in json.loads(row).get("web_files") or []}


def drop_loose(name, cutoff, kept) -> bool:
    """锁住这个文件重新判一遍：仍没挂单、没有收单记录指着才删；单据附件、凭证（Link 字段）由 Frappe 删除时的引用检查拦。"""
    file = frappe.db.get_value("File", name, ["name", "modified", "attached_to_name"], as_dict=True, for_update=True)
    if (not file or file.attached_to_name or file.modified >= cutoff or name in kept
            or frappe.db.exists(intake.DOCTYPE, {"source_file_name": name})):
        return False
    try:
        registered.discard(name)
    except frappe.LinkExistsError:
        frappe.clear_messages()
        return False
    return True


def sweep():
    cutoff = retention.cutoff()
    gone = retention.run(_stale(cutoff), lambda name: drop_images(name, cutoff), "ERP expired intake original not deleted")
    kept = _batch_files()
    return gone + retention.run(_loose(cutoff), lambda name: drop_loose(name, cutoff, kept), "ERP expired upload not deleted")
