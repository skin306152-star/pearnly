# -*- coding: utf-8 -*-
"""代录现购 / 现销：存成付现金以后，在 Express 付款页改成选的那种付款方式（12-24）。

Express 第一次保存前进不了付款页（12-24 真机），所以先照旧录完、存好，再「编辑」这张改付款方式、存第二次。中间断了不作废、不录第二张：
还没存第二次的取消这次修改再试一次；存第二次之后出的事不碰 Express。每一步停下都以账套里读到的为准（:func:`payment.left_reason`）。

步骤（12-24 测试机 2 后台走通现购）：存完停在这张上直接 F7，Express 自己进编辑（先点「编辑」再 F7 弹的是备注框）→ 空行双击开名单 → 敲第一位序号
弹查找框，敲完回车停到那一行 → 确定 → 单号格带出「前缀 + 单号」→ 回车到付款额
自动带全额 → 备注框确定后付现金才变 0（现销没有备注框，12-26 真机）→ 名单自动再弹一次，取消 → 存盘。名单是画出来的表、读不到选中哪一行，所以选完核单号格的前缀；不对就取消。

不交 AI 接手；配方 ``payment_page.forms`` 里没有的单种根本不会走到这里。"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Dict, List, Optional

from . import contract as K
from . import payment

STEPS_TO_NOTE = 6  # 从单号格回车到备注框（现销直接到名单）最多几下（日期、户头、金额……）


def finish(engine) -> str:
    """这张刚存成付现金：改成 ``draft`` 要的方式。改好回单号；没改成回空串，原因与单号写进 ``engine.rec``。"""
    from .engine import SLOW_SAVE_S, Crash, Interrupted, Stopped

    for last in (False, True):
        docnum = engine._wait_for(lambda: payment.cash_docnum(engine._book_state()), SLOW_SAVE_S)  # 画面先有单号，凭证最后才落账
        if not docnum:
            return _hand_over(engine, "the document is not in the account set as paid in cash", clean=not engine.in_edit())
        try:
            _change(engine, docnum)
        except Crash:
            raise
        except Exception as error:  # noqa: BLE001 — 没改成：没存第二次的取消，存过的交给引擎唯一收尾入口（只读账套，不碰 Express）
            if engine.paying == "saving":
                raise
            engine._event("payment_page", ok=False, docnum=docnum, error=str(error)[:200])
            clean = _cancel(engine, docnum)
            if last or not clean or engine._no_wait or engine.form_lost or isinstance(error, (Interrupted, Stopped)):   # 等满过的（锁框、无响应）不再试：引擎这一张里不会再等
                return _hand_over(engine, f"{type(error).__name__}: {error}", clean=clean)
            continue
        engine._event("payment_page", ok=True, docnum=docnum)
        return docnum
    raise AssertionError("unreachable")


def resume(engine, docnum: str) -> str:
    """上次断在空档里、又交来了：按单号找回这张（不重录），只补付款方式。"""
    from .engine import ANSWER_S, Blocked, Crash, DialogHeld, MenuChoice, Unexpected

    find, looking = engine.recipe.find_document, False
    engine._hands_off = True  # 找到之前没开过单：编辑中的都是人录到一半的，不取消、不作废（同 void_empty）

    def landed() -> bool:
        """查找框自己还开着 = 还在找；弹了别的框（找不到）或停到了那张才算有结果。"""
        boxes = _boxes(engine)
        return any(find["title"] not in w.get("title", "") for w in boxes) or not boxes and engine.docnum_text().strip() == docnum

    try:
        if _put_away(engine, docnum) and engine._book_state().get("docnum"):
            return docnum   # 收的时候 Express 把改好的存进去了
        engine.ensure_form(engine.draft.doc_type)
        if not find or engine.in_edit():
            raise Unexpected("cannot look the document up: Express is busy with another one")
        looking = True
        engine.act([{"do": "find_document", **find, "number": docnum}, {"do": "wait", "ms": 900}])
        if not engine._wait_for(landed, ANSWER_S) or _boxes(engine):
            raise Unexpected(f"document {docnum} was not found")
    except Crash:
        raise
    except Exception as error:  # noqa: BLE001 — 还没动这张单：照账套里的样子交人
        clean = (engine._leave_find() if looking else not engine._dialogs()) and not engine._persons_document()
        gone = _hand_over(engine, f"{type(error).__name__}: {error}", clean=clean)
        if not gone and isinstance(error, (Blocked, DialogHeld, MenuChoice)):
            engine._note_stop(error)  # 单据窗口没开成：原因照正常录单说（菜单要人选、授权……），半截单号照带
        return gone
    return finish(engine)


def _put_away(engine, docnum: str) -> bool:
    """CC 在付款页上没了、重启后接管自己开的那个 Express（12-26 真机：名单上的查找框还弹着）：先取消那次修改，再按单号从头补。
    只在刚接管时做一次；画面正是这张、弹着的全是付款页自己的框才收，别的一下不碰。收过回真。"""
    from .engine import Unexpected

    if engine.baseline:   # 单据窗口是这个引擎自己开的：编辑中的不是上一个 CC 留下的
        return False
    engine.take_over()
    boxes = _boxes(engine)
    if not all(_button(engine, w, boxes) for w in boxes):
        raise Unexpected(f"a box is open in Express: {engine._text(boxes[0])[:120]}")   # 认不出的框挡着：菜单、关窗口都别发，留给人
    if not engine.in_edit() or engine.docnum_text().strip() != docnum:
        return False
    engine._hands_off, engine.mine = False, True
    done = _cancel(engine, docnum)
    engine._hands_off = True
    engine._event("payment_page_put_away", ok=done, docnum=docnum)
    return done


def close_boxes(engine) -> None:
    """放弃时先收掉付款页自己弹的框（配方的认框名单里没有它们）；认不出的留给调用方照旧停下。"""
    for _ in range(6):
        boxes = _boxes(engine)
        buttons = [_button(engine, w, boxes) for w in boxes]
        if not boxes or not all(buttons):
            return
        engine.act([{"do": "dialog_button", "text": buttons[0]}, {"do": "wait", "ms": 600}])


def _change(engine, docnum: str) -> None:
    from .engine import SLOW_SAVE_S, UNIT_WAIT_S, Unexpected

    draft, page = engine.draft, engine.recipe.payment_page
    total = draft.totals()["total"]

    def need(check, problem: str, seconds: float = UNIT_WAIT_S):
        found = engine._wait_for(check, seconds)
        if not found:
            raise Unexpected(problem)
        return found

    def box(rule: str, closing: str = ""):
        """要的那个框弹出来了：回它；弹的是别的框就停。``closing`` = 刚答过、可能还没关掉的那个。"""
        for w in _boxes(engine):
            if _is(engine, w, rule):
                return w
            if not closing or not _is(engine, w, closing):
                raise Unexpected(f"unexpected box: {engine._text(w)[:120]}")
        return None

    if _boxes(engine) or engine.in_edit() or engine.docnum_text().strip() != docnum:
        raise Unexpected(f"the screen is not on {docnum}")
    engine._hands_off = True
    engine.act([{"do": "keys", "text": "{F7}"}, {"do": "wait", "ms": 600}])
    need(engine.in_edit, "Express did not open the document for editing")
    engine._hands_off, engine.mine = False, True  # 从这里起编辑中的是 CC 自己打开的
    cash, other = need(lambda: money_cells(engine.field_map().values(), total, Decimal(0)), "the payment tab did not open")
    engine.act([{"do": "grid_click", "offset": engine.form.spec["grid_offset"], "double": True}, {"do": "wait", "ms": 600}])
    need(lambda: box("list"), "the list of payment methods did not open")
    for typed in range(1, len(draft.pay_seq) + 1):  # 查找框里的字读得到：敲一位核一位，多了少了都不回车
        engine.act([{"do": "press", "text": draft.pay_seq[typed - 1]}, {"do": "wait", "ms": 300}])
        need(lambda: engine.seen(engine.state())[1].strip() == draft.pay_seq[:typed], f"the search box does not show {draft.pay_seq[:typed]!r}")
    engine.act([{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 400}])
    need(lambda: len(_boxes(engine)) == 1 and box("list"), "the search box did not close")
    engine.act([{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 600}])
    want = payment.line_number(draft.pay_prefix, docnum)
    seen = need(lambda: not _boxes(engine) and engine.seen(engine.state())[1].strip(), "the method was not entered")
    if seen != want:
        raise Unexpected(f"the list gave {seen[:20]!r}, want {want!r}")

    for _ in range(STEPS_TO_NOTE):
        before = (engine.state().get("focus") or {}).get("rect")
        engine.act([{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": engine.form.header.get("wait_ms", 350)}])
        if need(lambda: box("note", "list") or box("list") or (engine.state().get("focus") or {}).get("rect") != before, "the cursor does not move on") is not True:
            break
    if box("note", "list"):
        engine.act([{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 600}])
        need(lambda: box("list", "note"), "the list did not open again after the note")
    elif not box("list"):
        raise Unexpected("neither the note box nor the list opened")
    engine.act([{"do": "dialog_button", "text": "ยกเลิก"}, {"do": "wait", "ms": 600}])
    need(lambda: not _boxes(engine), "the list did not close")

    def settled() -> bool:
        cells = engine.field_map()
        return _number(cells.get(cash)) == 0 and _number(cells.get(other)) == total

    need(settled, f"the page does not show {total} paid by the chosen method")
    engine.paying = "saving"  # 从这里起出的事不取消、不再试：只读账套判
    engine.command("save")
    engine.act([{"do": "wait", "ms": engine.recipe.save_wait_ms}])
    engine._auto_dialogs()
    need(lambda: engine._book_state().get("docnum") == docnum and not engine.in_edit(), "the change was not saved", SLOW_SAVE_S)
    engine.paying = ""


def money_cells(fields, cash: Decimal, other: Decimal) -> Optional[tuple]:
    """付款页上面那一排金额格（多付 · 付现金 · 其他方式 · 预扣税，字在格子上方、没有左标签）：认「0 · 合计 · 0」这样紧挨的三格。
    恰好一排才算，回（付现金格, 其他方式格）的句柄。"""
    rows: Dict[int, List[Dict]] = {}
    for f in fields:
        if f.get("cls") == "Edit" and _number(f) is not None:
            rows.setdefault(f["rect"][1], []).append(f)
    hits = []
    for row in rows.values():
        row.sort(key=lambda f: f["rect"][0])
        hits += [(b["hwnd"], c["hwnd"]) for a, b, c in zip(row, row[1:], row[2:]) if (_number(a), _number(b), _number(c)) == (0, cash, other)]
    return hits[0] if len(hits) == 1 else None


def _number(field) -> Optional[Decimal]:
    text = str((field or {}).get("text") or "").replace(",", "").strip()
    return Decimal(text) if re.fullmatch(r"-?\d+(\.\d+)?", text) else None


def _boxes(engine) -> List[Dict]:
    engine.act([{"do": "wait", "ms": 0}])
    boxes = engine._dialogs()
    if not boxes or not all(_button(engine, w, boxes) for w in boxes):  # 付款页自己的框配方名单里没有，当成认不出会白等 5 秒
        engine._wait_blocked()  # 别人占着行、Express 没响应：同固定流程一样先等
    return engine._dialogs()


def _button(engine, w: Dict, boxes: List[Dict]) -> str:
    """放弃时关这个框按哪个钮；认不出的、锁框回空（不替人答）。"""
    if _is(engine, w, "note") or _is(engine, w, "confirm"):
        return "ตกลง"
    if _is(engine, w, "list"):
        return "ยกเลิก"
    words = [str(t).replace("&", "").strip() for t in w.get("texts") or []]
    if not w.get("title") and any(_is(engine, other, "list") for other in boxes) and {"ตกลง", "ยกเลิก"} <= set(words) \
            and all(t.isdigit() for t in words if t and t not in ("ตกลง", "ยกเลิก")):
        return "ยกเลิก"  # 名单上面的查找框：没有标题，除了两个钮只有敲进去的数字
    rule = engine._match(w) or {}
    return rule.get("close", "ตกลง") if rule.get("outcome", "") not in ("wait", "crash") and rule else ""


def _is(engine, w: Dict, name: str) -> bool:
    return bool(re.search(engine.recipe.payment_page[name], engine._text(w)))


def _cancel(engine, docnum: str) -> bool:
    """放弃这次修改（还没存第二次）：自己弹的框逐个收掉，再按「取消」。画面不是这张就不碰。收干净了回真；账套里是什么样由调用方另读。"""
    from .engine import Crash

    if engine.form_lost:   # 单据窗口被人关了：没有要取消的，弹着的框也是他的
        return True
    settling, engine._settling = engine._settling, True  # 收尾不因人点停止、有人在点而中断（同 abandon）
    try:
        for _ in range(8):
            boxes = _boxes(engine)
            if boxes:
                buttons = [_button(engine, w, boxes) for w in boxes]
                if not all(buttons):
                    return False  # 认不出的框不替人答，原样留着
                engine.act([{"do": "dialog_button", "text": buttons[0]}, {"do": "wait", "ms": 600}])  # 最上面的在前，下面的灰着点不到
            elif not engine.in_edit():
                engine._hands_off = engine.mine = False
                return True
            elif engine._hands_off or engine.docnum_text().strip() != docnum:
                return False
            else:
                engine.mine = True   # 单号核过，开着的是自己那张；进编辑慢一拍时，前一轮已当成收干净、清过
                engine.command("cancel")
                engine.act([{"do": "wait", "ms": 600}])
    except Crash:
        raise
    except Exception as error:  # noqa: BLE001 — 收不掉就留给人
        engine._event("payment_page_left_open", error=str(error)[:200])
    finally:
        engine._settling = settling
    return False


def _hand_over(engine, problem: str, *, clean: bool) -> str:
    """没改成：照账套里此刻的样子说原因、带单号交人。Express 收干净的不占着（同一本账套后面的单照录）。"""
    found = engine._book_state()
    if found.get("docnum"):  # 取消把改好的存进去了（Express 有明细时取消就是存档），或人自己改好了
        return found["docnum"]
    partial = dict((found.get("partial") or [{}])[-1])
    engine.rec.update(reason=payment.left_reason(partial), detail=problem[:K.DETAIL_MAX], partial=partial, recheck=True)
    if not clean:
        engine.rec["held"] = True
    engine._need_human_shot(engine.draft.doc_id)
    return ""


__all__ = ["close_boxes", "finish", "money_cells", "resume"]
