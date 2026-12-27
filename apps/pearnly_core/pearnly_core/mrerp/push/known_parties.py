"""导入前先认 MR.ERP 里已有的对方档，认不出才随单新建（D-104，12-25）；ERP 与 Cowork 同用。

MR.ERP 建档只查编码重不重，不查税号、不查名称；自建的编码又只是税号或名称算出来的，所以老账套里编码不是税号的那一家会被另建一个。
认法与要问的题就是 Express 那一套（`express_rules.push.choices.party_in_book`）：同税号几个档每张票都问，不自动挑、不记忆。

名录（只读，只在推送时按需取，没有定时任务）：

- 列表接口（`apmas` / `armas`，建档前本来就读）带全部对方的编号、编码、名称，**没有税号**；页面搜索也搜不到税号。
- 税号与分店：多出来、改过名的几个逐份读完整资料（`dupdata`，一份约 0.02 秒）；没有存过、变得太多、存的满一天才整份导出一次
  （实测 3375 个客户 5.5 秒；限 60 秒；同一本账套同一边同时只跑一个）。存在状态 Redis 里，键含账号密码的摘要与账套，别的租户、别的账套拿不到。
- 只在 MR.ERP 里改了税号、没改名的，最多一天后才看得到。
- **读不到就停下**（:data:`masters.UNREADABLE`），不当成「没有这一家」去新建。
- 导出时断线、超时、对方 5xx，或等不到别人导完：这时单据还没发出去，错误照原样往上抛，按 `push.failure` 自动再试 / 接着排队（12-27，
  推送自动再试与 D-104 合到一起时补的；原来一次断线就停下要人重推）。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Dict, List, Mapping, Optional, Tuple

from pearnly_core.express_rules.push import choices as rules
from pearnly_core.mrerp import masters, session_cache

MAPPING = "_mrerp_party"        # 冻结进载荷的 ``{"fields": 出题用的票面, "answers": {归类键: 值}, "code"?: 产品已定的编码}``
PICKED = "_mrerp_party_code"    # 认出来的编码记在票上：取码（`_supplier_code` / `resolve_customer_code`）先看它，有它就不建档
SIDES = {"purchase": "suppliers", "sales": "customers"}
_MODULE = {"suppliers": "apmas", "customers": "armas"}
KEEP_SECONDS = 24 * 3600
EXPORT_SECONDS = 60  # 整份导出的硬时限（含收内容）
LOCK_WAIT_SECONDS = 10  # 等别人导完同一份：等不到就让出来、接着排队。等久了，连同等账号锁与导出会超过 Cowork 那 120 秒的领取期限
FEW = 20  # 变了这么多个以内逐份读，再多就整份导出
_TAX, _BRANCH, _NAME = 23, 25, 4  # 完整资料（`dupdata.php`，供应商与客户同位）里的税号、分店码、名称
_PREFIX = "pearnly:mrerp-parties:"


# ── 存着的名录 ─────────────────────────────────────────────────────────────


def cache_name(system_url, username, password, account_set, side) -> str:
    from pearnly_core.mrerp.session import lock_key

    raw = f"{session_cache.key(lock_key(system_url, username), password)}\0{account_set or ''}\0{side}".encode("utf-8")
    return _PREFIX + hashlib.sha256(raw).hexdigest()[:40]


def _load(name) -> Optional[dict]:
    try:
        raw = session_cache._store().get(name)
        value = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001 — 存的坏了、取不到：当没存过，重新导一次
        return None
    return value if isinstance(value, dict) and isinstance(value.get("rows"), dict) else None


def _save(name, rows: Mapping[str, list], at: float) -> None:
    left = int(KEEP_SECONDS - (time.time() - at))
    if left <= 0:
        return
    try:
        session_cache._store().set(name, json.dumps({"at": at, "rows": rows}, ensure_ascii=False, separators=(",", ":")), ex=left)
    except Exception:  # noqa: BLE001 — 存不进只是下次再导一次
        pass


def _joined(listed: Mapping[str, tuple], exported: List[Mapping[str, Any]]) -> Dict[str, list]:
    """列表（``{编号: (编码, 名称)}``）配上导出的税号、分店；导出里没有的不在结果里。"""
    found = {str(row.get("code") or "").strip(): row for row in exported or ()}
    return {ident: [code, name, str(found[code].get("tax_id") or ""), str(found[code].get("branch") or "")]
            for ident, (code, name) in listed.items() if code in found}


def listing(payload: Any, key: str = "inpdupdata") -> Optional[Dict[str, tuple]]:
    """列表接口的回应 → ``{编号: (编码, 名称)}``；不是预期的样子回 None。一个对方都没有时 MR.ERP 不带这一栏。"""
    if not isinstance(payload, dict) or not payload:
        return None
    rows = payload.get(key, [])
    if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) < 3 for row in rows):
        return None
    return {str(row[0]): (str(row[1] or "").strip(), str(row[2] or "").strip()) for row in rows if str(row[1] or "").strip()}


def remember_read(system_url, username, password, account_set, listed: Mapping[str, list], facts: Mapping[str, Any]) -> None:
    """主档整读（`master_export.read`）顺手存下名录：接着推送就不用再导。``listed``：整读时读到的列表行。"""
    for side in _MODULE:
        rows = {str(row[0]): (str(row[1] or "").strip(), str(row[2] or "").strip()) for row in listed.get(side) or () if len(row) >= 3}
        joined = _joined(rows, facts.get(side) or [])
        if rows and len(joined) == len(rows):
            _save(cache_name(system_url, username, password, account_set, side), joined, time.time())


def export_lock(system_url, account_set, side):
    """同一本账套同一边的整份导出同时只跑一个（几个账号进同一本时也是）。"""
    from pearnly_core.mrerp.session import lock_key
    from pearnly_core.session_lock import account_lock

    return account_lock(lock_key(system_url, f"parties {account_set or ''} {side}"), timeout_sec=LOCK_WAIT_SECONDS)


class Directory:
    """一次推送会话里的对方名录。``reader``：`MasterReader`；``request``：会话的业务请求；``name``：:func:`cache_name`（按边）；
    ``lock``：:func:`export_lock`（按边）。"""

    def __init__(self, reader, request, name, lock):
        self.reader, self._request, self._name, self._lock = reader, request, name, lock
        self._rows: Dict[str, Optional[List[Dict[str, str]]]] = {}

    def rows(self, side) -> Optional[List[Dict[str, str]]]:
        """``[{code, name, tax_id, branch}]``；读不到回 None（调用方停下，不许当成没有）。名称去掉称谓：MR.ERP 的称谓另有一栏，人手工建的
        档却常把「บริษัท …」写进名称栏，不去掉就和票面比不上、另建一个（同 ERP `mrerp.push._synced_parties`）。"""
        if side not in self._rows:
            self._rows[side] = self._read(side)
        return self._rows[side]

    def loaded(self, side) -> List[Dict[str, str]]:
        """这次已经读过的名录；没读过回空，不为它去读。"""
        return list(self._rows.get(side) or ())

    def forget(self, side) -> None:
        """这一边的档刚改过（`party_tax`）：存着的名录作废，下次重取。"""
        self._rows.pop(side, None)
        try:
            session_cache._store().delete(self._name(side))
        except Exception:  # noqa: BLE001 — 删不掉只是税号晚一天跟上
            pass

    def codes(self, side) -> Optional[set]:
        """列表里此刻有的编码（不取税号）；读不到回 None。"""
        listed = listing(self.reader.listbox(_MODULE[side]))
        return None if listed is None else {code for code, _label in listed.values()}

    def tax_of(self, side, code) -> Optional[str]:
        """这个编码此刻的税号（现读那一份资料，约 0.02 秒，不为它整份导出）；列表里没有这个编码回空串，读不到回 None。"""
        listed = listing(self.reader.listbox(_MODULE[side]))
        if listed is None:
            return None
        ident = next((ident for ident, (found, _label) in listed.items() if found == code), None)
        if ident is None:
            return ""
        record = self.reader.record(_MODULE[side], ident)
        return str(record[_TAX] or "").strip() if isinstance(record, list) and len(record) > _BRANCH else None

    def _read(self, side):
        listed = listing(self.reader.listbox(_MODULE[side]))
        if listed is None:
            return None
        stored, name = _load(self._name(side)), self._name(side)
        kept, at = ((stored["rows"], float(stored.get("at") or 0)) if stored else ({}, 0.0))
        full = {ident: kept[ident] for ident, row in listed.items() if ident in kept and tuple(kept[ident][:2]) == row}
        changed = [ident for ident in listed if ident not in full]
        fresh = bool(stored) and time.time() - at < KEEP_SECONDS
        if not fresh or len(changed) > FEW:
            exported = self._export(side, listed)
            if exported is None:
                return None
            full, at = _joined(listed, exported), time.time()
            changed = [ident for ident in listed if ident not in full]
            if len(changed) > FEW:  # 导出与列表对不上：不知道那些是谁，当读不到
                return None
        for ident in changed:
            record = self.reader.record(_MODULE[side], ident)
            if not isinstance(record, list) or len(record) <= _BRANCH:
                return None
            full[ident] = [*listed[ident], str(record[_TAX] or "").strip(), str(record[_BRANCH] or "").strip()]
        if changed or not fresh or len(kept) != len(full):
            _save(name, full, at)
        return [{"code": code, "name": rules._strip_prename(label), "tax_id": tax, "branch": branch} for code, label, tax, branch in (full[ident] for ident in listed)]

    def _export(self, side, listed) -> Optional[List[Mapping[str, Any]]]:
        from pearnly_core.mrerp import master_export
        from pearnly_core.mrerp.push.models import MRERPTechnicalError

        if not listed:
            return []
        module, code_key, prefix = master_export.EXPORTS[side]
        base = str(getattr(self.reader, "_base", "") or "")
        headers = {"X-Requested-With": "XMLHttpRequest", "Origin": base, "Referer": f"{base}/login/mainmenu.php"}
        try:
            with self._lock(side):
                # 范围取导出页自己的编码清单首末（按编码排好，同 `master_export.export`）；列表接口那份按记录号排，首末不一定盖得全
                found = masters.parse_listbox(self._request("POST", f"{module}/component/bshlistboxdata.php", data={}, headers=headers).text or "")
                codes = [str(item[1]).strip() for item in (found or {}).get(code_key) or () if isinstance(item, list) and len(item) >= 2
                         and str(item[1]).strip()]
                if not codes:
                    return None  # 列表里有对方、导出页却没有编码：不是预期的样子
                response = self._request("POST", f"{module}/component/expdata.php", data={f"{prefix}begin": codes[0], f"{prefix}end": codes[-1]},
                                         headers={"Referer": headers["Referer"]}, within=EXPORT_SECONDS)
            return master_export.parties(master_export.xlsx_rows(response.content or b""), customer=side == "customers")
        except master_export.ExportError:
            return None  # 回的不是表：读不到
        except MRERPTechnicalError as error:
            if error.temporary:
                raise  # 断线、超时、5xx：自动再试（等不到锁、被踢、要重新登录的也往上抛）
            return None


# ── 这张票是哪一家 ──────────────────────────────────────────────────────────


def frozen(fields: Mapping[str, Any], direction: str, remembered_party: Mapping[str, str], code: str = "", tax: str = "") -> Dict[str, Any]:
    """准备推送时冻结进载荷的：出题用的票面（只留认对方要的几栏）与记过的相关答案。``code``：产品自己的主档已定的编码，``tax``：那一档
    在产品主档里的税号（导入那一步核是不是还是同一家）。"""
    side = "buyer" if direction == "sales" else "seller"
    keys = [f"{side}_{key}" for key in ("name", "tax", "branch", "branch_text")] + ["buyer_customer_no", "ticket_key", "party_code", "party_code_tax", "party_picked"]
    return {"fields": {key: fields[key] for key in keys if fields.get(key) not in (None, "")},
            "answers": rules.party_answers(remembered_party, fields, direction), **({"code": code} if code else {}), **({"code_tax": tax} if code and tax else {})}


STOP_TEXT = "the party needs a choice among the records already in MR.ERP"


def is_stop(reason) -> bool:
    """推送停在「对方在 MR.ERP 里是哪个档要人选」（:func:`stop_reason`）：人选一次、用原按钮再推。"""
    return STOP_TEXT in str(reason or "")


def stop_reason(question: Mapping[str, Any], direction: str) -> str:
    """停下的原因：用写 Express 时同一组原因码，两产品照同一套「对方要选」处理与显示。"""
    who = "CUSTOMER" if direction == "sales" else "SUPPLIER"
    return f"[{who}_{'DUP_SUSPECTED' if question.get('similar') else 'BRANCH_AMBIGUOUS'}] {STOP_TEXT}"


def settle(history: Dict[str, Any], mappings: Mapping[str, Any], direction: str, directory: "Directory", derived: str) -> Tuple[str, List[Dict[str, str]]]:
    """导入那一步定这张票挂哪个档（就地记在票上，:data:`PICKED`）→ ``(停下的原因 | "", 要存回去的候选行)``。读不到名录：停下、不新建。
    现读了名录的，不论停不停都交回这张票的那一组（:func:`related`）：存回去盖掉旧的，回来出题照现在的样子。"""
    told = (mappings or {}).get(MAPPING) or {}
    if told.get("code"):
        # 产品按自己同步来的主档已经定了（ERP）：核这个编码此刻还在不在列表里、是不是同一家（D-139：同期接着两本账套、或主档还没跟上时，
        # 这本里同一个编码可能是税号不同的另一家）。是另一家就不照它，往下按现读的名录再认
        codes = directory.codes(SIDES[direction])
        if codes is None:
            return masters.UNREADABLE, []
        if told["code"] in codes:
            wanted, now = rules.digits(told.get("code_tax")), ""
            if len(wanted) == 13:  # 没有税号的比不出来，不为它多读
                now = directory.tax_of(SIDES[direction], told["code"])
                if now is None:
                    return masters.UNREADABLE, []
            if not rules.other_tax(wanted, now):
                history[PICKED] = told["code"]
                return "", []
    rows = directory.rows(SIDES[direction])
    if rows is None:
        return masters.UNREADABLE, []
    fields = {**(history.get("fields") if isinstance(history.get("fields"), dict) else {}), **(told.get("fields") or {})}
    code, question = decide(fields, direction, rows, told.get("answers") or {}, derived)
    group = related(fields, direction, rows, question, derived)
    if question:
        return stop_reason(question, direction), group
    if code:
        history[PICKED] = code
    return "", group


def asked_rows(question: Mapping[str, Any], rows: List[Mapping[str, str]]) -> List[Dict[str, str]]:
    """这一题列出的那几个档（带税号、分店）。"""
    codes = {str(option.get("code") or "") for option in question.get("options") or ()}
    return [dict(row) for row in rows if row["code"] in codes]


def group_key(fields: Mapping[str, Any], direction: str) -> str:
    """这张票的对方归哪一组候选：13 位税号按税号，否则按去掉称谓的名称。"""
    name, tax, _branch = rules._party(fields, direction)
    tax = rules.digits(tax)
    return f"{direction}|{tax}" if len(tax) == 13 else f"{direction}|name:{rules.norm_name(name)}"


def related(fields: Mapping[str, Any], direction: str, rows: List[Mapping[str, str]], question: Optional[Mapping[str, Any]], derived: str
            ) -> List[Dict[str, str]]:
    """这张票在名录里牵涉的档（带 ``group``）：同税号的、完全同名的、题里列的、要用的编码那一档。存回主档观测，整组盖掉旧的。"""
    name, tax, _branch = rules._party(fields, direction)
    wanted, core = rules.digits(tax), rules._norm_space(rules._strip_prename(name))
    codes = {str(option.get("code") or "") for option in (question or {}).get("options") or ()} | ({derived} if derived else set())
    group = group_key(fields, direction)
    return [{**dict(row), "group": group} for row in rows
            if row["code"] in codes or (len(wanted) == 13 and rules.digits(row.get("tax_id")) == wanted)
            or (core and rules._norm_space(row.get("name")) == core)]


def kept(rows: Any, now) -> List[Dict[str, str]]:
    """存回的候选里一天内读到的（``at`` 是读到的时刻，同 `masters.observe`）：再旧的不拿来出题，交导入那一步现读。"""
    from datetime import datetime, timedelta

    out = []
    for row in rows or ():
        try:
            seen = datetime.fromisoformat(str(row.get("at") or ""))
        except ValueError:
            continue
        if now - seen.replace(tzinfo=None) < timedelta(seconds=KEEP_SECONDS):
            out.append(row)
    return out


def decide(fields: Mapping[str, Any], direction: str, rows: List[Mapping[str, str]], answers: Mapping[str, str], derived: str
           ) -> Tuple[str, Optional[Dict[str, Any]]]:
    """→ ``(MR.ERP 里已有的编码 | "" 要新建, None)`` 或 ``("", 要人答的题)``。``derived``：不认的话会自建的那个编码。"""
    found, question = rules.party_in_book(fields, direction, rows, answers)
    if question:
        return "", question
    if found != rules.NEW and any(row["code"] == found for row in rows):
        return found, None  # 不在名录里的编码（来源单挂着别的账本的码、档已删）不算认到
    taken = next((row for row in rows if row["code"] == derived), None)
    if taken is None:
        return "", None
    name, tax, _branch = rules._party(fields, direction)
    if len(rules.digits(taken.get("tax_id"))) == 13 == len(rules.digits(tax)) and rules.digits(taken["tax_id"]) != rules.digits(tax):
        # 要用的编码已经是别家的档：导入会把单挂到它身上，不能当新建；人看过、选了它（档上的税号是旧的、记错的）才挂。
        # 答案记在这张票自己的键上：和「选已有档还是新建」共用一个键时，两题的答案互相盖掉，答完又问、绕不出来
        subject = rules.party_document_subject(fields, direction)
        if str((answers or {}).get(subject) or "").strip() == derived:
            return derived, None
        return "", {"kind": "party", "subject": subject, "label": name, "similar": True,
                    "options": rules._party_options([taken]), "current": ""}
    return derived, None  # 以前自动建过的同一个


def question(fields: Mapping[str, Any], direction: str, rows: List[Mapping[str, str]], answers: Mapping[str, str]) -> Optional[Dict[str, Any]]:
    """导入前（产品出题、收答案时）这张票要人答的对方档那一题，判法与导入那一步（:func:`decide`）同一份；不用问回 None。
    「要用的编码已是别家的档」只在票面税号 13 位时出现，那时自建的编码就是税号，所以这里按税号代入，不必知道产品怎么算编码。"""
    tax = rules.digits(rules._party(fields, direction)[1])
    return decide(fields, direction, list(rows or ()), answers, tax if len(tax) == 13 else "")[1] if rows else None


def written_new(told: Mapping[str, Any], direction: str, code: str) -> List[str]:
    """这张按「新建」写成了（``told``：冻结进载荷的那份）→ 这一家记成「新建」的归类键，调用方改记成实际用的编码 ``code``（同写 Express 的
    `choices.written_new_party`）：下一张直接照它，不受单上自动挂着哪个同名档影响。编码是人在这张单上选的、或只答给这一张的，不改。"""
    fields, answers = (told or {}).get("fields") or {}, (told or {}).get("answers") or {}
    direction = "sales" if direction == "sales" else "purchase"
    if not code or not fields or (told or {}).get("code") or rules.picked_party(fields, direction, answers) \
            or str(answers.get(rules.party_document_subject(fields, direction)) or "").strip() == code:
        return []
    name, tax, branch = rules._party(fields, direction)
    subject = rules.party_subject(direction, tax, branch, name)
    return [subject] if str(answers.get(subject) or "").strip() == rules.NEW else []


__all__ = ["Directory", "FEW", "KEEP_SECONDS", "MAPPING", "PICKED", "SIDES", "asked_rows", "cache_name", "decide", "frozen", "group_key", "is_stop",
           "kept", "listing", "question", "related", "remember_read", "settle", "stop_reason", "written_new"]
