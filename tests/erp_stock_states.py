"""ERP 结存对齐的状态表（12-30，D-270 / D-272 / D-273）：单据 × 账本 × 写账状态 × 作废没有 × 账本里有没有 × 时刻，每格「应为几份」。

`test_erp_stock_by_ledger_state.py` 按它生成用例；加一种单据、状态只改这里。「份」：账本结存之外，ERP 里算着几份这张单（销售、出库的一份是减）。
走不到的格写原因，出处都在 `express/push.py`、`mrerp/push.py`、`express/withdraw.py`、`express/pos_day.py`。
"""
from collections import OrderedDict

T0, T1, SINCE, T2 = "2026-12-01 00:00:00", "2026-12-10 09:00:00", "2026-12-20 00:00:00", "2026-12-29 09:00:00"
JUST = "2026-12-19 23:59:59"   # 接上时刻就是它提交时记的：流水早一刹那、排队时刻不早（D-268）
# 流水、排队、作废的时刻
TIMES = OrderedDict([("接上后", (T2, T2, T2)), ("接上那一刻", (JUST, T2, T2)), ("单在接上前、作废在后", (T1, T1, T2)), ("都在接上前", (T1, T1, T1))])
LATE_TIMES = ("接上后", "接上那一刻")

PURCHASE, SALES, ENTRY, COUNT, DAY, TILL = "Purchase Document", "ERP Sales Document", "ERP Stock Entry", "ERP Stock Count", "ERP POS Day Summary", "ERP Sale"
TWO = [("P", "W", 10), ("P", "W", 12), ("Q", "X", 24)]   # 两件货两个仓；同一件两行，其中一行 1 箱 = 12，流水记基本单位


def minus(lines):
    return [(product, place, -qty) for product, place, qty in lines]


# 名字 → (单据表, 流水的来源类型, 流水, 类)
SHAPES = OrderedDict([
    ("采购", (PURCHASE, "purchase", TWO, "doc")), ("销售", (SALES, SALES, minus(TWO), "doc")), ("修订重开", (PURCHASE, "purchase", TWO, "amend")),
    ("入库单", (ENTRY, "stock_entry", TWO, "stock")), ("出库单", (ENTRY, "stock_entry", minus(TWO), "stock")),
    ("调拨", (ENTRY, "stock_entry", [("P", "W", -10), ("P", "X", 10)], "stock")),
    ("盘点生成的调整单", (ENTRY, "stock_entry", [("P", "W", 7), ("Q", "X", -3)], "stock")),
    ("旧盘点单（整份一张 TK）", (COUNT, "count", [("P", "W", 7), ("Q", "X", -3)], "count")),
    ("收银小票", (TILL, "sale", minus(TWO), "till")), ("收银退货小票", (TILL, "refund", TWO, "till")),
    ("收银日汇总", (DAY, "sale", minus(TWO), "pos")), ("收银退货单", (DAY, "refund", TWO, "pos"))])
LEDGERS = ("Express", "MR.ERP")

LOST, MOVED, LATE = "cc_desktop.result_unknown", "cc_desktop.result_unknown:moved_during_write", "express.voided_after_write"
M_LOST, M_MOVED, M_LATE = "mrerp.result_unknown: ERR_X", "mrerp.result_unknown: ERR_MOVED_DURING_IMPORT", "mrerp.voided_after_write"
MRERP_REASON = {LOST: M_LOST, MOVED: M_MOVED, LATE: M_LATE}
BOOK, OTHER_BOOK = "BK-NOW", "BK-OTHER"
CLEARED = "作废同一事务清空账本栏，落到「没排」那行"
NONE = "没排"


class State:
    """``other``：单子写的是另一本；``dated``：单上没记哪本、日期在现用这本的会计期间以外（同样是另一本的）。``wrote``：这一本写成过没有（yes / no / unknown / other = 写进了别的那本）；``void``：作废后走不到的原因。"""

    def __init__(self, key, state, reason="", *, wrote="no", only=None, led=LEDGERS, docnum="", other=False, void_state=None, void="", novoid="", nolink=False, before_switch=False, dated=False):
        self.key, self.state, self.reason, self.wrote, self.only, self.led, self.docnum = key, state, reason, wrote, only, led, docnum
        self.other, self.void_state, self.void, self.novoid, self.nolink, self.before_switch, self.dated = other, void_state, void, novoid, nolink, before_switch, dated


EXPRESS_ONLY, MRERP_ONLY = ("Express",), ("MR.ERP",)
STATES = [
    State("没接账本", None, nolink=True),
    State(NONE, None),
    State("排队", "queued", void=CLEARED),
    State("正在写", "queued", wrote="unknown"),
    State("领走后租约过了", "queued", wrote="unknown"),
    State("停下待处理", "held", "choice_needed:item", void=CLEARED),
    State("失败", "failed", "ERR_X"),
    State("结果不明", "held", LOST, wrote="unknown"),
    State("结果不明·代录录进另一本", "held", LOST, wrote="other", only=("doc", "amend"), led=EXPRESS_ONLY),
    State("迟到写成·单据已改过", "held", MOVED, docnum="N1", wrote="yes"),
    State("迟到写成·写时 ERP 已作废", "held", LATE, docnum="N1", wrote="yes", novoid="只在 ERP 已作废时记"),
    State("对不上", "mismatch", docnum="N1", wrote="yes"),
    State("已写入", "written", docnum="N1", wrote="yes"),
    State("已写入·没单号", "written", wrote="yes"),
    State("已写入·在另一本", "written", docnum="N1", other=True, wrote="other"),
    State("人标了已手工处理", "handled", only=("pos",), led=EXPRESS_ONLY, wrote="yes"),
    State("撤回", "held", "express.withdrawn", void=CLEARED),
    State("人核对后没入账", "held", "express.confirmed_not_entered", void=CLEARED),
    State("已断开", "detached", "express.disconnected"),
]
VOIDING, VOID_STOPPED, VOID_DONE = "作废排队", "作废没做成", "作废做成"
for _key, _state, _reason, _other in (("已写入", "written", "", False), ("对不上", "mismatch", "", False), ("迟到写成", "held", MOVED, False), ("已写入·在另一本", "written", "", True)):
    for _step, _void_state, _led in ((VOIDING, "queued", EXPRESS_ONLY), (VOID_STOPPED, "held", EXPRESS_ONLY if _key == "迟到写成" else LEDGERS), (VOID_DONE, "voided", EXPRESS_ONLY)):
        STATES.append(State(f"{_key}·{_step}", _state, _reason, docnum="N1", other=_other, wrote="other" if _other else "yes", only=("stock",), led=_led,
                            void_state=_void_state, novoid="只有 ERP 已作废才有作废栏"))
STATES.append(State(f"已写入·没单号·{VOID_STOPPED}", "written", wrote="yes", only=("stock",), void_state="held", novoid="只有 ERP 已作废才有作废栏"))
# 公司改接 MR.ERP 以前写进 Express 的，之后才在 ERP 作废：Express 那边照样排作废，和 MR.ERP 的账本无关
for _step, _void_state in ((VOIDING, "queued"), (VOID_STOPPED, "held"), (VOID_DONE, "voided")):
    STATES.append(State(f"改接前写进 Express·{_step}", "written", docnum="N1", wrote="other", only=("stock",), led=MRERP_ONLY, void_state=_void_state,
                        novoid="只有 ERP 已作废才有作废栏", before_switch=True))
# 要写进另一本、还没写进去的：没写进去的每一种状态都有（用户 12-30：结存只反映现用账套，D-277）
OTHER, DATED = "·要写进另一本", "·没记哪本、日期在别的年度"
for _state in [state for state in STATES if state.state in ("queued", "held", "failed") and state.wrote in ("no", "unknown") and not state.void_state]:
    for _suffix, _how in ((OTHER, {"other": True}), (DATED, {"dated": True})):
        STATES.append(State(_state.key + _suffix, _state.state, _state.reason, wrote=_state.wrote, only=_state.only, led=_state.led, void=_state.void, novoid=_state.novoid, **_how))
BY_KEY = {state.key: state for state in STATES}


def plain(state):
    """不分写哪本时是哪一种状态。"""
    return state.key.replace(OTHER, "").replace(DATED, "")


def unreachable(name, led, state, void, inside, time) -> str:
    """走不到（或没有这种）的原因；走得到回空。"""
    family = SHAPES[name][3]
    if led == "MR.ERP" and family == "count":
        return "没有这种：旧盘点单不写 MR.ERP"
    if led == "MR.ERP" and family == "pos":
        return "没有这种：只给接 Express 的公司合日汇总"
    if led not in state.led or state.only and family not in state.only:
        return "没有这种状态"
    if state.nolink:
        return "" if time == "接上后" else "没有接上时刻，不分前后"
    if led == "MR.ERP" and time == "接上那一刻":
        return "MR.ERP 的接上时刻在选账套时记，早于之后建的单"
    if state.before_switch and time in LATE_TIMES:
        return "写进 Express 的时候还没接 MR.ERP"
    if not void and time == "单在接上前、作废在后":
        return "没作废，不分作废时刻"
    if family == "till" and state.key != NONE:
        return "小票自己没有写账状态，记在日汇总 / 退货单上"
    if family in ("till", "pos") and time == "接上那一刻":
        return "收银只收接上之后卖的"
    if family == "pos" and state.key == NONE:
        return "日汇总空着 = 一天全退，流水本身抵消"
    if void:
        if family == "pos":
            return "进了日汇总 / 退货单的小票不能作废"
        if family == "count" and state.state:
            return "盘点进了写账，它生成的单不能单独作废"
        if state.void:
            return state.void
        if led == "Express" and family != "stock" and plain(state) in ("正在写", "领走后租约过了"):
            return "采购 / 销售正在写的不许作废；租约过了的先收成结果不明"
        if led == "MR.ERP" and (plain(state) in ("正在写", "领走后租约过了") or state.reason == MOVED):
            return CLEARED
        if family == "stock" and state.wrote in ("yes", "other") and state.void_state is None and state.key != "迟到写成·写时 ERP 已作废":
            return "出入库作废一定记作废栏"
    elif state.novoid:
        return state.novoid
    if state.key == "迟到写成·写时 ERP 已作废" and family in ("pos", "count"):
        return "它们没有作废"
    if state.key == "已断开" and time in LATE_TIMES:
        return "断开清空接上时刻，再接上的一定更晚"
    if led == "Express" and time not in LATE_TIMES and (plain(state) in ("停下待处理", "撤回", "人核对后没入账") or state.key == "排队" + OTHER):
        return "断开时标成「已断开」"
    if inside and state.key.endswith(VOID_DONE) and not state.before_switch:
        return "Express 作废过的单不能恢复，只能另录"
    return ""


def should(name, led, state, void, inside, time) -> int:
    """准绳（主会话 12-30）：接上账本后以账本为准。"""
    ledger, late, family = int(inside), time in LATE_TIMES, SHAPES[name][3]
    if state.nolink:
        return ledger
    if state.void_state == "queued" and state.wrote == "yes" and inside and time != "都在接上前":
        return 0   # 唯一例外：系统正在这一本里排队作废，ERP 已不要它
    if inside or void or state.other or state.dated:   # 写进别的那本的：现用这本里没有就是没有
        return ledger
    if family == "till":
        return int(late)
    if state.state in ("queued", "held", "failed") and state.wrote != "yes":
        return int(late)
    return 0


# 与准绳不同（或准绳没说）而留着的，每一类都断言现在的数；此外一格都不许不对
ACCEPTED_UNKNOWN = "用户 12-30 同意的现状：结果不明、其实已写进账本，多算一份"
ACCEPTED_TYPED = "用户 12-30 同意的现状：单还停着、人先在账本里补录，多算一份"
UNTIL_RECEIPT = "回执到之前的几分钟：回执到了归对"
UNCHANGED = "现行口径，未改"


def marked(name, led, state, void, inside, time):
    """→ (标记, 现在几份)；不是这几类回 ``None``。"""
    late, family = time in LATE_TIMES, SHAPES[name][3]
    if state.nolink or (state.other or state.dated) and state.void_state is None:
        return None
    if inside and not void and late:
        if state.key == "正在写":
            return UNTIL_RECEIPT, 2
        if state.key in ("结果不明", "领走后租约过了"):
            return ACCEPTED_UNKNOWN, 2
        if family == "till" or state.state in ("queued", "held", "failed") and state.wrote in ("no", "other"):
            return ACCEPTED_TYPED, 2
    if state.void_state == "queued" and state.wrote == "yes" and not inside and time != "都在接上前":
        return UNTIL_RECEIPT, -1
    if inside or void:
        return None
    if family == "till" and led == "MR.ERP" and late:
        return UNCHANGED + "：收银小票不写进 MR.ERP", 1
    if state.key == "结果不明·代录录进另一本" and late:
        return UNCHANGED + "：代录录进另一本、单还停着", 1
    if state.state == "queued" and not late:
        return UNCHANGED + "：接上前排的、重新接上后仍会写", 0
    return None


def cells():
    for led in LEDGERS:
        for name in SHAPES:
            for state in STATES:
                for void in (False, True):
                    for inside in (False, True):
                        for time in TIMES:
                            yield name, led, state, void, inside, time
