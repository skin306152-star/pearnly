# -*- coding: utf-8 -*-
"""DMS LINE 对话流**状态机**：拍身份证 + 输手机号 → 三分支 → 确认 → 写客户档。

**确定性状态机，零自由文本理解**（老产品的原话）：用户每一步要么发图、要么发手机号、
要么点卡片按钮，没有"猜他想干什么"的地方。

状态只有两个：`collecting`（集料）→ `reviewing`（候审）。会话态存在
`Pearnly LINE Session`（见 `pearnly_core/line_session.py`）。

### 三条支线都已接线（曾经标过"未搬"，2026-09-21 复核后改正）

这段注释一度写着"菜单层/审批流/订车逐问还没搬"，与代码不符，会误导维护（见
`docs/work/2026-09-20-ssdnodes-migration.md` 的差异台账）。**现在的实际落点**：

1. **菜单分叉**：`mode` 仍由 `pearnly_dms.menu.menu_flow` 写进会话，建档后的分叉在
   `menu_flow.after_customer_saved`（`booking`/缺省 → 接着订车；`customer` → 只收尾）。
3. **订车逐问**：入口就在上面的 `after_customer_saved` → `booking_qa.start`。

`exact` 且无差异时出"用旧资料"卡（老产品直拍路径的行为，未变）。

识别和最终外部写入仍走后台任务；查重只读完整本地快照，在当前 webhook 内完成。
（老产品是 spawn 后台 + start_loading + push 结果，同一个思路）。
"""

from __future__ import annotations

import json
import logging
import secrets
from typing import Any, Dict, List, Optional

import frappe

from pearnly_core import line
from pearnly_core import line_session as store
from pearnly_dms.line import cards as cards
from pearnly_dms.intake import draft as draft
from pearnly_dms.intake import ask_missing
from pearnly_dms.intake import scan as id_scan
from pearnly_dms.intake import service as dms_intake
from pearnly_dms.ocr import ocr_review as ocr_review
from pearnly_dms.ocr import ocr_service as _id_ocr
from pearnly_dms.ocr import timing as ocr_timing
from pearnly_dms.line import out as out
from pearnly_dms.line.identity import matches as current_binding
from pearnly_dms.config import pacing as dms_retry
from pearnly_dms import i18n

logger = logging.getLogger(__name__)

# 建单/新建时写满的地址块键（与网页确认页逐键同形）
_ADDR_BLOCK_KEYS = (
    "house_no",
    "building",
    "floor",
    "room",
    "village",
    "moo",
    "soi",
    "road",
    "province_id",
    "district_id",
    "subdistrict_id",
    "zipcode_id",
)
# 新建客户的身份字段键（与网页 create 分支同形）
_CREATE_ID_KEYS = ("prefix_id", "name", "people_id", "tax_id", "birthday_be", "phone")


# ── LINE 出口小工具（老产品的 _out 那一层） ────────────────────────────────
def _push(line_user_id: str, text: str, reply_token: str = "") -> None:
    """纯文本出口。**带上令牌就先试免费回覆**（见 `line.reply_or_push`）。"""
    with ocr_timing.stage("line_reply"):
        out.push_or_reply_text(line_user_id, text, reply_token)


def _reply(reply_token: str, text: str) -> None:
    line.reply(reply_token, [{"type": "text", "text": text}])


def _send(line_user_id: str, message: Dict[str, Any], reply_token: str = "") -> None:
    """结构化出口（卡片）。同样**令牌优先**。"""
    with ocr_timing.stage("line_reply"):
        out.send(line_user_id, message, reply_token)


def _enqueue(job: str, fn, *args) -> None:
    """把重活丢后台。webhook 必须立刻返回，否则 LINE 会超时重发。

    ⚠️ **参数必须按形参名传**。后台 worker 是 `method(**kwargs)`（frappe 的
    `background_jobs.execute_job`），这里原来写成 `arg0/arg1/...`，看着像位置参数，
    实际会在 worker 里 `TypeError` —— webhook 这边只看到"已入队"，用户那边表现为
    **发完照片一直没有回卡**，从日志之外看不出是谁的错。所以按函数签名映射。

    实现在 `dms_out.enqueue`（LINE 出口那一层，老产品的 `_out.make_spawn` 同位置），
    这样别的流（订车执行体）用同一套，不必各写一份。
    """
    try:
        out.enqueue(job, fn, *args)
    except Exception:
        # 入队失败不能静默：用户会一直等一张永远不来的卡
        logger.exception("[dms flow] 后台任务入队失败")
        raise


# ── webhook 入口 ───────────────────────────────────────────────────────────
def handle_image(binding: dict, line_user_id: str, message_id: str,
                 reply_token: str = "") -> None:
    """绑定用户发图片 → 后台走识别。

    `reply_token` **一定要带进后台任务**：识别那几秒通常还在令牌有效期内，结果卡因此能
    走免费回覆而不是计费推播（2026-09-23 省额度）。
    """
    if not message_id:
        return
    merge_session(binding, line_user_id, {"pending_image": message_id}, keep=("phone", "mode"))
    _enqueue("image", process_image, binding, line_user_id, message_id, reply_token)


def handle_postback(binding: dict, line_user_id: str, reply_token: str, postback: dict) -> None:
    """确认按钮：核对 nonce → 清 nonce（防双写）→ 执行。"""
    from urllib.parse import parse_qs

    pb = {k: v[0] for k, v in parse_qs(postback.get("data") or "").items()}
    action = pb.get("action")

    # 等结果的「查看结果」：回存着的结果或此刻还在录入（`line.out.show_result`，按这次动作的键 ``k``）。
    if action == cards.ACT_SHOW_RESULT:
        out.show_result(line_user_id, reply_token, pb.get("k") or "")
        return

    # 逐问按钮（`data="qa:<action>[:<value>]"`）直接归逐问状态机；
    # datetimepicker 选中的日期在 `postback.params` 里，一并带过去。
    if str(postback.get("data") or "").startswith("qa:"):
        from pearnly_dms.booking.conversation import booking_qa as booking_qa

        booking_qa.handle_postback(
            binding["tenant_id"],
            line_user_id,
            postback.get("data") or "",
            postback.get("params") or {},
            reply_token,
        )
        return

    # 订车阶段的预览确认 / 取消 / 重试归建单执行体（客户档的写档动作留本文件）。
    from pearnly_dms.booking.conversation import booking_flow as booking_flow

    if action in booking_flow.BOOKING_ACTIONS:
        booking_flow.handle_postback(binding, line_user_id, reply_token, action, pb)
        return

    # 开单回执差异卡的「更新资料 / 使用原资料」（「修改」是编辑页链接，不经这里）。
    from pearnly_dms.booking.conversation import review_fix

    if action in review_fix.ACTIONS:
        review_fix.handle_postback(binding, line_user_id, reply_token, action, pb)
        return

    sess = store.get_session(line_user_id)
    payload = (sess or {}).get("payload") or {}

    # 查询那一族（含菜单第 5 项）：自己的状态与权限门都在 `query_flow` 里。
    from pearnly_dms.query import query_flow as query_flow

    if action in query_flow.QUERY_ACTIONS:
        query_flow.handle_postback(binding, line_user_id, reply_token, action, pb, sess)
        return

    if action == cards.ACT_RESET:
        store.clear_session(line_user_id)
        _reply(reply_token, cards.TXT_RESET)
        return

    # 菜单层：选菜单项 / 建档后继续订车 / 重拍。**不消费 nonce**，须在下方的写档守卫之前。
    from pearnly_dms.menu import menu_flow as menu_flow

    if action in menu_flow.MENU_ACTIONS:
        menu_flow.handle_postback(binding, line_user_id, reply_token, action, pb, sess)
        return

    # Unmatched OCR geography stays empty. Do not consume the edit nonce before
    # rejecting an incomplete write.
    # 拒绝的话术**必须说清是缺地址**：2026-09-25 实测里操作员在这里被
    # 「所选项目已不在主档」误导，以为 DMS 那边把数据删了 —— 真实原因只是编辑页里
    # 地址没选全（多半是邮编那格）。缺项照旧不写入，只是改成能照着做的话。
    # 相似候选里点了某一位 / 点了「新客户」：**先出主档卡**（差异卡 / 新客户卡），确认了才写
    # （用户 2026-10-29：写主档之前必有主档卡；原来点了就直接写 DMS）。只校验不消费 nonce。
    if action == cards.ACT_PICK:
        _claim_review(binding, line_user_id, reply_token, pb, sess)
        return
    if action == cards.ACT_CHOOSE_NEW:
        _new_customer_review(binding, line_user_id, reply_token, pb, sess)
        return

    # 补问的候选按钮（称谓 / 镇 / 邮编）：只校验不消费 nonce，答完换新 nonce（`intake.ask_missing`）。
    if action == ask_missing.ACT_ANSWER:
        reply = ask_missing.answer(binding, line_user_id, sess, str(pb.get("v") or ""),
                                   field=str(pb.get("f") or ""), nonce=str(pb.get("nonce") or ""))
        if reply is not None:
            _send(line_user_id, reply, reply_token)
        return

    # 新客户保存前仍缺 DMS 必填（例如编辑页里没填全）：接着在对话里问，不再只叫人去编辑页。
    if (action == cards.ACT_CREATE and payload.get("scenario") == "none"
            and ask_missing.missing(payload.get("draft") or {})):
        if not store.verify_nonce(sess, pb.get("nonce"), "reviewing"):
            _reply(reply_token, cards.TXT_EXPIRED)
            return
        try:
            directory = ask_missing._directory(payload, str(binding.get("user_id") or ""))
            asked = ask_missing.next_step(payload, directory) if directory is not None else None
        except Exception:  # noqa: BLE001 — 读不到本地快照：照旧走下面的保存守卫（缺地址 / 称谓叫人去编辑页）
            logger.warning("[dms flow] 补问读主档失败，照旧走保存守卫", exc_info=True)
            asked = None
        if asked is not None:
            new, question = asked
            if store.replace_session_snapshot(line_user_id, sess, "reviewing", new):
                _send(line_user_id, question, reply_token)
            return

    # 称谓同理（2026-10-29 ris 实案）：写进去的客户档缺称谓、缺户籍地址，DMS 表单校验必拦；
    # 认领 / 更新时 DMS 里空着的先用这次草稿补（`draft.master_gaps`），补不出才交编辑页。
    gap = _write_gap(action, payload, pb)
    if gap:
        if not store.verify_nonce(sess, pb.get("nonce"), "reviewing"):
            _reply(reply_token, cards.TXT_EXPIRED)
            return
        _send(line_user_id, cards.edit_entry_message(
            pb["nonce"], notice=dms_intake.friendly(gap, lang=i18n.line_lang())
        ), reply_token)
        return

    if action == cards.ACT_KEEP:
        # 零写入不等于零后果：它会接着开订车逐问。nonce **只校验不消费**，
        # 否则翻聊天记录点任意一张旧卡都能白开一轮会话。
        if not store.verify_nonce(sess, pb.get("nonce")):
            _reply(reply_token, cards.TXT_EXPIRED)
            return
        # 不再先回一句「ใช้ข้อมูลเดิมต่อ」：按钮的 displayText 已经在聊天里显示了用户点的字，
        # 再回一句等于把按钮文字回显一遍（2026-10 录制实测）。令牌留给真正的结果。
        # 保留旧数据 = **零写入**。差异卡进订车时必须把 DMS 主档快照传下去，
        # 不能展示本次输入的新值、最终建单却重读旧值。
        menu_flow.after_customer_saved(
            binding,
            line_user_id,
            endpoint_id=str(payload.get("endpoint_id") or ""),
            customer_id=str(payload.get("customer_id") or ""),
            draft=payload.get("master_draft") or payload.get("draft") or {},
            mode=str(payload.get("mode") or ""),
            same_data=True,
            summary=payload.get("master_summary") or payload.get("summary"),
            reply_token=reply_token,
        )
        return

    # 编辑：线上早把"LINE 里逐字段改"退役了 —— 点 [แก้ไข] 就是**打开浏览器编辑页**。
    # 与 `ACT_KEEP` 同理，**只校验不消费 nonce**（用户可能来回点几次），所以也必须排在
    # 下面的写档守卫之前。
    if action == cards.ACT_EDIT:
        _open_browser_editor(line_user_id, reply_token, pb, sess)
        return

    # 连不上 DMS 时那颗「重试」：**不消费 nonce**（要重跑的是同一件事，会话里记着），
    # 所以和 `ACT_EDIT` 一样必须排在下面对写档 nonce 的守卫之前。
    if action == cards.ACT_RETRY:
        _run_retry(binding, line_user_id, reply_token, sess)
        return

    # 写动作：确认守卫（reviewing 态 + nonce 吻合）**原子清 nonce**；不符/过期 → 绝不写。
    # 清掉之后同一个 nonce 的第二次点击必然 mismatch（防双击双写）。
    payload = store.consume_nonce(line_user_id, "reviewing", pb.get("nonce"))
    if payload is None:
        _reply(reply_token, cards.TXT_EXPIRED)
        return

    if action == cards.ACT_CREATE:
        _enqueue("create", write_create, binding, line_user_id, payload, 1, reply_token)
    elif action == cards.ACT_UPDATE:
        _enqueue("update", write_update, binding, line_user_id, payload, 1, reply_token)
    else:
        _reply(reply_token, cards.TXT_EXPIRED)


def _claim_review(binding: dict, line_user_id: str, reply_token: str, pb: Dict[str, Any],
                  sess: Optional[dict]) -> None:
    """相似候选里点了某一位：按那一位在 DMS 里的现值出差异卡（证号、补上的称谓 / 地址等逐项列出）。

    现值用候选卡上那一份（列卡时读到的；同名拒收后列的是当场直读的），与写入时三方合并的基准
    同一份。只读本地快照，不写 DMS；确认「更新」后才写（与证号命中的老客户同一条路）。"""
    payload = (sess or {}).get("payload") or {}
    cid = str(pb.get("cid") or "")
    selected = next((c for c in payload.get("candidates") or [] if str(c.get("customer_id")) == cid), None)
    if (not store.verify_nonce(sess, pb.get("nonce"), "reviewing") or selected is None
            or not isinstance(selected.get("baseline"), dict)):
        _reply(reply_token, cards.TXT_EXPIRED)
        return
    id_card = payload.get("id_card") or {}
    phone = str(payload.get("phone") or "")
    ep_name = str(payload.get("endpoint_id") or "")
    with ocr_timing.stage("local_lookup"):
        res = dms_intake.recognize_lookup(
            ep_name,
            people_id=id_card.get("people_id", ""),
            name=id_card.get("name") or "",
            ocr_address=id_card.get("address") or {},
            phone=phone,
            claim={"customer_id": cid, "fields": selected["baseline"]},
        )
    frappe.db.commit()
    if not current_binding(binding, line_user_id) or store.get_session(line_user_id) != sess:
        return
    if not res.get("ok"):
        fr = res.get("error_friendly") or {}
        _push(line_user_id, fr.get(i18n.line_lang()) or cards.TXT_LOOKUP_FAIL, reply_token)
        return
    _publish_review(binding, line_user_id, sess, res, id_card=id_card, phone=phone, ep_name=ep_name,
                    mode=str(payload.get("mode") or ""), id_card_mid=payload.get("id_card_mid"),
                    reply_token=reply_token, claim=True)


def _new_customer_review(binding: dict, line_user_id: str, reply_token: str, pb: Dict[str, Any],
                         sess: Optional[dict]) -> None:
    """相似候选里点了「新客户」：先出新客户卡（与查无此人时同一张），点「保存新客户」才写。"""
    payload = (sess or {}).get("payload") or {}
    if not store.verify_nonce(sess, pb.get("nonce"), "reviewing") or not payload.get("summary"):
        _reply(reply_token, cards.TXT_EXPIRED)
        return
    nonce = secrets.token_hex(8)
    review = {**{k: v for k, v in payload.items() if k != "candidates"}, "scenario": "none", "nonce": nonce}
    card = cards.new_customer_card(payload["summary"], nonce)
    review, first_question = ask_missing.begin(review, str(binding.get("user_id") or ""))
    if store.replace_session_snapshot(line_user_id, sess, "reviewing", review):
        _send(line_user_id, first_question or card, reply_token)


def _write_gap(action: str, payload: dict, pb: Dict[str, Any]) -> str:
    """点「新建 / 更新」时，这一笔写进 DMS 的客户档是否缺称谓或户籍地址：缺项码，或空串。

    新建与更新照旧要求草稿四级地址齐全（原守卫）；新建的称谓只能来自草稿；更新（含认领后的
    差异卡）看 DMS 现值（`customer_baseline`），空着的用草稿补得上就不算缺。"""
    d = payload.get("draft") or {}
    if action in {cards.ACT_CREATE, cards.ACT_UPDATE} and any(
        not str(d.get(key) or "").strip()
        for key in ("province_id", "district_id", "subdistrict_id", "zipcode_id")
    ):
        return "ERR_DMS_ADDRESS_INCOMPLETE"
    if action == cards.ACT_CREATE:
        return draft.master_gaps(None, d)[1]
    if action != cards.ACT_UPDATE:
        return ""
    baseline = payload.get("customer_baseline")
    # 没有现值可比（旧会话）：不在这里拦，交给下面的守卫与写入层。
    return draft.master_gaps(baseline, d)[1] if isinstance(baseline, dict) else ""


# ── 编辑入口（线上行为：开浏览器编辑页，不再逐字段问） ─────────────────────
def _open_browser_editor(
    line_user_id: str, reply_token: str, pb: Dict[str, Any], sess: Optional[dict]
) -> None:
    """回一个"打开编辑页"的按钮；历史编辑态先退役再开页。

    照搬老产品 `services/line_dms/customer_edit_entry.py`：

    · 只有 `reviewing`（当前）与 `editing`（**老产品的历史态**）两张卡认；
      别的态/过期 nonce → 说过期，绝不静默当成功。
    · `editing` 态进来时**保留草稿、只把 nonce 换掉**再开页：用户在 LINE 里打了一半的
      文字不能因为"这条链退役了"就丢掉（那是老产品的原话与做法）。
    · 拿不到编辑页地址（没配 LIFF 也没站点地址）→ **说一句"打不开，请重来"**，
      不给一个按不动的按钮。
    """
    state = (sess or {}).get("state")
    nonce = str(pb.get("nonce") or "")
    if state not in {"reviewing", "editing"} or not store.verify_nonce(sess, nonce, state):
        _reply(reply_token, cards.TXT_EXPIRED)
        return
    if state == "editing":
        payload = {
            key: value
            for key, value in ((sess or {}).get("payload") or {}).items()
            if key != "editing_field"
        }
        payload["nonce"] = secrets.token_hex(8)
        store.set_session(line_user_id, "reviewing", payload)
        nonce = str(payload["nonce"])

    from pearnly_dms.editor import edit_link as dms_edit_link

    if not dms_edit_link.url(nonce, customer=True):
        _reply(reply_token, cards.TXT_EDIT_UNAVAILABLE)
        return
    line.reply(reply_token, [cards.edit_entry_message(nonce)])


# ── collecting：识别 ───────────────────────────────────────────────────────
@ocr_timing.traced("line_id_card")
def process_image(binding: dict, line_user_id: str, message_id: str,
                  reply_token: str = "") -> None:
    """下载 + 识别身份证。成功存 id_card；材料齐了自动查重。"""
    if not _image_draft(binding, line_user_id, message_id):
        return {"cancelled": "draft_changed"}
    # 续一次"正在输入"与下载、识别同时进行；回复在任务结束时才发出，发出前先等动画请求落地。
    with ocr_timing.stage("loading"):
        loading_sent = out.start_loading_background(line_user_id)
    try:
        return _recognize_image(binding, line_user_id, message_id, reply_token)
    finally:
        with ocr_timing.stage("loading"):
            loading_sent()


def _recognize_image(binding, line_user_id, message_id, reply_token):
    user_id = binding["user_id"]
    try:
        from pearnly_core.execution import inputs
        maximum = _id_ocr.MAX_ID_CARD_MB * 1024 * 1024
        with ocr_timing.stage("download"):
            if message_id.startswith(id_scan.PREFIX):
                # 扫描页直传的照片：已在本站点，不经 LINE 下载。
                loader = lambda: id_scan.read(message_id, line_user_id)  # noqa: E731
            else:
                loader = lambda: out.download_image(message_id, maximum)  # noqa: E731
            content = inputs.read(message_id, loader, maximum)
    except line.MediaTooLarge:
        _push(line_user_id, ocr_error_text(_id_ocr.DmsOcrError(
            "ocr.file_too_large", 400, {"mb": _id_ocr.MAX_ID_CARD_MB})), reply_token)
        return {"failed": "image_too_large", "notified": True}
    if not content:
        if _image_draft(binding, line_user_id, message_id):
            _send(line_user_id, id_scan.prompt(cards.TXT_BLURRY), reply_token)
        return {"failed": "image_unavailable", "notified": True}
    try:
        endpoint_id, ocr = _recognized(user_id, content, message_id)
    except _id_ocr.DmsOcrError as exc:
        frappe.db.commit()
        if _image_draft(binding, line_user_id, message_id):
            _push(line_user_id, ocr_error_text(exc), reply_token)
        return {"failed": exc.code, "notified": True}

    frappe.db.commit()  # Re-read current binding after a potentially slow OCR request.
    expected = _image_draft(binding, line_user_id, message_id)
    if not expected:
        return {"cancelled": "draft_changed"}
    if ocr.get("needs_review"):
        # 读不清 / 校验位对不上 → 打回，按**真实原因**说话；不查重
        _send(line_user_id, id_scan.prompt(ocr_review.review_text(ocr.get("missing_fields") or [])), reply_token)
        return {"cancelled": "review_required"}

    id_card = _id_ocr.editable_id_card(ocr["id_card"])
    written = {}

    def merge(current):
        # 串行块里加锁读到的此刻会话：仍在收这张图（最后一张为准）才把身份证并进去；识别期间刚到的手机号照样留着
        # （④ 第二期：以前按识别前读到的那份整份比对，期间来了手机号就判「草稿变了」，已付费的结果被丢掉）
        if ((current or {}).get("state") != "collecting"
                or ((current or {}).get("payload") or {}).get("pending_image") != message_id):
            return None
        old = current.get("payload") or {}
        payload = {k: old[k] for k in ("phone", "mode") if old.get(k)}
        payload.update(id_card=id_card, endpoint_id=endpoint_id, id_card_mid=message_id)
        written.update(payload)
        return "collecting", payload

    if not current_binding(binding, line_user_id):
        return {"cancelled": "draft_changed"}
    store.update_session(line_user_id, merge)
    if not written:
        return {"cancelled": "draft_changed"}
    if written.get("phone"):
        run_dedup(binding, line_user_id, id_card, written["phone"], endpoint_id, reply_token=reply_token)
    else:
        _push(line_user_id, cards.TXT_ASK_PHONE, reply_token)


# 身份证识别结果的检查点（执行器 `execution.work.checkpoint`，按行存、自己提交；同 ERP LINE 收单的写法）：识别付过费之后记会话撞冲突、
# 进程中途没了，任务重跑从这里取回，不再付费识别。状态用产品自己的「terminal」，不算进付费调用计数。
RESULT_CHECKPOINT = "dms.id_card.result"
RESULT_STATE = "terminal"


def _recognized(user_id, content, message_id):
    """这张身份证的识别结果 ``(endpoint_id, ocr)``（扣费参考号固定 `idcard:line:<消息号>`）：本次任务有检查点就取回。"""
    from pearnly_core.execution import work

    saved = work.checkpoint(RESULT_CHECKPOINT)
    if saved and saved.get("state") == RESULT_STATE and isinstance(saved.get("body"), dict):
        return str(saved["body"].get("endpoint_id") or ""), dict(saved["body"].get("ocr") or {})
    ep, ocr, _ = _id_ocr.recognize_id_card(
        user_id, content, f"line_{message_id}.jpg", "", None,
        billing_reference=f"idcard:line:{message_id}",
    )
    endpoint_id = str((ep or {}).get("id") or "")
    work.checkpoint(RESULT_CHECKPOINT, RESULT_STATE,
                    json.loads(json.dumps({"endpoint_id": endpoint_id, "ocr": ocr}, ensure_ascii=False, default=str)))
    return endpoint_id, ocr


def _image_draft(binding, line_user_id, message_id):
    sess = store.get_session(line_user_id)
    if (current_binding(binding, line_user_id) and (sess or {}).get("state") == "collecting"
            and ((sess or {}).get("payload") or {}).get("pending_image") == message_id):
        return sess
    return None


# ── collecting → reviewing：查重四分支 ─────────────────────────────────────
def run_dedup(
    binding: dict,
    line_user_id: str,
    id_card: dict,
    phone: str,
    endpoint_id: Optional[str],
    attempt: int = 1,
    reply_token: str = "",
) -> None:
    # Cache-only: no extra LINE loading request before the immediate result card.
    user_id = binding["user_id"]
    sess = store.get_session(line_user_id)
    sess_payload = (sess or {}).get("payload") or {}
    if ((sess or {}).get("state") != "collecting" or sess_payload.get("id_card") != id_card
            or sess_payload.get("phone") != phone):
        return
    mode = str(sess_payload.get("mode") or "")
    id_card_mid = sess_payload.get("id_card_mid")

    ep_name = endpoint_id or _id_ocr.resolve_dms_endpoint(user_id, None)
    if isinstance(ep_name, dict):
        ep_name = ep_name.get("name")
    if not ep_name:
        _push(line_user_id, cards.TXT_NO_ENDPOINT, reply_token)
        return

    # 台账仅为漏档提示：候选尚未进入完整快照时待同步，不现场按号登录读取。
    tail = str(id_card.get("people_id") or "")[-4:]
    cands = _id_ocr.recent_dms_customer_ids_by_tail(tail)
    with ocr_timing.stage("local_lookup"):
        res = dms_intake.recognize_lookup(
            ep_name,
            people_id=id_card.get("people_id", ""),
            name=id_card.get("name") or "",
            ocr_address=id_card.get("address") or {},
            phone=phone,
            fallback_customer_ids=cands,
            attempt=attempt,
        )
    frappe.db.commit()
    if not current_binding(binding, line_user_id) or store.get_session(line_user_id) != sess:
        return
    if not res.get("ok"):
        fr = res.get("error_friendly") or {}
        _dms_failed(binding, line_user_id, kind="dedup", attempt=attempt,
                    code=res.get("error_code"), text=fr.get(i18n.line_lang()) or cards.TXT_LOOKUP_FAIL,
                    reply_token=reply_token)
        return

    _publish_review(binding, line_user_id, sess, res, id_card=id_card, phone=phone, ep_name=ep_name,
                    mode=mode, id_card_mid=id_card_mid, reply_token=reply_token)


def _publish_review(binding: dict, line_user_id: str, sess: Optional[dict], res: dict, *, id_card: dict,
                    phone: str, ep_name: str, mode: str, id_card_mid: Any, reply_token: str = "",
                    claim: bool = False) -> None:
    """查重结果 → 写主档前的那张卡（新客户卡 / 差异卡 / 资料一致卡）或相似候选，会话进确认态。

    ``claim``：操作员在相似候选里点了某一位（`_claim_review`）——按那一位出差异卡，确认了才写。"""
    scenario = res.get("scenario")
    if res.get("name") and res["name"] != id_card.get("name"):
        # 识别的姓名与主档只差一两个符号 → 按主档（读错一个声调符号不该报成改名）
        id_card = {**id_card, "name": res["name"]}
    field_diffs = res.get("field_diffs") or []
    geo = res.get("geo") or {}
    draft_vals = draft.build_draft(id_card, geo, res.get("prefixes") or [], phone)
    summary = draft.build_summary(draft_vals, geo)
    nonce = secrets.token_hex(8)
    base = {
        "draft": draft_vals,
        "summary": summary,
        "endpoint_id": ep_name,
        "nonce": nonce,
        "field_diffs": [],  # 默认无差异；exact_diff 分支覆写成真 diffs
        "id_card": id_card,
        "phone": phone,
        "mode": mode,
        "id_card_mid": id_card_mid,
    }

    if scenario == "none":
        payload = {**base, "scenario": "none"}
        card = cards.new_customer_card(summary, nonce)
        # 缺 DMS 必填（没识别到的称谓 / 地址 / 门牌 / 生日）→ 先在对话里补问，补齐才出这张卡（`intake.ask_missing`）。
        payload, first_question = ask_missing.begin(payload, str(binding.get("user_id") or ""))
        card = first_question or card
    elif scenario == "exact":
        payload = {**base, "scenario": "exact_diff", "customer_id": res["match"]["customer_id"],
                   "customer_baseline": dict(res["match"].get("current_fields") or {})}
        if claim:
            # 认领：卡上逐项列出这一笔要写进去的——证号，以及 DMS 里空着、用这张身份证补上的
            # 称谓 / 户籍地址（与写入层 `draft.update_fields` 同一份 `master_gaps`）。
            listed = {d["field"] for d in field_diffs}
            current = payload["customer_baseline"]
            field_diffs = field_diffs + [
                {"field": key, "old": str(current.get(key) or ""), "new": value}
                for key, value in draft.master_gaps(current, draft_vals)[0].items()
                if key not in listed and str(current.get(key) or "") != value]
        if field_diffs:
            master_draft, master_summary = draft.master_snapshot(
                (res.get("match") or {}).get("current_fields") or {}
            )
            has_admin = draft.has_admin_creds(ep_name)
            display = draft.display_diffs(field_diffs, geo)
            # 主按钮按写权解出：本人 DMS 账号有写权或花名册是管理员 → 直接更新；否则只给「用旧资料」。
            from pearnly_dms.intake import review as dms_review

            card = dms_review.diff_card(str(binding.get("user_id") or ""), display, has_admin, nonce, summary)
            payload.update(
                field_diffs=field_diffs,
                has_admin=has_admin,
                display_diffs=display,
                master_draft=master_draft,
                master_summary=master_summary,
            )
        else:
            # 菜单层未搬 → 统一走"资料一致"卡（老产品直拍路径就是这样）
            card = cards.same_customer_card(summary, nonce)
    else:  # similar
        cands2 = [
            {
                "customer_id": str(c.get("customer_id") or ""),
                "cuscode": c.get("cuscode", ""),
                "name": c.get("name", ""),
                "people_id": c.get("people_id", ""),
                "baseline": c.get("baseline"),
            }
            for c in (res.get("candidates") or [])
        ]
        payload = {**base, "scenario": "similar", "candidates": cands2}
        card = cards.candidates_message(cands2, nonce)

    if not store.replace_session_snapshot(line_user_id, sess, "reviewing", payload):
        return
    _send(line_user_id, card, reply_token)


def _dms_failed(
    binding: dict,
    line_user_id: str,
    *,
    kind: str,
    attempt: int,
    code: Any,
    text: str,
    retry_payload: Optional[dict] = None,
    reply_token: str = "",
) -> None:
    """连不上对方 DMS 时怎么回话（用户 2026-09-23 口径）。

    · 前两次：**一句文案 + LINE 原生按键**（quick reply 的「重试」），不是卡片；"连不上"
      这时用现有的「连接 DMS 超时或网络异常 · 请稍后重试」（`errors.retry_text`），
      「…请联系管理员」只留给第三次；
    · 第三次：只说「连不上第三方 DMS 系统，请联系管理员」，不再给按键；
    · 不是"连不上"类的失败（对方明确拒绝等）照旧直接说，不给重试 —— 再点几次
      还是同样的拒绝，只会让人白点。

    `kind` 记着"要重跑的是哪件事"（dedup / create / update），点了重试由
    `_run_retry` 按它再跑一次，并把超时按次数拉长（见 `pearnly_dms.config.pacing`）。
    `attempt` 是这一次实际用到的档：写入任务里登录页没打开时系统已自动用下一档再试过
    （`run_logged_in(line_write=True)` 带回的 `login_attempt`），阶梯接着它走。
    """
    if not dms_retry.is_retryable(code):
        _push(line_user_id, text, reply_token)
        return
    # 写 DMS（外部动作）之后再改会话：串行块里加锁读此刻的会话、只动 `dms_retry` 这一键（④ 第二期 L10），
    # 不拿写之前读到的那份整份写回，期间本人在 LINE 上的操作不被盖掉；会话已经没了就不重建
    if dms_retry.clamp(attempt) >= dms_retry.MAX_ATTEMPTS:
        _set_retry(line_user_id, None, "collecting")
        # 第三次仍连不上：只说那一句，不再给按键（文案在错误码表里，与上面那句同源）。
        from pearnly_dms.line.errors import friendly as _friendly

        _push(line_user_id, _friendly("ERR_DMS_UNREACHABLE", lang=i18n.line_lang()), reply_token)
        return
    _set_retry(line_user_id, {"kind": kind, "attempt": dms_retry.clamp(attempt), "payload": retry_payload}, "collecting")
    from pearnly_dms.line.errors import retry_text

    _send(line_user_id, cards.retry_message(retry_text(code, text, i18n.line_lang())), reply_token)


def _offer_check(line_user_id: str, *, kind: str, attempt: int, text: str,
                 retry_payload: dict, reply_token: str = "") -> None:
    """客户写入结果未确认：原文案 + 现有的「重试」按键。

    点了就是原样重跑**同一个请求**：服务端先只读核对 DMS 里写进去没有、绝不重发写入
    （`intake.service.push_idcard_fields`）。核对不费重试次数，所以不计入"第三次就请联系
    管理员"那一档（`check_only`），也不进 `pacing.RETRYABLE`。
    """
    _set_retry(line_user_id, {"kind": kind, "attempt": dms_retry.clamp(attempt),
                              "payload": retry_payload, "check_only": True}, "reviewing")
    _send(line_user_id, cards.retry_message(text), reply_token)


def _set_retry(line_user_id: str, retry: Optional[dict], default_state: str) -> None:
    """（写 DMS 之后）串行块里加锁读此刻的会话，只改 `dms_retry` 这一键；``retry`` 为 None 是去掉它。会话已经没了不重建。"""
    def change(current):
        if not current:
            return None
        payload = dict(current.get("payload") or {})
        if retry is None:
            if "dms_retry" not in payload:
                return None
            payload.pop("dms_retry", None)
        else:
            payload["dms_retry"] = retry
        return str(current.get("state") or default_state), payload

    store.update_session(line_user_id, change)


def _recheck(binding: dict, line_user_id: str, source_session: dict, result: dict,
             reply_token: str = "") -> None:
    """核对确定上次那一笔没写进 DMS（已过原任务时限）：回到查重，发一张新的确认卡；
    操作员再确认才会写（新请求，实时查重、三方合并照旧）。"""
    old = (source_session or {}).get("payload") or {}
    payload = {key: old[key] for key in ("id_card", "phone", "mode", "endpoint_id", "id_card_mid")
               if old.get(key)}
    if not payload.get("id_card") or not payload.get("phone"):
        fr = result.get("error_friendly") or {}
        _push(line_user_id, fr.get(i18n.line_lang()) or cards.TXT_SAVE_FAIL, reply_token)
        return
    if store.replace_session_snapshot(line_user_id, source_session, "collecting", payload):
        run_dedup(binding, line_user_id, payload["id_card"], payload["phone"],
                  payload.get("endpoint_id"), reply_token=reply_token)


def _run_retry(binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict]) -> None:
    """点了「重试」：按会话里记着的那件事重跑一次，尝试次数 +1（超时随之拉长）。

    结果未确认那一种（`check_only`）只是重跑核对：不加次数，也就不会用完。"""
    payload = (sess or {}).get("payload") or {}
    marker = payload.get("dms_retry") or {}
    kind = str(marker.get("kind") or "")
    attempt = dms_retry.clamp(marker.get("attempt") or 1) + (0 if marker.get("check_only") else 1)
    if not kind or attempt > dms_retry.MAX_ATTEMPTS:
        # 没有可重试的事、或已经用完三次 —— 不假装还能再试。
        _reply(reply_token, cards.TXT_EXPIRED)
        return
    payload["dms_retry"] = {**marker, "attempt": attempt}
    store.set_session(line_user_id, str((sess or {}).get("state") or "collecting"), payload)
    if kind == "dedup":
        id_card = payload.get("id_card") or {}
        phone = str(payload.get("phone") or "")
        if not id_card or not phone:
            _reply(reply_token, cards.TXT_EXPIRED)
            return
        _enqueue("dedup", run_dedup, binding, line_user_id, id_card, phone,
                 payload.get("endpoint_id"), attempt, reply_token)
        return
    saved = marker.get("payload") or {}
    if not saved:
        _reply(reply_token, cards.TXT_EXPIRED)
        return
    fn = write_create if kind == "create" else write_update
    _enqueue(kind, fn, binding, line_user_id, saved, attempt, reply_token)


# ── reviewing → 执行写档 ───────────────────────────────────────────────────
def write_create(binding: dict, line_user_id: str, payload: dict, attempt: int = 1,
                 reply_token: str = "") -> None:
    d = payload.get("draft") or {}
    fields = {k: d.get(k, "") for k in _CREATE_ID_KEYS}
    block = {k: d.get(k, "") for k in _ADDR_BLOCK_KEYS}
    addresses = {"": dict(block), "_ct": dict(block), "_sd": dict(block)}
    execute(
        binding,
        line_user_id,
        payload,
        mode="create",
        customer_id=None,
        fields=fields,
        addresses=addresses,
        field_diffs=[],
        attempt=attempt,
        retry_kind="create",
        reply_token=reply_token,
    )


def write_update(binding: dict, line_user_id: str, payload: dict, attempt: int = 1,
                 reply_token: str = "") -> None:
    field_diffs = payload.get("field_diffs") or []
    fields = draft.update_fields(payload)
    execute(
        binding,
        line_user_id,
        payload,
        mode="overwrite",
        customer_id=payload.get("customer_id"),
        fields=fields,
        addresses=payload.get("write_addresses"),
        field_diffs=field_diffs,
        attempt=attempt,
        retry_kind="update",
        reply_token=reply_token,
    )


def execute(
    binding: dict,
    line_user_id: str,
    payload: dict,
    *,
    mode: str,
    customer_id: Optional[str],
    fields: Dict[str, Any],
    addresses: Optional[Dict[str, Dict[str, Any]]],
    field_diffs: List[dict],
    attempt: int = 1,
    retry_kind: str = "update",
    reply_token: str = "",
) -> None:
    out.start_loading(line_user_id)
    user_id = binding["user_id"]
    name = str(fields.get("name") or "")
    people_id = str(fields.get("people_id") or "")

    if not current_binding(binding, line_user_id):
        return
    source_session = store.get_session(line_user_id)
    source_payload = (source_session or {}).get("payload") or {}
    if (not source_session or source_session.get("state") != "reviewing"
            or source_payload.get("nonce") is not None
            or source_payload.get("draft") != payload.get("draft")):
        return
    resolved = _id_ocr.resolve_dms_endpoint(user_id, payload.get("endpoint_id"))
    ep_name = (resolved or {}).get("name")
    if not ep_name:
        _push(line_user_id, cards.TXT_NO_ENDPOINT, reply_token)
        return

    def assert_current():
        if not current_binding(binding, line_user_id) or store.get_session(line_user_id) != source_session:
            from pearnly_dms.contracts.client_base import DmsClientError
            raise DmsClientError("Customer draft was replaced before dispatch", "ERR_DMS_CUSTOMER_SAVE")

    result = dms_intake.push_idcard_fields(
        ep_name,
        fields=fields,
        mode=mode,
        customer_id=customer_id,
        addresses=addresses,
        attempt=attempt,
        baseline=payload.get("customer_baseline"),
        request_id="line:" + str(payload.get("nonce") or ""),
        actor=user_id,
        assert_current=assert_current,
    )
    success = bool(result.get("success"))
    # 推送台账：LINE 推的也要出现在记录页。trigger 位保持 id_card，
    # request_body.trigger='line_dms' 标源、带 field_diffs 快照（与网页同一台账）。
    _write_push_log(
        user_id=user_id,
        endpoint=ep_name,
        business_key=str(result.get("customer_id") or ""),
        name=name,
        success=success,
        mode=mode,
        people_id_tail=people_id[-4:],
        field_diffs=field_diffs,
        result=result,
    )
    if not current_binding(binding, line_user_id):
        return
    if store.get_session(line_user_id) != source_session:
        return

    if (result.get("response_body") or {}).get("customer_conflict"):
        from pearnly_dms.intake.review import reopen
        reopen(binding, line_user_id, payload, result, reply_token=reply_token, expected=source_session)
    elif success:
        # create 被幂等/撞码转更新时，回执如实说"已更新"
        actual = result.get("mode") or mode
        _push(line_user_id, cards.receipt_text(result.get("cuscode") or "", name, actual),
              reply_token)
        # 落档后的分叉交给菜单层：`mode=booking`/缺省 → **接着开订车逐问**；
        # `mode=customer`（菜单 1 只建档）→ 收尾不提订车。
        from pearnly_dms.menu import menu_flow as menu_flow

        menu_flow.after_customer_saved(
            binding,
            line_user_id,
            endpoint_id=str(payload.get("endpoint_id") or ""),
            customer_id=str(result.get("customer_id") or ""),
            draft=payload.get("draft") or {},
            name=name,
            mode=str(payload.get("mode") or ""),
            summary=payload.get("summary"),
        )
    elif result.get("error_code") == "ERR_DMS_ADMIN_AUTH":
        _push(line_user_id, cards.TXT_ADMIN_AUTH_FAIL, reply_token)  # 不谎称已自动通知
    elif result.get("reconciled") == "not_written":
        _recheck(binding, line_user_id, source_session, result, reply_token)
    elif result.get("error_code") in ("ERR_DMS_PREFIX_MISSING", "ERR_DMS_ADDRESS_INCOMPLETE"):
        # 写前就被 DMS 表单的必填校验拦下（什么都没发出）：回到确认态，给编辑页。
        notice = dms_intake.friendly(result["error_code"], lang=i18n.line_lang())
        _back_to_review(line_user_id, source_session, {},
                        lambda nonce: cards.edit_entry_message(nonce, notice=notice), reply_token)
    elif result.get("error_code") == "ERR_DMS_CUSTOMER_NAME_TAKEN":
        # DMS 不收同名：列出 DMS 里同名的那几位让人认领，不再给「新客户」。
        holders = ((result.get("response_body") or {}).get("name_taken") or {}).get("candidates") or []
        notice = dms_intake.friendly(result["error_code"], lang=i18n.line_lang())
        _back_to_review(line_user_id, source_session, {"scenario": "similar", "candidates": holders},
                        lambda nonce: cards.name_taken_message(holders, nonce, notice), reply_token)
    elif result.get("error_code") == "ERR_DMS_CUSTOMER_UNCONFIRMED":
        fr = result.get("error_friendly") or {}
        _offer_check(line_user_id, kind=retry_kind, attempt=attempt,
                     text=fr.get(i18n.line_lang()) or cards.TXT_SAVE_FAIL,
                     retry_payload=payload, reply_token=reply_token)
    else:
        fr = result.get("error_friendly") or {}
        # 连不上 DMS（超时/打不开）时不把锅甩给"我们内部错误"：给一次「重试」的机会，
        # 三次仍不行才说"联系管理员"。见 `_dms_failed`。
        _dms_failed(binding, line_user_id, kind=retry_kind, attempt=result.get("login_attempt") or attempt,
                    code=result.get("error_code"), text=fr.get(i18n.line_lang()) or cards.TXT_SAVE_FAIL,
                    retry_payload=payload, reply_token=reply_token)


def _back_to_review(line_user_id: str, source_session: dict, extra: dict, card, reply_token: str = "") -> None:
    """这一笔没写（DMS 拒收或写前被拦）：同一份草稿回到确认态、换新 nonce，发 ``card(nonce)``。"""
    nonce = secrets.token_hex(8)
    payload = {**((source_session or {}).get("payload") or {}), **extra, "nonce": nonce}
    if store.replace_session_snapshot(line_user_id, source_session, "reviewing", payload):
        _send(line_user_id, card(nonce), reply_token)


def _write_push_log(
    *,
    user_id: str,
    endpoint: str,
    business_key: str,
    name: str,
    success: bool,
    mode: str,
    people_id_tail: str,
    field_diffs: List[dict],
    result: Dict[str, Any],
) -> None:
    """写一条推送台账。**台账失败不能影响业务结果**（用户已经存成功了）。"""
    if result.get("customer_write_log"):
        return
    try:
        doc = frappe.new_doc("Pearnly Push Log")
        doc.status = "success" if success else "failed"
        doc.endpoint = endpoint
        # 触发方式取我们台账的 Select 选项（manual/line/auto）—— 这条是 LINE 推的。
        # 老产品那边这个位置写的是 "id_card"（它自己的表），**我们表里没有这个选项**，
        # 照抄会直接校验失败（踩过）：业务结果不受影响（台账失败已兜住），但记录就丢了。
        doc.trigger = "line"
        doc.attempt = 1
        doc.business_key = business_key
        doc.http_status = 200 if success else 0
        doc.elapsed_ms = int(result.get("elapsed_ms") or 0)
        doc.request_body = json.dumps(
            {
                "adapter": "mrerp_dms",
                "trigger": "line_dms",
                "mode": mode,
                "people_id_tail": people_id_tail,
                "field_diffs": field_diffs,
            },
            ensure_ascii=False,
        )
        doc.response_body = json.dumps(result.get("response_body") or {}, ensure_ascii=False)
        doc.error_msg = str(result.get("error_code") or "")[:500]
        doc.actor = user_id
        doc.flags.ignore_permissions = True
        doc.insert(ignore_permissions=True)
        frappe.db.commit()
    except Exception:
        logger.warning("[dms flow] 写推送台账失败（不影响业务结果）", exc_info=True)


# ── 会话/文案小工具 ─────────────────────────────────────────────────────────
def merge_session(
    binding: dict, line_user_id: str, add: dict, keep: tuple, sess: Optional[dict] = None
) -> dict:
    """把新料并进 `collecting` 会话：**只保留 keep 列的旧键**（丢掉 reviewing 残留的
    nonce/diffs），其余用新料覆盖。"""
    if sess is None:
        sess = store.get_session(line_user_id)
    old = (sess or {}).get("payload") or {}
    payload = {k: old.get(k) for k in keep if old.get(k)}
    payload.update(add)
    store.set_session(line_user_id, "collecting", payload)
    return payload


def ocr_error_text(exc: "_id_ocr.DmsOcrError") -> str:
    """**按真实原因**回话：余额/配置/系统错各说各的，只有真读不清才叫重拍。

    老产品的实案：余额为 0 的 402 曾被统一说成"拍不清"，清晰卡也被打回，
    排障方向直接被带偏。
    """
    if exc.code == "dms.no_endpoint":
        return cards.TXT_NO_ENDPOINT
    if exc.code == "insufficient_balance":
        return cards.TXT_NO_CREDIT
    if exc.code in ("ocr.id_card_unreadable", "ocr.empty_file", "ocr.file_too_large"):
        return cards.TXT_BLURRY
    return cards.TXT_SYSTEM_ERROR
