"""采购、销售单写进 MR.ERP 以后，挂的已有供应商 / 客户档还没登记税号的，把票面税号补进那份档（清单 A8：用户 12-27 夜定客户，主会话定供应商
同一套；多产品共用）。

单据导入表没有税号这一栏、单据上也不存税号，MR.ERP 的税表现读对方档：不补，这张单在税表里就没有对方税号。对方档导入只能新增（编码已在就拒），
改档只有网页「客户 / 供应商 → 编辑」这一条路：表单整张保存，所以照网页的顺序读出整张表单、只换税号一格、其余原样存回，再逐格读回核。

- 只补空的（空、「-」这类没有数字字母的）：登记过别的内容一律不动；
- 票面税号要 13 位且校验位对；散客、现金这类通用档不补；档名与票面名称不是同一个的不补（人可能特意记到别家名下）；同一本里已有别的档
  登记着这个税号的不补（补了以后每张都要人选是哪一个）；
- 编辑表单读出来的与存着的资料（``dupdata.php``）先逐格比过，有一格对不上（称谓没有选中项、金额显示得不一样……）就不存：不拿表单的默认值盖掉它；
- 账号在 MR.ERP 里没有这个菜单的「编辑」权限、表单上必填的格空着（网页自己也存不了）：不补；
- 单已经写成了：MR.ERP 慢的时候过了 :data:`PATIENCE` 秒还没走到保存那一步就不补了，不拖着这张单的结论；这一步出任何错都不改结论，只记日志。
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from html.parser import HTMLParser
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, NamedTuple, Optional

from pearnly_core.express_rules.push import choices as rules
from pearnly_core.tax_documents.amounts import valid_tax_id

logger = logging.getLogger(__name__)

NAME, TAX = "txtname", "txttaxid"
READ = "party_read"  # 票面读到的对方 ``{name, tax}``：单据上的名称会随人改选换掉的产品（ERP）给，给了就只认它，空的不补
PATIENCE = 20
_BOTH = (NAME, "txtaddr1", "txtacfile", "txtcontact", "txttopcode", "txtdiscount", "txtcreditamt", "txtrankcode", "txtcurrcode", "txtothcombrhcus",
         "id", "selprefix", "acfileval", "selprefixct", "othcombrhcusval")


class Side(NamedTuple):
    """一边的档：网页模块、名录里叫什么、票面字段的前缀、编码那一格、网页保存前必填的格（`<模块>/component/javascript/allform.js` 的
    checknull，税号除外，就是来补它的；连同它们背后的编号格）。"""
    module: str
    side: str
    face: str
    code: str
    required: tuple


CUSTOMER = Side("armas", "customers", "buyer", "txtarcode", ("txtarcode", "txtrectype", "rectypeval", "txtemp", "empval", "txtararea", "arareaval",
                                                              "txtardelivery", "ardeliveryval", *_BOTH))
SUPPLIER = Side("apmas", "suppliers", "seller", "txtapcode", ("txtapcode", "txtsuptype", "suptypeval", *_BOTH))
# 服务端保存时会写的其余几格（空着也要交，少交一格就被清空）
OPTIONAL = ("txtaddr2", "txtaddr3", "txtaddr4", "txtzipcode", "txttel", "txtemail", "txtcountry", "txtdesc")
_MENU = re.compile(r'href="(?:\.\./)?(armas|apmas)/allview\.php\?idmenu=(\d+)"')
_ROW = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)
_FIRST = re.compile(r"<span\b[^>]*>(.*?)</span>", re.I | re.S)
_EDIT = re.compile(r'allform\.php\?id=(\d+)&(?:amp;)?status=edt')
_TAX_AT = 23  # 完整资料（``dupdata.php``）里的税号（同 `known_parties`）
# 两边都有的格在完整资料里的位置：保存之前拿表单与它比
_STORED = {"selprefix": 3, NAME: 4, "txtaddr1": 5, "txtaddr2": 6, "txtaddr3": 7, "txtaddr4": 8, "txtzipcode": 9, "txttel": 10, "txtemail": 11,
           "txtcountry": 12, "acfileval": 13, "selprefixct": 16, "txtcontact": 17, "txttopcode": 18, "txtdiscount": 19, "txtcreditamt": 20,
           "txtrankcode": 21, "txtcurrcode": 22, "txtdesc": 27}
_AMOUNTS = ("txttopcode", "txtdiscount", "txtcreditamt", "txtcurrcode")


class _Form(HTMLParser):
    """``<form name="frm">`` 里浏览器会交的格 → ``{名: 值}``（文本、隐藏、下拉选中的、多行文字）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values: Dict[str, str] = {}
        self._inside, self._select, self._area = False, "", ""

    def handle_starttag(self, tag, attrs):
        given = {key: value or "" for key, value in attrs}
        if tag == "form":
            self._inside = given.get("name") == "frm"
        if not self._inside:
            return
        if tag == "input" and given.get("name") and given.get("type", "text").lower() in ("text", "hidden"):
            self.values[given["name"]] = given.get("value", "")
        elif tag == "select":
            self._select = given.get("name", "")
        elif tag == "option" and self._select and "selected" in given:  # 没有选中项的不取第一项：那是默认值，不是存着的
            self.values[self._select] = given.get("value", "")
        elif tag == "textarea":
            self._area = given.get("name", "")
            self.values[self._area] = ""

    def handle_data(self, data):
        if self._area:
            self.values[self._area] += data

    def handle_endtag(self, tag):
        if tag == "select" and self._select:
            self._select = ""
        elif tag == "textarea":
            # 网页提交时换行一律是 CRLF
            self.values[self._area] = re.sub(r"\r\n|\r|\n", "\r\n", re.sub(r"^\r?\n", "", self.values.get(self._area, "")))
            self._area = ""
        elif tag == "form":
            self._inside = False


def form_values(page: str) -> Dict[str, str]:
    form = _Form()
    form.feed(page or "")
    return form.values


def blank(value: Any) -> bool:
    """档上的税号算没登记过：没有一个数字或字母（空、「-」）。"""
    return not any(ch.isalnum() for ch in str(value or ""))


def printed(history: Mapping[str, Any], who: Side) -> str:
    """票面上对方的税号（ERP 销售挂了没登记税号的客户时另放在 ``buyer_tax_printed``）；不是 13 位、校验位不对回空。"""
    fields = history.get("fields") if isinstance(history.get("fields"), dict) else {}
    for key in (f"{who.face}_tax", f"{who.face}_tax_printed"):
        tax = rules.digits(history.get(key) or fields.get(key))
        if len(tax) == 13:
            return tax if valid_tax_id(tax) else ""
    return ""


def _general(name) -> bool:
    text = str(name or "")
    return rules._plain(text) in {rules._plain(word) for word in (*rules.CASH_CUSTOMER_NAMES, *rules._GENERAL_NAMES)} \
        or any(word in text for word in rules._WALK_IN_HINTS)


def _same(one: Any, two: Any, amount: bool = False) -> bool:
    """两格是不是同一个值：换行写法、首尾空白不算；金额按数比。"""
    left, right = (re.sub(r"\r\n|\r", "\n", str(value if value is not None else "")).strip() for value in (one, two))
    if left != right and amount:
        try:
            return Decimal(left.replace(",", "") or "0") == Decimal(right.replace(",", "") or "0")
        except InvalidOperation:
            return False
    return left == right


def _shows(values: Mapping[str, str], record: List[Any]) -> bool:
    """编辑表单各格与存着的资料一致。"""
    return all(at < len(record) and _same(values.get(key), record[at], key in _AMOUNTS) for key, at in _STORED.items())


def edited(who: Side, values: Mapping[str, str], ident: str, code: str, name: str, tax: str) -> Optional[Dict[str, str]]:
    """编辑表单读出的各格 → 要交回去的（只换税号）；不该补、或表单不是预期的样子回 None。"""
    if any(key not in values for key in (*who.required, *OPTIONAL, TAX)) or any(not str(values[key]).strip() for key in who.required):
        return None
    if values["id"] != str(ident) or values[who.code].strip() != code or not blank(values[TAX]) or _general(values[NAME]):
        return None
    if not name or rules.norm_name(values[NAME]) != rules.norm_name(name):
        return None
    return {**{key: values[key] for key in (*who.required, *OPTIONAL)}, TAX: tax}


def fill(request, base: str, main: str, who: Side, code: str, name: str, tax: str, until: Optional[float] = None) -> str:
    """在选好账套的会话里补一份对方档。``main``：主菜单页（带着账套打开的）。回 ``filled``；不用补 / 不能补回 ``skipped``；
    存了却读不回来、或别的格变了回 ``unverified``（调用方记日志）。``until``：到了这个
    时刻（``time.monotonic``）还没走到保存就不存。会换掉会话里的当前菜单：放在导入与回读都做完之后。"""
    home, xhr = {"Referer": f"{base}/login/mainmenu.php"}, {"X-Requested-With": "XMLHttpRequest", "Origin": base}

    def record(ident) -> Optional[List[Any]]:
        response = request("POST", f"{who.module}/component/dupdata.php", data={"hiddupdata": ident},
                           headers={**xhr, "Referer": f"{base}/{who.module}/allform.php"})
        try:
            found = json.loads(response.text or "")
        except ValueError:
            return None
        return found if isinstance(found, list) and len(found) > _TAX_AT else None

    menu = next((idmenu for module, idmenu in _MENU.findall(main or "") if module == who.module), None)
    if not menu:
        return "skipped"  # 这个账号看不到这个菜单
    listing = f"{who.module}/allview.php?idmenu={menu}"
    request("GET", listing, headers=home)
    page = request("POST", f"{who.module}/component/showdata.php", data={"showdata_numrows": "30", "showdata_pages": "1", "searchdataval": code},
                   headers={**xhr, "Referer": f"{base}/{listing}"}).text or ""
    idents = [link.group(1) for row in _ROW.findall(page) for first in [_FIRST.search(row)] for link in [_EDIT.search(row)]
              if first and link and " ".join(html.unescape(first.group(1)).split()) == code]
    if len(idents) != 1:
        return "skipped"  # 没找到、不止一个，或没有编辑权限（列表上不给编辑链接）
    ident = idents[0]
    before = record(ident)
    form = request("GET", f"{who.module}/allform.php?id={ident}&status=edt", headers={"Referer": f"{base}/{listing}"}).text or ""
    values = edited(who, form_values(form), ident, code, name, tax)
    if before is None or values is None or not blank(before[_TAX_AT]) or not _shows(values, before):
        return "skipped"
    if until is not None and time.monotonic() > until:
        return "skipped"
    request("POST", f"{who.module}/allupdate.php", data=values,
            headers={"Referer": f"{base}/{who.module}/allform.php?id={ident}&status=edt", "Origin": base})
    after = record(ident)
    same = after is not None and len(after) == len(before) and all(
        _same(one or "", two or "") for at, (one, two) in enumerate(zip(before, after)) if at != _TAX_AT)
    return "filled" if same and rules.digits(after[_TAX_AT]) == tax else "unverified"


def after_import(importer, history: Mapping[str, Any], mappings: Mapping[str, Any], *, sales: bool) -> str:
    """写成一张采购 / 销售单之后调（会话还开着）。只看挂到已有档上的；回 :func:`fill` 的结论，不用看的回空串。永不抛。"""
    from pearnly_core.mrerp.push import known_parties

    who = CUSTOMER if sales else SUPPLIER
    try:
        until = time.monotonic() + PATIENCE
        code, tax = str(history.get(known_parties.PICKED) or "").strip(), printed(history, who)
        fields = history.get("fields") if isinstance(history.get("fields"), dict) else {}
        name = str(history.get(f"{who.face}_name") or fields.get(f"{who.face}_name") or "").strip()
        if READ in fields:
            # 人在单上改选了别家：名称已换成那一档的，税号还是票面这一家的，拿单上的名称比不出来
            read = fields[READ] or {}
            name = str(read.get("name") or "").strip() if rules.digits(read.get("tax")) == tax else ""
        if not code or not tax or not name or _general(name):
            return ""
        directory = getattr(importer, "_parties", None)
        known = directory.loaded(who.side) if directory is not None else []
        if any(rules.digits(row.get("tax_id")) == tax for row in known):
            return ""
        # 登记过税号的档占大多数，不为每张单多发几次请求：读过名录的看名录；没读的（ERP 按同步来的主档已定了编码）看定的时候那份档的税号
        told = (mappings or {}).get(known_parties.MAPPING) or {}
        own = next((row.get("tax_id") for row in known if row.get("code") == code), None) if known else \
            told.get("code_tax") or "" if told.get("code") == code else None
        if own is None or not blank(own):
            return ""
        if directory is not None and not known:  # 按同步来的主档定了编码的没读过名录：真要补之前读一次，看别的档有没有登记着它
            every = directory.rows(who.side)
            if every is None or any(rules.digits(row.get("tax_id")) == tax for row in every):
                return ""
        done = importer.fill_party_tax(who, code, name, tax, until)
        if done == "filled" and directory is not None:
            directory.forget(who.side)
        if done == "unverified":
            logger.error("MR.ERP %s %s: the tax ID could not be read back after saving", who.side, code)
        return done
    except Exception:  # noqa: BLE001 — 单已写进去：补不了只是税表里照旧没有，不改结论
        logger.exception("MR.ERP party tax ID was not filled in")
        return ""


__all__ = ["CUSTOMER", "SUPPLIER", "Side", "after_import", "blank", "edited", "fill", "form_values", "printed"]
