"""一次 MR.ERP 导入直写的执行（纯网络，不碰数据库）：载荷 ``{histories, mappings}`` + 账套 + 凭据 → 结论（多产品共用）。

函数体原样来自 Cowork `push/mrerp/runner.py`（2026-11-03 下沉，评估 2026-11-02 §14.6）：Cowork 的排队执行与 ERP 的导入直写
（`pearnly_erp_portal.mrerp.push`）调同一份，导入文件与发出的请求因此逐字节相同（`tests/test_mrerp_rules_golden.py`、
`tests/test_erp_mrerp_golden.py`）。记录、领取、回执、凭据都留在各产品里，只经参数交进来。
"""
from __future__ import annotations

import logging
from copy import deepcopy

from pearnly_core.mrerp.push import failure, party_tax, readback, used_codes
from pearnly_core.mrerp.push.transport import MrErpImport
from pearnly_core.mrerp.push.user_data import is_user_data_error
from pearnly_core.mrerp.push.xlsx.fmt import history_number

logger = logging.getLogger(__name__)


def execute(payload, target, secrets, system_url, today, on_sent=None):
    """一次 MR.ERP 导入（纯网络，不碰数据库）→ {status: success|failed|unknown, reason, docnum, meta, menus}。"""
    comidyear, _, seldb = str(target.get("account_set") or "").partition(":")
    importer, histories, mappings = None, [], {}
    try:
        importer = MrErpImport(system_url=system_url, username=secrets.get("username") or "",
                               password=secrets.get("password") or "", comidyear=comidyear, seldb=seldb)
        with importer:
            histories, mappings = deepcopy(payload.get("histories") or []), deepcopy(payload.get("mappings") or {})
            if on_sent is not None:
                importer.on_sent = lambda _sent: on_sent(_recheck(importer, histories, mappings))
            result = importer.upload_routed_batch(histories, mappings, today=today)
            filled = party_tax.after_import(importer, result.success[0].original, mappings,
                                            sales=str(result.success[0].doc_type).startswith("sales")) if result.success else ""
    except Exception as error:  # noqa: BLE001 — 契约：任何异常都要落到账本，不冒到队列
        if not isinstance(error, failure.KNOWN):
            logger.exception("MR.ERP push raised")
        return _exception(importer, error, histories, mappings)
    meta = {"elapsed_ms": result.elapsed_ms, "xlsx_size_bytes": result.xlsx_size_bytes}
    menus = importer.observed_menus
    masters = importer.account_defaults.observed if importer.account_defaults else {}
    if result.unknown:
        # 导入受理了、所选菜单里却查不到：可能已落库，不能当失败重推，也不能当成功。
        text = "; ".join(str(r) for r in result.unknown[0].reasons)[:500]
        return {"status": "unknown", "reason": text, "meta": meta, "menus": menus, "masters": masters, "recheck": _recheck(importer, histories, mappings)}
    if result.success:
        row = result.success[0]
        if row.already_pushed:
            meta["already_pushed"] = True
        # 进了哪类单据、哪个导入菜单：记进推送回执，CC 说得出「记成现销，进了 ใบขายเงินสด」（`application.service._entered`）
        meta.update({key: value for key, value in (("doc_type", row.doc_type), ("mrerp_menu", row.menu)) if value})
        if filled == "filled":
            meta["party_tax_filled"] = True  # 顺带把票面税号补进了对方那份档（`party_tax`）
        # 这一张在 MR.ERP 里实际用的对方与物料代码（建档时注入了 mappings）：产品挂回自己随单建的档（`used_codes`，12-24 D-71）
        try:
            meta["codes"] = used_codes.of(histories[0], mappings)
        except Exception:  # noqa: BLE001 — 单已写进去：取不到代码只是不挂，不改结论
            logger.exception("MR.ERP codes of the written document could not be read")
        # 写后核对（同 Express 的 ``meta.verify``，只记不拦）：列表金额对票面总额；两个产品照各自的「写入核不上」显示
        meta["verify"] = readback.amount_check(row.listed_amount, history_number(row.original, "total_amount"))
        return {"status": "success", "docnum": row.mrerp_bill_no, "reason": "", "meta": meta, "menus": menus,
                "masters": masters}
    failed = result.failed[0] if result.failed else None
    reasons = failed.reasons if failed else ["ERR_UNKNOWN_UPLOAD_OUTCOME"]
    text = "; ".join(str(r) for r in reasons)[:500]
    return {"status": "failed", "reason": text, "meta": {**meta, "user_data": is_user_data_error(text)},
            "menus": menus, "masters": masters}


def _recheck(importer, histories, mappings):
    """去哪里找这一张（`push.recheck`），连同它在 MR.ERP 里用的代码——找到以后照写成的办，要挂回产品自己的档。"""
    if not getattr(importer, "sent", None):
        return None
    try:
        return {**importer.sent, "codes": used_codes.of(histories[0], mappings)}
    except Exception:  # noqa: BLE001 — 取不到代码只是不挂
        return importer.sent


def _exception(importer, error, histories=(), mappings=None):
    return failure.outcome(error, sent=bool(importer and importer.import_sent), menus=importer.observed_menus if importer else None,
                         masters=importer.account_defaults.observed if importer and importer.account_defaults else None,
                         recheck=_recheck(importer, histories, mappings) if importer and importer.import_sent else None)
