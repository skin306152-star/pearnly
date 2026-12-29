# -*- coding: utf-8 -*-
"""新供应商/客户自动建档(直写 APMAS/ARMAS 前置)。

真客户的票绝大多数是新户;writer 原本无码即拒(ERR_NEW_SUPPLIER/CUSTOMER)。本模块在
直写前 find-or-create 主档,拿到 code 再走原过账。字段逐列对真 DATAT gold 锁定
(APMAS 481 行 / ARMAS 540 行):

  APMAS  SUPCOD(首字符+3位序号·按字母段自增)· SUPTYP='00' · PRENAM · SUPNAM ·
         VATRAT=7 · FLGVAT · ACCNUM(应付·gold 全表 21-02-01-00)· TAXID · USERID ·
         CREBY/CREDAT/CHGDAT · STATUS='A'
  ARMAS  CUSCOD · CUSTYP='00' · PRENAM · CUSNAM · ACCNUM(应收·gold 11-02-01-00)·
         TABPR='0' · TAXID · USERID · CREBY/CREDAT/CHGDAT · STATUS='A'

可见性关键 = STATUS='A'。默认科目从分录推:进项 AP=贷方行 acc,
销项 AR=借方行 acc(与 gold 一致),config 可兜底覆盖。

幂等:先按 TAXID 精确、再按名字精确查;命中即复用,绝不重复建。建档在 writer 的备份-回滚
事务内调用(失败整体还原)。账套白名单沿用 dbf_writer.account_dir_allowed。
"""

from __future__ import annotations

import datetime as _dt
import difflib
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import dbf

from . import account_rules
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

_PRENAMES = (
    "บริษัทจำกัด",
    "บริษัท",
    "ห้างหุ้นส่วนจำกัด",
    "ห้างหุ้นส่วนสามัญ",
    "หจก.",
    "หจก",
    "หสน.",
    "ร้าน",
)
# 以下两组只在桌面版（12-15 按甲骨文回放语料 158 本真账主档 PRENAM 分布补：法人类 บจก. 19,106、บมจ. 1,828、บจก 1,401、ห.จ.ก. 478、
# ห้างหุ้นส่วน 350、บจ. 267、หสม. 225；个人称谓 คุณ 129,886、นาย 26,504、นาง 4,909、นางสาว 2,444、น.ส. 747）。服务端给的载荷 prename
# 仍按上面那份（与 `express_rules/push/common._PRENAMES` 逐项一致）；这两组认出来的称谓由桌面版自己填进 PRENAM（:func:`_prename_for`），
# 新旧版本并存时不重复、不丢字（旧桌面版不拆这些，服务端也不给）。โรงพยาบาล / สหกรณ์ / โรงเรียน 等会计主档多留在名称里，不算称谓。
_MORE_PRENAMES = (
    "บมจ.",
    "บมจ",
    "บจก.",
    "บจก",
    "บจ.",
    "ห้างหุ้นส่วน",
    "ห.จ.ก.",
    "หสม.",
)
# 个人称谓只在后面跟空白时才算（「นางรอง…」「คุณากร」这类名字不拆）；「นางสาว」排在「นาง」前。
_PERSONAL_PRENAMES = (
    "นางสาว",
    "นาง",
    "นาย",
    "น.ส.",
    "คุณ",
)

_MAX_NAME = 60
_MAX_TAXID = 15
_MAX_PRENAM = 15

# 新建对方档的科目:分录里的应付 / 应收行 → 没有就取这套账的默认科目(ISINFO.ACCNUM07 / 02)。
# 以前兜底写死 21-02-01-00 / 11-02-01-00:测试机 62 套真实账套里 28 套没有这个码(2026-10-08 删)。
_DEFAULT_AP_SLOT = "ACCNUM07"
_DEFAULT_AR_SLOT = "ACCNUM02"
# Pearnly 现销用的现金客户码(云端 sales_mapper 同值)。账套里没有就先认这套账自己的现金客户,再没有才建。
CASH_CUSTOMER = "เงินสด"
_CASH_NAMES = {"เงินสด", "ขายสด", "ขายเงินสด", "ลูกค้าเงินสด", "cash", "cashsale", "cashsales", "cashcustomer"}

# 疑似重复阈值:核心名归一后相似度 ≥ 此值 + 税号不同/缺 → 不静默建,转人工。
# 偏保守(宁可多问一次也不建重复户·Owner 拍板)。
_DUP_RATIO = 0.90


class AmbiguousPartyMatch(Exception):
    """同税号命中多档且分店号/名字都定不出唯一 → 上层转人工。

    连锁客户(Big C/Lotus's/7-11)全部分店共用一个税号,取第一条会把分店单
    静默记到总店头上(2026-08-06 真账实锤),错记比转人工贵得多。
    """

    def __init__(self, table: str, tax_id: str, codes: List[str]):
        self.table = table
        self.tax_id = tax_id
        self.codes = codes
        super().__init__(f"{table} tax {tax_id} matches {len(codes)} parties: {codes}")


def _branch_no(s: str) -> str:
    """载荷分店号 → 5 位数字串。空/非数字/超长 → ''(=未提供)。

    未提供必须跳过分店判据而不是当总店 00000 硬配 —— 没填≠总店,
    否则没填分店号的分店票会全部错配到总店档。
    """
    digits = "".join(ch for ch in str(s or "") if ch.isdigit())
    if not digits or len(digits) > 5:
        return ""
    return digits.zfill(5)


def _row_branch(r) -> str:
    """ARMAS/APMAS 行 ORGNUM → 5 位分店号串。空/0 = 总店 '00000'(Express 现实:总店档普遍不填)。"""
    return S.orgnum_to_branch5(getattr(r, "ORGNUM", 0))


def party_orgnum(account_dir: Path, table: str, codefield: str, code: str, rec=None) -> int:
    """对方档(APMAS/ARMAS)这条码的 ORGNUM(分店号,0 = 总店);查不到按总店 0。

    凭证表头与进 / 销项税记录的分店号跟着对方档走(真账:表头 = 档 99%+,税记录 = 表头 99%+),
    税表(ภ.พ.30)上的分店一栏就是它。照写时(当前记录器,或 ``rec``)盘上没有再认本单待追加的同码新档(旧写法建完即落盘,读得到)。
    """
    rec = _active(rec)
    code = str(code or "").strip()
    if not code:
        return 0
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        for r in _live_by_code(account_dir, t, table, codefield, code):
            return int(S.orgnum_to_branch5(getattr(r, "ORGNUM", 0)))
    finally:
        t.close()
    for row in _pending(rec, table):
        if str(row.get(codefield) or "").strip() == code:
            return int(S.orgnum_to_branch5(row.get("ORGNUM") or 0))
    return 0


def _supplier_flgvat(doctype: str, has_vat: bool) -> str:
    """供应商主档默认 VAT 类型(与交易/单别口径一致·真账实测语义):
    无税=0;现购 HP=价含税 '1';其余(赊购 RR / 默认税票)=价不含税 '2'。
    真账主流是 '2'(317/481·标准税票 base 与 VAT 分开);旧写死 '1' 对赊购供应商是错的默认。"""
    if not has_vat:
        return "0"
    return "1" if str(doctype or "").upper() == "HP" else "2"


# 末尾的邮编：5 位、10–96 开头（泰国各府；语料 108 本账 3 万多条不同的手录地址，这样结尾的都是邮编），前面不是数字、斜杠、连字号，
# 也不是「号 / 电话 / 邮政信箱」这类后面跟号码的词。后面只允许再跟国名
_ZIP_TAIL = re.compile(r"^(?P<head>.*[^0-9/\\#-])(?P<zip>(?:[1-8][0-9]|9[0-6])[0-9]{3})(?P<tail>[\s,.]*(?:ประเทศไทย|Thailand)?[\s.]*)$", re.I | re.S)
_NOT_ZIP_AFTER = re.compile(r"(?:เลขที่|บ้านเลขที่|ห้อง|หมู่|หมู่ที่|ม\.|โทร\.?|โทรศัพท์|แฟกซ์|ต่อ|ตู้\s*ปณ\.?|ปณ\.?|(?<![a-z])(?:box|no\.?|tel\.?|fax\.?|room|ext\.?))[\s:]*$", re.I)
_ZIP_LABEL = re.compile(r"\s*(?:รหัสไปรษณีย์|รหัส\s*ปณ\.?|zip\s*code|postal\s*code|post\s*code)[\s:.]*$", re.I)
# 会计手录的缩写（同一批语料里 จ. / อ. / ต. 是全称的 28–39 倍）：三栏放不下时才换，词首的才换
_SHORT = tuple((re.compile(rf"(?<!\S){word}\s*(?=\S)"), short) for word, short in (
    ("จังหวัด", "จ."), ("อำเภอ", "อ."), ("ตำบล", "ต."), ("ถนน", "ถ."), ("หมู่ที่", "ม."), ("ซอย", "ซ.")))


def _take_zip(address: str) -> Tuple[str, str]:
    """末尾的 5 位邮编拆出来 → (去掉邮编的地址, 邮编)；末尾不是邮编的原样、邮编空串。"""
    found = _ZIP_TAIL.match(address)
    if not found or _NOT_ZIP_AFTER.search(found["head"]):
        return address, ""
    head = _ZIP_LABEL.sub("", found["head"]).rstrip(" ,")
    country = found["tail"].strip(" ,.")
    return f"{head} {country}".strip(), found["zip"]


def _by_words(text: str, widths) -> Tuple[List[str], str]:
    """按词断行分到各栏 → (各栏, 放不下的)。一个词比整栏还长的硬切。"""
    parts: List[str] = []
    for index, width in enumerate(widths):
        if len(text) <= width:
            cut = len(text)
        else:
            cut = text.rfind(" ", 0, width + 1)
            cut = cut if cut > 0 else _grapheme_cut(text, width)
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return parts, text


def _filled(text: str, widths) -> Tuple[List[str], str]:
    """每栏填满再换栏 → (各栏, 放不下的)：按词断行会浪费栏位，放不下时才这样分。"""
    parts: List[str] = []
    for width in widths:
        cut = _grapheme_cut(text, width)
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return parts, text


def _grapheme_cut(text: str, width: int) -> int:
    """不超过 ``width`` 的断点，不把上下元音、声调和它的辅音拆到两栏。"""
    import unicodedata

    cut = min(width, len(text))
    while 0 < cut < len(text) and (unicodedata.category(text[cut]) == "Mn" or text[cut] == "ำ"):
        cut -= 1
    return cut or min(width, len(text))


def _split_address(address: str, widths=(50, 50, 30)) -> Tuple[List[str], str]:
    """单行地址 → (ADDR01–03 三栏, 放不下的那一截)。先按词断行（同会计手录）；放不下再把行政区划的全称换成常用缩写，
    还放不下就每栏填满。都不够才有放不下的，调用方在回执里说明。"""
    text = " ".join((address or "").split())
    short = text
    for word, abbreviation in _SHORT:
        short = word.sub(abbreviation, short)
    for candidate, split in ((text, _by_words), (short, _by_words), (text, _filled), (short, _filled)):
        parts, rest = split(candidate, widths)
        if not rest:
            break
    return parts, rest


def _address_fields(table, address: str) -> Tuple[Dict[str, str], str]:
    """新建对方档的地址四栏 → (栏值, 放不下的那一截)。栏宽照真表（供应商第三栏 20、客户 30）。

    邮编进 ``ZIPCOD``、不留在地址里：会计手录就写在这一栏（语料 27 万个有地址的档，18 万个填了），Express 的税票、信封版式打印的是
    「ADDR03 + 空格 + ZIPCOD」，两处都写会印两遍（12-22 H12；原来不写邮编、第三栏放不下就悄悄截掉，常是府名和邮编）。"""
    columns = {name.upper() for name in table.field_names}
    text, code = " ".join((address or "").split()), ""
    if "ZIPCOD" in columns:
        text, code = _take_zip(text)
    names = ("ADDR01", "ADDR02", "ADDR03")
    parts, rest = _split_address(text, [table.field_info(name)[1] for name in names])
    return {**dict(zip(names, parts)), **({"ZIPCOD": code} if code else {})}, rest


NOTE_ADDRESS_CUT = "address_cut"  # 回执 ``meta.notes`` 里的键：{码: 地址里没写进去的那一截}


def _note_address_cut(rec, code: str, rest: str) -> None:
    if rest:
        log.warning("[master] %s: the address does not fit the Express columns, not written: %s", code, rest)
        rec.notes.setdefault(NOTE_ADDRESS_CUT, {})[code] = rest


def _norm_space(s: str) -> str:
    """精确比名前的空白归一:不换行空格(\\xa0)→ 普通空格,连续空白压一个,去首尾。

    真账套里大量泰文名字带 \\xa0(Express 录入习惯 —— 实测该账套 550 个客户约 1/3 带),
    而票面 OCR 出来是普通空格。不归一就永远比不中:同一个客户会被判「疑似重复」整票转人工,
    复用形同虚设。只归一空白、不动标点大小写,避免把不同客户误并。
    """
    return " ".join((s or "").replace("\xa0", " ").split())


def _norm_match(name: str) -> str:
    """名字归一(模糊查重用):去法人前缀 + 去空白标点 + 小写 → 只留字母数字泰字。"""
    s = _strip_prename(name).lower()
    return "".join(ch for ch in s if ch.isalnum())




def _active(rec):
    """照写的记录器：调用方给了就用它，没给就取这次写入正在记录的（``with shared_write.recording(rec):``，``W.current()``）；都没有回 None（写函数的外壳 ``records`` 再自己开一个）。"""
    if rec is not None:
        return rec
    from . import shared_write as W

    return W.current()


def _open(account_dir: Path, name: str, mode):
    t = S.Table(str(account_dir / f"{name}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(mode)
    return t


# 记录式写入（照写，12-03）：带 ``rec``（A 层记录器，一张单一个）时不落盘，追加 / 改记进 ``rec``，一次交 runner APPLY；
# 查重、发新码同时看本单待追加的行；读回由调用方在 APPLY 后调 :func:`verify_created`。不给、也不在记录中：外壳 ``_records`` 自己开一个，返回前提交、读回。


def _records(func):
    """写函数外壳(同 ``product_master.records``):没给记录器、也不在记录中时自己开一个,返回前提交并读回。"""
    import functools

    @functools.wraps(func)
    def run(account_dir, *args, rec=None, **kwargs):
        from . import product_master

        with product_master.recorder_for(account_dir, rec) as active:
            return func(account_dir, *args, rec=active, **kwargs)

    return run


@dataclass(frozen=True)
class PartyFace:
    """写进单据的对方信息（税表的称谓 / 名称 / 税号 / 分店、单头地区、凭证摘要里的对方名）——取自对方档主档当下的值。"""

    prename: str
    name: str
    tax_id: str
    orgnum: int
    area: str

    def display(self) -> str:
        """凭证摘要用的「称谓 + 名称」（同原生：两段之间一个不换行空格，``dbf_receipt.bank_name`` 同写法）。"""
        return "\xa0".join(part for part in (self.prename, self.name) if part)


_PARTY_NAME_FIELD = {"ARMAS": "CUSNAM", "APMAS": "SUPNAM"}


def party_face(account_dir: Path, table: str, codefield: str, code: str, *, printed_tax: str = "",
               rec=None) -> Optional[PartyFace]:
    """对方档定下之后，写进单据的对方信息一律以这一档主档当下的值为准（12-15 用户定：「能匹配上，就用主档里匹配上的」；
    会计手录同样从主档带出——一本真实客户账套里会计录的 2171 张销售发票税表称谓 98%、税号 99.7%、分店 99% 与主档一致，主档后来改名的
    旧单保留录单时的名称）。新建的档本身按票面建，所以不分「已有 / 新建」两路，一律读主档；本单刚建、还没落盘的档从 ``rec`` 读。

    例外（返回 None，调用方照旧用载荷里的票面值）：
    - 码查不到（不该发生；照旧写票面，不因此拒写）；
    - 现金客户（主档名称是「เงินสด / ขายสด / cash…」）：原生税表记的是这张票的买方本人，不是通用的现金档名。

    税号：主档税号为空时用票面税号 ``printed_tax``。**这是有意与原生不同的一处**（原生会把主档的空税号带进税表）：按名称配上的
    无税号档若照原生留空，销项 / 进项税报告缺税号，比偏离原生更糟（主会话 12-15 批）。"""
    rec = _active(rec)
    code = str(code or "").strip()
    if not code:
        return None
    namefield = _PARTY_NAME_FIELD[table]

    def face(get) -> Optional[PartyFace]:
        name = str(get(namefield) or "").strip()   # 原样（主档里的不换行空格照留，同原生带进税表的值）
        if _norm_match(name) in {_norm_match(n) for n in _CASH_NAMES}:
            return None
        tax = str(get("TAXID") or "").strip()
        return PartyFace(prename=str(get("PRENAM") or "").strip(), name=name, tax_id=tax or str(printed_tax or "").strip(),
                         orgnum=int(S.orgnum_to_branch5(get("ORGNUM") or 0)), area=str(get("AREACOD") or "").strip())

    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        names = {f.upper() for f in t.field_names}
        for r in _live_by_code(account_dir, t, table, codefield, code):
            return face(lambda field: (getattr(r, field, "") or "") if field in names else "")
    finally:
        t.close()
    for row in _pending(rec, table):
        if str(row.get(codefield) or "").strip() == code:
            return face(lambda field: row.get(field) or "")
    return None


def _pending(rec, table: str) -> List[dict]:
    if rec is None:
        return []
    return [{str(k).upper(): v for k, v in row.items()} for row in rec.pending(table)]


def _strip_prename(name: str) -> str:
    """去掉法人前缀,取核心名(SUPNAM/CUSNAM 存核心名,PRENAM 单列)。"""
    s = (name or "").strip()
    p = _prename_of(s)
    return s[len(p) :].strip() if p else s


def _prename_of(s: str) -> str:
    """名称开头的称谓：法人类按表顺序（先服务端同一份 ``_PRENAMES``，再桌面版补的 ``_MORE_PRENAMES``）取第一个开头对上的；
    个人称谓只在后面跟空白时算。"""
    for p in _PRENAMES + _MORE_PRENAMES:
        if s.startswith(p):
            return p
    for p in _PERSONAL_PRENAMES:
        if s.startswith(p) and s[len(p) : len(p) + 1].isspace():
            return p
    return ""


def _prename_for(given: str, name: str) -> str:
    """新建对方档的 PRENAM：载荷给了（服务端按 ``_PRENAMES`` 认的）就用它；没给而桌面版从名称里拆掉了称谓（``_MORE_PRENAMES`` /
    个人称谓，服务端不认）就用拆掉的那个——PRENAM + 核心名 = 原名，不丢字。"""
    return str(given or "").strip() or _prename_of(str(name or "").strip())


def _code_prefix(core_name: str) -> str:
    """编码首字符 = 核心名首字符(gold:อีซูซุ→อ / ปิยะจิต→ป)。空名兜底 'X'。"""
    c = (core_name or "").strip()
    return c[0] if c else "X"


def _next_code(existing: List[str], prefix: str) -> str:
    """该前缀下一个可用 3 位序号码,且不与任何现有码冲突。"""
    seen = set(existing)
    maxn = 0
    for code in existing:
        if code.startswith(prefix):
            suf = code[len(prefix) :]
            if suf.isdigit():
                maxn = max(maxn, int(suf))
    n = maxn + 1
    while f"{prefix}{n:03d}" in seen:
        n += 1
    return f"{prefix}{n:03d}"


def used_codes(account_dir: Path, table: str, field: str, rec=None) -> List[str]:
    """某列已用过的全部值(**含软删行**)—— 只给发新码用(对方码、品码、科目组码同一处)。

    删掉的客户 ก001 在旧单据、旧对账单上仍是这个码;跳过软删行发号就会把它再发给别的客户,
    PACK 前索引里同码两条、PACK 后历史单据指向新客户。发号问"用没用过",与查重问
    "还算不算数"(_find_code 走 S.live_rows)是两个判据。

    盘上的一次写入(一个记录器)只读一遍:一张单建几件新物料以前每件都把 STMAS 读一遍(12-11 b62 一张单 3 遍 11.8 MB)。
    同一刻别人也建了同码由写后的 :func:`indexed_once` 认出、撤回重写。
    """
    on_disk = (_used_on_disk(account_dir, table, field) if rec is None
               else rec.once(("used-codes", table, field), lambda: _used_on_disk(account_dir, table, field)))
    return on_disk + [v for v in (str(row.get(field) or "").strip() for row in _pending(rec, table)) if v]


@S.purpose("new-code")
def _used_on_disk(account_dir: Path, table: str, field: str) -> List[str]:
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        return [v for v in (str(r[field] or "").strip() for r in S.field_rows(t, [field])) if v]   # 连软删行，按栏快读（12-06）
    finally:
        t.close()


def _find_code(
    account_dir: Path,
    table: str,
    codefield: str,
    namefield: str,
    tax_id: str,
    core_name: str,
    branch: str = "",
    rec=None,
) -> Optional[str]:
    """幂等查重(级联):
    ① TAXID 唯一命中 → 复用;例外:载荷明确分店号且与该档 ORGNUM 不符 → 当未命中走建档。
    ② 同税号多档(连锁分店):载荷带分店号则配 ORGNUM 取唯一(同分店多档再按核心名取唯一);
       这家分店还没有档 → 当未命中走建档;载荷没带分店号 → 核心名精确取唯一;
       仍定不出 → raise AmbiguousPartyMatch 转人工,绝不静默取第一条。
    ③ 税号零命中 → 核心名精确后备;票面与那一档的税号都有效又不同时不按名称配(另一家,12-15;写单时随后落进疑似重复转人工)。

    **分店号明确时不拿名字挂回别的分店**(用户 2026-09-27 · 旧项目 Big C 分店票记到总店名下):连锁
    各分店的档名往往一模一样,按名字复用就等于把分店票记到总店 / 别的分店头上。真账里连锁客户
    本来就是一个分店一条档(Moritomo 一个客户几十条分店档),凭证与税记录的分店号跟着档走。

    只认还算数的档:会计删掉一个客户后复用它的码,新单就挂在 Express 里根本列不出来的
    对手方上 —— 单据落地了却查无此客户,比多建一个档难查得多。
    """
    rec = _active(rec)
    tax = (tax_id or "").strip()
    name = _norm_space(core_name)
    want_branch = _branch_no(branch)
    tax_hits: List[Tuple[str, str, str]] = []  # (code, 归一名, 分店号)
    by_name = None

    def scan(rows, branch_of):
        nonlocal by_name
        for r in rows:
            code = (r.get(codefield) or "").strip()
            if not code:
                continue
            if tax and (r.get("TAXID") or "").strip() == tax:
                tax_hits.append((code, _norm_space(r.get(namefield) or ""), branch_of(r)))
                continue
            # 名字归一逐行有真开销(泰文全表几千行 × 每单一次),只在还没有后备命中时算。
            if name and by_name is None:
                row_name = _norm_space(r.get(namefield) or "")
                # 主档名称里自带称谓（会计建的档常把「คุณ / บจก.」留在名称里）也认：两边都去掉称谓再比（12-15 称谓表补齐后，
                # 票面名称拆得更多，只比原样会漏掉以前按名称配得上的档）
                if (row_name == name or _strip_prename(row_name) == name) and not _other_tax(tax, r.get("TAXID")):
                    by_name = code

    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        scan((_Row(r) for r in S.live_rows(t)), lambda r: _row_branch(r.rec))
    finally:
        t.close()
    # 本单待追加的对方档(同一张单里先建后查,例:代录同一批):排在盘上的行之后,同建档后的物理行序
    scan(_pending(rec, table), lambda r: S.orgnum_to_branch5(r.get("ORGNUM") or 0))
    if not tax_hits:
        return by_name
    if len(tax_hits) == 1:
        code, row_name, row_branch = tax_hits[0]
        if not want_branch or row_branch == want_branch:
            return code
        # 载荷明确分店号,与唯一命中档不符 → 不是同一分店,当未命中走建档(新档落正确 ORGNUM;
        # 同税号建档不触发疑似重复拦截)。名字相同也不复用:连锁各分店档名往往一样。
        return None
    if want_branch:
        branch_hits = [h for h in tax_hits if h[2] == want_branch]
        if len(branch_hits) == 1:
            return branch_hits[0][0]
        if not branch_hits:
            # 这家分店还没有档 → find-or-create 建新分店档,不拿名字挂到别的分店。
            return None
        if name:
            name_hits = [c for c, n, _ in branch_hits if n == name]
            if len(name_hits) == 1:
                return name_hits[0]
        raise AmbiguousPartyMatch(table, tax, [c for c, _, _ in branch_hits])
    if name:
        name_hits = [c for c, n, _ in tax_hits if n == name]
        if len(name_hits) == 1:
            return name_hits[0]
    raise AmbiguousPartyMatch(table, tax, [c for c, _, _ in tax_hits])


class _Row:
    """dbf 行 → 与待追加行（dict）同样按 ``.get(栏)`` 取值。"""

    __slots__ = ("rec",)

    def __init__(self, rec):
        self.rec = rec

    def get(self, field):
        return getattr(self.rec, field, "")


def _find_confirmed_new(
    account_dir: Path,
    table: str,
    codefield: str,
    namefield: str,
    tax_id: str,
    core_name: str,
    branch: str = "",
    rejected: Iterable[str] = (),
    rec=None,
) -> Optional[str]:
    """人已确认「新建对方档」（载荷 ``confirmed_new``）时，建之前只找「要建的这一条已经在了」（12-04）。

    同一对方连着交两张、都带 ``confirmed_new``：第一张建好后第二张若照旧跳过找档，账套里就多出一个重复档。这里只认
    与这次要建的档身份完全相同的现有档，不走 :func:`_find_code` 的级联、也不做疑似重复（人已确认新建）：
    - ``rejected``：服务端随对方块下发的、人选「新建」时账套里已有的同一身份候选（载荷 ``rejected_codes``，12-05）——人选新建
      就是说「不是这几家」，一律不认。旧服务端不带就是空，靠下面两条最低限度规则。
    - 有税号：同税号 + 同分店（分店照建档同一口径规整：载荷 ``_branch_no``，没给 = 总店 ``00000``；档上 ``ORGNUM``）。
      同税号同分店多档 → 核心名精确取唯一；仍定不出唯一就照建（不转人工：人已确认新建，转人工再选「新建」会原样再来一遍）。
      不同分店照建。
    - 没税号：只认税号也为空、核心名精确（去法人前缀、空白归一，同 :func:`_find_code` 的名字判据）的档，且只有一条才认；
      同名多条照建（定不出是哪一条）。名字相近但不同照建。
    名称比对前两边都截到建档时的长度（``_MAX_NAME``，建出的档名就是截过的）。只认还算数的档（``S.live_rows``）。
    照写：盘上的行之后再看本单待追加的行（``rec`` 或当前记录器，同 :func:`_find_code`）——同一个记录器里先建的那条，后一张同一对方
    照样认到、不重复建。调用方持着账套写者锁（``PEARNLY.LCK``，worker 写账线），找与建之间别的电脑写不进来。
    """
    rec = _active(rec)
    tax = (tax_id or "").strip()[:_MAX_TAXID]
    name = _norm_space((core_name or "")[:_MAX_NAME])
    want_branch = _branch_no(branch) or "00000"
    skip = {str(code or "").strip() for code in rejected or ()} - {""}
    hits: List[Tuple[str, str]] = []  # (code, 归一名)

    def scan(rows, branch_of):
        for r in rows:
            code = (r.get(codefield) or "").strip()
            if not code or code in skip:
                continue
            row_name = _norm_space((r.get(namefield) or "")[:_MAX_NAME])
            row_tax = (r.get("TAXID") or "").strip()
            if tax:
                if row_tax == tax and branch_of(r) == want_branch:
                    hits.append((code, row_name))
            elif name and not row_tax and row_name == name:
                hits.append((code, row_name))

    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        scan((_Row(r) for r in S.live_rows(t)), lambda r: _row_branch(r.rec))
    finally:
        t.close()
    # 本单待追加的对方档（同一个记录器里先建的）：排在盘上的行之后，同建档后的物理行序
    scan(_pending(rec, table), lambda r: S.orgnum_to_branch5(r.get("ORGNUM") or 0))
    if len(hits) == 1:
        return hits[0][0]
    named = [c for c, n in hits if tax and name and n == name]
    return named[0] if len(named) == 1 else None


def _ap_acc_from_lines(lines, fallback: str) -> str:
    """进项:供应商默认科目 = 贷方(应付)行 acc。"""
    for ln in lines or []:
        if str(ln.get("side", "")).upper() == "C":
            acc = str(ln.get("acc") or "").strip()
            if acc:
                return acc
    return fallback


def _ar_acc_from_lines(lines, fallback: str) -> str:
    """销项:客户默认科目 = 借方(应收/资产)行 acc。"""
    for ln in lines or []:
        if str(ln.get("side", "")).upper() == "D":
            acc = str(ln.get("acc") or "").strip()
            if acc:
                return acc
    return fallback


def _live_by_code(account_dir, t, table: str, codefield: str, code: str):
    """``t``（已打开的 ``table``）里这个码还算数的行，按行号升序 —— 按码的 CDX 索引只读这几行（第二轮读表提速）；用不了索引（没 runner、
    没合适标签、出错）照旧整表逐行扫（``S.live_rows``，也是回归里比对的标准答案）。两条路都再按码比一遍，结果与整表扫完全相同。"""
    from . import cdx_lookup

    code = str(code or "").strip()
    found = cdx_lookup.find(account_dir, table, codefield, code) if code else None
    rows = S.live_rows(t) if found is None else cdx_lookup.records(t, found)
    return (r for r in rows if (getattr(r, codefield, "") or "").strip() == code)


def _code_exists(account_dir: Path, table: str, codefield: str, code: str, rec=None) -> bool:
    """这个码在这张表里还算数(只看未删的行:删掉的客户不能再用来挂新单;``rec``:本单待追加的也算)。"""
    rec = _active(rec)
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        if any(True for _r in _live_by_code(account_dir, t, table, codefield, code)):
            return True
    finally:
        t.close()
    return any(str(row.get(codefield) or "").strip() == code for row in _pending(rec, table))


PARTY_CODE = {"APMAS": "SUPCOD", "ARMAS": "CUSCOD"}
PARTY_LAST_DATE = {"APMAS": "LASRCV", "ARMAS": "LASIVC"}  # 对方档上的最近进货 / 销售日


@_records
def move_party_balance(account_dir: Path, table: str, code: str, amount: Optional[Decimal], *, dated=None, rec=None) -> bool:
    """对方档余额（``APMAS / ARMAS.BALANCE``）加 ``amount``（减就传负数），照 Express 原生（11-07 取证）：

    - 赊购 RR 加供应商余额、赊销 IV 加客户余额（TEST 实录 RR0000014 / 15 / 16、IV0000027 / 31 / 39）；现购 HP、现销 HS 不动（实录 HP0000006、
      HS0000040）；退货 SR 减客户余额（实录 SR0000001 / 2，退现金也减）。S 盘 95 本：``ARMAS.BALANCE = 期初 + IV − RE − SR``（99.9%）、
      ``APMAS.BALANCE = 期初 + RR − PS − GR``（85%），都不含 HP / HS。
    - ``dated``：单据日。供应商记最近进货日 ``APMAS.LASRCV``、客户记最近销售日 ``ARMAS.LASIVC``，只往后记；赊购、现购、赊销、现销都记，退货、
      作废不动（12-23 按界面录的单重核：现购 62 位、现销 186 位供应商 / 客户全跟；11-07 写的「现购、现销不动对方档」只对余额成立）。现购、现销不动
      余额，``amount`` 给 None。
    以前 CC 只加月桶不加余额，原生作废 CC 写的单时余额被多减一次（TEST RR691107-001）。老表没有这一栏不写；只改未删的行。
    找不到这个码返回 False（调用方在写前备份里，已建好档，正常不会发生）。

    照写（记录器，见 ``product_master.recorder_for``）：余额记成「按增量加」（锁内重读再加，别人同时改的照样算进去）；最后进货日只往后记，记成「比对后改」
    （旧值 = 现在读到的，别人刚改过就整单停下重来）；这个对方档是本单刚建、还没落盘的，直接并进那条待追加的值。
    """
    rec = _active(rec)
    if not str(code or "").strip():
        return False
    return _party_balance_ops(Path(account_dir), table, code, None if amount is None else Decimal(str(amount)), dated, rec)


def party_balance_ops(account_dir: Path, table: str, code: str, amount: Decimal) -> list:
    """共享增量写（``shared_write``）用：同 :func:`move_party_balance` 的余额那一半，算成「按增量加」的操作（锁内重读再加，别人同时改的
    照样算进去）。老表没有 ``BALANCE`` 或找不到这个码回空清单。"""
    from . import shared_write as W

    field = PARTY_CODE[table]
    t = _open(Path(account_dir), table, dbf.READ_ONLY)
    try:
        if "BALANCE" not in {name.upper() for name in t.field_names}:
            return []
        for r in _live_by_code(account_dir, t, table, field, code):
            return [W.Add(table, W.recno(r), {"BALANCE": Decimal(str(amount))})]
        return []
    finally:
        t.close()


def _party_balance_ops(account_dir: Path, table: str, code: str, amount: Optional[Decimal], dated, rec) -> bool:
    field, last = PARTY_CODE[table], PARTY_LAST_DATE[table]
    for handle, row in _pending_handles(rec, table):
        if str(row.get(field) or "").strip() != code:
            continue
        names = _field_names(account_dir, table)
        changes = {}
        if amount is not None and "BALANCE" in names:
            changes["BALANCE"] = float(Decimal(str(row.get("BALANCE") or 0)) + amount)
        if dated is not None and last in names and (not row.get(last) or row.get(last) < dated):
            changes[last] = dated
        if changes:
            rec.update(handle, changes)
        return True
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        names = {name.upper() for name in t.field_names}
        for r in _live_by_code(account_dir, t, table, field, code):
            number = dbf.recno(r) + 1
            if amount is not None and "BALANCE" in names:
                rec.add(table, number, {"BALANCE": amount})
            if dated is not None and last in names and (r[last] is None or r[last] < dated):
                # 取较晚（同 STLOC 日期栏）：Express 同时存了这个供应商一张更晚的赊购单就留它的日期，不整单撤回（code review 1204 第 11 条）
                rec.latest(table, number, {last: dated})
            return True
        return False
    finally:
        t.close()


def _pending_handles(rec, table: str):
    """本单待追加到 ``table`` 的 (句柄, 值) —— 句柄交 ``rec.update`` 改那条待追加的值。"""
    return [(handle, {str(k).upper(): v for k, v in row.items()}) for handle, row in rec.pending_items(table)]


def _field_names(account_dir: Path, table: str) -> set:
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        return {name.upper() for name in t.field_names}
    finally:
        t.close()


def _cash_customers(account_dir: Path) -> list:
    """这套账里名称是「เงินสด / ขายสด / cash…」的客户码。"""
    t = _open(account_dir, "ARMAS", dbf.READ_ONLY)
    try:
        hits = [
            (getattr(r, "CUSCOD") or "").strip()
            for r in S.live_rows(t)
            if _norm_match(getattr(r, "CUSNAM", "") or "") in {_norm_match(n) for n in _CASH_NAMES}
        ]
    finally:
        t.close()
    return [h for h in hits if h]


def _cash_customer(account_dir: Path) -> str:
    """这套账自己唯一的现金客户;没有或不止一个返回空串。"""
    hits = _cash_customers(account_dir)
    return hits[0] if len(hits) == 1 else ""


AUTO_WALK_IN = "auto_walk_in"  # 载荷 ``customer`` 块的记号（服务端 `express_rules.push.choices.AUTO_WALK_IN`）：「เงินสด」是程序定的，没有人选


def cash_customer_unclear(account_dir, payload) -> bool:
    """散客票写「เงินสด」、这套账没有这个码时，写哪个要不要人定（要就不写、不另建，12-29）：

    - 现金客户不止一个；
    - 一个都没有，但「เงินสด」是程序定的（:data:`AUTO_WALK_IN`）、这本账套此刻已经有现销（或读不出有没有）：服务端读客户表时一张现销都没有才敢自动建，
      之后有人把现销记在别的客户上了，再建一个，以后的散客就都记到它（D-248）。人选了补上的「เงินสด」的不看这一条。

    服务端重读以后会问（:func:`ledger_watch.changed`，两处拒写的地方都叫）。收银日汇总、收银退货（载荷带 ``pos``）照旧不问（D-54）。"""
    from . import ledger_watch, service_vat

    block = payload.get("customer") if isinstance(payload, dict) and isinstance(payload.get("customer"), dict) else {}
    account_dir = Path(account_dir)
    if payload.get("pos") or str(block.get("code") or "").strip() != CASH_CUSTOMER or _code_exists(account_dir, "ARMAS", "CUSCOD", CASH_CUSTOMER):
        return False
    own = len(_cash_customers(account_dir))
    if own == 1 or not own and block.get(AUTO_WALK_IN) is not True:
        return False
    if not own:
        sold = service_vat.cash_sales(account_dir)
        if sold is not None and not any(sold.values()):
            return False
    ledger_watch.changed(account_dir, ("ARMAS.DBF", "ARTRN.DBF"))
    return True


def find_supplier_code(
    account_dir: Path, tax_id: str, name: str, branch: str = ""
) -> Optional[str]:
    """只读查已有供应商码(备份前幂等查重用)。同税号多档定不出唯一时 raise AmbiguousPartyMatch。"""
    return _find_code(
        account_dir, "APMAS", "SUPCOD", "SUPNAM", tax_id, _strip_prename(name), branch
    )


def find_customer_code(
    account_dir: Path, tax_id: str, name: str, branch: str = ""
) -> Optional[str]:
    """只读查已有客户码。同税号多档定不出唯一时 raise AmbiguousPartyMatch。"""
    return _find_code(
        account_dir, "ARMAS", "CUSCOD", "CUSNAM", tax_id, _strip_prename(name), branch
    )


def find_confirmed_new_supplier_code(
    account_dir: Path, tax_id: str, name: str, branch: str = "", rejected: Iterable[str] = ()
) -> Optional[str]:
    """人已确认新建供应商时，要建的这一条是否已在（见 :func:`_find_confirmed_new`；``rejected`` = 载荷 ``rejected_codes``）。"""
    return _find_confirmed_new(
        account_dir, "APMAS", "SUPCOD", "SUPNAM", tax_id, _strip_prename(name), branch, rejected
    )


def find_confirmed_new_customer_code(
    account_dir: Path, tax_id: str, name: str, branch: str = "", rejected: Iterable[str] = ()
) -> Optional[str]:
    """人已确认新建客户时，要建的这一条是否已在（见 :func:`_find_confirmed_new`；``rejected`` = 载荷 ``rejected_codes``）。"""
    return _find_confirmed_new(
        account_dir, "ARMAS", "CUSCOD", "CUSNAM", tax_id, _strip_prename(name), branch, rejected
    )


def _valid_tax(value) -> bool:
    """泰国 13 位税号且 MOD-11 校验位对（全 0 不算）。"""
    raw = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(raw) != 13 or raw == "0" * 13:
        return False
    return (11 - sum(int(raw[i]) * (13 - i) for i in range(12)) % 11) % 10 == int(raw[12])


def _other_tax(printed, master) -> bool:
    """票面税号有效、这一档的税号 13 位又不同 = 另一家（12-15 主会话批：这种不按名称配；写单时随后落进疑似重复转人工——同名一定算疑似重复，
    由人选已有档或确认新建。以前同名就配上，「以主档为准」之后会把别家的税号写进税表）。任一方没有 / 无效照旧可按名称配。"""
    digits = lambda v: "".join(ch for ch in str(v or "") if ch.isdigit())  # noqa: E731
    # 档上的税号只看是不是 13 位（同服务端 ``choices.same_entity_possible``：票面校验位对、档上 13 位且不同 = 别家）
    return _valid_tax(printed) and len(digits(master)) == 13 and digits(printed) != digits(master)


def _find_suspected_dup(
    account_dir: Path,
    table: str,
    codefield: str,
    namefield: str,
    tax_id: str,
    name: str,
) -> Optional[Tuple[str, str]]:
    """精确(税号/名字)未命中时查"疑似重复":核心名归一相似度 ≥ 阈值,但税号不同/缺、
    且非完全同名(完全同名/同税号 _find_code 已处理)。命中返回 (code, 现有名),否则 None。
    给"疑似重复转人工",绝不静默建出重复供应商/客户。"""
    target = _norm_match(name)
    if len(target) < 3:  # 太短的核心名不做模糊(误报高)
        return None
    tax = (tax_id or "").strip()
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        # 已删掉的档不该再拦人:拿它判"疑似重复"会把整票推去人工,而会计打开 Express 压根
        # 看不到那个重复户,只能干瞪眼。
        for r in S.live_rows(t):
            code = (getattr(r, codefield, "") or "").strip()
            if not code:
                continue
            other_tax = (getattr(r, "TAXID", "") or "").strip()
            if tax and other_tax and tax == other_tax:
                continue  # 同税号=真匹配
            cand = _norm_match(getattr(r, namefield, "") or "")
            if not cand:
                continue
            # 能走到这=_find_code 未命中(税号不同/缺)且本行税号≠来件税号。归一同名
            # (cand==target·OCR 声调符/空格变体)是最强疑似重复信号,直接命中、省去相似度计算;
            # 名近(ratio≥阈值)再算。两者都该转人工,绝不静默建重复。
            if (
                cand == target
                or difflib.SequenceMatcher(None, target, cand).ratio() >= _DUP_RATIO
            ):
                return code, (getattr(r, namefield, "") or "").strip()
        return None
    finally:
        t.close()


def find_suspected_supplier_dup(
    account_dir: Path, tax_id: str, name: str
) -> Optional[Tuple[str, str]]:
    return _find_suspected_dup(account_dir, "APMAS", "SUPCOD", "SUPNAM", tax_id, name)


def find_suspected_customer_dup(
    account_dir: Path, tax_id: str, name: str
) -> Optional[Tuple[str, str]]:
    return _find_suspected_dup(account_dir, "ARMAS", "CUSCOD", "CUSNAM", tax_id, name)


def suspected_supplier_dup(account_dir: Path, entry) -> bool:
    """新供应商建前的疑似重复判定(writer 用 · entry 接口收口)。"""
    if entry.supplier_code:
        return False
    return (
        find_suspected_supplier_dup(
            account_dir, entry.supplier_tax_id, entry.supplier_name
        )
        is not None
    )


def suspected_customer_dup(account_dir: Path, entry) -> bool:
    """新客户建前的疑似重复判定(销项 writer 用 · 镜像 suspected_supplier_dup)。"""
    if entry.customer_code:
        return False
    return (
        find_suspected_customer_dup(
            account_dir, entry.customer_tax_id, entry.customer_name
        )
        is not None
    )


def _verify_row(
    account_dir: Path, table: str, codefield: str, code: str, tax_id: str
) -> Optional[str]:
    """读回校验新建的主档行确实落了(code 在 + 税号对得上)。ok 返 None;否则返错误描述。

    只看活行:同码的软删旧档排在前面时,会拿旧档的税号来判新档,对错两个方向都可能误判。
    """
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        for r in _live_by_code(account_dir, t, table, codefield, code):
            want = (tax_id or "").strip()
            got = (getattr(r, "TAXID", "") or "").strip()
            if want and got != want:
                return f"{table} {code} TAXID readback mismatch ({got!r}!={want!r})"
            return None
        return f"{table} row {code} not found after create"
    finally:
        t.close()


def verify_supplier_row(
    account_dir: Path, code: str, tax_id: str = ""
) -> Optional[str]:
    return _verify_row(account_dir, "APMAS", "SUPCOD", code, tax_id)


def verify_customer_row(
    account_dir: Path, code: str, tax_id: str = ""
) -> Optional[str]:
    return _verify_row(account_dir, "ARMAS", "CUSCOD", code, tax_id)


def _put(table, name: str, rec, row: dict) -> None:
    """新建对方档的一行记进记录器(同 dbf 库原样写,``native=False``);``table`` 只读打开,只用来看有哪些栏。"""
    rec.append(name, row, native=False)


def created_parties(rec) -> List[Tuple[str, str, str]]:
    """本单记录器里新建的对方档:[(表, 码, 税号)],给 APPLY 后的 :func:`verify_created`。"""
    return [(table, str(row.get(PARTY_CODE[table]) or "").strip(), str(row.get("TAXID") or "").strip())
            for table in ("APMAS", "ARMAS") for row in _pending(rec, table)]


def verify_created(account_dir: Path, parties) -> Optional[str]:
    """APPLY 之后读回本单新建的对方档(码在 + 税号对得上,同不带记录器时建完即读回那道),再按 Express 的码索引查一次:查不到 = 索引没跟上
    (回错误);同码不止一条 = Express 同一刻也建了这个码,抛 :class:`CodeTakenMeanwhile`(调用方撤回,按「等账套」稍后重写,重写时另发码)。
    全对回 None。"""
    for table, code, tax_id in parties:
        err = _verify_row(account_dir, table, PARTY_CODE[table], code, tax_id)
        if err:
            return err
    for table in ("APMAS", "ARMAS"):
        err = indexed_once(account_dir, table, PARTY_CODE[table], [code for t, code, _tax in parties if t == table])
        if err:
            return err
    return None


ERR_CODE_TAKEN = "ACCOUNT_BUSY_LOCKED"  # 同 dbf_writer.ERR_WAITING_LOCK:撤回后稍后重写(不 import dbf_writer,免得循环)


class CodeTakenMeanwhile(Exception):
    """新建主档的码在写入的同一刻也被 Express 建了(码索引里同码不止一条):调用方撤回整单,按「等账套」稍后重写(重写时另发码)。"""

    code = ERR_CODE_TAKEN

    def __init__(self, table: str, code: str, rows):
        super().__init__(f"{table} code {code} was created meanwhile by someone else (rows {list(rows)})")
        self.table = table


def indexed_once(account_dir: Path, table: str, field: str, codes) -> Optional[str]:
    """APPLY 之后按 Express 的码索引查本单新建的码:每个恰好一条才对。用不了索引(开发回落 / 合成表 / 老账套没这个标签)不查,回 None。
    查不到回错误描述(Express 按码找不到它);不止一条抛 :class:`CodeTakenMeanwhile`。"""
    from . import cdx_lookup

    codes = [c for c in dict.fromkeys(codes) if c]
    if not codes:
        return None
    found = cdx_lookup.find_many(account_dir, table, field, codes, whole_on_miss=False)   # 要核的就是原码在索引里，不补查变体
    if found is None:
        return None
    for code in codes:
        rows = found.get(code) or []
        if not rows:
            return f"{table} index lookup missed {code}"
        if len(rows) > 1:
            raise CodeTakenMeanwhile(table, code, rows)
    return None


def _payterm(table, days) -> dict:
    """新建对方档的账期天数（载荷 21 的 ``payterm``）：给了才写 ``PAYTRM``；没给不写这一栏（Express 默认 0，同以前）。"""
    if days is None or "PAYTRM" not in {name.upper() for name in table.field_names}:
        return {}
    return {"PAYTRM": int(days)}


@_records
def ensure_supplier(
    account_dir: Path,
    entry,
    *,
    created_date: _dt.date,
    userid: str = S.PEARNLY_USERID,
    ap_acc: str = "",
    rec=None,
) -> str:
    """find-or-create 供应商,返回 SUPCOD。照写:只记进记录器(``product_master.recorder_for``),读回见 :func:`verify_created`。"""
    rec = _active(rec)
    if entry.supplier_code:
        return entry.supplier_code
    core = _strip_prename(entry.supplier_name)
    # entry 是 duck-typed 接口(测试桩/旧调用方可能没有 branch 字段),getattr 不是防御过度。
    branch = _branch_no(getattr(entry, "supplier_branch", ""))
    # 人已确认新建（confirmed_new）：不走级联找档、不判疑似重复，只认「要建的这一条已经在了」（同一对方连着两张都带
    # confirmed_new 时第二张复用第一张建的，12-04；同一个记录器里先建的也认）
    if getattr(entry, "supplier_confirmed_new", False):
        found = _find_confirmed_new(account_dir, "APMAS", "SUPCOD", "SUPNAM", entry.supplier_tax_id, core, branch,
                                    rejected=getattr(entry, "supplier_rejected_codes", ()), rec=rec)
    else:
        found = _find_code(account_dir, "APMAS", "SUPCOD", "SUPNAM", entry.supplier_tax_id, core, branch, rec)
    if found:
        return found

    codes = used_codes(account_dir, "APMAS", "SUPCOD", rec)
    code = _next_code(codes, _code_prefix(core))
    accnum = _ap_acc_from_lines(entry.lines, ap_acc or account_rules.default_account(account_dir, _DEFAULT_AP_SLOT))
    if not accnum:
        raise ValueError("新供应商没有可用的应付科目(分录与账套默认科目都没有)")
    # 整单免税的单单头也记税率 7（载荷 12，照原生），但它的新供应商照原生多数建成无税（语料 85 家里 45 家 VATRAT 0 / FLGVAT 0）：
    # 有税率还要有税额才算有税
    has_vat = (str(entry.vat_rate or "0") not in ("0", "")
               and Decimal(str(getattr(entry, "vat_amount", "0") or "0")) != 0)

    t = _open(account_dir, "APMAS", dbf.READ_ONLY)
    try:
        address, rest = _address_fields(t, getattr(entry, "supplier_address", ""))
        _put(t, "APMAS", rec,
            {
                "SUPCOD": code,
                # 类型码照这套账现有供应商最常用的(「00」有的账套没有、有的是「应计费用」)
                # 载荷 21（引导录入）：人在「新建对方」里选了类型（``supplier.type``，写前已核是这套账用过的）就写它
                "SUPTYP": getattr(entry, "supplier_type", "") or account_rules.common_type(account_dir, "APMAS", "SUPTYP"),
                **_payterm(t, getattr(entry, "supplier_payterm", None)),
                "PRENAM": _prename_for(entry.supplier_prename, entry.supplier_name)[:_MAX_PRENAM],
                "SUPNAM": core[:_MAX_NAME],
                **address,
                "VATRAT": 7.0 if has_vat else 0.0,
                "FLGVAT": _supplier_flgvat(getattr(entry, "doctype", ""), has_vat),
                "ACCNUM": accnum,
                "TAXID": entry.supplier_tax_id[:_MAX_TAXID],
                "ORGNUM": int(branch or 0),
                "USERID": userid,
                "CREBY": userid,
                "CREDAT": created_date,
                "CHGDAT": created_date,
                "STATUS": "A",
            }
        )
    finally:
        t.close()
    _note_address_cut(rec, code, rest)
    return code   # 读回在提交后(verify_created)


@_records
def ensure_customer(
    account_dir: Path,
    entry,
    *,
    created_date: _dt.date,
    userid: str = S.PEARNLY_USERID,
    ar_acc: str = "",
    rec=None,
) -> str:
    """find-or-create 客户,返回 CUSCOD。照写:只记进记录器(``product_master.recorder_for``),读回见 :func:`verify_created`。

    现金客户(云端给 เงินสด):这套账里有这个码就用;没有就认这套账自己唯一的现金客户(按名称);
    再没有才建一个 เงินสด(以前直接写这个码,62 套里 56 套根本没有这个客户 → 单据挂在查无此人的客户上)。"""
    rec = _active(rec)
    wanted = ""
    if entry.customer_code:
        if entry.customer_code != CASH_CUSTOMER or _code_exists(account_dir, "ARMAS", "CUSCOD", CASH_CUSTOMER, rec):
            return entry.customer_code
        own = _cash_customer(account_dir)
        if own:
            return own
        wanted = CASH_CUSTOMER
    core = _strip_prename(entry.customer_name) or (CASH_CUSTOMER if wanted else "")
    # 同 ensure_supplier:entry 是 duck-typed 接口,getattr 兼容无 branch 字段的调用方。
    branch = _branch_no(getattr(entry, "customer_branch", ""))
    # 人已确认新建（confirmed_new）：只认「要建的这一条已经在了」，同 ensure_supplier（12-04）
    if wanted:
        found = None
    elif getattr(entry, "customer_confirmed_new", False):
        found = _find_confirmed_new(account_dir, "ARMAS", "CUSCOD", "CUSNAM", entry.customer_tax_id, core, branch,
                                    rejected=getattr(entry, "customer_rejected_codes", ()), rec=rec)
    else:
        found = _find_code(account_dir, "ARMAS", "CUSCOD", "CUSNAM", entry.customer_tax_id, core, branch, rec)
    if found:
        return found

    codes = used_codes(account_dir, "ARMAS", "CUSCOD", rec)
    # 现金客户码被删过(软删行还占着码):不复用这个码,另发一个,免得旧单据指向新档
    code = wanted if wanted and wanted not in codes else _next_code(codes, _code_prefix(core))
    # 现金客户 / 现销:分录借方是现金,不是应收 → 客户档科目取这套账的默认应收科目
    accnum = (account_rules.default_account(account_dir, _DEFAULT_AR_SLOT) if wanted
              else _ar_acc_from_lines(entry.lines, ar_acc or account_rules.default_account(account_dir, _DEFAULT_AR_SLOT)))
    if not accnum:
        raise ValueError("新客户没有可用的应收科目(分录与账套默认科目都没有)")

    t = _open(account_dir, "ARMAS", dbf.READ_ONLY)
    try:
        address, rest = _address_fields(t, getattr(entry, "customer_address", ""))
        _put(t, "ARMAS", rec,
            {
                "CUSCOD": code,
                # 类型码照这套账现有客户最常用的(「00」有的账套没有、有的是「国外应收」)
                # 载荷 21（引导录入）：人在「新建对方」里选了类型（``customer.type``，写前已核是这套账用过的）就写它
                "CUSTYP": getattr(entry, "customer_type", "") or account_rules.common_type(account_dir, "ARMAS", "CUSTYP"),
                **_payterm(t, getattr(entry, "customer_payterm", None)),
                "PRENAM": _prename_for(entry.customer_prename, entry.customer_name)[:_MAX_PRENAM],
                "CUSNAM": core[:_MAX_NAME],
                **address,
                "ACCNUM": accnum,
                "TABPR": "0",
                "TAXID": entry.customer_tax_id[:_MAX_TAXID],
                "ORGNUM": int(branch or 0),
                "USERID": userid,
                "CREBY": userid,
                "CREDAT": created_date,
                "CHGDAT": created_date,
                "STATUS": "A",
            }
        )
    finally:
        t.close()
    _note_address_cut(rec, code, rest)
    return code   # 读回在提交后(verify_created)
