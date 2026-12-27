# -*- coding: utf-8 -*-
"""DMS LINE 文本分发：全局命令 → 状态分支 → 手机号捕获 → 缺料提示。

**分发顺序是这条对话流的安全属性**：全局命令**先于任何状态判定**。
老产品在这里踩过坑并写进注释：编辑态一度对文本有优先占有权，结果用户改姓名时打
「เมนู」被当成新姓名写进 id_card 并重跑查重。编辑态只是众多状态之一，
**不该独占文本**。

会话在入口只读一次，沿分支透传 —— 同一条消息不重复读库。

### 各分支的归属

· **查询**：`query_flow.handle_text` 在 `menu_flow.handle_choice` **之前**接手
  （见下面 `route` 的顺序）——正在查数据时打的字不会被吃成手机号。
· **逐字段修正**：线上基准那版已经把它换成**浏览器编辑页**（`ACT_EDIT` → 编辑页），
  不是缺口 —— 别按"对话里逐字段改"的老印象找回来。
· **菜单层与订车逐问**：`เมนู` / 问候语弹菜单卡；逐问态与待确认态的文本各有归属。
"""

from __future__ import annotations

import logging
from typing import Optional

from pearnly_core import line
from pearnly_core import line_session as store
from pearnly_dms.booking.conversation import booking_qa as booking_qa
from pearnly_dms.intake.phone_text import extract_phone
from pearnly_dms.line import cards as cards
from pearnly_dms.line import commands as commands
from pearnly_dms.menu import menu_flow as menu_flow
from pearnly_dms.booking.conversation import qa_cards as qa_cards
from pearnly_dms.query import query_flow as query_flow

logger = logging.getLogger(__name__)


def route(binding: dict, line_user_id: str, reply_token: str, text: str) -> None:
    cmd = commands.classify(text)  # 纯函数、零 IO：重置路径压根不必读会话

    if cmd == commands.CMD_RESET:
        store.clear_session(line_user_id)
        line.reply(reply_token, [{"type": "text", "text": cards.TXT_RESET}])
        return

    sess = store.get_session(line_user_id)

    if cmd in (commands.CMD_MENU, commands.CMD_GREETING):
        # 菜单命令**覆盖任何进行中会话**（含待确认客户卡、逐问）：会话被覆写 = 放弃，与 เริ่มใหม่
        # 同语义；只有还在收料（`collecting` / `menu`）时已拍的卡、已输的号会带过去（`menu_flow._carried`）。
        menu_flow.open_menu(
            binding, line_user_id, reply_token, sess, greet=cmd == commands.CMD_GREETING
        )
        return

    state = (sess or {}).get("state")

    # LINE 里打开的页面（扫身份证、编辑页）替业务员发回的那句话（「… #短码」）：开始识别 / 送回新卡。
    # 它带数字，必须排在"认电话"之前。
    from pearnly_dms.line import page_reply

    if page_reply.route(line_user_id, reply_token, text):
        return

    # 查询那两条"等打字"的态**排在订车前面**（照线上顺序：查询 → 逐问 → 待确认）。
    # 它自带权限门，且只接管自己那两个态，别的态一律返 False。
    if query_flow.handle_text(binding, line_user_id, reply_token, sess, text):
        return

    # 新客户补问 DMS 必填（称谓 / 区县府 / 邮编 / 门牌 / 生日）：回答先于「认电话」，门牌、生日里的数字不被吃成号码。
    from pearnly_dms.intake import ask_missing

    if ask_missing.asking(sess):
        reply = ask_missing.answer(binding, line_user_id, sess, text)
        if reply is not None:
            line.reply(reply_token, [reply])
        return

    # 逐问/待确认态**先于一切文本路**（尤其"认电话"）：金额、单字被吃成号码就废一次会话。
    # 待确认态的文本只提醒点确认/丢弃，**不覆写会话**（确认/取消是 postback 专属）。
    if state == "booking_qa" and booking_qa.handle_text(
        binding["tenant_id"], line_user_id, text, reply_token, sess=sess
    ):
        return
    if state == "booking_review":
        from pearnly_dms.booking import booking_attempt as booking_attempt

        marker = ((sess or {}).get("payload") or {}).get("booking_attempt")
        if marker:
            line.reply(reply_token, [{"type": "text", "text": booking_attempt.message(marker)}])
            return
        line.reply(reply_token, [{"type": "text", "text": qa_cards.TXT_CONFIRM_ABOVE}])
        return

    # `menu` 态的单字 1/2 = 点对应菜单项；其余数字文本（手机号）不被吃成菜单。
    if menu_flow.handle_choice(binding, line_user_id, reply_token, sess, text):
        return

    phone = extract_phone(text)
    if phone:
        capture_phone(binding, line_user_id, reply_token, sess, phone)
        return

    if not sess:
        # 无会话 → 菜单卡引路（取代旧的引导文本）。同打「เมนู」：会话要落到 `menu` 态，只发卡的话照卡上的编号打字
        # 永远又是一张卡（12-28 D-173）
        menu_flow.open_menu(binding, line_user_id, reply_token, sess)
    else:
        tip = nudge(sess)
        if tip is None:
            return
        if state == "menu" and tip in (cards.TXT_ASK_CARD, cards.TXT_NEED_BOTH):
            # 还没选做哪件事：再出菜单卡（已收的料照带）。这里不能给「扫身份证」：上传只收正在收料的会话，点了必报已过期
            menu_flow.open_menu(binding, line_user_id, reply_token, sess)
            return
        if tip in (cards.TXT_ASK_CARD, cards.TXT_NEED_BOTH):
            from pearnly_dms.intake import scan as id_scan

            tip = id_scan.prompt(tip)
        line.reply(reply_token, [tip if isinstance(tip, dict) else {"type": "text", "text": tip}])


def capture_phone(
    binding: dict, line_user_id: str, reply_token: str, sess: Optional[dict], text: str
) -> None:
    """收下一个电话（`text` 是 `extract_phone` 从消息里认出的那一段，原样写进 DMS）。

    只认像电话的那一段：DMS 不校验电话栏，整条消息照收会把地址、闲聊存成电话
    （2026-10-05 ris 实例，见 `intake.phone_text`）。
    """
    from pearnly_dms.intake import flow as flow

    payload = flow.merge_session(
        binding,
        line_user_id,
        {"phone": text},
        keep=("id_card", "id_card_mid", "endpoint_id", "mode", "pending_image"),
        sess=sess,
    )
    if not payload.get("id_card"):
        from pearnly_dms.intake import scan as id_scan

        line.reply(reply_token, [id_scan.prompt(cards.TXT_ASK_CARD)])
        return
    flow._enqueue(
        "dedup",
        flow.run_dedup,
        binding,
        line_user_id,
        payload["id_card"],
        text,
        payload.get("endpoint_id"),
        1,
        reply_token,
    )


def nudge(sess: dict) -> Optional[str]:
    """按当前收料进度给下一步提示；身份证和电话都已收到（正在查重、卡片马上到）→ `None`，不插话。

    只管"还缺材料"的态：已经建档的用户再听到"请发身份证和手机号"，
    就是要他**重付一次 OCR**，所以话术必须跟着进度走。
    """
    if sess.get("state") == "reviewing":
        return cards.TXT_PICK_ABOVE
    payload = sess.get("payload") or {}
    if payload.get("id_card") and not payload.get("phone"):
        return cards.TXT_ASK_PHONE
    if payload.get("phone") and not payload.get("id_card"):
        return cards.TXT_ASK_CARD
    if payload.get("phone") and payload.get("id_card"):
        return None
    return cards.TXT_NEED_BOTH
