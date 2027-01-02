"""智能体对话页的接口（站点会话登录；读用 GET，写只收 POST）。逻辑都在 `sessions`，对话归在哪家在 `projects`。"""
import html
import json
import pathlib

import frappe
from frappe import _

from pearnly_core.assistant import files, sessions, tools
from pearnly_core.assistant import ledger as conversation_ledger  # 接口名 `ledgers` 与参数 `ledger` 不撞名
from pearnly_core.assistant import projects as filed  # 接口名 `projects` 留给下面的方法

METHODS = "/api/method/pearnly_core.assistant."


def no_traceback():
    """before_request：对话页这些接口出错时不回 Python 堆栈。Frappe 在系统设置「显示完整错误」（默认开）且请求人是系统用户时，
    把整段堆栈放进回复的 `exc`（`frappe.throw` 的拒收也一样，不只是开发模式；测试窗口第 10 轮 B 段：换公司被拒的 417 带着堆栈）。
    这里关掉（`disable_traceback`，同 pearnly_control 的成员接口）：拒收照旧只回 `_server_messages` 里的原文，堆栈仍记进错误日志。
    边界（接受，不另改配置）：进 before_request 之前就抛的错（例如 CSRF 校验失败，在 init_request 建请求对象时）照 Frappe 默认；
    只认 `/api/method/`（对话页只用这一种），`/api/v2/method/` 不在内。产品站点的系统设置 allow_error_traceback 现在每次 migrate 都关掉
    （`pearnly_core.desk.error_detail`，用户 2026-10-18），那几种照它也不带堆栈；这里仍按请求关，不依赖那项设置。"""
    request = getattr(frappe, "request", None)
    if request and (request.path or "").startswith(METHODS):
        frappe.flags.disable_traceback = True


@frappe.whitelist(methods=["GET"])
def listing(archived=0, after=None, check=None, grouped=0, group=None):
    # group：不传是 None；传空串是「最近」这一组
    return sessions.listing(archived=frappe.utils.cint(archived) == 1, after=after or None, check=check or None,
                            grouped=frappe.utils.cint(grouped) == 1, group=group)


# ledger：新建页选的本对话账套（ledger_options 列的那几本，不给照函数算）；ledger_picked：它是人点的，不是照默认摆上的（旧页面不带）
@frappe.whitelist(methods=["POST"])
def create(project=None, period=None, scope=None, ledger=None, ledger_picked=0):
    return sessions.create(project=project or None, period=period or None, scope=scope or None, ledger=ledger or None,
                           picked=frappe.utils.cint(ledger_picked) == 1)


# 新建页（还没有会话）账套行：这家这个月（该分店）的 {default, options}（只读）
@frappe.whitelist(methods=["GET"])
def ledger_options(project, period=None, scope=None, mode=None):
    return sessions.ledger_options(project, period=period or None, scope=scope or None, mode=mode or None)


# 改对话的处理月份、分店、本对话账套（ledger，右栏下拉）；project 是它现在的公司（不能换公司，见 `sessions.move`）
@frappe.whitelist(methods=["POST"])
def move(session_id, project="", period=None, scope=None, ledger=None):
    from pearnly_core.assistant.guide import run

    moved = sessions.move(session_id, project or "", period=period or None, scope=scope or None,
                          ledger_id=ledger or None)
    run.month_moved(moved["id"])  # 开着的「单据」引导跟着换月份
    return moved


# 还没挂公司的对话：用户在「选择公司」里选了一家，挂上（只能从「最近」挂一次，见 `sessions.file_first`）
@frappe.whitelist(methods=["POST"])
def file_first(session_id, project, period=None):
    from pearnly_core.assistant.guide import run

    filed = sessions.file_first(session_id, project, period=period or None)
    run.month_moved(session_id)  # 挂上公司连同月份：同上
    return filed


# 引导卡（pearnly_guide）：页面取服务端出好的卡（存在执行记录里；页面拿到的调用参数只有单据），只认本人本对话这一次调用
@frappe.whitelist(methods=["GET"])
def guide_card(session_id, tool_use_id):
    from pearnly_core.assistant import guide_tool

    _keep_reads()

    return guide_tool.stored_card(session_id, tool_use_id)


# 输入框上方的业务菜单（引导式录入第 1 期）：这个产品各模式能做的业务（只读）、记本对话业务
@frappe.whitelist(methods=["GET"])
def businesses(session_id=None, project=None):
    from pearnly_core.assistant import guided
    from pearnly_core.assistant.guide import declaration, registry

    # forms：按表单走的业务（点了开一次引导运行，`guide_start`）；其余照第 1 期（选业务、CC 说一句）。
    # labels / icons / order：菜单上的字（按本次请求的语言翻好，页面不认术语表键）、图标名、顺序，都来自产品的引导声明
    declared = registry.declared()
    labels = {}
    for guide in declared:
        found = _(guide["label_key"])
        labels[guide["id"]] = "" if found == guide["label_key"] else found
    # session_id（页面带上本对话）：按这段对话的账本种类过滤（`registry.ledger_of`，产品判）：不在声明 ledgers 里的业务不出现；
    # 新建页没有对话号，带首页选的公司（project）同样按它的账本过滤（12-02）
    # no_operator：新建页选的这家公司不能代录（账本是 MR.ERP、账套全在云端 Express，12-22）：页面切到代录时不带着它（`products.unavailable`）
    refused = {}
    if project and not session_id:
        from pearnly_core.assistant import projects
        from pearnly_core.express_operator import products

        if projects.allowed(str(project), frappe.session.user) and products.unavailable(str(project), frappe.session.user):
            refused = {"no_operator": True}
    return {**guided.offered_for(str(session_id or ""), str(project or "")), **refused,
            "forms": [guide["id"] for guide in declared if guide.get("source") == declaration.FORM],
            "labels": labels, "icons": {guide["id"]: guide["icon"] for guide in declared},
            "order": {guide["id"]: guide["order"] for guide in declared}}


def _keep_reads():
    """取卡 / 搜索选项这几个 GET 也要提交（11-30）：出卡时题目的选项函数会请电脑读一次、把读好的落库并取走请求行
    （收款未收发票 `collection.snapshot.request`，各产品同类的按需读取）。Frappe 的 GET 结束时默认整笔回滚：页面拿到新数据、
    库里却回滚，请求行一直「读好了」、快照不前进，带 wait 的卡片重取不停（train-1130 副本「转圈 60 秒」）。成功才提交
    （出错照常回滚，`frappe.app.sync_database`）；作答、确定这些写仍只收 POST，事务边界不变。"""
    frappe.local.flags.commit = True


# 按表单的引导（引导式 P0 接线，`guide.run`）：点菜单上的业务开一次、页面按 run 取卡、作答、确定、取消、搜索选项。
# 只认本人（`run` 里核会话主人、行锁抢占、版本、幂等）；读用 GET，写只收 POST
@frappe.whitelist(methods=["POST"])
def guide_start(session_id, business, doc_ids=None):
    """``doc_ids``（JSON 数组，可选）：把已有单据交进按单据的引导、从判定卡接着走（对话末尾「需要处理」框里停在未选账套的单，
    12-05；同待处理引导交单 `run.start(doc_ids, at="asking")`）。单据要本人能写、这家公司的（`documents.check_handed`）。"""
    from pearnly_core.assistant import toolrun
    from pearnly_core.assistant.guide import documents, run

    docs = documents.handed_ids(doc_ids)
    if docs is None:
        view = run.start(str(session_id or ""), str(business or ""))
    else:
        view = run.start(str(session_id or ""), str(business or ""), doc_ids=docs, at=documents.ASKING)
    toolrun.remember_lang(str(session_id or ""))  # 只点卡片、没发过话的对话也记下页面语言：晚到的通知行按它写（`notices.language`）
    return view


@frappe.whitelist(methods=["GET"])
def guide_view(run_name):
    from pearnly_core.assistant.guide import run

    _keep_reads()

    return run.view_of(str(run_name or ""))


@frappe.whitelist(methods=["POST"])
def guide_answer(run_name, answers, version=None, ledger=None):
    from pearnly_core.assistant.guide import run

    given = json.loads(answers) if isinstance(answers, str) else answers
    return run.answer(str(run_name or ""), given or {}, None if version in (None, "") else frappe.utils.cint(version), str(ledger or "") or None)


@frappe.whitelist(methods=["POST"])
def guide_peek(run_name, answers, version=0):
    """按单据的题卡上点了一道源题、还没交：按卡上的暂答取此刻该有的整张题卡（只读，`guide.run.peek`；用 POST 只因暂答可能较多，
    判定在只看开关里整笔回滚，不落任何记录）。"""
    from pearnly_core.assistant.guide import run

    given = json.loads(answers) if isinstance(answers, str) else answers
    return run.peek(str(run_name or ""), {"answers": given if isinstance(given, list) else []}, frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_reask(run_name, version):
    """直写确定后、写入时才停在要人选的那几张：这张卡原地转回出题（`guide.run.reask`）。"""
    from pearnly_core.assistant.guide import run

    return run.reask(str(run_name or ""), frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_confirm(run_name, version, seen=None):
    """``seen``：按单据的业务，页面带回复核卡上的指纹（``review.seen``），票在别处改过就不办（回 changed）；表单业务不带。"""
    from pearnly_core.assistant.guide import run

    return run.confirm(str(run_name or ""), frappe.utils.cint(version), None if seen in (None, "") else str(seen))


@frappe.whitelist(methods=["POST"])
def guide_follow(run_name, answers, version=None):
    """结果卡上的追问作答（约定 N1b，`guide.run.follow`）。"""
    from pearnly_core.assistant.guide import run

    given = json.loads(answers) if isinstance(answers, str) else answers
    return run.follow(str(run_name or ""), given or {}, None if version in (None, "") else frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_reopen(run_name, step, version):
    """复核卡 / 已定项上点某一步「改」：回到那一步重问（`guide.run.reopen`）。"""
    from pearnly_core.assistant.guide import run

    return run.reopen(str(run_name or ""), str(step or ""), frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_edit(run_name, doc_id, field, value="", version=0):
    """复核卡就地改一格（按单据：票面一格；表单：复核表一行的一格，`guide.run.edit`）。"""
    from pearnly_core.assistant.guide import run

    return run.edit(str(run_name or ""), str(doc_id or ""), str(field or ""), value, frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_cancel(run_name, reject=0):
    """结束引导卡；``reject``：卡上点「拒绝」（按单据的卡上的票这次不入账，`guide.run.cancel`）。"""
    from pearnly_core.assistant.guide import run

    return run.cancel(str(run_name or ""), bool(frappe.utils.cint(reject)))


@frappe.whitelist(methods=["POST"])
def guide_restore(run_name, version):
    """被拒绝结束的卡上点「撤回」：那几张票回到待录（`guide.run.restore`）。"""
    from pearnly_core.assistant.guide import run

    return run.restore(str(run_name or ""), frappe.utils.cint(version))


@frappe.whitelist(methods=["POST"])
def guide_reroute(run_name):
    """没点业务交的票识别完：按票面方向改投（`guide.run.reroute`，页面见到 ``reroute`` 随即调）。"""
    from pearnly_core.assistant.guide import run

    return run.reroute(str(run_name or ""))


@frappe.whitelist(methods=["GET"])
def guide_search(run_name, key, txt="", start=0, page_length=20):
    from pearnly_core.assistant.guide import run

    _keep_reads()

    return run.search(str(run_name or ""), str(key or ""), str(txt or ""), frappe.utils.cint(start),
                      frappe.utils.cint(page_length) or 20)


# 对话里的题卡（工具卡、引导卡、代录开始卡与补问卡）大列表的搜索：同 `write_precheck.api.search`，在这段对话里搜——题按本对话账套出，搜的也是
# 那一本的主档，不是票上原来的去向（D-201）。只认本人的对话；网页待处理不在对话里，照旧走那个接口
@frappe.whitelist(methods=["GET"])
def card_search(session_id, company, doc_id, search, txt="", start=0, page_length=20):
    from pearnly_core.assistant import guided
    from pearnly_core.write_precheck import api as precheck

    with guided.within(sessions.owned(session_id, allow_archived=True).session_id):
        return precheck.search(company, doc_id, search, txt, start, page_length)


@frappe.whitelist(methods=["POST"])
def business(session_id, business="", from_start=0):
    return sessions.set_business(session_id, business, from_start=frappe.utils.cint(from_start) == 1)


# 右栏账套下拉：{current, options}（本对话账套，`ledger.view`；只读）
@frappe.whitelist(methods=["GET"])
def ledgers(session_id):
    return conversation_ledger.view(session_id)


# 对话归在哪家（ADR-020，Cowork 按公司主档；产品没声明时 kind 为 None）
@frappe.whitelist(methods=["GET"])
def projects():
    return filed.listing()


@frappe.whitelist(methods=["GET"])
def get(session_id):
    return sessions.get(session_id)


@frappe.whitelist(methods=["POST"])
def rename(session_id, title):
    sessions.rename(session_id, title)


@frappe.whitelist(methods=["POST"])
def star(session_id, starred=0):
    sessions.star(session_id, frappe.utils.cint(starred) == 1)


@frappe.whitelist(methods=["POST"])
def archive(session_id):
    sessions.archive(session_id)


@frappe.whitelist(methods=["POST"])
def delete(session_id):
    sessions.delete(session_id)


@frappe.whitelist(methods=["GET"])
def events(session_id, after=None, status=0):
    return sessions.events(session_id, after=after or None, status=frappe.utils.cint(status) == 1)


@frappe.whitelist(methods=["POST"])
def notices_seen(session_id):
    sessions.notices_seen(session_id)


# 叫人判据（弹窗通知并进对话 C-4，总设计 15.2）：页面报这台设备此刻在看哪段对话、看不看得见；只记缓存，不落库
@frappe.whitelist(methods=["POST"])
def attention_seen(session_id="", visible=0, device=""):
    from pearnly_core.assistant import attention

    seen = str(visible) in ("1", "true", "True")
    if session_id:
        sessions.owned(session_id, allow_archived=True)  # 只记本人的对话：别人的、不存在的编号同其它对话接口一样拒
    return attention.seen(str(session_id or ""), seen, str(device or ""))


@frappe.whitelist(methods=["POST"])
def send(session_id, text):
    return sessions.send(session_id, text)


@frappe.whitelist(methods=["POST"])
def confirm(session_id, confirmations):
    return sessions.confirm(session_id, frappe.parse_json(confirmations))


@frappe.whitelist(methods=["POST"])
def interrupt(session_id):
    sessions.interrupt(session_id)


@frappe.whitelist(methods=["POST"])
def run_tool(session_id, tool_use_id):
    return sessions.run_tool(session_id, tool_use_id)


@frappe.whitelist(methods=["POST"])
def upload(session_id):
    return files.upload(session_id)


# 输入框里移除了还没发出的附件：代录会话的那一行「待发送」与本站留存一起删，不识别、不扣费（files.drop）
@frappe.whitelist(methods=["POST"])
def drop_upload(session_id, file_id):
    return files.drop(session_id, file_id)


@frappe.whitelist(methods=["GET"])
def session_files(session_id):
    return files.listing(session_id)


@frappe.whitelist(methods=["GET"])
def download(session_id, file_id, inline=0):
    files.download(session_id, file_id, inline=frappe.utils.cint(inline) == 1)


@frappe.whitelist(methods=["GET"])
def preview(session_id, file_id):
    return files.preview(session_id, file_id)


# PDF 的一页画成图：附件卡片缩略图、手机上的 PDF 预览（files.page_image）
@frappe.whitelist(methods=["GET"])
def page_image(session_id, file_id, page=1, size="thumb"):
    return files.page_image(session_id, file_id, page=page, size=size)


# 外壳的个人排列（侧栏手排顺序、分组和排序、会话栏卡片顺序与开合）：按人存、跨设备同步，只读写自己的（`prefs`）
@frappe.whitelist(methods=["GET"])
def layout():
    from pearnly_core.assistant import prefs

    return {"prefs": prefs.read()}


@frappe.whitelist(methods=["POST"])
def save_layout(prefs):
    from pearnly_core.assistant import prefs as layout_prefs

    return {"prefs": layout_prefs.save(prefs)}


@frappe.whitelist(methods=["GET"])
def tool_labels():
    return tools.labels()


@frappe.whitelist(methods=["GET"])
def tool_steps():
    return tools.steps()


# 后台脚本（ADR-019：安卓等手机、电脑浏览器能把 CC「安装」成应用）。浏览器只认同一站点里的脚本，网站目录又不发 .js，
# 所以由这里发出；响应头允许它管 /assistant（注册时 scope 也只给 /assistant，不碰后台 /app 等页面）。
# 内容是静态的（不含任何用户数据），不要求登录：登录过期时浏览器照样能更新它。
SERVICE_WORKER = pathlib.Path(__file__).with_name("service_worker.js")
OFFLINE_PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
    '<meta name="color-scheme" content="light dark">'
    '<meta name="theme-color" content="#fcfcfb" media="(prefers-color-scheme: light)">'
    '<meta name="theme-color" content="#151515" media="(prefers-color-scheme: dark)">'
    "<title>CC</title><style>body{margin:0;min-height:100vh;display:flex;flex-direction:column;align-items:center;"
    "justify-content:center;gap:16px;background:#fcfcfb;color:#3d3d3a;font:16px system-ui,-apple-system,sans-serif}"
    "button{padding:10px 20px;border-radius:999px;border:1px solid rgba(31,30,29,.16);background:#fff;font:inherit;color:#1a1a1a}"
    "@media (prefers-color-scheme:dark){body{background:#151515;color:#e5e3da}button{background:#30302e;color:#faf9f5;"
    "border-color:rgba(250,249,245,.2)}}</style></head><body><div>{title}</div>"
    '<button onclick="location.reload()">{retry}</button></body></html>'
)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def service_worker():
    from werkzeug.wrappers import Response

    page = OFFLINE_PAGE.replace("{title}", html.escape(_("You're offline"))).replace("{retry}", html.escape(_("Try again")))
    body = SERVICE_WORKER.read_text(encoding="utf-8").replace("__OFFLINE_PAGE__", json.dumps(page))
    return Response(body, mimetype="application/javascript",
                    headers={"Service-Worker-Allowed": "/assistant", "Cache-Control": "no-cache"})


# 手机 / 电脑浏览器的网页推送（送达通道 2，见 `push`）：对话页取公钥、认领或退掉本设备的订阅。
@frappe.whitelist(methods=["GET"])
def push_key():
    from pearnly_core.assistant import push

    return {"key": push.public_key()}


@frappe.whitelist(methods=["POST"])
def push_subscribe(endpoint, p256dh, auth):
    from pearnly_core.assistant import contracts, push

    try:
        return push.subscribe(endpoint, p256dh, auth)
    except contracts.ContractError:
        frappe.throw(_("This device cannot receive notifications."))


@frappe.whitelist(methods=["POST"])
def push_unsubscribe(endpoint):
    from pearnly_core.assistant import push

    push.unsubscribe(endpoint)

