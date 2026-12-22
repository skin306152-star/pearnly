"""删除识别记录。来源：旧线上 `routes/history_routes.py::history_batch_delete`（ec2e5c957e6b）。

旧版：一次最多 500 条，删本租户看得见的记录，回 `deleted` / `failed` 两个数；原件 PDF 在没有
别的记录再引用时一并删掉。

现在（用户 2026-10-08「删就删除所有记录和储存，不要给服务器带来负担」）：删就删干净 ——
  · 这张票的推送记录、推送尝试、推送通知、纠错样本一起删；
  · 原件（含识别批次、50 ทวิ 参考记录、服务器上的文件、原件桶里的原件与预览）在没有别的票再用时一起删
    （`files.service.purge`）；
  · 已放行、还在排队（``pending``，还没有电脑领走）的推送删前先撤：推送记录随票一起删，电脑不会再领到（A 线 11-13 主会话定：
    不留删除后又写进 Express 的孤儿件）；
  · 推送还没出结论的票（准备好 / CC 桌面版正在写 / 结果不明 / 持着写者锁）不删，计入 `skipped`：推送收尾要回写这张票。
扣费流水在控制面的账本里，不在这里，删票不改余额。
"""
import frappe
from frappe import _
from pearnly_cowork.access import scope
from pearnly_cowork.files import service as files
from . import storage

MAX_RECORDS = 500
# 只有本服务核过权限与推送之后才给识别记录的 `on_trash` 放行（见 DocType 控制器）。
DELETE = object()
RECORD = "Cowork Push Record"
# 推送还没出结论：收尾（成功回写、失败记原因、结果核实）都要读这张票。排队中（pending）的不算：删前随票撤掉
_IN_FLIGHT = ("prepared", "leased")


def _pushing(doc):
    # 锁住这张票的推送记录再判（领单先锁记录再判 pending，两边互斥：判成排队中的，删完之前电脑领不走）。锁行用本仓一贯的
    # 原生 SQL ``FOR UPDATE``（`companion/credentials.py` 同写法）：锁定版 Frappe 的 ``get_all`` 不收 ``for_update``（11-16 实验室：
    # 删单据抛 TypeError，`tests/test_frappe_list_kwargs.py` 拦住同类写法）
    records = frappe.db.sql("""SELECT name, status, result_unknown FROM `tabCowork Push Record`
        WHERE history=%s FOR UPDATE""", (doc.name,), as_dict=True)
    busy = any(row.status in _IN_FLIGHT or row.result_unknown for row in records) or bool(
        records and frappe.db.exists("Cowork Push Writer Lock", {"holder": ["in", [row.name for row in records]]}))
    return busy, [row.name for row in records]


def _drop_related(name, records):
    """``records``：`_pushing` 加锁读出的这张票的推送记录。不再普通 ``get_all`` 找一遍：读视图之后才建的记录普通读看不到，
    删不到就成了孤儿（11-28 B ③）。"""
    if records:
        frappe.db.delete("Cowork Push Attempt", {"push_record": ["in", records]})
        frappe.db.delete("Cowork Push Notification", {"push_record": ["in", records]})
        frappe.db.delete(RECORD, {"name": ["in", records]})
    frappe.db.delete("Cowork Push Notification", {"history": name})
    frappe.db.delete("Cowork OCR Correction", {"source_history": name})
    # CC 改单据的来源记录（`assistant.document_checks`）随单据一起删
    frappe.db.delete("Comment", {"reference_doctype": "Cowork OCR History", "reference_name": name,
                                 "subject": "pearnly.document_edit"})


def delete(records):
    scope.require("intake")
    names = storage.parse(records)
    if (not isinstance(names, list) or not 1 <= len(names) <= MAX_RECORDS
            or any(not isinstance(name, str) or not name or len(name) > 140 for name in names)):
        frappe.throw(_("Select between 1 and 500 records."))
    deleted = skipped = 0
    sources = []
    for name in dict.fromkeys(names):
        if not frappe.db.get_value(storage.DOCTYPE, name, "name", for_update=True):
            skipped += 1
            continue
        doc = frappe.get_doc(storage.DOCTYPE, name)
        scope.require_scope(doc.workspace, doc.client)
        scope.require_own(doc.owner)
        busy, pushed = _pushing(doc)
        if busy:
            skipped += 1
            continue
        if doc.source_file:
            sources.append(doc.source_file)
        _drop_related(name, pushed)
        # 不在「Deleted Document」里留备份（删就删干净，不占库）。
        frappe.delete_doc(storage.DOCTYPE, name, force=True, ignore_permissions=True, delete_permanently=True,
                          flags={"cowork_history_delete": DELETE})
        deleted += 1
    if sources:
        files.purge(list(dict.fromkeys(sources)))  # 两张票共用一份原件时只交一次
    return {"deleted": deleted, "skipped": skipped}
