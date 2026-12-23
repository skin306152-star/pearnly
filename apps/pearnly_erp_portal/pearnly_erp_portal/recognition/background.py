"""网页「上传识别」放后台跑，页面按号轮询结果（2026-10-02）。

原先 `api_recognise_sales` / `api_recognise_purchase` 在网页请求里逐页读：多页 PDF 最多 20 页、每页最多几次模型调用，单次最长
120 秒，会撞 gunicorn 的 120 秒超时（也挡在将来开 Cloudflare 代理的 100 秒前面）。现在请求只排一个任务就返回；任务在 `ocr` 队列
（ERP 识别进程，内存按识别配）以发起人的身份跑同一个 `recognise`，每读完一页写进度，读完写结果（`recognition.progress`）。
LINE 收单本来就在队列里，不经这里。
"""
import frappe
from frappe import _

from pearnly_erp_portal.recognition import policy, progress

MODULES = {"sales": "pearnly_erp_portal.sales.recognition", "purchase": "pearnly_erp_portal.purchasing.recognition"}
JOB_TIMEOUT = 3600  # 最多 128 页、24 段（`originals.rules.MAX_PDF_PAGES`，12-03 由 1800 放宽）；正常几十秒


def start(kind, token, **arguments):
    if kind not in MODULES:
        raise ValueError(kind)
    if not progress.valid(token):
        frappe.throw(_("Recognition could not start. Please try again."))
    job_id = f"erp-recognise:{frappe.session.user}:{token}"  # Frappe 再按站点加前缀（`create_job_id`）；`progress.read` 用同一个号查任务
    progress.queued(token, job_id)
    frappe.enqueue("pearnly_erp_portal.recognition.background.run", queue="ocr", timeout=JOB_TIMEOUT, job_id=job_id,
                   deduplicate=True, kind=kind, token=token, user=frappe.session.user, lang=frappe.local.lang,
                   arguments=arguments)
    return {"queued": token}


def run(kind, token, user, lang, arguments):
    from pearnly_core.execution import language as job_language

    frappe.set_user(user)
    job_language.settle(lang)
    recognise = frappe.get_attr(MODULES[kind] + ".recognise")
    try:
        result = policy.for_web(lambda: recognise(**arguments, progress=progress.reporter(token)))
        if isinstance(result, dict):
            from pearnly_erp_portal.recognition import payment

            # 付款一栏：有依据的带出，没有的标「要选」（用户 12-23）；第 2 张起的在编辑页打开时同样判（`intake.open_for_edit`）
            result.update(payment.web_fields(arguments.get("company"), kind, result))
        extras = result.pop("additional", None) if isinstance(result, dict) else None
        if extras:
            # 同一批文件里第 2 张起各落一条待提交记录（12-03 用户批「每张都录」，同 LINE / CC）；页面列出来，点开用同一个编辑页提交。
            # 另建出错跟识别出错一样整次撤回（识别费也不记），页面说识别失败、可以重试，不会只录了第一张
            from pearnly_erp_portal.integrations import intake

            result["additional_records"] = intake.keep_web(direction=kind, company=arguments.get("company"),
                                                           attachments=arguments.get("attachments"), extras=extras)
    except frappe.ValidationError as error:  # 给人看的原因（不是发票、余额不足、忙、权限…）原样转给页面
        frappe.db.rollback()
        progress.finish(token, {"state": "failed", "message": str(error) or _("Recognition failed. Please try again.")})
        return
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title=f"ERP {kind} recognition failed")
        progress.finish(token, {"state": "failed", "message": _("Recognition failed. Please try again.")})
        return
    frappe.db.commit()
    progress.finish(token, {"state": "done", "result": web_numbers(kind, result)})


# 网页表单上读不懂的数空着、必须填（主会话 11-19）：采购与销售各自的数字字段（同识别出口规整的那几项）
WEB_NUMBERS = {"purchase": (("discount_total", "rounding", "wht_amount"), ("qty", "unit_price", "discount")),
               "sales": (("header_discount",), ("qty", "unit_price", "discount"))}


def web_numbers(kind, result):
    """识别结果给网页前：读不懂的数换成空（`amounts.blank`），网页那一格空着、原生必填拦着，不显示成 0。LINE / CC 不经这里，
    它们拿原文让入账的严格校验报出来。"""
    from pearnly_core.tax_documents import amounts

    if not isinstance(result, dict) or kind not in WEB_NUMBERS:
        return result
    from pearnly_erp_portal.recognition import checks

    head, line = WEB_NUMBERS[kind]
    out = amounts.blank(result, head)
    unsure = checks.unsure_fields(kind, result)  # 识别拿不准的格（`checks.unsure_fields`）：页面框出来，一改就去掉
    if unsure:
        out["unsure_fields"] = unsure
    if isinstance(out.get("lines"), list):
        out["lines"] = [amounts.blank(row, line) if isinstance(row, dict) else row for row in out["lines"]]
    return out
