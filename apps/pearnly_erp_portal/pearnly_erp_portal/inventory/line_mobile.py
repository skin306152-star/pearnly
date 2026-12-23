"""手机端盘点（LINE 里打开的那一页）：一次扫码/一次点数 = 一条记录，与桌面端同一批接口。

身份走**一次性票据**，照 DMS 编辑器那条链（`pearnly_dms/editor/browser_ticket.py`）：

1. LINE 内：LIFF 的 `id_token` 经 LINE 验签 → 找到这个 LINE 用户名下**生效的 ERP 绑定**；
2. 本站点已登录账号（回落，给本机验收用）：账号名下有生效绑定就用他自己那条（不放宽任何权限）；

拿到票据之后，每个请求把票据带上，服务端据此把请求认成那个人（`frappe.set_user`），
后面的权限、岗位、盘点口径与桌面端**完全同一条路**。票据不是登录态：它只能调下面这几个
接口，进不了 Desk。
"""

import secrets
import time

import frappe
from frappe import _
from pearnly_core.execution import state as pearnly_state

from pearnly_core import line
from pearnly_core.desk import scan_codes
from pearnly_erp_portal.inventory import count as counts
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies

BINDING = "Pearnly LINE Binding"
PREFIX = "pearnly:erp:stocktake-ticket:"
# 停下 30 分钟没动才失效：一次盘点常要几小时，原来从打开算起，数到一半保存报「请从 LINE 打开」、那一笔没记上（12-22）。
# 每次请求续期（`as_ticket_user`），每次都重新核绑定与账号，解绑、停用立刻失效。
TTL_SECONDS = 30 * 60
# 从打开算起最长一个工作日：地址或票据外流时不能靠一直请求永远有效。过了从 LINE 重新打开。
LIFE_SECONDS = 12 * 3600
NOT_BOUND = "This LINE account is not bound to an ERP user"
AUTH_REQUIRED = "Open this page from LINE, or sign in to the site first"


class Unreachable(frappe.ValidationError):
    """503：LINE 这会儿核不了身份，稍后再试。"""

    http_status_code = 503


def _key(ticket: str) -> str:
    return f"{PREFIX}{ticket}"


def binding_user(line_user_id: str) -> str:
    """这个 LINE 用户名下生效的 ERP 账号；没有就空串。"""
    if not line_user_id:
        return ""
    return frappe.db.get_value(BINDING, {"line_user_id": line_user_id, "status": "active"},
                               "user") or ""


def session_binding() -> tuple:
    """本站点已登录账号自己的那条绑定（回落路径）。"""
    user = frappe.session.user
    if not user or user == "Guest":
        return "", ""
    row = frappe.db.get_value(BINDING, {"user": user, "status": "active"}, "line_user_id")
    return (row or "", user if row else "")


def issue(line_user_id: str, user: str) -> str:
    ticket = secrets.token_urlsafe(24)
    _keep(ticket, {"line_user_id": line_user_id, "user": user, "until": int(time.time()) + LIFE_SECONDS})
    return ticket


def _keep(ticket: str, payload: dict) -> None:
    left = min(TTL_SECONDS, int(payload.get("until") or 0) - int(time.time()))
    if left > 0:
        pearnly_state.store().set_value(_key(ticket), payload, expires_in_sec=left)


def resolve(ticket: str) -> dict:
    if not ticket:
        return {}
    return pearnly_state.store().get_value(_key(ticket)) or {}


def _header(name: str) -> str:
    """请求头里的票据（浏览器用 header 带，脚本/队列里没有 request 对象）。"""
    try:
        return frappe.get_request_header(name) or ""
    except RuntimeError:
        return ""


def as_ticket_user(ticket=None) -> str:
    """把这次请求认成票据上那个人。认不出来就拒（不返回空）。

    票据首选接口参数；只在参数没给时才看请求头（`ticket` 是签名里的具名参数，
    进了函数就从 `**kwargs` 里消失了 —— 只看 `kwargs` 会永远拿不到它）。
    """
    ticket = str(ticket or _header("X-Stocktake-Line") or "")
    payload = resolve(ticket)
    user = payload.get("user") or ""
    if not user or not frappe.db.exists("User", {"name": user, "enabled": 1}):
        frappe.throw(_(AUTH_REQUIRED), frappe.AuthenticationError)
    # 绑定还在不在：解绑之后票据立刻失效（票据本身不缓存权限）。
    if binding_user(payload.get("line_user_id") or "") != user:
        frappe.throw(_(NOT_BOUND), frappe.PermissionError)
    _keep(ticket, payload)
    if frappe.session.user != user:
        # 同一个浏览器里网页登录着、又打开了手机盘点页时，这些接口带着网页的登录会话进来：只这一次请求当票据上的人，
        # 换一个新的会话对象、不写回网页的登录会话。`frappe.set_user` 是就地改会话，请求结束框架会把改过的会话写回缓存，
        # 网页登录就成了未登录（10-24 验收）。同 `pearnly_core.cc_desktop.http_auth`。
        frappe.local.session = frappe._dict(user="Guest", sid="Guest", data=frappe._dict())
        frappe.local.session_obj = None
        frappe.set_user(user)
    return user


@frappe.whitelist(allow_guest=True)
def api_line_stocktake_config():
    """页面开局要的两样东西：本站的 LIFF id（没有就空）与 csrf 令牌。"""
    return {"liff_id": line.liff_id(), "csrf_token": frappe.sessions.get_csrf_token()}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def api_line_stocktake_auth(id_token=None, **kwargs):
    """LIFF 身份换票据。没有 id_token 时回落到"本站点已登录账号自己的绑定"。"""
    line_user_id = ""
    user = ""
    if id_token:
        try:
            claims = line.verify_id_token(str(id_token))
        except line.LineUnreachable:
            frappe.throw(_("LINE could not be reached; please try again"), Unreachable)
        line_user_id = str((claims or {}).get("sub") or "")
        if not line_user_id:
            # 令牌验不过（登录过期）不是"没绑定"：回 401，页面重新登录一次
            frappe.throw(_(AUTH_REQUIRED), frappe.AuthenticationError)
        user = binding_user(line_user_id)
        if not user:
            frappe.throw(_(NOT_BOUND), frappe.PermissionError)
    else:
        line_user_id, user = session_binding()
        if not user:
            frappe.throw(_(AUTH_REQUIRED), frappe.AuthenticationError)
    return {"ticket": issue(line_user_id, user), "user": user}


@frappe.whitelist(allow_guest=True)
def api_line_stocktake_tasks(ticket=None, **kwargs):
    """还能数的那些盘点（进行中）。"""
    as_ticket_user(ticket)
    return counts.list_counts(status="Active", limit=20)


@frappe.whitelist(allow_guest=True)
def api_line_stocktake_task(ticket=None, name=None, **kwargs):
    """这一份盘点的头部 + 前几条记录（手机上看进度用）。"""
    as_ticket_user(ticket)
    task = counts.get_count(name)
    task["entries"] = counts.list_entries(count=name, limit=10)
    # 新建物料那几格照物料页规则：按台两格只在汽车 / 手机电器类公司出现
    task["unit_kind"] = companies.UNIT_KINDS.get(companies.company_type(counts.count_company(name)), "")
    # 新建物料「分类」那一格的候选（打字照收：没有的名称建档时一并建，盘点录入权即可，主会话 11-01）
    from pearnly_erp_portal.products import categories

    task["categories"] = categories.active_names()
    return task


# 按名称找时列出来点的最多几件（再多请多打几个字，列表照样只出这么多）
TEXT_MATCHES = 12


@frappe.whitelist(allow_guest=True, methods=["POST"])
def api_line_stocktake_lookup(ticket=None, name=None, code=None, **kwargs):
    """扫到的码 → 这个商品在这一份盘点里的**所有行**（一个货架一行）。

    手机端要拿这份清单让员工挑仓位：挑哪一行，那一发就记在那一行上。
    快照里完全没有这个商品时才登记一行（账面取当前结存）——
    只是登记，不写实盘（写 0 会被当成"数出来是 0"）。

    会登记行，所以只收 POST：Frappe 不提交 GET 请求，这一行会被回滚，保存时带着它的编号去找就 404
    （空仓盘点每一笔都记不上，10-29 修；`scripts/check-get-writes.py` 拦再犯）。
    """
    as_ticket_user(ticket)
    company = counts.count_company(name)
    if not kwargs.get("product") and scan_codes.web_address(code):
        # 网址（TIS 认证码等）不是商品码：提示一句、不出新建卡片，镜头接着扫（同 Desk 录入框）
        return {"not_product_code": _(scan_codes.NOT_PRODUCT_CODE)}
    matches = counts.products_of_code(code, company)
    chosen_product = kwargs.get("product")
    unit = None
    if chosen_product:
        # 员工从候选里点了一件：只认这个码命中的那几件之一；按名称找出来点的（下面 ``by_text``）再核一次它还在这份盘点能录的范围里
        matches = [row for row in matches if row["name"] == chosen_product] or [
            {"name": row.name} for row in counts.count_products(count=name, txt=code, product=chosen_product, page_len=1)]
    elif kwargs.get("typed") in (True, 1, "1", "true") and not matches and not counts.unit_of_code(code, company):
        # 手打（点「查询」，不是相机扫码）的字对不上任何码、也不是按台记录的号：按打的字找（同 Desk 盘点录入框 `count_products`：
        # 名称、全部码、特性、分类名等，字段同全部物料搜索框 `masters.search_rules`）。一件直接打开；几件列出来点（同撞码候选）；
        # 没有才出新建。相机扫到的码只认完全相同（扫到半截码不能把别的物料当成它）
        by_text = counts.count_products(count=name, txt=code, page_len=TEXT_MATCHES)
        if len(by_text) > 1:
            return {"candidates": [{"name": row.name, "product_name": row.product_name, "attribute": row.attribute,
                                    "code": row.internal_code or row.code} for row in by_text]}
        matches = [{"name": row.name} for row in by_text]
    elif len(matches) > 1:
        # 存量里撞了的码：列出来让员工点选（页面再带选中的商品查一次），不默认挑一个
        return {"candidates": [{"name": row["name"], "product_name": row.get("product_name"), "code": row.get("code"),
                                "attribute": row.get("attribute")} for row in matches]}
    elif not matches:
        unit = counts.unit_of_code(code, company)  # 按台管理：扫到的是车身标签上的车架号
        matches = [{"name": unit.product}] if unit else []
    if not matches:
        return {}
    found = {"name": matches[0]["name"]}
    if not unit and counts.per_unit(frappe.db.get_value(counts.PRODUCT, found["name"], ["track_serial"], as_dict=True), company):
        # 按台管理的商品（汽车 / 手机电器类型的公司）扫的是商品码：同电脑，提示逐台扫车架号 / 序列号，不出数量框，
        # 也不为它登记快照行（抬头「已盘点 x / y」的 y 不跟着多 1）；扫到具体某一台时再按台记（验收 10-29）
        return {"refused": frappe.db.get_value(counts.PRODUCT, found["name"], "product_name") + " · " + _(counts.UNIT_BY_UNIT)}
    rows = counts.rows_of_product(count=name, product=found["name"])
    fresh = not rows  # 账上本来没有这件（这次才登记一行）：页面沿用上一笔的仓 / 库位（同电脑，录制问题 #21）
    if not rows:
        registered = counts.ensure_item(count=name, product=found["name"])
        rows = counts.rows_of_product(count=name, product=found["name"]) or [registered]
    if not rows:
        return {}
    chosen = rows[0]
    warehouse = frappe.db.get_value(counts.COUNT, name, "warehouse")
    # 记在哪个仓（岳父 10-26：手机上也能改仓库，同电脑）：这份盘点所属公司的启用仓，「编号 · 名称」
    stores = [{"value": row["name"], "label": warehouses.label(row)}
              for row in warehouses.list_warehouses(company=company, limit=200)]
    # 带上这份盘点此刻的抬头（已盘点 x / y、差异）：保存、撤销后页面都再查一次码，抬头跟着刷新
    return {"item": chosen, "rows": rows, "unit": dict(unit) if unit else None, "locations": _places(warehouse),
            "warehouses": stores, "warehouse": warehouse, "fresh": fresh,
            "entries": counts.list_entries(count=name, item=chosen["name"], limit=5),
            "task": counts.get_count(name)}


@frappe.whitelist(allow_guest=True)
def api_line_stocktake_locations(ticket=None, name=None, warehouse=None, **kwargs):
    """手机上换了「记在哪个仓」：那个仓的库位清单。仓必须是这份盘点所属公司的。"""
    as_ticket_user(ticket)
    if not warehouse or warehouses.company_of(warehouse) != counts.count_company(name):
        frappe.throw(_("Warehouse not found"), frappe.DoesNotExistError)
    return _places(warehouse)


def _places(warehouse) -> list[dict]:
    """库位下拉的选项（G11：手机上也能改记在哪个库位，清单外的旧库位服务端照旧核）：「A1 · 说明」（用户 10-29）。"""
    from pearnly_erp_portal.inventory import locations

    return [row if isinstance(row, dict) else {"value": row, "label": row}
            for row in locations.api_location_options(warehouse=warehouse)]


@frappe.whitelist(allow_guest=True, methods=["POST"])
def api_line_stocktake_create_product(ticket=None, name=None, code=None, product_name=None, **kwargs):
    """扫到系统没有的码：当场建商品（与桌面端同一个服务端函数、同一套新建物料字段，有盘点录入权即可）。"""
    as_ticket_user(ticket)
    kwargs.pop("cmd", None)
    return counts.create_product_here(count=name, code=code, product_name=product_name, **kwargs)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def api_line_stocktake_add(ticket=None, name=None, code=None, item=None, qty=None, location=None,
                           note=None, request_id=None, photos=None, warehouse=None, stock_token=None, **kwargs):
    """记一笔。手机端每一发都带 `request_id`：重试不会记两笔。

    `item` 是员工挑的那一行（商品 × 仓库）；`location` 记货在哪个仓位找到的。
    """
    as_ticket_user(ticket)
    if isinstance(photos, str):
        photos = frappe.parse_json(photos)
    return counts.add_entry(count=name, code=code, item=item, qty=qty, location=location,
                            note=note, request_id=request_id, photos=photos, warehouse=warehouse,
                            stock_token=stock_token, source="LINE")


@frappe.whitelist(allow_guest=True, methods=["POST"])
def api_line_stocktake_undo(ticket=None, entry=None, **kwargs):
    """撤销一笔（撤销不进合计）。"""
    as_ticket_user(ticket)
    return counts.edit_entry(entry=entry, voided=1)
