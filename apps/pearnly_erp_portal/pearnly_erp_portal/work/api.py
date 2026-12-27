"""任务管理看板的专用 RPC：读用 GET，写用 POST；判据与写入都在 `service` / `boards`。

看板级的接口带 `board`（看板号，不给就是默认看板）；卡片、列表的接口按对象自己所在的看板核对权限。
"""
import json

import frappe
from frappe import _

from pearnly_core.transaction import conflicts
from pearnly_erp_portal.work import boards, service
from pearnly_erp_portal.work.contracts import Invalid


def _run(function, *args):
    # 输入错误按术语键翻成当前语言报给页面；并发死锁在本事务内有限重试（同盘点接口）。
    try:
        return conflicts.attempt(function, *args)  # 两种冲突都整笔重来，用尽回「请稍后重试」（B ①）
    except Invalid as error:
        # 抛出后框架会回滚本次请求。
        frappe.throw(_(error.args[0]))


def _json(value, default):
    if value in (None, ""):
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            frappe.throw(_("erp.work.error.request"))
    return value


def _flag(value):
    return str(value).lower() in ("1", "true")


# ── 读 ──

# 整块看板：缺了默认看板 / 默认三列先补上（`boards.ready_board`），所以只收 POST（GET 不提交，补建会被回滚）
@frappe.whitelist(methods=["POST"])
def board(board=None, fallback=None):
    return _run(service.board, board or None, _flag(fallback))


@frappe.whitelist(methods=["GET"])
def card(name):
    return _run(service.card, name)


@frappe.whitelist(methods=["GET"])
def archived(board=None):
    return _run(service.archived, board or None)


@frappe.whitelist(methods=["GET"])
def notifications():
    return _run(service.notifications)


# ── 卡片 ──

@frappe.whitelist(methods=["POST"])
def create(title, board_list, template=None):
    return _run(service.create, title, board_list, template or None)


@frappe.whitelist(methods=["POST"])
def update(name, modified, values):
    return _run(service.update, name, modified, _json(values, {}))


@frappe.whitelist(methods=["POST"])
def move(name, board_list, before=None, after=None):
    return _run(service.move, name, board_list, before, after)


@frappe.whitelist(methods=["POST"])
def toggle_done(name):
    return _run(service.toggle_done, name)


@frappe.whitelist(methods=["POST"])
def copy(name, title, board_list, keep=None):
    return _run(service.copy, name, title, board_list, _json(keep, []))


@frappe.whitelist(methods=["POST"])
def mirror(name, board_list):
    return _run(service.mirror, name, board_list)


@frappe.whitelist(methods=["POST"])
def move_mirror(name, board_list, before=None, after=None):
    return _run(service.move_mirror, name, board_list, before, after)


@frappe.whitelist(methods=["POST"])
def unmirror(name):
    return _run(service.unmirror, name)


@frappe.whitelist(methods=["POST"])
def archive(name):
    return _run(service.archive, name)


@frappe.whitelist(methods=["POST"])
def restore(name):
    return _run(service.restore, name)


@frappe.whitelist(methods=["POST"])
def delete(name):
    return _run(service.delete, name)


@frappe.whitelist(methods=["POST"])
def watch(name, on):
    return _run(service.watch, name, _flag(on))


@frappe.whitelist(methods=["POST"])
def comment(name, content, mentions=None):
    return _run(service.comment, name, content, _json(mentions, []))


@frappe.whitelist(methods=["POST"])
def delete_comment(activity):
    return _run(service.delete_comment, activity)


@frappe.whitelist(methods=["POST"])
def attach(name):
    files = frappe.request.files if frappe.request else None
    upload = files.get("file") if files else None

    def attach_once(name, upload):
        # 冲突整笔重来时同一个上传要从头再读（`service.attach` 读 ``upload.stream``），否则第二次读到空内容（B ① 审查）
        if upload is not None and hasattr(upload.stream, "seek"):
            upload.stream.seek(0)
        return service.attach(name, upload)
    return _run(attach_once, name, upload)


@frappe.whitelist(methods=["POST"])
def attach_link(name, url, text=None):
    return _run(service.attach_link, name, url, text)


@frappe.whitelist(methods=["POST"])
def detach(name, file):
    return _run(service.detach, name, file)


# ── 列表 ──

@frappe.whitelist(methods=["POST"])
def create_list(title, board=None):
    return _run(service.create_list, title, board or None)


@frappe.whitelist(methods=["POST"])
def update_list(name, values):
    return _run(service.update_list, name, _json(values, {}))


@frappe.whitelist(methods=["POST"])
def move_list(name, before=None, after=None):
    return _run(service.move_list, name, before, after)


@frappe.whitelist(methods=["POST"])
def copy_list(name, title):
    return _run(service.copy_list, name, title)


@frappe.whitelist(methods=["POST"])
def archive_list(name):
    return _run(service.archive_list, name)


@frappe.whitelist(methods=["POST"])
def restore_list(name):
    return _run(service.restore_list, name)


@frappe.whitelist(methods=["POST"])
def delete_list(name):
    return _run(service.delete_list, name)


@frappe.whitelist(methods=["POST"])
def sort_list(name, key):
    return _run(service.sort_list, name, key)


@frappe.whitelist(methods=["POST"])
def move_all(name, target):
    return _run(service.move_all, name, target)


@frappe.whitelist(methods=["POST"])
def archive_all(name):
    return _run(service.archive_all, name)


# ── 看板 ──

@frappe.whitelist(methods=["GET"])
def boards_list():
    return _run(boards.boards)


@frappe.whitelist(methods=["GET"])
def board_lists(board):
    return _run(boards.lists, board)


@frappe.whitelist(methods=["POST"])
def create_board(values):
    return _run(boards.create, _json(values, {}))


@frappe.whitelist(methods=["POST"])
def update_board(board, values):
    return _run(boards.update, board, _json(values, {}))


@frappe.whitelist(methods=["POST"])
def archive_board(board):
    return _run(boards.archive, board)


@frappe.whitelist(methods=["POST"])
def restore_board(board):
    return _run(boards.restore, board)


@frappe.whitelist(methods=["GET"])
def board_members(board):
    return _run(boards.members, board)


@frappe.whitelist(methods=["POST"])
def save_board_members(board, rows):
    return _run(boards.save_members, board, _json(rows, []))


# ── 全板设置与提醒 ──

@frappe.whitelist(methods=["POST"])
def save_labels(rows, board=None):
    return _run(service.save_labels, _json(rows, []), board or None)


@frappe.whitelist(methods=["POST"])
def save_fields(rows, board=None):
    return _run(service.save_fields, _json(rows, []), board or None)


@frappe.whitelist(methods=["POST"])
def read_notifications(names=None):
    return _run(service.read_notifications, _json(names, []))


@frappe.whitelist(methods=["GET"])
def rules(board=None):
    return _run(service.rules, board or None)


@frappe.whitelist(methods=["POST"])
def save_rules(rows, board=None):
    return _run(service.save_rules, _json(rows, []), board or None)


@frappe.whitelist(methods=["GET"])
def search(keyword, board=None):
    return _run(service.search, keyword, board or None)


def export_size(board=None, **chosen):
    return _run(lambda: service.export_size(board, **chosen))


def export_file(board=None, **chosen):
    return {"filename": f"{_('erp.nav.work')}-{frappe.utils.today()}.xlsx",
            "content": _run(lambda: service.export(board, **chosen))}


@frappe.whitelist(methods=["POST"])
def export(board=None, member=None, label=None, due=None):
    """下载工作簿：范围只由导出弹窗里的几格定（用户 12-27）。小的当场回文件，大的排后台、做完推送下载（``pearnly_core.exports``）。"""
    from pearnly_core.exports import cards, choices, service as exports

    args = {"board": board or None, **choices.chosen({"member": member, "label": label, "due": due}, cards.CHOICES)}
    # 文件名（带当天日期）由 `export_file` 给，排后台时取生成那一刻的。
    return exports.deliver(refuse_empty=True, count="pearnly_erp_portal.work.api.export_size", build="pearnly_erp_portal.work.api.export_file",
                           args=args, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
