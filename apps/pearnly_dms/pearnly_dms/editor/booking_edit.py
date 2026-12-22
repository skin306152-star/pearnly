# -*- coding: utf-8 -*-
"""订车草稿的**浏览器编辑器**（LINE 内 LIFF 页）后端：load / paints / geo / save。

照搬老产品 `services/line_dms/booking_edit.py`（线上基准 `501589f0`），async → 同步，
多 OA 那层（`binding_guard`）去掉 —— 新平台一站一渠道。

## 这一层在干什么

LINE 里点预览卡的 `[แก้ไข]`（编辑）→ 打开本站点网页编辑器 → 改完保存 → **新版预览卡
发回 LINE**。所以：

  · 每个请求不登录 DMS：主档、客户、银行和颜色使用同一代五分钟完整快照；
    地址使用独立每日完整目录。`read_edit_snapshot` 返回各自真实采集时间。
  · `save` **只有在 LINE 确认收到新版预览卡之后才算成功** —— 页面先关、卡没发出去，
    是最难查的一种"看起来成功"。
  · 编辑只按完整且未超过容许期限的快照校验，缺失明确待同步；最终确认外部写入时
    另作实时复核，不能把本地预览通过当成 DMS 已接受。

## 会话态与 nonce

订车草稿的会话态是 `booking_review`，nonce 存在 `payload.nonce` 里。load/paints/geo
**只校验不消费**（用户可能来回改几次）；save 用 `replace_review_payload` 换一份新
payload 并**轮换 nonce**（旧卡随之失效）。
"""

from __future__ import annotations

import logging
import secrets
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple

from pearnly_core import line_session as store
from pearnly_dms.booking import booking_payments as booking_payments
from pearnly_dms.editor import edit_link as dms_edit_link
from pearnly_dms.line import out as _out
from pearnly_dms.booking.conversation import qa_cards as qa_cards
from pearnly_dms.masters.company_banks import (
    MANUAL_BANK_KEYS,
    PAYMENT_BANK_MASTERS,
    company_bank_label,
    manual_bank_allowed_for_rows,
    sort_bank_rows,
)
from pearnly_dms.editor.edit_snapshot import read_edit_snapshot
from pearnly_dms.contracts.id_validate import is_valid_thai_id, normalize_thai_id
from pearnly_dms.contracts.client_base import parse_be_date
from pearnly_dms.contracts.customer_merge import edited
from pearnly_dms.intake.service import geo_options as _geo_options
from pearnly_dms.masters.master_rows import car_manuyear
from pearnly_dms.masters.master_contract import MasterSyncError, build_paint_snapshot, build_snapshot
from pearnly_dms.ocr.ocr_service import resolve_dms_endpoint
from pearnly_dms.booking.conversation.qa_util import car_display, car_label, find_row, row_name

logger = logging.getLogger(__name__)

STATE = "booking_review"

MASTER_FIELDS = {
    "place": "place_books",
    "car": "cars",
    "term": "term_sales",
    "regis": "regis_behalfs",
}
CUSTOMER_FIELDS = (
    "people_id",
    "prefix_id",
    "name",
    "birthday_be",
    "phone",
    "house_no",
    "building",
    "floor",
    "room",
    "village",
    "moo",
    "soi",
    "road",
    "province_id",
    "province_name",
    "district_id",
    "district_name",
    "subdistrict_id",
    "subdistrict_name",
    "zipcode_id",
    "zipcode",
)
# "客户资料被改过"的判据：名字类字段是从主档回填的派生值，邮编是展示值 —— 都不算改动。
CUSTOMER_DIRTY_FIELDS = tuple(
    field for field in CUSTOMER_FIELDS if not field.endswith("_name") and field != "zipcode"
)


class DmsBookingEditError(ValueError):
    """编辑器可读的错误码（前端按码取话术，不匹配字符串）。"""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


# ── 绑定 / 会话守卫 ───────────────────────────────────────────────────────
def _binding(line_user_id: str) -> dict:
    """编辑页的请求必须来自**已绑定的那个 LINE 用户**（解绑后立刻失效）。"""
    import frappe

    from pearnly_core import line_binding

    row = line_binding.binding_of(str(line_user_id or ""))
    if not row or not row.get("user"):
        raise DmsBookingEditError("dms_booking.not_bound", 403)
    return {
        "line_user_id": str(line_user_id),
        "user_id": str(row.get("user")),
        "tenant_id": frappe.local.site,
    }


def _review(line_user_id: str, nonce: str, state: str = STATE) -> Tuple[dict, dict, dict]:
    """校验绑定 + 会话态 + nonce（**只校验不消费**），返回 (binding, payload, endpoint)。"""
    binding = _binding(line_user_id)
    sess = store.get_session(line_user_id)
    if not store.verify_nonce(sess, nonce, state):
        raise DmsBookingEditError("dms_booking.expired", 409)
    payload = (sess or {}).get("payload") or {}
    qa = payload.get("qa") or {}
    endpoint = resolve_dms_endpoint(binding["user_id"], qa.get("endpoint_id"))
    if not endpoint:
        raise DmsBookingEditError("dms_booking.no_endpoint", 409)
    return binding, payload, endpoint


# ── 选项成形 ──────────────────────────────────────────────────────────────
def _option(row: list, label=None) -> dict:
    return {"id": str(row[0]), "label": (label or row_name)(row)}


def _options(rows: Iterable[list], label=None) -> List[dict]:
    return [_option(row, label) for row in rows if row and row[0] is not None]


def _payment_bank_options(key: str, rows: list) -> List[dict]:
    """银行目录 → 下拉选项。公司收款账户额外带账号/支行（编辑器要显示给客户看）。"""
    rows = sort_bank_rows(rows)
    if key != "company_banks":
        return _options(rows, company_bank_label)
    return [
        {
            **_option(row, company_bank_label),
            "account_no": (
                "" if len(row) <= 4 or str(row[4] or "").strip() == "00" else str(row[4]).strip()
            ),
            "branch_name": (
                "" if len(row) <= 3 or str(row[3] or "").strip() == "00" else str(row[3]).strip()
            ),
        }
        for row in rows
    ]


def _manual_bank_keys(masters: dict) -> List[str]:
    """目录权威为空的四类付款银行 —— 编辑器据此把下拉换成可填写的银行名称输入框。

    `company_banks`（公司收款账户）永不入列。读取失败（masters 里该 key 不是 list）
    不算空目录，由 `_masters` 抛 `master_unavailable` fail closed。
    """
    return [key for key in MANUAL_BANK_KEYS if manual_bank_allowed_for_rows(key, masters.get(key))]


def _form(qa: dict) -> dict:
    """编辑器首屏要回显的东西：客户资料 + 答案 + 付款 + 附件两行 + 顾问。"""
    draft = dict(qa.get("draft") or {})
    draft["name"] = str((qa.get("customer") or {}).get("name") or draft.get("name") or "")
    return {
        "customer": {key: str(draft.get(key) or "") for key in CUSTOMER_FIELDS},
        "answers": qa.get("answers") or {},
        "payments": qa.get("payments") or [],
        "files": {
            "id_card": bool((qa.get("files") or {}).get("id_card_mid")),
            "slip": bool((qa.get("files") or {}).get("slip_mid")),
        },
        "advisor": qa.get("advisor") or {},
    }


def _snapshot(
    endpoint: dict,
    *,
    car_ids: Iterable[str] = (),
    customer: Optional[dict] = None,
    customer_id: str = "",
    preserve_empty_geo: bool = False,
    include_booking_masters: bool = True,
) -> dict:
    """本请求只读完整本地代际；缺失/过期明确报错，不触发外部读取。"""
    kwargs = {"car_ids": car_ids, "customer": customer}
    if customer_id:
        kwargs["customer_id"] = customer_id
    if preserve_empty_geo:
        kwargs["preserve_empty_geo"] = True
    if not include_booking_masters:
        kwargs["include_booking_masters"] = False
    from pearnly_dms.contracts.client_base import DmsClientError
    try:
        from pearnly_dms.adapter.snapshot_writeback import with_customer_detail

        snapshot = with_customer_detail(endpoint, lambda: read_edit_snapshot(endpoint, **kwargs))
    except DmsClientError as exc:
        raise DmsBookingEditError("dms.err." + exc.error_code, 503) from exc
    if not snapshot:
        raise DmsBookingEditError("dms_booking.master_unavailable", 503)
    return snapshot


def _masters(snapshot: dict) -> dict:
    """快照里的主档必须完整可映射（半个目录判不出「这个选项还在不在」）。"""
    masters = snapshot.get("masters") or {}
    try:
        build_snapshot(masters)
    except MasterSyncError as exc:
        raise DmsBookingEditError("dms_booking.master_unavailable", 503) from exc
    if not masters.get("prefixes"):
        raise DmsBookingEditError("dms_booking.master_unavailable", 503)
    return masters


def _snapshot_paints(snapshot: dict, car_id: str) -> list:
    """该车型的颜色行 —— 只认本请求快照里读到的。

    缺键（没请求这个车型）或 None（这次没读到）都是读失败，不当「这车没颜色」：
    空表才是权威结论。
    """
    paints = snapshot.get("paints") or {}
    key = str(car_id or "")
    rows = paints.get(key)
    if not isinstance(rows, list):
        raise DmsBookingEditError("dms_booking.master_unavailable", 503)
    return rows


# ── load ─────────────────────────────────────────────────────────────────
def load(line_user_id: str, nonce: str) -> dict:
    _, payload, endpoint = _review(line_user_id, nonce)
    qa = payload.get("qa") or {}
    # 主档与颜色来自同一完整本地代际，不在页面加载时排队登录。
    car_id = str(((qa.get("answers") or {}).get("car") or {}).get("id") or "")
    form = _form(qa)
    # An explicitly saved form is complete, including intentional blanks and
    # corrected identity fields. Do not refill it with the still-unsubmitted
    # external customer record when reopening the editor.
    customer_id = "" if qa.get("customer_baseline") or qa.get("customer_edited") else str((qa.get("customer") or {}).get("id") or "")
    snapshot = _snapshot(
        endpoint,
        car_ids=(car_id,) if car_id else (),
        customer=form["customer"],
        customer_id=customer_id,
    )
    # 身份证草稿已填的值优先；缺失的称谓/邮编/地址 id 从同一次管理员权威直读补齐。
    resolved_customer = snapshot.get("resolved_customer") or {}
    form["customer"].update({key: str(resolved_customer.get(key) or "") for key in CUSTOMER_FIELDS})
    qa = {**qa, "customer_edit_form": dict(form["customer"])}
    if customer_id and snapshot.get("customer"):
        qa["customer_baseline"] = dict(snapshot["customer"])
    if not store.replace_review_payload(line_user_id, nonce, {**payload, "qa": qa}):
        raise DmsBookingEditError("dms_booking.expired", 409)
    masters = _masters(snapshot)
    prefix_rows = masters.get("prefixes") or []
    return {
        "form": form,
        "snapshot": snapshot.get("snapshot", {}),
        "masters": {
            "places": _options(masters.get("place_books") or []),
            "cars": _options(masters.get("cars") or [],
                             lambda row: car_display(row, snapshot.get("car_names"))),
            "paints": (_options(_snapshot_paints(snapshot, car_id)) if car_id else []),
            "terms": _options(masters.get("term_sales") or []),
            "regis": _options(masters.get("regis_behalfs") or []),
            **{
                key: _payment_bank_options(key, masters.get(key) or [])
                for key in PAYMENT_BANK_MASTERS
            },
            "prefixes": _options(prefix_rows or []),
        },
        # 当前车型的赠品（只读）；换车型时页面另取 `freebies`。
        "freebies": _freebies_view(_session_freebies(qa, snapshot, car_id)),
        # 原生可从商品主档加赠品行（同一商品不能重复）；编辑页的「添加赠品」选项。
        "freebie_products": [
            {"id": p["product_id"], "label": " ".join(x for x in (p["code"], p["name"]) if x),
             "name": p["name"], "unit": p["unit"], "price": p["price"]}
            for p in snapshot.get("freebie_products") or []],
        # 与 LINE 对话同一条规则：这几类目录权威为空 → 银行名称手工填，hidden id 留空。
        "manual_banks": _manual_bank_keys(masters),
        # 首屏携带本地完整地址目录的当前层级选项，避免多次页面往返。
        "geo": {key: _options(rows) for key, rows in (snapshot.get("geo") or {}).items()},
    }


def paints(line_user_id: str, nonce: str, car_id: str) -> List[dict]:
    _, _, endpoint = _review(line_user_id, nonce)
    # 颜色选项同 load：映射当前 DMS 主档，不拿 12h 快照（旧色会错配已下架车型）。
    snapshot = _snapshot(endpoint, car_ids=(car_id,))
    masters = _masters(snapshot)
    if find_row(masters.get("cars"), car_id) is None:
        raise DmsBookingEditError("dms_booking.invalid_master")
    return _options(_snapshot_paints(snapshot, car_id))


def _session_freebies(qa: dict, snapshot: dict, car_id: str) -> dict:
    """编辑页打开时的赠品：会话里已改过这台车的赠品就用改过的，否则用车型默认。"""
    saved = qa.get("car_freebies") or {}
    if saved.get("edited") and str(saved.get("car_id") or "") == str(car_id):
        return saved
    return (snapshot.get("freebies") or {}).get(car_id) or {}


def _freebies_view(data: Optional[dict]) -> dict:
    """编辑页只读赠品表：与 LINE 预览卡同一份取数（`car_freebies.from_form`）。"""
    data = data or {}
    return {"rows": list(data.get("rows") or []), "total": str(data.get("total") or ""),
            "hide_price": bool(data.get("hide_price", True))}


def freebies(line_user_id: str, nonce: str, car_id: str) -> dict:
    """换车型 → 该车型的赠品（只读）。只读车辆快照；车型是否仍可选由保存时校验。"""
    from pearnly_dms.editor.edit_snapshot import read_car_freebies

    _, _, endpoint = _review(line_user_id, nonce)
    return _freebies_view(read_car_freebies(endpoint, car_id))


def geo(line_user_id: str, nonce: str, level: str, parent_id: str = "") -> List[dict]:
    _, _, endpoint = _review(line_user_id, nonce)
    if level not in {"provinces", "districts", "subdistricts", "zipcodes"}:
        raise DmsBookingEditError("dms_booking.invalid_geo")
    result = _geo_options(endpoint, level=level, parent_id=parent_id)
    if not result.get("ok"):
        raise _read_error(result, "dms_booking.geo_unavailable")
    return _options(result.get("options") or [])


def _read_error(result: dict, fallback: str) -> DmsBookingEditError:
    code = str(result.get("error_code") or "")
    return DmsBookingEditError("dms.err." + code if code.startswith("ERR_DMS_SNAPSHOT_") else fallback, 503)


# ── save ─────────────────────────────────────────────────────────────────
def _required(value: Any, code: str, limit: int = 160) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit:
        raise DmsBookingEditError(code)
    return text


def _customer(raw: dict) -> dict:
    """提交上来的客户资料：逐项校验**在写之前**做完，不把半份资料写进草稿。"""
    out = {key: str(raw.get(key) or "").strip() for key in CUSTOMER_FIELDS}
    out["people_id"] = normalize_thai_id(out["people_id"])
    if not is_valid_thai_id(out["people_id"]):
        raise DmsBookingEditError("dms_booking.invalid_people_id")
    out["name"] = _required(out["name"], "dms_booking.invalid_name")
    out["phone"] = _required(out["phone"], "dms_booking.invalid_phone", 30)
    try:
        parse_be_date(out["birthday_be"])
    except ValueError as exc:
        raise DmsBookingEditError("dms_booking.invalid_birthday") from exc
    for field in ("house_no", "province_id", "district_id", "subdistrict_id", "zipcode_id"):
        _required(out[field], f"dms_booking.invalid_{field}")
    return out


def _customer_master_labels(snapshot: dict, customer: dict) -> Optional[dict]:
    """客户称谓 + 四级地址标签：全部来自本请求同一份快照（零额外登录）。

    快照里查不到某个 id（主档被删/改了）→ None，调用方按 `invalid_master` 如实报错。
    """
    geo = snapshot.get("geo") or {}
    levels = (
        ("prefix_id", "prefix_name", snapshot.get("prefixes") or []),
        ("province_id", "province_name", geo.get("provinces") or []),
        ("district_id", "district_name", geo.get("districts") or []),
        ("subdistrict_id", "subdistrict_name", geo.get("subdistricts") or []),
        ("zipcode_id", "zipcode", geo.get("zipcodes") or []),
    )
    labels = {}
    for id_field, name_field, rows in levels:
        row = find_row(rows, customer[id_field])
        if row is None:
            return None
        labels[name_field] = row_name(row)
    return labels


def _pick(masters: dict, key: str, rid: Any) -> dict:
    row = find_row(masters.get(MASTER_FIELDS[key]) or [], str(rid or ""))
    if row is None:
        raise DmsBookingEditError("dms_booking.invalid_master")
    label = car_label(row) if key == "car" else row_name(row)
    return {"id": str(row[0]), "label" if key == "car" else "name": label}


def _payments(rows: list, masters: dict) -> List[dict]:
    try:
        return booking_payments.normalize_editor_payments(rows, masters)
    except booking_payments.PaymentValidationError as exc:
        raise DmsBookingEditError(exc.code) from exc


def save(line_user_id: str, nonce: str, submitted: dict, deliver=None) -> str:
    """保存草稿并**同步确认**新版预览卡已送达 LINE；返回轮换后的新 nonce。"""
    binding, payload, endpoint = _review(line_user_id, nonce)
    qa = dict(payload.get("qa") or {})
    original_customer = qa.get("customer_edit_form") or _form(qa)["customer"]
    customer = _customer(dict(submitted.get("customer") or {}))
    raw_answers = dict(submitted.get("answers") or {})
    car_id = str(raw_answers.get("car_id") or "")
    # 保存校验按当前 DMS 主档判（称谓/地点/车型/条件/登记/银行都可能被 12h 快照带偏），
    # 主档、银行和颜色复用完整业务快照；四级地址使用每日目录，均不现场登录。
    snapshot = _snapshot(endpoint, car_ids=(car_id,), customer=customer)
    masters = _masters(snapshot)
    edits = edited(customer, original_customer, CUSTOMER_DIRTY_FIELDS)
    customer_changed = bool(edits)
    labels = _customer_master_labels(snapshot, customer)
    if labels is None:
        raise DmsBookingEditError("dms_booking.invalid_master")
    customer.update(labels)
    car = _pick(masters, "car", car_id)
    car_row = find_row(masters.get("cars"), car["id"])
    car["display"] = car_display(car_row, snapshot.get("car_names"))
    # 主档没有年份的车型，年份是员工在 LINE 里填的，页面上没有这一栏：车型没换就留着，换了就作废（同逐问换车型）。
    before = qa.get("answers") or {}
    typed_year = before.get("manuyear") if str((before.get("car") or {}).get("id") or "") == car["id"] else ""
    if car_manuyear(car_row):
        typed_year = ""
    paint_rows = _snapshot_paints(snapshot, car["id"])
    # 换车型后颜色必须属于**新**车型：拿老选项提交会被这里挡下。
    paint_row = find_row(paint_rows, str(raw_answers.get("paint_id") or ""))
    if paint_row is None:
        raise DmsBookingEditError("dms_booking.invalid_master")
    delivery = _required(raw_answers.get("delivery_date_be"), "dms_booking.invalid_delivery")
    try:
        delivery_day = parse_be_date(delivery)
    except ValueError as exc:
        raise DmsBookingEditError("dms_booking.invalid_delivery") from exc
    # 与 LINE 日期选择器同一范围（`qa_cards.ask_date`：今天到两年后）：手打错的年份
    # （公历当佛历、过去的日子）在这里挡下，到不了草稿，更到不了 DMS。
    today = date.today()
    if not today <= delivery_day <= qa_cards._plus_years(today, 2):
        raise DmsBookingEditError("dms_booking.invalid_delivery")
    qa["draft"] = {**(qa.get("draft") or {}), **customer}
    qa["customer"] = {**(qa.get("customer") or {}), "name": customer["name"]}
    qa["summary"] = qa_cards._fallback_summary(qa)
    # 网页端改过客户资料 → 记一条，后续"资料有差异"的分支按它走。
    qa["customer_dirty"] = bool(qa.get("customer_dirty")) or customer_changed
    from pearnly_dms.contracts.customer_merge import flatten
    qa["customer_changes"] = {**qa.get("customer_changes", {}), **flatten(edits)}
    # Freeze the original server-owned view; never accept a baseline from submitted JSON.
    # A pre-upgrade draft without a baseline will fail closed at the live write.
    qa["customer_edited"] = True
    qa["answers"] = {
        "place": _pick(masters, "place", raw_answers.get("place_id")),
        "car": car,
        "paint": {"id": str(paint_row[0]), "name": row_name(paint_row)},
        "delivery_date_be": delivery,
        "term": _pick(masters, "term", raw_answers.get("term_id")),
        "regis": _pick(masters, "regis", raw_answers.get("regis_id")),
        "regis_name": _required(raw_answers.get("regis_name"), "dms_booking.invalid_regis_name"),
        **({"manuyear": typed_year} if typed_year else {}),
    }
    qa["master_snapshot"] = build_snapshot(masters)
    qa["paint_snapshots"] = {car["id"]: build_paint_snapshot(car["id"], paint_rows)}
    default = (snapshot.get("freebies") or {}).get(car["id"]) or {}
    if "freebies" in submitted:
        # 照原生：可改数量、删行、从商品主档加行；不认识的商品 / 数量不是数字 → 拒绝保存。
        from pearnly_dms.booking import car_freebies

        chosen = car_freebies.edited(car["id"], default, list(submitted.get("freebies") or []),
                                     list(snapshot.get("freebie_products") or []))
        if chosen is None:
            raise DmsBookingEditError("dms_booking.invalid_master")
        qa["car_freebies"] = chosen
    else:
        qa["car_freebies"] = default
    qa.pop("masters_synced", None)
    qa["payments"] = _payments(list(submitted.get("payments") or []), masters)
    files = dict(qa.get("files") or {})
    keep = dict(submitted.get("keep_files") or {})
    if not keep.get("id_card", True):
        files["id_card_mid"] = None
    if not keep.get("slip", True):
        files["slip_mid"] = None
    has_transfer = any(payment["channel"] == "transfer" for payment in qa["payments"])
    has_slip = bool(files.get("slip_mid"))
    # 转账必须有凭证、凭证必须对应转账：任一落空都不许存，否则建单时才炸，用户已经离开页面了。
    if has_transfer and not has_slip:
        raise DmsBookingEditError("dms_booking.slip_required")
    if has_slip and not has_transfer:
        raise DmsBookingEditError("dms_booking.slip_without_transfer")
    qa["files"] = files
    qa.setdefault("audit", []).append({"step": "browser_edit", "input": "saved"})
    new_nonce = secrets.token_hex(8)
    new_payload = {**payload, "qa": qa, "nonce": new_nonce}
    if not store.replace_review_payload(line_user_id, nonce, new_payload):
        raise DmsBookingEditError("dms_booking.expired", 409)
    if not _dispatch_preview(line_user_id, new_nonce, qa, deliver):
        # 卡没发出去也没落队：恢复旧 payload/nonce，如实报错（用户还能重试同一份草稿）。
        store.replace_review_payload(line_user_id, new_nonce, payload)
        raise DmsBookingEditError("dms_booking.preview_send_failed", 503)
    return new_nonce


def _dispatch_preview(line_user_id: str, nonce: str, qa: dict, deliver=None) -> bool:
    """同步取得 LINE 200 回执（或 `deliver` 收下，见 `customer_edit.save`）；失败时调用方恢复旧 nonce，编辑页保持可重试。"""
    try:
        return bool((deliver or _out.send)(line_user_id, qa_cards.preview_card(qa, nonce)))
    except Exception:
        logger.warning("[dms] booking preview send failed", exc_info=True)
        return False


__all__ = [
    "CUSTOMER_FIELDS",
    "DmsBookingEditError",
    "STATE",
    "geo",
    "load",
    "paints",
    "save",
]
