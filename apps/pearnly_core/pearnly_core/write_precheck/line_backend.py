"""LINE 写前判定出题器（:mod:`line_ask`）在站点上用的那一份：取卡、记答、搜索、权限、翻译都走写账前置判定现有的接口与产品钩子，
不另写判定（多产品共用）。

- ``card``：``api.card``（同 CC 引导卡的取数）；
- ``record``：``api.record(guided=True)``（同 CC 引导卡：没点过的预选不生效，按公司记住）；产品记答时 ``frappe.throw`` 的（值不合法）
  整笔回滚，回 ``{"refused": 原话}``，出题器回原因并重问这一题。不用保存点：记答会提交、判定会整笔回滚，保存点早没了（D-184）；
- ``search``：``products.search``（服务端分页，搜索类型同 ``api.SEARCH_KINDS``）；
- ``allowed``：``products.allowed``（这家公司能不能写账，同三个白名单接口的第一道）。
"""
import secrets

import frappe
from frappe import _

from pearnly_core.write_precheck import api, products


def _kept(call, *args, **kwargs) -> dict:
    frappe.db.commit()  # 调用方写过的先落库，下面回滚只退这一次的答案
    try:
        return call(*args, **kwargs)
    except frappe.ValidationError as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {"refused": str(error) or _("This option is no longer current")}


class FrappeBackend:
    def card(self, company, doc_ids) -> dict:
        return api.card(company, doc_ids)

    def record(self, company, doc_ids, answers) -> dict:
        return _kept(api.record, company, doc_ids, answers, guided=True)

    def record_setting(self, company, doc_ids, question, value) -> dict:
        """出题之后不用问了的那项账套设置，人点的照记（``api.record_setting``）；产品不收的回原话（同 :meth:`record`）。"""
        return _kept(api.record_setting, company, doc_ids, question, value)

    def search(self, company, doc_id, kind, txt, start, page_length) -> dict:
        if kind not in api.SEARCH_KINDS:
            return {"options": [], "more": False}
        return products.search(company, doc_id, kind, txt, start, page_length)

    def allowed(self, user, company) -> bool:
        return products.allowed(user, company)

    def user(self) -> str:
        return frappe.session.user

    def text(self, key) -> str:
        return _(key)

    def token(self) -> str:
        return secrets.token_hex(4)


BACKEND = FrappeBackend()

__all__ = ["BACKEND", "FrappeBackend"]
