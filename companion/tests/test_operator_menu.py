# -*- coding: utf-8 -*-
"""代录遇到定制菜单（1.12.15，11-05 测试机 T9MANAC7）：按编号 → 文字 → 子菜单里唯一的命令找；子菜单几个命令按载荷的选择
或付款方式定，定不下来只停这一张（menu_choice）；文字对不上交 AI 用 express_menu 选、选对记进本机；任何意外都收尾成明确状态。"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from _fake_express import FakeBook, FakeExpress, FakeSite, express_settings, tiny_png

from companion.express_operator import contract as K
from companion.express_operator import menu as M
from companion.express_operator import recipe as R
from companion.express_operator.batch import BatchState, BatchStore, Runner, no_lock
from companion.express_operator.desk import MenuAmbiguous, Refused
from companion.express_operator.draft import Draft, Line, from_payload
from companion.express_operator.engine import Engine, NeedHuman
from companion.express_operator.helper import ComputerUseHelper
from companion.express_operator.host import Host
from companion.express_operator.probe import MenuMemory, ProbeStore, probe_form

RECIPE = R.load()
CASH_TEXT = "ซื้อเงินสด-ทั่วไป (ไม่รวม ปตท)"
TMB_TEXT = "ซื้อโดยโอนผ่าน TMB 2-01792-3"


def item(text, cmd=0, items=None, grey=False):
    return {"text": text, "cmd": cmd, "sub": items is not None, "grey": grey, "items": items or []}


def t9_menu(cash_items=None):
    """11-05 测试机 T9MANAC7 的「1.ซื้อ」：2 是子菜单（两套单号），4 是命令；另带一个普通的「2.ขาย」。"""
    buy = [item("1. ใบสั่งซื้อ", 50000),
           item("2. ซื้อเงินสด", items=cash_items if cash_items is not None
                else [item(f"1. {CASH_TEXT}", 50001), item(f"2. {TMB_TEXT}", 50002)]),
           item("4. ซื้อเงินเชื่อ", 50004)]
    sell = [item("2. ขายเงินสด", 60002), item("4. ขายเงินเชื่อ", 60004)]
    return [item("1.ซื้อ", items=buy), item("2.ขาย", items=sell)]


FORMS = {50001: "HP", 50002: "HP", 50003: "HP", 50004: "RR", 60002: "HS", 60004: "IV"}


def hp(doc_id="S-HP-1", **hint):
    return Draft(doc_id, "HP", "2026-10-21", "P002", [Line("500310", "10", "25.00")], ref_no="RC-0921", **hint)


def rr(doc_id="S-RR-1"):
    return Draft(doc_id, "RR", "2026-10-20", "P001", [Line("501780", "2", "1250.00")], ref_no="INV-7781")


class Shots:
    def __init__(self, tmp_path):
        self.root, self.saved = tmp_path / "evidence", []

    def __call__(self, doc_id, png):
        self.saved.append(doc_id)
        return self.root / f"{doc_id}.png"


def engine_for(tmp_path, menus, *, transport=None, store=None, titles=None, evidence=None):
    sim = FakeExpress(RECIPE.data, menus=menus, menu_forms=FORMS, menu_titles=titles)
    helper = ComputerUseHelper(transport, sleep=lambda _s: None) if transport else None
    memory = MenuMemory(store or ProbeStore(tmp_path / "probe.json"), "c:\\book", RECIPE.version)
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=helper, sleep=lambda _s: None, menus=memory,
                    evidence=evidence or Shots(tmp_path))
    return engine, sim


class Scripted:
    """假模型站点：按顺序回一串工具调用（每轮一组），记下请求。"""

    def __init__(self, turns):
        self.turns, self.calls, self.requests = list(turns), [], []

    def __call__(self, kind, request):
        self.calls.append(kind)
        self.requests.append(copy.deepcopy(request))
        uses = self.turns.pop(0) if self.turns else [{"name": "finish", "input": {"status": "need_human", "note": "?"}}]
        n = len(self.calls)
        return {"content": [{"type": "tool_use", "id": f"tu_{n}_{i}", "name": u["name"], "input": u["input"]}
                            for i, u in enumerate(uses)], "stop_reason": "tool_use"}


# ── 纯函数 ──────────────────────────────────────────────────────────────────
def test_resolve_by_number_text_name_and_the_single_command_of_a_submenu():
    tree = t9_menu()
    assert M.resolve(tree, ["2", "4"], "ขายเงินเชื่อ") == (60004, True)  # 编号原样对上
    assert M.resolve(tree, ["1", "4", "1"], "ซื้อเงินเชื่อ") == (50004, False)  # 这家 4 是命令：按单据名认
    assert M.resolve(tree, ["1", "ซื้อเงินเชื่อ"]) == (50004, False)  # 按文字
    assert M.resolve(tree, ["1", "9"], "ซื้อเงินเชื่อ") == (50004, False)  # 编号找不到按单据名
    with pytest.raises(MenuAmbiguous) as caught:
        M.resolve(tree, ["1", "2"], "ซื้อเงินสด")
    assert caught.value.options == [CASH_TEXT, TMB_TEXT] and caught.value.path == ["1", "2"]
    one = t9_menu([item(f"1. {CASH_TEXT}", 50001), item("2. ปิด", 50009, grey=True)])
    assert M.resolve(one, ["1", "2"], "ซื้อเงินสด") == (50001, False)  # 灰掉的不算
    with pytest.raises(Refused):
        M.resolve(tree, ["1", "4", "1"], "อื่น")  # 是命令、路径还没完、名字也对不上：交 AI
    with pytest.raises(Refused):
        M.resolve(tree, ["3"], "")


def test_pick_by_remembered_text_then_by_payment_route():
    options = [CASH_TEXT, TMB_TEXT]
    assert M.pick(options, pay_route="cash") == CASH_TEXT
    assert M.pick(options, pay_route="transfer") == TMB_TEXT
    assert M.pick(options, form_choice=f"2. {TMB_TEXT}") == TMB_TEXT
    assert M.pick(options, form_choice="ซื้อโดยโอนผ่าน TMB", pay_route="cash") == TMB_TEXT  # 记住的优先
    assert M.pick(options) == ""
    assert M.pick(["ซื้อเงินสด สาขา 1", "ซื้อเงินสด สาขา 2"], pay_route="cash") == ""  # 不唯一不猜
    assert M.pick(["ซื้อผ่าน KBANK", "ซื้อผ่าน SCB"], pay_route="transfer") == ""
    assert M.pick(["ซื้อเงินสด", "ซื้อผ่าน kbank"], pay_route="transfer") == "ซื้อผ่าน kbank"


def test_a_remembered_menu_text_no_longer_offered_is_asked_again_not_replaced():
    """11-22：记住的子菜单文字已不在这一层的命令里（菜单改了）→ 当没记住、回空串问人，不按付款方式另挑一项。"""
    options = [CASH_TEXT, TMB_TEXT]
    assert M.pick(options, form_choice="ซื้อผ่าน KTB ที่ปิดไปแล้ว", pay_route="cash") == ""
    assert M.pick(options, form_choice="ซื้อผ่าน KTB ที่ปิดไปแล้ว", pay_route="transfer") == ""


def test_payload_brings_the_two_menu_choices_and_old_payloads_leave_them_empty():
    job = {"doctype": "HP", "docdate_be": "691021", "supplier": {"code": "P002"},
           "items": [{"code": "500310", "qty": "1", "unit_price": "1"}],
           "operator": {"form_choice": TMB_TEXT, "pay_route": "Transfer"}}
    d = from_payload("x", job)
    assert (d.form_choice, d.pay_route) == (TMB_TEXT, "transfer")
    job["operator"] = {"pay_route": "card"}
    d = from_payload("x", job)
    assert (d.form_choice, d.pay_route) == ("", "")
    assert K.level("menu_choice") == K.HUMAN and "menu_choice" not in K.BATCH_STOPPERS


# ── 引擎 ────────────────────────────────────────────────────────────────────
def test_cash_route_picks_the_general_cash_command_and_the_form_opens(tmp_path):
    site = Scripted([])
    engine, sim = engine_for(tmp_path, t9_menu(), transport=site)
    rec = engine.run(hp(pay_route="cash"))
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert sim.menu_sent == [50001] and site.calls == []
    assert not (tmp_path / "probe.json").exists()  # 业务选择不记在本机


def test_two_commands_and_no_choice_holds_this_document_without_ai(tmp_path):
    site = Scripted([])
    engine, sim = engine_for(tmp_path, t9_menu(), transport=site)
    rec = engine.run(hp())
    assert rec["outcome"] == "need_human" and rec["reason"] == "menu_choice"
    assert rec["menu_options"] == [CASH_TEXT, TMB_TEXT]
    assert site.calls == [] and sim.form is None and sim.menu_sent == []


def test_remembered_text_opens_the_transfer_series_with_its_own_window_name(tmp_path):
    engine, sim = engine_for(tmp_path, t9_menu(), titles={50002: "HP - ซื้อโดยโอนผ่าน TMB"})
    rec = engine.run(hp(form_choice=TMB_TEXT))
    assert rec["outcome"] == "saved" and sim.menu_sent == [50002]
    # 同一种单换了另一套：不沿用开着的窗口，关掉按这张的选择重开
    rec = engine.run(hp("S-HP-2", pay_route="cash"))
    assert rec["outcome"] == "saved" and sim.menu_sent == [50002, 50001]


def test_a_submenu_with_one_command_and_a_command_where_the_recipe_has_a_submenu_need_no_ai(tmp_path):
    site = Scripted([])
    engine, sim = engine_for(tmp_path, t9_menu([item(f"1. {CASH_TEXT}", 50001)]), transport=site)
    assert engine.run(hp())["outcome"] == "saved"
    assert engine.run(rr())["outcome"] == "saved"  # 配方 1→4→1，这家 4 就是命令
    assert sim.menu_sent == [50001, 50004] and site.calls == []


def renamed_menu():
    """这家把现购改名、换了编号（文字对不上配方）。"""
    return [item("1.ซื้อ", items=[item("3. ซื้อสด", 50003), item("4. ซื้อเงินเชื่อ", 50004)])]


def test_menu_text_mismatch_goes_to_ai_which_picks_with_express_menu_and_the_path_is_remembered(tmp_path):
    site = Scripted([[{"name": "express_menu", "input": {"read": True}}],
                     [{"name": "express_menu", "input": {"path": ["1", "ซื้อสด"]}}],
                     [{"name": "finish", "input": {"status": "resolved", "note": "opened"}}]])
    store = ProbeStore(tmp_path / "probe.json")
    engine, sim = engine_for(tmp_path, renamed_menu(), transport=site, store=store)
    rec = engine.run(hp())
    assert rec["outcome"] == "saved" and sim.menu_sent == [50003]
    assert {"reason": "ai_resolved", "where": "form_menu"} in rec["reports"]
    first = site.requests[0]
    assert any(t.get("name") == "express_menu" for t in first["tools"])
    assert "ซื้อสด" in first["messages"][0]["content"][0]["text"]  # 目标里带菜单树
    results = [b for b in site.requests[1]["messages"][-1]["content"] if b.get("type") == "tool_result"]
    assert "toolset_name" not in results[0] and "3. ซื้อสด" in json.dumps(results[0], ensure_ascii=False)
    saved = json.loads((tmp_path / "probe.json").read_text(encoding="utf-8"))
    assert saved[f"c:\\book|{RECIPE.version}|HP|menu"]["path"] == ["1", "ซื้อสด"]
    # 同一本账套下次：直接用记住的路径，不再调 AI
    again = Scripted([])
    engine2, sim2 = engine_for(tmp_path, renamed_menu(), transport=again, store=store)
    assert engine2.run(hp("S-HP-2"))["outcome"] == "saved"
    assert again.calls == [] and sim2.menu_sent == [50003]


def test_ai_reaching_a_submenu_with_several_commands_does_not_guess(tmp_path):
    tree = [item("1.ซื้อ", items=[item("7. สด", items=[item(f"1. {CASH_TEXT}", 50001), item(f"2. {TMB_TEXT}", 50002)])])]
    site = Scripted([[{"name": "express_menu", "input": {"path": ["1", "7"]}}]] * 2)
    engine, sim = engine_for(tmp_path, tree, transport=site)
    rec = engine.run(hp())
    assert rec["reason"] == "menu_choice" and rec["menu_options"] == [CASH_TEXT, TMB_TEXT]
    assert not (tmp_path / "probe.json").exists()  # 窗口没开成：AI 走的路径不记
    rec = engine.run(hp("S-HP-2", pay_route="transfer"))
    assert rec["outcome"] == "saved" and sim.menu_sent == [50002]
    calls = len(site.calls)
    rec = engine.run(hp("S-HP-3", pay_route="cash"))  # 开成过：记住到子菜单的路径，之后不再调 AI
    assert rec["outcome"] == "saved" and sim.menu_sent == [50002, 50001] and len(site.calls) == calls


def test_ai_that_cannot_open_the_form_hands_over_with_a_screenshot(tmp_path):
    site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": "no such menu"}}]] * 2)
    shots = Shots(tmp_path)
    engine, sim = engine_for(tmp_path, renamed_menu(), transport=site, evidence=shots)
    rec = engine.run(hp())
    assert rec["outcome"] == "need_human" and rec["reason"] == "unknown_screen"
    assert rec["evidence"].endswith("S-HP-1-need-human.png") and "need-human.png" not in rec["detail"]
    assert rec["detail"].startswith("ai: no such menu · ")
    assert "S-HP-1-need-human" in shots.saved
    assert not (tmp_path / "probe.json").exists()


# ── 批次 / 宿主 ────────────────────────────────────────────────────────────
class Session:
    def __init__(self, sim, fail=None):
        self.sim, self.fail, self.closed = sim, fail, 0

    def ensure_open(self):
        if self.fail:
            raise self.fail
        self.sim.alive = True

    def close(self):
        self.sim.alive = False
        self.closed += 1


def runner_for(tmp_path, drafts, menus, *, transport=None, probe_error=None, session_error=None):
    engine, sim = engine_for(tmp_path, menus, transport=transport)
    book = engine.book
    state = BatchState.new("x", "TEST", str(tmp_path / "book"), drafts)

    def probe(doc_type):
        if probe_error:
            raise probe_error
        return probe_form(engine, doc_type)

    session = Session(sim, session_error)
    r = Runner(state, BatchStore(tmp_path / "batches"), engine, session, book, probe=probe, lock=no_lock,
               sleep=lambda _s: None)
    return r, sim, session


def test_probe_with_two_commands_holds_only_this_document_and_the_next_one_uses_its_route(tmp_path):
    site = Scripted([])
    r, sim, _ = runner_for(tmp_path, [hp("A"), hp("B", pay_route="cash")], t9_menu(), transport=site)
    a = r.run_one("A")
    assert (a.status, a.reason, a.menu_options) == (K.WAITING, "menu_choice", [CASH_TEXT, TMB_TEXT])
    assert r.state.status != K.BATCH_STOPPED and site.calls == []
    b = r.run_one("B")
    assert b.status == K.SAVED and sim.menu_sent == [50001]  # 探路按现金那项开，录单沿用开着的同一个窗口


def test_probe_raising_anything_stops_the_batch_with_a_clear_state(tmp_path):
    r, sim, _ = runner_for(tmp_path, [hp("A"), hp("B")], t9_menu(), probe_error=RuntimeError("boom"))
    d = r.run_one("A")
    assert (d.status, d.reason) == (K.WAITING, "unknown_screen") and "RuntimeError: boom" in d.detail
    assert "need-human.png" not in d.detail and d.evidence.endswith("A-need-human.png")
    saved = BatchStore(tmp_path / "batches").load(r.state.id)
    assert saved.status == K.BATCH_STOPPED and saved.reason == "unknown_screen" and saved.current == ""


def test_opening_express_raising_anything_is_settled_the_same_way(tmp_path):
    r, *_ = runner_for(tmp_path, [hp("A")], t9_menu(), session_error=OSError("pipe"))
    d = r.run_one("A")
    assert (d.status, d.reason) == (K.WAITING, "unknown_screen")
    assert r.state.status == K.BATCH_STOPPED


def host_factory(tmp_path, menus, sims, *, transport=None, crash=None):
    def factory(state, store, settings, root, notify, member=None):
        engine, sim = engine_for(tmp_path, menus, transport=transport)
        sims.append(sim)
        session = Session(sim)
        runner = Runner(state, store, engine, session, engine.book, probe=lambda t: probe_form(engine, t),
                        lock=no_lock, sleep=lambda _s: None, on_change=notify)
        if crash:
            runner.run_one = lambda _doc_id: (_ for _ in ()).throw(crash)
        return runner, {"desk": sim}
    return factory


def job(index=1, total=1, **operator):
    return {"doctype": "HP", "docdate_be": "691021", "ref_no": "RC-1", "supplier": {"code": "P002"},
            "items": [{"code": "500310", "qty": "10", "unit_price": "25.00"}], "payload_version": 16,
            "entry_mode": "operator", "operator": {"batch": {"id": "b1", "index": index, "total": total}, **operator}}


SETTINGS = express_settings("c:\\book")


def test_host_returns_menu_choice_with_the_options_and_the_batch_is_settled(tmp_path):
    sims, site = [], Scripted([])
    host = Host(tmp_path / "op", factory=host_factory(tmp_path, t9_menu(), sims, transport=site))
    out = host.handle("t1", job(), SETTINGS)
    assert out["status"] == "human" and out["reason"] == "menu_choice"
    assert out["meta"]["menu_options"] == [CASH_TEXT, TMB_TEXT] and out["meta"]["doc_type"] == "HP"
    assert site.calls == [] and not sims[0].alive
    assert host.snapshots()[0]["status"] != K.BATCH_RUNNING
    # 站点问过、记住后带 form_choice 再交（新的写账件号）：录成
    again = host.handle("t2", job(form_choice=TMB_TEXT), SETTINGS)
    assert again["status"] == "saved" and sims[-1].menu_sent[-1] == 50002


def test_host_turns_any_exception_into_a_human_unknown_screen_and_finishes_the_runner(tmp_path):
    sims = []
    host = Host(tmp_path / "op", factory=host_factory(tmp_path, t9_menu(), sims, crash=KeyError("x")))
    out = host.handle("t1", job(index=1, total=3), SETTINGS)
    assert out["status"] == "human" and out["reason"] == "unknown_screen" and "KeyError" in out["detail"]
    saved = BatchStore(tmp_path / "op" / "batches").load("b1")
    assert saved.status == K.BATCH_STOPPED and saved.reason == "unknown_screen"
    assert saved.docs[0].status == K.WAITING


def test_host_probe_whose_ai_gives_up_is_unknown_screen_with_a_screenshot(tmp_path):
    sims = []
    site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": "?"}}]] * 2)
    host = Host(tmp_path / "op", factory=host_factory(tmp_path, renamed_menu(), sims, transport=site))
    out = host.handle("t1", job(), SETTINGS)
    assert out["status"] == "human" and out["reason"] == "unknown_screen"
    assert "need-human.png" not in out["detail"] and out["detail"].startswith("ai: ?")
    assert out["meta"]["evidence"].endswith("need-human.png") and not sims[0].alive
    assert BatchStore(tmp_path / "op" / "batches").load("b1").status == K.BATCH_STOPPED


def test_the_usual_menu_still_opens_with_the_recipe_path(tmp_path):
    sim = FakeExpress(RECIPE.data)  # 没给菜单树：按配方编号按键（1→2 是命令的公司）
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    assert engine.run(hp())["outcome"] == "saved"
    assert FakeSite and tiny_png  # 同一套假件


# ── 1.12.15：AI 结论整段进说明、截图路径走 meta.evidence；后台做法只用键盘 ─────────────
LONG_NOTE = "未能打开单据窗口。" + "已尝试键盘与菜单；" * 160  # 约 1500 字（真机最后一轮约 530 token 的结论被截到约 100 字）


def test_a_long_ai_conclusion_leads_the_detail_in_full_and_the_screenshot_is_not_in_it(tmp_path):
    assert 1400 < len(LONG_NOTE) < 1700
    site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": LONG_NOTE}}]] * 2)
    engine, _sim = engine_for(tmp_path, renamed_menu(), transport=site)
    rec = engine.run(hp())
    assert rec["outcome"] == "need_human" and rec["reason"] == "unknown_screen"
    assert rec["detail"].startswith("ai: " + LONG_NOTE) and len(rec["detail"]) <= K.DETAIL_MAX
    assert "need-human.png" not in rec["detail"] and rec["evidence"].endswith("S-HP-1-need-human.png")


def test_host_receipt_carries_the_whole_ai_conclusion_and_the_screenshot_in_meta_evidence(tmp_path):
    sims = []
    site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": LONG_NOTE}}]] * 2)
    host = Host(tmp_path / "op", factory=host_factory(tmp_path, renamed_menu(), sims, transport=site))
    out = host.handle("t1", job(), SETTINGS)
    assert out["status"] == "human" and out["reason"] == "unknown_screen"
    assert out["detail"].startswith("ai: ") and LONG_NOTE in out["detail"] and len(out["detail"]) <= K.DETAIL_MAX
    assert "need-human.png" not in out["detail"] and out["meta"]["evidence"].endswith("need-human.png")
    saved = BatchStore(tmp_path / "op" / "batches").load("b1")
    assert saved.docs[0].evidence == out["meta"]["evidence"]  # 批次文件也记着，重启后回执照样带


def test_detail_over_the_limit_is_cut_at_2000_and_the_worker_sends_the_same_limit():
    from companion import worker
    assert worker.OPERATOR_DETAIL_MAX == K.DETAIL_MAX == 2000
    from companion.express_operator.engine import NeedHuman
    huge = "x" * 5000
    rec_detail = f"ai: {huge} · form_open: screen wrong"[:K.DETAIL_MAX]
    assert len(rec_detail) == 2000 and rec_detail.startswith("ai: x")
    assert NeedHuman("unknown_screen", "d").evidence == ""


def _takeover_systems(site):
    return [" ".join(b["text"] for b in r["system"]) for r in site.requests if isinstance(r.get("system"), list)]


def test_background_desk_tells_the_ai_to_use_only_the_keyboard_and_foreground_does_not(tmp_path):
    for background in (True, False):
        site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": "?"}}]] * 2)
        engine, sim = engine_for(tmp_path / str(background), renamed_menu(), transport=site)
        if background:
            sim.background = True
        assert engine.background is background
        engine.run(hp())
        systems = _takeover_systems(site)
        assert systems, "takeover was not called"
        for text in systems:
            assert ("只能用键盘动作" in text) is background
            assert ("不能用鼠标点击" in text) is background


def test_background_desk_turns_the_mouse_members_off_in_the_toolset_and_foreground_keeps_them(tmp_path):
    """后台接手的请求里电脑工具集带 ``configs``，鼠标类成员全部 ``enabled: false``（11-06 直调：接口收下，输入 token 4550 → 2888，
    鼠标成员不再下发）；键盘、截图、放大照常；前台不带 configs（17 个成员全开）。同一次接手每轮的工具相同（缓存前缀不变）。"""
    from companion.express_operator import helper

    assert set(helper.MOUSE_MEMBERS) == {"left_click", "right_click", "middle_click", "double_click", "triple_click",
                                         "left_click_drag", "mouse_move", "left_mouse_down", "left_mouse_up", "scroll",
                                         "cursor_position"}
    for background in (True, False):
        site = Scripted([[{"name": "finish", "input": {"status": "need_human", "note": "?"}}]] * 2)
        engine, sim = engine_for(tmp_path / f"t{background}", renamed_menu(), transport=site)
        if background:
            sim.background = True
        engine.run(hp())
        toolsets = [t for r in site.requests if isinstance(r.get("tools"), list)
                    for t in r["tools"] if t.get("type") == "computer_toolset_20260801"]
        assert toolsets, "takeover was not called"
        for toolset in toolsets:
            if background:
                assert toolset["configs"] == {name: {"enabled": False} for name in helper.MOUSE_MEMBERS}
                assert not {"key", "type", "screenshot", "zoom", "wait"} & set(toolset["configs"])
            else:
                assert "configs" not in toolset


# ── 12-19 真机：记住的子菜单项开出别的单种窗口 ───────────────────────────────
CP_IV, OTHER_IO = "ขายเงินเชื่อ-STOCK-CP-IV", "ขายเงินเชื่อ-OTHER-IO"


def nlt_menu():
    """12-19 测试机 1 NLTTEST 的「2.ขาย → 4.ขายเงินเชื่อ」：子菜单里几套赊销单号，其中 OTHER-IO 开出的是 IO 单。"""
    sell = [item("2. ขายเงินสด", 60002),
            item("4. ขายเงินเชื่อ", items=[item(f"1. {CP_IV}", 60011), item(f"2. {OTHER_IO}", 60012)])]
    return [item("1.ซื้อ", items=[item("4. ซื้อเงินเชื่อ", 50004)]), item("2.ขาย", items=sell)]


NLT_TITLES = {60011: f"IV - {CP_IV}", 60012: f"IO - {OTHER_IO}"}


def iv(doc_id="S-IV-1", **hint):
    return Draft(doc_id, "IV", "2026-10-22", "5001", [Line("501780", "3", "180.00")], **hint)


# 真机实录的主窗口标题（``engine._FORM_TITLE`` 注释里的两种布局）
PAD = " " * 18
TITLE_MAX = f"Express Accounting - IV - ขายเงินเชื่อ{PAD} - [IV - ขายเงินเชื่อ{PAD}]"  # 子窗口最大化（11 月试点）
TITLE_NORMAL = f"Express Accounting - IV - {CP_IV}"  # 子窗口没最大化（12-20 测试机 1）
TITLE_WRONG = f"Express Accounting - IO - {OTHER_IO}"


@pytest.mark.parametrize("title, other", [
    (TITLE_MAX, False), (TITLE_NORMAL, False),
    (TITLE_WRONG, True), (f"{TITLE_WRONG} - [IO - {OTHER_IO}]", True),
    ("Express Accounting", False),  # 没开子窗口
    ("Express Accounting - พิมพ์รายงาน - [พิมพ์รายงาน]", False),  # 别的子窗口：认不出单种，不算开错
    ("Express Accounting - รายละเอียดสินค้า", False),
    ("IO - ขายเงินเชื่อ", False),  # 弹框 / 别的程序的标题：不是主窗口那两种，不算
    ("Express", False), ("", False),
])
def test_the_kind_of_form_is_read_from_both_title_layouts(title, other):
    assert Engine._other_form(RECIPE.form("IV"), title) is other
    assert Engine._is_form(RECIPE.form("IV"), title) is (title in (TITLE_MAX, TITLE_NORMAL))


@pytest.mark.parametrize("maximized", [True, False])
def test_a_remembered_choice_that_opens_another_kind_of_form_is_closed_and_asked_again_without_ai(tmp_path, maximized):
    """12-20 真机：子窗口没最大化时主窗口标题不带方括号（「Express Accounting - IO - …」），原来认不出开错、交了 AI。"""
    site = Scripted([])
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=site, titles=NLT_TITLES)
        sim.maximized = maximized
        rows = {table: len(sim.book.get(table, [])) for table in ("ARTRN", "STCRD")}
        rec = engine.run(iv(form_choice=OTHER_IO))
        # 开错了：关掉、不交 AI、只停这一张，候选里没有开错的那项（站点据此当没记住、重问）；没建单、没取号
        assert rec["outcome"] == "need_human" and rec["reason"] == "menu_choice"
        assert {table: len(sim.book.get(table, [])) for table in rows} == rows
        assert rec["menu_options"] == [CP_IV]
        assert site.calls == [] and sim.menu_sent == [60012] and sim.form is None
        assert any(e["kind"] == "menu_wrong_form" for e in rec["events"])
        # 同一批后面一张还带着旧的记忆：不再开它，直接问
        rec = engine.run(iv("S-IV-2", form_choice=OTHER_IO))
        assert rec["reason"] == "menu_choice" and rec["menu_options"] == [CP_IV] and sim.menu_sent == [60012]
        # 用户重答后带新的选择再交：录成
        rec = engine.run(iv("S-IV-3", form_choice=CP_IV))
        assert rec["outcome"] == "saved" and sim.menu_sent[-1] == 60011
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


@pytest.mark.parametrize("maximized", [True, False])
def test_a_choice_that_opens_the_right_form_is_kept_in_both_layouts(tmp_path, maximized):
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=Scripted([]), titles=NLT_TITLES)
        sim.maximized = maximized
        rec = engine.run(iv(form_choice=CP_IV))
        assert rec["outcome"] == "saved" and sim.menu_sent == [60011]
        assert not any(e["kind"] == "menu_wrong_form" for e in rec["events"])
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


@pytest.mark.parametrize("maximized", [True, False])
def test_a_window_whose_kind_cannot_be_read_is_not_closed_as_wrong(tmp_path, maximized):
    """标题里认不出单种（没有「XX - 」）：不按开错处理、不关它，照旧交 AI 接手。"""
    site = Scripted([])
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=site, titles={60011: CP_IV, 60012: OTHER_IO})
        sim.maximized = maximized
        rec = engine.run(iv(form_choice=OTHER_IO))
        assert rec["outcome"] == "need_human" and rec["reason"] != "menu_choice"
        assert not any(e["kind"] == "menu_wrong_form" for e in rec["events"])
        assert site.calls and sim.menu_sent == [60012]
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


def test_sales_forms_type_the_ticket_number_into_the_reference_field_and_read_it_back(tmp_path):
    """12-19 真机：代录销售单 YOUREF 全空（直写都带票号）。原生实录 70EXP\\TEST IV0000058 / HS0000069：表头「อ้างอิง」→ ARTRN.YOUREF。"""
    assert R.load().form("IV").values["อ้างอิง"] == "ref" and R.load().form("HS").values["อ้างอิง"] == "ref"
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), titles=NLT_TITLES)
        rec = engine.run(iv(form_choice=CP_IV, ref_no="SI2569-000027"))
        assert rec["outcome"] == "saved" and rec["readback"]["ok"]
        assert sim.book["ARTRN"][-1]["YOUREF"] == "SI2569-000027"
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


USER_HALF = "RR - ซื้อเงินเชื่อ"  # 批次前用户自己开着、录了一半没存的单据窗口


def test_a_half_done_form_the_user_left_open_unmaximized_is_not_closed_before_a_new_form(tmp_path):
    """同线上 1.12.27：子窗口没最大化时主窗口标题不带「[」，开新单前不关批次前就开着的窗口，用户没存的那张不丢（12-20 主会话）。"""
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=Scripted([]), titles=NLT_TITLES)
        sim.maximized = False
        sim.under = [{"name": USER_HALF, "editing": True}]
        rec = engine.run(iv(form_choice=CP_IV))
        assert rec["outcome"] == "saved"
        assert [w["name"] for w in sim.under] == [USER_HALF] and not getattr(sim, "discarded", [])
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


def test_a_half_done_form_the_user_left_open_maximized_is_kept_too(tmp_path):
    """子窗口最大化时主窗口标题带「[」：以前开新单前连用户没存的半张单一起关（1312 按「ตกลง」丢掉）。现在按「ยกเลิก」留着，
    新单开在它上面录成；没有没存内容的窗口照旧先关。"""
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=Scripted([]), titles=NLT_TITLES)
        sim.under = [{"name": USER_HALF, "editing": True}, {"name": "HP - ซื้อเงินสด", "editing": False}]
        told = []
        engine.on_user_form = lambda: told.append(True)
        rec = engine.run(iv(form_choice=CP_IV))
        assert rec["outcome"] == "saved", (rec["reason"], rec["detail"])
        assert [w["name"] for w in sim.under] == [USER_HALF] and not getattr(sim, "discarded", [])
        assert engine.user_form_kept is True and told == [True]   # 当场告诉宿主落盘：之后 CC 被结束，重启收拾时也不关
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


def test_a_half_done_document_of_the_same_type_in_front_is_never_typed_over(tmp_path):
    """菜单把用户录到一半的同一种单带到前面：不在它上面录、不取消，停下交人。"""
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=Scripted([]), titles=NLT_TITLES)
        real = sim.do

        def do(a):
            out = real(a)
            if a.get("do") == "menu" and sim.form and not sim.editing:
                sim._command(53504)
                sim.head["รหัสลูกค้า"] = "USER"
            return out

        sim.do = do
        rec = engine.run(iv(form_choice=CP_IV))
        assert rec["reason"] == "left_open" and rec["held"] is True
        assert sim.editing and sim.head["รหัสลูกค้า"] == "USER" and not sim.dialogs and not rec["voided"]
        sim.form, sim.editing, engine.form_open = None, False, None
        engine.menu_hint = (CP_IV, "")
        with pytest.raises(NeedHuman, match="left_open"):  # 探路也一样：不新建、不取消
            probe_form(engine, "IV")
        assert sim.editing and sim.head["รหัสลูกค้า"] == "USER" and not sim.dialogs
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


def test_a_wrong_form_opened_over_the_users_half_done_form_is_the_only_one_closed(tmp_path):
    """没最大化 + 本批按记住的选项开错：只关本批刚开的那一个，用户原来那张还在，停下重问（不交 AI）。"""
    site = Scripted([])
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=site, titles=NLT_TITLES)
        sim.maximized = False
        sim.under = [{"name": USER_HALF, "editing": True}]
        rec = engine.run(iv(form_choice=OTHER_IO))
        assert rec["outcome"] == "need_human" and rec["reason"] == "menu_choice" and rec["menu_options"] == [CP_IV]
        assert sim.form is None and site.calls == []
        assert [w["name"] for w in sim.under] == [USER_HALF] and not getattr(sim, "discarded", [])
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)


@pytest.mark.parametrize("maximized", [True, False])
def test_closing_a_wrong_form_that_asks_to_discard_unsaved_work_touches_nothing(tmp_path, maximized):
    """关开错的窗口时弹 1312（前台不是本批刚开的浏览态窗口）：什么都不点、不取消、不作废，这张停下、Express 原样交人。"""
    FORMS.update({60011: "IV", 60012: "IV"})
    try:
        engine, sim = engine_for(tmp_path, nlt_menu(), transport=Scripted([]), titles=NLT_TITLES)
        sim.maximized = maximized
        real = sim.do

        def do(a):
            out = real(a)
            if a.get("do") == "menu" and sim.form:
                sim.editing = True  # 开出来的那个窗口里有没存的内容
            return out

        sim.do = do
        rec = engine.run(iv(form_choice=OTHER_IO))
        assert rec["outcome"] == "need_human" and rec["reason"] == "left_open" and rec.get("held") is True
        assert any(d["name"] == "1312" for d in sim.dialogs)  # 框原样留着，没点
        assert sim.form == "IV" and sim.editing  # 窗口与内容都在
    finally:
        for cmd in (60011, 60012):
            FORMS.pop(cmd, None)
