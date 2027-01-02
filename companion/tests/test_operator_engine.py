# -*- coding: utf-8 -*-
"""代录引擎：在假 Express 上回放试点实测的录法（不花钱、不连 Express）。"""
from __future__ import annotations

import datetime as dt

import pytest
from _fake_express import FakeBook, FakeExpress, FakeSite, samples

from companion.express_operator import recipe as R
from companion.express_operator.book import compare
from companion.express_operator.draft import Draft, Line, fit_lines
from companion.express_operator.engine import Engine, NeedHuman, same
from companion.express_operator.helper import ComputerUseHelper

RECIPE = R.load()


def run_docs(drafts, *, site_kwargs=None, with_ai=True, **fake):
    sim = FakeExpress(RECIPE.data, **fake)
    site = FakeSite(sim, **(site_kwargs or {}))
    helper = ComputerUseHelper(site, sleep=lambda _s: None) if with_ai else None
    shots = []
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=helper, evidence=lambda d, p: shots.append(d),
                    sleep=lambda _s: None)
    recs = []
    for d in drafts:
        site.draft = d
        recs.append(engine.run(d))
    return recs, sim, site, shots


def test_four_document_types_enter_with_keyboard_and_win32_only():
    recs, sim, site, shots = run_docs(samples())
    assert [r["outcome"] for r in recs] == ["saved"] * 4
    assert [r["docnum"] for r in recs] == ["RR0000001", "HP0000001", "IV0000001", "HS0000001"]
    assert all(r["readback"]["ok"] for r in recs)
    assert site.calls == []  # 流程定型后不调 AI
    assert all(r["checkpoints"] == 0 and not r["fallbacks"] for r in recs)
    assert shots == [d.doc_id for d in samples()]  # 每张存好后留一张存档截图
    assert sim.esc_pressed == 0 and sim.trap_saves == 0


def test_price_type_from_party_master_is_set_per_draft():
    d = samples()[0]
    recs, sim, _, _ = run_docs([d], inject={"incl_party:P001": True})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"]


def test_duplicate_ref_and_no_history_are_reminders_only():
    a = samples()[0]
    b = Draft("S-RR-2", "RR", "2026-10-20", "P001", [Line("501780", "1", "10.00")], ref_no="INV-7781")
    recs, _, site, _ = run_docs([a, b], inject={"warn4108:P001": True})
    assert [r["outcome"] for r in recs] == ["saved", "saved"]
    assert {"reason": "duplicate_ref"} in recs[1]["reports"]  # 照录，汇报里列出
    assert site.calls == []


def test_typo_caught_by_cell_readback_goes_to_ai():
    d = samples()[1]
    recs, _, site, _ = run_docs([d], inject={"typo_qty:P002": "50"})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"]
    assert any(r["reason"] == "ai_resolved" for r in recs[0]["reports"])
    assert site.calls[0].startswith("turn:claude-haiku")


def test_without_ai_a_mismatch_needs_a_human_and_the_half_document_is_voided():
    d = samples()[1]
    recs, sim, _, _ = run_docs([d], with_ai=False, inject={"typo_price:P002": "9"})
    rec = recs[0]
    assert rec["outcome"] == "need_human" and rec["reason"] == "unknown_screen"
    assert sim.esc_pressed == 0
    assert rec["voided"] or rec["placeholders"]  # 放弃即作废；作废不掉的空单头报给人


def test_party_missing_from_master_is_a_human_decision_not_a_guess():
    d = Draft("X-IV", "IV", "2026-10-22", "NOPE", [Line("501780", "1", "10.00")])
    recs, sim, site, _ = run_docs([d])
    assert recs[0]["outcome"] == "blocked" and recs[0]["reason"] == "party_missing"
    assert site.calls == [] and not sim.dialogs and not sim.editing  # 选择框按「ยกเลิก」关，不选第一项


def test_item_missing_from_master():
    d = Draft("X-RR", "RR", "2026-10-22", "P001", [Line("NOPE", "1", "10.00")], ref_no="Z1")
    recs, sim, _, _ = run_docs([d], items=("501780",))
    assert recs[0]["outcome"] == "blocked" and recs[0]["reason"] == "item_missing"


def test_an_empty_header_written_before_the_item_was_found_is_voided_when_abandoned():
    """12-03 MRERP03 实机：点进明细格时 Express 已占号写下 0 行表头（RR0000318），品码查不到、引擎放弃：取消后单号格就是它，
    照「放弃即作废」作废（两道闸都过：这一张开录后才出现、批次放行），不留一张有效的空单。"""
    d = Draft("X-RR", "RR", "2026-10-22", "P001", [Line("NOPE", "1", "10.00")], ref_no="Z1")
    recs, sim, _, _ = run_docs([d], items=("501780",), inject={"prewrite_on_grid": True})
    rec = recs[0]
    assert rec["outcome"] == "blocked" and rec["reason"] == "item_missing"
    assert rec["voided"] == ["RR0000001"] and "void_refused" not in rec
    assert [r["DOCSTAT"] for r in sim.book["APTRN"] if r["DOCNUM"] == "RR0000001"] == ["C"]
    assert sim.esc_pressed == 0 and not sim.editing


def test_a_record_lock_from_another_computer_saving_is_waited_out_not_clicked():
    """12-03 X0 实机：两台同时存同一对方的单，后到的 Express 弹锁重试框（ยกเลิกการทำงาน / กำลังพยายามล็อค... 706），引擎当成
    认不出的框、整张转人工。改为不点、等框自己消失再接着存完。"""
    recs, sim, site, _ = run_docs([samples()[0]], inject={"lock_on_save": 3})
    rec = recs[0]
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert any(e["kind"] == "lock_wait" for e in rec["events"])
    assert "ยกเลิกการทำงาน" not in " ".join(sim.log) and site.calls == []  # 没点取消、没叫 AI


def test_a_record_lock_that_never_clears_hands_the_document_to_a_human(monkeypatch):
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 0.05)
    recs, sim, site, _ = run_docs([samples()[0]], inject={"lock_on_save": 10 ** 9})
    rec = recs[0]
    # 保存键已按下、锁一直不放：不点锁框的「取消」，Express 原样留着交人（锁放开后它自己接着存完），再交来先读账套
    assert rec["outcome"] == "need_human" and rec["held"] and rec["recheck"]
    assert rec["reason"] in ("record_locked", "partial_saved") and "เรคคอร์ด 706" in rec["detail"]
    assert [d["name"] for d in sim.dialogs] == ["lock"]  # 锁框还在，没被点掉
    assert site.calls == [] and sim.esc_pressed == 0


def test_the_lock_dialog_is_recognized_from_any_fragment_it_shows():
    """锁重试框重画时引擎常只读到一段（12-03 X0：ยกเลิกการทำงาน / ไฟล์ APMAS / ข้อมูลมีผู้อื่นใช้งานอยู่ / เรคคอร์ด 10）：每段都认得是它。"""
    for text in ("กำลังพยายามล็อค... 706", "ข้อมูลมีผู้อื่นใช้งานอยู่", "APMAS 706 1 ข้อมูลมีผู้อื่นใช้งานอยู่",
                 "ยกเลิกการทำงาน ไฟล์ กำลังพยายามล็อค... เรคคอร์ด APMAS 706 0 ข้อมูลมีผู้อื่นใช้งานอยู่"):
        rule = RECIPE.match_dialog(text)
        assert rule and rule["name"] == "record_lock" and rule["outcome"] == "wait", text
    # 泛用片段（别的报错框也有）单独出现不算锁框（主会话 12-03：误认会白等 120 秒）
    for text in ("ยกเลิกการทำงาน", "ไฟล์ APMAS", "เรคคอร์ด 10"):
        assert (RECIPE.match_dialog(text) or {}).get("name") != "record_lock", text


def test_a_box_with_only_a_generic_fragment_is_not_waited_out_as_a_lock(monkeypatch):
    """只读到「ยกเลิกการทำงาน」的框（别的报错框也有这个钮）：短暂重读后仍认不出，照「认不出」处理，不按锁框等满上限。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 3600)
    monkeypatch.setattr(E, "BLANK_DIALOG_S", 0.05)
    d = samples()[0]
    recs, _, _, _ = run_docs([d], with_ai=False, inject={"party:P001": {"text": "ยกเลิกการทำงาน"}})
    rec = recs[0]
    assert rec["outcome"] == "need_human" and rec["reason"] != "record_locked"
    assert not any(e["kind"] == "lock_wait" and e["seconds"] > 1 for e in rec["events"])


def test_unknown_dialog_escalates_from_haiku_to_opus():
    d = samples()[0]
    recs, _, site, _ = run_docs([d], inject={"party:P001": {"text": "ข้อความใหม่ 9999"}},
                                site_kwargs={"haiku_gives_up": True})
    assert recs[0]["outcome"] == "saved"
    assert any(c.startswith("turn:claude-opus") for c in site.calls)


def test_network_error_is_a_crash_and_nothing_is_clicked():
    d = samples()[2]
    recs, sim, _, _ = run_docs([d], inject={"crash_on_save:5001": True})
    assert recs[0]["outcome"] == "crash" and recs[0]["reason"] == "network_wait"
    assert sim.dialogs and sim.dialogs[-1]["name"] == "smb"  # -70 框原样留着，不点


def test_negative_stock_is_blocked_and_abandoned():
    d = samples()[0]
    recs, sim, _, _ = run_docs([d], inject={"block_item:501780": True})
    rec = recs[0]
    assert rec["outcome"] == "blocked" and rec["reason"] == "negative_stock"
    assert not sim.editing and sim.esc_pressed == 0


def test_date_outside_period_is_blocked():
    d = samples()[0]
    recs, _, _, _ = run_docs([d], inject={"period_outside": True})
    assert recs[0]["outcome"] == "blocked" and recs[0]["reason"] == "period_outside"


def test_readback_catches_what_screen_checks_missed():
    d = samples()[1]
    recs, _, _, _ = run_docs([d], readable="none", inject={"typo_qty:P002": "50"}, site_kwargs={"blind": True})
    rec = recs[0]
    assert rec["outcome"] == "need_human" and rec["reason"] == "readback_mismatch"
    assert not rec["readback"]["ok"]


def test_unsupported_document_type_is_not_attempted():
    d = Draft("X-RE", "RE", "2026-10-22", "5001", [Line("501780", "1", "10.00")])
    recs, sim, site, _ = run_docs([d])
    assert recs[0]["outcome"] == "need_human" and recs[0]["reason"] == "unsupported"
    assert sim.form is None and site.calls == []


def test_budget_from_the_site_stops():
    import pytest

    from companion.express_operator.helper import BudgetStop

    d = samples()[1]
    # 预算用完也经唯一收尾入口：这张按放弃收好（不留编辑中的单），原因 budget（批次按它整批停）
    recs, sim, _site, _ = run_docs([d], inject={"typo_qty:P002": "50"}, site_kwargs={"budget_after": 0})
    assert (recs[0]["outcome"], recs[0]["reason"]) == ("need_human", "budget") and not sim.editing
    assert BudgetStop


def test_same_treats_numbers_and_nbsp_display():
    assert same("1000", "1,000.00")
    assert same("นาย\xa0ทดสอบ", "นาย•ทดสอบ")
    assert not same("P001", "P002")


def test_abandoning_never_voids_the_previous_saved_document():
    """10-26 实机：取消后单号格显示上一张已存的单，旧逻辑把它当成这一张作废了。"""
    good = samples()[1]
    bad = Draft("X-HP", "HP", "2026-10-21", "P002", [Line("501871", "1", "1.00")], ref_no="Z9")
    recs, sim, _, _ = run_docs([good, bad], with_ai=False, inject={"typo_qty:P002": "50"})
    first, second = recs
    assert first["outcome"] == "need_human"  # 第一张录错了，被它自己作废（这一张开录后出现的单号）
    sim2 = FakeExpress(RECIPE.data)
    engine = Engine(sim2, RECIPE, FakeBook(sim2), sleep=lambda _s: None)
    assert engine.run(good)["outcome"] == "saved"
    rec = engine.run(Draft("X-HP2", "HP", "2026-10-21", "NOPE", [Line("501871", "1", "1.00")], ref_no="Z8"))
    assert rec["outcome"] == "blocked" and rec["voided"] == []
    assert all(r["DOCSTAT"] != "C" for r in sim2.book["APTRN"])  # 上一张好单没被作废


def test_the_service_vat_basis_prompt_is_answered_on_save_and_while_abandoning():
    """10-29 实机（rec-laptop）：有服务品的赊购单存档途中 Express 问服务品进项税口径。录单时按配方答 เกณฑ์สิทธิ（同直写的
    SRV_VATTYP '1'）；放弃一张时「取消」就是存档，同样要答完、存好再作废，不能把半张单留在提问上。"""
    recs, sim, _, _ = run_docs([samples()[0]], with_ai=False, inject={"basis_on_save": True})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and not sim.dialogs
    recs, sim, _, _ = run_docs([samples()[0]], with_ai=False, inject={"basis_on_save": True, "block_item:500310": True})
    rec = recs[0]  # 第二行被拦：第一行已完整，放弃时「取消」就把它存了
    assert rec["outcome"] == "blocked" and len(rec["voided"]) == 1 and not sim.dialogs
    assert any(r["DOCSTAT"] == "C" for r in sim.book["APTRN"] if r["DOCNUM"] == rec["voided"][0])


def test_the_service_output_vat_basis_prompt_on_a_credit_sale_is_answered_and_the_sale_is_saved_whole():
    """11-13 实机（测试机2 70EXP\\test，候选 75e785770）：有服务品的赊销单存档途中 Express 问服务品销项税口径；配方原来没有
    这一条，引擎认不出转人工，批次收尾退出 Express，留下半截单（表头金额 0、明细已写、分录与销项税没写）。按配方答 เกณฑ์สิทธิ
    （同直写默认的 SRV_VATTYP '1'），单完整存好、没有框留着。"""
    sale = samples()[2]
    assert sale.doc_type == "IV"
    recs, sim, _, _ = run_docs([sale], with_ai=False, inject={"sales_basis_on_save": True})
    rec = recs[0]
    assert rec["outcome"] == "saved" and rec["readback"]["ok"] and not sim.dialogs
    head = next(r for r in sim.book["ARTRN"] if r["DOCNUM"] == rec["docnum"])
    assert head["NETAMT"] == float(sale.totals()["total"]) and head["SRV_VATTYP"] == "1"


def test_a_sale_whose_payload_says_cash_basis_answers_the_output_vat_prompt_with_cash_basis():
    """载荷表头带 srv_vattyp = 2（收付实现，客户档 srv / 引导式问过一次）：销项税口径框按 เกณฑ์เงินสด 答，同直写写 '2'；
    带 1、不带或带别的值都按配方默认 เกณฑ์สิทธิ（不带键时行为不变）。"""
    from dataclasses import replace

    for choice, want in (("2", "2"), ("1", "1"), ("", "1")):
        sale = replace(samples()[2], srv_vattyp=choice)
        recs, sim, _, _ = run_docs([sale], with_ai=False, inject={"sales_basis_on_save": True})
        rec = recs[0]
        assert rec["outcome"] == "saved" and not sim.dialogs, choice
        head = next(r for r in sim.book["ARTRN"] if r["DOCNUM"] == rec["docnum"])
        assert head["SRV_VATTYP"] == want, choice


def test_a_purchase_answers_the_input_vat_prompt_with_the_basis_the_person_chose():
    """11-14（引导式对拍查出）：赊购单的服务品进项税框也按载荷 srv_vattyp 答——站点开始前问过一次、用户选了收付实现（2）就按
    เกณฑ์เงินสด，同直写；带 1、不带按 เกณฑ์สิทธิ（原来一律 เกณฑ์สิทธิ，用户选的收付实现被代录存成权责）。"""
    from dataclasses import replace

    for choice, want in (("2", "2"), ("1", "1"), ("", "1")):
        purchase = replace(samples()[0], srv_vattyp=choice)
        recs, sim, _, _ = run_docs([purchase], with_ai=False, inject={"basis_on_save": True})
        rec = recs[0]
        assert rec["outcome"] == "saved" and not sim.dialogs, choice
        head = next(r for r in sim.book["APTRN"] if r["DOCNUM"] == rec["docnum"])
        assert head["SRV_VATTYP"] == want, choice


def test_the_draft_takes_only_a_one_or_two_service_vat_basis_from_the_payload():
    from companion.express_operator.draft import from_payload

    base = {"doctype": "IV", "docdate_be": "691113", "customer": {"code": "ก026"},
            "items": [{"code": "PN00047", "qty": "1", "unit_price": "10"}]}
    assert from_payload("x", {**base, "srv_vattyp": "2"}).srv_vattyp == "2"
    assert from_payload("x", {**base, "srv_vattyp": 1}).srv_vattyp == "1"
    assert from_payload("x", {**base, "srv_vattyp": "3"}).srv_vattyp == ""
    assert from_payload("x", base).srv_vattyp == ""


def test_a_document_without_vat_is_entered_with_the_no_vat_price_type():
    """10-29 实机（rec-laptop 覆盖样本）：不收增值税的进货单（税额 0、明细不是免税品）原来按「2 - แยก VAT」录，Express 照 7% 算出税、
    合计对不上。税额为 0 的单表头价格类型选「0 - ไม่มี VAT」，同直写的 FLGVAT '0'。"""
    d = Draft("NV-HP", "HP", "2026-10-21", "P002", [Line("501871", "2", "900.00")], ref_no="NV1",
              expected={"net": "1800.00", "vat": "0.00", "total": "1800.00"})
    assert d.vat_mode == "0"
    recs, sim, _, _ = run_docs([d], with_ai=False)
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"]
    head = next(r for r in sim.book["APTRN"] if r["DOCNUM"] == recs[0]["docnum"])
    assert head["VATAMT"] == 0.0 and head["NETAMT"] == 1800.0


def test_an_exempt_document_keeps_its_vat_price_type():
    """10-29 语料（158 本）：整单免税的进货单原生是价格类型 1 / 2、明细 VATCOD '0'、零税额 AMTRAT0，不是「0 - ไม่มี VAT」；
    「无增值税」只给不收增值税、明细也没有免税行的单。"""
    exempt = Draft("EX-RR", "RR", "2026-10-21", "P001", [Line("501780", "2", "50.00", exempt=True)],
                   expected={"net": "100.00", "vat": "0.00", "total": "100.00"})
    plain = Draft("NV-RR", "RR", "2026-10-21", "P001", [Line("501780", "2", "50.00")],
                  expected={"net": "100.00", "vat": "0.00", "total": "100.00"})
    assert exempt.vat_mode == "2" and plain.vat_mode == "0"
    from companion.express_operator.draft import from_payload
    d = from_payload("X", {"doctype": "RR", "docdate_be": "691021", "supplier": {"code": "P001"},
                           "items": [{"code": "501780", "qty": "1", "unit_price": "10", "vat_exempt": True}]})
    assert d.lines[0].exempt is True


def _engine(sim, presence=None):
    return Engine(sim, RECIPE, FakeBook(sim), presence=presence, sleep=lambda _s: None)


def test_a_slow_form_open_is_waited_for_not_judged_at_once():
    # 11-01 录制机：另开着一个 Express 时第一次开表单比平常慢，只读一次就判成画面不对、整张转人工
    d = samples()[1]
    recs, sim, site, _ = run_docs([d], with_ai=False, inject={"slow_form": 80})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"]
    assert recs[0]["checkpoints"] == 0 and not recs[0]["voided"]


def test_a_slow_save_is_waited_for_and_the_saved_document_is_not_voided():
    # 11-01 录制机：存档慢，原来读 8 次没读到正式单号就判画面不对，把存对了的单作废（HP0000118）
    d = samples()[1]
    recs, sim, _, _ = run_docs([d], with_ai=False, inject={"slow_save": 100})
    assert recs[0]["outcome"] == "saved" and recs[0]["docnum"] == "HP0000001"
    assert not recs[0]["voided"] and not any(e.startswith("void") for e in sim.log)


def test_a_person_touching_express_while_it_saves_restarts_the_wait_instead_of_failing():
    # 用户 10-30：被打断时先停、等人停手、再从断点接着做；人碰过 Express 的那一下不能当成画面不对作废
    d = samples()[1]
    sim = FakeExpress(RECIPE.data, inject={"slow_save": 300})
    paused = []

    def presence():
        if 200 <= sim.save_delay <= 205 and not paused:  # 存到一半，人在 Express 里点了一下：停下等人停手
            paused.append(sim.save_delay)
            return True
        return False

    rec = _engine(sim, presence).run(d)
    assert paused and rec["outcome"] == "saved" and rec["docnum"] == "HP0000001" and not rec["voided"]
    # 对照：同样慢、人没碰，画面宽限用完判不了——11-12 起保存键按下之后判不了先读账套：这张其实存好了，回单号、不作废
    #（以前交给人，站点再交来就从头重录，录出重复单）
    sim2 = FakeExpress(RECIPE.data, inject={"slow_save": 300})
    rec2 = _engine(sim2, lambda: False).run(samples()[1])
    assert rec2["outcome"] == "saved" and rec2["docnum"] == "HP0000001" and not rec2["voided"]


def test_a_person_touching_express_while_the_form_opens_is_waited_out():
    d = samples()[1]
    sim = FakeExpress(RECIPE.data, inject={"slow_form": 400})
    calls = []

    def presence():
        calls.append(sim.form_delay)
        if sim.form_delay and len(calls) > 5:  # 人动过、停手时表单已开好
            sim.form_delay = 0
            return True
        return False

    rec = _engine(sim, presence).run(d)
    assert rec["outcome"] == "saved" and rec["checkpoints"] == 0


def test_the_check_rereads_after_a_person_touched_express_before_judging():
    # 读画面判对错之前也先看有没有人动过：动过就等人停手、重读，读对了就算对，不截图、不转人工
    sim = FakeExpress(RECIPE.data)
    engine = _engine(sim, lambda: True)
    engine.begin(samples()[1])
    assert engine.checkpoint("after_save", "已存", {"saved": True}, reverify=lambda: "HP0000001") is True
    assert engine.rec["checkpoints"] == 0 and engine.rec["events"][-1]["after_pause"] is True


def test_abandoning_waits_for_a_slow_cancel_save_and_voids_the_half_document():
    # 11-01 录制机：第二行商品认不出要放弃，「取消」把录好的第一行存成了单；Express 慢、只读一次没读到就当没存，半截单留成有效单
    d = Draft("X-HP", "HP", "2026-10-22", "P002", [Line("501780", "1", "10.00"), Line("NOPE", "1", "10.00")], ref_no="Z9")
    sim = FakeExpress(RECIPE.data, inject={"slow_trap": 12})
    rec = _engine(sim).run(d)
    assert rec["outcome"] == "blocked" and rec["reason"] == "item_missing"
    assert rec["voided"] == ["HP0000001"] and any(e == "void HP0000001" for e in sim.log)
    assert not rec["placeholders"]


def test_a_half_document_left_saved_is_reported_not_ignored():
    # 作废没成（读不到、闸没过）时，金额对不上又没作废的单也交给人，不只报金额 0 的空单头
    from companion.express_operator import book as B

    d = Draft("X-HP", "HP", "2026-10-22", "P002", [Line("501780", "2", "10.00")], ref_no="Z9")
    head = {"DOCNUM": "HP0000123", "SUPCOD": "P002", "DOCDAT": "2026-10-22", "REFNUM": "Z9", "NETAMT": 7383.0, "DOCSTAT": "N"}
    voided = dict(head, DOCNUM="HP0000124", NETAMT=0.0, DOCSTAT="C")
    found = B.find_saved(d, {"APTRN": [head, voided], "STCRD": [], "ISVAT": []})
    assert found["docnum"] == "" and "HP0000123" in found["placeholders"]


def test_a_save_whose_number_cannot_be_read_is_confirmed_from_the_book_not_voided():
    # CC 里没接看图：「保存」已灰、单号格读不出字时，按账套里这一张（对方 + 日期 + 对方单号 + 合计）认，不作废存对了的单
    d = samples()[1]
    sim = FakeExpress(RECIPE.data, inject={"blank_docnum": True})
    rec = _engine(sim).run(d)
    assert rec["outcome"] == "saved" and rec["docnum"] == "HP0000001" and not rec["voided"]
    assert rec["readback"]["ok"]


def test_a_late_unit_dialog_is_waited_for_so_the_price_does_not_land_in_it():
    # Express 慢时单位框晚弹：不等就把单价打进单位框、整行错位（11-01 录制机怀疑的「认不出商品」）
    d = samples()[1]
    recs, sim, _, _ = run_docs([d], with_ai=False, inject={"late_unit": 6})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and not recs[0]["voided"]


def test_a_document_handed_to_a_person_keeps_a_screenshot_of_that_moment():
    """2026-11-03：转人工的单在作废前截下当时的画面（原来只截存成的单）。1.12.15 起本机路径只在 rec["evidence"]（回执
    meta.evidence），说明里不再带路径（没接 AI 时也一样）。"""
    d = samples()[1]
    sim = FakeExpress(RECIPE.data, inject={"typo_price:P002": "9"})
    saved = []
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=None, sleep=lambda _s: None,
                    evidence=lambda doc_id, png: saved.append(doc_id) or f"C:/evidence/{doc_id}.png")
    rec = engine.run(d)
    assert rec["outcome"] == "need_human"
    assert saved == [f"{d.doc_id}-need-human"]
    assert rec["evidence"] == f"C:/evidence/{d.doc_id}-need-human.png"
    assert "C:/evidence" not in rec["detail"] and rec["detail"].startswith("ai not connected · line1.price: ")


def test_a_site_without_the_ai_method_hands_the_document_to_a_person_instead_of_crashing():
    """新版 CC 桌面版先于服务端上线、或站点出错：AI 接手调不通就当判断不了，这张单转人工（原来会当崩溃）。"""
    d = samples()[1]
    sim = FakeExpress(RECIPE.data, inject={"typo_price:P002": "9"})
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=ComputerUseHelper(lambda kind, request: {"error": "http_404"}),
                    evidence=lambda doc_id, png: f"C:/evidence/{doc_id}.png", sleep=lambda _s: None)
    rec = engine.run(d)
    assert rec["outcome"] == "need_human" and rec["reason"] == "unknown_screen"
    assert sim.esc_pressed == 0



def test_a_book_with_an_editable_line_number_column_still_enters_the_item_code_in_the_item_column():
    """11-19 测试机2：账套设了「允许插入明细行」（ISINFO.INSERTIT = Y，S 盘 760 本里 206 本）时，明细最左多一栏可编辑的行号；
    代录点进明细，焦点却停在行号栏，品码打进去只剩 3 个字（「000」「53-」），整张转人工。点进明细后焦点不在点的那一栏，
    就按回车往右走到那一栏再录；没有这一栏的账套照旧（不多按一下）。"""
    recs, sim, site, shots = run_docs(samples(), inject={"line_no_column": True})
    assert [r["outcome"] for r in recs] == ["saved"] * 4
    assert all(r["readback"]["ok"] for r in recs)
    assert site.calls == [] and all(not r["fallbacks"] for r in recs)


# ── Express 无响应（12-04 706 定因：锁重试中 Express 不处理消息，读字全回空、截图卡住、打字丢字）───────────────────────
def _issues(rec, how=None):
    return [i for i in rec.get("issues", []) if i["kind"] == "lock_wait" and (how is None or i["how"] == how)]


def test_a_hung_lock_box_with_no_readable_text_is_waited_out_and_the_document_is_saved():
    """供应商回车后 Express 查对方主档要加锁、另一台电脑持着：锁框一个字都读不到（无响应）。原来重读 5 秒就当认不出的框交 AI、
    先截图（卡到锁放开）；现在进等待，不截图、不叫 AI，锁放开后接着录完；等了多久记进这张的 issues（随批次落盘）。"""
    recs, sim, site, _ = run_docs([samples()[1]], inject={"hung_lock_at:party": 40})
    rec = recs[0]
    assert rec["outcome"] == "saved" and rec["readback"]["ok"] and not rec["fallbacks"]
    assert site.calls == [] and sim.shots_while_hung == 0
    [issue] = _issues(rec)
    assert issue["how"] == "recovered" and issue["box"] == "lock" and issue["stage"] == "header"
    assert 15 <= issue["seconds"] <= 25  # 40 次假等待 × 0.5 秒，按时钟计
    assert any(e["kind"] == "lock_wait" and e.get("how") == "recovered" for e in rec["events"])


def test_a_hung_lock_that_never_clears_before_save_hands_over_once_as_record_locked(monkeypatch):
    """存单前锁一直不放：满 LOCK_WAIT_S 停下，原因 record_locked（结构认出的锁框），不改写成 left_open；放弃时不再等第二轮、
    不点锁框，Express 原样留着交人；全程不叫 AI。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 30)
    recs, sim, site, _ = run_docs([samples()[1]], inject={"hung_lock_at:party": 10 ** 6})
    rec = recs[0]
    assert rec["reason"] == "record_locked" and rec["held"] and rec["outcome"] == "blocked"
    assert site.calls == [] and sim.esc_pressed == 0
    assert [d["name"] for d in sim.dialogs] == ["hlock"]  # 锁框还在，没被点掉
    assert [i["how"] for i in _issues(rec)] == ["timeout"] and _issues(rec)[0]["hung"] is True
    assert 30 <= sim.now < 60  # 只等了一轮（原来放弃时还要再等 120 秒）
    assert not rec["voided"]


def test_express_hung_with_no_new_window_waits_then_continues():
    recs, sim, site, _ = run_docs([samples()[0]], inject={"hung_no_box:party": 30})
    rec = recs[0]
    assert rec["outcome"] == "saved" and rec["readback"]["ok"] and site.calls == []
    [issue] = _issues(rec)
    assert issue["how"] == "recovered" and issue["box"] == "none" and issue["hung"] is True


def test_express_hung_for_good_with_no_lock_box_is_unknown_screen_not_record_locked(monkeypatch):
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 20)
    recs, sim, site, shots = run_docs([samples()[0]], inject={"hung_no_box:party": 10 ** 6})
    rec = recs[0]
    assert (rec["outcome"], rec["reason"]) == ("need_human", "unknown_screen") and rec["held"]
    assert "express not responding" in rec["detail"] and site.calls == []
    assert [i["how"] for i in _issues(rec)] == ["timeout"] and _issues(rec)[0]["box"] == "none"
    assert 20 <= sim.now < 40 and not rec.get("evidence")  # 无响应不截图（desk 直接拒绝），只等一轮


def test_typing_while_express_hangs_is_not_silently_lost():
    """打对方码打到一半 Express 无响应：后面的字没送到。原来不看返回值、读回空串当「读不到」放过；现在等它恢复，整格重来
    （先全选再打），读回核对，不叫 AI。"""
    recs, sim, site, _ = run_docs([samples()[1]], inject={"hung_on_type:P002": 12})
    rec = recs[0]
    assert sim.lost_chars == list("002")  # 确实丢过字
    assert rec["outcome"] == "saved" and rec["readback"]["ok"] and site.calls == [] and not rec["fallbacks"]
    assert _issues(rec, "recovered")


def test_wait_limits_go_by_the_clock_not_by_how_many_waits():
    """Express 慢时一次读窗口就要几秒：等待时限按时钟算。每次等待实际走了 10 秒，60 秒的宽限只等 6 次左右，不是 120 次。"""
    sim = FakeExpress(RECIPE.data)
    real_do = sim.do

    def slow(a):
        if a.get("do") == "wait" and a.get("ms"):
            sim.now += 9.5
        return real_do(a)

    sim.do = slow
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    engine.begin(samples()[0])
    calls = []
    assert not engine._wait_for(lambda: calls.append(1), 60)
    assert 6 <= len(calls) <= 8


def test_a_license_box_right_after_the_form_opens_is_handled_there_not_sent_to_ai():
    """开单据窗口就弹 -330 授权框（B1 E2）：原来不查框、前台标题不是单据窗口，等满 60 秒再截图交 AI；现在当场按配方拦单。"""
    recs, sim, site, _ = run_docs([samples()[0]], inject={"box_on_open": True})
    rec = recs[0]
    assert (rec["outcome"], rec["reason"]) == ("blocked", "license") and site.calls == []
    assert rec["checkpoints"] == 0 and not rec["fallbacks"]
    assert sim.now < 30  # 没等满开窗宽限


def test_a_license_box_right_after_new_is_handled_there():
    recs, sim, site, _ = run_docs([samples()[0]], inject={"box_after_new": True})
    rec = recs[0]
    assert (rec["outcome"], rec["reason"]) == ("blocked", "license") and site.calls == [] and rec["checkpoints"] == 0


def test_a_box_unreadable_while_express_responds_is_still_reread_briefly_then_handed_over(monkeypatch):
    """读不出字、Express 却有响应的框：只短暂重读，不按 120 秒等（防止所有认不出的框都去白等）。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 3600)
    recs, sim, _, _ = run_docs([samples()[0]], with_ai=False, inject={"party:P001": {"text": "ข้อความใหม่"}})
    rec = recs[0]
    assert rec["outcome"] == "need_human" and rec["reason"] in ("unknown_screen", "left_open")
    assert sim.now < 60 and not _issues(rec, "timeout")


def test_the_lock_wait_seconds_land_in_the_batch_file(tmp_path):
    from companion.express_operator.batch import BatchState, BatchStore, Runner, no_lock

    sim = FakeExpress(RECIPE.data, inject={"hung_lock_at:party": 20})
    book = FakeBook(sim)
    engine = Engine(sim, RECIPE, book, sleep=lambda _s: None)
    state = BatchState.new("บริษัท ทดสอบ จำกัด", "TEST", str(tmp_path / "book"), [samples()[1]])
    store = BatchStore(tmp_path / "batches")

    class Session:
        def ensure_open(self):
            sim.alive = True

        def close(self):
            sim.alive = False

    Runner(state, store, engine, Session(), book, lock=no_lock, on_change=lambda _s: None, sleep=lambda _s: None).run()
    saved = store.load(state.id).docs[0]
    assert saved.status == "saved"
    [issue] = [i for i in saved.issues if i["kind"] == "lock_wait"]
    assert issue["how"] == "recovered" and issue["seconds"] >= 9


# ── 12-04 审查（medium）：拆开「不再等」与「原因不改写」、结构认框要求无响应、单张总上限、补全选 / 只补剩余的键 ──────────
def test_after_a_lock_timeout_the_cleanup_still_waits_for_a_busy_express_once_the_lock_is_gone(monkeypatch):
    """存单前锁超时停下后，锁放开了；关 Express 前收尾时 Express 忙几秒（取消 / 存档）：照等、照重读，把编辑中的单取消干净，
    不把读超时误读成「不在编辑中」留下半截单。原因仍是 record_locked。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 30)
    sim = FakeExpress(RECIPE.data, inject={"hung_lock_at:party": 10 ** 6})
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    rec = engine.run(samples()[1])
    assert rec["reason"] == "record_locked" and rec["held"] and sim.editing
    sim.hung_left, sim.after_hung = 1, None  # 另一台存完：锁放开
    sim.do({"do": "wait", "ms": 500})
    assert not sim.dialogs and sim.editing
    sim.inject["hung_on_cancel"] = 6  # 收尾时按「取消」Express 忙了几秒
    engine.settle_open()
    assert not sim.editing and not engine.rec.get("held")  # 等过去、取消干净
    assert engine.rec["reason"] == "record_locked"


def test_the_cleanup_does_not_wait_another_round_while_the_lock_is_still_there(monkeypatch):
    """12-05 真机 706 复测：交人后锁还在，关 Express 前的收尾不再等一轮（原来 settle_open 清掉「不再等」，又等锁 120 秒）。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 30)
    sim = FakeExpress(RECIPE.data, inject={"lock_at:party": 10 ** 6})
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    rec = engine.run(samples()[1])
    assert rec["reason"] == "record_locked" and rec["held"]
    now = sim.now
    engine.settle_open()
    assert engine.rec["held"] and sim.now - now < 5 and [d["name"] for d in sim.dialogs] == ["lock"]
    assert len(_issues(engine.rec)) == 1  # 只等过那一轮


def test_the_lock_box_structure_counts_only_while_express_is_not_responding():
    sim = FakeExpress(RECIPE.data)
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    kids = [["Button", 0, 0, 1, 1]] + [["Static", 0, 0, 1, 1]] * 11
    box = {"hwnd": 9, "title": "", "owned": True, "rect": [420, 690, 880, 955], "kids": kids,
           "texts": ["ยกเลิกการทำงาน"], "buttons": ["ยกเลิกการทำงาน"]}
    assert engine._lock_box(box, hung=True)  # 无响应时只读到按钮字也按结构认（审查第 5 条）
    assert engine._lock_box(dict(box, hung=True))
    assert not engine._lock_box(box)  # 有响应：同样形状的框（查找框等）不按结构认


def test_waits_in_one_document_have_a_total_limit(monkeypatch):
    """各次等待加起来有上限（WAIT_TOTAL_ROUNDS × LOCK_WAIT_S）：前面已经等过的不再给，满了照规则交人。"""
    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 100)
    monkeypatch.setattr(E, "WAIT_TOTAL_ROUNDS", 0.1)  # 总共 10 秒
    recs, sim, site, _ = run_docs([samples()[0]], inject={"hung_no_box:party": 40})  # 一次就卡 20 秒
    rec = recs[0]
    assert (rec["outcome"], rec["reason"]) == ("need_human", "unknown_screen") and site.calls == []
    assert [i["how"] for i in _issues(rec)] == ["timeout"] and _issues(rec)[0]["seconds"] < 15


def test_a_half_typed_value_without_a_select_all_in_its_batch_is_retyped_whole_not_appended():
    """AI 打字、下拉框表头这种 [type, wait] 批没有全选：打到一半无响应，重来前先补全选，不会变成 AB + ABC。"""
    from _fake_express import PARTY

    sim = FakeExpress(RECIPE.data, inject={"hung_on_type:P002": 6})
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    engine.begin(samples()[1])
    engine.ensure_form("HP")
    engine.command("new")
    sim._set_focus(("head", PARTY["HP"]))
    reply = engine.act([{"do": "type", "text": "P002"}, {"do": "wait", "ms": 200}])
    assert sim.head[PARTY["HP"]] == "P002" and sim.lost_chars == list("002")
    assert len(reply["results"]) == 2 and all(r["ok"] for r in reply["results"])


def test_a_key_run_cut_off_by_a_hang_sends_only_the_keys_that_did_not_go():
    """``{ENTER 6}`` 发了 2 下 Express 无响应：恢复后只补 4 下（desk 回 ``rest``），不整串重发、不多按。"""
    sent = []

    class Desk:
        def __init__(self):
            self.calls = 0

        def act(self, actions, windows=True):
            sent.append([a.get("text", a["do"]) for a in actions])
            main = {"hwnd": 1, "title": "Express", "owned": False, "texts": ["x"], "rect": [0, 0, 10, 10]}
            if actions[0]["do"] == "responsive":
                return {"results": [{"ok": True, "hung": False}], "windows": [main]}
            self.calls += 1
            if self.calls == 1:
                return {"results": [{"ok": False, "refused": True, "hung": True, "rest": "{ENTER 4}"},
                                    {"ok": False, "skipped": True}], "windows": [main]}
            return {"results": [{"ok": True} for _ in actions], "windows": [main]}

    engine = Engine(Desk(), RECIPE, None, sleep=lambda _s: None, clock=lambda: 0.0)
    engine.begin(None, "HP")
    engine.baseline = {1}
    reply = engine.act([{"do": "keys", "text": "{ENTER 6}"}, {"do": "wait", "ms": 300}])
    assert sent[0] == ["{ENTER 6}", "wait"] and sent[-1] == ["{ENTER 4}", "wait"]
    assert len(reply["results"]) == 2 and all(r["ok"] for r in reply["results"])


# ── 明细里品码与仓之间多停一格品名（12-20 测试机 1 NLTTEST：仓码打进品名、数量打进仓格 → 查找框 → 作废占号）─────────────────
def _with_loc():
    docs = samples()
    for d in docs:
        for line in d.lines:
            line.loc = line.loc or "01"
    return docs


def test_a_book_that_stops_on_the_item_name_gets_the_warehouse_and_quantity_in_their_own_cells():
    for name in ("NEG19-SY สินค้าทดสอบ", "NEG19-SY"):
        for docs in (samples(), _with_loc()):  # 带不带仓都一样
            recs, sim, site, _ = run_docs(docs, inject={"name_column": name})
            assert [r["outcome"] for r in recs] == ["saved"] * 4, [(r["reason"], r["detail"]) for r in recs]
            assert all(r["readback"]["ok"] and not r["voided"] and not r["fallbacks"] for r in recs)
            assert site.calls == []
            assert {r["LOCCOD"] for r in sim.book["STCRD"]} <= {"01", "02"}
            assert "cells" not in recs[0] and not recs[0]["issues"]  # 录成的不留逐格记录


def test_a_short_item_name_is_told_from_a_warehouse_code_by_the_item_master():
    sim = FakeExpress(RECIPE.data, inject={"name_column": "ไก่"})
    book = FakeBook(sim)
    book.item_names = lambda codes: {c: "ไก่" for c in codes}
    book.warehouses = lambda: {"01": "a", "02": "b"}
    rec = Engine(sim, RECIPE, book, sleep=lambda _s: None).run(_with_loc()[2])
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]


def test_a_lookup_box_names_the_cell_it_came_from_and_keeps_the_cell_log():
    d = _with_loc()[2]
    d.lines[0].loc = "99"
    [rec], _, site, _ = run_docs([d])
    assert rec["reason"] == "warehouse_missing" and site.calls == []
    [kept] = [i for i in rec["issues"] if i["kind"] == "cells"]
    assert kept["at"] == "line1.loc"
    assert [c["cell"] for c in kept["cells"]] == ["line1.item", "line1.after_item", "line1.loc"]
    assert kept["cells"][-1]["want"] == "99"


def test_a_lookup_box_after_the_last_line_is_not_blamed_on_an_item():
    """明细都录完、保存时才弹查找框：没有哪一行可怪，按认不出的画面停在保存这一步（以前按行取码会越界）。"""
    d = _with_loc()[2]
    sim = FakeExpress(RECIPE.data)
    real = sim._save
    sim._save = lambda: sim.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก")) if not sim.log.count("void") else real()
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    engine._line_cell = "item"
    rec = engine.run(d)
    # 按过保存：账套里已有单头，照「保存后出事」交人（半截单）；说明写停在保存，不怪某个物料
    assert rec["reason"] == "partial_saved" and rec["held"] and not rec.get("stop_batch")
    assert rec["detail"] == "stopped · save: lookup box"


def test_a_slow_express_still_on_the_item_cell_is_not_taken_for_the_item_name():
    for inject in ({"late_item": 4}, {"late_item": 4, "name_column": "NEG19-SY สินค้า"}):
        recs, _, site, _ = run_docs([samples()[2]], inject=dict(inject))
        assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and site.calls == [], (recs[0]["reason"], recs[0]["detail"])


def test_an_item_without_a_unit_is_named_and_both_stacked_boxes_are_closed_in_one_go():
    recs, sim, site, _ = run_docs([_with_loc()[2]], inject={"no_unit": True}, with_ai=False)
    rec = recs[0]
    assert (rec["reason"], rec["detail"]) == ("unit_missing", "501780")
    assert not sim.dialogs and not sim.editing and not rec.get("held") and site.calls == []


def test_a_line_discount_goes_into_the_cell_after_the_price_and_reads_back():
    draft = samples()[2]
    line = draft.lines[0]
    line.qty, line.unit_price, line.want = "120", "15.8925", "1907.10"
    draft.lines, draft.expected = [line, Line(line.item_code, "2", "100", line.loc)], {}
    line.disc, line.unit_price = "0.06", "15.893"  # 免税与应税混着的单，凑整留在行上
    recs, sim, site, _shots = run_docs([draft])
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and site.calls == []
    rows = [(r["UNITPR"], r["DISCAMT"], r["TRNVAL"]) for r in FakeBook(sim)._table("STCRD") if r["DOCNUM"] == recs[0]["docnum"]]
    assert rows == [(15.893, 0.06, 1907.10), (100.0, 0.0, 200.0)]


def test_the_due_date_goes_into_the_credit_days_cell_and_reads_back():
    for draft in (samples()[0], samples()[2]):
        draft.due = (draft.day + dt.timedelta(days=30)).isoformat()
        recs, sim, site, _shots = run_docs([draft])
        assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and site.calls == []
        table = "APTRN" if draft.side == "purchase" else "ARTRN"
        assert [(h["PAYTRM"], h["DUEDAT"]) for h in sim.book[table]] == [(30, draft.due)]
        sim.book[table][0]["PAYTRM"] = 0  # 存成了别的账期：读回要报出来
        found = compare(draft, sim.book, recs[0]["docnum"])
        assert [d["field"] for d in found["diffs"]] == ["credit_days"]


def test_a_form_whose_credit_cell_is_never_reached_does_not_save_with_the_master_terms():
    draft = samples()[0]
    draft.due = (draft.day + dt.timedelta(days=30)).isoformat()
    recs, sim, _site, _shots = run_docs([draft], with_ai=False, inject={"skip_label": "เครดิต"})
    assert recs[0]["outcome"] == "need_human"


def _in_unit(draft, code, factor):
    draft.lines[0].unit_code, draft.lines[0].factor = code, factor
    return draft


def test_a_line_is_entered_in_the_unit_the_direct_write_uses():
    """12-22 原生记录：换单位后倍数变 0、回车不放行，两格都要填；单位就是默认的那个，回车两次过。"""
    for default, want in ((("พค", "7.0"), ("พค", "7")), (("พค", "7.0"), ("ชน", "1")), (("ชน", "1.0"), ("พค", "7"))):
        for background in (False, True):
            draft = _in_unit(samples()[2], *want)
            sim = FakeExpress(RECIPE.data, background=background)
            sim.unit_defaults = {"501780": default}
            rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
            assert rec["outcome"] == "saved" and rec["readback"]["ok"], (default, want, rec)
            row = sim.book["STCRD"][0]
            assert (row["TQUCOD"], row["TFACTOR"], row["TRNQTY"]) == (want[0], float(want[1]), 3.0)


def test_the_readback_reports_a_line_saved_in_another_unit():
    recs, sim, _site, _shots = run_docs([_in_unit(samples()[2], "พค", "7")])
    sim.book["STCRD"][0].update(TQUCOD="ชน", TFACTOR=1.0, XTRNQTY=3.0)
    found = compare(_in_unit(samples()[2], "พค", "7"), sim.book, recs[0]["docnum"])
    assert [d["field"] for d in found["diffs"]] == ["line1.unit", "line1.factor", "line1.base_qty"]


def test_a_service_line_takes_the_invoice_wording_where_the_book_lets_the_name_be_edited():
    """对照直写 G-08：非库存行直写写票面品名。品名可改的账套填进品名格；不可改的没有这一格，照旧。"""
    for inject in ({"name_column": "ค่าบริการทั่วไป"}, {}):
        draft = samples()[0]
        draft.lines[0].name = "ค่าขนส่งเดือน ต.ค."
        recs, sim, _site, _shots = run_docs([draft], with_ai=False, inject=inject)
        assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"], recs[0]
        names = [row.get("name") for row in sim.saved_grid]
        assert names[:2] == (["ค่าขนส่งเดือน ต.ค.", "ค่าบริการทั่วไป"] if inject else [None, None])


def test_an_item_with_an_empty_name_still_steps_past_the_name_cell():
    """D-04：主档品名空着的物料停在品名格时格里没有字；账套设置写着品名可改就认它是品名格，不把仓码打进品名。"""
    draft = samples()[0]
    draft.lines[0].loc = "02"
    sim = FakeExpress(RECIPE.data, inject={"name_column": ""})
    book = FakeBook(sim)
    book.name_editable = lambda side: side == "purchase"
    rec = Engine(sim, RECIPE, book, sleep=lambda _s: None).run(draft)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec
    assert sim.book["STCRD"][0]["LOCCOD"] == "02"


def test_documents_longer_than_the_grid_shows_are_entered_whole():
    """D-09（12-22 真机 12 行采购两次停在第 6 行后）：明细表显示 6 行，录满滚屏后下一行反而更靠上。"""
    for count in (6, 7, 12, 30):
        for doc in (samples()[0], samples()[2]):
            for inject in ({}, {"name_column": "สินค้า"}, {"line_no_column": True}, {"name_column": "สินค้า", "line_no_column": True}):
                draft = Draft(doc.doc_id, doc.doc_type, doc.date, doc.party_code,
                              [Line(("501780", "500310")[n % 2], str(n + 1), "10") for n in range(count)], ref_no=doc.ref_no)
                sim = FakeExpress(RECIPE.data, inject=dict(inject))
                rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
                assert rec["outcome"] == "saved" and rec["readback"]["ok"], (count, doc.doc_type, inject, rec.get("detail"))
                assert [r["TRNQTY"] for r in sim.book["STCRD"]] == [float(n + 1) for n in range(count)] and not rec["voided"]


def test_a_void_that_did_not_take_is_reported_as_left_in_the_book():
    """P-08：作废没成的单不能说成「已作废」，要当没作废的半截单报给人。"""
    for works in (True, False):
        draft = samples()[0]
        draft.lines[1].item_code = "NOPE"
        sim = FakeExpress(RECIPE.data)
        if not works:
            sim._void = lambda: None
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
        assert rec["outcome"] != "saved"
        assert (rec["voided"], rec["placeholders"]) == ((["RR0000001"], []) if works else ([], ["RR0000001"]))
        assert any(r["reason"] == "voided" for r in rec["reports"]) is works


def test_a_unit_other_than_the_one_the_form_brings_is_taken_in_the_background():
    """D-11（12-22 真机 RR2400204 / IV2300018）：后台打进单位框的字 Express 不当成换了单位；先让单位框以为自己是激活的就认。"""
    for doc in (samples()[0], samples()[2]):
        for background in (False, True):
            for brought, unit, factor in ((("พค", "7.0"), "ชน", "1"), (("ชน", "1.0"), "พค", "7"), (("พค", "7.0"), "พค", "7")):
                draft = Draft(doc.doc_id, doc.doc_type, doc.date, doc.party_code,
                              [Line("501780", "3", "10", unit_code=unit, factor=factor), Line("500310", "2", "50")], ref_no=doc.ref_no)
                sim = FakeExpress(RECIPE.data, background=background)
                sim.unit_defaults = {"501780": brought}
                rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
                assert rec["outcome"] == "saved" and rec["readback"]["ok"], (doc.doc_type, background, unit, rec["detail"])
                row = sim.book["STCRD"][0]
                assert (row["TQUCOD"], row["TFACTOR"], row["XTRNQTY"]) == (unit, float(factor), 3 * float(factor))


def test_a_total_that_shows_only_a_dash_is_not_read_as_a_number():
    """P-11：底部合计格只有「-」时原来抛异常、整批停下。"""
    engine = _engine(FakeExpress(RECIPE.data))
    engine.draft, engine.form = samples()[0], RECIPE.forms["RR"]
    engine.field_map = lambda: {n: {"label": label, "text": text, "rect": [n, 0, n + 1, 1]}
                                for n, (label, text) in enumerate((("จำนวนเงิน", "-"), ("%", "."), ("จำนวนเงินรวมทั้งสิ้น", "")))}
    looked = []
    engine.checkpoint = lambda *a, **_k: looked.append(a[0])
    assert engine.check_totals("text") is True and looked == ["before_save"]


def test_a_discount_express_carries_over_from_the_last_document_is_replaced_or_cleared():
    """D-12（12-22 真机，采购 RR2400199、销售 IV0000599）：同一对方同一物料，上一张的折扣自动带进折扣格。"""
    for doc in (samples()[0], samples()[2]):
        for background in (False, True):
            for carried, disc, inject in (("      0.06", "", {}), ("10%", "", {}), ("0.06", "0.02", {}), ("0.00", "", {}),
                                          ("0.06", "", {"no_delete": True})):
                lines = [Line("501780", "3", "90.01" if disc else "90", disc=disc), Line("500310", "2", "50")]
                draft = Draft(doc.doc_id, doc.doc_type, doc.date, doc.party_code, lines, ref_no=doc.ref_no)
                sim = FakeExpress(RECIPE.data, background=background, inject=dict(inject))
                sim.carried = {"501780": carried}
                rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
                assert rec["outcome"] == "saved" and rec["readback"]["ok"], (doc.doc_type, carried, disc, rec.get("detail"))
                assert [r["DISCAMT"] for r in sim.book["STCRD"]] == [float(disc or 0), 0.0]


def _late_enter(sim, on, ms=1500):
    """第一次在 ``on(sim)`` 为真时按的回车，过 ``ms`` 毫秒才生效。"""
    real, held, do = sim._enter, [], sim.do

    def enter():
        if on(sim) and not getattr(sim, "held_once", False):
            sim.held_once = True
            held.append(sim.now + ms / 1000)
        else:
            real()

    def run(action):
        out = do(action)
        if held and sim.now >= held[0]:
            held.clear()
            real()
        return out

    sim._enter, sim.do = enter, run


def test_a_slow_express_does_not_take_the_factor_or_the_discount_into_the_wrong_cell():
    for on in (lambda s: s.focus == ("unit", "code"), lambda s: s.focus == ("unit", "mult"),
               lambda s: bool(s.focus) and s.focus[0] == "grid" and s.focus[2] == "price"):
        draft = samples()[2]
        draft.lines = [Line("501780", "3", "90.01", unit_code="พค", factor="7", disc="0.02")]
        sim = FakeExpress(RECIPE.data)
        _late_enter(sim, on)
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
        assert sim.held_once and rec["outcome"] == "saved" and rec["readback"]["ok"], rec["detail"]


def test_stock_quantities_are_compared_to_three_decimals():
    """真账套：35.851 × 35.851 存成 1285.294；双精度栏带尾巴。都不算不符。"""
    draft = samples()[2]
    draft.lines = [Line("501780", "1.1", "10", unit_code="พค", factor="12")]
    sim = FakeExpress(RECIPE.data)
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
    for stored, fine in ((1.1 * 12, True), (13.2004, True), (13.21, False)):
        sim.book["STCRD"][0]["XTRNQTY"] = stored
        assert compare(draft, sim.book, rec["docnum"])["ok"] is fine


def test_a_complete_document_whose_void_did_not_take_is_named_and_read_first_next_time():
    draft = samples()[0]
    sim = FakeExpress(RECIPE.data)
    sim._void = lambda: None
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)

    def stop(*_a):
        raise NeedHuman("unknown_screen", "totals")

    engine.check_totals = stop
    rec = engine.run(draft)
    assert (rec["voided"], rec["placeholders"], rec["recheck"]) == ([], ["RR0000001"], True)


def test_the_rounding_leftover_goes_into_the_header_discount_before_the_lines():
    """单头折扣不会变成这件物料下次的默认折扣（12-22 原生记录 RR2400201）；行合计多几分，单据合计与票面一致。"""
    for doc in (*samples(),):
        for background in (False, True):
            draft = Draft(doc.doc_id, doc.doc_type, doc.date, doc.party_code, [Line("501780", "120", "15.8925", want="1907.10"),
                          Line("500310", "2", "100")], ref_no=doc.ref_no, vat_included=doc.vat_included)
            want = draft.totals()
            assert fit_lines(draft, 3, 1) == [] and draft.head_disc == "0.06"
            assert draft.totals() == want
            sim = FakeExpress(RECIPE.data, background=background)
            rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
            assert rec["outcome"] == "saved" and rec["readback"]["ok"], (doc.doc_type, rec["detail"], rec["readback"])
            head = (sim.book["APTRN"] + sim.book["ARTRN"])[0]
            assert head["DISCAMT"] == 0.06 and [r["DISCAMT"] for r in sim.book["STCRD"]] == [0.0, 0.0]


def test_a_supplier_without_a_rate_gets_the_invoice_rate_before_the_lines():
    """D-13：原生记录 RR0000668：税率格在进明细前能填，一进明细就变灰。"""
    for both in (False, True):
        draft = samples()[0]
        draft.tax_rate = "7"
        if both:
            draft.lines = [Line("501780", "120", "15.8925", want="1907.10")]
            fit_lines(draft, 3, 1)
        sim = FakeExpress(RECIPE.data)
        sim.party_rates = {draft.party_code: "0.00"}
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)
        assert rec["outcome"] == "saved" and rec["readback"]["ok"], (rec["detail"], rec["readback"])
        assert sim.book["APTRN"][0]["VATRAT"] == 7.0 and sim.book["APTRN"][0]["VATAMT"] > 0
    draft = samples()[0]
    sim = FakeExpress(RECIPE.data)
    sim.party_rates = {draft.party_code: "0.00"}
    assert Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None).run(draft)["outcome"] != "saved"  # 没填就录不成


def test_a_slow_express_does_not_walk_past_the_header_discount():
    draft = samples()[0]
    draft.lines = [Line("501780", "120", "15.8925", want="1907.10")]
    fit_lines(draft, 3, 1)
    sim = FakeExpress(RECIPE.data)
    _late_enter(sim, lambda s: s.focus == ("head", "ประเภทราคา"))
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
    assert sim.held_once and rec["outcome"] == "saved" and rec["readback"]["ok"], rec["detail"]


def test_a_sale_below_cost_is_saved_through_a_notice_for_every_line():
    """D-15（12-22 真机 IV2300017）：每个低于成本的行弹一次 4653，只有「ตกลง」；直写不查，这里照存。正文里的物料码 4224 不当成负库存。"""
    draft = samples()[2]
    draft.lines = [Line("501780", str(n + 1), "10") for n in range(12)]
    recs, sim, site, _shots = run_docs([draft], inject={"below_cost": 12})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and site.calls == [], recs[0]["detail"]
    assert sim.inject["below_cost"] == 0


def test_the_outstanding_deposit_question_is_declined_and_the_document_is_saved():
    """12-22 云端真机：供应商有没冲完的定金时 Express 在第 1 行问要不要拿来冲这张单（Message#. 4652）。配方固定按 ยกเลิก（不冲，
    冲不冲是人的决定，与直写一致），照常录完存好；不交 AI、不白等认不出的框。"""
    d = samples()[0]
    recs, sim, site, _ = run_docs([d], with_ai=False, inject={f"deposit:{d.party_code}": True})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and not sim.dialogs
    assert ("4652", "ยกเลิก") in sim.pressed and ("4652", "ตกลง") not in sim.pressed
    assert site.calls == [] and not any(e["kind"] == "lock_wait" for e in recs[0]["events"])


def test_item_codes_are_typed_without_the_separators_the_books_code_picture_fills_in_itself():
    """12-22 云端真机：TEST 的 ISINFO.STPICT = 99-!!!!-!!!!!!，光标到分隔位时 Express 自己补「-」并跳过，照原样敲成了
    15--GEN-I-PS2。固定位上正是那个字符就不敲；编码里的空格照敲；编码不合格式、账套没有格式都原样敲（读回核对兜底）。"""
    from companion.express_operator import book as B

    pict = "99-!!!!-!!!!!!      "
    assert B.keys_for_picture("15-GENI-PS2", pict) == "15GENIPS2"
    assert B.keys_for_picture("14-SUH -PS2", pict) == "14SUH PS2"
    assert B.keys_for_picture("08-ADI -F72017", pict) == "08ADI F72017"
    assert B.keys_for_picture("15", pict) == "15" and B.keys_for_picture("15-", pict) == "15"
    assert B.keys_for_picture("15GENIPS2", pict) == "15GENIPS2"            # 固定位上不是「-」：不合格式，原样
    assert B.keys_for_picture("15-GENI-PS2-TOO-LONG-CODE", pict) == "15-GENI-PS2-TOO-LONG-CODE"
    for none in ("", "   ", "!!!!!!!!!!!!!!!", "999999"):                       # 没有分隔符的格式：原样
        assert B.keys_for_picture("15-GENI-PS2", none) == "15-GENI-PS2"
    assert B.keys_for_picture("1101-01", "9999-99        ") == "110101"

    sim = FakeExpress(RECIPE.data)
    book = FakeBook(sim)
    engine = Engine(sim, RECIPE, book, sleep=lambda _s: None)
    engine.begin(samples()[0])
    assert engine._item_keys("15-GENI-PS2") == "15-GENI-PS2"                   # 账套对象读不到格式：原样
    book.picture = lambda name="STPICT": pict if name == "STPICT" else ""
    assert engine._item_keys("15-GENI-PS2") == "15GENIPS2"
    assert any(e["kind"] == "item_picture" for e in engine.rec["events"])


def test_the_code_picture_is_read_once_from_the_books_settings_and_missing_reads_as_none(tmp_path):
    from companion.express_operator.book import DbfBook

    book = DbfBook(tmp_path)
    calls = []
    book._tail = lambda name, start: calls.append(name) or [{"STPICT": "99-!!!!-!!!!!!      ", "GLPICT": "9999-99   "}]
    assert book.picture() == "99-!!!!-!!!!!!" and book.picture("STPICT") == "99-!!!!-!!!!!!" and calls == ["ISINFO"]
    assert book.picture("JBPICT") == ""
    broken = DbfBook(tmp_path)
    broken._tail = lambda name, start: (_ for _ in ()).throw(OSError("gone"))
    assert broken.picture() == ""


def test_the_book_is_confirmed_after_the_form_opens_and_before_anything_is_typed():
    """12-22 云端真机：这版 Express 停在主窗时不开表文件，核账套推迟到单据窗口打开之后。核上了照常录；核不上：刚开的单据窗口
    关掉、一个字没写、这一张按原因停。同一种单第二张（窗口还开着）也照样先问一次。"""
    from companion.express_operator.engine import NeedHuman

    good = samples()[1]
    sim = FakeExpress(RECIPE.data)
    asked = []
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None,
                    confirm_book=lambda: asked.append(len(sim.book["APTRN"])))
    assert engine.run(good)["outcome"] == "saved" and asked == [0]   # 问的时候账套里还没有这张
    again = Draft("X-HP9", good.doc_type, good.date, good.party_code, good.lines, ref_no="Z77")
    assert engine.run(again)["outcome"] == "saved" and len(asked) == 2

    sim2 = FakeExpress(RECIPE.data)

    def refuse():
        raise NeedHuman("company_mismatch", "book files held in another account set")

    engine2 = Engine(sim2, RECIPE, FakeBook(sim2), sleep=lambda _s: None, confirm_book=refuse)
    rec = engine2.run(good)
    assert rec["outcome"] == "need_human" and rec["reason"] == "company_mismatch"
    assert sim2.book["APTRN"] == [] and engine2.form_open is None


VOIDED_ON_LEAVING = Draft("V-1", "RR", "2026-10-20", "P001", [Line("501780", "1", "10.00"), Line("NOPE", "1", "1.00")], ref_no="INV-310")


@pytest.mark.parametrize("inject", [{"slow_void": 3}, {"slow_void": 30}, {"lock_on_void": 5}, {"lock_on_void": 5, "lock_reads_late": True}],
                         ids=["a little late", "half a minute late", "a lock that is let go", "a lock that is let go, read too late"])
def test_the_void_when_leaving_a_document_waits_for_the_confirm_box(inject):
    """D-310：放弃时有明细的单已经存了，要作废掉。原来发了作废命令只等 1 秒：框晚弹、先弹锁框的，没点到就往下走，单还有效、框留在 Express 上。"""
    recs, sim, _, _ = run_docs([VOIDED_ON_LEAVING], with_ai=False, inject=dict(inject))
    rec = recs[0]
    assert rec["outcome"] != "saved" and (rec["voided"], rec["placeholders"]) == (["RR0000001"], []), rec
    assert sim.dialogs == [] and [r["DOCSTAT"] for r in sim.book["APTRN"]] == ["C"] and not rec.get("held")


@pytest.mark.parametrize("more", [{}, {"asks_after_lock_cancel": 4}, {"lock_reads_late": True}, {"lock_reads_late": True, "asks_after_lock_cancel": 4},
                                  {"lock_reads_late": True, "lock_busy": 3}],
                         ids=["lock only", "asks after the lock box", "read too late", "read too late, asks after the lock box", "no answer to the first clicks"])
def test_a_void_that_cannot_get_the_lock_leaves_the_document_named_and_no_box(more):
    recs, sim, _, _ = run_docs([VOIDED_ON_LEAVING], with_ai=False, inject={"lock_on_void": 10_000, **more})
    rec = recs[0]
    assert rec["voided"] == [] and "RR0000001" in [*rec["placeholders"], rec.get("void_refused")] and rec["recheck"], rec
    assert sim.dialogs == [] and [r["DOCSTAT"] for r in sim.book["APTRN"]] == ["N"] and not rec.get("held")
    assert not any(r.get("reason") == "voided" for r in rec["reports"]) and ("void", "ตกลง") not in sim.pressed


def test_a_lock_met_before_the_void_was_sent_is_not_cancelled():
    """发作废之前核画面那一眼就等满了：锁框不是作废弹的，不点它，原样留给人。"""
    from companion.express_operator.engine import Blocked

    sim = FakeExpress(RECIPE.data)
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    engine.begin(VOIDED_ON_LEAVING)
    sim.dialog("lock", "", "ไฟล์ APTRN กำลังพยายามล็อค...", buttons=("ยกเลิกการทำงาน",))
    boxes = list(sim.dialogs)

    def same():
        raise Blocked("record_locked", "x")

    engine._asked_void, engine._touched = "", True
    with pytest.raises(Blocked):
        engine._void_now("RR0000001", same)
    assert sim.dialogs == boxes and engine._asked_void == ""
