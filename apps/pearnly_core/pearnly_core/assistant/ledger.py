"""本对话账套（A 线 11-12，R2-5：右栏显示 T.8，CC 却按票据日期另判写哪本、问了答了没记成目标，卡死）。

用户已给定的上下文是权威输入（用户 11-11「对话框都选了目标帐套，还要问写入哪个帐套干嘛」）：对话的公司 + 月份 + 分店定出
「本对话账套」，存在会话表 `project_ledger`（产品给的不透明编号，空 = 未定）。右栏、给 CC 的说明、识别缺省目标、候选、写入闸、
代录全部只认它；算出 0 本或多本才问一次、记在会话上。

- 产品在 provider（hooks `pearnly_assistant_projects`，同 `projects`）可选声明 ``LEDGER = True`` 与
  ``ledgers(ref, period, scope, user) -> {"options": [{"id", "label", "covers"}], "default": "<id 或空>"}``：这家（该分店）可选的
  账套，覆盖本月的在前（``covers``）；恰好能定一本才有默认。没声明的产品（DMS）、没挂公司的对话、``ledgers`` 回 None 的公司
  （这家不用本对话账套，例如 ERP 不接 Express 的公司）这里一律回 None。
  provider 出错记日志、当作没有：不挡发话。
- :func:`current`（只读版 :func:`resolved`，读接口用）：存的仍在可选里就用存的（用户选过的不被冲掉）；否则按默认补算，``store`` 时存下（不改最后活动时间），
  没有默认就是未定（``needed``）；一本可选的都没有是「没有账套」（``none``，12-05：同「有候选没定」分开，写入侧报没有账套、
  卡上不出账套题）。老对话发话时（`projects.note`）补算一次。
- :func:`offered`：新建页（还没有会话）按公司 + 月份 + 分店读默认与可选；选的随建会话交来，:func:`initial` 核对后存。
- :func:`kept`：改月份 / 分店（`sessions.move`）时存什么：给了 ``wanted`` 就要在新的可选里；没给，人选的那本仍可选就留，系统按原来那个月
  自动摆上的重算（D-312）。
- :func:`choose`：页面（右栏下拉经 `sessions.move`）与 CC 工具 ``pearnly_conversation_ledger``（:func:`tool_choose`，只认用户在
  本对话最近一张提问卡上选的那本，同 `sessions.file_chosen`）共用；改了推 `pearnly.project` move（带 ``ledger``）。
- :func:`note`：给 CC 的说明段（英文、只给模型），由 `projects.note` 接在产品公司说明后面；账套变了说明就变、哈希变、重带。
- 谁定的（``project_ledger_by``，D-315）：人选的（新建页、右栏、卡上、CC 工具）照写；系统按月份自动摆上的，写账那一刻按票日期所在的月份再算一次
  （:func:`fits`），该用的不是它、或说不出用哪本，照「未定」停下问——两个产品的写账判定（ERP `express.target.pick`、Cowork `assistant.write_scope.aim`）都先过它。
- 依赖方向：`sessions` → `projects` → 本模块 → `sidebar`；不导入 `sessions`、`projects`（provider 按同一个 hook 自己取）。
"""
import importlib

from contextlib import contextmanager

import frappe
from frappe import _

from pearnly_core.assistant import config, context, contracts, sidebar

SESSION = context.SESSION
HOOK = "pearnly_assistant_projects"  # 同 `projects.HOOK`
FIELD = "project_ledger"
BY = "project_ledger_by"   # 谁定的：:data:`PERSON` / :data:`SYSTEM`；空 = 加这一栏以前的对话，按是不是那个月的默认认（:func:`_by_system`）
PERSON, SYSTEM = "person", "system"
ID_MAX = 400  # 会话表字段长度（Cowork 是「连接|账套键」，账套键是 Express 的路径）
OPTIONS_MAX = 50
SET, NEEDED = "set", "needed"
NO_ACCOUNT_SET_KEY = "guide.reason.no_account_set"  # 「没有账套」那一句（共用原因表 `guide.reasons` 的同一词条，引导卡上也是它）
NONE = "none"  # 这家这个月一本可选的都没有（候选为空）：不是「没选」，是「没有」——各产品报没有账套，不出账套题（12-05）
# 设不上的原因（只给模型）
NOT_AVAILABLE = "not_available"      # 这个产品没有本对话账套 / 对话没挂公司
NOT_CHOSEN = "not_chosen_by_user"    # 不是用户在最近一张提问卡上选的
NOT_AN_OPTION = "not_an_option"      # 不在这家这个月可选的账套里


def _provider():
    names = frappe.get_hooks(HOOK) or []
    return importlib.import_module(names[0]) if names else None


def declared(found=None) -> bool:
    """这个产品有没有本对话账套（provider 声明了 ``LEDGER`` 与 ``ledgers``）。"""
    found = found if found is not None else _provider()
    return bool(found and getattr(found, "LEDGER", False) and callable(getattr(found, "ledgers", None)))


def _ledger_id(value) -> str:
    text = str(value or "").strip()
    return text if text and len(text) <= ID_MAX and text.isprintable() else ""


OPERATOR = "operator"


def mode_of(row) -> str:
    """这段对话（会话行）是不是代录：代录里可选的账套少几种（:func:`options_of` 的 ``mode``）。"""
    return OPERATOR if row.get("operator_task") else ""


def options_of(project, period, scope, user, found=None, mode="") -> dict | None:
    """``{"options": [{"id", "label", "covers"}], "default": id 或 ""}``；产品没声明、没挂公司、provider 出错回 None。
    默认不在可选里的当作没有默认；编号重复的只留第一条。``mode="operator"``：代录里的，产品只给能代录的账套（不含云端 Express，
    `express_operator.contracts.operable`，12-22），默认也只从里面取。"""
    found = found if found is not None else _provider()
    if not project or not declared(found):
        return None
    try:
        raw = found.ledgers(project, period or "", scope or "", user, *([mode] if mode == OPERATOR else []))
    except Exception:
        frappe.log_error(title="Assistant ledger options failed")
        return None
    if raw is None:
        return None  # 这家不用本对话账套（ERP 不接 Express 的公司：MR.ERP 账本、纯 ERP 公司），同产品没声明
    options, seen = [], set()
    for item in raw.get("options") or ():
        ledger = _ledger_id((item or {}).get("id"))
        if not ledger or ledger in seen:
            continue
        seen.add(ledger)
        label = str(item.get("label") or "").strip()
        if not label:
            continue  # 没有名称的不列：账套编号是内部编号，不当名称给人看、给 CC 复述（A 线 11-15）
        options.append({"id": ledger, "label": label, "covers": bool(item.get("covers"))})
        if len(options) >= OPTIONS_MAX:
            break
    default = _ledger_id(raw.get("default"))
    return {"options": options, "default": default if default in seen else ""}


def canonical(project, value, found=None) -> str:
    """存下的编号此刻的写法：provider 声明了 ``canonical_ledger(project, value)`` 就经它映射（Cowork 11-12 以前的
    「连接|键」→ 与电脑无关的编号，A 线 11-12），没声明、出错照原样。"""
    text = str(value or "")
    found = found if found is not None else _provider()
    mapping = getattr(found, "canonical_ledger", None) if found else None
    if not text or not project or not callable(mapping):
        return text
    try:
        return _ledger_id(mapping(project, text)) or text
    except Exception:
        frappe.log_error(title="Assistant ledger mapping failed")
        return text


def _offered_id(project, value, ids) -> str:
    """``value`` 是可选的（``ids``）里哪一本：就是它，或以前的写法经 :func:`canonical` 映射后是它（页面开着时编号换了写法、存的是
    旧写法）；不在可选里回空串。"""
    ledger = _ledger_id(value)
    if ledger and ledger not in ids:
        ledger = canonical(project, ledger)
    return ledger if ledger in ids else ""


def same(project, left, right) -> bool:
    """两个本对话账套编号是不是同一本（写入计划记的与此刻的；旧编号经 :func:`canonical` 映射后再比）。"""
    left, right = str(left or ""), str(right or "")
    if left == right:
        return True
    found = _provider()
    return bool(left and right) and canonical(project, left, found) == canonical(project, right, found)


def _view(found, chosen) -> dict:
    label = next((item["label"] for item in found["options"] if item["id"] == chosen), "")
    status = SET if chosen else NEEDED if found["options"] else NONE
    return {"status": status, "id": chosen, "label": label, "options": found["options"]}


def resolved(row) -> dict | None:
    """这段对话此刻的账套，只读不存（读接口用）：``{"status": "set" | "needed" | "none", "id", "label", "options"}``；产品没声明、
    没挂公司回 None。还没定过的按默认算；一本可选的都没有回 ``none``（不是「未定」，问也没得选，12-05）。
    没人选过、系统自动摆上的另带 ``placed``（:func:`fits` 要的公司、分店、本人、模式）。

    存的那本此刻不在可选里（位置去掉、电脑不再报、目录里消失）：**不退回默认**，回「未定」并带 ``missing``（存的编号）——只写对话
    选中的账套（用户口径；12-04 拼车 O2：A 的位置去掉后名单只剩 B，原来按默认把对话账套当成 B、写进了 B）。各产品照「未定」停下问，
    或按 ``missing`` 停在「对话中选定的账套未连接」；A 回来就又是 A。用户主动改月份 / 分店另按 :func:`kept`。"""
    project = row.get("project") or ""
    found = options_of(project, row.get("period") or "", row.get("project_scope") or "",
                       row.get("user") or frappe.session.user, mode=mode_of(row))
    if found is None:
        return None
    stored = _held_for(row) or str(row.get(FIELD) or "")
    ids = {item["id"] for item in found["options"]}
    if stored and stored not in ids:
        stored = canonical(project, stored)  # 旧编号读时映射一次（`current` 存下新编号）
    if stored and stored not in ids:
        # 选定的那本没连上：照「未定」停（各产品先看 ``missing``），剩 0 本也不改说成「没有账套」
        return {**_view(found, ""), "status": NEEDED, "missing": stored}
    chosen = stored or found["default"]
    placed = {"project": project, "scope": row.get("project_scope") or "", "user": row.get("user") or frappe.session.user, "mode": mode_of(row)}
    return {**_view(found, chosen), **({"placed": placed} if chosen and _by_system(row, stored, found["default"]) else {})}


def _by_system(row, stored, default) -> bool:
    """此刻这本是不是系统自动摆上的：还没存过的、记着是系统摆的都算；没记是谁的（以前的对话）看它是不是这个月的默认。"""
    return not stored or row.get(BY) == SYSTEM or (not row.get(BY) and stored == default)


def fits(found, day) -> bool:
    """票日期是 ``day`` 的单能不能写进本对话账套 ``found``（:func:`resolved` 的样子）：人选过的都能；系统自动摆上的，要正是票日期那个月该用的那本
    （同一个 ``ledgers``，按那个月算）。回假时调用方照「未定」停下问，不写、也不改投别的一本（D-315，01-02 真写：对话停在默认的当月、没有账套覆盖，
    自动摆上剩下的那本，直接传上个月的票就写进了没人选过的账套）。

    没给日期、那个月没有账套覆盖的不在这里拦（后者由各产品的会计期间判据停下）；那个月的账套读不出来当作说不出，停下。"""
    placed, month = (found or {}).get("placed"), str(day or "")[:7]
    if not placed or len(month) != 7:
        return True
    from pearnly_core.express_rules.push import reuse

    there = reuse.once(("ledger_month", placed["project"], month, placed["scope"], placed["user"], placed["mode"]),
                       lambda: options_of(placed["project"], month, placed["scope"], placed["user"], mode=placed["mode"]))
    if there is None:
        return False
    if not any(item["covers"] for item in there["options"]):
        return True
    return bool(there["default"]) and same(placed["project"], there["default"], found.get("id"))


@contextmanager
def held(task, ledger):
    """这个范围里代录任务 ``task`` 的账套就是 ``ledger``：一批单交到一半，用户在别处换了选择，这一批不跟着换到另一本（D-211）。空的不钉。"""
    before = getattr(frappe.local, "pearnly_held_ledger", None)
    frappe.local.pearnly_held_ledger = (str(task), str(ledger)) if task and ledger else before
    try:
        yield
    finally:
        frappe.local.pearnly_held_ledger = before


def _held_for(row) -> str:
    task, ledger = getattr(frappe.local, "pearnly_held_ledger", None) or ("", "")
    return ledger if task and str(row.get("operator_task") or "") == task else ""


def current(row, store=True) -> dict | None:
    """同 :func:`resolved`；``store`` 时把补算的结果存下（不改最后活动时间）。存的那本此刻不在可选里（``missing``）不存：
    不把用户选的冲成空或别的一本，它回来就又是它。"""
    found = resolved(row)
    if found is None:
        return None
    if store and not found.get("missing") and not _held_for(row) and found["id"] != str(row.get(FIELD) or "") and row.get("name"):
        by = SYSTEM if found.get("placed") else row.get(BY) or ""
        frappe.db.set_value(SESSION, row.get("name"), {FIELD: found["id"], BY: by}, update_modified=False)
        row[FIELD], row[BY] = found["id"], by
    return found


def operator_refusal(row) -> str:
    """代录对话存着的那本账套不能代录（早先选的云端 Express，12-22）→ 原因码；能代录、不是代录、没存过回空串。"""
    stored = str(row.get(FIELD) or "")
    if mode_of(row) != OPERATOR or not stored or not row.get("project"):
        return ""
    return refused_choice(row.get("project"), row.get("period") or "", row.get("project_scope") or "",
                          row.get("user") or frappe.session.user, stored)


def refused_choice(project, period, scope, user, wanted) -> str:
    """``wanted`` 是这家的账套、只是不能代录 → 原因码；代录里可选、或根本不是这家可选的回空串。"""
    from pearnly_core.express_operator import contracts as operator_contracts

    def ids(mode):
        return {item["id"] for item in (options_of(project, period, scope, user, mode=mode) or {}).get("options") or ()}

    wanted = canonical(project, wanted)
    return operator_contracts.OPERATOR_CLOUD if wanted and wanted not in ids(OPERATOR) and wanted in ids("") else ""


def operator_refusal_of(session_id="", task="") -> str:
    """:func:`operator_refusal`，按对话号或代录任务号取会话行；取不到回空串。"""
    wanted = {"operator_task": str(task)} if task else {"session_id": str(session_id)} if session_id else None
    row = frappe.db.get_value(SESSION, wanted, ["name", "session_id", "user", "project", "period", "project_scope", FIELD, BY,
                                                "operator_task"], as_dict=True) if wanted else None
    return operator_refusal(row) if row else ""


def initial(project, period, scope, user, wanted=None, mode="") -> str:
    """新对话 / 新代录会话开在这家这个月时先存哪本：新建页选了（``wanted``，测试机1 11-12：第一句之前就能选）要在这家这个月
    可选的里，不在按请求错误拒绝（同 :func:`kept`）；没选能定就是默认，否则空。"""
    found = options_of(project, period, scope, user, mode=mode)
    if wanted is not None and str(wanted).strip():
        ledger = _offered_id(project, wanted, {item["id"] for item in found["options"]} if found else ())
        if not ledger:
            raise contracts.ContractError("invalid ledger")
        return ledger
    return found["default"] if found else ""


def started_by(project, period, scope, user, chosen, mode="", picked=False) -> str:
    """新建时存的那本（:func:`initial` 回的）是谁定的：页面说是人点的（``picked``）、或不是这个月的默认 = 人；就是默认 = 系统；没定回空串。
    没说是人点的、此刻又读不出默认（provider 出错）的算系统：写账前多核一次，不会少问。"""
    if not chosen:
        return ""
    if picked:
        return PERSON
    found = options_of(project, period, scope, user, mode=mode)
    return SYSTEM if found is None or same(project, found["default"], chosen) else PERSON


def offered(project, period, scope, user, mode="") -> dict:
    """新建页要的（还没有会话，`sessions.ledger_options`，只读）：``{"default", "options"}``；这家没有本对话账套（产品没声明、
    provider 出错、这家不用）时都空。调用方先核过本人能用这家（`projects.placement`）。"""
    found = options_of(project, period, scope, user, mode=mode)
    return {"default": found["default"], "options": found["options"]} if found else {"default": "", "options": []}


def kept_by(row, period, scope, kept_id, wanted=None) -> str:
    """:func:`kept` 定下的那本是谁定的：人这次选的、原来就是人选的留着 = 人；照新月份重算出来的 = 系统；没定回空串。"""
    if not kept_id:
        return ""
    if wanted is not None and str(wanted).strip():
        return PERSON
    moved = (row.get("period") or "", row.get("project_scope") or "") != (period or "", scope or "")
    stayed = str(row.get(FIELD) or "") and same(row.get("project") or "", row.get(FIELD), kept_id)
    if not moved and stayed:
        return row.get(BY) or ""
    return PERSON if stayed and not _by_default(row, period, scope, kept_id) else SYSTEM


def kept(row, project, period, scope, wanted=None) -> str | None:
    """改月份 / 分店时存什么（`sessions.move`）：产品没声明回 None（不写这一列）。``wanted`` 给了要在新的可选里，不在按请求错误
    拒绝；没给，人选的那本仍在新的可选里就保留（用户选过的不被冲掉），否则按新默认。

    系统自动摆的、没人点过（:func:`_by_default`）：照新月份的默认重来，新月份没有默认就是未定、请人选（D-312，01-02 真写：
    先停在没有账套覆盖的月份，自动摆上剩下的那本，换到有覆盖的月份被当成已选，写进了没人选过的账套）。"""
    found = options_of(project, period, scope, row.get("user") or frappe.session.user, mode=mode_of(row))
    if found is None:
        # 产品没声明、对话在「最近」、provider 出错：这一列不动（出错不冲掉用户选过的）
        if wanted:
            raise contracts.ContractError("invalid ledger")
        return None
    ids = {item["id"] for item in found["options"]}
    if wanted is not None and str(wanted).strip():
        ledger = _offered_id(project, wanted, ids)
        if not ledger:
            raise contracts.ContractError("invalid ledger")
        return ledger
    stored = _offered_id(project, row.get(FIELD), ids)
    return stored if stored and not _by_default(row, period, scope, stored) else found["default"]


def _by_default(row, period, scope, stored) -> bool:
    """这段对话存着的那本是不是按原来的月份 / 分店自动摆上的：会话上记着是谁定的就照它；没记的（以前的对话）看它是不是原来那个月的默认，
    原来的默认取不到（provider 出错）时不算，照旧留着。月份、分店都没变的不算。"""
    before = (row.get("period") or "", row.get("project_scope") or "")
    if before == (period or "", scope or ""):
        return False
    if row.get(BY):
        return row.get(BY) == SYSTEM
    found = options_of(row.get("project") or "", *before, row.get("user") or frappe.session.user, mode=mode_of(row))
    return bool(found and found["default"]) and same(row.get("project") or "", found["default"], stored)


def _row(session_id, user=None):
    sid = contracts.session_id(session_id)
    return frappe.db.get_value(SESSION, {"session_id": sid, "user": user or frappe.session.user,
                                         "engine_code": config.engine_code()},
                               ["name", "session_id", "user", "project", "period", "project_scope", FIELD, BY,
                                "operator_task"], as_dict=True)


def _session() -> str:
    return str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "")


def of_session(session_id=None) -> dict | None:
    """本人这段对话的账套（:func:`current` 的样子，**只读不存**）；没给编号取 CC 此刻执行工具的那段对话。不在对话里、不是本人的、
    产品没声明、没挂公司回 None。

    只读（11-25）：它是写账判定、写入计划、工具里「此刻写哪本」的查找，调用方随后多半进只读判定（Cowork 判定开头结束读快照，
    `transaction.snapshot.require_clean`）；这里顺手记存补算的编号（旧写法映射、存的失效按默认）会留下一笔没提交的写，让判定拒绝
    （PendingWrites：写入计划开始、逐张判时漏到下一张），或被判定里的回滚冲掉。补算的结果只在发消息那条写路径上存
    （`projects` 拼公司说明时 :func:`current`），读的人不写。"""
    sid = str(session_id or _session())
    if not sid:
        return None
    try:
        row = _row(sid)
    except contracts.ContractError:
        return None
    return current(row, store=False) if row else None


def of_task(task) -> dict | None:
    """代录任务的会话（``operator_task``）的账套，只读不存（同 :func:`of_session`）；任务没有会话回 None。代录交单在任务主人的请求里执行。"""
    if not task:
        return None
    row = frappe.db.get_value(SESSION, {"operator_task": str(task)},
                              ["name", "session_id", "user", "project", "period", "project_scope", FIELD, BY,
                               "operator_task"], as_dict=True)
    return current(row, store=False) if row else None


def view(session_id) -> dict:
    """右栏下拉要的（`api.ledgers`，GET，只读不存）：``{"current": 编号或空, "options": [...], "status"}``；没有本对话账套时
    options 为空、``status`` 空串；这家有本对话账套却一本可选的都没有时 ``status`` 是 ``none``（卡上报没有账套，12-05），另带
    ``text``：按本轮语言的「没有账套」（:data:`NO_ACCOUNT_SET_KEY`，同引导卡；右栏那一行照它显示，不另造字；翻不出回空）。"""
    row = _row(session_id)
    if not row:
        frappe.throw(_("Conversation not found"), frappe.DoesNotExistError)
    found = resolved(row)
    if not found:
        return {"current": "", "options": [], "status": ""}
    out = {"current": found["id"], "options": found["options"], "status": found["status"], **({"placed": True} if found.get("placed") else {})}
    if found["status"] == NONE:
        key = NO_ACCOUNT_SET_KEY
        text = frappe._(key)
        out["text"] = "" if text == key else str(text)
    return out


def announce(row, ledger) -> None:
    sidebar.project(row.get("user") or frappe.session.user, "move", session=row.get("session_id"),
                    project=row.get("project") or "", period=row.get("period") or "",
                    scope=row.get("project_scope") or "", ledger=ledger)


# 谁设的本对话账套：页面（交产品记住；此刻没有入口用它，右栏下拉走 `sessions.move`、只改本对话）/ 引导卡上的账套题 / CC 工具（:func:`choose`）
PICKER, GUIDE = "page", "guide"


def choose(session_id, ledger_id, by=PICKER) -> dict:
    """把这段对话的账套设成 ``ledger_id``（要在这家这个月可选的里）。``by="cc"``：CC 工具设的，只认用户在本对话最近一张提问卡上
    选的那本（编号或名称，`ask.names_one_of`）。``by="page"``：另交产品记成公司现用账套（:func:`_remember`），
    此刻没有入口用它——右栏下拉走 `sessions.move`，只改本对话、不改公司现用账套（用户 12-30：行为不动）；
    ``by="guide"``：引导卡上答的账套题，只设本对话、不交产品记（主会话 12-16：卡上选一次不悄悄改掉网页采购 / 销售与主档同步用的
    公司现用账套）。回 ``{"status": "set", "ledger", "label"}`` 或 ``{"status": "refused", "reason"}``。不改最后活动时间。"""
    try:
        row = _row(session_id)
    except contracts.ContractError:
        row = None
    if not row:
        frappe.throw(_("Conversation not found"), frappe.DoesNotExistError)
    found = resolved(row)
    if found is None:
        return {"status": "refused", "reason": NOT_AVAILABLE}
    wanted = str(ledger_id or "").strip()
    picked = next((item for item in found["options"] if item["id"] == wanted), None) \
        or next((item for item in found["options"] if item["label"] == wanted), None)
    if not picked:
        known = _offered_id(row.get("project") or "", wanted, {item["id"] for item in found["options"]})
        picked = next((item for item in found["options"] if item["id"] == known), None)
    if not picked:
        return {"status": "refused", "reason": NOT_AN_OPTION}
    if by == "cc":
        from pearnly_core.assistant import ask, toolrun

        if not ask.names_one_of(toolrun.last_answers(row.session_id), (picked["id"], picked["label"])):
            return {"status": "refused", "reason": NOT_CHOSEN}
    if (str(row.get(FIELD) or ""), row.get(BY)) != (picked["id"], PERSON):
        frappe.db.set_value(SESSION, row.name, {FIELD: picked["id"], BY: PERSON}, update_modified=False)
        row[FIELD], row[BY] = picked["id"], PERSON
    if by == PICKER:
        _remember(row, picked["id"])
    announce(row, picked["id"])
    return {"status": SET, "ledger": picked["id"], "label": picked["label"]}


def _remember(row, ledger_id) -> None:
    """``by="page"`` 选的交给产品记住（此刻没有入口用它，见 :func:`choose`；产品声明了 ``remember_ledger`` 才记；问一次记住，11-28 真机：选了 Z1 下次又回到默认）。"""
    found = _provider()
    keep = getattr(found, "remember_ledger", None) if found else None
    if not callable(keep):
        return
    try:
        keep(row.get("project") or "", row.get("period") or "", ledger_id, row.get("user") or frappe.session.user)
    except Exception:  # noqa: BLE001 - 记不下不挡这次的选择
        frappe.log_error(title="assistant ledger remember failed")


def tool_choose(tool_input) -> str:
    """CC 工具 ``pearnly_conversation_ledger``。"""
    import json

    session = _session()
    if not session:
        return json.dumps({"status": "refused", "reason": "no_conversation"})
    return json.dumps(choose(session, (tool_input or {}).get("ledger"), by="cc"), ensure_ascii=False)


# 给 CC 的说明（只给模型，不经 _()）
SET_NOTE = ("<conversation_account_set>This conversation's account set is {label}. Every write in this "
            "conversation goes into it: recognizing, pushing, read-backs and drafts use it unless the user names "
            "another. Never choose an account set by the document date and never ask which account set to write to; "
            "the server refuses any other account set. The user changes it in the conversation's side panel; if the "
            "user asks here to switch, ask with ask_user (option labels exactly the names below) and set it with "
            "pearnly_conversation_ledger.{others}</conversation_account_set>")
NEEDED_NOTE = ("<conversation_account_set>This conversation's account set is not decided yet. Before the first write, "
               "call pearnly_guide with the documents: its card asks the user which account set to write to (the server "
               "saves the answer); do not ask it yourself. After that every write goes into it and nothing asks again. "
               "Account sets: {options}</conversation_account_set>")
NONE_NOTE = ("<conversation_account_set>This company has no account set this conversation can write to (none is "
             "connected for this month), so nothing can be written yet. Do not ask which account set to write to and do not "
             "offer any: tell the user there is no account set; it is connected on the Connections page of Settings."
             "</conversation_account_set>")
# 存的那本此刻没连上（:func:`resolved` 的 ``missing``）：不许换一本写，等它回来或请用户在卡上重选（12-04 O2）
MISSING_NOTE = ("<conversation_account_set>The account set chosen for this conversation is not connected right now. Do not "
                "write to any other account set and do not suggest one by the document date. Tell the user the chosen "
                "account set is not connected; writes resume into it once it is connected again, or the user chooses "
                "another one on the pearnly_guide card. Account sets now connected: {options}</conversation_account_set>")


def _listed(options) -> str:
    return "; ".join(f"{item['label']}{' (covers this month)' if item['covers'] else ''}"
                     for item in options)


def note(found) -> str:
    """:func:`current` 的结果给 CC 的说明段；None（没有本对话账套）回空串。"""
    if not found:
        return ""
    if found["status"] == SET:
        others = [item for item in found["options"] if item["id"] != found["id"]]
        return SET_NOTE.format(label=found["label"],
                               others=f" Other account sets: {_listed(others)}." if others else "")
    if found.get("missing"):
        return MISSING_NOTE.format(options=_listed(found["options"]) or "none")
    if found["status"] == NONE:
        return NONE_NOTE
    return NEEDED_NOTE.format(options=_listed(found["options"]))


__all__ = ["FIELD", "NEEDED", "NONE", "NOT_AN_OPTION", "NOT_AVAILABLE", "NOT_CHOSEN", "SET", "canonical", "choose", "current", "declared",
           "initial", "kept", "note", "of_session", "of_task", "offered", "options_of", "resolved", "same", "tool_choose",
           "view"]
