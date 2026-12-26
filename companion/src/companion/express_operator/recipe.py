# -*- coding: utf-8 -*-
"""配方：每种 Express 表单怎么录（数据在 ``recipes/express-<版本>.json``）。

引擎是通用的：菜单 → 新建 → 表头按回车走格、按格子左边的标签填 → 点进明细表格逐格录 → 合计核对 → 存档确认。
不同单种只差配方里的几样（菜单路径、要填哪些标签、单号格叫什么……）。新账套第一次先探路（``probe``），
核对这本账套的表头标签和配方对得上，对不上就这种单暂停、报开发补配方，不拿旧配方硬录。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

RECIPES = Path(__file__).resolve().parent / "recipes"
DEFAULT_VERSION = "1.0.1.94"
VALUE_KEYS = {"date", "party", "ref", "vat_mode", "department", "credit"}


class RecipeError(ValueError):
    """配方文件本身写错了（开发问题，不是用户问题）。"""


@dataclass(frozen=True)
class Form:
    doc_type: str
    spec: Dict

    @property
    def verified(self) -> bool:
        return bool(self.spec.get("verified"))

    @property
    def menu(self) -> List[str]:
        return [str(k) for k in self.spec["menu"]]

    @property
    def title(self) -> str:
        return self.spec["title"]

    @property
    def name(self) -> str:
        """单据名（标题「HP - ซื้อเงินสด」里的「ซื้อเงินสด」）：菜单按编号找不到时按它找（``menu.resolve``）。"""
        return str(self.spec.get("menu_name") or self.title.split(" - ", 1)[-1]).strip()

    @property
    def header(self) -> Dict:
        return self.spec["header"]

    @property
    def values(self) -> Dict[str, str]:
        return self.header["values"]

    @property
    def stop_after(self) -> str:
        return self.header["stop_after"]

    @property
    def docnum_label(self) -> str:
        return self.spec["docnum_label"]

    def required_labels(self) -> List[str]:
        """探路时这本账套必须找得到的标签：要填的格、走到哪格为止、单号格。"""
        # 部门格（「department」）不算：只有这一批选了部门 / 「不记部门」才要填，账套表头没有这一格时别的单照样能录（12-18）；账期格同理（12-22）
        out = [label for label, key in self.values.items() if key not in ("department", "credit")] + [self.stop_after, self.docnum_label]
        return list(dict.fromkeys(out))


class Recipe:
    def __init__(self, data: Dict):
        self.data = data
        self.version = data["express_version"]
        self.commands: Dict[str, int] = {k: int(v) for k, v in data["commands"].items()}
        self.dialogs = [dict(r, rx=re.compile(r["match"])) for r in data["dialogs"]]
        self.forms = {t: Form(t, spec) for t, spec in data["forms"].items()}
        self.coverage: Dict[str, int] = {k: int(v) for k, v in data.get("coverage", {}).items() if not k.startswith("_")}
        self.form_open_ms = int(data.get("form_open_ms", 6500))
        self.save_wait_ms = int(data.get("save_wait_ms", 2500))
        self.login = data.get("login") or {}
        # 按单号找单（D-19）：真机核过命令号与查找框的样子才 verified，没核过的不用、也不报「这张是空单」
        self.field_click: bool = (data.get("field_click") or {}).get("verified") is True   # 底部合计区的格直接点过去，不按回车走位
        found = data.get("find_document") or {}
        self.find_document: Optional[Dict] = {k: found[k] for k in ("cmd", "title", "button")} if found.get("verified") is True else None
        page = data.get("payment_page") or {}
        # 付款页（12-24）：``forms`` = 真机走通、可以选付款方式的单种；``resume`` = 断了再交时可以自己找回补完的单种；``banked`` = 挂银行户头的方式也走通的单种；其余是认框的字
        self.payment_page: Dict = {**{k: page.get(k, "") for k in ("list", "note", "confirm")},
                                   **{k: frozenset(page.get(k) or ()) for k in ("forms", "resume", "banked")}}
        self._validate()

    def _validate(self) -> None:
        for name in ("new", "save", "cancel", "void"):
            if name not in self.commands:
                raise RecipeError(f"commands 缺 {name}")
        for form in self.forms.values():
            for key in ("menu", "title", "header", "grid_offset", "unit_dialog", "totals", "docnum_label"):
                if key not in form.spec:
                    raise RecipeError(f"{form.doc_type} 缺 {key}")
            bad = set(form.values.values()) - VALUE_KEYS
            if bad:
                raise RecipeError(f"{form.doc_type} 表头取值不认识：{sorted(bad)}")
            if form.stop_after not in form.header.get("labels", [form.stop_after]):
                raise RecipeError(f"{form.doc_type} stop_after 不在 labels 里")
            if form.doc_type not in self.coverage:
                raise RecipeError(f"{form.doc_type} 没登记分期")

    def form(self, doc_type: str) -> Optional[Form]:
        return self.forms.get(doc_type.upper())

    def supported(self, doc_type: str) -> bool:
        form = self.form(doc_type)
        return bool(form and form.verified)

    def phase(self, doc_type: str) -> Optional[int]:
        return self.coverage.get(doc_type.upper())

    def match_dialog(self, text: str) -> Optional[Dict]:
        for rule in self.dialogs:
            if rule["rx"].search(text):
                return rule
        return None

    def match_shape(self, w: Dict) -> Optional[Dict]:
        """读不到字的框按结构认（12-04 706：Express 无响应时锁重试框一个字都读不到）：规则的 ``shape`` 写着标题（空 = 没有
        标题栏）、是否属于别的窗口、各类子控件个数范围、子控件总数范围、大小范围；窗口清单（``desk.windows``）带
        ``kids``（[类名, 相对 x, 相对 y, 宽, 高]）。全部对上才算；没写 ``shape`` 的规则不按结构认。"""
        kids = w.get("kids")
        rect = w.get("rect") or []
        if not isinstance(kids, list) or len(rect) < 4:
            return None
        counts: Dict[str, int] = {}
        for kid in kids:
            if kid:
                counts[str(kid[0])] = counts.get(str(kid[0]), 0) + 1
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        for rule in self.dialogs:
            shape = rule.get("shape")
            if not shape:
                continue
            if "title" in shape and str(w.get("title") or "").strip() != shape["title"]:
                continue
            if "owned" in shape and bool(w.get("owned")) != bool(shape["owned"]):
                continue
            total = shape.get("kids_total")
            if total and not total[0] <= len(kids) <= total[1]:
                continue
            if any(not low <= counts.get(cls, 0) <= high for cls, (low, high) in (shape.get("kids") or {}).items()):
                continue
            size = shape.get("size")
            if size and not (size[0][0] <= width <= size[1][0] and size[0][1] <= height <= size[1][1]):
                continue
            return rule
        return None


def load(version: str = DEFAULT_VERSION) -> Recipe:
    path = RECIPES / f"express-{version}.json"
    if not path.is_file():
        raise RecipeError(f"没有 Express {version} 的配方")
    return Recipe(json.loads(path.read_text(encoding="utf-8")))


def versions() -> List[str]:
    return sorted(p.stem[len("express-"):] for p in RECIPES.glob("express-*.json"))
