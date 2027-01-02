"""Shared mechanics of the native reconciliation task stores.

Naming, exact replay, listing, detail and deletion are the same for the bank and
income stores; a domain service supplies its DocType names, its access module, the
task-name prefix and the field lists it exposes to callers.
"""
import hashlib

import frappe
from frappe import _

from pearnly_core.transaction import conflicts, keyed
from pearnly_cowork.reconciliation.recon_contracts import json_loads

ROW_LIMIT = 200
LIST_LIMIT = 100
MAX_BATCH_DELETE = 200


def _window(start, limit, cap):
	"""Coerce one pagination window; refuses anything the contract cannot serve."""
	try:
		return max(0, int(start)), max(1, min(int(limit), cap))
	except (TypeError, ValueError):
		frappe.throw(_("reconciliation.request_invalid"))


def _batch_names(task_ids):
	"""Validate one batch delete into the exact list of task names to remove.

	A name the caller repeated is removed once; an entry that is not a name, an
	empty batch and a batch over the cap are refused rather than silently dropped.
	"""
	if task_ids in (None, ""):
		return []
	if not isinstance(task_ids, (list, tuple)):
		frappe.throw(_("reconciliation.request_invalid"))
	if len(task_ids) > MAX_BATCH_DELETE:
		frappe.throw(_("reconciliation.request_invalid"))
	names = []
	for value in task_ids:
		if not isinstance(value, str) or not value.strip() or len(value) > 140:
			frappe.throw(_("reconciliation.request_invalid"))
		if value not in names:
			names.append(value)
	return names


class ReconTasks:
	def __init__(self, task, row, access, name_prefix, list_fields, detail_fields):
		self.task = task
		self.row = row
		self.access = access
		self.name_prefix = name_prefix
		self.list_fields = list(list_fields)
		self.detail_fields = list(detail_fields)

	def identity(self, request_id):
		"""Derive the task name and request key of one caller request id."""
		if (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 120):
			frappe.throw(_("reconciliation.request_invalid"))
		key = hashlib.sha256(
			f"{frappe.local.site}|{frappe.session.user}|{request_id}".encode()).hexdigest()
		return f"{self.name_prefix}-" + key[:40], key

	def replay(self, name, request_digest):
		"""Return the stored result when the same request already ran, else ``None``.

		The same request id with different content is a conflict, never a silent
		overwrite of an existing reconciliation.
		"""
		existing = frappe.db.get_value(self.task, name, ["request_digest", "summary_json"],
			as_dict=True)
		if not existing:
			return None
		if existing.request_digest != request_digest:
			frappe.throw(_("reconciliation.request_conflict"))
		return {"name": name, "replayed": True, "summary": json_loads(existing.summary_json)}

	def add(self, doc, persist):
		"""存下这一份，回 None。同一个请求的另一次（重发、连点）同一刻先存好了：回那一份，不报「已存在」。"""
		def change(taken):
			if not taken:
				persist(doc)
				return None
			# 别人刚提交的，普通读在这笔事务里还看不到：加锁读
			made = frappe.db.get_value(self.task, doc.record_id, ["request_digest", "summary_json", "workspace", "status"],
				as_dict=True, for_update=True)
			if not made:
				frappe.throw(_(conflicts.BUSY))
			if made.request_digest != doc.request_digest or made.workspace != doc.workspace:
				frappe.throw(_("reconciliation.request_conflict"))
			return {"name": doc.record_id, "replayed": True, "summary": json_loads(made.summary_json), "status": made.status}

		return keyed.write(change)

	def records(self, workspace, start=0, limit=50, sort_by=None, sort_order=None):
		self.access.require(workspace)
		start, limit = _window(start, limit, LIST_LIMIT)
		# 列表页点列头排序：只认本任务表自己的列表字段（固定白名单），其它一律按创建时间。
		column = sort_by if sort_by in self.list_fields and sort_by != "name" else "creation"
		order = "asc" if str(sort_order or "").lower() == "asc" else "desc"
		mine = {"workspace": workspace, **self.access.own_filters()}
		rows = frappe.get_all(self.task, filters=mine, fields=self.list_fields,
			order_by=f"{column} {order}, name desc", limit_start=start, limit_page_length=limit)
		return {"tasks": rows, "total": frappe.db.count(self.task, mine)}

	def detail(self, task_id, start=0, limit=100):
		doc = frappe.get_doc(self.task, task_id)
		self.access.require_task(doc)
		start, limit = _window(start, limit, ROW_LIMIT)
		rows = frappe.get_all(self.row, filters={"task": doc.name}, fields=["*"],
			order_by="row_index asc", limit_start=start, limit_page_length=limit)
		return {"task": {field: doc.get(field) for field in self.detail_fields},
			"summary": json_loads(doc.summary_json),
			"rows": rows, "total": frappe.db.count(self.row, {"task": doc.name})}

	def delete(self, task_id):
		doc = frappe.get_doc(self.task, task_id)
		self.access.require_task(doc)
		return self._remove(doc)

	def delete_many(self, task_ids):
		"""Remove a batch of tasks of the caller's own scope, or none of them.

		Every task is checked before anything is deleted, so a batch that names a
		task outside the caller's scope removes nothing instead of leaving a partial
		delete behind.
		"""
		names = _batch_names(task_ids)
		if not names:
			return {"deleted": 0, "rows_deleted": 0, "ids": []}
		documents = []
		for name in names:
			if not frappe.db.exists(self.task, name):
				frappe.throw(_("reconciliation.task_not_found"), frappe.DoesNotExistError)
			doc = frappe.get_doc(self.task, name)
			self.access.require_task(doc)
			documents.append(doc)
		rows_deleted = 0
		for doc in documents:
			rows_deleted += self._remove(doc)["rows_deleted"]
		return {"deleted": len(documents), "rows_deleted": rows_deleted,
			"ids": [doc.name for doc in documents]}

	def _remove(self, doc):
		removed = frappe.db.count(self.row, {"task": doc.name})
		frappe.db.delete(self.row, {"task": doc.name})
		frappe.db.delete(self.task, {"name": doc.name})
		drop_views(doc.name)
		return {"ok": True, "rows_deleted": removed}


VIEW = "Cowork Recon View"


def drop_views(task):
	"""任务删掉（删除、重跑替换）时连结果页存档一起删：存档里有整份流水和账目，不能留孤儿（独立复查 2026-10-01）。
	所有删除 / 替换路径都走 ``_remove``（销项税走 ``vat_check_service.delete_many``，也调这里）。"""
	if frappe.db.table_exists(VIEW):
		frappe.db.delete(VIEW, {"task": task})
