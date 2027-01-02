# -*- coding: utf-8 -*-
"""一张单的固定流程（试点 31516fff 在服务器版 69EXP\\test 上实测的录法，移植自 ``engine.py``）。

菜单打开表单 → 工具栏「新建」（命令号）→ 表头按回车走格、按标签填、每格读回 → 点进明细表格逐格录、每格读回、单位框按
「ตกลง」→ 读底部合计和草稿对上才存 → 「保存」→ 单号格变正式号才算存上 → 读 DBF 逐字段核对。

意外的处理（评估 §14）：认得出的弹窗按配方规则处理；认不出 / 读回不符 → AI 接手（``helper``），AI 也处理不了 → 必须人工；
负库存被拦、日期不在期间 → 这张放弃；放弃一律走 Express 原生的路：取消 → 读单号格确认已存 → 作废（绝不按 Esc、绝不删单）。
网络读写错（-70）→ 什么都不点，交给批次等服务器恢复后续录。锁屏 / 有人在用电脑 → 停在原地等（``presence``），回来后接着录，
每格照样读回，被人动过的格子会被读回发现。
"""
from __future__ import annotations

import hashlib
import re
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import watchdog
from ..logger import get_logger
from . import payment, payment_page
from . import book as B
from . import contract as K
from . import menu as M
from .desk import MenuAmbiguous
from .draft import Draft
from .evidence import NEED_HUMAN
from .helper import BudgetStop, NoHelper, png_block

# 写进 companion.log（托盘进程的日志）：AI 接不上时的错误码，不含截图与请求体
log = get_logger(__name__)
from .recipe import Form, Recipe

MAX_TAKEOVERS_PER_DOC = 3
MENU_VERIFY_S = 10  # AI 用菜单开了窗口后，等单据窗口标题出来最多这么久
# 固定流程读画面的宽限（11-01 录制机实测：同一个 Express 里开 HP 表单，平常 0.3–3 秒，间歇会到 6–35 秒，开不开第二个 Express
# 都出现；只读一次就判成画面不对、作废了存对的单）。按等待次数算（测试里的等待是假的）；中途有人在本批的 Express 里动过就等人
# 停手、重新计时再读
SLOW_STEP_MS = 500
SLOW_FORM_S = 60
SLOW_SAVE_S = 60
ANSWER_S = 40  # 发了找单 / 作废命令，等 Express 弹框或停到那张（卡顿实测 6–35 秒）
# 另一台电脑存单持着行锁时，Express 的锁重试框最多等这么久（12-03 X0）；Express 无响应（锁重试中不处理消息，12-04 706）
# 也按它算：从首次发现起按时钟计，中途恢复就照常接着做，满了停下交人（认得出锁框 record_locked，认不出 unknown_screen）
LOCK_WAIT_S = 120
# 一张单里各次等待加起来的上限（按 LOCK_WAIT_S 的倍数）：反复卡、反复恢复时不无限等下去，满了照同样的规则交人
WAIT_TOTAL_ROUNDS = 3
NUMBER_WAIT_S = 3  # 号码格读到的不对时最多再读这么久（画面慢半拍），还不对就停下交人
BLANK_DIALOG_S = 5  # 新框读不出字 / 认不出、Express 却有响应时多重读一会儿再认（锁重试框重画时常读到空串或泛用片段）
UNIT_WAIT_S = 10  # 录完数量回车后等单位框（或光标到单价格）
SLOW_ACTION_S = 10  # 一次 desk 动作超过这么久写一行日志（排查哪个调用慢）
# 只读的动作：Express 无响应时读到的不可信，等它恢复后整批重读
READ_OPS = frozenset({"state", "fields", "toolbar", "windows", "wait", "responsive", "screenshot", "zoom", "cursor",
                      "menu_tree", "fit", "editing_forms", "front_form"})
SAVED_UNREAD = "?"  # 画面核对已存上、单号格读不到字：单号以读账套为准
INPUT_OPS = {"activate_form", "keys", "key", "type", "paste", "click", "drag", "scroll", "grid_click", "command", "dialog_button", "menu",
             "close_form", "find_document", "field_click", "press",
             "activate", "box_active", "us_layout", "move", "mouse"}


class NeedHuman(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail
        self.hands_off = False  # 有人把这个 Express 换到了别的公司在用：一样东西都不碰（``Session._someone_changed_it``）
        self.evidence = ""  # 截到的画面（本机路径）：宿主放进回执 meta.evidence，不进说明


# 中性按钮（确认 / 取消 / 关闭）：按了不替人做业务决定。认不出的框上有两个以上别的按钮 = 业务选择（如服务品税口径
# เกณฑ์สิทธิ / เกณฑ์เงินสด）：配方有规则按规则答，没有规则的 AI 只能看、不能点，原样留给人（11-13 设计要点 4）
NEUTRAL_BUTTONS = frozenset({"ตกลง", "ยกเลิก", "ปิด", "OK", "CANCEL", "CLOSE"})
PARTIAL = "partial_saved"
VOID_CONFIRM = "ยกเลิกเอกสาร"  # 作废确认框的字
# 保存键按下前停下、放弃又没能让单据窗口离开编辑（认不出的框挡着、取消不掉）：Express 原样留着（``held``），不关、不重录，交人
LEFT_OPEN = "left_open"
STOPPED = "stopped"  # ``run`` 的结局之一：人点了停止，这张已按放弃收拾（批次记停止跳过，再交从头录前先读账套）


def _buttons(w: Dict) -> List[str]:
    return [b.replace("&", "").strip() for b in (w.get("buttons") or []) if b.replace("&", "").strip()]


def is_choice(w: Dict) -> bool:
    """这个框问的是业务选择：两个以上不是确认 / 取消 / 关闭的按钮。"""
    return sum(1 for b in _buttons(w) if b.upper() not in NEUTRAL_BUTTONS and b not in NEUTRAL_BUTTONS) >= 2


class ChoiceBox(Exception):
    """AI 接手时要在配方外的业务选择框上动手：工具层直接拦下（不只靠提示词），这张转人工、框原样留着。"""

    def __init__(self, text: str):
        super().__init__(f"business choice box: {text}")
        self.text = text


DIALOG_CHOICE = "dialog_choice"
CELLS_MAX = 120  # 逐格记录一张单最多留多少条（留最近的）
LOCCOD_MAX = 4  # 仓码栏宽（STCRD.LOCCOD C(4)，同直写核仓码的上限）：比它长的字不会是仓码
DIALOG_TEXT_MAX, DIALOG_BUTTONS_MAX, DIALOG_BUTTON_MAX = 600, 8, 60


def dialog_info(w: Dict, doc_type: str, stage: str) -> Dict:
    """配方外业务选择框带回对话的样子（1.12.23 ③）：标题、正文（去掉按钮字）、按钮原文、单种、在哪一步（editing 录入中 /
    saving 保存途中），加指纹 ``digest``（标题 + 正文 + 按钮 + 单种的 sha1 前 16 位）。站点按指纹记住答案（``dialog_answers``）、
    CC 照点前也按它核对框没变。"""
    buttons = [b[:DIALOG_BUTTON_MAX] for b in _buttons(w)][:DIALOG_BUTTONS_MAX]
    title = str(w.get("title") or "").strip()[:DIALOG_BUTTON_MAX * 2]
    raw = set(b.replace("&", "").strip() for b in (w.get("buttons") or []))
    text = " ".join(t for t in (w.get("texts") or []) if t.replace("&", "").strip() not in raw).strip()[:DIALOG_TEXT_MAX]
    doc_type = str(doc_type or "").upper()
    digest = hashlib.sha1("\x1f".join([title, text, "\x1e".join(buttons), doc_type]).encode("utf-8")).hexdigest()[:16]
    return {"digest": digest, "title": title, "text": text, "buttons": buttons, "doc_type": doc_type,
            "stage": stage if stage in ("editing", "saving") else "editing"}


class DialogHeld(NeedHuman):
    """配方外的业务选择框、没有记住的答案：不点、单据窗口不关、Express 留着（``held``），回执原因 ``dialog_choice`` 带
    ``meta.operator.dialog``，对话里出卡让人选（1.12.23 ③）。"""

    def __init__(self, dialog: Dict):
        super().__init__(DIALOG_CHOICE, f"business choice box: {dialog.get('title', '')} {dialog.get('text', '')}"[:300])
        self.dialog = dict(dialog)


# Express 主窗口标题带着当前激活的单据（MDI 子）窗口的标题，两种布局都有真机实录：
#   子窗口最大化：「Express Accounting - IV - ขายเงินเชื่อ<补空格> - [IV - ขายเงินเชื่อ<补空格>]」（11 月试点实录）
#   子窗口没最大化：「Express Accounting - IV - ขายเงินเชื่อ-STOCK-CP-IV」（12-20 测试机 1 NLTTEST，没有方括号）
#   没开子窗口：「Express Accounting」
# 单种 = 「[」或「Express Accounting - 」之后、跟着「 - 」的两三个大写字母。弹框的标题不带这两种前缀，不算。
# 只用来认「本批按记住的选项 / 付款方式开出来的是别的单种」（:meth:`Engine._wrong_choice`）；开新单前关旧窗口那一步照旧只认带「[」的
# 标题（:meth:`Engine._close_forms`，同线上 1.12.27：子窗口没最大化时不关批次前就开着的窗口，用户没存的半张单不动，12-20 主会话）
_FORM_TITLE = re.compile(r"(?:\[|^\s*Express Accounting\s+-\s+)\s*([A-Z]{2,3})\s+-\s")


class MenuChoice(NeedHuman):
    """菜单子菜单里有几个命令、载荷的选择与付款方式都定不下来：只停这一张（原因 ``menu_choice``），候选带回站点问人。"""

    def __init__(self, doc_type: str, options: List[str]):
        super().__init__("menu_choice", f"{doc_type}: " + " | ".join(options))
        self.doc_type, self.options = doc_type, list(options)


class Blocked(Exception):
    """Express 按业务规则拦下（负库存、日期不在期间、授权）：这张录不进去，按放弃流程收尾。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


VOID_WAITS = (1.0, 1.0, 2.0, 3.0, 3.0)   # 作废后读回没见到作废状态时，隔这么久再读（秒）；读完最后一次才下结论


class Crash(Exception):
    """Express 没了，或弹了网络读写错误（-70）：先别点，交给批次。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


class Stopped(Exception):
    """人点了停止（等电脑空出来的时候）。"""


INTERRUPTED = "interrupted"


class Interrupted(NeedHuman):
    """有人在本批的 Express 里点过 / 打过字（1.12.23 ⑥）：人停手后核对画面对不上，或等满上限人还在点。不交 AI 去「修」人的操作，
    这张转人工（原因 ``interrupted``），结果 meta.interrupt 带 {stage, where, what}；对话里给「继续 / 停止」。"""

    def __init__(self, where: str, what: str, stage: str = "editing"):
        super().__init__(INTERRUPTED, f"{where}: {what}"[:300])
        self.interrupt = {"stage": stage if stage in ("editing", "saving") else "editing", "where": str(where)[:60],
                          "what": str(what)[:200]}


class FormLeft(Interrupted):
    """CC 自己那张单据窗口没了（``gone``，人把它关掉了）、或光标到了人的另一个单据窗口里（``covered``）：那一下没有发出去（D-291）。"""

    def __init__(self, how: str, where: str, stage: str):
        super().__init__(where, "the document window was closed" if how == "gone" else "another document window is in front", stage)
        self.how = how


class AnotherCompany(NeedHuman):
    """人关掉 CC 的单据窗口去换公司了（停在公司列表，或已经进了别的公司）：这个 Express 归他，一样东西都不碰（D-252、D-291）。"""

    def __init__(self, detail: str):
        super().__init__("company_mismatch", detail)
        self.hands_off = True


class Unexpected(Exception):
    """固定流程这一步之后状态不对：交给 AI 接手。"""


class ExpressHung(NeedHuman):
    """Express 无响应满 ``LOCK_WAIT_S`` 还没恢复、又认不出是锁框：这张转人工（原因 ``unknown_screen``，不新增原因码），
    Express 原样留着。AI 接手途中撞上也直接往外抛（``helper.RAISE_THROUGH``），不交给模型。"""

    def __init__(self, detail: str):
        super().__init__("unknown_screen", detail)


def _norm(text: str) -> str:
    # Express 把码里的不换行空格显示成「•」（试点实测客户码），核对时当成同一个字符
    return re.sub(r"[\s,• ]", "", str(text or "")).upper()


def same(want: str, seen: str) -> bool:
    """格子里读到的和要打的是不是一回事：数字按数值比（1,000.00 = 1000），其余去空格、逗号后全等。"""
    a, b = _norm(want), _norm(seen)
    try:
        return Decimal(a) == Decimal(b)
    except Exception:  # noqa: BLE001
        return a == b


def same_number(want: str, seen: str) -> bool:
    """号码格（单号、对方单号）读到的是不是原样那个号：空格、逗号、前面的 0、大小写都算数，同存盘后读回的比法（``book.compare``）。
    :func:`same` 是给金额和有主档可查的码用的，会把「IV  6912999」当成「IV6912999」、「0012」当成「12」（12-23 真机 D-28）。"""
    want, seen = (str(text or "").replace("•", " ").replace("\u00a0", " ").strip() for text in (want, seen))
    return seen == want


class Engine:
    def __init__(self, desk, recipe: Recipe, book: B.Book, *, helper=None,
                 presence: Optional[Callable[[], None]] = None, evidence: Optional[Callable[[str, str], None]] = None,
                 log: Callable[[str], None] = lambda _m: None, sleep: Callable[[float], None] = time.sleep,
                 may_void: Callable[[str], bool] = lambda _docnum: True, menus=None,
                 clock: Optional[Callable[[], float]] = None, confirm_book: Optional[Callable[[], None]] = None):
        self.desk, self.recipe, self.book = desk, recipe, book
        # 单据窗口打开之后、点新增之前再核一次进的是不是这本账套（``Session.confirm_company``：主窗上核不出来的 Express 用）
        self.confirm_book = confirm_book
        self.given_up = False   # 这个 Express 归人了（D-252）：从此不关窗、不取消、不作废、不截图，也不算留着等人
        # 等待的时限按这个钟算（默认 monotonic；假 Express 带自己的钟，随假等待前进）
        self.clock: Callable[[], float] = clock or getattr(desk, "clock", None) or time.monotonic
        # 这一张已经等满停下（锁框 / Express 无响应）之后的两件事，分开记（12-04 审查）：
        # ``_no_wait``：收尾时 Express 还挡着就不再等第二轮；放弃流程确认它不挡着了就清掉，之后读状态该等照等、该重读照重读
        # ``_keep_reason``：原因保持 record_locked / unknown_screen，不改写成 left_open（这一张内一直有效）
        self._no_wait = False
        self._keep_reason = False
        self._waited_total = 0.0  # 这一张各次等待加起来的秒数（``WAIT_TOTAL_ROUNDS``）
        self._shot_s: Optional[float] = None  # 最近一次截图用了几秒（诊断日志）
        self.helper = helper or NoHelper()
        self.presence = presence  # 发键前、读画面判对错前调用：锁屏 / 有人在用就在里面等（等过回真），人点停止就抛 Stopped
        self.evidence = evidence  # (doc_id, png_b64) → 存档截图（只存本机）
        self.log, self.sleep = log, sleep
        self.may_void = may_void  # 批次给的第二道闸：这个单号是不是本批次开录后新建、又不是本批次已存好的单
        self._asked_void = ""   # 对这个单号发过作废命令、还没收干净（:meth:`drop_void_box`）
        self.form_open: Optional[str] = None
        self.baseline: set = set()
        self.windows: List[Dict] = []
        self.labels: Dict[int, str] = {}
        self.scale = 1.5
        self.rec: Dict = {}
        self.draft: Optional[Draft] = None
        self.form: Optional[Form] = None
        self._unread = 0
        self._line_recovered = False
        self._stage = ""
        self._header_label = ""  # 表头这会儿在哪一格（码不在主档时分对方 / 部门）
        self.trail = None  # 逐步留证（``trail``，只在本机开关打开时由宿主接上）
        self._lines_done = 0
        self._line_cell = ""  # 明细这会儿录到哪一格（item / name / loc / qty / price）：弹查找框时按它定原因
        self._names: Dict[str, str] = {}  # 这张单各品码在商品主档里的品名（认品名格用，见 :meth:`_past_name_column`）
        self._warehouses: Dict[str, str] = {}  # 这本账套的仓库表 {码: 名}
        self._before = None  # 这张开录前账套各表行数（放弃时只作废之后新出现的单号）
        self._settling = False  # 正在按放弃收尾：等人时不再因「停止」「一直有人在点」中断
        # 记住的菜单路径（AI 选对后按「账套 + 配方版本 + 单种」记在本机 probe.json，``probe.MenuMemory``）：get(单种) / put(单种, 路径, 标题)
        self.menus = menus
        self.menu_hint: Tuple[str, str] = ("", "")  # 探路时（没有草稿单）由批次给：这一张的 form_choice、pay_route
        self._menu_options: Dict[str, List[str]] = {}  # 单种 → 这家子菜单里的候选（这一批里见过的）
        self._form_choice = ""  # 当前开着的单据窗口是按哪个候选开的
        # 单种 → 这一批里按它开出的是别的单种窗口的候选（例：IV 的子菜单里有「ขายเงินเชื่อ-OTHER-IO」，开出「IO - …」）：不再选它、
        # 不再给站点当候选（12-19 真机：记住的 OTHER-IO 每张票都开错窗口、交 AI 也接不住，用户在对话里没有出路）
        self._menu_wrong: Dict[str, List[str]] = {}
        # 关开错的窗口时弹了 1312（关的不是本批刚开的那个浏览态窗口）：放弃收尾不碰 Express，原样交人（:meth:`_close_wrong`）
        self.on_user_form: Callable[[], None] = lambda: None  # 留住那一刻告诉宿主记到本机：这之后 CC 被结束，重启收拾时也不关
        # 编辑中的是不是 CC 自己的：从按下「新建」（或在付款页打开自己那张）起，到存好、收干净为止。别的时候编辑中的都是人的（D-283）
        self.my_number = ""   # 自己那张最后记下的单号格（:meth:`_note_number`）
        self.my_number_at: Optional[int] = None   # 记下它的时刻（系统计时）
        self.waited = False   # 自己那张停下等过人了
        self.my_shown: Optional[tuple] = None   # 自己那张没收掉、留着等人那一刻，格子里的内容（:meth:`_remember_mine`）
        self.taken_over: Callable[[], bool] = lambda: False  # 人把这个 Express 换到（或正在换）别的公司了吗（``Session.taken_over``）
        self.held_form = 0   # 这一张录在哪个单据窗口（句柄）：发键前桌面层逐个核它还在、光标在它里面（``desk.holding``，D-291）；0 = 不知道，不核
        self.form_lost = False   # 它已经被人关掉了：画面上没有 CC 自己的东西，收尾一下都不按
        self.mine = False
        self.my_form = 0   # CC 自己那张开在哪个单据窗口（窗口句柄）；不知道的是 0
        self.users: set = set()   # 已经认出是人的、停在编辑中的单据窗口（句柄）
        self._first_sent = False
        self._before_new: set = set()   # 按「新建」那一刻已经在编辑中的窗口（句柄）
        self._front_only_said = False
        self.front_only = False   # 逐个窗口读不了，只看前台（:meth:`_look`）
        self.users_unseen = False   # 靠 1312 认出来、却读不到是哪个窗口的：只有换了 Express 才算没了
        self.blocker = 0   # 为哪个窗口停下的（句柄），0 = 不知道
        self.waits_user = False   # 这一次是因为人的单停下的：等他处理完，后面的单一起等，不一张张撞上去
        self.user_form_kept = False  # 留住过用户开着的半张单（:meth:`_close_forms`）：它压在后面，这一批收尾不退出 Express
        self._hands_off = False
        self._ai_menu_path: Optional[List[str]] = None
        self.batch_id = ""  # 写日志用（批次给）

    # ── 记录 ────────────────────────────────────────────────────────────────
    def where(self) -> str:
        """引擎认为自己在哪一格（逐格记录、日志、逐步留证同一个写法）：``line1.qty`` / ``header.วันที่`` / ``save``；还没录为空。"""
        if self._stage == "line":
            return f"line{self._lines_done + 1}.{self._line_cell}"
        return f"header.{self._header_label}" if self._stage == "header" and self._header_label else self._stage

    def _event(self, kind: str, **data) -> None:
        if self.trail is not None:
            self.trail.write("event", event=kind, **data)
        self.rec["events"].append({"t": round(time.monotonic() - self._t0, 2), "kind": kind, **data})
        # 每一步也记进这台电脑的日志（12-22：云端真机上新增、填格、保存各步只能靠取回的日志定因）；只带这一步自己的事实，截短
        try:
            log.info("operator step · %s · %s", kind, " ".join(f"{k}={str(v)[:120]}" for k, v in data.items())[:400])
        except Exception:  # noqa: BLE001 - 记日志不影响录入
            pass

    def _layer(self, name: str, n: int = 1) -> None:
        self.rec["layers"][name] = self.rec["layers"].get(name, 0) + n

    def _report(self, reason: str, **data) -> None:
        """自动处理后要在汇报里列出的事（重复单号、AI 接手解决、作废）。"""
        self.rec["reports"].append({"reason": reason, **data})

    # ── 操作 ────────────────────────────────────────────────────────────────
    def _time(self, name: str, seconds: float) -> None:
        timing = self.rec.setdefault("timing", {})
        timing[name] = round(timing.get(name, 0.0) + seconds, 3)

    def _person(self) -> bool:
        """锁屏 / 有人在本批的 Express 里动过：在里面等人停手。回这次等没等过。"""
        if not self.presence:
            return False
        started = time.monotonic()
        try:
            paused = bool(self.presence())
        except (Stopped, Interrupted) as stop:
            if self._settling:
                # 收尾（放弃这张）途中：停止已经在收尾了、人一直在点也照样收（不收就要留半截单），不再往外抛
                self._touched = True   # 不等了，但人动过：作废前要重新看一眼画面（``abandon``）
                return False
            if not isinstance(stop, Interrupted):
                raise
            # 等满上限人还在点：带上这张停在哪
            stop.interrupt["stage"] = "saving" if self._save_pressed else "editing"
            stop.interrupt["where"] = stop.interrupt["where"] or str(self._stage or "")[:60]
            raise
        self._time("paused", time.monotonic() - started)
        if paused:
            self._touched = True  # 人碰过本批的 Express：之后核对不上就是人改的，不交 AI 去改回（⑥）
        return paused

    def _wait_for(self, check: Callable[[], Any], seconds: float) -> Any:
        """限时一次次读（``check`` 回真值即成）：Express 慢时多等一会儿，不只读一次就判画面不对。中途有人在本批的 Express
        里动过（点了、打了字）：等人停手后重新计时再读，人碰过的那一下不算画面不对（用户 10-30：被打断先停、再从断点接着）。
        回 ``check`` 最后一次的结果。时限按时钟算（``self.clock``），不按等了几次（Express 慢时一次读要好几秒）。"""
        deadline = self.clock() + seconds
        while True:
            found = check()
            if found:
                return found
            if self._person():
                deadline = self.clock() + seconds
                continue
            if self.clock() >= deadline:
                return found
            self.act([{"do": "wait", "ms": SLOW_STEP_MS}], windows=False)

    def _fg_title(self) -> str:
        return (self.act([{"do": "wait", "ms": 0}]).get("fg") or {}).get("title", "")

    def _desk_act(self, actions: List[Dict], windows: bool, guard: Optional[Callable[[], None]] = None) -> Dict:
        """交给 desk 做一批动作。Express 无响应（12-04 706）时统一进「等待」（``_wait_blocked``）：
        - 某个动作因无响应没发出去（结果带 ``hung``）：等它恢复，从那一个动作接着做（前面做成的不重做）；
        - 只读的一批读的时候 Express 无响应（回复带 ``hung``）：读到的不可信（空串不是「格子是空的」），等它恢复后整批重读；
        - 动过手的一批做完时 Express 无响应：不重做（键已经发了），等它恢复、刷新窗口清单再往下。
        这一张已经等满停下、Express 还挡着（``_no_wait``）就不再等，原样回。"""
        done: List[Dict] = []
        todo = list(actions)
        spurious = 0  # 回复说读字超时、一问 Express 却有响应：连着几次就照原样回（不在假象上空转）
        strip = 0  # todo 最前面是引擎自己补的全选（不属于调用方的动作）：回给调用方前去掉它的结果
        while True:
            started = time.monotonic()
            self.desk.holding = self.held_form
            try:
                reply = self.desk.act(todo, windows)
            finally:
                self.desk.holding = 0   # 只管引擎这一批：会话自己登录、选公司、退出不受它管
            watchdog.OPERATOR.mark()
            took = time.monotonic() - started
            if took > SLOW_ACTION_S:
                log.warning(f"operator slow action · batch={self.batch_id or '-'} · doc={(self.rec or {}).get('doc_id') or '-'}"
                            f" · {','.join(a['do'] for a in todo)[:80]} · {took:.1f}s · hung={bool(reply.get('hung'))}")
            results = list(reply.get("results") or [])
            if len(todo) == len(actions):
                self._first_sent = bool(results and results[0].get("ok"))   # 这一批的头一个动作真发出去了（``_press_new``）
            at = next((i for i, r in enumerate(results) if r.get("hung")), None)
            reread = at is None and reply.get("hung") and all(a["do"] in READ_OPS for a in todo)
            if self._no_wait or spurious >= 3 or (at is None and not reread):
                if at is None and reply.get("hung") and not self._no_wait and spurious < 3:
                    self._wait_blocked(hung=True)
                    fresh = self.desk.act([{"do": "wait", "ms": 0}], True)
                    if windows:
                        reply["windows"], reply["fg"] = fresh.get("windows", []), fresh.get("fg", reply.get("fg"))
                reply["results"] = done + results[strip:]
                return reply
            if not self._wait_blocked(hung=True):
                spurious += 1
            if guard:
                guard()   # 等 Express 恢复的这段时间里画面可能换了：没发出去的那一下，重发前再看一眼
            at = at or 0
            if at < strip:  # 卡在补的全选上：连它一起重来
                continue
            hit, action = results[at], todo[at]
            done += results[strip:at]
            todo, strip = todo[at:], 0
            if hit.get("rest") is not None and action["do"] in ("keys", "key"):
                # 一串键发到一半：只补还没发的那几下（``{ENTER 6}`` 已发 2 下就补 4 下），不整串重发、不多按
                todo[0] = {"do": "keys", "text": hit["rest"]}
            elif hit.get("partial") and action["do"] in ("type", "paste"):
                # 打字打到一半没送到：前面落下的字留在格子里。先全选再整段重打（后台做法的全选是发消息，下拉框也安全），
                # 不在半截后面接着打（AB + ABC → ABABC）
                todo, strip = [{"do": "keys", "text": "{HOME}+{END}"}] + todo, 1

    def act(self, actions: List[Dict], windows: bool = True, guard: Optional[Callable[[], None]] = None) -> Dict:
        """``guard``：等过人之后、真动手之前（含无响应恢复后重发之前）跑它，画面不是该动手的样子就由它抛出来、不动手。"""
        if any(a["do"] in INPUT_OPS for a in actions):
            own = self._owner_guard(actions)
            if own:
                guard = (lambda first, then: lambda: (first(), then()))(guard, own) if guard else own
            self._after_person()
            if guard:
                guard()
        started = time.monotonic()
        reply = self._desk_act(actions, windows, guard)
        for action, result in zip(actions, reply.get("results") or []):
            if action.get("do") == "grid_click" and isinstance(result, dict) and result.get("xy"):
                self._grid_xy = result["xy"]  # 点进明细的屏幕坐标（`_onto_item_column` 用；中途读状态不覆盖它）
        # 分步计时：等待单算一项（后台做法回实际等了多久，前台做法是写死的时长），其余算到这一批的第一个动作上
        waited = sum(res.get("waited", int(a.get("ms", 0)) / 1000) for a, res in zip(actions, reply["results"])
                      if a["do"] == "wait" and res.get("ok"))
        if waited:
            self._time("wait", waited)
        work = [a["do"] for a in actions if a["do"] != "wait"]
        self._time(work[0] if work else "wait_only", max(0.0, time.monotonic() - started - waited))
        for a in actions:
            if a["do"] in ("keys", "key", "type", "paste", "press", "command", "dialog_button"):
                self._layer("keys")
            elif a["do"] in ("click", "grid_click", "field_click"):
                self._layer("clicks")
        if windows:
            self.windows = reply.get("windows", [])
            self._health()
        for res in reply["results"]:
            if res.get("ambiguous") is not None:
                raise MenuAmbiguous(res["ambiguous"], res.get("path") or [])
            if res.get("away"):
                self._left(res["away"])
            if not res.get("ok") and not res.get("skipped"):
                raise Unexpected(("refused: " if res.get("refused") else "error: ") + str(res.get("error", ""))[:200])
        return reply

    def _after_person(self) -> None:
        """发键前等人停手。等过以后画面上多出一个框、又不是认得的：人点开的（例如问要不要丢掉这张单的 1312），接着发的回车会替他按下去，停下交人。"""
        before = {w["hwnd"] for w in self.windows}
        if not self._person() or not self.held_form or self._settling:
            return
        try:
            self.act([{"do": "ours"}])   # 顺带刷新窗口清单
        finally:
            self._first_sent = False   # 要发的那一下还没发（``_press_new``）
        box = next((w for w in self.windows if w.get("owned") and w["hwnd"] not in before and self._match(w) is None), None)
        if box is not None:
            raise Interrupted(self.where(), f"a box was opened meanwhile: {self._text(box)[:120]}", "saving" if self._save_pressed else "editing")

    def check_form(self) -> None:
        """自己那张单据窗口还在不在（不发键）：不在就照 :meth:`_left` 停下。画面对不上、弹着框要处理之前先问它，别把公司列表当成选物料的框去按。
        单据窗口还没开成的，弹着框时看他是不是在换公司。"""
        if self.held_form:
            self.act([{"do": "ours"}], windows=False)
        elif self._dialogs() and self.taken_over():
            self._give_up()

    def _hold_form(self, hwnd: int = 0) -> None:
        """记下这一张录在哪个单据窗口；``hwnd`` 不给就取此刻激活的。读不到就不核，照以前录（日志里记一笔）。"""
        if not hwnd:
            try:
                hwnd = int(self.act([{"do": "front_form"}], windows=False)["results"][0].get("hwnd") or 0)
            except Unexpected as error:
                log.warning("operator · the document window could not be read, keys are not checked against it: %s", str(error)[:200])
        self.held_form = hwnd

    def _left(self, how: str) -> None:
        """要按的那一下没发出去，因为落不到自己那张单上。被盖住的：停这一张，照常收自己那张。没了的：画面上没有自己的东西了；等人停手，再看他是不是
        在换公司——是就整个不碰。"""
        where, stage = self.where(), "saving" if self._save_pressed else "editing"
        self._event("form_left", how=how, where=where)
        if how != "gone":
            raise FormLeft(how, where, stage)
        self.held_form, self.form_lost, self.mine, self.form_open = 0, True, False, None
        self.act([{"do": "wait", "ms": 0}])   # 整个 Express 都没了的照原来断线那条路（Crash）
        self.rec["recheck"] = True   # 关的时候 Express 可能已占号留下空单头、把录完一行的直接存成单：再交来先读账套
        try:
            self._person()
        except Interrupted:
            pass   # 他一直在点：不等了，看一眼照样停下
        if self.taken_over():
            self._give_up()
        raise FormLeft(how, where, stage)

    def _give_up(self) -> None:
        self.given_up, self.form_open = True, None
        raise AnotherCompany(f"{self.where() or 'form_open'}: another company is being opened in this Express"[:300])

    def _health(self) -> None:
        if not self.windows:
            raise Crash("network_wait", "Express window gone")
        for w in self.windows:
            rule = self._match(w)
            if rule and rule.get("outcome") == "crash":
                raise Crash(rule.get("reason", "network_wait"), self._text(w)[:200])

    @staticmethod
    def _text(w: Dict) -> str:
        return (w.get("title", "") + " " + " ".join(w.get("texts", []))).strip()

    def _match(self, w: Dict) -> Optional[Dict]:
        return self.recipe.match_dialog(self._text(w))

    def _button(self, rule: Dict) -> str:
        """规则要按的钮；``button_by_srv_vattyp`` 按草稿单的服务品税口径换钮（销项税口径框 11-13、进项税口径框 11-14），草稿没带就用默认钮。"""
        choice = self.draft.srv_vattyp if self.draft else ""
        return (rule.get("button_by_srv_vattyp") or {}).get(choice) or rule["button"]

    def _dialogs(self) -> List[Dict]:
        return [w for w in self.windows if w["hwnd"] not in self.baseline]

    def _lock_box(self, w: Dict, hung: bool = False) -> bool:
        """Express（VFP）的锁重试框：配方只认 พยายามล็อค / ข้อมูลมีผู้อื่นใช้งานอยู่（ยกเลิกการทำงาน、ไฟล์ … 别的框也有，不单凭它们认）。
        Express 无响应时（``hung``，或这个窗口 ``IsHungAppWindow``；12-04 706）按配方写的结构认（``Recipe.match_shape``：没有
        标题栏、几个按钮几个编辑格、大小范围）——这时不发消息的读法常只读到按钮字「ยกเลิกการทำงาน」，不能因为有字就不按结构认；
        Express 有响应时不按结构认（同样大小、同样几个格子的查找框不会被误认成锁框）。"""
        if (self._match(w) or {}).get("outcome") == "wait":
            return True
        return bool(hung or w.get("hung")) and (self.recipe.match_shape(w) or {}).get("outcome") == "wait"

    def _probe(self) -> bool:
        """问一声 Express 有没有响应（不读字、不发键），顺带刷新窗口清单。回是否无响应。"""
        reply = self.desk.act([{"do": "responsive"}], True)
        watchdog.OPERATOR.mark()
        if reply.get("windows") is not None:
            self.windows = reply["windows"]
        first = (reply.get("results") or [{}])[0]
        self._probe_why = str(first.get("why") or first.get("error") or "")
        # 只认这一问的结果（IsHungAppWindow / 空消息超时），不认读窗口清单时某个控件读字超时（窗口刚关、别的线程的控件）
        return any(r.get("hung") for r in reply.get("results") or [])

    def _wait_blocked(self, hung: bool = False) -> bool:
        """等 Express 自己过去的状态，统一一处（12-04 706 定因）：
        - 另一台电脑正在存、持着要锁的行（12-03 X0：两台同时存同一对方的单，APMAS 第 706 行）：Express 自己在重试，框上只有
          「取消」。不点，等框自己消失；
        - Express 无响应（``hung``：动作没发出去、读字超时、``IsHungAppWindow``），不管有没有新框：不截图、不交 AI、不发键，等。
        两种从**首次发现**起按时钟（``self.clock``）共用 ``LOCK_WAIT_S``；中途恢复、框消失就照常往下（中途照常等人、照常可停）。
        满了还没过去 → 这张停下交人：认得出锁框（字或结构）抛 ``Blocked("record_locked")``，认不出抛 ``ExpressHung``
        （``unknown_screen``）；一张单里各次等待加起来也有上限（``WAIT_TOTAL_ROUNDS`` × ``LOCK_WAIT_S``），反复卡、反复恢复满了照
        同样交人；之后这一张的收尾在 Express 还挡着时不再等第二轮（``_no_wait``）、原因不改写（``_keep_reason``）。Express 有响应、新框只是读不出字 / 认不出：只多重读
        ``BLANK_DIALOG_S``，再认不出交给调用方照「认不出」处理（不凭泛用片段白等）。

        等过的秒数写进这张的记录（``timing`` / ``events`` / ``issues``，``issues`` 随批次文件落盘）；进出等待各写一行 CC 日志
        （框的类名、标题、位置、子控件类名、是否无响应、字读没读到），实机复测靠它坐实认框的结构。"""
        if self._no_wait:
            return False
        if hung:
            hung = self._probe()  # 回复里的 hung 可能只是窗口刚关、读字时句柄没了：先确认一次
        since: Optional[float] = None
        reread_until: Optional[float] = None
        started, rounds, blocked_seen = self.clock(), 0, False
        seen = {"hung": False, "box": "none"}  # 这一轮等待里见过的（记录与日志用）
        while True:
            dialogs = self._dialogs()
            locks = [w for w in dialogs if self._lock_box(w, hung)]
            unread = [w for w in dialogs if not self._text(w) or self._match(w) is None]
            now = self.clock()
            seen["hung"] = seen["hung"] or hung
            if locks:
                seen["box"] = "lock"
            elif dialogs and seen["box"] == "none":
                seen["box"] = "unknown"
            if not hung and not locks:
                if not unread:
                    break
                reread_until = now + BLANK_DIALOG_S if reread_until is None else reread_until
                if now >= reread_until:
                    break
            elif since is None:
                since, blocked_seen = now, True
                self._wait_note("start", hung=hung, dialogs=dialogs, locks=locks)
            total_left = WAIT_TOTAL_ROUNDS * LOCK_WAIT_S - self._waited_total  # 这张前几次等待已用掉的不再给
            if since is not None and (hung or locks) and now - since >= min(LOCK_WAIT_S, total_left):
                self._no_wait = self._keep_reason = True
                self._wait_record(now - since, "timeout", seen)
                if locks:
                    raise Blocked("record_locked", (self._text(locks[0]) or self._shape_note(locks[0]))[:200])
                raise ExpressHung(f"express not responding for {LOCK_WAIT_S}s · {self._stage or '-'} · "
                                  f"{'; '.join(self._shape_note(w) for w in dialogs[:2]) or 'no new window'}"[:K.DETAIL_MAX])
            t0 = time.monotonic()
            reply = self.desk.act([{"do": "wait", "ms": SLOW_STEP_MS}, {"do": "responsive"}], True)
            watchdog.OPERATOR.mark()
            self.windows = reply.get("windows", self.windows)
            self._health()
            hung = any(r.get("hung") for r in reply.get("results") or [])  # 只认「问一声」的结果（同 ``_probe``）
            spent = time.monotonic() - t0
            if spent < SLOW_STEP_MS / 1000:  # Express 无响应时后台做法的等待立刻就回：别空转
                self.sleep(SLOW_STEP_MS / 1000 - spent)
            self._person()
            rounds += 1
        if blocked_seen:
            self._wait_record(self.clock() - since, "recovered", seen)
        elif rounds:
            waited = self.clock() - started
            self._time("lock_wait", waited)
            self._event("lock_wait", seconds=round(waited, 1))
        return blocked_seen

    _wait_locks = _wait_blocked  # 旧名（放弃流程、测试里用过）

    @staticmethod
    def _shape_note(w: Dict) -> str:
        """一个框不靠字的样子（诊断与说明用，不含账套业务数据）：类名、标题、位置、相对主窗口位置、子控件类名。"""
        kids = ",".join(str(k[0]) for k in (w.get("kids") or [])[:12])
        return (f"cls={w.get('cls', '')} title={str(w.get('title') or '')[:40]!r} rect={w.get('rect')} rel={w.get('rel')} "
                f"kids=[{kids}] hung={w.get('hung')} read={w.get('read', '?')} text_empty={not Engine._text(w)}")

    def _wait_note(self, phase: str, *, hung: bool, dialogs: List[Dict], locks: List[Dict]) -> None:
        head = (f"operator wait {phase} · batch={self.batch_id or '-'} · doc={(self.rec or {}).get('doc_id') or '-'}"
                f" · stage={self._stage or '-'} · hung={hung} ({getattr(self, '_probe_why', '') or '-'})"
                f" · lock_box={bool(locks)}"
                f" · first_seen={time.strftime('%H:%M:%S')}")
        boxes = " | ".join(self._shape_note(w) for w in dialogs[:3]) or "no new window"
        log.info(f"{head} · {boxes}")

    def _wait_record(self, seconds: float, how: str, seen: Dict) -> None:
        seconds = round(max(0.0, seconds), 1)
        self._waited_total += seconds
        self._time("lock_wait", seconds)
        self._event("lock_wait", seconds=seconds, how=how)
        hung, box = bool(seen.get("hung")), str(seen.get("box") or "none")
        self.rec.setdefault("issues", []).append({"kind": "lock_wait", "seconds": seconds, "how": how, "hung": hung,
                                                  "box": box, "stage": self._stage or ""})
        shot = f"{self._shot_s:.1f}s" if self._shot_s is not None else "none"
        log.info(f"operator wait end · batch={self.batch_id or '-'} · doc={(self.rec or {}).get('doc_id') or '-'}"
                 f" · {how} · waited={seconds}s · hung={hung} · box={box} · last_shot={shot}")

    def _auto_dialogs(self) -> None:
        """认得出的弹窗按配方规则处理；拦单的抛 Blocked；认不出的交给 AI。另一台在存的锁重试框先等它自己消失（``_wait_locks``）。"""
        for _ in range(4 + len(self.draft.lines if self.draft else ())):  # 存档时有的提醒每行弹一次（低于成本 4653）
            self._wait_blocked()
            if self._dialogs():
                self.check_form()
            pending = []
            for w in self._dialogs():
                rule = self._match(w)
                if rule is None:
                    raise Unexpected(f"unknown dialog: {self._text(w)[:200]}")
                if rule.get("auto"):
                    pending.append((w, rule))
            if not pending:
                return
            w, rule = pending[0]
            self._layer("win32")
            if rule.get("outcome") == "blocked":
                raise self._blocked(rule, w)
            self._event("dialog", name=rule["name"])
            if rule.get("reason"):
                self._report(rule["reason"])
            self.act([{"do": "dialog_button", "text": self._button(rule)}, {"do": "wait", "ms": 600}])
        raise Unexpected("dialog does not close")

    def evidence_shot(self, doc_id: str) -> str:
        """留一张当时的截图（本机证据目录），回路径；没接证据目录、截不到回空串（画面状态不明时截图也可能失败）。
        不依赖这一张的记录（探路、开 Express 时出的意外也能截）。"""
        if not self.evidence:
            return ""
        started = time.monotonic()
        try:
            # 截图本身在 desk 里先判 Express 有没有响应、限时（后台做法 PrintWindow 会跟着 Express 卡住，12-04 706）：
            # 无响应就不截，回空串，照样转人工
            res = self.desk.act([{"do": "screenshot", "size": [1280, 720]}], False)["results"][0]
            return str(self.evidence(f"{doc_id}{NEED_HUMAN}", res["png"]) or "") if res.get("png") else ""
        except Exception:  # noqa: BLE001
            return ""
        finally:
            self._shot_s = time.monotonic() - started
            if self._shot_s > 2 or self._keep_reason:
                log.info(f"operator evidence shot · doc={doc_id} · {self._shot_s:.1f}s")

    def _need_human_shot(self, doc_id: str) -> None:
        """转人工的单留一张当时的截图（本机证据目录，同存成的单；不上传），路径附在说明后面，随任务回到待处理。截不到不影响转人工。"""
        self._fit()  # 截图前把超出屏幕的窗口挪回屏内，人看得到整个框
        path = self.evidence_shot(doc_id)
        if not path:
            return
        self.rec["evidence"] = str(path)  # 路径只走结果 meta.evidence，不进说明（1.12.15：说明留给 AI 结论原文）

    def screenshot(self, purpose: str) -> str:
        # Express 无响应时 desk 不截（``Hung``），这里先等它恢复再截（``act``），不跟着卡住、不拿过期画面交 AI（12-04 706）
        started = time.monotonic()
        res = self.act([{"do": "screenshot", "size": [1280, 720]}], windows=False)["results"][0]
        self._shot_s = time.monotonic() - started
        screen = res.get("screen") or [1920, 1080]
        self.scale = screen[0] / 1280
        self.rec["shots_ai" if purpose != "saved" else "shots_evidence"] += 1
        return res["png"]

    # ── AI ──────────────────────────────────────────────────────────────────
    def checkpoint(self, where: str, expect_text: str, expect: Dict, *, recover: bool = True,
                   reverify: Optional[Callable[[], Any]] = None) -> bool:
        if reverify is not None and self._person() and reverify():
            self._event("check", where=where, problem="", after_pause=True)  # 人碰过 Express：等人停手后重读就对了
            return True
        self.act([{"do": "responsive"}])  # 交 AI 看画面前先看 Express 有没有响应：无响应先等（``_desk_act``）
        png = self.screenshot(where)
        failed = ""
        try:
            answer = self.helper.check(png, f"期望：{expect_text}\n草稿单：\n{self._describe()}")
        except RuntimeError as error:  # 站点没接上 / 出错（预算用完是 BudgetStop，照旧往上抛）：当作判断不了
            failed = self._ai_unavailable(where, error)
            answer = None
        self.rec["checkpoints"] += 1
        self._layer("vision")
        problem = f"{self._ai_note(failed)}; {self._screen_note()}" if answer is None else self._judge(answer, expect)
        self._event("check", where=where, problem=problem)
        if not problem:
            return True
        if not recover:
            return False
        self._recover(where, problem, expect_text, expect)
        return True

    def _ai_note(self, failed: str = "") -> str:
        """判断不了时说明里写清是哪一种：这台没接 AI（成员通道没有 operator_ai）、AI 调用出错（站点回的错误码）、AI 没给答案。"""
        if failed:
            return f"ai unavailable: {failed}"
        return "ai not connected" if isinstance(self.helper, NoHelper) else "ai gave no answer"

    def _ai_unavailable(self, where: str, error: Exception) -> str:
        code = str(error)[:80] or type(error).__name__
        self._event("ai_unavailable", where=where, note=code)
        log.warning(f"operator ai unavailable · batch={self.batch_id or '-'} · doc={(self.rec or {}).get('doc_id') or '-'}"
                    f" · where={where} · error={code}")
        return code

    def _describe(self) -> str:
        return self.draft.describe() if self.draft else "（探路，没有草稿单）"

    @staticmethod
    def _judge(answer: Dict, expect: Dict) -> str:
        state = answer.get("state")
        if state == "dialog":
            return f"dialog {answer.get('message_no', '')} {answer.get('dialog_text', '')[:150]}"
        if state != "as_expected":
            return f"screen {state}: {answer.get('what_i_see', '')[:150]}"
        if "lines" in expect and answer.get("lines_seen") not in (None, expect["lines"]):
            return f"lines {answer.get('lines_seen')} != {expect['lines']}"
        if "total" in expect and answer.get("total_seen"):
            seen = re.sub(r"[^\d.]", "", answer["total_seen"])
            if seen and Decimal(seen) != Decimal(expect["total"]):
                return f"total {answer['total_seen']} != {expect['total']}"
        if expect.get("saved") and answer.get("docnum_seen", "").upper().endswith("NEW"):
            return "not saved"
        return ""

    def _recover(self, where: str, problem: str, expect_text: str, expect: Dict, reverify=None) -> None:
        # 交 AI 之前先看 Express 有没有响应：无响应先等（满了按锁 / 无响应交人），不截卡住的画面、不让 AI 看已过期的框
        self.act([{"do": "responsive"}])
        self.check_form()
        self.rec["fallbacks"].append({"where": where, "problem": problem[:200]})
        if getattr(self, "_touched", False):  # 人在 Express 里动过、等人停手后画面对不上：如实交人，不让 AI 改人的操作
            self._event("interrupted", where=where, problem=problem[:200])
            raise Interrupted(where, problem, "saving" if self._save_pressed else "editing")
        choice = [w for w in self.windows if w.get("owned") and self._match(w) is None and is_choice(w)]
        if choice:  # 配方外的业务选择：不交 AI（它只能看不能点）；有人答过的照点，没有就原样留给人、带回对话
            if self._answer_choice(choice[0], where):
                ok = reverify() if reverify else None
                if ok is None:
                    ok = self.checkpoint(f"{where}.answered", expect_text, expect, recover=False)
                if ok:
                    return
            self._event("takeover", where=where, status="need_human", note="business choice box")
            raise DialogHeld(self._dialog(choice[0]))
        if len(self.rec["fallbacks"]) > MAX_TAKEOVERS_PER_DOC:
            raise NeedHuman("unknown_screen", f"{where}: {problem}")  # 同一张反复出意外：不再烧钱，交给人
        goal = (f"固定流程在「{where}」这一步出了意外：{problem}\n你的目标：处理掉意外，让画面达到「{expect_text}」。\n"
                + ("这一步本来就是保存：确认保存成功即可，不要重复保存。\n" if expect.get("saved") else "不要保存。\n")
                + f"草稿单：\n{self._describe()}\n做完调用 finish。")
        try:
            if isinstance(self.helper, NoHelper):
                status, note = "need_human", self._ai_note()
            else:
                self._fit()  # AI 看画面前：超出屏幕的窗口（报表、弹窗）挪回屏内，按钮看得到
                status, note = self.helper.take_over(goal, self)
        except ChoiceBox as box:  # AI 想在业务选择框上动手：拦下，框原样留给人、带回对话
            self._event("takeover", where=where, status="need_human", note="business choice box")
            found = self.choice_boxes()
            if found:
                raise DialogHeld(self._dialog(found[0])) from None
            raise NeedHuman("unknown_screen", f"business choice box · {where}: {box.text}"[:K.DETAIL_MAX]) from None
        except RuntimeError as error:  # 站点没接上 / 出错：交给人（预算用完是 BudgetStop，照旧往上抛）
            status, note = "need_human", self._ai_note(self._ai_unavailable(where, error))
        self._event("takeover", where=where, status=status, note=note[:200])
        if status == "resolved":
            ok = reverify() if reverify else None
            if ok is None:
                ok = self.checkpoint(f"{where}.verify", expect_text, expect, recover=False)
            if ok:
                self._report("ai_resolved", where=where)
                if where.startswith("line"):
                    self._line_recovered = True
                return
        # 说明里先写 AI 那一侧怎么了（没接 / 出错 / AI 自己的结论），再写固定流程的问题（菜单树等可能很长，放后面）
        ai = note if note.startswith("ai ") else f"ai: {note or status}"
        raise NeedHuman("unknown_screen", f"{ai} · {where}: {problem}"[:K.DETAIL_MAX])

    @property
    def background(self) -> bool:
        """这台电脑是不是后台做法（``bg_desk``：不动真实鼠标，只能键盘与 express_menu）。AI 接手按它给提示与工具。"""
        return bool(getattr(self.desk, "background", False))

    def _xy(self, coord) -> Tuple[int, int]:
        return int(round(coord[0] * self.scale)), int(round(coord[1] * self.scale))

    def member(self, name: str, inp: Dict) -> List[Dict]:
        """电脑操作工具集成员 → 动作。坐标从截图空间（1280×720）换回屏幕。"""
        ok = [{"type": "text", "text": "OK"}]
        if name == "screenshot":
            return [png_block(self.screenshot("takeover"))]
        if name == "zoom":
            x0, y0 = self._xy(inp["region"][:2])
            x1, y1 = self._xy(inp["region"][2:])
            return [png_block(self.act([{"do": "zoom", "region": [x0, y0, x1, y1]}])["results"][0]["png"])]
        clicks = {"left_click": ("left", 1), "right_click": ("right", 1), "middle_click": ("middle", 1),
                  "double_click": ("left", 2), "triple_click": ("left", 3)}
        if name in clicks or name in ("left_click_drag", "left_mouse_down", "left_mouse_up", "type", "key", "scroll") \
                or (name == "express_menu" and inp.get("path")):
            self._no_choice_box()
        if name in clicks:
            button, count = clicks[name]
            x, y = self._xy(inp["coordinate"]) if inp.get("coordinate") else \
                self.act([{"do": "cursor"}], windows=False)["results"][0]["pos"]
            self.act([{"do": "click", "x": x, "y": y, "button": button, "count": count}, {"do": "wait", "ms": 300}])
            self._blocked_check()
            return ok
        if name == "left_click_drag":
            (x0, y0), (x1, y1) = self._xy(inp["start_coordinate"]), self._xy(inp["coordinate"])
            self.act([{"do": "drag", "x0": x0, "y0": y0, "x1": x1, "y1": y1}])
            return ok
        if name == "mouse_move":
            x, y = self._xy(inp["coordinate"])
            self.act([{"do": "move", "x": x, "y": y}], windows=False)
            return ok
        if name in ("left_mouse_down", "left_mouse_up"):
            self.act([{"do": "mouse", "state": "down" if name.endswith("down") else "up"}])
            return ok
        if name == "cursor_position":
            x, y = self.act([{"do": "cursor"}], windows=False)["results"][0]["pos"]
            return [{"type": "text", "text": f"X={int(x / self.scale)}, Y={int(y / self.scale)}"}]
        if name == "scroll":
            x, y = self._xy(inp["coordinate"]) if inp.get("coordinate") else \
                self.act([{"do": "cursor"}], windows=False)["results"][0]["pos"]
            self.act([{"do": "scroll", "x": x, "y": y, "direction": inp["scroll_direction"],
                       "amount": inp.get("scroll_amount", 3)}])
            return ok
        if name in ("type", "key"):
            action = {"do": "type", "text": inp["text"]} if name == "type" else \
                {"do": "key", "text": inp["text"], "repeat": inp.get("repeat", 1)}
            if name == "key" and inp["text"].lower().replace(" ", "") in ("escape", "esc", "alt+f4", "ctrl+f4"):
                raise ValueError("Esc / Alt+F4 are not allowed")  # Esc 会把半张单直接存进账
            if name == "key" and payment.is_payment_key(inp["text"]):
                raise ValueError("the payment tab is not for the takeover")
            self.act([action, {"do": "wait", "ms": 300}])
            self._blocked_check()
            return ok
        if name == "wait":
            self.act([{"do": "wait", "ms": int(min(float(inp.get("duration", 1)), 10) * 1000)}])
            return ok
        if name == "express_menu":
            return self._ai_menu(inp)
        raise ValueError(f"unsupported member {name}")

    def _ai_menu(self, inp: Dict) -> List[Dict]:
        """AI 接手的菜单工具（后台做法也能用：按命令号发，不按组合键）：``{"read": true}`` 读菜单；``{"path": [编号或文字…]}``
        打开那一项（同固定流程的 ``menu`` 动作、同一套守卫；落到多命令子菜单时抛 ``MenuAmbiguous``，不让 AI 猜）。"""
        path = [str(k).strip() for k in (inp.get("path") or []) if str(k).strip()]
        if inp.get("read") or not path:
            return [{"type": "text", "text": self.menu_summary() or "(menu not readable)"}]
        self._ai_menu_path = path
        self.act([{"do": "menu", "path": path, "name": self.form.name if self.form else ""},
                  {"do": "wait", "ms": self.recipe.form_open_ms}])
        return [{"type": "text", "text": f"sent; Express window title: {self._fg_title()[:150]}"}]

    def progress(self) -> str:
        """AI 接手另起一段对话时写进首条消息：固定流程知道的、Express 里已经落下的（停在哪一步、已录完哪几行、单号格、存没存）。
        读不到的项不写。"""
        parts = []
        if self._stage:
            parts.append(f"当前步骤：{self._stage}")
        d = self.draft
        if d and self._lines_done:
            rows = "；".join(f"第 {i} 行 品码 {l.item_code} 数量 {l.qty} 单价 {l.unit_price} 金额 {l.amount}"
                            for i, l in enumerate(d.lines[:self._lines_done], start=1))
            parts.append(f"明细已录完 {self._lines_done} 行（已占号写账）：{rows}")
        elif d and self._stage == "line":
            parts.append("明细还没有录完整的行")
        if self.form is not None:
            try:
                number = self.docnum_text()
                editing = self.in_edit()
            except Exception:  # noqa: BLE001 — 读不到就不写这一项
                number, editing = "", None
            if number:
                parts.append(f"单号格：{number}")
            if editing is not None:
                saved = bool(number) and "NEW" not in number.upper() and not editing
                parts.append("已保存（单号 " + number + "）" if saved else "还没保存（编辑中）" if editing else "不在编辑中")
        return "\n".join(parts)

    def menu_tree(self) -> List[Dict]:
        try:
            return self.act([{"do": "menu_tree"}], windows=False)["results"][0].get("tree") or []
        except Unexpected:
            return []

    def menu_summary(self) -> str:
        return M.summary(self.menu_tree(), focus=self.form.menu[0] if self.form else "")

    def _reason(self, rule: Dict) -> str:
        """主档里找不到码时 Express 弹选择框：表头上是对方没有；明细里按录到哪一格定——品码格是商品没有，仓格是仓没有，别的格弹
        查找框不是主档缺码（画面与录法对不上），不说成缺物料（12-20 真机：数量落进仓格弹框，被说成「没有此物料」）。"""
        reason = rule.get("reason", "unknown_screen")
        if reason == "master_missing":
            if self._stage == "line":
                if self._line_cell in ("qty", "unit", "factor") and any(self.form.spec["unit_dialog"] in self._text(w) for w in self._dialogs()):
                    return "unit_missing"  # 单位框还开着、上面又弹查找框：这件物料没有单位，Express 逼着选（12-22 真机 NLTTEST PN00001）
                return {"item": "item_missing", "loc": "warehouse_missing"}.get(self._line_cell, "unknown_screen")
            if self._stage == "save":
                return "unknown_screen"  # 明细都录完了（合计、保存）还弹查找框：不是哪个码缺了
            # 表头上停在部门格（12-18 实录 d08：部门码不在主档同样弹查找框）：部门没有，不是对方没有
            return "department_missing" if self.form and self.form.values.get(self._header_label) == "department" \
                else "party_missing"
        return reason

    def _blocked_check(self) -> None:
        for w in self._dialogs():
            rule = self._match(w)
            if rule and rule.get("outcome") == "blocked":
                raise self._blocked(rule, w)

    def _blocked(self, rule: Dict, w: Dict) -> Blocked:
        """拦单的框 → 停下的原因与说明。查找框上只有按钮字（「ตกลง ยกเลิก ค้นหา」），说明写查不到的那个码；画面对不上时写停在哪一格。"""
        reason = self._reason(rule)
        if rule.get("reason") != "master_missing":
            return Blocked(reason, self._text(w)[:200])
        if reason == "unknown_screen":
            return Blocked(reason, f"stopped · {self.where()}: lookup box")
        line = self.draft.lines[self._lines_done] if self.draft and self._stage == "line" else None
        code = {"item_missing": line.item_code, "unit_missing": line.item_code, "warehouse_missing": line.loc}.get(reason, "") if line else \
            (self.draft.department if reason == "department_missing" else self.draft.party_code) if self.draft else ""
        return Blocked(reason, code)

    def _dialog(self, w: Dict) -> Dict:
        return dialog_info(w, self.draft.doc_type if self.draft else "", "saving" if self._save_pressed else "editing")

    def _answer_choice(self, w: Dict, where: str) -> bool:
        """这个框人答过（载荷 ``dialog_answers`` 里有同一指纹、那个按钮还在框上）就照点，回真；否则回假、什么都不点。"""
        answers = getattr(self.draft, "dialog_answers", None) or {}
        info = self._dialog(w)
        button = answers.get(info["digest"])
        if not button or button not in info["buttons"]:
            return False
        self._event("dialog_answered", where=where, digest=info["digest"], button=button)
        self._report("dialog_answered", digest=info["digest"], button=button)
        self.act([{"do": "dialog_button", "text": button}, {"do": "wait", "ms": 900}])
        return True

    def choice_boxes(self) -> List[Dict]:
        """Express 上开着的、配方认不出的业务选择框（见 :func:`is_choice`）。"""
        return [w for w in self.windows if w.get("owned") and self._match(w) is None and is_choice(w)]

    def _fit(self) -> None:
        """超出屏幕的 Express 窗口挪回屏内（``desk.fit_rect``）；挪不了不影响录单。"""
        try:
            moved = self.act([{"do": "fit"}], windows=False)["results"][0].get("moved") or []
        except Exception:  # noqa: BLE001
            return
        if moved:
            self._event("fit", moved=moved[:5])

    def _no_choice_box(self) -> None:
        self.act([{"do": "wait", "ms": 0}])  # 刷新窗口清单
        found = self.choice_boxes()
        if found:
            raise ChoiceBox(self._text(found[0])[:200])

    def answer_held(self, doc_type: str, digest: str, button: str) -> Dict:
        """对话里人选了留着的那个业务选择框的某个钮（领单回复 ``operator_controls``，1.12.23 ④）：先核框还在、指纹没变、
        按钮还在，都对才点。回 ``{"state": pressed}``；框已不在回 ``gone``；Express 上是别的框回 ``changed`` 带新框的样子；
        按钮不在回 ``no_button``。只点这一下，不碰别的（保存途中的那张由空闲时的「留着等人」检查读账套、补报原回执号）。"""
        try:
            if self._probe():  # Express 无响应：这时点不了也读不准，不在这里等（空闲检查）；对话里的答案留着下次再点
                return {"state": "busy"}
            self.act([{"do": "wait", "ms": 0}])
        except Crash:
            return {"state": "gone"}
        boxes = [w for w in self.windows if w.get("owned") and self._match(w) is None and is_choice(w)]
        if not boxes:
            return {"state": "gone"}
        stage = "saving" if getattr(self, "_save_pressed", False) else "editing"
        for w in boxes:
            info = dialog_info(w, doc_type, stage)
            if info["digest"] != digest:
                continue
            if button not in info["buttons"]:
                return {"state": "no_button", "dialog": info}
            self.desk.act([{"do": "dialog_button", "text": button}, {"do": "wait", "ms": 900}], False)
            return {"state": "pressed"}
        return {"state": "changed", "dialog": dialog_info(boxes[0], doc_type, stage)}

    def open_unknown(self) -> Optional[List[Dict]]:
        """这时 Express 上还挡着的框（只读，不点）：配方认不出的框，加上锁重试框（字认得出、或无响应时按结构认出）——锁框
        配方认得，但它在就说明另一台还持着锁，那张交了人的单不能放手（12-05 真机 706 复测：只看「认不出的框」，锁框还在就
        放手、关 Express 前的收尾又去等锁，同一张被等了三轮，第三轮把取任务线程拖过看门狗）。Express 已经没了回 None。
        Express 无响应时不在这里等（空闲检查），当还开着、不放手。"""
        try:
            if self._probe():
                return [{"title": "?", "texts": [], "hung": True}]
            self.act([{"do": "wait", "ms": 0}])
        except Crash:
            return None
        except Exception as error:  # noqa: BLE001 — 读不到：Express 的窗口一个都没有就是没了，否则当成还开着、不放手
            # 11-19 测试机2：Express 被强行结束后后台做法读它抛「no Express window」，以前一律当还开着，账套占到 CC 重启
            try:
                gone = not self.desk.windows()
            except Exception:  # noqa: BLE001 — 连窗口清单也读不到：不下「没了」的结论
                gone = False
            if gone:
                log.info("operator held check: Express is gone (%s: %s)", type(error).__name__, str(error)[:200])
                return None
            log.warning("operator held check: reading Express failed, treated as still open · %s: %s", type(error).__name__,
                        str(error)[:200])
            return [{"title": "?", "texts": []}]
        return [w for w in self.windows if w.get("owned") and (self._match(w) is None or self._lock_box(w) or self._box_of_find(w))]

    # ── 读状态 ──────────────────────────────────────────────────────────────
    def step(self, where: str, actions: List[Dict], expect_text: str, expect: Dict) -> None:
        try:
            try:
                self.act(actions)
            except Unexpected as e:
                if not str(e).startswith("refused"):
                    raise
                self._event("refocus", where=where)  # 前台被抢了：拉回 Express 再做一次
                self.act([{"do": "activate"}, {"do": "wait", "ms": 400}])
                self.act(actions)
            self._auto_dialogs()
        except Unexpected as e:
            self._recover(where, str(e), expect_text, expect)

    def command(self, name: str) -> Dict:
        return self.act([{"do": "command", "cmd": self.recipe.commands[name]}, {"do": "wait", "ms": 300}])

    def state(self) -> Dict:
        st = self.act([{"do": "state"}], windows=False)["results"][0]
        self.windows = st.get("windows", self.windows)
        self._health()
        return st

    def toolbar_on(self) -> set:
        r = self.act([{"do": "toolbar", "cmds": list(self.recipe.commands.values())}], windows=False)["results"][0]
        return {b["cmd"] for b in r["buttons"] if b["enabled"]}

    def field_map(self) -> Dict[int, Dict]:
        fields = self.act([{"do": "fields"}], windows=False)["results"][0]["fields"]
        for text, name in ((self.form.spec.get("footer_beside") or {}) if self.form else {}).items():
            self._name_beside(fields, text, name)
        return {f["hwnd"]: f for f in fields}

    @staticmethod
    def _name_beside(fields: List[Dict], text: str, name: str) -> None:
        """按商品记增值税的账套，税率格左边没有字，字（「%=」）在它右边、又是右边那格的标签（12-22 真机 NLTTEST：「[7.00] %= [102.00] [7.14]」）：
        同一行里紧挨在「%=」那几格左边、自己没有标签的那一格就是税率格。已经有这个名字的格就不找。"""
        if any(f["label"] == name for f in fields):
            return
        for beside in (f for f in fields if f["label"] == text):
            x, y = beside["rect"][0], (beside["rect"][1] + beside["rect"][3]) / 2
            left = [f for f in fields if f["cls"] == "Edit" and f["rect"][2] <= x and abs((f["rect"][1] + f["rect"][3]) / 2 - y) < 16]
            near = max(left, key=lambda f: f["rect"][0], default=None)
            if near is not None and not near["label"]:
                near["label"] = name
                return

    @staticmethod
    def seen(st: Dict) -> Tuple[str, str]:
        text = (st.get("focus") or {}).get("text") or ""
        return ("win32", text) if text.strip() else ("none", "")

    def in_edit(self) -> bool:
        """新建 / 编辑中：「保存」亮着，或单号格含 NEW（赊销单新建后单号格先只显示「IV」，录了客户才带 NEW）。"""
        return self.recipe.commands["save"] in self.toolbar_on() or "NEW" in self.docnum_text().upper()

    def docnum_text(self) -> str:
        box = [f for f in self.field_map().values() if f["label"] == self.form.docnum_label]
        return box[0]["text"].strip() if box else ""

    def saved_check(self, T: str) -> str:
        """存上了：单号格是正式号（前缀 + 数字，不含 NEW），且不在编辑中。回单号，没存上回空串。
        账套文件头的行数要过一阵才刷新（试点实测），不拿它当判据。"""
        docnum = self.docnum_text()
        ok = docnum.upper().startswith(T) and "NEW" not in docnum.upper() and re.search(r"\d", docnum)
        return docnum if ok and not self.in_edit() else ""

    def _stored(self, T: str) -> str:
        """按过「保存」之后判存好没有。单号是自己打的（``Draft.docnum``）时，单号格从表头起就是正式号的样子，Express 忙、工具栏一时读不到
        就会把没存完的当成存好：还要账套里读得到这张完整的单。"""
        docnum = self.saved_check(T)
        return docnum if docnum and (self.draft is None or not self.draft.docnum or self._booked()) else ""

    # ── 固定流程 ────────────────────────────────────────────────────────────
    @staticmethod
    def _is_form(form: Form, title: str) -> bool:
        """前台是这种单的单据窗口：标题含配方的单据标题，或含「单种 - 」（同一种单分几套单号的定制菜单开出的窗口名可能不同）。"""
        return form.title in title or f"{form.doc_type} - " in title

    def _menu_hint_now(self) -> Tuple[str, str]:
        return (self.draft.form_choice, self.draft.pay_route) if self.draft else self.menu_hint

    def ensure_form(self, doc_type: str) -> None:
        form = self.recipe.form(doc_type)
        self.form = form
        fg = (self.act([{"do": "activate"}, {"do": "fit"}, {"do": "wait", "ms": 300}]).get("fg") or {}).get("title", "")
        self.held_form = 0   # 下面可能关窗、另开：定下来以后再记
        options = self._menu_options.get(doc_type)
        want = M.pick(options, *self._menu_hint_now()) if options else ""
        if self.form_open == doc_type and self._is_form(form, fg) and (not options or (want and want == self._form_choice)):
            self._confirm_book()
            return
        # 一次只开一种单据窗口：每个单据窗口各带一条工具栏，开着几个时读不准哪条（试点实测）。Ctrl+F4 关掉当前的
        self._close_forms(fg)
        self.form_open, self._form_choice = None, ""
        opened = lambda: self._is_form(form, self._fg_title())  # noqa: E731
        before = {w["hwnd"] for w in self.windows}  # 发菜单前就有的窗口
        boxed: List[bool] = []

        def opened_or_box() -> bool:
            # 开窗时弹了框（-330 授权、锁框、无响应时的空白框……）：前台标题是框不是单据窗口。不等满 60 秒、不截图交 AI，
            # 先停下来按框处理（B1 E2）
            if opened():
                return True
            if any(w.get("owned") and w["hwnd"] not in before for w in self.windows):
                boxed.append(True)
                return True
            return False

        # 菜单路径（数字）：真键盘做法是先单独按 Alt 再按数字；后台做法按菜单项文字找到命令号直接发（desk 决定）。
        # 找不到、改了名、灰掉（文字对不上）→ 进检查点交 AI 接手；子菜单里几个命令 → 按载荷的选择定，定不下来停这一张
        remembered = self.menus.get(doc_type) if self.menus else None
        path = list(remembered or form.menu)
        try:
            title, choice = self._open_menu(form, path)
        except Unexpected as error:
            title, choice = self._menu_takeover(form, str(error), opened)
        self._event("form_open", doc_type=doc_type, **({"choice": choice} if choice else {}))
        wrong = (lambda: bool(choice) and self._other_form(form, self._fg_title()))  # noqa: E731
        ok = self._is_form(form, title) or self._wait_for(lambda: opened_or_box() or wrong(), SLOW_FORM_S)
        if choice and not boxed and not self._is_form(form, title) and wrong() and not opened():
            self._wrong_choice(form, choice)
        # 基准窗口：Express 本身的窗口（不是别的窗口所属的），加上发菜单前就开着、又不像弹框的所属窗口。原来把开窗那一刻的
        # 所有窗口都算进基准，开窗时已经弹着的框（-330 授权、锁框……）之后永远看不见（B1 E3）
        self.baseline = {w["hwnd"] for w in self.windows
                         if not w.get("owned") or (w["hwnd"] in before and not (
                             w.get("cls") == "#32770" or self._match(w) or self._lock_box(w)))}
        self.labels = {}
        expect_text = f"已打开「{form.title}」单据窗口，处于浏览状态，没有弹窗。"
        # 开单据窗口之后当场查弹框（B1 E2：原来要到表头第一拍才查，-330 授权这类框先被截图交 AI）
        self._dialogs_after("form_open", expect_text, {"form": doc_type})
        if boxed:  # 框处理掉了：再等单据窗口出来
            ok = bool(self._wait_for(opened, SLOW_FORM_S))
        if ok:
            self._layer("win32")
        else:
            self.checkpoint("form_open", expect_text, {"form": doc_type}, reverify=opened)
        self.form_open, self._form_choice = doc_type, choice
        self._confirm_book()

    def _confirm_book(self) -> None:
        """单据窗口开着、还在浏览态（没点新增、没动格子）：核账套。核不上就把刚开的单据窗口关掉再停（什么都没写）。"""
        self._hold_form()   # 先记窗口再核公司：换公司得先关掉单据窗口，它还在就还是核过的这本
        if self.confirm_book is None:
            return
        try:
            self.confirm_book()
        except NeedHuman as stop:
            self._event("book_not_confirmed")
            if stop.hands_off:   # 连 CC 自己刚开的单据窗口也不关：他可能正在别的窗口里录，关窗命令落在谁身上说不准
                self.given_up, self.form_open, self._form_choice = True, None, ""
                raise
            if self._front_users():   # 刚开的窗口不会在编辑中：前台是人的
                self._users_form()
            else:
                try:
                    self.act([{"do": "close_form"}, {"do": "wait", "ms": 900}])
                except FormLeft:   # 人已经自己关了、换了窗口：没有要关的
                    pass
            self.form_open, self._form_choice, self.held_form = None, "", 0
            raise

    def _owner_guard(self, actions: List[Dict]) -> Optional[Callable[[], None]]:
        """关窗口、取消、作废这几下，等过人、真要按的那一刻再核一次落在谁的窗口上（D-283）：看过之后等人停手的那会儿，他可能正好在这里录起
        自己的单、或点到了自己的窗口。不是该按的就抛 ``Unexpected``，不按。"""
        commands = {a.get("cmd") for a in actions if a["do"] == "command"}
        closing = any(a["do"] == "close_form" for a in actions)
        if not closing and not commands & {self.recipe.commands[name] for name in ("cancel", "void") if name in self.recipe.commands}:
            return None

        def check() -> None:
            if closing:
                if self._front_editing():
                    raise Unexpected("someone started a document in the form about to be closed")
            elif self.recipe.commands["cancel"] in commands and not (self.mine and self._front_is_mine()):
                raise Unexpected("the document in front is not the one being given up")
            elif self.my_form and not self._front_is_mine():
                raise Unexpected("the document in front is not the one being voided")
        return check

    def _look(self) -> Dict:
        self.act([{"do": "wait", "ms": 0}])   # 先看窗口：-70 这类「已经坏了」的框在这里认出来
        try:
            reply = self.act([{"do": "editing_forms", "cmd": self.recipe.commands["save"]}], windows=False)
        except Unexpected as error:
            if not str(error).startswith("error: ") or "no Express window" in str(error):
                raise
            return self._look_front(str(error))   # 这台电脑上逐个窗口读不了（工具层自己出错，不是忙、不是没了）
        if reply.get("hung"):   # 忙的时候读到的空清单不是「都处理完了」
            if self.act([{"do": "responsive"}], windows=False)["results"][0].get("hung"):
                raise Unexpected("Express is not responding: the open forms were not read")
            return self._look_front("a control did not answer")   # Express 有响应，只是哪个格子读字总超时：不能因此每张都录不了
        self.front_only = False   # 偶尔出错一次不算数，下一次照样逐个看
        return reply["results"][0]

    def _still_editing(self) -> bool:
        """单已从账套里认出存成了，Express 的画面还没退出编辑（凭证、库存还在写）：窗口仍是自己的。"""
        try:
            return bool(self.in_edit())
        except Exception:  # noqa: BLE001 — 读不到按还没完，收尾时再看
            return True

    def wait_stored(self) -> None:
        """自己那张已经进账（读回对不上的也是），画面还没退出编辑：等它自己退出来，不去按「取消」。弹着框的不等，照原来的路收。"""
        if self.mine and (self.rec.get("outcome") == "saved" or self.rec.get("reason") == "readback_mismatch"):
            try:
                self._wait_for(lambda: self._dialogs() or not self._still_editing(), SLOW_SAVE_S)
            except Exception as error:  # noqa: BLE001 — 等不了就照原来的路看
                log.info("operator · the stored document was not waited for: %s", str(error)[:200])

    def _look_front(self, why: str) -> Dict:
        """退回只看前台工具栏，不能因为逐个读不了就整个录不了单。"""
        if not self._front_only_said:
            log.warning("operator · open forms cannot be read one by one, only the front one is watched: %s", why[:200])
        self.front_only = self._front_only_said = True
        lit = self.recipe.commands["save"] in self.toolbar_on()
        return {"forms": [{"hwnd": 1, "active": True}] if lit else [], "front": 1}

    @property
    def mine(self) -> bool:
        return self._mine

    @mine.setter
    def mine(self, value: bool) -> None:
        """不再有自己的单开着，记着的窗口、内容一起作废：旧句柄留着会把后来的窗口认错。"""
        self._mine = bool(value)
        if not self._mine:
            self.my_form, self.my_shown, self.my_number, self.waited = 0, None, "", False

    def _shown(self) -> tuple:
        """认得出是哪一张的那几格：单号与表头。明细当前格、合计不算：人答掉挡着的框以后 Express 自己会移光标、补单价。"""
        labels = {self.form.docnum_label, *self.form.values} if self.form else set()
        return tuple(sorted((f["label"], _norm(f.get("text"))) for f in self.field_map().values() if f.get("label") in labels))

    def _remember_mine(self) -> None:
        """自己那张没收掉、要等人了：记下它此刻的单号与表头。对不上了的就是人的。不在前台、读不到的记不下来，等过人以后就不自己收，由人在
        Express 里取消（:meth:`still_as_left`）。"""
        if not self.mine or self._no_wait:   # 锁框 / 无响应还挡着：这会儿读不出，它自己放开后没人动过，照对方、票号、单号认
            return
        self.waited = True
        try:
            self.my_shown = self._shown() if self._front_is_mine() and (self._front_form() or self.in_edit()) else None   # 「保存」可能正灰着
        except Exception as error:  # noqa: BLE001
            log.info("operator · own document not remembered: %s", str(error)[:200])
            self.my_shown = None

    def still_as_left(self) -> str:
        """前台这张是不是当时留下的那张：``same`` = 填过的几格都没变、单号还是那个号（原来空着的，Express 答完框会自己补）；``changed`` = 填过的
        变了，是人的；``unsure`` = 当时还没占号，现在多填了格或占了号：可能是 Express 自己补的，也可能是人照同一张票录的，不收；
        空串 = 当时没记下来。"""
        if self.my_shown is None:
            return ""
        now, number = dict(self._shown()), self.form.docnum_label if self.form else ""
        for label, was in self.my_shown:
            if not was or now.get(label, "") == was:
                continue
            if label == number and "NEW" in was.upper() and now.get(label):
                continue
            return "changed"
        was = dict(self.my_shown)
        return "same" if now == was or was.get(number) and "NEW" not in was[number].upper() else "unsure"

    def _bring_mine_forward(self) -> None:
        """自己那张被一个只是在看的窗口盖着：换到前台来才收得掉。前台是停在编辑中的就不动。换不成照旧留给人。"""
        look = self._look()
        if not self.my_form or self.front_only or int(look.get("front") or 0) == self.my_form or any(f.get("active") for f in look.get("forms") or []):
            return
        try:
            self.act([{"do": "activate_form", "hwnd": self.my_form}, {"do": "wait", "ms": 300}])
        except Unexpected as error:
            log.info("operator · own form not brought forward: %s", str(error)[:200])

    def _editing(self) -> List[Dict]:
        """停在编辑中的单据窗口，前台的（``active``）、压在后面的都算。"""
        return self._look().get("forms") or []

    def _front_editing(self) -> bool:
        """前台的单据窗口停在编辑中。前台是没有「保存」的窗口（报表、查询）时，工具栏读到的是后面那张的，不算。"""
        if self.recipe.commands["save"] not in self.toolbar_on():
            return False
        forms = self._editing()
        return any(f.get("active") for f in forms) if forms else True

    def _front_users(self) -> bool:
        """前台停在编辑中、又不是工具栏慢一拍（自己上一张刚存完时「保存」过一会儿才灰）。"""
        return self._front_editing() and not self._wait_for(lambda: not self._front_editing(), 3)

    def _press_new(self, doc_type: str) -> None:
        """按「新建」。等过人、真要按的那一刻再看一次：人可能正好在这时动手录自己的。从这一下起编辑中的才是 CC 自己的。"""
        # 命令真的发出去了才算自己的：等人停手、Express 无响应、被人打断都还没发（无响应恢复后重发之前也会再看一次）；发出去之后才无响应、
        # 才撞上锁的，已经是自己的了
        def fresh() -> None:
            try:
                self.not_a_half_document(doc_type)
                self._before_new = {int(f["hwnd"]) for f in self._editing()}   # 按之前就在编辑中的都是人的，压在后面的也登记上
                if self._before_new - self.users and not self.front_only:
                    self.users |= self._before_new
                    self.user_form_kept = True
                    self._tell()
            finally:
                self._first_sent = False   # 上面这几下读也会记它

        self.my_form, self._first_sent, self._before_new = 0, False, set()
        self._tell()
        try:
            self.act([{"do": "command", "cmd": self.recipe.commands["new"]}, {"do": "wait", "ms": 300}], guard=fresh)
        finally:
            self.mine = self._first_sent

    def _tell(self) -> None:
        """两边的窗口变了，告诉宿主落盘。写不进去只记日志，不打断录单。"""
        try:
            self.on_user_form()
        except Exception as error:  # noqa: BLE001
            log.warning("operator · forms not written down: %s", str(error)[:200])

    def sync_forms(self) -> set:
        """拿记着的窗口跟此刻真在编辑中的对一遍：不在编辑中了的（存好、取消、关了）划掉，落盘。回此刻在编辑中的句柄；读不到就抛。"""
        now = {int(f["hwnd"]) for f in self._editing()}
        if self.front_only:   # 看不见后面的，不拿它划掉谁
            return now
        if (self.users or self.mine and self.my_form) and any(w.get("owned") for w in self._dialogs()):   # 弹出的框还没答：「保存」这会儿是灰的，不等于处理完了，人的、自己的都一样
            return now | self.users | ({self.my_form} if self.mine and self.my_form else set())
        before = (set(self.users), self.my_form, self.mine, self.user_form_kept)
        self.users &= now
        if self.mine and self.my_form and self.my_form not in now:
            self.mine, self.my_form = False, 0
        self.user_form_kept = bool(self.users) or self.users_unseen
        if before != (self.users, self.my_form, self.mine, self.user_form_kept):
            self._tell()
        return now

    def _note_number(self) -> None:
        """记下自己那张此刻的单号格。等锁、无响应停下的，那时读不出画面，靠它认：单号变了的不是这一张。"""
        try:
            at = self.presence.now() if hasattr(self.presence, "now") else None   # 先取时刻再读：读的那一下有人动也算动过
            self.my_number, self.my_number_at = self.docnum_text(), at
        except Exception as error:  # noqa: BLE001
            log.info("operator · own number not noted: %s", str(error)[:200])

    def number_kept(self) -> str:
        """前台这张的单号格跟自己那张最后记下的比：``same`` / ``changed`` / ``unsure``（当时还没占号，现在有号了）；没记过回空串。
        当时还没占号、这之后没人碰过这个 Express：锁放开时 Express 自己接着落的单头，是自己那张（D-285）。碰过的照旧说不准：人收了它、又照
        同一张票自己录的，画面上一样。"""
        if not self.my_number:
            return ""
        now, unnumbered = self.docnum_text(), not re.search(r"\d", self.my_number) or "NEW" in self.my_number.upper()
        if now == self.my_number:
            return "same"
        if not unnumbered:
            return "changed"
        alone = bool(re.search(r"\d", now)) and self.my_number_at is not None and self.presence.untouched_since(self.my_number_at)
        if alone:
            log.info("operator · own document got its number while nobody touched Express · %s", now)
        return "same" if alone else "unsure"

    def _front_form(self) -> int:
        return next((int(f["hwnd"]) for f in self._editing() if f.get("active")), 0)

    def _note_my_form(self) -> None:
        """记下 CC 自己那张开在哪个窗口，当场告诉宿主落盘（CC 被结束后凭它认）。按「新建」之后新冒出来的那一个才是，不是此刻在前台的就算：等着
        的那会儿人可能点回了自己的窗口。自己的不在前台就停下，不往人的单里打字。"""
        try:
            new = [f for f in self._editing() if int(f["hwnd"]) not in self._before_new]
        except Crash:
            raise
        except Exception as error:  # noqa: BLE001 — 记不下来就按不知道处理
            log.info("operator · own form not noted: %s", str(error)[:200])
            return
        if self.front_only or not new and not self._before_new:   # 逐个读不了；或「保存」这会儿读到是灰的
            return
        self.my_form = next((int(f["hwnd"]) for f in new if f.get("active")), int(new[0]["hwnd"]) if new else 0)
        self.held_form = self.my_form or self.held_form
        self.users.discard(self.my_form)   # 人以前在这个窗口录过、已经处理完的
        self._tell()
        if self._front_is_mine():
            self._note_number()
        else:
            if not self._front_form():   # 前台是人在看的窗口、没在录：把自己的换回来；换不成就停这一张，自己那张照自己的收
                self._bring_mine_forward()
                if self._front_is_mine():
                    return
                raise NeedHuman(LEFT_OPEN, "another window is in front of the document just opened")
            self._users_form()
            self.waits_user, self.blocker = True, self._front_form()
            raise NeedHuman(LEFT_OPEN, "the user went back to their own document in this Express: nothing was typed")

    def mine_behind(self) -> bool:
        """CC 自己那张还在编辑中、却不在前台（被别的窗口盖住）。不知道是哪个窗口的：前台不在编辑、后面有在编辑又没认出是人的，也当是它。
        读不出来的当是，不冒险说收干净了。"""
        if not self.mine:
            return False
        try:
            forms = self._editing()
        except Crash:
            return False
        except Exception as error:  # noqa: BLE001
            return "no Express window" not in str(error)
        if self.front_only:
            return False
        if self.my_form:
            return any(int(f["hwnd"]) == self.my_form and not f.get("active") for f in forms)
        return not any(f.get("active") for f in forms) and any(int(f["hwnd"]) not in self.users for f in forms)

    def _front_is_mine(self) -> bool:
        """前台编辑中的是 CC 自己那个窗口。不知道是哪个窗口的当是（由调用方先认过）。"""
        look = self._look()
        if self.front_only:
            return True
        front = int(look.get("front") or 0) or next((int(f["hwnd"]) for f in look.get("forms") or [] if f.get("active")), 0)
        return front not in self.users and (not self.my_form or front == self.my_form)

    def _users_form(self) -> None:
        """前台编辑中的是人录到一半的单：记住这个 Express 不能退出，当场告诉宿主落盘。"""
        self.user_form_kept = True
        try:
            front = self._front_form()
            if front and not self.front_only:
                self.users.add(front)
            elif self.front_only:
                self.users_unseen = True
        except Exception as error:  # noqa: BLE001 — 句柄记不下来，至少记着有
            log.info("operator · the user's form not noted: %s", str(error)[:200])
        self._tell()
        try:
            title = self._fg_title()
        except Exception as error:  # noqa: BLE001 — 只是记一笔
            title = f"unread: {error}"
        self._event("user_form_kept", title=title[:120])

    def _front_numbered(self) -> bool:
        """前台那张已经占了单号（单头落了账）吗。认不出是哪种窗口、读不到单号格的当是。"""
        found = _FORM_TITLE.search(self._fg_title())
        if not found or found.group(1) not in self.recipe.data["forms"]:
            return True
        label = self.recipe.form(found.group(1)).docnum_label
        number = next((str(f.get("text") or "") for f in self.act([{"do": "fields"}], windows=False)["results"][0]["fields"] if f["label"] == label), None)
        return number is None or bool(re.search(r"\d", number)) and "NEW" not in number.upper()

    def users_form_open(self) -> Optional[bool]:
        """这个 Express 里还有没有停在编辑中、又不是 CC 自己的单据窗口：有就是人的，不退出。读不出来回 ``None``：不退出，过后再看。"""
        try:
            found = {int(f["hwnd"]) for f in self._editing()} - ({self.my_form} if self.mine else set())
            if (self.users or self.user_form_kept) and any(w.get("owned") for w in self._dialogs()):   # 他按了保存、弹出的框还没答：窗口读到的可能已不在编辑中
                return True
            for _again in range(2):   # 只看得到前台的多半是一时的：退出之前再逐个看看
                if self.front_only:
                    self.sleep(1)
                    found = {int(f["hwnd"]) for f in self._editing()} - ({self.my_form} if self.mine else set())
            if self.front_only:
                return self.users_unseen or bool(self.users) or bool(found) and not self.mine
            self.users |= found   # 调用时自己的已收干净，或认得是哪个窗口：剩下的都是人的
            return bool(found) or self.users_unseen
        except Crash:   # 没了的没有可留的；弹着读写错的框、窗口还在、又早记着里头有人的单：照旧留着
            return bool(self.windows) and bool(self.users or self.user_form_kept)
        except Exception as error:  # noqa: BLE001 — 读不到就不冒险退出；窗口已经没了的没有可留的
            if "no Express window" in str(error):
                return False
            log.warning("operator · open forms could not be read: %s", str(error)[:200])
            return None

    def _close_forms(self, fg: str) -> None:
        """关掉开着的单据窗口（前台标题带「[单据名]」的，即子窗口最大化时），最多 6 个。停在编辑中的不关、也不再往下关：那是人录到一半的
        （本批自己的都已存好或收拾干净）。以前靠关的时候弹不弹 1312（未存）来认，单头已落账的 Express 不弹：第一行没录完的内容丢、留一张
        空单头；录完一行的直接存成真单，凭证、库存、客户余额都动（D-283，12-31 原生对照）。

        只填了单头的（还没占单号）：新单据窗口开在它上面（12-20）。单头已落账的：它锁着自己的记录，不在这个 Express 里接着录，停下请人先处理。"""
        for _ in range(6):
            over = "[" not in fg and any(w.get("owned") for w in self.windows)   # 单上开着选物料、选对方的列表：前台是列表，标题里没有单据名（12-31 真机）
            if "[" not in fg and not over:
                break
            if self._front_users():
                numbered = self._front_numbered()
                self._users_form()
                if numbered:
                    self._hands_off = self.waits_user = True
                    self.blocker = self._front_form()
                    raise NeedHuman(LEFT_OPEN, "an unsaved document of the user is open in this Express: left as it is")
                break
            if over:
                break
            self.act([{"do": "close_form"}, {"do": "wait", "ms": 1200}])
            if any("1312" in w.get("title", "") for w in self.windows):   # 看的时候没在编辑、关的时候却问要不要丢：照样留着
                self.act([{"do": "dialog_button", "text": "ยกเลิก"}, {"do": "wait", "ms": 1000}])
                self.users_unseen = True   # 逐个窗口也读不出它在编辑中
                self._users_form()
                break
            fg = (self.act([{"do": "wait", "ms": 100}]).get("fg") or {}).get("title", "")

    @staticmethod
    def _other_form(form: Form, title: str) -> bool:
        """前台开着的是别的单种的单据窗口（标题里的单种 ``_FORM_TITLE`` 不是这一种）。认不出单种的标题回 False（照旧往下走）。"""
        found = _FORM_TITLE.search(str(title or ""))
        return bool(found) and found.group(1) != form.doc_type and not Engine._is_form(form, title)

    def _wrong_choice(self, form: Form, choice: str) -> None:
        """子菜单里选的那一项（记住的或按付款方式定的）开出的是别的单种窗口：关掉它，这一批不再选它、不再当候选，只停这一张
        （原因 ``menu_choice``，候选里没有它）。站点记住的值不在候选里就当没记、重问（``menu_choice.stopped_at`` 之后各产品的
        ``menu_item``），用户答了覆盖那条记忆、这张接着录；不交 AI（12-19 真机：交 AI 也判不了，整段诊断原样给了用户）。"""
        wrong = self._menu_wrong.setdefault(form.doc_type, [])
        if choice not in wrong:
            wrong.append(choice)
        self._event("menu_wrong_form", doc_type=form.doc_type, choice=choice, title=self._fg_title()[:120])
        self._close_wrong()
        self.form_open, self._form_choice = None, ""
        left = [o for o in self._menu_options.get(form.doc_type, []) if o not in wrong]
        self._menu_options[form.doc_type] = left
        raise MenuChoice(form.doc_type, left)

    def _close_wrong(self) -> None:
        """只关本批刚按菜单开出的那一个窗口（前台的子窗口：刚开、浏览态、没有未存内容），一次 Ctrl+F4。关时弹 1312（未存）：前台不是
        我们以为的那个窗口，什么都不点（不丢谁的内容），这张停下、放弃收尾也不碰 Express，原样交人。"""
        editing = self._front_users()
        if not editing:
            self.act([{"do": "close_form"}, {"do": "wait", "ms": 1200}])
        if editing or any("1312" in w.get("title", "") for w in self.windows):
            self._hands_off = True
            self._event("menu_wrong_form_unsaved", title=self._fg_title()[:120])
            raise NeedHuman(LEFT_OPEN, "closing the form a submenu choice opened asked to discard unsaved work: left as it is")

    def _dialogs_after(self, where: str, expect_text: str, expect: Dict) -> None:
        """一个动作做完、下一个动作之前查一次模态框（同 ``step``）：认得出的按配方处理、拦单抛 ``Blocked``、锁框 / 无响应等，
        认不出的交接手。"""
        try:
            self.act([{"do": "wait", "ms": 0}])
            self._auto_dialogs()
        except Unexpected as e:
            self._recover(where, str(e), expect_text, expect)

    def _send_menu(self, form: Form, path: List[str]) -> str:
        reply = self.act([{"do": "menu", "path": path, "name": form.name}, {"do": "wait", "ms": self.recipe.form_open_ms}])
        return (reply.get("fg") or {}).get("title", "")

    def _open_menu(self, form: Form, path: List[str]) -> Tuple[str, str]:
        """发菜单。回 (前台标题, 子菜单里选的那一项；没选为空)。"""
        try:
            return self._send_menu(form, path), ""
        except MenuAmbiguous as ambiguous:
            return self._choose(form, ambiguous)

    def _choose(self, form: Form, ambiguous: MenuAmbiguous) -> Tuple[str, str]:
        """子菜单里有几个命令：用站点记住的菜单文字，或按单据的付款方式选唯一一项（``menu.pick``）；定不下来抛 ``MenuChoice``
        （只停这一张、不调 AI）。选中的不写进本机记忆（业务选择由站点记）。"""
        wrong = self._menu_wrong.get(form.doc_type, [])
        options = [o for o in ambiguous.options if o not in wrong]  # 这一批里开错过窗口的不再选、不再当候选
        self._menu_options[form.doc_type] = options
        choice = M.pick(options, *self._menu_hint_now())
        self._event("menu_choice", options=options[:8], choice=choice)
        if not choice:
            raise MenuChoice(form.doc_type, options)
        return self._send_menu(form, list(ambiguous.path) + [choice]), choice

    def _menu_takeover(self, form: Form, error: str, opened: Callable[[], bool]) -> Tuple[str, str]:
        """菜单对不上：交 AI 接手（它用 ``express_menu`` 读菜单、按文字选）。开对了窗口就把 AI 用的路径记进本机（同一本账套
        这种单下次直接用，不再调 AI）；AI 走到多命令子菜单时同固定流程按选择定；AI 也定不了照 ``_recover`` 转人工。"""
        self._ai_menu_path = None
        if self.user_form_kept and self._front_editing():   # 前台是人录到一半的单：不把键盘交出去
            raise NeedHuman("unknown_screen", f"menu: {error}")
        tree = self.menu_summary()
        problem = (f"menu: {error}\n这家公司的 Express 菜单（▸ 是子菜单）：\n{tree or '(读不到)'}\n"
                   f"用 express_menu 工具按菜单文字或编号打开「{form.title}」这种单据的窗口（名字可能不同，按意思找）；"
                   f"不要按 Alt 和数字。")
        expect_text = f"已打开「{form.title}」单据窗口，处于浏览状态，没有弹窗。"
        try:
            self._recover("form_menu", problem, expect_text, {"form": form.doc_type},
                          reverify=lambda: bool(self._wait_for(opened, MENU_VERIFY_S)))
        except MenuAmbiguous as ambiguous:
            title, choice = self._choose(form, ambiguous)
            if self.menus and self._is_form(form, title or self._fg_title()):
                self.menus.put(form.doc_type, list(ambiguous.path), "")
            return title, choice
        title = self._fg_title()
        if self.menus and self._ai_menu_path:
            self.menus.put(form.doc_type, self._ai_menu_path, title[:120])
            self._event("menu_learned", path=self._ai_menu_path)
        return title, ""

    def _value_seen(self, label: str, value: str, seen: str) -> bool:
        if self.form.values.get(label) == "vat_mode":
            return seen.strip().startswith(value)
        if self.form.values.get(label) == "department":
            # 部门格读回可能带着名称（选完对方后码右边显示名称）：比第一段
            return bool(seen.split()) and same(value, seen.split()[0])
        if label in self.form.header.get("dates", []):
            return re.sub(r"\D", "", seen) == self.draft.date.replace("-", "")
        if self.form.values.get(label) == "ref":
            return same_number(value, seen)
        return same(value, seen)

    def walk_header(self, header_text: str) -> None:
        """表头：每按一次回车读焦点落在哪一格（句柄 → 标签），要填的格先全选再打、打完读回核对，走到 stop_after 为止。"""
        d = self.draft
        values = {label: {"date": d.date_be, "party": d.party_code, "ref": d.ref_no,
                          "vat_mode": d.vat_mode, "department": d.department,
                          "credit": d.credit_days}[key] for label, key in self.form.values.items()}
        hdr, filled = {"stage": "header"}, set()
        self._stage = "header"
        for _ in range(30):
            st = self.state()
            self._auto_dialogs()
            focus = st.get("focus") or {}
            if focus.get("hwnd") not in self.labels:
                self.labels.update({h: f["label"] for h, f in self.field_map().items()})
            label = self.labels.get(focus.get("hwnd"), "")
            if not label:
                self._recover("header", f"focus not on a header field ({focus.get('cls')})", header_text, hdr)
                return
            self._header_label = label
            self._layer("win32")
            value = values.get(label)
            if label == self.form.docnum_label and d.docnum:
                self._fill_docnum(label, header_text, hdr)
            if value:
                # 下拉框（价格类型）只打首字选项，不按 Home / End（会跳到第一 / 最后一项）
                select = [] if focus.get("cls") == "ComboBox" else [{"do": "keys", "text": "{HOME}+{END}"}]
                self.step(f"header.{label}", select + [{"do": "type", "text": value}, {"do": "wait", "ms": 200}],
                          header_text, hdr)
                layer, seen = self.seen(self.state())
                if layer == "none":
                    self._layer("unreadable")
                    self._unread += 1
                elif self._value_seen(label, value, seen):
                    self._layer(layer)
                else:
                    self._recover(f"header.{label}", f"'{label}' is '{seen.strip()[:40]}', want '{value}'", header_text, hdr,
                                  reverify=(lambda: not self._wrong_numbers()) if self.form.values.get(label) == "ref" else None)
            elif self.form.values.get(label) == "department" and d.department_none:
                # 「不记部门」：Express 新建时按单据簿默认预填了部门，主动清空（实录：清空回车不弹框，保存后为空、不回填）
                self.step(f"header.{label}", [{"do": "keys", "text": "{HOME}+{END}{DEL}"}, {"do": "wait", "ms": 200}],
                          header_text, hdr)
                # 要的就是空：读到空即清掉了，不算「没读到」（D-37：原来每张都因此去看一次图，AI 接不上就停下）。整屏读不到字的，
                # 日期、对方那几格会记没读到，照旧看图；只有这一格没清掉又读成空的，存后读账套比部门会拦下
                _layer, seen = self.seen(self.state())
                if not seen.strip():
                    self._layer("win32")
                else:
                    self._recover(f"header.{label}", f"'{label}' is '{seen.strip()[:40]}', want empty", header_text, hdr)
            self.step(f"header.{label}", [{"do": "keys", "text": "{ENTER}"},
                                          {"do": "wait", "ms": self.form.header.get("wait_ms", 350)}], header_text, hdr)
            if value:
                filled.add(self.form.values[label])
            if label == self.form.stop_after:
                if d.due and "credit" not in filled:  # 光标没经过账期格：不能带着对方档的账期存下去
                    self._recover("header.credit", "the credit days cell was not reached", header_text, hdr)
                self._check_numbers()
                self._fill_footer(header_text)
                return
        self._recover("header", "30 Enters did not reach the last header field", header_text, hdr)

    def _number_used(self, docnum: str) -> bool:
        """这个销项单号账套里有没有了（作废的也算，号用过就是用过）；读不了当没有，Express 自己会提示。"""
        from .precheck import _rows_with

        try:
            return bool(_rows_with(self.book, "ARTRN", "DOCNUM", [docnum]))
        except Exception:  # noqa: BLE001
            return False

    def _fill_docnum(self, label: str, header_text: str, hdr: Dict) -> None:
        """单号格填票面号（只有销售、``Draft.docnum`` 有值时）。这一格新建时只有单据簿的前缀，会计在前缀后面接着打号；先照这样打，
        读回不对再整格重打。开的是别的单据簿（前缀不同）就不打，由 Express 往下编。

        前缀是锁着的：``{HOME}`` 光标就在前缀后面，不能再右移（12-23 真机 D-28：右移两格后打成「IV  6912999」，离开这一格时
        Express 把空格补成 0，录成 IV006912999，税表上的票号也跟着错）。读回按原样比、不忽略中间的空格。"""
        d = self.draft
        _layer, seen = self.seen(self.state())
        if self._number_used(d.docnum):  # 同一批里重录（Express 崩过、作废过）不再经过开工前那一查
            self._event("docnum_left_to_express", used=d.docnum)
            d.docnum = ""
            return
        if seen.strip() and seen.strip() != d.docnum[:2]:
            self._event("docnum_left_to_express", seen=seen.strip()[:20])
            d.docnum = ""
            return
        layer = "none"
        for keys, text in (("{HOME}{DEL 12}", d.docnum[2:]), ("{HOME}+{END}", d.docnum)):
            self.step(f"header.{label}", [{"do": "keys", "text": keys}, {"do": "type", "text": text}, {"do": "wait", "ms": 200}],
                      header_text, hdr)
            layer, seen = self.seen(self.state())
            if layer == "none":
                self._layer("unreadable")
                self._unread += 1
                return
            if same_number(d.docnum, seen):
                self._layer(layer)
                self._event("docnum_typed", docnum=d.docnum)
                return
        self._number_stop(f"{label}: {seen.strip()[:40]} ≠ {d.docnum}")

    def _number_stop(self, problem: str) -> None:
        """号码写不进原样：停下交人，不交 AI。人在 Express 里动过的如实说是被打断（同 :meth:`_recover`），对话里给「继续 / 停止」。"""
        if getattr(self, "_touched", False):
            self._event("interrupted", where=self._stage, problem=problem[:200])
            raise Interrupted(str(self._stage or ""), problem)
        raise NeedHuman("unknown_screen", problem)

    def _wrong_numbers(self) -> List[str]:
        """画面上的号码格（票面号当单号时的单号格、对方单号格）哪几个不是原样那个号：``["格名: 画面上的 ≠ 要的"]``。
        整屏一个字都读不出的（那种画面由截图与存后读回把关）不下结论；别的格读得到、只有它是空的，算不对。"""
        d = self.draft
        want = {label: d.ref_no for label, key in self.form.values.items() if key == "ref" and d.ref_no}
        if d.docnum:
            want[self.form.docnum_label] = d.docnum
        cells = list(self.field_map().values()) if want else []
        if not any(str(f.get("text") or "").strip() for f in cells):
            return []
        shown = {f["label"]: str(f.get("text") or "") for f in cells if f["label"] in want}
        return [f"{label}: {shown.get(label, '').strip()[:40]} ≠ {number}" for label, number in want.items()
                if not same_number(number, shown.get(label, ""))]

    def _check_numbers(self) -> None:
        """号码必须原样进账套（主会话 12-23）：离开一格时 Express 会自己改（补 0）、别的电脑先用了同一个号时会换号。进明细占号之前、
        按「保存」之前各看一眼，不是原样就停下交人，不存一张号码不对的单再报不符。读得慢就多读几次。"""
        if not self._wait_for(lambda: not self._wrong_numbers(), NUMBER_WAIT_S):
            self._number_stop(" · ".join(self._wrong_numbers()))

    def _fill_footer(self, header_text: str) -> None:
        """单头底部要填的格（凑整的单头折扣、供应商档上是 0 的税率）：表头走完再回车依次是 单头折扣 → 定金单 → 税率 → 税额，
        一进明细税率格就变灰，所以在进明细之前填（12-22 原生记录 RR0000668 / RR0000670）。没有要填的什么都不按。

        对方档上设了默认折扣的（APMAS / ARMAS 的 DISC，真账套里有一百多家客户这样设），单头折扣格可能已经带着数：单据上没有就清空，
        不然录到存盘前合计才对不上、作废占号。"""
        d, hdr = self.draft, {"stage": "header"}
        wanted = {label: getattr(d, key) for label, key in (self.form.spec.get("footer") or {}).items() if getattr(d, key)}
        missing = [key for key in ("head_disc", "tax_rate") if getattr(d, key) and key not in (self.form.spec.get("footer") or {}).values()]
        if missing:
            self._recover("header.footer", f"this form has no cell for {', '.join(missing)}", header_text, hdr)
            return
        clear = "" if d.head_disc else next((
            f["label"] for f in self.field_map().values() if (self.form.spec.get("footer") or {}).get(f["label"]) == "head_disc"
            and re.search(r"[1-9]", str(f.get("text") or ""))), "")
        if clear:
            self._event("party_discount_cleared")
            wanted[clear] = ""
        if wanted:  # Express 慢：等光标离开价格类型格再往下走，多按一下回车就走过头了
            self._moved_from(next((f["rect"] for f in self.field_map().values() if f["label"] == self.form.stop_after), None))
        shown = {f["label"] for f in self.field_map().values()} if wanted else set()
        if set(wanted) - shown:  # 这本账套的表单没有要填的格：别按回车去找（走过头就进明细、占号）
            self._recover("header.footer", f"this form shows no cell for {', '.join(sorted(set(wanted) - shown))}", header_text, hdr)
            return
        if self.recipe.field_click:
            order = list(self.form.spec.get("footer") or {})   # 照表单上的先后点：中途退回按回车时，剩下的格都还在光标后面
            for label in sorted(wanted, key=order.index):
                hwnd = next(h for h, f in self.field_map().items() if f["label"] == label)
                if not self._click_field(label, hwnd, header_text, hdr):
                    break   # 没落过去：剩下的照旧按回车走
                self._fill_foot_cell(label, wanted.pop(label), header_text, hdr)
                if not wanted and (self.form.spec.get("footer") or {}).get(label) == "head_disc":
                    # 从折扣格直接点明细，光标过不去（12-24 真机 3 次 3 次）：先回车到旁边的定金单格，这一下 Express 不补 Tab
                    before = self._cell().get("rect")
                    self.step(f"header.{label}", [{"do": "keys", "text": "{ENTER}"},
                                                  {"do": "wait", "ms": self.form.header.get("wait_ms", 350)}], header_text, hdr)
                    self._moved_from(before)
        for _ in range(8):
            if not wanted:
                return
            st = self.state()
            focus = st.get("focus") or {}
            fields = self.field_map()
            if focus.get("hwnd") not in fields:
                break  # 光标已离开单头各格（进了明细，或在弹窗上）：不再按回车
            label = fields[focus["hwnd"]]["label"]
            self._fill_foot_cell(label, wanted.pop(label, None), header_text, hdr)
            self.step(f"header.{label or 'footer'}", [{"do": "keys", "text": "{ENTER}"},
                                                      {"do": "wait", "ms": self.form.header.get("wait_ms", 350)}], header_text, hdr)
            self._moved_from(focus.get("rect"))
        self._recover("header.footer", f"the cursor did not reach {', '.join(wanted)}", header_text, hdr)

    def _click_field(self, label: str, hwnd: int, header_text: str, hdr: Dict) -> bool:
        """光标直接落到底部合计区的这一格（D-98）。在合计区按回车 / Tab 走位时 Express 会补发真键盘的 Tab，落到人正在用的窗口；投点击不会。
        格子不收、光标没落过去回假。"""
        try:
            self.act([{"do": "field_click", "hwnd": hwnd}, {"do": "wait", "ms": 200}])
        except Unexpected as refused:
            self._event("field_click", label=label, ok=False, error=str(refused)[:120])
            return False
        self._dialogs_after(f"header.{label}", header_text, hdr)   # 离开上一格时 Express 可能弹框：同按回车走过去时一样处理
        self._foot_cell = hwnd
        landed = self._settled_on(lambda: (self.state().get("focus") or {}).get("hwnd") == hwnd)
        self._event("field_click", label=label, ok=landed)
        return landed

    def _settled_on(self, check: Callable[[], Any]) -> bool:
        """点出去以后等光标到位。没到就先等 Express 恢复、把排着的点击处理完再看一眼：点击还排着就去按回车，回车会跟在点击后面走过头。"""
        if self._wait_for(check, UNIT_WAIT_S):
            return True
        self._wait_blocked(hung=True)
        self.act([{"do": "wait", "ms": 1000}])
        return bool(check())

    def _fill_foot_cell(self, label: str, value: Optional[str], header_text: str, hdr: Dict) -> None:
        """光标已在这一格：``value`` 空串 = 清掉、``None`` = 不动，填完读回核对。"""
        if value is None:
            return
        keys = [{"do": "keys", "text": "{HOME}+{END}" if value else "{HOME}+{END}{DEL}"}] + ([{"do": "type", "text": value}] if value else [])
        self.step(f"header.{label}", keys + [{"do": "wait", "ms": 200}], header_text, hdr)
        seen = self.seen(self.state())[1]
        if (not same(value, seen)) if value else re.search(r"[1-9]", seen):
            self._recover(f"header.{label}", f"'{label}' is '{seen.strip()[:40]}', want '{value or 'empty'}'", header_text, hdr)

    def _cell(self) -> Dict:
        st = self.state()
        self._auto_dialogs()
        return st.get("focus") or {}

    def _into_lines(self, where: str, text: str) -> None:
        """从单头点进明细第一格。刚在底部合计区点着填过格的（``_foot_cell``），要看到光标真的离开了单头才往下：12-24 真机，填完单头折扣
        直接点明细，光标还在折扣格，物料码就打进去了。没离开就按一下回车到旁边一格再点；还不行停下，什么都不打。"""
        foot, self._foot_cell = self._foot_cell, 0
        cells = self.field_map() if foot else {}   # 点之前就有的格都是单头的；明细的格点进去才新开，之后也会出现在这份清单里

        def in_lines() -> bool:
            cell = self._cell()   # 换格那一瞬焦点可能落在整张表上：只认输入格
            return cell.get("cls") == "Edit" and bool(cell.get("hwnd")) and cell["hwnd"] not in cells

        for way in ("click", "enter"):
            if way == "enter":
                self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 350}], text, {"stage": "line"})
            self.step(where, [{"do": "grid_click", "offset": self.form.spec["grid_offset"]}, {"do": "wait", "ms": 400}], text, {"stage": "line"})
            if not foot or self._line_recovered:
                return
            left = self._settled_on(in_lines)
            self._event("into_lines", way=way, ok=left)
            if left:
                return
        self._recover(where, "the cursor stayed in the totals", text, {"stage": "line"})

    def _onto_item_column(self, where: str, text: str, x: Optional[int]) -> None:
        """每行录品码前焦点要在品码栏（``x`` 落在品码栏里：第 1 行是点进明细的屏幕横坐标，之后是第 1 行品码格左边 + 1）。
        账套设了「允许插入明细行」（ISINFO.INSERTIT = Y）时最左多一栏可编辑的行号，新行的焦点停在那里（11-19 测试机2：品码打进
        行号栏只剩 3 个字，S 盘 760 本里 206 本这样设）：焦点格整个在 ``x`` 左边就按回车往右走，最多 3 次。没有这一栏的账套焦点
        本来就在品码格，什么都不多做。"""
        if x is None:
            return
        for _ in range(3):
            rect = self._cell().get("rect") or []
            if len(rect) < 4 or rect[2] > x:
                return
            self._event("line_number_column", where=where)
            self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 300}], text, {"stage": "line"})

    def _note_cell(self, cell: str, want: str, focus: Dict) -> None:
        """逐格记录（只留在本机批次文件，转人工时写进 ``issues``）：哪一行哪一格、要打的、读到的、格子在屏幕上的左右边。"""
        rect = focus.get("rect") or [0, 0, 0, 0]
        cells = self.rec.setdefault("cells", [])
        cells.append({"cell": cell, "want": str(want)[:40], "seen": str(focus.get("text") or "").strip()[:40],
                      "x": [rect[0], rect[2]]})
        del cells[:-CELLS_MAX]

    def _keep_cells(self) -> None:
        """没录成的单把逐格记录留进 ``issues``（随批次文件落盘），日志记停在哪一格与各格位置（日志不写格子里的字）。"""
        cells = self.rec.pop("cells", None) or []
        if not cells or self.rec.get("outcome") == "saved":
            return
        at = self.where()
        self.rec.setdefault("issues", []).append({"kind": "cells", "at": at, "cells": cells})
        log.info(f"operator cells · batch={self.batch_id or '-'} · doc={self.rec.get('doc_id') or '-'} · stopped at {at} · "
                 + " ".join(f"{c['cell']}@{c['x'][0]}-{c['x'][1]}{'' if c['seen'] else ':blank'}" for c in cells[-8:]))

    def _is_name_cell(self, line, seen: str) -> bool:
        """品码回车后停的这一格是不是品名格：格里带出的就是这个品码的主档品名，或者是一段放不进仓码栏的字。像仓码的不是；空的
        只有这本账套设了品名可改才是（主档品名空着的物料，12-22）。"""
        text = seen.strip()
        if _norm(text) in {_norm(code) for code in self._warehouses}:
            return False
        if self._name_editable or not text:
            return bool(self._name_editable)
        name = _norm(self._names.get(line.item_code, ""))
        shown = _norm(text)
        return bool(name and shown == name) or len(text) > LOCCOD_MAX

    def _past_name_column(self, where: str, text: str, line, item_x: int) -> None:
        """有的账套录单时品名可以改：品码回车先停在品名格、再回车才到仓格（12-20 测试机 1 NLTTEST 赊销 STOCK-CP-IV；69EXP\\TEST
        不停）。原来不认这一格：仓码打进品名、数量打进仓格，Express 拿数量当仓码去查、弹查找框，整张作废占号。停在品名格就再按一下
        回车；库存行品名不改，非库存行填票面品名（12-22，同直写）。最多一格。"""
        focus = self._cell()
        deadline = self.clock() + UNIT_WAIT_S
        # Express 慢：焦点还停在品码格，格里的字是品码不是品名，先等它走开再认（认错多按一次回车，后面整行错位）
        while (focus.get("rect") or [item_x + 9])[0] <= item_x + 8 and self.clock() < deadline:
            self.act([{"do": "wait", "ms": SLOW_STEP_MS}], windows=False)
            focus = self._cell()
        self._note_cell(f"{where}.after_item", "", focus)
        if (focus.get("rect") or [item_x + 9])[0] <= item_x + 8:
            self._line_cell = "item"
            raise Unexpected("the cursor did not leave the item cell")
        if self._is_name_cell(line, str(focus.get("text") or "")):
            self._line_cell = "name"
            self._event("name_column", where=where)
            if line.name and _norm(line.name) != _norm(str(focus.get("text") or "")):
                self._type_cell(f"{where}.name", line.name, text)
                if self._line_recovered:
                    return
            self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 400}], text, {"stage": "line"})
        self._line_cell = "loc"

    def _past_name_or_recover(self, where: str, text: str, line, item_x: int) -> None:
        try:
            self._past_name_column(where, text, line, item_x)
        except Unexpected as error:
            self._recover(where, str(error), text, {"stage": "line"})

    def _item_keys(self, code: str) -> str:
        """品码格里实际敲的字：账套设了物料编码格式（ISINFO.STPICT）时不敲格式里的分隔符（``book.keys_for_picture``）。采购、销售各种
        单的明细都走这里；读回仍按完整编码核。账套读不到格式（假账套、旧替身）照原样敲。"""
        picture = getattr(self.book, "picture", None)
        keys = B.keys_for_picture(code, picture("STPICT")) if callable(picture) else code
        if keys != code:
            self._event("item_picture", keys=len(keys), code=len(code))
        return keys

    def _type_cell(self, where: str, value: str, line_text: str, keys: Optional[str] = None) -> None:
        """``keys``：实际敲进去的字与要核对的值不同时给（带格式的品码）；不给就敲 ``value``。"""
        self._line_cell = where.rsplit(".", 1)[-1]
        self.step(where, [{"do": "keys", "text": "{HOME}+{END}"}, {"do": "type", "text": value if keys is None else keys},
                          {"do": "wait", "ms": 200}], line_text, {"stage": "line"})
        st = self.state()
        self._auto_dialogs()
        layer, seen = self.seen(st)
        self._note_cell(where, value, st.get("focus") or {})
        if layer == "none":
            self._layer("unreadable")
            self._unread += 1
        elif same(value, seen):
            self._layer(layer)
        else:
            self._recover(where, f"cell is '{seen.strip()[:40]}', want '{value}'", line_text, {"stage": "line"})

    def _settle_discount(self, where: str, disc: str, text: str) -> None:
        """单价格回车到右边的「ส่วนลด」格，每行都写成应有的值，没有就清空：Express 会把同一对方同一物料上一张的折扣自动带进来（12-22 真机
        RR2400199 / IV0000599：上一张凑整的 0.06、0.02 被带进来，行金额少几分、合计对不上，作废占号；真账套里带折扣的物料都会中）。
        没走到折扣格（表单没有这一栏）：有折扣要填就停，没有就照旧往下走。"""
        price = self._cell().get("rect") or [0, 0, 0, 0]
        self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 400}], text, {"stage": "line"})
        rect = self._moved_from(price)
        if not (len(rect) == 4 and rect[0] > price[0] + 8 and abs(rect[1] - price[1]) <= 5):
            if disc:
                self._recover(where, "no discount cell after the price", text, {"stage": "line"})
            return
        shown = str(self._cell().get("text") or "").strip()
        if disc:
            self._type_cell(f"{where}.disc", disc, text)
        elif shown and not same("0", shown):
            self._line_cell = "disc"
            self._event("carried_discount_cleared", where=where, shown=shown[:20])
            self.step(where, [{"do": "keys", "text": "{HOME}+{END}{DEL}"}, {"do": "wait", "ms": 200}], text, {"stage": "line"})
            cell = self._cell()
            self._note_cell(f"{where}.disc", "", cell)
            left = str(cell.get("text") or "").strip()
            if left and not same("0", left):  # 删不掉就写 0（原生也有记「0」的行）
                self._type_cell(f"{where}.disc", "0", text)

    def _fill_unit(self, where: str, text: str, name: str, line) -> None:
        """单位框：光标在可改的单位格 → 回车到倍数格 → 再回车到「ตกลง」钮，按它关框、光标到单价（12-22 真机包 4：引擎后台发的回车只移动
        焦点、不关框；真键盘那一下回车会直接关框，原生录单记录 IV2300010 / RR2400194——两种都认）。
        换了单位 Express 不带这件物料的系数（带的是单位表的比率，常是 0，回车不放行），所以两格都填、都读回再往下走。"""
        def is_open() -> bool:
            return any(name in self._text(w) for w in self.state().get("windows", []))

        active = False
        for cell, value in (("unit", line.unit_code), ("factor", line.factor)):
            if not same(value, self.seen(self.state())[1]):
                if not active:
                    # 要改框里的字（D-11，12-22 真机逐种试过）：Express 不在前台时，这个框认为自己没激活，打进去的单位不当成改过，按「ตกลง」
                    # 又还原、弹 13；先让它以为自己是激活的就认，之后倍数格回车会像真键盘那样直接关框
                    self.step(where, [{"do": "box_active"}, {"do": "wait", "ms": 200}], text, {"stage": "line"})
                    active = True
                    if self._line_recovered:
                        return
                self._type_cell(f"{where}.{cell}", value, text)
                if self._line_recovered:
                    return
            before = self._cell().get("rect")
            self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": 600}], text, {"stage": "line"})
            if self._line_recovered:
                return
            if cell == "unit":
                self._moved_from(before)  # Express 慢：等光标真的到了倍数格再打，免得倍数打进单位格
        self._line_cell = "qty"
        self._wait_for(lambda: self._cell().get("cls") == "Button" or not is_open(), UNIT_WAIT_S)
        if is_open():
            self.step(where, [{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 600}], text, {"stage": "line"})
            if self._line_recovered:
                return
            self._wait_for(lambda: not is_open(), UNIT_WAIT_S)
        if is_open():
            self._recover(where, f"the unit box did not take {line.unit_code} × {line.factor}", text, {"stage": "line"})

    def close_unit_dialog(self, where: str, text: str, qty_x: Optional[int] = None, line=None) -> None:
        """单位框：框里回车是跳格不是确定（试点实测），所以按框里的「ตกลง」。有的商品不弹。
        Express 慢时框会晚弹（11-01 录制机）：等到框弹出来，或光标已走到右边的单价格（这件商品不弹），最多 ``UNIT_WAIT_S``；
        不等就会把单价打进晚弹的单位框，整行错位。"""
        name = self.form.spec["unit_dialog"]
        deadline = self.clock() + UNIT_WAIT_S  # 按时钟算（Express 慢时一次读窗口就要好几秒）
        while True:
            hit = [w for w in self.windows if name in self._text(w)] or \
                  [w for w in self.state().get("windows", []) if name in self._text(w)]
            if hit:
                self._layer("win32")
                if line is not None and line.unit_code:
                    self._fill_unit(where, text, name, line)
                else:
                    self.step(where, [{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 600}], text,
                              {"stage": "line"})
                return
            rect = self._cell().get("rect") or [0, 0, 0, 0]
            if qty_x is None or rect[0] > qty_x + 8 or self.clock() >= deadline:
                return  # 光标已到单价格：这件商品不弹单位框（单位对不对由存好后的读回比）
            self.act([{"do": "wait", "ms": SLOW_STEP_MS}], windows=False)

    def enter_lines(self) -> None:
        self._stage = "line"
        self._load_line_masters()
        for index, line in enumerate(self.draft.lines, start=1):
            self._lines_done = index - 1  # 前面这几行已录完（AI 接手换段时据此写明已落的行）
            where = f"line{index}"
            text = (f"明细第 {index} 行已录完整：品码 {line.item_code}、仓 {line.loc or '默认'}、数量 {line.qty}、"
                    f"单价 {line.unit_price}{f'、折扣 {line.disc}' if line.disc else ''}；光标停在下一行（第 {index + 1} 行）的品码格，这一格是空的；没有弹窗；不要保存。")
            self._line_recovered = False
            if index == 1:
                self._grid_xy = None
                self._into_lines(where, text)
                item_x = (self._grid_xy or [None])[0]
            else:
                item_x = item_left + 1  # 第 1 行品码格的左边：之后每行焦点在它左边（行号栏）就往右走
            if self._line_recovered:   # 点进明细时交给了 AI：这一行它已录完、光标停在下一行，不再打一遍
                item_left = (self._cell().get("rect") or [0])[0]
                self._lines_done = index
                continue
            self._onto_item_column(where, text, item_x)
            if index == 1:
                self._note_number()   # 点进明细时单头已落账，单号格换成了正式号
            start = self._cell().get("rect") or [0, 0, 0, 0]
            if index == 1:
                item_left = start[0]
            enter = lambda ms: self.step(where, [{"do": "keys", "text": "{ENTER}"}, {"do": "wait", "ms": ms}],  # noqa: E731
                                         text, {"stage": "line"})
            qty_cell: Dict = {}
            ops = [lambda: self._type_cell(f"{where}.item", line.item_code, text, self._item_keys(line.item_code)), lambda: enter(1000),
                   lambda: self._past_name_or_recover(where, text, line, start[0]),
                   lambda: line.loc and self._type_cell(f"{where}.loc", line.loc, text), lambda: enter(400),
                   lambda: self._type_cell(f"{where}.qty", line.qty, text),
                   lambda: qty_cell.update(self._cell()), lambda: enter(900),
                   lambda: self.close_unit_dialog(where, text, (qty_cell.get("rect") or [None])[0], line),
                   lambda: self._type_cell(f"{where}.price", line.unit_price, text),
                   lambda: self._settle_discount(where, line.disc, text)]
            for op in ops:
                op()
                if self._line_recovered:
                    break
            if self._line_recovered:
                self._lines_done = index
                continue  # AI 接手时已把这一行录完、光标停在下一行
            # 单价之后回车走完这一行：焦点从右边的格回到品码栏（或它左边的行号栏）就是到了下一行。不看上下：明细表只显示几行，
            # 录满后 Express 滚屏，下一行反而比刚录的这行高（12-22 真机 69EXP\\TEST 12 行采购：显示 6 行，第 6 行滚到最上、第 7 行
            # 在第二格；原来要求更靠下，多按回车把空品码格按出查找框，作废占号）
            rect = self._cell().get("rect") or []
            for left in range(6, -1, -1):
                # 到了下一行的品码格就停；账套设了「允许插入明细行」时下一行先到行号栏（在品码格左边）——也停在那里，
                # 不把空行的品码格打开（打开就填满空格，存档时 Express 拿空格当品码去查、弹选择框，11-20 测试机2）
                if len(rect) == 4 and rect[2] > rect[0] and rect[0] < start[0] + 8:
                    self._layer("win32")
                    break
                if left:
                    enter(400)
                    rect = self._moved_from(rect)
            else:
                self._recover(where, "Enter did not reach the next line", text, {"stage": "line"})
            self._lines_done = index

    def _moved_from(self, before) -> List[int]:
        """按过回车之后焦点格的位置：Express 慢（滚屏、算这一行）时等它离开原来那格再读，最多 ``UNIT_WAIT_S``——没等就再按一下，会多走一格。"""
        def look() -> List[int]:  # 滚屏那一瞬焦点可能落在整张表上：只认输入格（真机各格都是 Edit）
            cell = self._cell()
            return list(cell.get("rect") or []) if cell.get("cls") == "Edit" else []

        rect = look()
        deadline = self.clock() + UNIT_WAIT_S
        while (not rect or rect == before) and self.clock() < deadline:
            self.act([{"do": "wait", "ms": SLOW_STEP_MS}], windows=False)
            self._auto_dialogs()
            rect = look()
        return rect

    def _load_line_masters(self) -> None:
        """认品名格要的两样（只读）：这张单各品码的主档品名、这本账套的仓库表。读不到就空着，只按字的长短认。"""
        self._names, self._warehouses, self._name_editable = {}, {}, None
        try:
            if hasattr(self.book, "name_editable"):
                self._name_editable = self.book.name_editable(self.draft.side)
            if hasattr(self.book, "item_names"):
                self._names = self.book.item_names({line.item_code for line in self.draft.lines})
            if hasattr(self.book, "warehouses"):
                self._warehouses = self.book.warehouses()
        except Exception as error:  # noqa: BLE001 — 主档读不到不影响照录
            log.info(f"operator line masters unread · {type(error).__name__}")

    def check_totals(self, before_text: str) -> bool:
        """保存前读底部合计（不截图）：都和草稿对上才存。「จำนวนเงิน」按含税价录时显示含税额。回「是否已看过一眼」。"""
        want = self.draft.totals()
        if self.draft.vat_included:
            want = dict(want, net=want["total"])
        if self.draft.head_disc:  # 「จำนวนเงิน」是各行合计，还没减单头折扣
            want = dict(want, net=want["net"] + Decimal(self.draft.head_disc))
        boxes: Dict[str, List[Dict]] = {}
        for f in self.field_map().values():
            if f["label"]:
                boxes.setdefault(f["label"], []).append(f)
        problems, read = [], 0
        for key, label in self.form.spec["totals"].items():
            cands = sorted(boxes.get(label, []), key=lambda f: f["rect"][0])
            seen = re.sub(r"[^\d.\-]", "", cands[-1]["text"]) if cands else ""  # 同一行有比率和金额两格时取最右的金额格
            if not re.fullmatch(r"-?(\d+\.?\d*|\.\d+)", seen):
                continue  # 空的，或只有「-」「.」（还没算出来）：当没读到，不当成错，也不抛异常把整批停下
            read += 1
            if Decimal(seen) != want[key]:
                problems.append(f"{label} {seen} != {want[key]}")
        if read and not problems:
            self._layer("win32")
            return False
        expect = {"stage": "before_save", "lines": len(self.draft.lines), "total": str(want["total"])}
        if problems:
            self._recover("before_save", "; ".join(problems), before_text, expect)
        else:
            self.checkpoint("before_save", before_text, expect)
        return True

    def run_fixed(self) -> str:
        d = self.draft
        T = d.doc_type
        self.ensure_form(T)
        header_text = (f"正在新建一张 {T} 单（单号显示 {T}**NEW**），表头对方码 {d.party_code}、日期 {d.date_be}"
                       + (f"、对方单号 {d.ref_no}" if d.ref_no else "") + "，没有弹窗。")
        self.not_a_half_document(T)
        self._press_new(T)
        self.act([{"do": "wait", "ms": 1200}])
        self._dialogs_after("new", header_text, {"stage": "header"})  # 新建之后当场查弹框（B1 E4：-330 授权等）
        # Express 慢、或人刚好在这时点了 Express（11-01 录制机：「新建」晚了一会儿才生效，只读一次就判成画面不对）：限时再读
        if self.in_edit() or self._wait_for(self.in_edit, SLOW_FORM_S):
            self._layer("win32")
        else:
            self._recover("new", "not in new-document state", header_text, {"stage": "header"})
        self._note_my_form()
        self.walk_header(header_text)
        self.enter_lines()
        self._stage = "save"
        total = d.totals()["total"]
        before_text = f"新建中的 {T} 单，明细共 {len(d.lines)} 行，含税合计 {total}，没有弹窗，还没保存。"
        looked = self.check_totals(before_text)
        self._check_numbers()
        if not looked and self._unread:
            self.checkpoint("before_save", before_text, {"stage": "before_save", "lines": len(d.lines),
                                                         "total": str(total)})
        saved_text = f"单号栏是正式单号（{T} 后面跟数字，不含 NEW），没有弹窗。"
        self._save_pressed = True  # 从这里起出的任何意外都先读账套核这张存没存（_after_save_trouble）
        try:
            self.command("save")
        except (FormLeft, AnotherCompany):
            self._save_pressed = False   # 「保存」没发出去
            raise
        self.act([{"do": "wait", "ms": self.recipe.save_wait_ms}])
        try:
            self._auto_dialogs()
        except Unexpected as e:
            self._recover("save", str(e), saved_text, {"stage": "saved", "saved": True},
                          reverify=lambda: self.saved_check(T) or None)
        unread = False
        for _ in range(8):
            docnum = self._stored(T)
            if docnum:
                self._layer("win32")
                self._event("saved", docnum=docnum)
                return docnum
            if self.recipe.commands["save"] not in self.toolbar_on() and not self.docnum_text():
                unread = True
                break  # 「保存」已灰、单号格读不到字：看一眼画面，单号留给读账套核对
            self.act([{"do": "wait", "ms": 600}], windows=False)
            self._auto_dialogs()

        def saved() -> str:
            self.act([{"do": "wait", "ms": 0}])  # 刷新弹窗清单：存档途中弹出的认得的框照常处理
            self._auto_dialogs()
            return self._stored(T)

        docnum = "" if unread else self._wait_for(saved, SLOW_SAVE_S)  # 还在存（「保存」还亮着）：多等一会儿再判
        if docnum:
            self._layer("win32")
            self._event("saved", docnum=docnum)
            return docnum
        # 画面读不出单号：读账套认这张（对方 + 日期 + 对方单号 + 含税合计，同断点续录）。CC 里没接看图（helper 是 NoHelper），
        # 原来这里只能交给看图、判不了就作废（11-01 录制机：存对了的单因单号格一时读不到字被作废，HP0000125）
        docnum = self._wait_for(self._booked, SLOW_SAVE_S)
        if docnum:
            self._layer("dbf")
            self._event("saved", docnum=docnum, by="book")
            return docnum
        self.checkpoint("after_save", saved_text, {"stage": "saved", "saved": True}, reverify=lambda: self.saved_check(T))
        return self.saved_check(T) or SAVED_UNREAD

    def not_a_half_document(self, T: str) -> None:
        """按「新建」之前：前台这个窗口的单号格已是新单（「IV**NEW**」，或赊销 / 现销刚新建的「IV」）——是用户录到一半的同一种单，
        不在它上面录、不取消，原样交人。"""
        # 单头已落账的（单号格是正式号）也算，只要还在编辑中（D-283）。自己上一张刚存完时工具栏会慢一拍，等一下再认
        if self.in_edit() and not self._wait_for(lambda: not self.in_edit(), 3):
            self._users_form()
            self._hands_off = self.waits_user = True
            self.blocker = self._front_form()
            raise NeedHuman(LEFT_OPEN, "an unsaved document of the same type was already open: left as it is")

    def abandon(self) -> List[str]:
        """放弃这张：关掉提醒框 → 编辑中就点「取消」（还没明细时 Express 问 1312 → 按「ตกลง」）→
        已有明细时「取消」会直接存档（试点实测）：读单号格确认存了 → 作废命令 → 确认框按「ตกลง」。回作废的单号。
        点进明细格时 Express 就可能已占号写下 0 行表头（12-03 MRERP03 实机 RR0000318）：取消后单号格就是它，同样过两道闸作废。

        收尾途中等人（锁屏、有人在点）照等，但不再因「停止」「一直有人在点」中断（``_settling``）：这一步就是停下后的收尾。
        收完单据窗口还在编辑中（取消不掉）、或认不出的框挡着：``held``——Express 原样留给人，不关（关了就是半截单）。"""
        voided: List[str] = []
        if self.given_up:
            self._event("abandon", ok=False, error="hands off: someone is using this Express in another company")
            self.form_open = None
            return voided
        if self._hands_off:
            # 关开错的窗口时弹了 1312：不点框、不取消、不作废，Express 原样留给人（:meth:`_close_wrong`）
            self._event("abandon", ok=False, error="hands off: closing the wrong form asked to discard unsaved work")
            self.form_open = None
            self.rec.update(held=True, recheck=True)
            return voided
        if self.form_lost:
            return self._nothing_left()
        settling, self._settling = self._settling, True
        try:
            if self._no_wait:
                if self._still_blocked():
                    # 这张就是因为等满了才停下（锁框 / Express 无响应）、Express 还挡着：不再等第二轮，原样留给人（12-04 706）
                    raise Unexpected("express still blocked (lock box or not responding)")
                # 已经不挡着了：照常收尾，读状态时 Express 忙一下（取消、存档）该等照等、该重读照重读（12-04 审查：
                # 不清掉时忙几秒读超时会被误读成「不在编辑中」，截半截单或漏作废）
                self._no_wait = False
            try:
                self._wait_blocked()  # 锁重试框不点「取消」：等另一台存完、框自己消失再收（超时就留给人，见下面的 except）
            except (Blocked, ExpressHung) as locked:
                raise Unexpected(f"record still locked: {locked.detail}") from locked
            self.check_form()
            kept = self._already_saved()
            if kept:
                payment_page.close_boxes(self)
            if not self._dialogs():
                if self.mine:
                    self._bring_mine_forward()
            elif self.mine and self.my_form and not self._front_is_mine() or not self.mine and self._front_editing():
                raise Unexpected("a box is open over the user's document")   # 他自己单上弹的框，不替他答
            self._close_dialogs()
            if self.mine and self.my_form and not self._front_is_mine() or self.mine_behind():
                # 前台不是自己那张：不按取消，也不读单号去作废（人可能刚在上面存好一张同种的单），留给人
                raise Unexpected("another document is open in front of this one")
            if not self.mine and self.in_edit():   # CC 自己的还没开、或已收干净：前台编辑中的是人的，不按取消（D-283）
                self._users_form()
                self._event("abandon", ok=True, kept="user form")
                return voided
            if self.in_edit():
                if not self.my_form and self._front_is_mine():
                    self._note_my_form()   # 重启后接管来的：先记下是哪个窗口，取消以后才说得准收没收干净
                if not self._front_is_mine():   # 别在人的单上按取消
                    raise Unexpected("another document is open in front of this one")
                self.command("cancel")
                self.act([{"do": "wait", "ms": 900}])
                if any("1312" in w.get("title", "") for w in self.windows):
                    self.act([{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 900}])
                # 有明细时「取消」就是存档：存档途中的提问（如服务品进项税口径，10-29 实机）照配方答完，存好了才能作废；
                # 拦单的、认不出的抛出去，由下面的 except 记下、留给人
                self._auto_dialogs()
                # Express 慢时存档要一会儿：等它落下再读单号（11-01 录制机：只读一次没读到就当没存，半截单 HP0000123 留成了有效单）
                self._wait_for(lambda: not self.in_edit(), SLOW_SAVE_S)
            docnum = self.saved_check(self.draft.doc_type if self.draft else self.form.doc_type)
            if self.draft is None:
                docnum = ""  # 没有草稿（探路时新建的空单）：认不出是不是这一张开录后新出的，不作废
            # 两道硬保护（10-26 实机：取消后 Express 的单号格显示的是上一张已存的单，旧逻辑据此误作废了三张好单
            # HP0000026 / IV0000022 / HS0000007）：①账套里这一张开录后才新出现的单号；②本批次开录后新建、且不是本批次
            # 已存好的单（批次给的 may_void）。任何一道对不上都不作废，转「需要你」。
            if docnum and (docnum == kept or self.rec.get("reason") == "readback_mismatch"):   # 读回对不上的也已经进账：留给人核对
                self._event("abandon_kept", docnum=docnum)   # 存过的单在改付款方式：只取消这次修改，不作废
                docnum = ""
            if docnum and not (self._ours(docnum) and self.may_void(docnum)):
                self._event("abandon_skip_void", docnum=docnum)
                if self._ours(docnum):
                    self.rec["void_refused"] = docnum
                docnum = ""
            if docnum:
                def same() -> None:
                    """人在这张录单期间动过 Express：可能翻到了别的单（或自己点了作废，弹出一样的框），画面不是这一张就不按，留给人。"""
                    if not self._touched:
                        return
                    self.act([{"do": "wait", "ms": 0}])
                    if self.docnum_text().strip() != docnum:
                        raise Unexpected("someone moved to another document before the void")

                if self._void_now(docnum, same):
                    voided.append(docnum)
                    self._report("voided", docnum=docnum)
            if self.in_edit() or self.mine_behind():
                raise Unexpected("document still in edit after cancel")
            self.mine = False
            self.my_form = 0
            self._event("abandon", ok=True)
        except (FormLeft, AnotherCompany) as left:
            if self.form_lost or self.given_up:
                return self._nothing_left()
            self._event("abandon", ok=False, error=str(left)[:200])
            self._remember_mine()
            self.form_open = None
            self.rec.update(held=True, recheck=True)
        except Exception as e:  # noqa: BLE001 — 收尾失败不掩盖原来的原因；画面状态不明，下一张从菜单重开
            self._event("abandon", ok=False, error=str(e)[:200])
            self._remember_mine()
            self.form_open = None
            # 认不出的框留在一张编辑中的单上：Express 原样留给人（退出就把单断在半截），再交来先读账套
            self.rec.update(held=True, recheck=True)
        finally:
            self._settling = settling
        return voided

    def _void_now(self, docnum: str, same: Callable[[], None]) -> bool:
        """对画面上这张发作废命令，等确认框出来、点「ตกลง」。回点了没有；真作废没有由读回账套定（:meth:`_voids_checked`）。

        Express 慢时框要过几秒到半分钟才弹，别人锁着时先弹锁框（D-310：原来只等 1 秒）：都等，同 :meth:`void_empty`。没点成的收掉自己弹的框，
        这张带单号交人、再交来先读账套；框收不掉的抛出去，照「收不干净」留给人。"""
        pressed = False

        def asked() -> bool:
            self.act([{"do": "wait", "ms": 0}])
            return bool(self._dialogs())

        def sending() -> None:
            same()
            self._asked_void = docnum   # 先记下再发：下面这一句等满也会抛（01-02 真机）

        silent = False
        try:
            # 锁框弹着时读窗口会超时，``act`` 在这一句里就等锁、等满就抛：也要走到下面收框（01-02 真机：漏在外面，框留在 Express 上）
            self.act([{"do": "command", "cmd": self.recipe.commands["void"]}, {"do": "wait", "ms": 300}], guard=sending)
            self._wait_for(asked, ANSWER_S)
            if self._wait_blocked():   # 等过锁：放开以后确认框才弹
                self._wait_for(asked, ANSWER_S)
            if any(VOID_CONFIRM in " ".join(w.get("texts", [])) for w in self._dialogs()):
                self.act([{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 1500}], guard=same)
                pressed = True
                self._wait_blocked()   # 确认后写表时也会等别人的锁
        except (Blocked, ExpressHung) as stuck:
            if self._asked_void != docnum:
                raise   # 发之前看画面那一眼就等满了：作废还没发，框不是它弹的，不点，照旧留给人
            self._event("void_waited", docnum=docnum, error=str(stuck)[:200])
            silent = isinstance(stuck, ExpressHung) and not self._dialogs()
        if silent:
            raise Unexpected("Express did not answer the void")   # 一个框都没弹、也没应答：过后还可能弹，不当收干净
        if self._dialogs() and not self._leave_find():
            raise Unexpected("the void left a box open")
        self._asked_void = ""
        if not pressed:
            self.rec.update(void_refused=docnum, recheck=True)
        return pressed

    def _nothing_left(self) -> List[str]:
        """自己那张被人关掉了：没有可取消、可作废的，画面上的都是人的。"""
        self._event("abandon", ok=True, kept="the document window was closed by the user")
        self.form_open = None
        return []

    def _already_saved(self) -> str:
        """选了付款方式的那张，在按「取消」之前账套里是不是已经存过（单头有合计）：是，画面上开着的就是在付款页改它（CC 重启、断线后再来收尾
        也认得），只许取消、不许作废。还在录的单头合计是 0。读不了账套就抛，原样留给人。"""
        if self._before is None or self.draft is None or not self.draft.pay_prefix:
            return ""
        found = B.state_of(self.draft, self.book, self._before)
        return found["docnum"] or next((p["docnum"] for p in found["partial"] if B.GAP_TOTAL not in p["missing"]), "")

    def void_empty(self, draft: Draft, docnum: str, since: Dict[str, int], still_empty: Callable[[], bool]) -> Tuple[str, str]:
        """作废代录自己以前留下的空单头 ``docnum``（D-19：人在对话里点了【作废】）。回 ``("done", "")`` = 账套里已成作废；
        ``("kept", 原因)`` = 没作废成、画面已收干净；``("held", 原因)`` = Express 里开着人录到一半的单，或自己弹的框收不掉，原样留给人。

        按单号找到它 → 画面单号逐字一致、不在编辑中 → ``still_empty`` 再读一次账套仍是空单 → 发作废命令 → 确认框弹着时再核一次画面
        单号与账套（等锁的那段时间里别人可能翻过单、往里录了明细存了盘）→ 确认 → 读回成了作废才算。别人正在改这张时 Express 弹锁框
        一直重试（12-24 真机）：照 :meth:`_wait_blocked` 等，等满就点「ยกเลิกการทำงาน」收手。"""
        find = self.recipe.find_document
        if not find:
            return "kept", "find is not available"
        self.begin(draft)
        self._before, self._stage = dict(since), "void_empty"
        # 作废前后代录没开过新单：这期间（含断线恢复、收尾关 Express 前）凡是编辑中的都是人录到一半的，不取消、不关（到下一次 begin 为止）
        self._hands_off = True

        def same() -> None:
            """按「ตกลง」前最后一眼：确认框还是这一张的、账套里仍是空单，否则抛出来。先读账套、后看画面：读账套要时间，画面离按下去越近越好。"""
            empty = still_empty()
            self.act([{"do": "wait", "ms": 0}])
            if not any(VOID_CONFIRM in " ".join(w.get("texts", [])) for w in self._dialogs()):
                raise Unexpected("Express is not asking to confirm the void")
            if self.docnum_text().strip() != docnum or not empty:
                raise Unexpected("the document changed while waiting")

        try:
            self.ensure_form(draft.doc_type)
        except Crash:
            self.form_open = None
            raise
        except Exception as error:  # noqa: BLE001 — 单据窗口没开成，找单、作废都还没做：照正常录单说原因，认不出的框不点，留给人
            problem = self._not_voided(docnum, error)
            self.form_open = None
            if isinstance(error, Blocked):
                settling, self._settling = self._settling, True
                try:
                    self._close_dialogs()   # 配方认得的拦单框照配方关
                except Crash:
                    raise
                except Exception:  # noqa: BLE001 — 关不掉就留着，原因照旧说
                    log.info("operator void_empty · box left open while opening the form")
                finally:
                    self._settling = settling
            self.rec["held"] = self._persons_document() or bool(self.open_unknown())
            if isinstance(error, Stopped):
                raise
            self._note_stop(error)
            return "failed", problem
        waiting = False   # 命令发出去了、Express 还没回应：框可能过后才弹，不能当收干净了
        try:
            if self._persons_document():
                return "held", self._not_voided(docnum, "hands off: a document is being edited in Express")
            waiting = True
            try:
                self.act([{"do": "find_document", **find, "number": docnum}, {"do": "wait", "ms": 900}])
            except Unexpected as refused:
                waiting = "did not open" in str(refused)
                raise

            def landed() -> bool:
                self.act([{"do": "wait", "ms": 0}])
                boxes = [w for w in self._dialogs() if find["title"] not in w.get("title", "")]
                return bool(boxes) or (not self._dialogs() and self.docnum_text().strip() == docnum)

            waiting = not self._wait_for(landed, ANSWER_S)
            if self._dialogs():
                raise Unexpected(f"not found: {self._text(self._dialogs()[-1])[:120]}")
            if self.docnum_text().strip() != docnum or self.in_edit():
                raise Unexpected(f"the screen shows {self.docnum_text().strip()[:20]!r}")
            if not still_empty():
                raise Unexpected("no longer an empty document")
            self._asked_void = docnum
            self.command("void")
            waiting = True

            def asked() -> bool:
                self.act([{"do": "wait", "ms": 0}])
                return bool(self._dialogs())

            waiting = not self._wait_for(asked, ANSWER_S)
            if self._wait_blocked():   # 等过锁：放开以后确认框才弹
                waiting = not self._wait_for(asked, ANSWER_S)
            # 按下去之前、无响应恢复后重发之前都重新看一眼：人可能关掉这个框、翻到别的单、自己点了作废，弹出一样的框
            self.act([{"do": "dialog_button", "text": "ตกลง"}, {"do": "wait", "ms": 1500}], guard=same)
            self._wait_blocked()   # 确认后写表时也会等别人的锁：等它写完再读，不去点锁框的取消
            self.rec["voided"] = [docnum]
            self._voids_checked(since)
            if docnum not in self.rec["voided"]:
                raise Unexpected("the document is not cancelled in the account set")
            self._asked_void = ""
            self._event("void_empty", ok=True, docnum=docnum)
            return "done", ""
        except Crash:
            self.form_open = None
            raise   # Express 没了 / 服务器断了：不点，交给批次等恢复
        except Exception as error:  # noqa: BLE001 — 没作废成：那张原样留着，照旧停下带单号交人
            problem = self._not_voided(docnum, error)
            waiting = waiting or isinstance(error, ExpressHung) and not self._dialogs()   # 发作废那一句里就等满、没见到框
            clean = self._leave_find()
            clean = self.form_lost or not self._persons_document() and clean and not waiting
            self.rec["held"] = not clean   # 停止时没有回值，批次从这里知道 Express 要留给人
            if clean:
                self._asked_void = ""
            if isinstance(error, Stopped):
                raise
            return ("kept" if clean else "held"), problem

    def _not_voided(self, docnum: str, error) -> str:
        problem = str(error)[:200] or type(error).__name__
        self._event("void_empty", ok=False, docnum=docnum, error=problem)
        return problem

    def _persons_document(self) -> bool:
        """作废前后画面停在编辑中吗：代录这时没开过新单，那是人录到一半的（``_hands_off`` 已设）。读不到当是。"""
        try:
            editing = self.in_edit()
        except Crash:
            raise
        except Exception:  # noqa: BLE001
            editing = True
        return editing

    def _box_of_find(self, w: Dict) -> bool:
        """按单号找单弹的框（查找框、「找不到」的两种提示）：配方的选主档规则也认得「ค้นหา」，不能当成认得、放手。"""
        find, text = self.recipe.find_document, self._text(w)
        return bool(find) and (find["title"] in text or "ต้องการข้อมูลถัดไป" in text or bool(re.search(r"Message#\.\s*1031\b", text)))

    def _leave_find(self) -> bool:
        """没作废成时收掉自己弹出来的框：先点「不做」的那个钮（ยกเลิกการทำงาน / ยกเลิก），只有「ตกลง」的提示才点它；作废确认框绝不点
        「ตกลง」。这一步是收尾，不因人点停止、有人在点而中断（同 :meth:`abandon`）。收干净了回真。"""
        self.form_open = None
        if self.form_lost:   # 单据窗口被人关了：框也不是自己的
            return True
        settling, self._settling = self._settling, True
        seen: set = set()
        answer_by = self.clock() + ANSWER_S   # 重试锁时 Express 时而不应答，钮没点下去：到这一刻之前再点（01-02 真机）
        late = 0.0   # 点掉过锁框：到这一刻之前再弹出来的作废确认框 / 锁框也是自己那条命令的
        try:
            tries = 6
            while tries > 0:
                tries -= 1
                self.act([{"do": "wait", "ms": 300}])
                boxes = self._dialogs()
                while not boxes and self.clock() < late and self._persons_document():
                    # 点掉锁框后作废没有停（12-31 真机，等的是客户主档的锁，D-294）：「保存」还亮着、确认框过一会儿才弹
                    self.act([{"do": "wait", "ms": SLOW_STEP_MS}])
                    boxes = self._dialogs()
                if not boxes:
                    return True
                asking = VOID_CONFIRM in " ".join(boxes[-1].get("texts", []))
                seen = seen or {w["hwnd"] for w in boxes}
                if late and not asking and not self._lock_box(boxes[-1]) and boxes[-1]["hwnd"] not in seen:
                    return False   # 等的这会儿弹的是别的框：可能是人的，不点
                locked = self._lock_box(boxes[-1])
                for button in ("ยกเลิกการทำงาน", "ยกเลิก") + (() if asking else ("ตกลง",)):
                    try:   # 框里的话也会带「ยกเลิก」两个字，不凭字判有没有这个钮：点不到就试下一个
                        self.act([{"do": "dialog_button", "text": button}, {"do": "wait", "ms": 600}])
                        late = late or (self.clock() + ANSWER_S if locked else 0.0)
                        break
                    except Unexpected as refused:
                        if "not responding" in str(refused) and self.clock() < answer_by:
                            tries += 1
                            self.act([{"do": "wait", "ms": SLOW_STEP_MS}])
                            break
                        if not str(refused).startswith("refused"):
                            raise
                else:
                    return False
        except Crash:
            raise
        except Exception as error:  # noqa: BLE001
            log.info("operator void_empty · box left open · %s", type(error).__name__)
        finally:
            self._settling = settling
        return False

    def drop_void_box(self) -> bool:
        """上次作废没做成、留在 Express 上的是自己弹的作废确认框：点「ยกเลิก」收掉（不动账），回收掉了没有。收尾等满以后才弹出来的走这里
        （批次的 ``still_held``，D-294）：不收的话一直判「有框挡着」，人再点【作废】也进不来。别的框、画面已经不是那张的，不点。
        空闲检查也跑它，所以不等：Express 无响应就不动、有人在用也不等他停手（发消息点那个钮，不动鼠标键盘），只点一下，没收掉下次再看。"""
        asked = self._asked_void
        if not asked or self.form is None:
            return False
        try:
            if self._probe():
                return False
            self.act([{"do": "wait", "ms": 0}])
            boxes = self._dialogs()
            if not boxes or any(VOID_CONFIRM not in " ".join(w.get("texts", [])) for w in boxes) or self.docnum_text().strip() != asked:
                return False
            self.desk.act([{"do": "dialog_button", "text": "ยกเลิก"}, {"do": "wait", "ms": 900}], False)
            self.act([{"do": "wait", "ms": 0}])
            return not self._dialogs()
        except Exception as error:  # noqa: BLE001 — 看不了、收不了：照旧留着等人
            log.info("operator void box kept · %s", type(error).__name__)
            return False

    def _voids_checked(self, before) -> Dict:
        """读回这张开录后的行；作废过的单号在账套里真成了作废（DOCSTAT C）才算，没成的从「已作废」里拿掉，照没作废的半截单报给人
        （原来确认框没弹、没作废成也记成已作废，空单头就没人管了）。Express 写得慢就等一等再读：:data:`VOID_WAITS`，共约 10 秒
        （原来 2 秒里读 3 次，账套在网络盘上、机器忙时把已作废的报成没作废成，12-27 整批审查 O5）；平常第一次就读到，不等。"""
        for wait in (*VOID_WAITS, None):
            rows = self.book.rows_since(before, payment.tables(self.draft, B.DOC_TABLES))
            table = B.DOC_TYPES[self.draft.doc_type]["head"] if self.rec["voided"] else ""
            alive = {str(r.get("DOCNUM") or "").strip() for r in rows.get(table, [])
                     if not r.get("_del") and str(r.get("DOCSTAT") or "").strip().upper() != "C"}
            failed = [n for n in self.rec["voided"] if n in alive]
            if not failed or wait is None:
                break
            self.sleep(wait)
        if failed:
            self._event("void_failed", docnums=failed)
            self.rec["voided"] = [n for n in self.rec["voided"] if n not in failed]
            self.rec.update(void_failed=failed, recheck=True)  # 单还在账套里（可能已录完整）：带单号报给人，再交先读账套，不录第二张
            self.rec["reports"] = [r for r in self.rec.get("reports", []) if r.get("reason") != "voided" or r.get("docnum") not in failed]
        return rows

    def _close_dialogs(self) -> None:
        """放弃时关掉弹着的框，最多 6 个，每关一个重看一遍：叠着几个时只有最上面那个能点（查找框压着单位框，12-22 真机：只按一开始的
        清单各关一次，下面那个留着，第一次收尾没收成、误报「有没保存的单」）。"""
        for _ in range(6):
            self.act([{"do": "wait", "ms": 0}])
            pending = []
            for w in self._dialogs():
                rule = self._match(w)
                if rule is None or rule.get("outcome") == "crash":
                    raise Unexpected("unknown dialog left open")  # 认不出的框不乱点，留给人
                button = rule.get("close", "ตกลง")  # 选择框按「ตกลง」会选中第一项：配方写明用「ยกเลิก」关
                if button in " ".join(w.get("texts", [])).replace("&", ""):
                    pending.append(button)
            closed = False
            for button in dict.fromkeys(pending):
                try:
                    self.act([{"do": "dialog_button", "text": button}, {"do": "wait", "ms": 600}])
                    closed = True
                    break
                except Unexpected as error:  # 这个钮在压着的那个框上，点不了：先关上面的
                    if not str(error).startswith("refused"):
                        raise
            if not closed:
                return

    def _still_blocked(self) -> bool:
        """等满停下之后，Express 还挡着吗（无响应，或锁框还在）。读不了当还挡着。"""
        try:
            hung = self._probe()
            return hung or any(self._lock_box(w, hung) for w in self._dialogs())
        except Exception:  # noqa: BLE001
            return True

    def unsaved_open(self) -> bool:
        """单据窗口还停在编辑中吗（只读，批次关 Express 前问）。没开过单据窗口、Express 已经没了当没有；别的读不到当还开着
        （宁可不关、留给人，也不冒险把半张单关进账）。"""
        if self.form is None:
            return False
        try:
            # 先看窗口（只读，不改引擎记着的窗口清单）：Express 没了、服务器读写错（-70）的框开着 = Express 已经坏了，
            # 点什么都没用，照原设计关掉重开、再交先读账套
            reply = self.desk.act([{"do": "wait", "ms": 0}, {"do": "responsive"}], True)
            seen = reply.get("windows") or []
            if not seen or any((self._match(w) or {}).get("outcome") == "crash" for w in seen):
                return False
            if reply.get("hung") or any(r.get("hung") for r in reply.get("results") or []):
                return True  # Express 无响应：读不准在不在编辑中，当还开着（不关，关了可能把半张单关进账）
            return self.in_edit()
        except Crash:
            return False
        except Exception as e:  # noqa: BLE001 — 桌面层直接抛的 Refused 与引擎转成的 Unexpected 都算（12-26 真机：只认后一种，误报「还开着」）
            return "no Express window" not in str(e)

    def settle_open(self) -> List[str]:
        """关 Express 前收掉还在编辑中的单（批次 ``_close`` 调）：就是 ``abandon``，作废两道闸照旧；收不干净时 ``rec["held"]``。"""
        if not self.rec.get("events"):
            hands_off = self._hands_off   # 开着的是人录到一半的单：重开记录不许把「不碰」丢掉
            self.begin(self.draft, self.form.doc_type if self.form else "")
            self._hands_off = hands_off
        self.rec["held"] = False
        self.rec.pop("void_refused", None)
        # 上一张等满停下时记的「不再等」照旧带着：Express 还挡着（锁框还在 / 无响应）就原样留给人、不再等一轮（12-05 真机：
        # 原来这里清掉，空闲检查放手后关 Express 前的收尾又等锁 120 秒）；已经不挡着了由 ``abandon`` 清掉、照常收尾
        self.mine = not self._hands_off   # 调用方（``Runner._leave_clean``）已认定编辑中的是 CC 自己的；放手的由 ``abandon`` 自己不碰
        if not self.baseline:
            self.take_over()
        voided = self.abandon()
        if voided and self.draft is not None and self._before is not None:   # 录单途中的由 ``run`` 读回；这里没有那一步，自己核
            self.rec["voided"] = voided
            try:
                self._voids_checked(self._before)
            except Exception as error:  # noqa: BLE001 — 读不了：照点过确认算
                log.info("operator close · the void was not read back · %s", type(error).__name__)
            voided = self.rec["voided"]
            if self.rec.get("void_failed"):
                self.rec["void_refused"] = self.rec.pop("void_failed")[0]
        return voided

    def left_editing(self) -> bool:
        """收拾上次留下的 Express、那一批又没有正在录的单时问：前台的单据窗口停在编辑中吗。读不到就抛，调用方不关。"""
        self.begin(None)
        self.act([{"do": "wait", "ms": 0}])   # 先看窗口：-70 这类「Express 已经坏了」的框在这里认出来，照原来的路关掉
        return self.recipe.commands["save"] in self.toolbar_on()

    def not_ours(self, draft: Draft) -> str:
        """收拾上次留下的 Express（CC 重启后）时，画面上编辑中的那张是不是 ``draft``：不是就回原因，不取消、不关，留给人。CC 记下「正在录」到
        按下「新建」之间也会被结束，这时编辑中的可能是人自己的。认的是：前台是别的单种、对方格或对方单号格已填着别的、单号格是一张不是这次新出的旧单。
        对方格还空着的认不出，照这张收（什么都还没录进去）。"""
        fg = str((self.act([{"do": "wait", "ms": 0}]).get("fg") or {}).get("title", ""))
        if self._other_form(self.form, fg):
            return "another kind of document is open"
        if not self.in_edit():
            return ""
        fields = list(self.field_map().values())
        for kind, want in (("party", draft.party_code), ("ref", draft.ref_no)):
            label = next((label for label, key in self.form.values.items() if key == kind), "")
            typed = next((_norm(f.get("text")) for f in fields if f["label"] == label), "")
            if typed and _norm(want) and not _norm(want).startswith(typed):   # 打到一半被结束的只有前几个字，也是这张
                return f"another {kind} is on the open document"
        docnum = self.docnum_text()
        if re.search(r"\d", docnum) and "NEW" not in docnum.upper() and docnum != draft.docnum and not self._ours(docnum):
            return "a document already in the books is being edited"
        return ""

    def take_over(self) -> None:
        """接管来的 Express（CC 重启后收拾上次留下的）：单据窗口不是这个引擎开的、没记基准窗口。顶层窗口里不是别的窗口
        所属的（主窗口）当基准，所属的才算弹窗——不然主窗口也被当成认不出的框，收不了。"""
        seen = self.desk.act([{"do": "wait", "ms": 0}], True).get("windows") or []
        self.baseline = {w["hwnd"] for w in seen if not w.get("owned")}

    def _screen_note(self) -> str:
        """判不了画面时记下当时看到的（进「未完成」的明细，给人和排查用）：Express 当前窗口标题、新弹出的框里的字、单号格。"""
        try:
            fg = self._fg_title()
            boxes = [" ".join(w.get("texts", []))[:80] for w in self._dialogs()]
            number = self.docnum_text() if self.form else ""
        except Exception as e:  # noqa: BLE001 — 记不下来不影响交给人
            return f"note failed: {e}"[:120]
        return f"fg={fg.strip()[:60]} | dialogs={boxes} | docnum={number}"

    def _booked(self) -> str:
        """账套里这一张开录之后新出现、对方 / 日期 / 对方单号 / 含税合计都对上的单号；读不了、还没有回空串。"""
        if self._before is None or self.draft is None:
            return ""
        try:
            found = B.find_saved(self.draft, self.book.rows_since(self._before, payment.tables(self.draft, B.DOC_TABLES)))
            return found["docnum"] or ("" if self.paying else payment.cash_docnum(found))   # 选了付款方式的，第一次保存记成付现金就是存上了
        except Exception:  # noqa: BLE001 — 读不了就当还没看到，交给下面的判断
            return ""

    def _ours(self, docnum: str) -> bool:
        """这个单号是不是这一张开录之后才在账套里出现的（读开录前记下的行数之后的新行）。读不了就当不是，不作废。"""
        if self._before is None:
            return False
        try:
            rows = self.book.rows_since(self._before)
        except Exception:  # noqa: BLE001
            return False
        return any(str(h.get("DOCNUM") or "").strip() == docnum for h in B.heads_for(self.draft, rows))

    # ── 一张单 ──────────────────────────────────────────────────────────────
    def begin(self, draft: Optional[Draft], doc_type: str = "") -> None:
        """开始一段记录（一张单，或探路时 ``draft=None``）。"""
        self.draft = draft
        self._save_pressed = False
        self.paying = ""   # 在付款页改付款方式（``payment_page``）：``open`` 还没存第二次、``saving`` 存第二次之后
        self._touched = False
        self._no_wait = self._keep_reason = False
        self._hands_off = self.waits_user = False
        self.held_form, self.form_lost = 0, False
        self._asked_void = ""
        self.blocker = 0
        self._waited_total = 0.0
        self._shot_s = None
        doc_type = draft.doc_type if draft else doc_type
        self.form = self.recipe.form(doc_type) if doc_type else None
        self._t0 = time.monotonic()
        self._unread = 0
        self._lines_done = self._foot_cell = 0
        self._stage = self._line_cell = ""
        self.rec = {"doc_id": draft.doc_id if draft else "", "doc_type": doc_type, "events": [], "reports": [],
                    "layers": {}, "checkpoints": 0, "fallbacks": [], "shots_ai": 0, "shots_evidence": 0, "voided": [],
                    "outcome": "", "reason": "", "detail": "", "docnum": "", "readback": None,
                    "placeholders": [], "issues": []}

    def _leave(self, draft: Draft, e: Exception) -> str:
        """一张单中途停下的**唯一收尾入口**（11-24 主会话定）：不管什么原因——转人工、Express 拦单、人点了停止、AI 预算用完、
        工具层报错、任何没接住的异常——都从这里走，回这张的单号（只有保存后出事、账套里已完整时才有）。

        - 保存键按下之后：读账套判（``_after_save_trouble``），完整回单号，半截 / 没看到就不碰 Express、``held`` 交人；
        - 保存键按下之前：截下当时的画面，按放弃收（取消；有明细时取消即存档 → 作废两道闸），单据窗口不留在编辑中；
          放弃不干净（认不出的框挡着、取消不掉）→ Express 原样留着（``held``）、原因 ``left_open``（业务选择框照旧
          ``dialog_choice`` 出卡）。

        Express 没了 / 服务器读写错（``Crash``）不走这里：那时什么都不能点，交给批次等服务器恢复（恢复后关 Express 前照样先收）。"""
        if self._save_pressed:
            docnum = self._after_save_trouble(draft, e)
            if self.rec.get("held"):
                self._remember_mine()
            # 存成了、框还弹着的：窗口仍是自己的（``mine`` 不清），收尾照旧留着等人答完再退出
            if isinstance(e, BudgetStop) and not docnum:
                # 预算用完：账套里没存完的照旧 held / partial 交人；原因仍记 budget、整批停（不让后面的单一张张再撞预算）
                if self.rec.get("reason") not in (PARTIAL, payment.LEFT):
                    self.rec["reason"] = "budget"
                self.rec["stop_batch"] = True
            return docnum
        self._note_stop(e)
        if self.given_up:   # 画面是别的公司的：不截、不收，整批按 company_mismatch 停
            return ""
        if self.rec["outcome"] != STOPPED:
            self._need_human_shot(draft.doc_id)  # 作废前截下停下那一刻的画面（2026-11-03：原来只截存成的单）
        self.rec["voided"] = self.abandon()
        # 等满停下的（锁框 / Express 无响应）原因照旧（record_locked / unknown_screen），不改写成 left_open，也不再去读还挡着的
        # Express（12-04 706：存单前锁超时原来再等 120 秒、原因变成 left_open）
        if self.rec.get("held") and not isinstance(e, DialogHeld) and not self._keep_reason and (self.mine or self._hands_off) and self.unsaved_open():
            # 收不干净：如实说 Express 里有一张没保存的单开着（原来的原因留在说明里）
            first = self.rec["reason"]
            self.rec.update(outcome="need_human", reason=LEFT_OPEN,
                            detail=f"{first}: {self.rec.get('detail') or ''}".strip(": ")[:K.DETAIL_MAX])
        return ""

    def _note_stop(self, e: Exception) -> None:
        """为什么停下，写进这张的记录（原因、说明、候选菜单、框的样子）。"""
        if isinstance(e, Stopped):
            self.rec.update(outcome=STOPPED, reason=STOPPED)
        elif isinstance(e, Blocked):
            self.rec.update(outcome="blocked", reason=e.reason, detail=e.detail[:K.DETAIL_MAX])
        elif isinstance(e, BudgetStop):
            self.rec.update(outcome="need_human", reason="budget", detail=str(e)[:K.DETAIL_MAX])
        elif isinstance(e, NeedHuman):
            self.rec.update(outcome="need_human", reason=e.reason, detail=e.detail[:K.DETAIL_MAX])
            if isinstance(e, MenuChoice):
                self.rec["menu_options"] = list(e.options)
            if isinstance(e, DialogHeld):
                self.rec["dialog"] = dict(e.dialog)
            if isinstance(e, Interrupted):
                self.rec["interrupt"] = dict(e.interrupt)
        else:  # 工具层报错、没接住的异常：这张转人工，整批停下（同 11-01 口径，后面的单不一张张撞上去）
            self.rec.update(outcome="need_human", reason="unknown_screen",
                            detail=f"{type(e).__name__}: {e}"[:K.DETAIL_MAX], stop_batch=True)

    def _after_save_trouble(self, draft: Draft, e: Exception) -> str:
        """保存键按下之后出了认不出的画面（11-12 IV0000043、11-13 IV0000045）。按类处理，不只哪一个框：

        - 先读账套（含凭证表）判这张：已完整 → 回单号（不放弃、不作废、不点 Express 上的东西）；
        - 没存完（半截：单头在、金额 / 明细 / 凭证 / 税缺一样或几样）→ 转人工，原因 ``partial_saved``，带单号与缺什么；
        - 什么都没看到 → 转人工（原因照旧）；
        - 后两种都 **不碰** Express 上的东西（「取消」在有明细时就是存档、作废闸也可能作废一张存好的单），标上 ``recheck``（再交来
          先读账套、绝不从头重录）和 ``held``（Express 原样留着等人答框，批次收尾 / 闲置都不退出 Express：一退出存档就断在半截）。"""
        reason = getattr(e, "reason", "unknown_screen")
        detail = str(getattr(e, "detail", "") or e)
        self.form_open = None  # Express 上留着认不出的东西：下一张从菜单重开（撞上就停在开窗那一步，不会再按保存）
        self._wait_for(self._booked, SLOW_SAVE_S)  # 存档慢：等单头金额落下（只读单据表，便宜）
        found = self._book_state()
        if found.get("docnum"):
            self._layer("dbf")
            self._event("saved", docnum=found["docnum"], by="book", after=reason, screen=detail[:200])
            self.rec.update(outcome="saved", screen_left=detail[:K.DETAIL_MAX])
            return found["docnum"]
        self.rec.update(outcome="need_human", reason=reason, detail=detail[:K.DETAIL_MAX], recheck=True, held=not self.form_lost)
        if found.get("partial"):
            partial = dict(found["partial"][-1])
            self.rec.update(reason=PARTIAL if self.paying == "saving" else payment.left_reason(partial), partial=partial)
        if isinstance(e, Interrupted):  # 保存途中人动过：账套里存完了上面已回单号；没存完照实交人
            self.rec["interrupt"] = dict(e.interrupt, stage="saving")
            if not found.get("partial"):
                self.rec["reason"] = INTERRUPTED
        if isinstance(e, DialogHeld):  # 保存途中的业务选择框：框的样子照带；账套里已留半截单仍按 partial_saved（1.12.22 的补报照旧）
            self.rec["dialog"] = dict(e.dialog)
            if not found.get("partial"):
                self.rec["reason"] = DIALOG_CHOICE
        self._event("held", partial=(found.get("partial") or [{}])[-1].get("docnum", ""))
        self._need_human_shot(draft.doc_id)
        return ""

    def _book_state(self) -> Dict:
        """读账套判这张（``book.state_of``）；读不了回空（当成没看到，照样转人工、不重录）。"""
        if self._before is None or self.draft is None:
            return {}
        try:
            return B.state_of(self.draft, self.book, self._before)
        except Exception:  # noqa: BLE001
            return {}

    def run(self, draft: Draft, *, unpaid: str = "", since: Optional[Dict[str, int]] = None) -> Dict:
        """录一张。回 ``{"outcome": saved / need_human / blocked / stopped / crash, "reason", "docnum", "voided", "readback", ...}``。
        中途停下一律经 ``_leave`` 收尾（人点停止也是：这张按放弃收拾后回 ``stopped``，不再留着半截让关 Express 时存进账）。
        ``since`` = 开录前各表的行数（批次刚数好的；不给就自己数）。``unpaid`` = 上次已存成付现金的单号（``since`` 是那次的）：
        不重录，只补付款方式。"""
        self.begin(draft)
        if self.form is None or not self.form.verified or draft.pay_prefix and draft.doc_type not in self.recipe.payment_page["forms"]:
            self.rec.update(outcome="need_human", reason="unsupported")
            return self.rec
        started = time.monotonic()
        before = dict(since) if since else B.opening_counts(self.book, draft)
        self._before = before
        self._time("book_counts", time.monotonic() - started)
        docnum = ""
        try:
            if unpaid:
                self._save_pressed = True   # 账套里已有这张：出任何事都只读账套判，不放弃、不作废
            docnum = "" if unpaid else self.run_fixed()
            if draft.pay_prefix:
                self.paying = "open"
                docnum = payment_page.resume(self, unpaid) if unpaid else payment_page.finish(self) if docnum else ""
            self.rec["outcome"] = "saved" if docnum else "need_human"
            self.mine = self.mine and (not docnum or self._still_editing())
            self.my_form = self.my_form if self.mine else 0
            if not docnum and not self.rec["reason"]:
                self.rec["reason"] = "unknown_screen"
            if docnum == SAVED_UNREAD:
                docnum = ""
        except Crash as e:
            self.rec.update(outcome="crash", reason=e.reason, detail=e.detail[:K.DETAIL_MAX])
            self.form_open = None
        except Exception as e:  # noqa: BLE001 — 唯一收尾入口：任何原因停下都在这里收（tests/test_operator_clean_exit.py 守着）
            docnum = self._leave(draft, e)
        if self.rec["outcome"] != "crash":
            try:
                started = time.monotonic()
                rows = self._voids_checked(before)
                self._time("book_readback", time.monotonic() - started)
                result = B.compare(draft, rows, docnum, check_ref="ref" in self.form.values.values())
                self._layer("dbf")
                self.rec["readback"] = result
                if self.rec["outcome"] == "saved" and not result["ok"]:
                    self.rec.update(outcome="need_human", reason="readback_mismatch", docnum=result["docnum"], recheck=True)
                elif self.rec["outcome"] == "saved":
                    self.rec["docnum"] = result["docnum"] or docnum
                else:  # 没存成：录到明细时 Express 已写的金额 0 空单头（没作废掉的）报给人
                    self.rec["placeholders"] = [n for n in B.find_saved(draft, rows)["placeholders"]
                                                if n not in self.rec["voided"]]
                    self.rec["placeholders"] += [n for n in self.rec.pop("void_failed", []) if n not in self.rec["placeholders"]]
            except Exception as e:  # noqa: BLE001 — 读不回不当成录对了
                self.rec["readback"] = {"ok": False, "error": str(e)[:200]}
                if self.rec["outcome"] == "saved":
                    self.rec.update(outcome="need_human", reason="readback_mismatch", docnum=docnum, recheck=True)
            if self.rec["outcome"] == "saved" and self.evidence:
                started = time.monotonic()
                self.evidence(draft.doc_id, self.screenshot("saved"))
                self._time("evidence", time.monotonic() - started)
        if self.rec["outcome"] in ("need_human", "crash", STOPPED):
            self.form_open = None  # 画面状态不明，下一张从菜单重新打开
        self._keep_cells()
        self.rec["seconds"] = round(time.monotonic() - self._t0, 1)
        return self.rec
