"""账套选择的存取（规则见 `push/express/choices.py`）：按「连接 + 账套 + 类别 + 归类键」记会计选的一个值。

只经推送服务写（调用方已按这张票与这条连接的推送权限核过）；原生接口的读、建、改、删、分享一律拒绝。
每次写入记下谁、什么时候选的，重复写同一个值不产生新版本。

改值记录（`Cowork Express Choice Change`，数字会计员第 3 期 R1，10-18）：账套记忆里科目、现 / 赊（`automation.OVERRIDE_KINDS`）记过的值被人
改成别的——复核页 / 待处理页选的（`service.save_choices`）、复核页改的付款方式推出去时记下的（`remember_payment`）、主档页改的
（`companies.choices.set_value`）都经 `record`；存公司规则顶掉同键记忆的经 `forget(replaced_by=…)`——各记一行「账套、类、归类键、
旧值 → 新值、谁、何时」。自动推判档时 `overrides` 取这份账套近 `automation.OVERRIDE_DAYS` 天的（一次查询、≤ `OVERRIDE_SCAN_MAX` 行），
`automation.overruled` 判：别家（或这家）刚被人改掉的同一个记忆值，这家凭改法之前攒的证据不再算规则定。保留 `OVERRIDE_KEEP_DAYS`
天：每记一行顺手删这份账套更早的（零常驻、不加定时任务）。同一事务里写，推送准备整笔回滚时（复核页「要选的项」、自动推判定只看不记）
一起回滚。
"""
import contextlib
import contextvars
import datetime as dt
import hashlib
import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from pearnly_cowork.push.express.automation import OVERRIDE_DAYS, OVERRIDE_KINDS
from pearnly_core.express_operator.menu_choice import KIND as OPERATOR_FORM
from pearnly_core.express_rules.push.choices import (DETAIL, KINDS as RULE_KINDS, UNIT, is_document_subject, several_party_taxes,
                                                     stale_party_subject)
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_core.transaction import keyed

# 记得住的类：写账规则那几类（`express_rules.push.choices.KINDS`）+ 代录子菜单选哪一项（``operator_form``，归类键 = 单据种类、
# 值 = 菜单文字，评估 2026-11-05 修法 D）。``operator_form`` 不是写账规则：不进 `remembered`（推送判定、自动推指纹的输入照旧），
# 交代录时经 `operator_form` 读；公司主档页「记住的选择」经 `of_sets` 列出、可删可改（改值的可选项见 `menu_stops`）
# 代录中途配方外的业务选择框（CC 桌面版 1.12.23）：对象 = 框指纹，值 = 人选的按钮原文；按这份账套记，交代录时经
# :func:`operator_dialogs` 带进载荷 ``operator.dialog_answers``。同子菜单不是写账规则，不进 :func:`remembered`。
OPERATOR_DIALOG = "operator_dialog"
OPERATOR_DIALOGS_MAX = 50
# 新建存货的「允许负库存」（``negallow``，值 Y / N，12-17）：按存货题同一个归类键记，只有 Y 进载荷（`express_rules.push.new_item_negallow`）
NEGALLOW = "negallow"
KINDS = RULE_KINDS + (OPERATOR_FORM, DETAIL, OPERATOR_DIALOG, NEGALLOW, UNIT)
MENU_STOP_PREFIX = "[OPERATOR_MENU_CHOICE]"  # CC 回执的原因码写在推送记录原因开头（``worker._ack_operator``）
MENU_SCAN_MAX = 50
DOCTYPE = "Cowork Express Choice"
OVERRIDE_DOCTYPE = "Cowork Express Choice Change"
DOCTYPES = (DOCTYPE, OVERRIDE_DOCTYPE)
# 改值记录留多久（> R1 的 60 天窗口，留一个季度给统计与复核）与一次最多取几行（按改的时间新 → 旧）
OVERRIDE_KEEP_DAYS = 90
OVERRIDE_SCAN_MAX = 200
VALUE_MAX = 140  # 一个答案最长多少字（MR.ERP 按名称认的客户，编码就是名称，`mrerp.questions.NAME_MAX`）；与字段长度一致
_WRITE = object()


def deny(*args, **kwargs):
    frappe.throw(_("Not Permitted"), frappe.PermissionError)


def deny_query(*args, **kwargs):
    return "1=0"


def reject_share(doc, method=None):
    if doc.share_doctype in DOCTYPES:
        deny()


def guard(doc):
    if doc.flags.cowork_choice_write is not _WRITE:
        deny()


def _key(connection, account_set, kind, subject):
    return hashlib.sha256(json.dumps([connection, account_set, kind, subject], ensure_ascii=False)
                          .encode()).hexdigest()


_ASSUMED = contextvars.ContextVar("cowork_express_assumed", default=None)


@contextlib.contextmanager
def assuming(values):
    """这个范围里 :func:`remembered` 把 ``values``（``{kind: {subject: value}}``）当作记过的：只给引导卡「只看」那次判定用（卡上点了、
    还没交的物料，`assistant.precheck_source.check`，同 ERP `express.choices.assuming`），不写库；推送准备、自动推从不在这个范围里。"""
    token = _ASSUMED.set(values or None)
    try:
        yield
    finally:
        _ASSUMED.reset(token)


def remembered(connection, account_set) -> dict:
    """这份账套里记过的写账规则选择：`{kind: {subject: value}}`（值为空的不算；代录子菜单 ``operator_form`` 不在内）。"""
    account_set = normalize_express_account_key(account_set)
    rows = frappe.db.sql(f"""SELECT kind, subject, value FROM `tab{DOCTYPE}`
        WHERE connection=%s AND account_set=%s AND kind!=%s AND kind!=%s AND COALESCE(value, '')!=''""",
                         (connection, account_set, OPERATOR_FORM, OPERATOR_DIALOG), as_dict=True)
    found = {kind: {} for kind in RULE_KINDS}
    for row in rows:
        found.setdefault(row.kind, {})[row.subject] = row.value
    for kind, values in (_ASSUMED.get() or {}).items():
        found.setdefault(kind, {}).update(values)
    return found


def operator_form(connection, account_set, doc_type) -> str:
    """这份账套这种单（``HP`` / ``RR`` …）记住的代录子菜单文字（代录载荷 ``operator.form_choice``）；没记过回空串。"""
    doc_type = str(doc_type or "").strip().upper()
    if not connection or not account_set or not doc_type:
        return ""
    found = frappe.db.sql(f"""SELECT value FROM `tab{DOCTYPE}` WHERE connection=%s AND account_set=%s AND kind=%s
        AND subject=%s AND COALESCE(value, '')!='' LIMIT 1""",
                          (connection, normalize_express_account_key(account_set), OPERATOR_FORM, doc_type))
    return str(found[0][0] or "") if found else ""


def operator_dialogs(connection, account_set) -> dict:
    """这份账套答过的代录中途选择框 ``{指纹: 按钮原文}``（最近答的 50 个）；没答过回空。"""
    if not connection or not account_set:
        return {}
    rows = frappe.db.sql(f"""SELECT subject, value FROM `tab{DOCTYPE}` WHERE connection=%s AND account_set=%s AND kind=%s
        AND COALESCE(value, '')!='' ORDER BY chosen_at DESC LIMIT {OPERATOR_DIALOGS_MAX}""",
                         (connection, normalize_express_account_key(account_set), OPERATOR_DIALOG), as_dict=True)
    return {str(row.subject or ""): str(row.value or "") for row in rows if row.subject}


def chosen_at(connection, account_set, kind, subject):
    """这份账套里这一项（类别 + 归类键）最近一次选的时间；没记过（或值为空）回 None。"""
    account_set = normalize_express_account_key(account_set)
    found = frappe.db.sql(f"""SELECT chosen_at FROM `tab{DOCTYPE}`
        WHERE connection=%s AND account_set=%s AND kind=%s AND subject=%s AND COALESCE(value, '')!=''
        LIMIT 1""", (connection, account_set, kind, subject))
    return found[0][0] if found else None


def latest(connection, account_sets, kind, subjects) -> dict:
    """几份账套里同一类别、这些归类键最近一次选的值：`{subject: value}`（按选的时间，新的优先；值为空的不算）。"""
    sets = sorted({normalize_express_account_key(item) for item in account_sets or () if item})
    subjects = sorted({subject for subject in subjects or () if isinstance(subject, str) and subject})
    if not sets or not subjects or kind not in KINDS:
        return {}
    rows = frappe.db.sql(f"""SELECT subject, value FROM `tab{DOCTYPE}`
        WHERE connection=%s AND kind=%s AND account_set IN %s AND subject IN %s AND COALESCE(value, '')!=''
        ORDER BY chosen_at DESC""", (connection, kind, tuple(sets), tuple(subjects)), as_dict=True)
    found = {}
    for row in rows:
        found.setdefault(row.subject, row.value)
    return found


def record(connection, account_set, kind, subject, value, label="", only_if=None):
    """:func:`_record`；两个人同一刻记同一项时后到的改成它的值，不报「已存在」（12-28，`transaction.keyed`）。"""
    return keyed.write(lambda taken: _record(connection, account_set, kind, subject, value, label, only_if, taken))


def _record(connection, account_set, kind, subject, value, label, only_if, taken):
    """记一个选择（同键覆盖）；返回是否有变化。``only_if``：给了就只在这一项此刻（加锁读出）仍是这个值时才改（收写成回执时把记成
    「新建」的对方改成回执带回的码：期间有人改过就不覆盖，`push.native.completion`）。"""
    if kind in KINDS and (not isinstance(subject, str) or not subject.strip()):
        frappe.throw(_("cowork.choice.subject_missing"))
    if kind not in KINDS or len(subject) > 1000:
        frappe.throw(_("connection.config_invalid"))
    value = str(value or "").strip()
    if len(value) > VALUE_MAX:
        frappe.throw(_("connection.config_invalid"))
    account_set = normalize_express_account_key(account_set)
    name = _key(connection, account_set, kind, subject)
    existing = taken or frappe.db.exists(DOCTYPE, name)
    doc = frappe.get_doc(DOCTYPE, name, for_update=True) if existing else frappe.get_doc({
        "doctype": DOCTYPE, "input_key": name, "connection": connection, "account_set": account_set,
        "kind": kind, "subject": subject, "record_revision": 0})
    if only_if is not None and (not existing or str(doc.value or "").strip() != str(only_if)):
        return False
    if existing and (doc.value or "") == value:
        return False
    before = str(doc.value or "").strip() if existing else ""
    doc.update({"value": value, "label": str(label or "")[:200], "chosen_by": frappe.session.user,
                "chosen_at": now_datetime(), "record_revision": int(doc.record_revision or 0) + 1})
    doc.flags.cowork_choice_write = _WRITE
    doc.flags.ignore_permissions = True
    doc.flags.ignore_version = True
    if existing:
        doc.save(ignore_permissions=True)
    else:
        doc.insert(ignore_permissions=True)
    _log_override(connection, account_set, kind, subject, before, value, "choice")
    if kind in PER_DOCUMENT:
        _prune_per_document(connection, kind)
    elif kind in DOCUMENT_ANSWERED and is_document_subject(subject):
        _prune_per_document(connection, kind, PARTY_DOCUMENT_LIKE)
    return True


PER_DOCUMENT_DAYS = 90


def _prune_per_document(connection, kind, like=None) -> None:
    """只管一张单的答案（A7、没有记号的对方档）不越积越多：记一条新的时，顺手删掉这条连接 90 天前的同类（不开定时任务；还没写的
    旧单到时重问一次）。``like``：只删归类键像这样的（对方档只删单张键，长期记住的不动）。"""
    from frappe.utils import add_days

    filters = {"connection": connection, "kind": kind, "chosen_at": ["<", add_days(now_datetime(), -PER_DOCUMENT_DAYS)]}
    if like:
        filters["subject"] = ["like", like]
    frappe.db.delete(DOCTYPE, filters)


def _log_override(connection, account_set, kind, subject, before, after, source):
    """R1 的改值记录：账套记忆里这一类记过的值 ``before`` 被人改成 ``after``（`OVERRIDE_KINDS`；第一次记、同值不记）。顺手删这份
    账套 `OVERRIDE_KEEP_DAYS` 天前的（按账套、按时间，参数化）。``account_set`` 已规范化。"""
    before, after = str(before or "").strip(), str(after or "").strip()
    if kind not in OVERRIDE_KINDS or not before or before == after:
        return
    now = now_datetime()
    doc = frappe.get_doc({"doctype": OVERRIDE_DOCTYPE, "connection": connection, "account_set": account_set,
                          "kind": kind, "subject": subject, "old_value": before[:60], "new_value": after[:60],
                          "changed_by": frappe.session.user, "changed_at": now, "source": source})
    doc.flags.cowork_choice_write = _WRITE
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)
    frappe.db.sql(f"""DELETE FROM `tab{OVERRIDE_DOCTYPE}` WHERE connection=%s AND account_set=%s AND changed_at < %s""",
                  (connection, account_set, now - dt.timedelta(days=OVERRIDE_KEEP_DAYS)))


def label(connection, account_set, kind, subject) -> str:
    """记一个选择时存的名称（没有回空串）。"""
    name = _key(connection, normalize_express_account_key(account_set), kind, subject)
    return str(frappe.db.get_value(DOCTYPE, name, "label") or "")


def set_aside(connection, account_set, kind, subject, value) -> None:
    """人在一张单上定了与记住的不同的值：记住的不动（12-23），只记一条改值（R1）。同一个对象同样的改法一天只记一条（同一张重新准备几次）。"""
    account_set = normalize_express_account_key(account_set)
    before = str(frappe.db.get_value(DOCTYPE, _key(connection, account_set, kind, subject), "value") or "").strip()
    if frappe.db.exists(OVERRIDE_DOCTYPE, {"connection": connection, "account_set": account_set, "kind": kind, "subject": subject,
                                           "old_value": before[:60], "new_value": str(value or "").strip()[:60],
                                           "changed_at": [">=", now_datetime() - dt.timedelta(days=1)]}):
        return
    _log_override(connection, account_set, kind, subject, before, value, "choice")


def overrides(connection, account_set, values, since=None) -> list:
    """R1：这份账套里近 `automation.OVERRIDE_DAYS` 天（或 ``since`` 之后）有人把账套记忆的这些值改掉的记录 ``[{kind, old, new,
    at}]``（新 → 旧，最多 `OVERRIDE_SCAN_MAX` 行）。``values``：``{类: 记忆的值}``（科目码、现 / 赊 cash / credit，只认
    `OVERRIDE_KINDS`）；都没有就不查库。一次查询，走 ``connection_kind_changed_index``（连接 + 类 + 时间）。只读，调用方已核过权限。"""
    wanted = {kind: str(value or "").strip() for kind, value in (values or {}).items()
              if kind in OVERRIDE_KINDS and str(value or "").strip()}
    account_set = normalize_express_account_key(account_set)
    if not connection or not account_set or not wanted:
        return []
    since = since or (now_datetime() - dt.timedelta(days=OVERRIDE_DAYS))
    rows = frappe.db.sql(f"""SELECT kind, old_value, new_value, changed_at FROM `tab{OVERRIDE_DOCTYPE}`
        WHERE connection=%s AND kind IN %s AND changed_at >= %s AND account_set=%s AND old_value IN %s
        ORDER BY changed_at DESC LIMIT %s""",
                         (connection, tuple(sorted(wanted)), since, account_set, tuple(sorted(set(wanted.values()))),
                          OVERRIDE_SCAN_MAX), as_dict=True)
    return [{"kind": row.kind, "old": row.old_value, "new": row.new_value or "", "at": row.changed_at} for row in rows]


CHOICE_FIELDS = ["name", "account_set", "kind", "subject", "label", "value", "chosen_by", "chosen_at"]


# 只管一张单的答案（A7 明细对不上，键带单号）：存在账套记忆里供再准备时用，但不是给人看的长期选择——不进「记住的选择」
PER_DOCUMENT = (DETAIL,)
# 同税号几个对方档、这张票没有记号时只管这一张的对方档答案（归类键 ``方向|税号|doc:票号``，`choices.is_document_subject`，12-14）：
# 同上，不列、按天清
PARTY_DOCUMENT_LIKE = "%|doc:%"
# 答案能只管一张票的类：对方档；定不了抵不抵的采购票（没读到买方、票种认不出）；没读到对方的票的付款、整单科目、服务品税口径（12-24）
DOCUMENT_ANSWERED = ("party", "vat", "payment", "account", "service_vat")


def of_sets(connection, account_sets) -> list:
    """一家公司各年度账套（公司主档，ADR-020）里记过的选择（含代录子菜单），新 → 旧，全部（值为空的不算；
    12-22 去掉条数上限：后面的照样在推送时生效，页面上却看不到、删不了）。只读；调用方已核过
    这条连接的推送权限，合并同类（同一类别、同一归类键只留最新一条）由调用方做。"""
    sets = sorted({normalize_express_account_key(item) for item in account_sets or () if item})
    if not connection or not sets:
        return []
    return frappe.db.sql(f"""SELECT {", ".join(CHOICE_FIELDS)} FROM `tab{DOCTYPE}`
        WHERE connection=%s AND account_set IN %s AND COALESCE(value, '')!='' AND kind NOT IN %s
        AND NOT (kind IN %s AND subject LIKE %s)
        ORDER BY chosen_at DESC""", (connection, tuple(sets), tuple(sorted(PER_DOCUMENT)), DOCUMENT_ANSWERED, PARTY_DOCUMENT_LIKE),
                         as_dict=True)


def menu_stops(connection, account_sets, limit=MENU_SCAN_MAX) -> dict:
    """这条连接这几份账套最近停在定制菜单子菜单的代录单，各（账套, 单种）最近一次 CC 读到的候选：``{(规范账套键, 单种):
    [候选的值]}``（公司主档页改代录子菜单时的可选项）。读推送记录存下的回执 ``meta.operator``（`menu_choice.stopped_at`），按
    「连接 + 状态 + 建立时间」索引取最近 ``limit`` 条；只读，调用方已核过这条连接的推送权限。"""
    import json as _json

    from pearnly_core.express_operator.menu_choice import stopped_at

    sets = {normalize_express_account_key(item) for item in account_sets or () if item}
    if not connection or not sets:
        return {}
    rows = frappe.db.sql("""SELECT account_key, response_json FROM `tabCowork Push Record`
        WHERE connection=%s AND status='manual' AND reason LIKE %s ORDER BY created_at DESC LIMIT %s""",
                         (connection, MENU_STOP_PREFIX.replace("_", "\\_") + "%", int(limit)), as_dict=True)
    found = {}
    for row in rows:
        account_set = normalize_express_account_key(row.account_key)
        if account_set not in sets:
            continue
        try:
            doc_type, codes = stopped_at(_json.loads(row.response_json or "{}"))
        except ValueError:
            continue
        if doc_type:
            found.setdefault((account_set, doc_type), codes)
    return found


def forget(connection, account_sets, kind, subjects, replaced_by=None) -> int:
    """删掉这几份账套里这一类、这些归类键的选择（真删）：一家公司的所有年度一起删，否则 `latest()` 会从别的年度把它
    找回来。回删掉的条数。调用方已核过这条连接的推送权限。``replaced_by``：存公司规则顶掉同键记忆时规则的值（`companies.choices`），
    记过的值与它不同就记一行改值（R1，来源 ``rule``）；主档页直接删一条不给（删不是改成别的）。"""
    sets = sorted({normalize_express_account_key(item) for item in account_sets or () if item})
    subjects = sorted({subject for subject in subjects or () if isinstance(subject, str) and subject})
    if not connection or not sets or not subjects or kind not in KINDS:
        return 0
    rows = frappe.db.sql(f"""SELECT name, account_set, subject, value FROM `tab{DOCTYPE}` WHERE connection=%s AND kind=%s
        AND account_set IN %s AND subject IN %s FOR UPDATE""", (connection, kind, tuple(sets), tuple(subjects)),
                         as_dict=True)
    if rows:
        frappe.db.delete(DOCTYPE, {"name": ["in", [row.name for row in rows]]})
        if replaced_by is not None:
            for row in rows:
                _log_override(connection, row.account_set, kind, row.subject, row.value, replaced_by, "rule")
    return len(rows)



SEVERAL_SCAN = 40  # 一次按几个税号查（LIKE 前缀，参数化）


def forget_several(connection, account_set, config) -> int:
    """这份账套主档里同税号有几个对方档的那些对方（`choices.several_party_taxes`），删掉它们记过的长期对方档记忆（12-14 用户：
    新的压住旧的，旧的直接删）：只管一张票的答案（``|doc:``）不动、单档税号不动；每删一条记一行改值记录（`log_several`）。
    主档读回时（钩子 ``cowork_account_masters_read``）、准备推送遇到几个档时、迁移补丁时调用；同一事务。
    回删掉几条。``config`` 是这份账套的主档（``reported_customers`` / ``reported_suppliers``）。"""
    several = several_party_taxes(config)
    prefixes = [f"{direction}|{tax}|" for direction, taxes in several.items() for tax in sorted(taxes)]
    account_set = normalize_express_account_key(account_set)
    if not connection or not account_set or not prefixes:
        return 0
    removed = 0
    for start in range(0, len(prefixes), SEVERAL_SCAN):
        part = prefixes[start:start + SEVERAL_SCAN]
        query = f"""SELECT name, subject, value FROM `tab{DOCTYPE}` WHERE connection=%s AND account_set=%s
            AND kind='party' AND subject NOT LIKE %s AND ({" OR ".join(["subject LIKE %s"] * len(part))}) LIMIT 2000
            FOR UPDATE"""
        params = (connection, account_set, PARTY_DOCUMENT_LIKE, *[prefix + "%" for prefix in part])
        rows = frappe.db.sql(query, params, as_dict=True)  # loop-query: 每批 SEVERAL_SCAN 个税号查一次，有界
        stale = [row for row in rows if stale_party_subject(row.subject, several)]
        if stale:
            frappe.db.delete(DOCTYPE, {"name": ["in", [row.name for row in stale]]})
            for row in stale:
                log_several(connection, account_set, row.subject, row.value)
            removed += len(stale)
    return removed


SEVERAL = "several"  # 改值记录的来源：同税号几个档，旧的对方档记忆 / 公司规则删掉（新值为空）


def log_several(connection, account_set, subject, value) -> None:
    """删掉一条「同税号几个档」的对方档记忆或公司规则时记一行改值记录（类 ``party``、来源 ``several``、旧值 → 空）：查得到
    删了什么、什么时候删的。R1（`overrides`）只读科目与现 / 赊，不读这一类。"""
    if not connection or not account_set:
        return
    doc = frappe.get_doc({"doctype": OVERRIDE_DOCTYPE, "connection": connection, "account_set": account_set,
                          "kind": "party", "subject": str(subject or ""), "old_value": str(value or "")[:60], "new_value": "",
                          "changed_by": frappe.session.user, "changed_at": now_datetime(), "source": SEVERAL})
    doc.flags.cowork_choice_write = _WRITE
    doc.flags.ignore_permissions = True
    doc.insert(ignore_permissions=True)


def masters_read(connection, account_set, values) -> None:
    """钩子 ``cowork_account_masters_read``（`connections.collector` 记下电脑读到的主档后）：按这次读到的对方档删旧记忆。"""
    if isinstance(values, dict) and ("reported_customers" in values or "reported_suppliers" in values):
        forget_several(connection, account_set, values)

__all__ = ["CHOICE_FIELDS", "DOCTYPE", "DOCTYPES", "KINDS", "OPERATOR_FORM", "OVERRIDE_DOCTYPE", "OVERRIDE_KEEP_DAYS", "OVERRIDE_SCAN_MAX", "deny",
           "deny_query", "forget", "forget_several", "guard", "log_several", "masters_read", "latest", "menu_stops", "of_sets", "operator_form", "overrides", "record", "reject_share", "remembered"]
