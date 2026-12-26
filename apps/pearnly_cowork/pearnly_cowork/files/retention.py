"""没生成票的原件留 180 天，之后每天清（用户 12-26；一轮怎么跑见 `pearnly_core.originals.retention`）。

没生成票 = 没有任何识别记录指着它。下面几种没有票也**不删**：
- 有 50 ทวิ 参考记录（租户选了「不录入」）：不成票，但 ภ.ง.ด.3 / 53 草稿在读它、要对回原件；
- 识别还没落定（识别批次停在中途时看任务单，批次自己不会变成「失败」），或扣费还没结清；
- 文件夹任务还没做完的文件指着它。
连同识别批次一起删（同用户自己删票，`files.service.purge`）；任务单、用量与计费流水、文件夹收单台账留着。
"""
import frappe

from pearnly_core.originals import retention
from pearnly_cowork.files import service

# 落定了、再也不会接着识别的任务单（`pearnly_core.execution.work`；succeeded 的批次一定是 saved / not_invoice）
SETTLED_WORK = ("failed", "cancelled", "uncertain")
FINISHED_FILE = ("done", "not_invoice", "failed")  # 同 `folder_intake.workbook.FINISHED`

EXPIRED = """SELECT s.name FROM `tabCowork Source File` s
    LEFT JOIN `tabCowork OCR Batch` b ON b.source_file = s.name
    LEFT JOIN `tabPearnly OCR Work` w ON w.name = b.work_name
    WHERE s.modified < %(cutoff)s
      AND NOT EXISTS (SELECT 1 FROM `tabCowork OCR History` h WHERE h.source_file = s.name)
      AND NOT EXISTS (SELECT 1 FROM `tabCowork WHT Certificate` c WHERE c.source_file = s.name)
      AND NOT EXISTS (SELECT 1 FROM `tabCowork WHT Certificate` c WHERE c.batch = b.name)
      AND NOT EXISTS (SELECT 1 FROM `tabCowork Folder Intake File` f
                      WHERE f.source_file = s.name AND f.state NOT IN %(finished)s)
      AND (b.name IS NULL OR (b.modified < %(cutoff)s AND IFNULL(b.billing_state, '') != 'pending'
           AND (b.phase IN ('saved', 'not_invoice') OR (w.status IN %(settled)s AND w.modified < %(cutoff)s))))"""


def _expired(cutoff, name=None):
    values = {"cutoff": cutoff, "finished": FINISHED_FILE, "settled": SETTLED_WORK, "name": name}
    query = EXPIRED + (" AND s.name = %(name)s" if name else f" ORDER BY s.creation, s.name LIMIT {retention.CANDIDATES}")
    return frappe.db.sql(query, values, pluck=True)


def drop(name, cutoff) -> bool:
    """锁住这份原件（交识别、落票都先锁它）重新判一遍，仍到期才删：先存放处、再记录、提交后删磁盘文件。"""
    from pearnly_core.originals import gcs, oracle

    source = service.lock_source(name)
    if not source or not _expired(cutoff, name):
        return False
    edge, prefixes = service.stored_objects(source)
    if edge:
        oracle.delete(edge)
    for bucket, prefix in prefixes:
        gcs.delete_prefix(bucket, prefix)
    paths = service.drop_rows(source)
    if paths:
        frappe.db.after_commit.add(lambda: service._remove_paths(paths))
    return True


def sweep():
    cutoff = retention.cutoff()
    return retention.run(_expired(cutoff), lambda name: drop(name, cutoff), "Cowork expired original not deleted")
