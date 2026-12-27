"""传到引擎文件库的附件：上传时记下编号，删对话后从引擎那边删掉（D-130，2026-12-27）。

引擎的会话删了，传上去的文件不跟着删（官方文档写明，见适配器 `delete_file`），一直留着、占存储额度；用户以为删掉的票据还在外部。
所以本站每传一份就在 `Pearnly Assistant Engine File`
记一行（:func:`record`），对话删了由后台逐份删、删掉一份去一行（:func:`clear`）。

- 删对话不等引擎：本站的删除提交之后才排后台（:func:`forget`），排不上、删不掉都不影响删对话；没删成的行留着，每天再删
  （:func:`sweep`，按「对话已经不在」找，所以别的路径删掉的对话也收得到）。
- 上传那笔事务后来回滚了，引擎那边的文件已经在了：回滚之后由后台补记（:func:`record_later`）。
- 表不会只增：一行对应一份还在引擎那边的文件，随对话走。
- 只管从这一版起传的。以前传的没有记录，另有只列不删的脚本 `scripts/production/assistant-files.py`。
"""
import frappe

from pearnly_core.assistant import config, engine

DOCTYPE = "Pearnly Assistant Engine File"
SESSION = "Pearnly Assistant Session"
QUEUE = "short"
CLEAR_JOB = "pearnly_core.assistant.engine_files.clear"
RECORD_JOB = "pearnly_core.assistant.engine_files.record_now"
JOB_TIMEOUT = 600
# 一趟最多删这么多份（引擎的文件接口约每分钟 500 次，逐份删到不了）；多出来的留给每天那趟
BATCH = 200
# 连着这么多份没删成就停：引擎此刻不通，接着试只是干等
GIVE_UP_AFTER = 3
# 每天那趟只看这么久以前记的：刚传、所在的请求还没收尾的不动
SETTLED_HOURS = 24


def record(conversation: str, engine_file: str) -> None:
    """记下这段对话传到引擎的一份（随调用方的事务提交；事务回滚了由后台补记）。"""
    if not conversation or not engine_file:
        return
    frappe.db.after_rollback.add(lambda: record_later(conversation, engine_file))
    _insert(conversation, engine_file, engine.key_tag())


def _insert(conversation: str, engine_file: str, key_tag: str) -> None:
    frappe.get_doc({"doctype": DOCTYPE, "engine_file": engine_file, "session_id": conversation,
                    "key_tag": key_tag}).insert(ignore_permissions=True, ignore_if_duplicate=True)


def record_later(conversation: str, engine_file: str) -> None:
    """交后台记（当前事务要回滚、或刚回滚）。排不上只记日志：原来的错照旧由调用方处理。"""
    try:
        frappe.enqueue(RECORD_JOB, queue=QUEUE, conversation=conversation, engine_file=engine_file, key_tag=engine.key_tag())
    except Exception as err:  # noqa: BLE001
        frappe.logger("pearnly.assistant.files").error(f"engine file {engine_file} not recorded: {type(err).__name__}")


def record_now(conversation: str, engine_file: str, key_tag: str) -> None:
    """后台补记一份。"""
    _insert(conversation, engine_file, key_tag)


def forget(conversation: str) -> None:
    """删对话时叫（在那笔事务里）：提交之后排后台去删。"""
    if conversation:
        frappe.db.after_commit.add(lambda: _queue_clear(conversation))


def _queue_clear(conversation: str) -> None:
    try:
        if frappe.db.exists(DOCTYPE, {"session_id": conversation}):
            frappe.enqueue(CLEAR_JOB, queue=QUEUE, timeout=JOB_TIMEOUT, conversation=conversation)
    except Exception as err:  # noqa: BLE001 — 对话已经删了；没排上的由每天那趟收
        frappe.logger("pearnly.assistant.files").error(f"engine files not queued for deletion: {type(err).__name__}")


def clear(conversation: str) -> None:
    """后台：这段对话已经删了，把它传到引擎的文件逐份删掉。对话还在就不动。"""
    if frappe.db.exists(SESSION, {"session_id": conversation}):
        return
    # overwrite-ok: 写回的只有失败次数，只给人看、不拿来判断；与每天那趟撞上同一行，最多少记一次
    _delete(frappe.get_all(DOCTYPE, filters={"session_id": conversation}, fields=["name", "key_tag", "tries"],
                           order_by="modified asc", limit_page_length=BATCH))


def sweep() -> None:
    """每天：对话已经不在、文件还没删成的接着删，一趟最多 `BATCH` 份；没删成的排到后面，不挡别的。没开通 CC 的站点没有行。"""
    cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-SETTLED_HOURS)
    rows = frappe.db.sql(f"""SELECT f.name, f.key_tag, f.tries FROM `tab{DOCTYPE}` f LEFT JOIN `tab{SESSION}` s ON s.session_id = f.session_id
        WHERE s.name IS NULL AND f.creation < %s ORDER BY f.modified LIMIT {BATCH}""", (cutoff,), as_dict=True)
    _delete(rows)


def _delete(rows) -> None:
    """逐份删，删一份提交一份（中途断了，删过的不重来；重来撞上已经没有的算删掉）。"""
    if not rows or config.unavailable():  # 站点此刻没配引擎（关了 CC）：没有密钥可用，行留着
        return
    api, current = engine.adapter(), engine.key_tag()
    failed = 0
    for row in rows:
        try:
            found = api.delete_file(row.name)
        except Exception as err:  # noqa: BLE001 — 引擎一时不通：这一行留着
            failed += 1
            frappe.logger("pearnly.assistant.files").warning(f"engine file {row.name} not deleted: {type(err).__name__}")
            frappe.db.set_value(DOCTYPE, row.name, "tries", (row.tries or 0) + 1)  # loop-query: 一趟最多 BATCH 份
            frappe.db.commit()
            if failed >= GIVE_UP_AFTER:
                return
            continue
        failed = 0
        if not found and row.key_tag != current:
            # 换过密钥，那把密钥传的文件当前这把看不到；以前的密钥只读（`engine.ReadOnly`），删不了。记下编号，不再天天试
            frappe.log_error(title="Assistant file left under a previous key", message=row.name)
        frappe.db.delete(DOCTYPE, {"name": row.name})  # loop-query: 同上
        frappe.db.commit()
