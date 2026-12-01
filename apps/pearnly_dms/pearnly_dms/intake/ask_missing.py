# -*- coding: utf-8 -*-
"""新客户缺 DMS 必填字段时，在 LINE 对话里逐项补问，补齐后才出新客户卡（用户 2026-12-01 定口径）。

**只在 DMS 那边必填、而这次没识别到时才问**。必填清单（``REQUIRED``，补问与保存守卫共用这一份）取自 DMS 自己的
表单校验：testdms 上 ``cus/component/js/form.js`` 与 ``drfcbc/component/js/form.js`` 为空即拦的栏位里，销售要提供的
那几项——称谓、户籍地址四级（府县区邮编）、门牌、生日；电话在查重前已经问过（现有流程），姓名 / 证号读不出走
识别门槛「无法识别」，都不在这里。客户编号、税号（= 证号）、信用天数、分店由系统自动填。

状态不另立：补问期间会话仍是 ``reviewing``，payload 里多一个 ``ask``（正在问哪一项、候选按钮）。这样编辑页
（``editor.customer_edit``，只认 ``reviewing`` + nonce）不用改就能当兜底，nonce 轮换、过期规则照旧。
每答一项换一次 nonce，旧按钮点了即过期。新发身份证照片 → ``flow.handle_image`` 把会话并回 ``collecting``，
已答的项随之丢弃（以新图为准）。全程不调识别；地址、称谓只读本地完整快照。

文案（用户定模板，不说原因、只说要什么）：首问不带按钮；「对不上 / 请重新输入」那类回复带一个原生快捷按钮
「แก้ไข」通往编辑页，答不上的人有兜底可走。
"""

from __future__ import annotations

import logging
import secrets
from typing import Any, Dict, List, Optional, Tuple

from pearnly_core import line_session as store
from pearnly_dms.intake import address_text
from pearnly_dms.intake import draft as draft_mod
from pearnly_dms.intake.birthday_text import parse_birthday
from pearnly_dms.line import cards

#: DMS 必填、销售要提供的字段；顺序即补问顺序（用户 2026-12-01 定：称谓 → 区县府 → 邮编 → 门牌 → 生日）。
REQUIRED = ("prefix_id", "address", "zipcode_id", "house_no", "birthday_be")
_GEO = ("province_id", "district_id", "subdistrict_id")
#: LINE 快捷按钮最多 13 个；候选更多时不列按钮，请销售打得更具体。
MAX_CHOICES = 13
#: 称谓按钮里常用的排前面（其余按主档顺序补满 13 个）。
_COMMON_PREFIXES = ("นาย", "นาง", "นางสาว", "เด็กชาย", "เด็กหญิง")

ACT_ANSWER = "ask_answer"
logger = logging.getLogger(__name__)


def _s(value: Any) -> str:
    return str(value or "").strip()


def missing(draft: Dict[str, Any]) -> List[str]:
    """``draft`` 里还缺的 DMS 必填项（按补问顺序）。纯函数。"""
    d = draft or {}
    out = []
    for field in REQUIRED:
        if field == "address":
            empty = not all(_s(d.get(key)) for key in _GEO)
        elif field == "zipcode_id":
            # 区县府还没定时邮编无从选起，先问地址；地址定下后邮编唯一会自动补上。
            empty = all(_s(d.get(key)) for key in _GEO) and not _s(d.get("zipcode_id"))
        elif field == "birthday_be":
            empty = parse_birthday(_s(d.get("birthday_be"))) is None
        else:
            empty = not _s(d.get(field))
        if empty:
            out.append(field)
    return out


# ── 问句 ───────────────────────────────────────────────────────────────────
def _qr(label: str, data: str) -> Dict[str, Any]:
    return {"type": "postback", "label": label[:20], "data": data, "displayText": label}


def _edit_action(nonce: str) -> Dict[str, Any]:
    return cards._edit_button(nonce)["action"]


def message(ask: Dict[str, Any], nonce: str, *, again: bool = False) -> Dict[str, Any]:
    """当前这一问的 LINE 消息。``again`` = 上一答对不上 / 认不出：换「重新输入」那句并带「แก้ไข」按钮。"""
    field = ask["field"]
    choices = ask.get("choices") or []
    actions = [_qr(c["label"], cards._data(ACT_ANSWER, nonce=nonce, f=field, v=c["id"])) for c in choices]
    if field == "prefix_id":
        text = cards._t("TXT_ASK_PREFIX")
    elif field == "address":
        if choices:
            text = cards._t("TXT_PICK_SUBDISTRICT")
        else:
            text = cards._t("TXT_ADDRESS_NOT_FOUND" if again else "TXT_ASK_ADDRESS")
    elif field == "zipcode_id":
        text = cards._t("TXT_PICK_ZIPCODE")
    elif field == "house_no":
        text = cards._t("TXT_ASK_HOUSE_NO")
    else:
        text = cards._t("TXT_BIRTHDAY_AGAIN" if again else "TXT_ASK_BIRTHDAY")
    if again:
        actions = actions[:MAX_CHOICES - 1] + [_edit_action(nonce)]
    if not actions:
        return {"type": "text", "text": text}
    return {"type": "text", "text": text,
            "quickReply": {"items": [{"type": "action", "action": a} for a in actions[:MAX_CHOICES]]}}


# ── 取主档（只读本地完整快照） ───────────────────────────────────────────────
def _directory(payload: Dict[str, Any], user_id: str):
    from pearnly_dms.ocr.ocr_service import resolve_dms_endpoint
    from pearnly_dms.snapshots.directory import Directory

    endpoint = resolve_dms_endpoint(user_id, payload.get("endpoint_id"))
    return Directory(endpoint) if endpoint else None


def _prefix_choices(directory) -> List[Dict[str, str]]:
    rows = [(str(r[0]), str(r[1])) for r in (directory.list_prefixes() or []) if r and r[0]]
    common = [r for name in _COMMON_PREFIXES for r in rows if r[1] == name]
    rest = [r for r in rows if r not in common]
    return [{"id": rid, "label": label} for rid, label in (common + rest)[:MAX_CHOICES]]


def _geo_for_summary(directory, d: Dict[str, Any]) -> Dict[str, Any]:
    geo = {"provinces": directory.list_geo("provinces")}
    for level, parent in (("districts", "province_id"), ("subdistricts", "district_id"), ("zipcodes", "subdistrict_id")):
        geo[level] = directory.list_geo(level, _s(d.get(parent))) if _s(d.get(parent)) else []
    return geo


def _ask_for(field: str, directory, d: Dict[str, Any]) -> Dict[str, Any]:
    if field == "prefix_id":
        return {"field": field, "choices": _prefix_choices(directory)}
    if field == "zipcode_id":
        rows = directory.list_geo("zipcodes", _s(d.get("subdistrict_id")))
        return {"field": field, "choices": address_text.zip_choices(rows)[:MAX_CHOICES]}
    return {"field": field, "choices": []}


def _settle_zipcode(directory, d: Dict[str, Any]) -> None:
    """区县府刚定下：这个镇在主档里只有一个邮编就直接补（与 `geo_matching.resolve` 同一条确定性例外）。"""
    if all(_s(d.get(k)) for k in _GEO) and not _s(d.get("zipcode_id")):
        only = address_text.unique_zip(directory.list_geo("zipcodes", _s(d.get("subdistrict_id"))))
        if only:
            d["zipcode_id"] = only


def next_step(payload: Dict[str, Any], directory, nonce: str = "") -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """按当前草稿决定下一步：还缺 → 下一问；不缺 → 新客户卡。返回 ``(新 payload, 消息)``。

    ``nonce`` 给了就用它（编辑页保存时 nonce 由保存那一侧轮换并回给页面），否则这里换一个新的。"""
    d = dict(payload.get("draft") or {})
    _settle_zipcode(directory, d)
    geo = _geo_for_summary(directory, d)
    d["zipcode"] = draft_mod.geo_name(geo, "zipcode_id", d.get("zipcode_id", "")) if _s(d.get("zipcode_id")) else ""
    summary = draft_mod.build_summary(d, geo)
    nonce = nonce or secrets.token_hex(8)
    new = {**payload, "draft": d, "summary": summary, "nonce": nonce}
    gaps = missing(d)
    if gaps and gaps[0] == "zipcode_id" and not directory.list_geo("zipcodes", _s(d.get("subdistrict_id"))):
        gaps = gaps[1:]  # 主档里这个镇没有邮编可选：不问一句选不了的话，交给卡片上的保存守卫 / 编辑页
    if not gaps:
        new.pop("ask", None)
        return new, cards.new_customer_card(summary, nonce)
    new["ask"] = _ask_for(gaps[0], directory, d)
    return new, message(new["ask"], nonce)


def begin(payload: Dict[str, Any], user_id: str, nonce: str = "") -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """新客户出卡前调用：缺必填 → ``(带 ask 的 payload, 第一问)``；不缺或读不到主档 → ``(payload, None)``，照旧出卡。"""
    if not missing(payload.get("draft") or {}):
        return payload, None
    try:
        directory = _directory(payload, user_id)
        if directory is None:
            return payload, None
        return next_step(payload, directory, nonce or str(payload.get("nonce") or ""))
    except Exception:  # noqa: BLE001 — 读不到快照（生成中 / 不完整）不能让新客户卡也发不出：照旧出卡，保存守卫仍在
        logger.warning("[dms ask] 补问读主档失败，照旧出卡", exc_info=True)
        return payload, None


# ── 回答 ───────────────────────────────────────────────────────────────────
def _apply(field: str, value: str, d: Dict[str, Any], ask: Dict[str, Any], directory) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """把一个回答并进草稿。返回 ``(收下了没有, 仍要选的 ask)``：收下 → (True, None)；要从候选里选 → (False, 新 ask)；
    对不上 → (False, None)。"""
    value = _s(value)
    if not value:
        return False, None
    if field == "prefix_id":
        hit = next((c for c in ask.get("choices") or [] if value in (c["id"], c["label"])), None)
        if hit is None:
            rows = [(str(r[0]), str(r[1])) for r in (directory.list_prefixes() or []) if r and r[0]]
            hit = next(({"id": i, "label": n} for i, n in rows if value in (i, n)), None)
        if hit is None:
            return False, None
        d["prefix_id"], d["prefix_name"] = hit["id"], hit["label"]
        return True, None
    if field == "address":
        picked = next((c for c in ask.get("choices") or [] if value == c["id"]), None)
        if picked is not None:
            paths = [picked["path"]]
        else:
            paths = address_text.match_answer(value, directory.list_geo("provinces"), directory.list_geo)
        if len(paths) == 1 and (picked is not None or not paths[0].get("near")):
            for key in (*_GEO, "zipcode_id"):
                d[key] = paths[0].get(key, "") if key != "zipcode_id" else ""
            return True, None
        if 1 <= len(paths) <= MAX_CHOICES:  # 多个候选，或只差一个字才对上的那一个：都让销售点按钮确认
            return False, {"field": field, "choices": [
                {"id": p["subdistrict_id"], "label": address_text.button_label(p), "path": p} for p in paths]}
        return False, None
    if field == "zipcode_id":
        hit = next((c for c in ask.get("choices") or [] if value in (c["id"], c["label"])), None)
        if hit is None:
            return False, None
        d["zipcode_id"] = hit["id"]
        return True, None
    if field == "house_no":
        d["house_no"] = value[:120]
        return True, None
    birthday = parse_birthday(value)
    if birthday is None:
        return False, None
    d["birthday_be"] = birthday
    return True, None


def answer(binding: dict, line_user_id: str, sess: dict, value: str, *, field: str = "",
           nonce: str = "") -> Optional[Dict[str, Any]]:
    """收一个回答（打字或按钮），写会话（带版本检查），返回要回的消息；会话已变 / 不在补问 → None。"""
    payload = dict((sess or {}).get("payload") or {})
    ask = payload.get("ask")
    if (sess or {}).get("state") != "reviewing" or not ask:
        return None
    if nonce and not store.verify_nonce(sess, nonce, "reviewing"):
        return {"type": "text", "text": cards.TXT_EXPIRED}
    if field and field != ask.get("field"):
        return {"type": "text", "text": cards.TXT_EXPIRED}
    try:
        directory = _directory(payload, str(binding.get("user_id") or ""))
        if directory is None:
            return {"type": "text", "text": cards.TXT_NO_ENDPOINT}
        d = dict(payload.get("draft") or {})
        taken, choose = _apply(ask["field"], value, d, ask, directory)
        if taken:
            new, msg = next_step({**payload, "draft": d}, directory)
    except Exception:  # noqa: BLE001 — 主档读失败：不改会话，请他稍后再答（与查重失败同一句）
        logger.warning("[dms ask] 补问读主档失败", exc_info=True)
        return {"type": "text", "text": cards.TXT_LOOKUP_FAIL}
    if not taken:
        nonce_new = secrets.token_hex(8)
        new = {**payload, "nonce": nonce_new, "ask": choose or ask}
        msg = message(new["ask"], nonce_new, again=choose is None)
    if not store.replace_session_snapshot(line_user_id, sess, "reviewing", new):
        return None
    return msg


def asking(sess: Optional[dict]) -> bool:
    return (sess or {}).get("state") == "reviewing" and bool(((sess or {}).get("payload") or {}).get("ask"))
