# -*- coding: utf-8 -*-
"""Menu-5 conditions → one automatic native read → result card; pages come from that read.

**菜单 5 只有一个功能：按类查记录**（用户 2026-09-25 口径，也与线上基准
`services/line_dms/query_flow.py` 一致 —— 老产品选完条件就 `cloud_dispatch.spawn`
去读、读完把结果推过来，页面上没有"读取""查看结果"这类按钮）。
所以这里：条件一凑齐就**自动**登记这次读取（每次都真去 DMS 读，口径见 `sales_readback.CAPABILITIES_MAX_AGE` 上方），
读完由 `query/snapshot_sync` 把结果卡推给操作员；操作员不需要点任何"读取"。
卡上只留翻页导航：上一页 / 重新读一次 / 下一页 —— 与老产品同形。

Every action and result delivery rechecks current permission/binding. Conditions
remain in the LINE session; obsolete results cannot replace a newer query. The
``_run_*`` names are retained for queued jobs from a rolling upgrade, but result
and page actions call them directly and never log into DMS.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Optional

import frappe

from pearnly_core import line_session as store
from pearnly_dms.line import cards as cards
from pearnly_dms.query import query_access as query_access
from pearnly_dms.query import query_cards as query_cards
from pearnly_dms.query import sales_readback as sales_readback
from pearnly_dms.line.errors import friendly
from pearnly_dms.line.out import push_or_reply_text as _push
from pearnly_dms.line.out import reply_text as _reply
from pearnly_dms.line.out import send as _send
from pearnly_dms.line.out import start_loading
from pearnly_dms.line.identity import matches as current_binding
from pearnly_dms.snapshots import manual
from pearnly_dms import i18n

logger = logging.getLogger(__name__)

from pearnly_dms.query import stock_flow as stock_flow

QUERY_ACTIONS = frozenset({cards.ACT_MENU_QUERY, *query_cards.QUERY_ACTION_NAMES, *stock_flow.STOCK_ACTIONS})

# 需要用户**打一段字**的维度（其余维度是用按钮选的）
_TEXT_FIELDS = frozenset(
    {
        "advisor",
        "vehicle",
        "customer",
        "color",
        "booking_date",
        "delivery_date",
        "sales_doc_no",
        "engine_no",
    }
)
_DATE_FIELDS = frozenset({"booking_date", "delivery_date"})
_SINGLE_DATE_RE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}")
# 自定义期间：`01/08/2569-31/08/2569 15`（日期可带空格，末尾是条数）
_DATE_RE = re.compile(r"^(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})\s+(\d{1,2})$")


def _can_query(binding: dict) -> bool:
    return bool(query_access.can_query(binding))


def _denied(reply_token: str) -> None:
    _reply(reply_token, query_cards.TXT_DENIED)


# ── 入口 ─────────────────────────────────────────────────────────────────────
def open_query(binding: dict, line_user_id: str, reply_token: str) -> None:
    """进「报表查询」：先过权限门（「允许在 LINE 使用查询功能」，两个报表同一个勾）→ 落 `query_menu` 态 → 发"选报表"。"""
    if not _can_query(binding):
        _denied(reply_token)
        return
    store.set_session(line_user_id, "query_menu", {})
    _send(line_user_id, query_cards.query_type_message(), reply_token)


def handle_postback(
    binding: dict,
    line_user_id: str,
    reply_token: str,
    action: str,
    values: dict,
    sess: Optional[dict],
) -> None:
    if action == cards.ACT_MENU_QUERY:
        open_query(binding, line_user_id, reply_token)
        return
    # 库存停放报表（权限门同一个勾，`stock_flow` 每一步自己再判）
    if action in stock_flow.STOCK_ACTIONS:
        stock_flow.handle_postback(binding, line_user_id, reply_token, action, values)
        return
    if action == query_cards.ACT_QUERY_TYPE and values.get("kind") == "stock":
        stock_flow.open_report(binding, line_user_id, reply_token)
        return
    # 除"进菜单"之外，每个动作都要再过一次权限门
    if not _can_query(binding):
        _denied(reply_token)
        return
    if action == query_cards.ACT_QUERY_TYPE:
        _pick_type(binding, line_user_id, reply_token, values.get("kind") or "")
    elif action == query_cards.ACT_QUERY_DIMENSION:
        _pick_dimension(binding, line_user_id, reply_token, values.get("dimension") or "")
    elif action == query_cards.ACT_QUERY_STATUS:
        _begin_records(
            binding, line_user_id, status=values.get("status") or "active", reply_token=reply_token
        )
    elif action == query_cards.ACT_QUERY_TOP_GROUP:
        _pick_top_group(binding, line_user_id, reply_token, values.get("group") or "model")
    elif action == query_cards.ACT_QUERY_TOP_METRIC:
        _pick_top_metric(binding, line_user_id, reply_token, sess, values.get("metric") or "quantity")
    elif action == query_cards.ACT_QUERY_TOP_PERIOD:
        _pick_top_period(binding, line_user_id, reply_token, sess, values)
    elif action == query_cards.ACT_QUERY_PAGE:
        _paginate(binding, line_user_id, reply_token, sess, values)
    elif action == query_cards.ACT_QUERY_REFRESH:
        _manual_action(binding, line_user_id, reply_token, action, values)


def handle_text(
    binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict], text: str
) -> bool:
    """接管两个"等用户打字"的态，以及"查询还在读"时打的字；其它态返 False 交上层。"""
    state = (sess or {}).get("state")
    if stock_flow.handle_text(line_user_id, sess):
        return True
    if state == "query_results":
        return _still_reading(binding, line_user_id, reply_token, sess)
    if state in _CHOICE_STATES:
        return _choice_text(binding, line_user_id, reply_token, sess, text)
    if state not in {"query_sales_input", "query_top_custom"}:
        return False
    if not _can_query(binding):
        _denied(reply_token)
        return True
    value = (text or "").strip()
    if state == "query_sales_input":
        field = str(((sess or {}).get("payload") or {}).get("field") or "")
        # 空输入 / 认不出的维度 → 原样重问（不拿空串去查一整页）
        if not value or field not in _TEXT_FIELDS:
            _send(line_user_id, query_cards.input_prompt(field), reply_token)
            return True
        # 日期维度只收一个日期：DMS 销售列表只按文字片段搜（`sd`），没有日期区间；区间、乱写的照直说、留在这一步等重输
        # （2026-10-02 ris：客户输入「01/11/2569-30/11/2569」，读出来是空的）。
        if field in _DATE_FIELDS and not _SINGLE_DATE_RE.fullmatch(value):
            _push(line_user_id, query_cards.TXT_DATE_SINGLE, reply_token)
            return True
        _begin_records(
            binding,
            line_user_id,
            field=field,
            query=value,
            status="active",
            reply_token=reply_token,
        )
        return True

    match = _DATE_RE.match(value)
    if not match or not 1 <= int(match.group(3)) <= 30:
        _send(line_user_id, query_cards.top_custom_prompt(), reply_token)
        return True
    payload = (sess or {}).get("payload") or {}
    _begin_top(
        binding,
        line_user_id,
        group=str(payload.get("group") or "model"),
        metric=str(payload.get("metric") or "quantity"),
        date_from=match.group(1),
        date_to=match.group(2),
        limit=int(match.group(3)),
        reply_token=reply_token,
    )
    return True


# 「请选择报表」带序号（1 库存停放 / 2 销售记录，`query_cards.query_type_message`）；其余几步的选项没有序号。
_TYPE_NUMBERS = {"1": "stock", "2": "sales"}
_CHOICE_STATES = frozenset({"query_menu", "query_sales", "query_top_group", "query_top_metric", "query_top_period"})


def _choice_text(binding, line_user_id, reply_token, sess, text) -> bool:
    """在等点选项的那几步打了字：报表的序号照点了那一项办，其余重出这一步，不掉进建档的「请发送身份证」（12-22 真机）。
    电话号码照旧交回上层。"""
    from pearnly_dms.intake.phone_text import extract_phone

    if extract_phone(text):
        return False
    if not _can_query(binding):
        _denied(reply_token)
        return True
    state, payload = sess["state"], sess.get("payload") or {}
    if state == "query_menu":
        kind = "" if payload.get("report") else _TYPE_NUMBERS.get((text or "").strip(), "")
        if kind == "stock" or payload.get("report") == "stock":
            stock_flow.open_report(binding, line_user_id, reply_token)
        elif kind:
            _pick_type(binding, line_user_id, reply_token, kind)
        else:
            _send(line_user_id, query_cards.query_type_message(), reply_token)
    elif state == "query_sales":
        _run_dimensions(binding, line_user_id, reply_token)
    else:
        message = {"query_top_group": query_cards.top_group_message, "query_top_metric": query_cards.top_metric_message,
                   "query_top_period": query_cards.top_period_message}[state]
        _send(line_user_id, message(), reply_token)
    return True


# ── 一步步选条件 ─────────────────────────────────────────────────────────────
def _pick_type(binding: dict, line_user_id: str, reply_token: str, kind: str) -> None:
    """只承接已实现的销售记录；历史库存/其他占位卡点击仍明确拒绝。"""
    if kind != "sales":
        _reply(reply_token, query_cards.TXT_COMING_SOON)
        return
    store.set_session(line_user_id, "query_sales", {})
    _run_dimensions(binding, line_user_id, reply_token)


def _run_dimensions(binding, line_user_id, reply_token: str = ""):
    if not _can_query(binding):
        return
    result = sales_readback.query_capabilities(binding["user_id"])
    frappe.db.commit()
    if not current_binding(binding, line_user_id) or not _can_query(binding):
        return
    if (store.get_session(line_user_id) or {}).get("state") != "query_sales":
        return
    if not result.get("ok"):
        _read_failure(binding, line_user_id, {"kind": "capabilities"}, result, reply_token)
        return
    _send(line_user_id, query_cards.sales_dimension_message(top_sales=result["top_sales"]),
          reply_token)


def _pick_dimension(binding: dict, line_user_id: str, reply_token: str, dimension: str) -> None:
    """维度分四路：最新一览 / 要打字 / 要选状态 / 畅销榜。"""
    if dimension == "latest":
        _begin_records(
            binding, line_user_id, field="booking_date", status="active", reply_token=reply_token
        )
        return
    if dimension in _TEXT_FIELDS:
        store.set_session(line_user_id, "query_sales_input", {"field": dimension})
        _send(line_user_id, query_cards.input_prompt(dimension), reply_token)
        return
    if dimension in {"finance", "allocation", "contract"}:
        _send(line_user_id, query_cards.status_message(dimension), reply_token)
        return
    if dimension == "top":
        store.set_session(line_user_id, "query_top_group", {})
        _send(line_user_id, query_cards.top_group_message(), reply_token)


def _pick_top_group(binding: dict, line_user_id: str, reply_token: str, group: str) -> None:
    """分组：认不出的按"车型"（**fail 到默认值，不是报错** —— 按钮给的只可能是这三类）。"""
    if group not in sales_readback.TOP_GROUPS:
        group = "model"
    store.set_session(line_user_id, "query_top_metric", {"group": group})
    _send(line_user_id, query_cards.top_metric_message(), reply_token)


def _pick_top_metric(
    binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict], metric: str
) -> None:
    payload = (sess or {}).get("payload") or {}
    group = str(payload.get("group") or "model")
    if metric not in sales_readback.TOP_METRICS:
        metric = "quantity"
    store.set_session(line_user_id, "query_top_period", {"group": group, "metric": metric})
    _send(line_user_id, query_cards.top_period_message(), reply_token)


def _pick_top_period(
    binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict], values: dict
) -> None:
    """期间：本月 / 本年 → 直接查（**佛历**日期）；自定义 → 落态等用户打字。"""
    payload = (sess or {}).get("payload") or {}
    group = str(payload.get("group") or "model")
    metric = str(payload.get("metric") or "quantity")
    period = values.get("period") or "month"
    if period == "custom":
        store.set_session(line_user_id, "query_top_custom", {"group": group, "metric": metric})
        _send(line_user_id, query_cards.top_custom_prompt(), reply_token)
        return
    today = date.today()
    year_be = today.year + 543
    date_from = f"01/{today.month:02d}/{year_be}" if period == "month" else f"01/01/{year_be}"
    date_to = f"{today.day:02d}/{today.month:02d}/{year_be}"
    _begin_top(
        binding,
        line_user_id,
        group=group,
        metric=metric,
        date_from=date_from,
        date_to=date_to,
        limit=min(max(int(values.get("limit") or 10), 1), 30),
        reply_token=reply_token,
    )


# ── 条件落会话后，现读一次 DMS；翻页用读回来的那一份 ─────────────────────────
def _read_now(binding, line_user_id, conditions, reply_token):
    """选完条件：不看本地有没有旧结果，登记一次现读；读完由 `snapshot_sync._push_result` 出结果。"""
    _read_failure(binding, line_user_id, conditions, {"error_code": "ERR_DMS_SNAPSHOT_STALE"}, reply_token)


def _begin_records(
    binding: dict,
    line_user_id: str,
    *,
    field: str = "booking_no",
    query: str = "",
    status: str = "active",
    limit: int = 10,
    page: int = 1,
    reply_token: str = "",
    fresh: bool = True,
) -> None:
    """条件进会话再读。记录每页上限 10，看板每页上限 30。``fresh=False`` 只给翻页：用这次查询已读回来的那一份。"""
    params = {
        "query_kind": "records",
        "field": field,
        "query": query,
        "status": status,
        "limit": min(max(int(limit), 1), 10),
        "page": max(int(page), 1),
    }
    store.set_session(line_user_id, "query_results", params)
    if fresh:
        _read_now(binding, line_user_id, {"kind": "records", **params}, reply_token)
        return
    _run_records(binding, line_user_id, params, reply_token)


def _waiting(line_user_id, status, reply_token):
    """读取已登记：还在读就放 LINE 原生的加载动画（开满 60 秒）并记下在等；读完的结果由 `snapshot_sync` 用这次的回复令牌回，
    第 55 秒还没读完才回「正在读取」+【查看结果】（用户 11-22 / 11-23：原生状态优先、文案兜底）。登记即失败才当场发文字。"""
    if str(status.get("state") or "") == "failed":
        _send(line_user_id, query_cards.manual_status_message(status), reply_token)
    else:
        # 三个点开满；读完 `snapshot_sync._push_result` 用这次的令牌回结果，到点还在读才回「正在读取」+【查看结果】（11-23）
        from pearnly_dms.line import out

        out.begin(line_user_id, reply_token, out.query_key(line_user_id),
                  query_cards.manual_status_message({"state": "running"})["text"])


def _still_reading(binding, line_user_id, reply_token, sess) -> bool:
    """查询的读取还没回来时打的字（「นานจัง」之类）：告诉他还在读，不让它掉进建档等别的流程（2026-10-02 ris）。
    已经读完（结果卡发过了）就不管，交上层照旧处理。"""
    try:
        conditions = _manual_conditions(sess)
        if not conditions or conditions.get("kind") not in {"records", "top"}:
            return False
        endpoint = sales_readback._query_endpoint(binding["user_id"])
        status = manual.status(endpoint, sales_readback.query_dataset(conditions), reader="sales")
    except Exception:
        return False
    if str(status.get("state") or "") not in {"queued", "running"}:
        return False
    start_loading(line_user_id, 60)  # 用 LINE 原生的加载动画回应，不再发「正在读」文字（用户 2026-10-02）
    return True


def _same_query_session(line_user_id, kind, params):
    session = store.get_session(line_user_id) or {}
    return (session.get("state") == "query_results"
            and session.get("payload") == {**params, "query_kind": kind})


def _run_records(binding: dict, line_user_id: str, params: dict,
                 reply_token: str = "") -> None:
    """读本地一页记录；发送前重新确认绑定、权限及原查询会话。"""
    if not _can_query(binding):
        return
    result = sales_readback.fetch_sales_records(
        str(binding["user_id"]),
        field=params["field"],
        query=params["query"],
        status=params["status"],
        limit=params["limit"],
        page=params["page"],
    )
    frappe.db.commit()  # New transaction for the final identity/permission check.
    if not current_binding(binding, line_user_id):
        return
    if not _can_query(binding):
        _push(line_user_id, query_cards.TXT_DENIED, reply_token)
        return
    if not _same_query_session(line_user_id, "records", params):
        return
    if not result.get("ok"):
        _read_failure(binding, line_user_id, {"kind": "records", **params}, result, reply_token)
        return
    result = {**result, "query_key": sales_readback.query_dataset(sales_readback.query_parameters("records", **params))}
    _send(line_user_id, query_cards.sales_board(result), reply_token)


def _begin_top(
    binding: dict,
    line_user_id: str,
    *,
    group: str,
    metric: str,
    date_from: str,
    date_to: str,
    limit: int,
    page: int = 1,
    reply_token: str = "",
    fresh: bool = True,
) -> None:
    try:
        normalized = sales_readback.top_parameters(group, metric, date_from, date_to)
    except Exception as exc:
        _push(line_user_id, _failure_text(sales_readback._failure(exc)), reply_token)
        return
    params = {
        "query_kind": "top",
        **normalized,
        "limit": min(max(int(limit), 1), 30),
        "page": max(int(page), 1),
    }
    store.set_session(line_user_id, "query_results", params)
    if fresh:
        _read_now(binding, line_user_id, {"kind": "top", **params}, reply_token)
        return
    _run_top(binding, line_user_id, params, reply_token)


def _run_top(binding: dict, line_user_id: str, params: dict,
             reply_token: str = "") -> None:
    """仅读本地排行；发送前再次查权限，不登记条件或等待外部同步。"""
    if not _can_query(binding):
        return
    result = sales_readback.fetch_top_sales(
        str(binding["user_id"]),
        group=params["group"],
        metric=params["metric"],
        date_from=params["date_from"],
        date_to=params["date_to"],
        limit=params["limit"],
        page=params["page"],
    )
    frappe.db.commit()
    if not current_binding(binding, line_user_id):
        return
    if not _can_query(binding):
        _push(line_user_id, query_cards.TXT_DENIED, reply_token)
        return
    if not _same_query_session(line_user_id, "top", params):
        return
    if not result.get("ok"):
        _read_failure(binding, line_user_id, {"kind": "top", **params}, result, reply_token)
        return
    result = {**result, "query_key": sales_readback.query_dataset(sales_readback.query_parameters("top", **params))}
    _send(line_user_id, query_cards.top_sales_board(result), reply_token)


def _read_failure(binding, line_user_id, conditions, result, reply_token):
    """条件齐了就**自己把这次读取发出去**（老产品的行为：选完条件直接出结果）。

    以前这里会回一张挂着
    「读取／刷新本次查询」「查看结果／状态」两个按钮的卡，让操作员自己点两步；
    用户 2026-09-25 明确：菜单 5 只有"按类查记录"这一个功能，那两个按钮不要。
    所以现在改成：**服务端直接登记这次读取**（同一个 `manual` 队列），
    读完由 `snapshot_sync` 把结果推过来；操作员什么都不用点。
    """
    if not str(result.get("error_code") or "").startswith("ERR_DMS_SNAPSHOT_"):
        _push(line_user_id, _failure_text(result), reply_token)
        return
    try:
        status = _request_read(binding, line_user_id, conditions)
    except Exception as exc:
        _push(line_user_id, _failure_text(sales_readback._failure(exc)), reply_token)
        return
    _waiting(line_user_id, status, reply_token)


def _request_read(binding, line_user_id, conditions):
    """登记一次读取（同一条件重复登记由队列自己去重）。返回当前状态。"""
    endpoint = sales_readback._query_endpoint(binding["user_id"])
    params = {
        **conditions,
        "_binding": {"line_user_id": line_user_id, "user_id": binding["user_id"],
                     "binding_revision": binding.get("binding_revision") or ""},
    }
    return manual.request(endpoint, sales_readback.query_dataset(conditions), reader="sales",
                          params=params, actor=binding["user_id"])


def _manual_conditions(session):
    state, payload = (session or {}).get("state"), (session or {}).get("payload") or {}
    if state in {"query_menu", "query_sales"}:
        return {"kind": "capabilities"}
    if state != "query_results" or payload.get("query_kind") not in {"records", "top"}:
        return None
    return sales_readback.query_parameters(payload["query_kind"], **payload)


def _manual_action(binding, line_user_id, reply_token, action, values):
    """"重新读一次"按键的处理器。只服务**已经发出去的旧卡片**。

    新卡片不再带这个按钮（读取由服务端自动发起、读完直接推结果），但聊天记录里
    那些老卡片上还留着它 —— 点旧按钮不能变成死键，所以处理器和动作码都保留。
    只有当前卡 + 当前绑定才能登记这次读取，读完由 `snapshot_sync` 推结果。
    """
    session = store.get_session(line_user_id)
    try:
        conditions = _manual_conditions(session)
        if not conditions or values.get("key") != sales_readback.query_dataset(conditions):
            _push(line_user_id, query_cards.TXT_EXPIRED, reply_token)
            return
        if (not binding.get("binding_revision") or not current_binding(binding, line_user_id)
                or not _can_query(binding)):
            _denied(reply_token)
            return
        status = _request_read(binding, line_user_id, conditions)
        frappe.db.commit()
        if not current_binding(binding, line_user_id) or not _can_query(binding):
            return
        if store.get_session(line_user_id) != session:
            return
        _waiting(line_user_id, status, reply_token)
    except Exception as exc:
        _push(line_user_id, _failure_text(sales_readback._failure(exc)), reply_token)


def _failure_text(result: dict) -> str:
    """读失败怎么说：没账号就直说没账号，其余用 DMS 那句友好文案，兜底"读不到，请重试"。"""
    if result.get("error_code") == "ERR_NO_CREDS":
        return query_cards.TXT_NO_ENDPOINT
    if str(result.get("error_code") or "").startswith("ERR_DMS_SNAPSHOT_"):
        return friendly(result["error_code"])[i18n.line_lang()]
    if result.get("error_code") == "ERR_DMS_QUERY_FORBIDDEN":
        return query_cards.TXT_DENIED
    if result.get("error_code") == sales_readback.TOO_MANY:
        return friendly(sales_readback.TOO_MANY, i18n.line_lang())
    return (result.get("error_friendly") or {}).get(i18n.line_lang()) or query_cards.TXT_QUERY_FAILED


# ── 翻页 / 重读 ──────────────────────────────────────────────────────────────
def _paginate(
    binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict], values: dict
) -> None:
    """翻页：会话里那份条件就是唯一依据（过期/换过类别 → 让用户重来）。"""
    if (sess or {}).get("state") != "query_results":
        _reply(reply_token, query_cards.TXT_EXPIRED)
        return
    params = dict((sess or {}).get("payload") or {})
    # 卡片上的按钮带 kind：**必须和会话里那份对得上** —— 否则就是翻上一批结果的页
    if params.get("query_kind") != values.get("kind"):
        _reply(reply_token, query_cards.TXT_EXPIRED)
        return
    if values.get("key") and values["key"] != sales_readback.query_dataset(_manual_conditions(sess)):
        _reply(reply_token, query_cards.TXT_EXPIRED)
        return
    if _still_reading(binding, line_user_id, reply_token, sess):
        return  # 同一组条件正在重读：不拿上一次的旧结果翻页，读完出新的第一页
    direction = values.get("direction")
    page = max(int(params.get("page") or 1), 1)
    params["page"] = page - 1 if direction == "prev" and page > 1 else page
    if direction == "next":
        params["page"] = page + 1
    if params["query_kind"] == "records":
        _begin_records(
            binding,
            line_user_id,
            reply_token=reply_token,
            fresh=False,
            **{key: params[key] for key in ("field", "query", "status", "limit", "page")},
        )
    else:
        _begin_top(
            binding,
            line_user_id,
            reply_token=reply_token,
            fresh=False,
            **{
                key: params[key]
                for key in ("group", "metric", "date_from", "date_to", "limit", "page")
            },
        )


__all__ = ["QUERY_ACTIONS", "handle_postback", "handle_text", "open_query"]
