"""流程用例：LINE 一次发几张票，同一道题只出一次（D-74，12-24 三星真机：Cowork 发 2 张第一道题连出两遍、发 4 张至少三遍）。

ERP 与 Cowork 共用这一个模块（登记表里各一行），站点里那一段在 `line_batch_question_lib.py`：真的 webhook、按人排队、会话与出题判定，
LINE 出站、取图、识别换替身（不发 LINE、不调模型）。规则两个产品同一条（ERP 12-03 定）：正在答别的票时又好了一张，只回一句
「排队中」，在问的那道题的按钮挂在这句上；这道题还没到过本人眼前（在待取箱里）的，出整道题。答完一张接着出下一张的题，最后每张都出卡。
进了待取箱的「排队中」，它挂的题答完以后不再出（D-133，``answered`` 格）。
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402

TITLE = "LINE 一次发几张票：同一道题只出一次，答完接着出下一道"
# 每格发几张，与 `line_batch_question_lib.SIZES` 同一组（那一段要在站点里跑、导入 frappe，这里不导入它）
SIZES = {"two": 2, "four": 4, "later": 2, "slow": 2, "slow_batch": 3, "answered": 2}
WAITS = {"slow": 0, "slow_batch": 0, "answered": 0}  # 这几格第一轮没有「排队中」：题还没被看见，直接出题 / 都在待取箱里
VIEW = "a=line_outbox"
# 两个产品同一句（12-24 真机：Cowork 原来取到自己对账页那条，当时写「排队等待」）；四语照 ERP LINE 原有的那句
QUEUED = {"en": "Queued", "zh": "排队中", "ja": "待機中", "th": "รอคิว"}
MY_LABEL, MY_TAX = "Flow batch question", "0994000777088"


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWBQ").replace("flowop", "flowbq").replace(TAX, MY_TAX))


# 每张票一家没见过的供应商、费用科目已记住、付款方式没记：LINE 要问付款方式，前一张的答案不会替后一张答掉
TICKETS = f"""
serial = [0]
def tickets(account, count):
    frappe.set_user(account)
    records = []
    for _index in range(count):
        serial[0] += 1
        seller = f"01075610{{serial[0]:05d}}"
        fields = {{"direction": "purchase", "seller_name": f"Batch seller {{serial[0]}}", "seller_tax": seller, "buyer_tax": {MY_TAX!r},
                  "buyer_name": "Flow Operator Co", "subtotal": "100", "vat": "7", "total_amount": "107", "date": frappe.utils.today()[:7] + "-01",
                  "document_type": "tax_invoice", "invoice_number": f"BQ-{{serial[0]}}"}}
        pages = [{{"page_index": 1, "fields": fields}}]
        made = storage.create_recognized(ws, pages, uuid4().hex, source="cowork_line", confidence="high", ai_raw=pages)
        storage.set_push_targets([made["name"]], conn["name"], "FLOWBQ", "express")
        application.save_choices(made["name"], conn["name"], "FLOWBQ", json.dumps([
            {{"kind": "account", "subject": f"purchase|{{seller}}", "value": "5300", "label": "Batch seller"}}]))
        records.append(made["name"])
    frappe.db.commit()
    return {{"records": records, "connection": conn["name"], "account": "FLOWBQ"}}
"""


def _product(manifest):
    return manifest.get("product") or ("cowork" if "cowork" in str(manifest.get("site") or "") else "erp")


def prepare(lab, manifest):
    product = _product(manifest)
    company = (manifest.get("company") or (manifest.get("companies") or [""])[0]) if product == "erp" else ""
    return {"product": product, "site": manifest["site"], "company": company,
            "user": "purchase@erp.regression" if product == "erp" else "intake@cowork.regression"}


def steps(params, camera_code=None):
    return [{"name": "打开首页", "js": "return frappe.get_route();"}]


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    cowork = params["product"] == "cowork"
    if params["company"]:
        lab.set_fields(params["site"], "ERP Company", params["company"], {"express_enabled": 0})  # 只看按行追问；格结束时还原
    lane, mine = (HERE / "line_lane_lib.py").read_text(encoding="utf-8"), (HERE / "line_batch_question_lib.py").read_text(encoding="utf-8")
    got = lab.python(params["site"], (_mine(CLEANUP + BASE) + TICKETS if cowork else "tickets = None\n") + f"""
import types
lane = types.ModuleType("line_lane_lib"); exec(compile({lane!r}, "line_lane_lib.py", "exec"), lane.__dict__)
mine = types.ModuleType("line_batch_question_lib"); exec(compile({mine!r}, "line_batch_question_lib.py", "exec"), mine.__dict__)
from pearnly_core.line_ui import question
words = {{}}
for frappe.local.lang in ("en", "zh", "ja", "th"):
    words[frappe.local.lang] = question.queued_text()
said = {{"queued": question.queued_text(), "stale": frappe._("This option is no longer current"), "words": words}}
print(json.dumps({{**mine.run(lane, {params["product"]!r}, {params["site"]!r}, {params["user"]!r}, {params["company"]!r}, tickets), "said": said}},
                 ensure_ascii=False, default=str))
""")
    return _checks(got)


def _checks(got) -> list:
    queued, stale = got["said"]["queued"], got["said"]["stale"]
    out = [{"case": "no job or webhook failed", "seen": got.get("errors"), "ok": not got.get("errors")},
           {"case": "queued reads the same in every product, in each language", "seen": got["said"]["words"], "ok": got["said"]["words"] == QUEUED}]
    for cell, count in SIZES.items():
        seen = got.get(cell) or {}
        first, rounds = seen.get("first") or [], seen.get("answers") or []
        rows = [*first, *(row for part in rounds for row in part)]
        # 题 = 带按钮的文字，不算「排队中」与「录入中」+【查看结果】
        questions = [row["text"] for row in rows if row["data"] and not row["card"] and row["text"] != queued and VIEW not in row["data"]]
        again = [row for row in first if row["text"] == queued]
        out.append({"case": f"{cell}: each question comes once and every document has its own", "seen": questions,
                    "ok": len(questions) == len(set(questions)) >= count})  # ERP 一张票可以有两题（物料、仓库）
        out.append({"case": f"{cell}: the last message carries the buttons of the open question", "seen": first,
                    "ok": bool(first) and bool(first[-1]["data"])})
        out.append({"case": f"{cell}: the other documents are answered as queued, on the buttons of that question", "seen": again,
                    "ok": len(again) == WAITS.get(cell, count - 1) and all(row["data"] for row in again)})
        out.append({"case": f"{cell}: nothing of an answered question is left to view", "seen": rows[-1:], "ok": bool(rows) and not rows[-1]["data"]})
        out.append({"case": f"{cell}: answering goes on until every document has its card, nothing pushed, no dead button",
                    "seen": {"cards": seen.get("cards"), "pushes": seen.get("pushes"), "answers": rounds},
                    "ok": seen.get("cards") == count and not seen.get("pushes") and stale not in [row["text"] for row in rows]})
    return out


def cleanup(lab, manifest, params):
    if params["product"] == "cowork":
        lab.python(params["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")
