"""Express 无响应时 desk 层的读法与动作（12-04 706 定因）：读窗口清单不发读字消息、改用不发消息的字与结构；截图先判无响应、
限时；打字 / 按键在无响应时不再静默丢、不排队补发。假 user32，不依赖 Windows。"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from companion.express_operator import bg_desk, win32_desk  # noqa: E402
from companion.express_operator.desk import Hung, Refused, run  # noqa: E402

MAIN, BOX = 100, 200
KIDS = {MAIN: [(110, "msctls_statusbar32", "")],
        BOX: [(201, "Button", ""), (202, "Static", "ข้อมูลมีผู้อื่นใช้งานอยู่"), (203, "Edit", ""), (204, "Edit", ""),
              (205, "Edit", ""), (206, "Button", "ยกเลิกการทำงาน")]}
CLS = {MAIN: "Afx:400000:8", BOX: "#32770", **{h: c for kids in KIDS.values() for h, c, _ in kids}}
ITEXT = {h: t for kids in KIDS.values() for h, _, t in kids}
RECT = {MAIN: [0, 0, 1920, 1040], BOX: [420, 690, 880, 955]}


class FakeUser32:
    def __init__(self):
        self.hung, self.null_ok, self.send_ok, self.calls = False, True, True, []

    def IsHungAppWindow(self, hwnd):
        return self.hung

    def IsWindow(self, hwnd):
        return True

    def IsWindowVisible(self, hwnd):
        return True

    def GetWindow(self, hwnd, cmd):
        return MAIN if hwnd == BOX else 0

    def GetWindowTextW(self, hwnd, buf, n):
        buf.value = "Express Accounting" if hwnd == MAIN else ""

    def GetClassNameW(self, hwnd, buf, n):
        buf.value = CLS.get(int(hwnd), "")

    def InternalGetWindowText(self, hwnd, buf, n):
        buf.value = ITEXT.get(int(hwnd), "")

    def SendMessageTimeoutW(self, hwnd, msg, wparam, lparam, flags, timeout, result):
        self.calls.append(("send", int(hwnd), msg))
        if msg == win32_desk.WM_NULL:
            return 1 if self.null_ok and not self.hung else 0
        return 0 if self.hung or not self.send_ok else 1

    def SendMessageTimeoutA(self, hwnd, msg, wparam, lparam, flags, timeout, result):
        self.calls.append(("sendA", int(hwnd), msg, wparam))
        return 0 if self.hung or not self.send_ok else 1

    def PostMessageW(self, hwnd, msg, wparam, lparam):
        self.calls.append(("post", int(hwnd), msg, wparam))

    def GetWindowThreadProcessId(self, hwnd, pid):
        return 7

    def GetKeyboardLayout(self, tid):
        return 0x0409


class Desk(bg_desk.BackgroundDesk):
    def __init__(self):
        self.sent, self._last_focus, self.pid, self._hkl = 0, 0, None, {}
        self._read_failed, self._shot_thread, self.printed = False, None, 0
        self.block = None

    def _tops(self, any_instance=False):
        return [MAIN, BOX]

    def _pid_of(self, hwnd):
        return 1

    def _exe_of(self, hwnd):
        return "ExpressI.exe"

    def _rect(self, hwnd):
        return list(RECT.get(int(hwnd), [450, 760, 550, 790]))

    def _children(self, parent):
        return [h for h, _, _ in KIDS.get(int(parent), [])]

    def status_text(self, hwnd):
        return "บริษัท ทดสอบ"

    def _focus(self):
        return 203

    def _print_window(self, main, size):
        self.printed += 1
        if self.block is not None:
            self.block.wait(5)
        return {"png": "", "screen": [1920, 1040], "size": list(size)}


@pytest.fixture
def u(monkeypatch):
    user32 = FakeUser32()
    for mod in (bg_desk, win32_desk):
        monkeypatch.setattr(mod, "user32", user32, raising=False)
        monkeypatch.setattr(mod, "HWND", lambda h: h, raising=False)
    return user32


def test_a_hung_express_is_read_without_sending_a_single_message(u):
    """无响应：一个读字消息都不发（原来每个子控件发一次、各等 200ms，读回全是空串），框里的字改用 InternalGetWindowText，
    另带结构（子控件类名与相对位置）、相对主窗口的位置、hung。"""
    u.hung = True
    wins = {w["hwnd"]: w for w in Desk().windows()}
    assert not [c for c in u.calls if c[0].startswith("send")]
    box = wins[BOX]
    assert box["hung"] is True and box["read"] == "itext" and box["owned"] and box["owner"] == MAIN
    assert "ข้อมูลมีผู้อื่นใช้งานอยู่" in box["texts"] and box["buttons"] == ["ยกเลิกการทำงาน"]
    assert [k[0] for k in box["kids"]].count("Edit") == 3 and box["kids"][0][1:3] == [30, 70]
    assert box["rel"] == [420, 690, 880, 955]


def test_a_read_that_times_out_flags_the_reply_hung_and_empty_text_is_filled_from_itext(u):
    """有响应但读字超时（系统还没判无响应的头 5 秒）：回复带 hung（引擎等它恢复再重读，空串不当成「格子是空的」）。"""
    u.send_ok = False
    reply = Desk().act([{"do": "windows"}], windows=False)
    assert reply["hung"] is True
    box = [w for w in reply["results"][0]["windows"] if w["hwnd"] == BOX][0]
    assert "ข้อมูลมีผู้อื่นใช้งานอยู่" in box["texts"]


def test_a_responsive_express_reply_is_not_hung(u):
    assert Desk().act([{"do": "responsive"}], windows=False) == {"results": [{"ok": True, "hung": False}], "hung": False}


def test_keys_are_not_posted_while_express_does_not_answer(u):
    """回车是投递的：无响应时发出去会排进 Express 的队列、锁放开后补发。先问一声，不回就不发（结果带 hung）。"""
    u.null_ok = False
    reply = Desk().act([{"do": "keys", "text": "{ENTER}"}, {"do": "type", "text": "P002"}], windows=False)
    assert reply["results"][0]["hung"] and reply["results"][1]["skipped"]
    assert not [c for c in u.calls if c[0] == "post"]


def test_a_character_that_does_not_arrive_stops_typing_instead_of_being_dropped(u):
    u.send_ok = False
    with pytest.raises(Hung):
        Desk().type_any("P002")
    assert len([c for c in u.calls if c[0] == "sendA"]) == 1  # 第一个字没送到就停，不接着发、不静默丢


def test_enter_is_refused_once_express_is_flagged_hung(u):
    u.hung = True
    with pytest.raises(Hung):
        Desk()._press(0x0D)
    assert not [c for c in u.calls if c[0] == "post"]


def test_no_screenshot_is_taken_while_express_is_hung(u):
    u.hung = True
    desk = Desk()
    with pytest.raises(Hung):
        desk.screenshot()
    assert desk.printed == 0


def test_a_printwindow_that_does_not_return_is_given_up_and_not_stacked(u, monkeypatch):
    """PrintWindow 要等 Express 画完才回（12-04 706：卡了约 4 分钟）：在线程里做，超时放弃；那一条还卡着时不再另开。"""
    monkeypatch.setattr(bg_desk, "SHOT_TIMEOUT_S", 0.05)
    desk = Desk()
    desk.block = threading.Event()
    with pytest.raises(Hung):
        desk.screenshot()
    with pytest.raises(Refused):
        desk.screenshot()
    assert desk.printed == 1
    desk.block.set()
    desk._shot_thread.join(2)
    desk.block = None
    shot = desk.screenshot()
    assert desk.printed == 2 and "seconds" in shot


def test_hung_refusals_are_marked_in_the_desk_results():
    def do(a):
        raise Hung("express not responding")

    assert run(do, [{"do": "keys"}, {"do": "wait"}]) == [
        {"ok": False, "error": "express not responding", "refused": True, "hung": True}, {"ok": False, "skipped": True}]


def test_shape_recognizes_the_lock_box_when_not_a_word_can_be_read():
    from companion.express_operator import recipe as R

    recipe = R.load()
    box = {"title": "", "owned": True, "rect": [420, 687, 884, 957],  # 12-05 真机实抓：Button + 11 个 Static
           "kids": [["Button", 0, 0, 1, 1]] + [["Static", 0, 0, 1, 1]] * 11}
    assert recipe.match_shape(box)["name"] == "record_lock"
    assert recipe.match_shape(dict(box, title="Message#. 1029")) is None  # 有标题栏的提示框不算
    assert recipe.match_shape(dict(box, kids=box["kids"][:2])) is None  # 标签太少不算
    assert recipe.match_shape(dict(box, kids=[["Static", 0, 0, 1, 1]] * 12)) is None  # 没有按钮不算
    assert recipe.match_shape(dict(box, rect=[0, 0, 1900, 1000])) is None  # 太大不算


def test_a_key_run_cut_off_by_a_hang_reports_the_keys_still_to_send(u):
    """``{ENTER 6}`` 投递了 2 下 Express 就无响应：抛 Hung 带上还没发的 ``{ENTER 4}``（引擎恢复后只补这部分，不多按）。"""
    desk = Desk()
    posted = []
    real = u.PostMessageW

    def post(hwnd, msg, wparam, lparam):
        real(hwnd, msg, wparam, lparam)
        if msg == bg_desk.WM_KEYDOWN:
            posted.append(wparam)
            u.hung = len(posted) >= 2

    u.PostMessageW = post
    with pytest.raises(Hung) as hung:
        desk.sendkeys("{ENTER 6}")
    assert len(posted) == 2 and hung.value.rest == "{ENTER 4}"
    assert run(lambda a: desk.sendkeys(a["text"]), [{"text": "{ENTER}"}])[0]["rest"] == "{ENTER}"


def test_a_half_typed_value_is_marked_partial(u):
    desk = Desk()
    calls = []

    def send(hwnd, msg, wparam, lparam, flags, timeout, result):
        calls.append(wparam)
        return 1 if len(calls) < 3 else 0

    u.SendMessageTimeoutA = send
    with pytest.raises(Hung) as hung:
        desk.type_any("P002")
    assert hung.value.partial and len(calls) == 3


def test_the_status_bar_is_read_even_after_the_text_budget_is_spent_and_marked_partial_when_hung(u, monkeypatch):
    """状态栏（核公司用）不受读字总预算限制（审查第 7 条：预算用完跳过它，开 Express 时会误报公司不对）；无响应读不了时标 partial。"""
    monkeypatch.setattr(win32_desk, "READ_BUDGET_S", -1)
    main = [w for w in Desk().windows() if w["hwnd"] == MAIN][0]
    assert main["texts"][0] == "บริษัท ทดสอบ"
    u.hung = True
    main = [w for w in Desk().windows() if w["hwnd"] == MAIN][0]
    assert main["partial"] is True and not main["texts"]


def test_select_all_anywhere_in_a_key_run_then_the_rest_is_sent(u):
    """「全选后删除 / 全选后输入」（12-19 真机：``{HOME}+{END}{DEL}`` 被整串拒绝）：全选换成直接选中整格，后面的键照常发；
    前后带别的键、大小写、中间空格都认。"""
    desk = Desk()
    for spec, keys in (("{HOME}+{END}{DEL}", [bg_desk.VK["DEL"]]), ("{home} + {end}", []),
                       ("{ENTER}{HOME}+{END}{BS}", [bg_desk.VK["ENTER"], bg_desk.VK["BS"]])):
        u.calls.clear()
        desk.sendkeys(spec)
        assert [c for c in u.calls if c[0] == "send" and c[2] == bg_desk.EM_SETSEL], spec  # 选中整格
        assert [c[3] for c in u.calls if c[0] == "post" and c[2] == bg_desk.WM_KEYDOWN] == keys, spec
    u.calls.clear()
    desk.key_combo("ctrl+a")
    assert [c for c in u.calls if c[0] == "send" and c[2] == bg_desk.EM_SETSEL]


def test_other_modifier_combinations_are_still_refused_and_say_which(u):
    desk = Desk()
    for spec in ("^a", "+{END}", "{HOME}^{END}", "%f"):
        with pytest.raises(Refused, match="background mode has no modifier keys: '"):
            desk.sendkeys(spec)
    with pytest.raises(Refused, match="ctrl\\+s"):
        desk.key_combo("ctrl+s")


def test_a_select_all_that_does_not_arrive_hands_the_whole_rest_back(u):
    desk = Desk()
    u.send_ok = False
    with pytest.raises(Hung) as hung:
        desk.sendkeys("{HOME}+{END}{DEL}")
    assert hung.value.rest == "{HOME}+{END}{DEL}"


@pytest.mark.parametrize("cls, listed", [
    ("tooltips_class32", False), ("IME", False), ("MSCTFIME UI", False), ("SysShadow", False),
    ("#32770", True), ("#32768", True), ("Afx:400000:0", True)])
def test_windows_the_system_draws_over_express_are_not_dialogs(u, monkeypatch, cls, listed):
    """12-23 真机 D-17：换单位的框关掉后鼠标正好停在工具栏上，气泡提示（所属主窗口、没有字、约 5 秒）被当成认不出的框、作废整张。
    按类名不列；没有字的真弹框、菜单、不认识的类照样列出来（引擎照旧停下交人）。"""
    extra = 300
    monkeypatch.setitem(CLS, extra, cls)
    monkeypatch.setattr(win32_desk, "EnumProc", lambda f: f, raising=False)
    u.EnumWindows = lambda callback, _: [callback(h, 0) for h in (extra, BOX, MAIN)]
    desk = Desk()
    monkeypatch.setattr(Desk, "_tops", win32_desk.WindowsDesk._tops)
    assert [w["hwnd"] for w in desk.windows()] == ([extra] if listed else []) + [BOX, MAIN]


def test_an_express_that_does_not_answer_is_not_taken_as_done(u, monkeypatch):
    """D-98：无响应时空消息立刻被退回，不能当成「处理完了」。真走 ``settle``：卡 40 秒后恢复，补发的那一串照样拦下。"""
    from companion.express_operator.echo_keys import EAT, ELSEWHERE, LALT, LCTRL, OTHER, VK_TAB, EchoKeys

    now = [100.0]
    desk = Desk()
    desk.echo = EchoKeys(clock=lambda: now[0])
    desk._thread_info = lambda: type("I", (), {"hwndFocus": 203, "hwndActive": MAIN})()

    def tab():
        return [desk.echo.seen(vk, down, True, 0, lambda: ELSEWHERE) for vk, down in ((LALT, False), (LCTRL, False), (VK_TAB, True), (VK_TAB, False))][2:]

    desk._press(0x0D)
    for flag in ("null_ok", "hung"):   # 系统还没判无响应的头几秒；判了以后
        monkeypatch.setattr(u, flag, flag == "hung")
        desk.settle(200)
        now[0] += 20
    u.hung, u.null_ok = False, True
    assert tab() == [EAT, EAT]
    desk._press(0x0D)
    desk.settle(1000)
    now[0] += 1
    assert tab() == [OTHER, OTHER]   # 真回应过、处理完了：一秒后冒出来的与我们无关


def test_the_cancel_button_of_a_lock_box_is_found_when_express_does_not_send_its_text(u, monkeypatch):
    """01-02 真机（D-310）：Express 重试别人的锁时应得了空消息、却不回读字消息，钮上的字读成空串，就当没有这个钮、框留在那里。
    改用不发消息的读法认出它，再投递点击。"""
    monkeypatch.setattr(u, "IsWindowEnabled", lambda hwnd: True, raising=False)
    monkeypatch.setattr(bg_desk, "button_command", lambda button: (BOX, button, 0))
    u.send_ok = False
    assert Desk().dialog_button("ยกเลิกการทำงาน") == {"pressed": "ยกเลิกการทำงาน"}
    assert ("post", BOX, win32_desk.WM_COMMAND, 206) in u.calls
    with pytest.raises(Refused):
        Desk().dialog_button("ตกลง")
