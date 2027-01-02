# -*- coding: utf-8 -*-
"""代录离线回放用：假 Express（实现 ``Desk`` 同一个 ``act`` 接口）、假账套（``Book`` 接口）、假模型站点（``transport``）。

按试点 31516fff 在服务器版 69EXP\\test 上实测的录法，模拟执行器要面对的事（不是 Express 的仿真）：
- 菜单：先单独按 Alt 再按数字；单据窗口开着时 Alt+数字 弹 Message#.40；Ctrl+F4 关单据窗口；给了 ``menus``（菜单树，同
  ``menu_tree`` 的形状）时按真菜单找命令号（``menu.resolve``，同后台做法），``menu_forms`` 是命令号 → 单种、``menu_titles``
  是命令号 → 窗口里的单据名（定制菜单开出的窗口名可能不同）；
- 工具栏命令号（新建 / 保存 / 取消 / 作废），编辑中「保存」才亮，灰的命令拒绝；
- 表头按回车逐格跳（标签顺序照实测）；单号格新建后是「前缀**NEW**」（赊销 / 现销先只显示前缀，录了客户才带 NEW）；
  日期打「日/月/佛历两位年」，格子里读出来是公历 yyyymmdd；对方码不存在回车弹选择框；
  价格类型跟对方主档变（inject「incl_party:X」= 这家默认含税）；
- 明细表格回车进不去，要 grid_click；单位框里回车是跳到「倍数」格，要按「ตกลง」；
- 已有明细时按 Esc 或「取消」会直接存档（陷阱）；保存后单号变正式号；作废要确认框按「ตกลง」；
- 弹窗：单位框、4079 / 4108（提醒）、1029（对方单号已存在）、陌生弹窗、4224（负库存拦）、-70（崩）；
- Express 无响应（12-04 706 定因）：inject「hung_lock_at:party」= 供应商 / 客户回车后弹锁重试框、Express 无响应这么多次等待
  （框没有标题、只读到按钮字「ยกเลิกการทำงาน」，其余靠结构 ``kids``；回复带 ``hung``；发键 / 发字被拒 ``Hung``；读格子回空）；
  「hung_no_box:party」= 同样无响应但没有新框；「hung_on_type:<值>」= 打这个值打到一半 Express 无响应（只落下第一个字）；
  「box_on_open」/「box_after_new」= 开单据窗口 / 新建之后弹 -330 授权框。无响应期间被要截图记一次 ``shots_while_hung``；
- 时钟：``clock()`` 随假等待前进（引擎的等待时限按它算，测试不真等）。
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import struct
import zlib
from decimal import Decimal
from typing import Dict, List, Optional

from companion.express_operator import menu as M
from companion.express_operator.desk import Away, Hung, Refused, run
from companion.express_operator.draft import Draft, Line, money
from companion.secret_store import ExpressSettings

NEW, SAVE, CANCEL, VOID = 53504, 53507, 53512, 53515
GRID_COLS = ["item", "loc", "qty", "price", "disc", "amount"]
PARTY = {"RR": "ผู้จำหน่าย", "HP": "ผู้จำหน่าย", "IV": "รหัสลูกค้า", "HS": "รหัสลูกค้า"}
DATES = {"วันที่", "ลวท."}
PRICE = "ประเภทราคา"
PRICE_TEXT = {"0": "0 - ไม่มี VAT", "1": "1 - รวม VAT", "2": "2 - แยก VAT"}
PARTIES = ("P001", "P002", "5001", "CASH", "นาย\xa0ทดสอบ")
ITEMS = ("501780", "500310", "501871")
DEPT = "แผนก"
DEPARTMENTS = ("01", "02", "ขาย2")  # 部门主档（泰文码同 T9PAISAR 的「ขาย2」）


def tiny_png() -> str:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\0\xff\xff\xff")) + chunk(b"IEND", b""))
    return base64.b64encode(png).decode()


def _tokens(spec: str) -> List[str]:
    out, i, prefix = [], 0, ""
    while i < len(spec):
        ch = spec[i]
        if ch in "+^%":
            prefix += ch
            i += 1
            continue
        if ch == "{":
            end = spec.index("}", i)
            name = spec[i + 1:end].split(" ")
            out += [prefix + "{" + name[0].upper() + "}"] * (int(name[1]) if len(name) > 1 else 1)
            i = end + 1
        else:
            out.append(prefix + ch)
            i += 1
        prefix = ""
    return out


def _date_text(typed: str) -> str:
    try:
        d, m, y = typed.strip().split("/")
        return dt.date(int(y) + 2500 - 543, int(m), int(d)).strftime("%Y%m%d")
    except (ValueError, TypeError):
        return typed


def express_settings(account_dir: str, *, exe: str = "", company: str = "x", account_set: str = "TEST") -> ExpressSettings:
    """测试用真实的 Express 设置（``secret_store.ExpressSettings``，写账线交给代录的就是它，不带站点与令牌）。"""
    return ExpressSettings(method="dbf", express_root="", express_exe=exe, account_dir=account_dir,
                           account_company=company, account_set=account_set, account_set_row=0)


def samples() -> List[Draft]:
    """四种单各一张（码是虚构的，只在假 Express 里用）。"""
    return [
        Draft("S-RR-1", "RR", "2026-10-20", "P001", [Line("501780", "5", "120.00"), Line("500310", "2", "35.50", "02")],
              ref_no="INV-7781"),
        Draft("S-HP-1", "HP", "2026-10-21", "P002", [Line("501871", "1", "999.00")], ref_no="RC-1102"),
        Draft("S-IV-1", "IV", "2026-10-22", "5001", [Line("501780", "3", "180.00")]),
        Draft("S-HS-1", "HS", "2026-10-23", "CASH", [Line("500310", "4", "53.50")], vat_included=True),
    ]


class _BackgroundKeys:
    """后台做法的按键层（``bg_desk.BackgroundDesk`` 的 ``sendkeys`` / ``key_combo`` 原样）落到假 Express：全选 → 选中整格，
    一个虚拟键 → 那个键，一个字 → 打这个字。后台会拒绝的串（修饰键组合）在这里一样拒绝。"""

    def __init__(self, sim: "FakeExpress"):
        from companion.express_operator import bg_desk
        from companion.express_operator.win32_desk import VK

        names = {code: name for name, code in reversed(list(VK.items()))}

        class Keys(bg_desk.BackgroundDesk):
            def __init__(self):
                pass

            def _select_all(self):
                sim.select_all = True

            def _press(self, vk):
                sim._key_token("{%s}" % names[vk])

            def type_any(self, text):
                for ch in text:
                    sim._key_token(ch)

        self._keys = Keys()

    def sendkeys(self, spec: str) -> None:
        self._keys.sendkeys(spec)

    def key_combo(self, text: str, repeat: int = 1) -> None:
        self._keys.key_combo(text, repeat)


class FakeExpress:
    def __init__(self, recipe_data: Dict, *, inject: Optional[Dict] = None, readable: str = "win32",
                 parties=PARTIES, items=ITEMS, company: str = "บริษัท ทดสอบ จำกัด", exe: str = "",
                 menus: Optional[List[Dict]] = None, menu_forms: Optional[Dict[int, str]] = None,
                 menu_titles: Optional[Dict[int, str]] = None, background: bool = False):
        self.data = recipe_data
        # 后台做法（``bg_desk.BackgroundDesk``）：按键串先过后台真正的解析（全选、逐键、拒绝修饰键组合），再交给这里
        self.background = _BackgroundKeys(self) if background else None
        self.readable = readable
        self.inject = inject or {}
        self.parties, self.items, self.company, self.exe = set(parties), set(items), company, exe
        self.departments = set(DEPARTMENTS)
        self.warehouses = {"01", "02"}
        self.menu_active, self.menu = False, []
        self.menus, self.menu_forms, self.menu_titles = menus, dict(menu_forms or {}), dict(menu_titles or {})
        self.menu_sent: List[int] = []  # 按真菜单发出的命令号
        self.form_name = ""  # 窗口里的单据名（空 = 配方标题）
        # 单据窗口最大化时主窗口标题「Express Accounting - X - [X]」；没最大化时「Express Accounting - X」（12-20 测试机 1）
        self.maximized = True
        # 批次前就开着的别的子窗口（用户自己开的），压在当前单据窗口下面：[{"name": 标题, "editing": 有没有没存的内容}]（12-20）
        self.under: List[Dict] = []
        self.can_activate = False
        self.holding = 0   # CC 自己那张开在哪个窗口（桌面层 ``WindowsDesk.ours``，D-291）
        self.on_key = lambda: None   # 每个键发出去之前（一串键的中间也是）：人正好在这时动手
        self.covered = False   # 当前单据窗口被人另开的、只是在看的窗口盖住了
        self.form: Optional[str] = None
        self.editing = False
        self.head: Dict[str, str] = {}
        self.grid: List[Dict[str, str]] = []
        self.focus = None
        self.select_all = False
        self.dialogs: List[Dict] = []
        self.hwnd_seq = 500
        self.alive = True
        self.sold = set()
        self.counters: Dict[str, int] = {}
        self.book: Dict[str, List[Dict]] = {"APTRN": [], "ARTRN": [], "STCRD": [], "ISVAT": [], "GLJNL": []}
        self.refs = set()
        self.cursor = [0, 0]
        self.box_active, self.unit_before = False, None  # 单位框以为自己是不是激活的；后台打了字、Express 却没当成换了单位（原来的单位）
        self.unit_code, self.unit_mult, self.unit_defaults = "", "1.000", {}  # 物料 → 表单默认带出的（单位，系数）
        self.visible_rows, self.top_row = 6, 0
        self.carried: Dict[str, str] = {}
        self.foot: Dict[str, str] = {}
        self.party_rates: Dict[str, str] = {}  # 供应商档上的税率（没写的 7）
        self.trap_saves = 0
        self.esc_pressed = 0
        self.log: List[str] = []
        # 慢的 Express（11-01 录制机：另开着一个 Express 时第一次开表单、存档都比平常慢）：inject「slow_form」「slow_save」
        # = 还要等几次（engine 的 wait）表单标题才出来 / 存档才落下
        self.form_delay = 0
        self.save_delay = 0
        self.now = 0.0  # 假时钟（秒）：只有等待让它前进
        self.hung_left = 0  # 还要无响应几次等待
        self.after_hung = None  # 恢复响应时接着做的事（锁放开后 Express 接着处理回车）
        self.shots_while_hung = 0
        self.lost_chars: List[str] = []  # 无响应时没送到的字

    def clock(self) -> float:
        return self.now

    def hung(self) -> bool:
        return self.hung_left > 0

    def _go_hung(self, waits: int, after=None, box: bool = False) -> None:
        self.hung_left, self.after_hung = int(waits), after
        if box:  # 锁重试框：没有标题栏，字一个都读不到（Express 不处理消息），只有结构
            self.dialog("hlock", "", "", buttons=())

    # ── 画面 ───────────────────────────────────────────────────────────────
    def labels(self) -> List[str]:
        return self.data["forms"][self.form]["header"]["labels"] if self.form else []

    def docnum_label(self) -> str:
        return self.data["forms"][self.form]["docnum_label"]

    def title(self) -> str:
        if self.dialogs:
            return self.dialogs[-1]["title"]
        if self.form and not self.form_delay:
            name = self.form_name or self.data["forms"][self.form]["title"]
            return f"Express Accounting - {name} - [{name}]" if self.maximized else f"Express Accounting - {name}"
        if self.under:
            name = self.under[-1]["name"]
            return f"Express Accounting - {name} - [{name}]" if self.maximized else f"Express Accounting - {name}"
        return "Express Accounting"

    def dialog(self, name: str, title: str, text: str, buttons=("ตกลง",), after=None) -> None:
        self.hwnd_seq += 1
        self.dialogs.append({"hwnd": self.hwnd_seq, "name": name, "title": title, "text": text, "buttons": list(buttons),
                             "after": after})

    def windows(self) -> List[Dict]:
        if not self.alive:
            return []
        out = [{"hwnd": 100, "title": "Express Accounting", "cls": "Afx:400000:8", "rect": [0, 0, 1920, 1040],
                "owned": False, "texts": [] if self.hung() else [self.company], "hung": self.hung()}]
        for d in self.dialogs:
            if d["name"] == "hlock":  # 12-05 真机 706 复测实抓：#32770、约 464×270、一个取消钮 + 11 个 Static
                kids = [["Button", 155, 205, 145, 40]] + [["Static", 20 + 30 * i, 25 + 15 * i, 100, 20] for i in range(11)]
                # 无响应时不发消息的读法（InternalGetWindowText）只读到按钮字，标签与格子里的字都读不到（审查第 5 条）
                out.append({"hwnd": d["hwnd"], "title": "", "cls": "#32770", "rect": [420, 690, 880, 955], "owned": True,
                            "texts": ["ยกเลิกการทำงาน"], "buttons": ["ยกเลิกการทำงาน"], "kids": kids, "hung": True,
                            "read": "itext"})
                continue
            out.append({"hwnd": d["hwnd"], "title": d["title"], "cls": "#32770", "rect": [700, 400, 1200, 560],
                        "owned": True, "texts": [d["text"]] + ["&" + b for b in d["buttons"]],
                        "buttons": ["&" + b for b in d["buttons"]]})
        if self.exe:
            for w in out:
                w["exe"] = self.exe
        return out

    def incl(self) -> bool:
        return self.head.get(PRICE, "").startswith("1")

    def complete_rows(self) -> List[Dict]:
        return [r for r in self.grid if r.get("item") and r.get("qty") and r.get("price")]

    def totals(self) -> Dict[str, Decimal]:
        shown = sum((money(Decimal(r["qty"]) * Decimal(r["price"])) - Decimal(r.get("disc") or 0) for r in self.complete_rows()), Decimal(0))
        gross = shown - Decimal(self.foot.get("disc") or 0)
        party = self.head.get(PARTY[self.form], "").strip()
        rate = Decimal(self.foot.get("rate") or self.party_rates.get(party, "7")) / 100
        if self.head.get(PRICE, "").startswith("0"):  # ไม่มี VAT：不算税
            return {"net": gross, "vat": Decimal(0), "total": gross, "shown": shown}
        if self.incl():
            vat = money(gross * rate / (1 + rate))
            return {"net": gross - vat, "vat": vat, "total": gross, "shown": shown}
        vat = money(gross * rate)
        return {"net": gross, "vat": vat, "total": gross + vat, "shown": shown}

    def fields(self) -> List[Dict]:
        out = []
        if self.covered:
            return out
        for i, label in enumerate(self.labels()):
            out.append({"hwnd": 1000 + i, "cls": "ComboBox" if label == PRICE else "Edit",
                        "rect": [200, 100 + i * 30, 360, 128 + i * 30], "text": self.head.get(label, ""), "label": label})
        if self.form is None and self.under:   # 前台是人开着的窗口
            name = self.under[-1]["name"][:2]
            if name in self.data["forms"]:
                out.append({"hwnd": 1500, "cls": "Edit", "rect": [200, 100, 360, 128], "label": self.data["forms"][name]["docnum_label"],
                            "text": self.under[-1].get("docnum") or (f"{name}**NEW**" if self.under[-1]["editing"] else "")})
        if self.form:
            t = self.totals()
            for j, (label, key) in enumerate((("จำนวนเงิน", "shown"), ("%", "vat"), ("จำนวนเงินรวมทั้งสิ้น", "total"))):
                out.append({"hwnd": 2000 + j, "cls": "Edit", "rect": [1694, 800 + j * 34, 1852, 832 + j * 34],
                            "text": f"{t[key]:.2f}", "label": label})
            out += self.footer() + self.per_item_row()
        return out

    def footer(self) -> List[Dict]:
        """单头底部可以走到的格（12-22 原生记录）：采购 单头折扣 → 定金单 → 税率；赊销前面多一站送货地点（税率在销售表单上没有自己的标签）。"""
        party = self.head.get(PARTY[self.form], "").strip()
        rate = self.foot.get("rate", self.party_rates.get(party, "7.00"))
        cells = [("หักส่วนลด", self.foot.get("disc", "")), ("หักเงินมัดจำ", "AE")]
        if self.form in ("IV", "HS"):
            cells.insert(0, ("สถานที่ส่งของ", self.foot.get("place", "")))
        if self.form in ("RR", "HP"):
            cells.append(("" if self.inject.get("per_item_vat") else "ภาษีมูลค่าเพิ่ม", rate))
        return [{"hwnd": 2100 + n, "cls": "Edit", "rect": [1200, 834 + n * 34, 1300, 866 + n * 34], "text": text, "label": label}
                for n, (label, text) in enumerate(cells)]

    def per_item_row(self) -> List[Dict]:
        """按商品记增值税的账套，底部多一行「แยกยอดเงิน 0.00 %= [免税额]」，税率那一行是「[7.00] %= [应税额] [税额]」（12-22 真机 NLTTEST）。"""
        if not self.inject.get("per_item_vat") or self.form not in ("RR", "HP"):
            return []
        top, t = self.footer()[-1]["rect"][1], self.totals()
        return [{"hwnd": 2200 + n, "cls": "Edit", "rect": [x, y, x + 120, y + 32], "text": f"{value:.2f}", "label": label}
                for n, (x, y, value, label) in enumerate(((1400, top - 34, 0, "0.00 %="), (1400, top, t["net"], "%="), (1694, top, t["vat"], "%=")))]

    def foot_key(self) -> str:
        return {"หักส่วนลด": "disc", "หักเงินมัดจำ": "deposit", "ภาษีมูลค่าเพิ่ม": "rate", "": "rate",
                "สถานที่ส่งของ": "place"}[self.footer()[self.focus[1]]["label"]]

    def focus_info(self) -> Dict:
        if self.dialogs:
            if self.focus == ("unit", "ok"):
                return {"hwnd": self.dialogs[-1]["hwnd"] + 2, "cls": "Button", "text": "ตกลง", "rect": [800, 520, 900, 550]}
            unit = self.focus and self.focus[0] == "unit"
            return {"hwnd": self.dialogs[-1]["hwnd"] + 1, "cls": "Edit", "text": "" if not unit else self.unit_code if self.focus[1] == "code" else self.unit_mult,
                    "rect": [800, 480, 900, 510] if self.focus == ("unit", "mult") else [800, 450, 900, 480]}
        if self.focus is None:
            return {"hwnd": 0, "cls": "", "text": "", "rect": None}
        if self.focus[0] == "foot":
            f = self.footer()[self.focus[1]]
            return {"hwnd": f["hwnd"], "cls": "Edit", "text": f["text"], "rect": f["rect"]}
        if self.focus[0] == "head":
            i = self.labels().index(self.focus[1])
            return {"hwnd": 1000 + i, "cls": "ComboBox" if self.focus[1] == PRICE else "Edit",
                    "text": self.head.get(self.focus[1], ""), "rect": [200, 100 + i * 30, 360, 128 + i * 30]}
        _, row, col = self.focus
        cell = self.grid[row].get(col, "") if row < len(self.grid) else ""
        top = 470 + (row - self._scrolled(row)) * 30
        if col == "no":  # 账套设了「允许插入明细行」（ISINFO.INSERTIT = Y）：最左多一栏可编辑的行号，窄
            return {"hwnd": 5000, "cls": "Edit", "text": cell, "rect": [50, top, 95, top + 28]}
        if col == "name":  # 品名可改的账套：品码与仓之间多停一格（12-20 测试机 1 NLTTEST，窗口小时这一栏很窄）
            return {"hwnd": 5000, "cls": "Edit", "text": cell, "rect": [242, top, 248, top + 28]}
        x = 100 + GRID_COLS.index(col) * 150
        return {"hwnd": 5000, "cls": "Edit", "text": cell, "rect": [x, top, x + 140, top + 28]}

    def _scrolled(self, row: int) -> int:
        """明细表只显示 ``visible_rows`` 行（12-22 真机 6 行）：焦点走到显示范围下面时滚屏，刚录完的那行到最上、新行在第二格。"""
        if row < self.top_row or row >= self.top_row + self.visible_rows:
            self.top_row = max(row - 1, 0)
        return self.top_row

    # ── 输入 ───────────────────────────────────────────────────────────────
    def _type(self, text: str) -> None:
        if self.dialogs:
            if self.dialogs[-1]["name"] == "unit" and self.focus == ("unit", "mult"):
                self.unit_mult = text if self.select_all else self.unit_mult + text
            elif self.dialogs[-1]["name"] == "unit" and self.focus == ("unit", "code"):
                # 换了单位：倍数取单位表的比率，不是这件物料的系数（12-22 原生记录）。后台打的字，单位框不以为自己激活时不当成换了单位：
                # 字在格里、倍数不变，按「ตกลง」又还原、弹 13（12-22 真机 RR2400204）
                if self.background and not self.box_active:
                    self.unit_before = self.unit_before or self.unit_code
                self.unit_code = text if self.select_all else self.unit_code + text
                self.unit_mult = self.unit_mult if self.unit_before else "0.0"
            self.select_all = False
            return
        if self.focus is None:
            return
        if self.focus[0] == "foot":
            key = self.foot_key()
            self.foot[key] = text if self.select_all else self.foot.get(key, "") + text
        elif self.focus[0] == "head":
            label = self.focus[1]
            if label == PRICE:
                self.head[label] = PRICE_TEXT.get(text[:1], self.head.get(label, ""))
            elif label == self.docnum_label():
                # 单号格（销售）：12 位的格式格，前缀锁着，从光标处往里插（12-23 真机 D-28）；全选重打也只落在前缀后面。
                # inject「docnum_free」= 前缀不锁
                cell, at = self._docnum_cell(), self.docnum_at
                if self.select_all:
                    cell, at = cell[:self._docnum_home()], self._docnum_home()
                self.head[label] = (cell[:at] + text + cell[at:])[:12].ljust(12)
                self.docnum_at = at + len(text)
            elif label in DATES and self.select_all:
                self.head[label] = _date_text(text)
            else:
                self.head[label] = ("" if self.select_all else self.head.get(label, "")) + text
        else:
            _, row, col = self.focus
            while len(self.grid) <= row:
                self.grid.append({})
            cell = self.grid[row]
            key = f"typo_{col}:{self.head.get(PARTY[self.form], '').strip()}"
            if key in self.inject:
                text = self.inject.pop(key)
            cell[col] = text if self.select_all else cell.get(col, "") + text
            if col == "no":
                cell[col] = cell[col][:3]  # 行号栏只收 3 个字（11-19 测试机2：品码读回「000」「53-」）
        self.select_all = False

    def _docnum_home(self) -> int:
        return 0 if self.inject.get("docnum_free") else 2

    def _docnum_cell(self) -> str:
        return self.head.get(self.docnum_label(), "").ljust(12)

    def _set_focus(self, focus) -> None:
        self.focus, self.docnum_at = focus, 2
        self.select_all = False

    def _enter(self) -> None:
        if self.dialogs:
            d = self.dialogs[-1]
            if d["name"] == "unit":
                if self.focus == ("unit", "ok"):
                    return
                if self.focus != ("unit", "mult"):
                    self.focus, self.select_all = ("unit", "mult"), True
                elif float(self.unit_mult or 0):  # 倍数 0 回车不放行
                    if self.background and not self.box_active:  # 后台发的回车只把焦点移到「ตกลง」钮、框不关（12-22 真机包 4）；真键盘回车关框
                        self.focus = ("unit", "ok")
                    else:
                        self._press(d, "ตกลง")
                return
            if d["name"] != "picker":
                self._press(d, d["buttons"][0])
            return
        if self.focus is None:
            return
        if self.focus[0] == "foot":
            last = self.focus[1] + 1 >= len(self.footer())
            self._set_focus(None if last else ("foot", self.focus[1] + 1))
            return
        if self.focus[0] == "head":
            label = self.focus[1]
            order = self.labels()
            if label == self.docnum_label() and self.head.get(label, "")[2:].strip() and "NEW" not in self.head[label]:
                number = self.head[label].rstrip()
                self.head[label] = number[:2] + number[2:].replace(" ", "0")  # 离开单号格：中间空着的位补 0（12-23 真机 D-28）
                if self.head[label][2:].isdigit():  # 纯数字的补到 7 位（12-23 真机：IV997 → IV0000997）
                    self.head[label] = number[:2] + self.head[label][2:].zfill(7)
                self.head[label] += self.inject.get("docnum_tail", "")
            if label == PARTY[self.form]:
                code = self.head.get(label, "").strip()
                for key, box in (("hung_lock_at:party", True), ("hung_no_box:party", False)):
                    if key in self.inject:  # 回车后 Express 查对方主档要加锁、无响应；锁放开后接着处理这一下回车
                        self._go_hung(self.inject.pop(key), after=self._enter, box=box)
                        return
                if "lock_at:party" in self.inject:  # 12-05 真机 706 复测：锁框读得到字、Express 有响应；放开后接着处理回车
                    self.lock_left, self.after_lock = int(self.inject.pop("lock_at:party")), self._enter
                    self.dialog("lock", "", "ไฟล์ APMAS กำลังพยายามล็อค... เรคคอร์ด 706 ข้อมูลมีผู้อื่นใช้งานอยู่",
                                buttons=("ยกเลิกการทำงาน",))
                    return
                if f"party:{code}" in self.inject:
                    self.dialog("unknown", "ExpressI", self.inject.pop(f"party:{code}")["text"])
                if code not in self.parties:
                    self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "เพิ่ม <Alt+&A>"))
                    return
                if f"incl_party:{code}" in self.inject:
                    self.head[PRICE] = PRICE_TEXT["1"]
                if self.form in ("IV", "HS") and not self.head[self.docnum_label()][2:].strip():
                    self.head[self.docnum_label()] = f"{self.form}**NEW**"
            if label == DEPT and self.head.get(DEPT, "").strip() and self.head[DEPT].strip() not in self.departments:
                # 码不在部门主档：弹部门选择框（12-18 实录 d08，同配方 picker）
                self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "ค้นหา", "เพิ่ม <Alt+&A>"))
                return
            if label == "วันที่" and "period_outside" in self.inject:
                self.dialog("70", "Message#. 70", "วันที่ไม่อยู่ในงวด")
            if label == "เลขที่บิล":
                ref = self.head.get(label, "").strip()
                if ref and ref in self.refs:
                    self.dialog("1029", "Message#. 1029", f"รหัส '{ref}' นี้มีอยู่แล้ว")
            nxt = order.index(label) + 1
            if nxt < len(order) and order[nxt] == self.inject.get("skip_label"):
                nxt += 1  # 光标不经过这一格
            self._set_focus(("head", order[nxt]) if nxt < len(order) else ("foot", 0))
            return
        _, row, col = self.focus
        cell = self.grid[row] if row < len(self.grid) else {}
        if col == "no":  # 行号栏回车走到品码栏；空行的品码格这时填满空格（11-20 测试机2 实录：20 个空格，存档时当品码去查）
            if not cell.get("item"):
                cell["item"] = " " * 20
            self._set_focus(("grid", row, "item"))
            return
        if col == "item":
            if cell.get("item") not in self.items:
                self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "เพิ่ม <Alt+&A>"))
                return
            if f"block_item:{cell.get('item')}" in self.inject:
                self.dialog("neg", "Message#. 4224", "ยอดคงเหลือของสินค้าติดลบ")
            cell.setdefault("loc", "01")
            if self.inject.get("late_item"):  # 慢的 Express：品码回车后焦点过几次等待才离开品码格
                self.item_delay = int(self.inject.pop("late_item"))
                self.after_item = (row, "name" if "name_column" in self.inject else "loc")
                cell.setdefault("name", self.inject.get("name_column", ""))
                self._prewrite()
                return
            if "name_column" in self.inject:  # 值 = 主档品名：品码回车带出品名并停在这一格
                cell["name"] = self.inject["name_column"]
            self._set_focus(("grid", row, "name" if "name_column" in self.inject else "loc"))
            if row == 0 and self.form:
                self._prewrite()
        elif col == "name":
            self._set_focus(("grid", row, "loc"))
        elif col == "loc":
            if cell.get("loc", "").strip() not in self.warehouses:  # 仓库表里没有这个码：弹查找框（同 picker）
                self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "ค้นหา"))
                return
            self._set_focus(("grid", row, "qty"))
        elif col == "qty":
            def after_unit():
                party = self.head.get(PARTY[self.form], "")
                if self.form in ("IV", "HS") and (party, cell.get("item")) not in self.sold:
                    self.sold.add((party, cell.get("item")))
                    self.dialog("4079", "Message#. 4079", "ลูกค้ารายนี้ไม่เคยซื้อสินค้านี้")
                if f"deposit:{party}" in self.inject and not getattr(self, "deposit_asked", False):
                    self.deposit_asked = True   # 这个对方有没冲完的定金：问一次（12-22 云端真机 Message#. 4652）
                    self.dialog("4652", "Message#. 4652", "มีใบจ่ายมัดจำของผู้จำหน่ายรายนี้ค้างอยู่ จะนำมาตัดกับเอกสารนี้หรือไม่",
                                buttons=("ตกลง", "ยกเลิก"))
                if f"warn4108:{party}" in self.inject:
                    self.dialog("4108", "Message#. 4108", "คำเตือน! ไม่มีประวัติการซื้อจากผู้จำหน่ายรายนี้")
            self.unit_code, self.unit_mult = self.unit_defaults.get(cell.get("item"), ("ชน", "1.000"))

            def show_unit():
                self.dialog("unit", "ป้อนหน่วยนับที่ซื้อ", "หน่วยย่อยนับเป็น", buttons=("ตกลง", "ยกเลิก"), after=after_unit)
                self.dialogs[-1]["row"] = row
                self.box_active, self.unit_before = False, None
                self.focus, self.select_all = ("unit", "code"), True  # 光标一开始在可改的单位格（12-22 原生记录）

            # 慢的 Express：单位框过几次等待才弹，这之前光标还在数量格（inject「late_unit」= 还要等几次）
            self.unit_delay = int(self.inject.pop("late_unit", 0))
            if self.unit_delay:
                self.pending_unit = show_unit
            else:
                show_unit()
        elif col == "price":
            carried = self.carried.get(cell.get("item"))  # 上一张同对方同物料的折扣自动带进来（12-22 真机）
            if carried and not cell.get("disc"):
                cell["disc"] = carried
            self._set_focus(("grid", row, "disc"))
        elif col == "disc":
            self._set_focus(("grid", row, "amount"))
        else:
            self.grid.append({})
            self._set_focus(("grid", row + 1, "no" if self.inject.get("line_no_column") else "item"))

    def _prewrite(self) -> None:
        """录到第一行明细时 Express 先写一张金额 0 的单头占号（实测）；保存时才填金额。"""
        if self.head.get("_docnum"):
            return
        T = self.form
        self.counters[T] = self.counters.get(T, 0) + 1
        docnum = f"{T}{self.counters[T]:07d}"
        typed = self.head.get(self.docnum_label(), "").strip()
        if typed[2:].strip() and "NEW" not in typed:  # 单号格打了号就用它，流水不动
            docnum = typed
            self.counters[T] -= 1
        self.head["_docnum"] = docnum
        table = "APTRN" if T in ("RR", "HP") else "ARTRN"
        party_col, ref_col = ("SUPCOD", "REFNUM") if table == "APTRN" else ("CUSCOD", "YOUREF")
        dd = self.head.get("วันที่", "20261026")
        day = dt.date(int(dd[:4]), int(dd[4:6]), int(dd[6:8])) if dd.isdigit() and len(dd) == 8 else dt.date(2026, 1, 1)
        days = int(self.head.get("เครดิต", "").strip() or 0)
        self.book[table].append({"_row": len(self.book[table]), "_del": False, "DOCNUM": docnum, "DOCSTAT": "N",
                                 "PAYTRM": days, "DUEDAT": (day + dt.timedelta(days=days)).isoformat(),
                                 "DOCDAT": day.isoformat(), party_col: self.head.get(PARTY[T], "").strip(),
                                 ref_col: self.head.get("เลขที่บิล" if table == "APTRN" else "อ้างอิง", "").strip(), "NETVAL": 0.0, "VATAMT": 0.0,
                                 "NETAMT": 0.0, "DEPCOD": self.head.get(DEPT, "").strip()})

    def _press(self, d: Dict, button: str) -> None:
        self.dialogs.remove(d)
        self.pressed = getattr(self, "pressed", []) + [(d["name"], button)]
        if d["name"] == "unit" and button == "ตกลง" and self.inject.get("no_unit"):
            self.dialogs.append(d)  # 物料没有单位：单位框不收，上面再压一个单位查找框（12-22 真机 NLTTEST PN00001）
            self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "ค้นหา"))
            return
        if d["name"] == "unit" and button == "ตกลง" and self.unit_before:
            self.unit_code, self.unit_mult, self.unit_before = self.unit_before, "0.0", None
            self.dialogs.append(d)
            self.dialog("13", "Message#. 13", "ยอดที่ใส่ต้องไม่ติดลบ หรือเท่ากับศูนย์")
            return
        if d["name"] == "unit" and button == "ยกเลิก":
            self._set_focus(("grid", d.get("row", 0), "qty"))
            return
        if d["name"] == "unit":
            if button == "ตกลง":
                self.grid[d.get("row", 0)].update(unit=self.unit_code, factor=self.unit_mult)
            if button == "ตกลง" and d.get("after"):
                d["after"]()
            self.focus, self.select_all = ("grid", d.get("row", 0), "price"), True
        elif d["name"] == "1312" and button == "ตกลง" and self.form is None and self.under and self.under[-1].get("asked"):
            self.discarded = getattr(self, "discarded", []) + [self.under.pop()["name"]]  # 用户没存的那张被丢掉了
        elif d["name"] == "1312" and button == "ตกลง":
            # 取消后单号格显示上一张已存的单（10-26 实机）
            last = self.counters.get(self.form, 0)
            self.editing, self.grid, self.focus = False, [], None
            self.head = {self.docnum_label(): f"{self.form}{last:07d}"} if last else {}
        elif d["name"] == "void" and button == "ตกลง":
            self._void()
        elif d["name"] == "lock" and self.inject.get("asks_after_lock_cancel"):
            # 12-31 真机 I4（销售单，等的是 ARMAS）：点掉锁框后作废没有停，过一会儿又弹出确认框；这期间「保存」亮着
            self.asks_late, self.lock_left, self.after_lock = int(self.inject.pop("asks_after_lock_cancel")), 0, None
        elif d["name"] == "4653":
            self._save()
        elif d["name"] == "choice":
            self.choice_answered = True
            self._save()
        elif d["name"] == "basis":
            self.basis_answered = True
            self.basis_button = button
            self._save()
        elif d["name"] == "smb":
            self.alive = False

    def _trap_save(self) -> None:
        self.trap_saves += 1
        self.save_delay = int(self.inject.pop("slow_trap", 0))  # 有明细时「取消」就是存档：慢的 Express 要等几次才落下
        if not self.save_delay:
            self._save()

    def ours(self, *, keys: bool = False) -> None:
        if self.holding and not (self.holding == 800 and self.form):
            raise Away("gone")
        if self.holding and keys and self.covered and not self.dialogs:
            raise Away("covered")

    def close_form_by_hand(self) -> None:
        """人关掉 CC 正在录的单据窗口，1312 按「ตกลง」丢掉没存的。"""
        self.form, self.editing, self.grid, self.focus, self.dialogs = None, False, [], None, []

    def choose_company_by_hand(self) -> None:
        """人关掉单据窗口、点开「选公司」：停在公司列表，回车选中第一行（D-291，12-31 真机）。"""
        self.close_form_by_hand()
        self.dialog("companies", "", "ชื่อข้อมูล", buttons=("ตกลง", "ยกเลิก", "ค้นหา", "เรียงใหม่ <Tab>"))

    def _key_token(self, token: str) -> None:
        self.on_key()
        self.ours(keys=True)
        name = token.lstrip("+^%")
        if self.menu_active and len(name) == 1 and name.isalnum():
            self.menu.append(name)
            for doc_type, spec in self.data["forms"].items():
                if self.menu == [str(k) for k in spec["menu"]]:
                    self.form, self.editing, self.menu_active, self.menu = doc_type, False, False, []
                    self.head, self.grid, self.focus = {}, [], None
                    if self.inject.pop("box_on_open", None):  # 开单据窗口就弹授权框（-330）
                        self.dialog("330", "Message#. -330", "ไม่สามารถใช้งานได้ -330")
            return
        if token.startswith("%") and len(token) == 2:
            if self.form:
                self.dialog("40", "Message#. 40", "กรุณาสร้างแบบฟอร์มจากต้นฉบับ")
            else:
                self.menu_active, self.menu = True, [name]
            return
        if self.focus and self.focus[0] == "head" and self.focus[1] == self.docnum_label() \
                and name in ("{HOME}", "{RIGHT}", "{DEL}", "{DELETE}") and not self.dialogs:
            if name == "{HOME}":
                self.docnum_at, self.select_all = self._docnum_home(), False
            elif name == "{RIGHT}":
                self.docnum_at, self.select_all = min(self.docnum_at + 1, 12), False
            else:
                cell = self._docnum_cell()
                self.head[self.focus[1]] = (cell[:self.docnum_at] + cell[self.docnum_at + 1:]).ljust(12)
        elif name == "{ENTER}" or name == "{TAB}":
            self._enter()
        elif name == "{ESC}":
            self.esc_pressed += 1
            if self.dialogs:
                self.dialogs.pop()
            elif self.editing and self.grid:
                self._trap_save()
        elif name == "{RIGHT}":
            self.select_all = False
        elif name in ("{HOME}", "{END}"):
            self.select_all = True
        elif name in ("{DEL}", "{DELETE}"):
            if self.focus and self.focus[0] == "head" and self.select_all:
                self.head[self.focus[1]] = ""
            elif self.focus and self.focus[0] == "grid" and self.select_all and not self.inject.get("no_delete"):
                self.grid[self.focus[1]][self.focus[2]] = ""
            elif self.focus and self.focus[0] == "foot" and self.select_all:
                self.foot[self.foot_key()] = ""
            self.select_all = False
        elif len(name) == 1:
            self._type(name)

    def _command(self, cmd: int) -> None:
        if self.dialogs:
            raise Refused("dialog open")
        if cmd == NEW and self.form and not self.editing:
            self.editing, self.grid = True, []
            self.head = {label: "" for label in self.labels()}
            self.foot = {}
            self.head["วันที่"] = "20261026"
            self.head[self.docnum_label()] = self.form if self.form in ("IV", "HS") else f"{self.form}**NEW**"
            self.head[PRICE] = PRICE_TEXT["1"] if self.form == "HS" else PRICE_TEXT["2"]
            # 单据簿设了默认部门：新建时部门格预填它（12-18 实录 b08）；inject「dept_default」
            self.head[DEPT] = self.inject.get("dept_default", "")
            self._set_focus(("head", self.labels()[0]))
            if self.inject.pop("box_after_new", None):  # 新建就弹授权框（-330）
                self.dialog("330", "Message#. -330", "ไม่สามารถใช้งานได้ -330")
        elif cmd == SAVE and self.editing and self.inject.get("lock_on_save") and not getattr(self, "lock_left", 0):
            # 12-03 X0 实机：另一台电脑正存同一对方的单、持着 APMAS 的行锁，Express（VFP）弹锁重试框、自己一直重试，
            # 对方存完框自己消失、接着存。只有「ยกเลิกการทำงาน」钮
            self.lock_left = int(self.inject.pop("lock_on_save"))
            self.dialog("lock", "", "ไฟล์ APMAS กำลังพยายามล็อค... เรคคอร์ด 706 ข้อมูลมีผู้อื่นใช้งานอยู่", buttons=("ยกเลิกการทำงาน",))
        elif cmd == SAVE and self.editing:
            self.save_delay = int(self.inject.pop("slow_save", 0))
            if not self.save_delay:
                self._save()
        elif cmd == CANCEL and self.editing and self.inject.get("hung_on_cancel"):
            # 取消让 Express 忙几秒（无响应）、忙完才弹 1312（关 Express 前收尾时的样子）
            self._go_hung(self.inject.pop("hung_on_cancel"), after=lambda: self._command(CANCEL))
        elif cmd == CANCEL and self.editing:
            if self.complete_rows():
                self._trap_save()
            else:
                self.dialog("1312", "Message#. 1312", "กรุณายืนยัน เพื่อยกเลิกการเพิ่มหรือแก้ไข", buttons=("ตกลง", "ยกเลิก"))
        elif cmd == VOID and self.inject.get("lock_on_void"):
            self.lock_left, self.after_lock = int(self.inject.pop("lock_on_void")), lambda: self._command(VOID)   # 别人正在改这张（12-24 真机）：锁框一直重试，到不了确认框
            self.dialog("lock", "", "ไฟล์ APTRN กำลังพยายามล็อค... เรคคอร์ด 124 ข้อมูลมีผู้อื่นใช้งานอยู่", buttons=("ยกเลิกการทำงาน",))
            self.reads_late = bool(self.inject.pop("lock_reads_late", False))   # 01-02 真机（D-310）：锁框弹着时读窗口超时，这一批的回复带 hung
        elif cmd == VOID and self.inject.get("slow_void"):
            self.asks_late = int(self.inject.pop("slow_void"))   # Express 慢：确认框过一会儿才弹（实测 6–35 秒）
        elif cmd == VOID and not self.editing and self.form and self.head.get(self.docnum_label(), "")[2:].isdigit():
            self.dialog("void", "ExpressI", "กรุณาเลือกตกลง เพื่อยืนยันให้ยกเลิกเอกสาร", buttons=("ตกลง", "ยกเลิก"))

    def _save(self) -> None:
        if self.inject.get("below_cost", 0) > 0:  # 每个低于成本的行弹一次（12-22 真机 4653）
            self.inject["below_cost"] -= 1
            self.dialog("4653", "Message#. 4653", "คำเตือน!  ขายสินค้าต่ำกว่าทุน...  รหัสสินค้า  [4224]  ราคาทุน 605", buttons=("ตกลง",))
            return
        if any(d["name"] == "lock" for d in self.dialogs):
            return  # 锁框是模态的：开着时什么键都存不了
        party = self.head.get(PARTY[self.form], "").strip()
        if any(r.get("item") and not r["item"].strip() for r in self.grid):
            # 有一行的品码格是一串空格（打开了却没录）：Express 存档时拿它去查，弹品码选择框（11-20 测试机2 item_missing 的真因）
            self.dialog("picker", "", "ค้นหา", buttons=("ตกลง", "ยกเลิก", "เพิ่ม <Alt+&A>"))
            return
        if f"crash_on_save:{party}" in self.inject:
            self.inject.pop(f"crash_on_save:{party}")
            self.dialog("smb", "ExpressI", r"Error -70 (90621) Reading File \\ACCSERVER\ACCOUNT\69EXP\TEST\STMAS.CDX")
            return
        if self.inject.get("odd_mid_save") and not getattr(self, "odd_shown", False):
            # 存档途中弹一个配方里没有的框：引擎认不出，单停在存档中途（11-12 实机是销项税口径框，11-13 已进配方）
            self.odd_shown = True
            self.dialog("odd", "ExpressI", "ข้อความที่ไม่รู้จักระหว่างบันทึก", buttons=("ตกลง", "ยกเลิก"))
            return
        if self.inject.get("choice_mid_save") and not getattr(self, "choice_answered", False):
            # 存档途中问一个配方里没有的业务选择（两个业务钮）：Express 这时已写下金额 0 的单头和明细行，分录与税还没写
            # （11-13 测试机2 半截单 IV0000045 的原生形状）。人答了才接着存完；Express 被关就停在这个半截状态
            self._prewrite()
            self._stock_rows()
            self.dialog("choice", "ExpressI", "เลือกวิธีบันทึกรายการนี้", buttons=("แบบ ก", "แบบ ข"))
            return
        if self.inject.get("sales_basis_on_save") and not getattr(self, "basis_answered", False):
            # 11-13 实机（测试机2 70EXP\\test）：有服务品的赊销单存档途中问服务品销项税口径，答了才接着存
            self.dialog("basis", "ExpressI", "ภาษีขายของสินค้าบริการในที่นี้เป็นแบบ", buttons=("เกณฑ์สิทธิ", "เกณฑ์เงินสด"))
            return
        if self.inject.get("basis_on_save") and not getattr(self, "basis_answered", False):
            # 10-29 实机：有服务品的赊购单存档途中问服务品进项税口径，答了才接着存
            self.dialog("basis", "ExpressI", "ภาษีซื้อของสินค้าบริการในที่นี้เป็นแบบ", buttons=("เกณฑ์สิทธิ", "เกณฑ์เงินสด"))
            return
        self.basis_answered = False
        self._prewrite()
        rows = self.complete_rows()
        docnum = self.head.pop("_docnum")
        t = self.totals()
        table = "APTRN" if self.form in ("RR", "HP") else "ARTRN"
        head = next(r for r in self.book[table] if r["DOCNUM"] == docnum)
        head.update({"DISCAMT": float(self.foot.get("disc") or 0), "VATRAT": float(self.footer()[-1]["text"]) if self.form in ("RR", "HP") else 7.0,
                     "NETVAL": float(t["net"]), "VATAMT": float(t["vat"]), "NETAMT": float(t["total"])})
        if getattr(self, "basis_button", ""):  # 答了服务品税口径框：照 Express 记进表头（เกณฑ์เงินสด → '2'，否则 '1'）
            head["SRV_VATTYP"] = "2" if self.basis_button == "เกณฑ์เงินสด" else "1"
            self.basis_button = ""
        self.refs.add(head.get("REFNUM", ""))
        self._stock_rows(docnum)
        if rows and t["vat"]:
            self.book["ISVAT"].append({"_row": len(self.book["ISVAT"]), "_del": False, "DOCNUM": docnum,
                                       "AMT01": float(t["net"]), "VAT01": float(t["vat"]),
                                       "DEPCOD": self.head.get(DEPT, "").strip()})
        self.book["GLJNL"].append({"_row": len(self.book["GLJNL"]), "_del": False, "VOUCHER": docnum})
        self.head[self.docnum_label()] = docnum
        self.editing, self.focus = False, None
        self.choice_answered = False
        if self.inject.get("odd_after_save"):  # 存好之后又弹一个配方里没有的框（单已完整入库）
            self.dialog("odd", "ExpressI", "ข้อความที่ไม่รู้จักหลังบันทึก")

    def _stock_rows(self, docnum: str = "") -> None:
        """明细行进 STCRD（存档时写；保存途中被问时已先写好，存完不重复写）。"""
        docnum = docnum or self.head.get("_docnum", "")
        if any(r["DOCNUM"] == docnum for r in self.book["STCRD"]):
            return
        self.saved_grid = [dict(r) for r in self.grid]
        for i, r in enumerate(self.complete_rows(), start=1):
            self.book["STCRD"].append({"_row": len(self.book["STCRD"]), "_del": False, "DOCNUM": docnum, "SEQNUM": str(i),
                                       "STKCOD": r["item"], "LOCCOD": r.get("loc", "01"), "TRNQTY": float(r["qty"]),
                                       "TQUCOD": r.get("unit", ""), "TFACTOR": float(r.get("factor") or 1),
                                       "XTRNQTY": float(Decimal(r["qty"]) * Decimal(r.get("factor") or 1)), "UNITPR": float(r["price"]),
                                       "DISC": r.get("disc", ""), "DISCAMT": float(r.get("disc") or 0),
                                       "TRNVAL": float(money(Decimal(r["qty"]) * Decimal(r["price"])) - Decimal(r.get("disc") or 0)),
                                       "DEPCOD": self.head.get(DEPT, "").strip()})

    def _void(self) -> None:
        docnum = self.head.get(self.docnum_label(), "")
        for table in ("APTRN", "ARTRN"):
            for r in self.book[table]:
                if r["DOCNUM"] == docnum:
                    r.update({"DOCSTAT": "C", "NETVAL": 0.0, "VATAMT": 0.0, "NETAMT": 0.0})
        for r in self.book["STCRD"] + self.book["ISVAT"]:
            if r["DOCNUM"] == docnum:
                r["_del"] = True
        self.log.append(f"void {docnum}")

    # ── Desk 接口 ──────────────────────────────────────────────────────────
    def do(self, a: Dict) -> Dict:
        op = a["do"]
        if op == "windows":
            return {"windows": self.windows()}
        if not self.alive:
            raise RuntimeError("Express not running")
        if op == "responsive":
            return {"hung": self.hung()}
        if op == "wait":
            if not a.get("ms"):
                return {}  # 只刷新、不等：时间没走
            self.now += int(a["ms"]) / 1000
            if self.hung_left:
                self.hung_left -= 1
                if not self.hung_left:  # 恢复响应：锁框消失，接着处理挂起的那一下
                    self.dialogs = [d for d in self.dialogs if d["name"] != "hlock"]
                    after, self.after_hung = self.after_hung, None
                    if after:
                        after()
                return {}
            if self.form_delay:
                self.form_delay -= 1
            if self.save_delay:
                self.save_delay -= 1
                if not self.save_delay:
                    self._save()
            if getattr(self, "asks_late", 0) > 0:
                self.asks_late -= 1
                if not self.asks_late:
                    self.dialog("void", "ExpressI", "กรุณาเลือกตกลง เพื่อยืนยันให้ยกเลิกเอกสาร", buttons=("ตกลง", "ยกเลิก"))
                    self.dialogs[-1]["late"] = True
            if getattr(self, "lock_left", 0) > 0:
                self.lock_left -= 1
                if not self.lock_left:  # 另一台存完：锁框自己消失，这边接着存（或接着处理挂起的那一下回车）
                    self.dialogs = [d for d in self.dialogs if d["name"] != "lock"]
                    after, self.after_lock = getattr(self, "after_lock", None), None
                    (after or self._save)()
            if getattr(self, "item_delay", 0):
                self.item_delay -= 1
                if not self.item_delay:
                    self._set_focus(("grid", *self.after_item))
            if getattr(self, "unit_delay", 0):
                self.unit_delay -= 1
                if not self.unit_delay:
                    self.pending_unit()
            return {}
        if self.hung():
            # 真 desk：发键 / 发命令前先问 Express（``WindowsDesk._gate``），无响应不发；截图先判无响应、不截
            if op in ("keys", "key", "type", "paste", "command", "dialog_button", "menu", "close_form", "grid_click",
                      "click"):
                raise Hung("express not responding")
            if op in ("screenshot", "zoom"):
                self.shots_while_hung += 1
                raise Hung("express not responding, screenshot skipped")
        if op == "front_form":
            return {"hwnd": self.do({"do": "editing_forms", "cmd": 0})["front"]}
        if op == "dialog_button" and self.dialogs and self.dialogs[-1]["name"] == "lock" and self.inject.get("lock_busy", 0) > 0:
            self.inject["lock_busy"] -= 1   # 重试锁的那一会儿 Express 不应答：这一下没点成（01-02 真机，无响应时有时无）
            raise Hung("express not responding")
        if op in ("ours", "dialog_button"):
            self.ours()
            if op == "ours":
                return {}
        if op in ("type", "paste", "press", "command", "close_form", "grid_click", "field_click", "find_document"):
            self.on_key()
            self.ours(keys=True)
        if op in ("us_layout", "maximize_main", "move", "mouse", "scroll", "drag"):
            return {}
        if op == "fit":
            self.fits = getattr(self, "fits", 0) + 1
            return {"moved": []}
        if op == "activate":
            return {"title": self.title()}
        if op == "box_active":
            self.box_active = bool(self.dialogs)
            return {"active": self.box_active}
        if op == "menu_tree":
            return {"tree": self.menus or []}
        if op == "menu" and self.menus is not None:
            cmd, _ = M.resolve(self.menus, [str(k) for k in a["path"]], str(a.get("name") or ""))
            self.menu_sent.append(cmd)
            if cmd in self.menu_forms:
                self.form, self.editing, self.head, self.grid, self.focus = self.menu_forms[cmd], False, {}, [], None
                self.form_name = self.menu_titles.get(cmd, "")
            return {"cmd": cmd}
        if op == "menu":
            self.do({"do": "key", "text": "alt"})
            for k in a["path"]:
                self._key_token(str(k))
            self.form_delay = int(self.inject.pop("slow_form", 0))
            return {}
        if op == "close_form":
            return self.do({"do": "key", "text": "ctrl+F4"})
        if op == "company_pick":  # 公司列表上选公司（行号 + 查找 + 确定）：记下怎么选的，进 inject["picked"] 给的那家公司
            self.picks = getattr(self, "picks", []) + [{k: a.get(k) for k in ("row", "name")}]
            self.dialogs = [d for d in self.dialogs if "เรียงใหม่ <Tab>" not in d["buttons"]]
            if self.inject.get("picked"):
                self.company = self.inject["picked"]
            return {"row": a.get("row"), "search": "ok"}
        if op == "login_fill":
            login = next((d for d in self.dialogs if a["title"] in d["title"]), None)
            if login is None:
                raise Refused("login window not found")
            self.logged_in_as = a["user"] if a["password"] == self.inject.get("password", "secret") else None
            self.dialogs.remove(login)
            if self.logged_in_as is None:
                self.dialog("login", a["title"], "รหัสผู้ใช้", buttons=("OK", "Cancel"))  # 密码不对：登录窗还在
                if self.inject.get("login_message"):
                    self.dialog("login_message", "Express", self.inject["login_message"], buttons=("OK",))
            self.login_fills = getattr(self, "login_fills", 0) + 1
            return {"sent": True}
        if op == "keys" and self.background:
            self.background.sendkeys(a["text"])
            return {}
        if op == "key" and self.background and a["text"].replace(" ", "").lower() not in ("alt", "ctrl+f4"):
            # Alt（后台不按）、Ctrl+F4（后台发关窗命令）由下面原来的假 Express 处理
            self.background.key_combo(a["text"], a.get("repeat", 1))
            return {}
        if op == "keys":
            for t in _tokens(a["text"]):
                self._key_token(t)
            return {}
        if op == "key":
            text = a["text"].lower()
            names = {"return": "{ENTER}", "enter": "{ENTER}", "escape": "{ESC}", "tab": "{TAB}", "home": "{HOME}",
                     "end": "{END}"}
            for _ in range(int(a.get("repeat", 1))):
                if text == "alt":
                    self.menu_active, self.menu = True, []
                elif text == "ctrl+f4" and self.form is None and self.under:
                    # 前台是批次前就开着的子窗口：有没存的内容先问 1312（按「ตกลง」才丢掉、关掉）
                    if self.under[-1].get("docnum"):   # 单头已落账：不问，直接关（D-283 原生对照：没录完的行丢，录完一行的存成真单）
                        self.lost = getattr(self, "lost", []) + [self.under.pop()]
                    elif self.under[-1]["editing"]:
                        self.dialog("1312", "Message#. 1312", "กรุณายืนยัน", buttons=("ตกลง", "ยกเลิก"))
                        self.under[-1]["asked"] = True
                    else:
                        self.under.pop()
                elif text == "ctrl+f4":
                    if self.editing and self.complete_rows():
                        self._trap_save()
                    elif self.editing:
                        self.dialog("1312", "Message#. 1312", "กรุณายืนยัน", buttons=("ตกลง", "ยกเลิก"))
                    else:
                        self.form = None
                else:
                    self._key_token(names.get(text.split("+")[-1], text.split("+")[-1]))
            return {}
        if op in ("type", "paste"):
            self.log.append(f"type {a['text']}")
            if self.inject.get(f"hung_on_type:{a['text']}"):  # 打到一半 Express 无响应：第一个字落下，后面的没送到
                waits = self.inject.pop(f"hung_on_type:{a['text']}")
                self._type(a["text"][:1])
                self.lost_chars += list(a["text"][1:])
                self._go_hung(waits)
                raise Hung("express not responding (typing)", partial=True)
            self._type(a["text"])
            return {}
        if op == "command":
            if a["cmd"] == SAVE and not self.editing:
                raise Refused("command disabled")
            self._command(a["cmd"])
            return {"cmd": a["cmd"]}
        if op == "toolbar":
            editing = self.under[-1]["editing"] if self.form is None and self.under else self.editing and not self.covered
            editing = editing or bool(getattr(self, "asks_late", 0)) or any(d["name"] == "void" and d.get("late") for d in self.dialogs)
            on = {NEW, CANCEL} | ({SAVE} if editing else {VOID})
            return {"buttons": [{"cmd": int(c), "enabled": int(c) in on} for c in a.get("cmds", [])]}
        if op == "fields":
            out = self.fields()
            if self.readable == "none" or self.hung():
                out = [dict(f, text="") for f in out]
            elif self.inject.get("blank_docnum") and self.form and not self.editing:
                # 存好以后单号格一时读不出字（11-01 录制机，存对的单被当成画面不对）
                out = [dict(f, text="") if f.get("label") == self.docnum_label() else f for f in out]
            return {"fields": out}
        if op == "state":
            f = self.focus_info()
            if self.readable != "win32" or self.hung():  # 无响应：读字超时、回空
                f = dict(f, text="")
            return {"fg": {"title": self.title(), "exe": "ExpressI.exe"}, "windows": self.windows(), "focus": f}
        if op == "field_click":
            hit = next((n for n, f in enumerate(self.footer()) if f["hwnd"] == a["hwnd"]), None)
            if hit is None or self.dialogs or not self.editing:
                raise Refused("no such field, or it is grey")
            if not self.inject.get("click_ignored"):
                self._set_focus(("foot", hit))
            return {"clicked": a["hwnd"]}
        if op == "grid_click" and self.focus and self.focus[0] == "foot" and self.foot_key() == "disc" and self.inject.get("disc_sticks"):
            self.inject["disc_sticks"] -= 1   # 12-24 真机赊销：填完单头折扣直接点明细，光标没离开折扣格
            return {"xy": [210, 471]}
        if op == "grid_click":
            if self.editing and not self.dialogs:
                if not self.grid:
                    self.grid.append({})
                if self.inject.get("prewrite_on_grid"):
                    self._prewrite()  # 12-03 MRERP03 实机：点进明细格、还没认出品码，表头就已占号写入（RR0000318）
                # 行号栏可编辑的账套：点品码栏，新行的焦点却停在最左的行号栏（11-19 测试机2 NLTTEST / TEST2 打开 INSERTIT 复现）
                self._set_focus(("grid", 0, "no" if self.inject.get("line_no_column") else "item"))
            return {"xy": [210, 471]}
        if op == "dialog_button":
            if not self.dialogs:
                raise Refused("no dialog")
            d = self.dialogs[-1]
            if a["text"] not in d["buttons"]:
                raise Refused(f"no button {a['text']}")
            self._press(d, a["text"])
            return {"pressed": a["text"]}
        if op == "click":
            self.cursor = [a["x"], a["y"]]
            return {}
        if op == "cursor":
            return {"pos": self.cursor}
        if op in ("screenshot", "zoom"):
            return {"png": tiny_png(), "screen": [1920, 1080]}
        if op == "activate_form":
            if not self.can_activate or a["hwnd"] != 800:
                raise Refused(f"no open form {a['hwnd']}")
            self.covered = False
            return {"active": True}
        if op == "editing_forms":
            forms = [{"hwnd": 900 + i, "title": w["name"], "active": self.form is None and w is self.under[-1]}
                     for i, w in enumerate(self.under) if w["editing"]]
            front = 700 if self.covered else 800 if self.form else 900 + len(self.under) - 1 if self.under else 0
            return {"front": front, "forms": forms + ([{"hwnd": 800, "title": self.form, "active": not self.covered}] if self.form and self.editing else [])}
        if op == "close_express":
            self.lost = getattr(self, "lost", []) + [w for w in self.under if w["editing"]]
            self.alive, self.form, self.editing, self.dialogs = False, None, False, []
            return {"sent": "WM_CLOSE"}
        if op == "find_document":
            if self.dialogs or self.editing or not self.form:
                raise Refused("find is disabled")
            self._find(a["number"])
            return {}
        raise Refused(f"unknown action {op}")

    def _find(self, number: str) -> None:
        """放大镜找单（12-24 真机）：停到那张；没有的号问要不要下一条（默认钮会跳到隔壁）。inject ``find_lands`` = 停到别的号。"""
        table = "APTRN" if self.form in ("RR", "HP") else "ARTRN"
        numbers = [r["DOCNUM"] for r in self.book[table] if not r["_del"]]
        if number not in numbers:
            self.dialog("next", "ExpressI", f"ค้นหาไม่พบ {number} ต้องการข้อมูลถัดไปหรือไม่ (Y/N)", buttons=("ตกลง", "ยกเลิก"))
            return
        self.head = {self.docnum_label(): self.inject.get("find_lands", number)}

    def act(self, actions: List[Dict], windows: bool = True) -> Dict:
        out = {"results": run(self.do, actions)}
        if windows:
            out["windows"] = self.windows()
            out["fg"] = {"title": self.title(), "exe": "ExpressI.exe"}
        if self.hung() or getattr(self, "reads_late", False):
            self.reads_late = False
            out["hung"] = True
        return out


class FakeBook:
    """假账套：读的是假 Express 写进去的行，另带主档（APMAS / ARMAS / STMAS）。"""

    def __init__(self, sim: FakeExpress, *, masters: Optional[Dict[str, List[Dict]]] = None):
        self.sim = sim
        self.masters = masters if masters is not None else {
            "APMAS": [{"SUPCOD": c, "VATRAT": 7, "_del": False} for c in ("P001", "P002")],
            "ARMAS": [{"CUSCOD": c, "VATRAT": 7, "_del": False} for c in ("5001", "CASH", "นาย\xa0ทดสอบ")],
            "STMAS": [{"STKCOD": c, "_del": False} for c in ITEMS]}

    def _table(self, name: str) -> List[Dict]:
        return self.masters.get(name) if name in self.masters else self.sim.book.get(name, [])

    def counts(self, tables=("APTRN", "ARTRN", "STCRD", "ISVAT", "GLJNL")) -> Dict[str, int]:
        return {t: len(self._table(t)) for t in tables}

    def rows_since(self, since: Dict[str, int], tables=("APTRN", "ARTRN", "STCRD", "ISVAT")) -> Dict[str, List[Dict]]:
        return {t: [dict(r) for r in self._table(t)[since.get(t, 0):]] for t in tables}

    def codes(self, table: str, column: str) -> set:
        return {str(r.get(column) or "").strip() for r in self._table(table) if not r.get("_del")}


class FakeSite:
    """假模型站点（``ComputerUseHelper`` 的 transport）：按假 Express 的真实状态回答。

    接手时直接把假 Express 改成草稿单的样子（模型具体怎么点不是这里要测的；要测的是引擎的分层、接手、核对）。
    ``haiku_gives_up``：Haiku 一律 escalate（测升级到 Opus）；``blind``：截图核对一律说相符（测读回能不能查出录错）；
    ``budget_after``：第几次请求起回 budget。"""

    def __init__(self, sim: FakeExpress, *, haiku_gives_up: bool = False, blind: bool = False,
                 budget_after: Optional[int] = None):
        self.sim, self.haiku_gives_up, self.blind, self.budget_after = sim, haiku_gives_up, blind, budget_after
        self.draft: Optional[Draft] = None
        self.calls: List[str] = []

    def _want_head(self) -> Dict[str, str]:
        d, T = self.draft, self.sim.form
        values = {"วันที่": d.date.replace("-", ""), PARTY[T]: d.party_code, PRICE: PRICE_TEXT[d.vat_mode]}
        if T in ("RR", "HP"):
            values.update({"เลขที่บิล": d.ref_no, "ลวท.": d.date.replace("-", "")})
        elif d.ref_no:
            values["อ้างอิง"] = d.ref_no
        return values

    def _fix(self) -> bool:
        s, d = self.sim, self.draft
        if s.dialogs:
            dlg = s.dialogs[-1]
            s._press(dlg, "ยกเลิก" if dlg["name"] == "picker" else dlg["buttons"][0])
            return True
        changed = False
        for label, want in self._want_head().items():
            if want and s.head.get(label, "").strip() != want:
                s.head[label] = want
                changed = True
        if s.focus and s.focus[0] == "grid":
            upto = min(len(d.lines), len(s.grid))
            for i, line in enumerate(d.lines[:upto]):
                for col, want in (("item", line.item_code), ("qty", line.qty), ("price", line.unit_price)):
                    if s.grid[i].get(col) != want:
                        s.grid[i][col] = want
                        changed = True
                s.grid[i].setdefault("loc", "01")
            if changed and upto:
                s.grid.append({})
                s._set_focus(("grid", len(s.grid) - 1, "item"))
        return changed

    def __call__(self, kind: str, request: Dict) -> Dict:
        self.calls.append(f"{kind}:{request['model']}")
        if self.budget_after is not None and len(self.calls) > self.budget_after:
            return {"error": "budget"}
        s = self.sim
        if kind == "check":
            base = {"what_i_see": "", "dialog_text": "", "message_no": "", "lines_seen": len(s.complete_rows()),
                    "total_seen": str(s.totals()["total"]) if s.form else "",
                    "docnum_seen": s.head.get(s.docnum_label(), "") if s.form else "", "state": "as_expected"}
            if self.blind:  # 看不出问题：只说相符，不报行数和合计
                base.update(lines_seen=None, total_seen="")
            if s.dialogs and not self.blind:
                m = re.search(r"\d{3,4}", s.dialogs[-1]["title"] + s.dialogs[-1]["text"])
                base.update(state="dialog", dialog_text=s.dialogs[-1]["text"], message_no=m.group(0) if m else "")
            return {"content": [{"type": "text", "text": json.dumps(base, ensure_ascii=False)}], "stop_reason": "end_turn"}
        n = len(request["messages"])

        def uses(items):
            return {"content": [{"type": "tool_use", "id": f"tu_{n}_{i}", "name": it["name"], "input": it["input"]}
                                for i, it in enumerate(items)], "stop_reason": "tool_use"}

        if request["model"].startswith("claude-haiku") and self.haiku_gives_up:
            return uses([{"name": "finish", "input": {"status": "escalate", "note": "unknown"}}])
        if self._fix():
            return uses([{"name": "screenshot", "input": {}}])
        return uses([{"name": "finish", "input": {"status": "resolved", "note": "done"}}])
