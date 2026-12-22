#!/usr/bin/env python3
"""Claude 识别路线的上线闸门（ADR-022）：语料**原件**走产品的正式代码，读法经共用层 ``claude_ocr.client`` 用评测密钥直连
（同一份转正、渲染、提示词、分级、转换，与生产服务同一份引擎代码；12-15 起不经生产 claude-ocr 服务，见 ``eval_guard``）。
测出来的就是生产会存下的结果。

- ``invoices``：原件 → Cowork ``ocr.execution.claude.recognize`` → ``prepare_history_batch``（存档前的最后一步）→ 存下的记录；
  同一次读到的结果再原样交 ERP 采购的 ``read_all`` → ``_structured``（不再付费），两边各写一份评测打分工具认的格式
  （``runs/<前缀>-prod-cowork.jsonl`` / ``-prod-erp.jsonl``），金标 / 热敏 / Express 照原来的打分口径比。
- ``recon``：原件 → 对账的正式入口（银行账单 ``bank_intake.read_statement_file``、总账 ``read_ledger_file``、税报
  ``recon_center.sources.report_source`` → ``vat_parse.decode``），模型那一步是 ``recon_center.document_ocr`` 的
  Claude 读法（``ocr.execution.claude_documents``）；写出对账拿到的行与余额链核对结果（``runs/recon-prod.jsonl``）。

在甲骨文的 gate 容器里跑（python 3.14，依赖与生产镜像同版本；见 ``run-gate.sh``）。付费：按每份结果的实际花费累计，
到 ``--cap`` 美元就停；已跑过的份数跳过（断了重跑接着来）。只读语料，不写任何站点。
"""
import argparse
import csv
import json
import logging
import os
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SRC = Path(os.environ.get("GATE_SRC", "/src"))
CORPUS = Path(os.environ.get("GATE_CORPUS", "/corpus"))
RUNS = Path(os.environ.get("GATE_RUNS", "/runs"))
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
    sys.path.insert(0, str(SRC / "apps" / app))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_guard  # noqa: E402


class _Flags(dict):
    __getattr__ = dict.get


def _stub_frappe():
    """产品代码里只碰得到的几个 Frappe 名字：站点配置（选了 Claude）、日志、报错。不连数据库、不写站点。"""
    frappe = types.ModuleType("frappe")
    frappe.conf = {"pearnly_ocr_engine": "claude"}
    frappe.flags = _Flags()
    frappe.local = types.SimpleNamespace(site="gate.localhost", lang="en")
    frappe.session = types.SimpleNamespace(user="Administrator")
    frappe._ = lambda text, *args, **kwargs: text
    frappe.whitelist = lambda *a, **k: (lambda fn: fn)
    frappe.logger = lambda *a, **k: logging.getLogger("frappe")

    class ValidationError(Exception):
        pass

    def throw(message, exc=ValidationError, *a, **k):
        raise (exc if isinstance(exc, type) and issubclass(exc, Exception) else ValidationError)(message)
    frappe.ValidationError, frappe.PermissionError, frappe.throw = ValidationError, ValidationError, throw
    frappe.db = None  # 没有站点数据库：产品代码里「if frappe.db」的地方照没连库的口径走（如 ERP 默认泰语）
    frappe.log_error = lambda *a, **k: None
    frappe.get_traceback = lambda *a, **k: ""
    frappe.__path__ = []  # 当包用：产品模块顶上 ``from frappe.utils import …`` 只取几个纯函数
    utils = types.ModuleType("frappe.utils")
    utils.cint = lambda value, default=0: int(float(value)) if str(value or "").strip() not in ("", "None") else default
    utils.flt = lambda value, precision=None: round(float(value or 0), precision) if precision is not None else float(value or 0)
    utils.cstr = lambda value: "" if value is None else str(value)
    from datetime import date, datetime
    utils.now_datetime = datetime.now
    utils.now = lambda: datetime.now().isoformat(sep=" ")
    utils.nowdate = lambda: date.today().isoformat()
    utils.getdate = lambda value=None: date.fromisoformat(str(value)[:10]) if value else date.today()
    utils.get_datetime = lambda value=None: datetime.fromisoformat(str(value)) if value else datetime.now()
    frappe.utils = utils

    def placeholder(name):
        """产品模块导入时顺带碰到、闸门用不到的 Frappe 名字：类名给空类（可继承），其余给什么都不做的函数。"""
        if name.startswith("__"):
            raise AttributeError(name)
        return type(name, (), {}) if name[:1].isupper() else (lambda *a, **k: None)
    frappe.__getattr__ = utils.__getattr__ = placeholder

    import importlib.abc
    import importlib.machinery

    class _Stubs(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.startswith("frappe.") and fullname not in sys.modules:
                return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
            return None

        def create_module(self, spec):
            module = types.ModuleType(spec.name)
            module.__path__, module.__getattr__ = [], placeholder
            return module

        def exec_module(self, module):
            pass
    sys.meta_path.insert(0, _Stubs())
    sys.modules["frappe"], sys.modules["frappe.utils"] = frappe, utils
    try:
        import werkzeug  # noqa: F401
    except ModuleNotFoundError:  # gate 容器不装 werkzeug：ERP 采购顺带导入的原件登记只在网页请求里用它，闸门给两个空名字
        werkzeug = types.ModuleType("werkzeug")
        exceptions, wutils = types.ModuleType("werkzeug.exceptions"), types.ModuleType("werkzeug.utils")
        exceptions.HTTPException = type("HTTPException", (Exception,), {})
        wutils.redirect = lambda *a, **k: None
        werkzeug.exceptions, werkzeug.utils, werkzeug.__path__ = exceptions, wutils, []
        sys.modules.update({"werkzeug": werkzeug, "werkzeug.exceptions": exceptions, "werkzeug.utils": wutils})
    work = types.ModuleType("pearnly_core.execution.work")
    work.checkpoint = lambda key, state=None, body=None: None  # 闸门每次都真读，不取断点
    work.has_completed_call = lambda: False
    sys.modules["pearnly_core.execution.work"] = work
    import pearnly_core.execution as execution
    execution.work = work


_stub_frappe()
from pearnly_core.claude_ocr import client  # noqa: E402

_real_read = client.read
_local = threading.local()
LOCK = threading.Lock()


def seen():
    """这个线程正在读的那份原件里 client.read 的每次结果（花费、升级、原始读法）。"""
    if not hasattr(_local, "items"):
        _local.items = []
    return _local.items


def _recording_read(kind, files, own_tax=None, text=None, on_pages=None):
    handed = getattr(_local, "hand_back", None)
    if handed is not None:  # ERP 那半：交回这一线程刚读到的结果，不再付费（见 ``erp_read``）
        return handed
    outcome = _real_read(kind, files, own_tax, text, on_pages)
    seen().append(outcome)
    return outcome


client.read = _recording_read


# ── 回放基准（2026-10-27，票面自洽表）：每份存 Haiku 首读与 Opus 重读，之后任何升级策略都离线回放、不再付费 ──────────
# ``--record DIR``：每次发票类读法都读两遍（Haiku 无提示；Opus 带「现行自检 ∪ 自洽表全部检查」的提示），存成 DIR/<编号>#<次序>.json，
# 再按 ``--escalation`` 选一份交给产品代码（打分看的是这一份）。``--haiku-from DIR``：录制时 Haiku 首读取 DIR 里同一次请求
# （页面、提示、模型相同）的存档，只付费读 Opus —— 换 Opus 型号时两份基准只差这一个变量（12-22）；``--opus`` 指定 Opus 型号。
# ``--replay DIR``：不调模型，按 ``--escalation`` 从存档里选。
# 策略：``legacy`` = 改动前的硬性自检；``current`` = 现在代码里的（硬性自检 + ``consistency.POLICY``）；
# 也可以直接写检查代码，逗号分隔（硬性自检 + 这几条），例如 ``line_math,lines_vs_document``。

from pearnly_core.claude_ocr import consistency, engine as claude_engine, rules as claude_rules  # noqa: E402

_real_run = claude_engine.run
REPLAY = {"dir": None, "record": False, "policy": "current", "spent": 0.0, "fill": False, "fill_cap": 0.0, "haiku_from": None}


def _policy_why(read, pages, policy):
    if policy == "legacy":
        return claude_rules._voucher_basics(read, pages)
    if policy == "current":
        return claude_rules.voucher_problems(read, pages)
    return claude_rules.voucher_problems(read, pages, policy=tuple(code for code in policy.split(",") if code))


def _choose(rec, policy, own_tax):
    """按策略决定这份用 Haiku 还是 Opus 的读法（与 ``engine.run`` 同一口径：自检不过、Opus 有结果就用 Opus 的）。"""
    import copy

    haiku, opus = copy.deepcopy(rec["haiku"]), copy.deepcopy(rec["opus"])
    # 输出被截断（12-14 起 engine 的做法）：只用写完的票、只算到被截断那页之前，不为截断升级；没截断的存档不受影响
    done = claude_engine._trim(haiku, rec["haiku_stage"], rec["pages"])
    claude_rules.fix_own_tax(haiku, own_tax)
    why = _policy_why(haiku, done, policy) if done else []
    stages = [rec["haiku_stage"]]
    read = haiku
    if why and rec.get("opus_stage"):
        stages.append(rec["opus_stage"])
        if opus is not None:
            cut = claude_engine._trim(opus, rec["opus_stage"], done)
            claude_rules.fix_own_tax(opus, own_tax)
            if cut < done:
                read, done = opus, cut
            else:
                read = opus if policy == "legacy" else claude_engine.combine(haiku, opus, why)  # 改动前是整份换成 Opus 的
    result = {"read": read, "stages": stages, "escalated": len(stages) > 1, "why": why,
              "usd": round(sum(s.get("usd") or 0 for s in stages), 6), "seconds": round(sum(s.get("seconds") or 0 for s in stages), 2)}
    if done < rec["pages"]:
        result["pages_read"] = done
    if policy != "legacy":  # 改动前没有收尾这一步
        result.update(claude_engine.finish(read, done, escalated=len(stages) > 1))
    return result


def _request(kind, images, hint, strong, text):
    """一次读法请求的指纹：同样的页面、提示才算同一次（长文件分段受前一段读法影响，次序相同不等于请求相同）。"""
    import hashlib

    digest = hashlib.sha256(json.dumps([kind, hint, bool(strong), text or ""]).encode())
    for _media, data in images:
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def _kept_haiku(name, request):
    """``--haiku-from`` 里同一次请求的 Haiku 首读 ``(读法, 阶段)``；没有或不是同一次请求回 ``(None, None)``（照常真读）。"""
    path = Path(REPLAY["haiku_from"]) / name
    rec = json.loads(path.read_text()) if path.exists() else {}
    if rec.get("request") != request or not rec.get("haiku_stage"):
        return None, None
    return rec["haiku"], dict(rec["haiku_stage"], kept=True)


def _replay_run(api, kind, images, own_tax=None, text=None, hint="", strong=False):  # hint / strong：定向重读（按调用次序取存档）
    if kind != "voucher":
        return _real_run(api, kind, images, own_tax, text, hint=hint, strong=strong)
    images = list(images)[:claude_engine.PAGES_PER_CALL]
    count = getattr(_local, "calls", 0)
    _local.calls = count + 1
    path = Path(REPLAY["dir"]) / f"{getattr(_local, 'key', 'unknown')}#{count}.json"
    if path.exists():
        rec = json.loads(path.read_text())
    elif not REPLAY["record"]:
        raise RuntimeError(f"no recording for {path.name}")
    else:
        import copy

        request = _request(kind, images, hint, strong, text)
        haiku, first = _kept_haiku(path.name, request) if REPLAY["haiku_from"] and not strong else (None, None)
        if first is None:
            haiku, first = claude_engine._call(api, claude_engine.OPUS if strong else claude_engine.HAIKU, kind, images, hint, text)
        kept = copy.deepcopy(haiku)
        done = claude_engine._trim(kept, first, len(images))  # 截断时 Opus 只看读完了的页（同 engine.run）
        hints = list(dict.fromkeys(claude_rules._voucher_basics(kept, done)
                                   + [line for _code, line in consistency.findings(kept)])) if done else []
        hint = ("An automated first reading of this document failed these checks: " + "; ".join(hints[:12])
                + ". Re-read those fields on the document with extra care; keep exactly what is printed."
                + ("\n\n" + hint if hint else "")) if hints and not strong else ""
        opus, second = claude_engine._call(api, claude_engine.OPUS, kind, images[:done], hint, text) if done else (None, {})
        rec = {"pages": len(images), "haiku": haiku, "haiku_stage": first, "opus": opus, "opus_stage": second,
               "hints": hints, "own_tax": own_tax, "request": request}
        path.write_text(json.dumps(rec, ensure_ascii=False))
        with LOCK:
            REPLAY["spent"] += (0 if first.get("kept") else first.get("usd") or 0) + (second.get("usd") or 0)
    result = _choose(rec, REPLAY["policy"], own_tax)
    if REPLAY["fill"] and not text and REPLAY["spent"] < REPLAY["fill_cap"]:
        # 明细补读（claude_ocr.lines，生产在 engine.run 收尾时做）：``--fill`` 时走真实 Haiku（付费，到 ``--fill-cap`` 美元就不再补），不加则不补
        added = claude_engine.fill_lines(api, result, images[:result.get("pages_read", len(images))])
        with LOCK:
            REPLAY["spent"] += sum(s.get("usd") or 0 for s in added)
    return result


def _pages(path, content):
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(stream=content, filetype="pdf") as document:
            return len(document)
    return 1


def _spent(name):
    out = RUNS / name
    rows = [json.loads(line) for line in out.read_text().splitlines() if line.strip()] if out.exists() else []
    # 出错的那份不算跑过（下次重跑再读）；花费照记。
    return {row["id"]: row for row in rows if not row.get("error")}, sum(row.get("usd") or 0 for row in rows)


# ── 发票类：原件 → Cowork 存下的记录；同一次读法交 ERP 采购 ─────────────────────────────────────────────────────


def _invoice(fields):
    from pearnly_core.express_rules.contracts.line_items import review_status

    # 明细：条数与复核判定（``review_status``：不完整 / 对不上 / 空 = 对得上或没明细），比新旧时看明细规整的影响（12-14）
    items = fields.get("items") if isinstance(fields.get("items"), list) else []
    return {"items": len(items), "items_status": review_status(fields),
            "invoice_number": fields.get("invoice_number"), "date": fields.get("date"), "seller_tax": fields.get("seller_tax"),
            "buyer_tax": fields.get("buyer_tax"), "seller_branch": fields.get("seller_branch"),
            "buyer_branch": fields.get("buyer_branch"), "seller_name": fields.get("seller_name"),
            "buyer_name": fields.get("buyer_name"), "subtotal": fields.get("subtotal"), "vat": fields.get("vat"),
            "total": fields.get("total_amount"), "wht_amount": fields.get("wht_amount"),
            "document_type": fields.get("document_type")}


# 每份原件的本公司税号（``--own-tax`` 给的 JSON：{编号: 税号}）：交给识别，按本公司税号判票种（`claude_kinds.with_own_buyer`）
OWN_TAX = {}
# 每份原件的本公司名称（``--own-name``：{编号: 名称}）：识别后规整的本方名称（`printed_parties.settle`，12-14）
OWN_NAME = {}

# 这个租户选的单据口径（ADR-022 闸门默认同金标口径：转账凭条、预扣税凭证不录）；``--policy none`` = 还没选（照算票，推送前问）。
POLICY = {"payment_evidence": "skip", "withholding_certificate": "skip"}


def cowork_read(content, filename, pages, year, own_tax="", own_name=""):
    from pearnly_cowork.ocr.execution import claude
    from pearnly_cowork.ocr.results import prepare_history_batch
    from pearnly_cowork.ocr.schema import PipelineResult

    from pearnly_core.originals import checks as originals

    try:
        originals.inspect(filename, content)  # 上传时同一份检查：有密码的 PDF 等在这里就被拒，到不了识别
    except originals.Rejected as rejected:
        return {"entry": "not_invoice", "invoices": [], "state": "rejected_at_upload", "rejected": str(rejected)}
    pipeline, _evidence = claude.recognize(content, filename, pages, year, own_tax=own_tax, own_name=own_name)
    result = PipelineResult.model_validate_json(pipeline, context={"anchor_year": year})
    plan = prepare_history_batch(result, expected_page_count=pages, workspace="W", source="manual", client=None,
                                 direction=None, posting_kind=None, payment=None, reference_kind="physical_page",
                                 document_policy=POLICY)
    invoices = [_invoice(group["pages"][0].get("fields") or {}) for group in plan["groups"]]
    for invoice, group in zip(invoices, plan["groups"]):
        invoice["page"] = (group["source_page_indices"] or [1])[0]
    return {"entry": "enter" if invoices else "not_invoice", "invoices": invoices, "state": plan["state"]}


def erp_read(outcome, content, filename, own_tax="", own_name=""):
    """同一次读法原样交 ERP 采购的 ``read_all``（``client.read`` 在本线程交回这次结果，不再付费）。"""
    from pearnly_erp_portal.purchasing import recognition as purchasing
    from pearnly_erp_portal.recognition import claude as erp_claude

    # 按线程交回（``_recording_read`` 先看 ``_local.hand_back``）：不能临时换掉共用模块的 ``client.read`` —— 几路并发时
    # 两路交叉换回会把它永久换成某一份的结果，之后每份都拿到那份读法（12-03 Express 组回放 246 份串成同一张票）。
    _local.hand_back = outcome
    try:
        found = erp_claude.read_all([(content, "application/pdf" if filename.lower().endswith(".pdf") else "image/jpeg")],
                                    structured=purchasing._structured, review=purchasing.review, label="purchase",
                                    own_tax=own_tax or None, own_name=own_name or None)
    finally:
        _local.hand_back = None
    invoices = []
    for result, _issues, _model in found:
        if result.get("not_document"):
            continue
        printed = result.get("printed") or {}
        branch = result.get("supplier_branch_no") or ("00000" if result.get("supplier_branch_type") == "head_office" else None)
        invoices.append({"invoice_number": result.get("doc_no"), "date": result.get("doc_date"),
                         "seller_tax": result.get("supplier_tax_id"), "buyer_tax": result.get("buyer_tax_id"),
                         "seller_branch": branch, "subtotal": printed.get("subtotal"), "vat": printed.get("vat"),
                         "total": printed.get("total"), "document_type": result.get("document_type")})
    return {"entry": "enter" if invoices else "not_invoice", "invoices": invoices}


def invoice_sets():
    """每组语料：(编号, 原件路径)。金标按 samples.tsv 的路径，Express 按编号找原件，热敏是原图。"""
    gold = json.load(open(CORPUS / "gold/gold-final.json"))
    rows = {r["编号"]: r for r in csv.DictReader(open(CORPUS / "gold/samples.tsv", encoding="utf-8-sig"), delimiter="\t")}
    express = {}
    for path in (CORPUS / "originals/06-录入推送").rglob("*"):
        if path.is_file():
            express.setdefault(path.name.split("_", 1)[0], path)
    listing = [r["编号"] for r in csv.DictReader(open(CORPUS / "express/list.tsv", encoding="utf-8"), delimiter="\t")]
    return {"test": [(k, CORPUS / "originals" / rows[k]["路径"]) for k in sorted(gold)],
            "sm": [(p.stem, p) for p in sorted((CORPUS / "sm/raw").iterdir())],
            "ex": [(k, express[k]) for k in listing if k in express],
            # 生产上漏过自检的真实原件（不进金标打分，只录读法给 tests/fixtures/claude-ocr/consistency-cases.json）
            "cases": [(p.stem, p) for p in sorted((CORPUS / "cases").iterdir())] if (CORPUS / "cases").is_dir() else [],
            # 自造的「每页几张小票 × 超过一段」扫描件（``make_dense_sample.py``，虚构数据）：核每份读出的张数（12-14 漏 109 张）
            "dense": [(p.stem, p) for p in sorted((CORPUS / "dense").glob("*.pdf"))] if (CORPUS / "dense").is_dir() else []}


def dense_report(name):
    """``dense`` 组：每份按 ``dense/expect.json``（``make_dense_sample.py`` 写的单号与合计）核对：要录的票一张不少、合计对，
    没有页没读出（``pages_unread``）；报价单等不录的不算。有一项不对就算不过。"""
    import re

    def digits(value):
        return re.sub(r"\D", "", str(value or ""))

    expect = json.loads((CORPUS / "dense/expect.json").read_text())
    failed = 0
    for line in open(RUNS / name, encoding="utf-8"):
        item = json.loads(line)
        want = expect.get(item["id"]) or {}
        got = {digits(inv.get("invoice_number")): inv for inv in (item.get("read") or {}).get("invoices") or []}
        lost = [n for n in want.get("numbers") or [] if digits(n) not in got]
        unread = item.get("outcome_pages_unread") or []
        ok = bool(want) and not lost and not unread
        failed += not ok
        print("dense", item["id"], f"{len(want.get('numbers') or []) - len(lost)}/{len(want.get('numbers') or [])}",
              f"lost={lost}" if lost else "", f"unread={unread}" if unread else "", "OK" if ok else "FAIL")
    return failed


def invoices(args):
    from pearnly_core.execution.errors import Deferred

    items = invoice_sets()[args.set]
    if args.ids:
        wanted = set(args.ids.split(","))
        items = [item for item in items if item[0] in wanted]
    name, erp_name = f"{args.set}-{args.name}-cowork.jsonl", f"{args.set}-{args.name}-erp.jsonl"
    done, spent = _spent(name)
    budget = {"spent": spent}
    if args.record or args.replay:
        REPLAY.update(dir=args.record or args.replay, record=bool(args.record), policy=args.escalation, fill=args.fill,
                      fill_cap=args.fill_cap, haiku_from=args.haiku_from)
        Path(REPLAY["dir"]).mkdir(parents=True, exist_ok=True)
        claude_engine.run = _replay_run

    def one(entry):
        key, path = entry
        with LOCK:
            if budget["spent"] >= args.cap or REPLAY["spent"] >= args.cap:
                return
        content = path.read_bytes()
        pages = _pages(path, content)
        seen().clear()
        _local.key, _local.calls = key, 0
        started = time.monotonic()
        try:
            read, error = cowork_read(content, path.name, pages, args.year, OWN_TAX.get(key, ""), OWN_NAME.get(key, "")), None
        except (Deferred, Exception) as exc:  # noqa: BLE001  读不出 / 服务出错：记下，接着下一份
            read, error = None, f"{type(exc).__name__}: {str(exc)[:200]}"
        outcomes = list(seen())
        outcome = outcomes[-1] if outcomes else {}
        item = {"id": key, "pages": pages, "seconds": round(time.monotonic() - started, 2), "outcome": outcome.get("read"),
                "usd": round(sum(o.get("usd") or 0 for o in outcomes), 6), "escalated": any(o.get("escalated") for o in outcomes),
                "why": outcome.get("why"), "where": outcome.get("where"), "doc_kind": (outcome.get("read") or {}).get("doc_kind"),
                "outcome_pages_unread": outcome.get("pages_unread") or [],
                "fill": [s.get("note") for s in outcome.get("stages") or [] if s.get("purpose") == "lines"]}
        try:
            erp = erp_read(outcome, content, path.name, OWN_TAX.get(key, ""), OWN_NAME.get(key, "")) if outcome.get("read") else None
        except Exception as exc:  # noqa: BLE001  ERP 那边出错单独记，不丢 Cowork 这份
            erp = {"entry": "error", "invoices": [], "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        with LOCK:
            budget["spent"] += item["usd"]
            with open(RUNS / name, "a") as fh:
                fh.write(json.dumps(item | ({"read": read | {"doc_kind": item["doc_kind"]}} if read else {"error": error}),
                                    ensure_ascii=False) + "\n")
            if erp:
                with open(RUNS / erp_name, "a") as fh:
                    fh.write(json.dumps(item | {"read": erp | {"doc_kind": item["doc_kind"]}}, ensure_ascii=False) + "\n")
        print(key, pages, "页", item["seconds"], "s", f"${item['usd']:.4f}", "升级" if item["escalated"] else "", error or "",
              flush=True)

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, [item for item in items if item[0] not in done]))
    print(json.dumps({"set": args.set, "usd": round(budget["spent"], 4), "recording_usd": round(REPLAY["spent"], 4)}))
    if args.set == "dense" and dense_report(name):
        sys.exit(1)


# ── 对账三类文档：原件 → 对账的正式入口 ──────────────────────────────────────────────────────────────────────


def claude_read(document_type, content, filename):
    """``recon_center.document_ocr._read_claude`` 的同一读法（去掉看板与让出这些站点上的事）。"""
    from pearnly_core import ocr
    from pearnly_cowork.ocr.execution import claude_documents
    from pearnly_cowork.ocr.inputs_runtime.source import PageSource

    pages = _pages(Path(filename), content)
    with PageSource(content, filename, expected_page_count=pages, enable_text_path=False, image_max_long_edge=2400,
                    orient=ocr.orient) as source:
        return claude_documents.read_document(source, document_type,
                                              lambda kind, image, mime, number: client.read(kind, [(image, mime)]))


def _rows(result):
    return [row if isinstance(row, dict) else row.__dict__ for row in result.get("rows") or []]


def _chain(rows, opening):
    """对账拿到的账单行：相邻两行都有余额时，上一行余额 + 存入 − 取出 = 本行余额（与评测同一口径）。"""
    checked = broken = 0
    previous = opening
    for row in rows:
        balance = row.get("balance")
        if balance in (None, ""):
            previous = None
            continue
        if previous not in (None, ""):
            checked += 1
            moved = float(row.get("deposit") or 0) - float(row.get("withdrawal") or 0)
            if abs(float(previous) + moved - float(balance)) > 0.01:
                broken += 1
        previous = balance
    return checked, broken


def recon(args):
    """清单每行：``bank<TAB>账单<TAB>总账[<TAB>科目]`` 或 ``vat<TAB>税报``（路径相对语料的 recon/）。银行这套按对账的正式
    入口读两边（要模型的那边走 Claude），再用对账的配对（``bank_matching.reconcile``）出会计看到的结果。"""
    from pearnly_cowork.pearnly_cowork.doctype.cowork_bank_reconciliation.cowork_bank_reconciliation import document_model_rows
    from pearnly_cowork.reconciliation import bank_intake, bank_matching, vat_parse
    from pearnly_cowork.recon_center import sources

    name = args.out
    done, spent = _spent(name)
    budget = {"spent": spent}
    lines = [line.split("\t") for line in Path(args.list).read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]

    def one(parts):
        kind, key = parts[0], "\t".join(parts)
        with LOCK:
            if budget["spent"] >= args.cap:
                return
        seen().clear()
        started = time.monotonic()
        item = {"id": key, "kind": kind}
        try:
            if kind == "bank":
                stmt_path, gl_path = CORPUS / "recon" / parts[1], CORPUS / "recon" / parts[2]
                model = document_model_rows(read=claude_read, gl_account_code=parts[3] if len(parts) > 3 else "")
                stmt = bank_intake.read_statement_file(stmt_path.read_bytes(), stmt_path.name, model_rows=model)
                gl = bank_intake.read_ledger_file(gl_path.read_bytes(), gl_path.name,
                                                  account_code=parts[3] if len(parts) > 3 else "", model_rows=model)
                rows = _rows(stmt)
                item.update(stmt_ok=stmt.get("ok"), stmt_rows=len(rows), stmt_source=stmt.get("source"),
                            stmt_error=stmt.get("error_code"), needs_review=stmt.get("needs_review"),
                            balance_warn=stmt.get("balance_warn_count"), chain=_chain(rows, stmt.get("opening")),
                            gl_ok=gl.get("ok"), gl_rows=len(gl.get("rows") or []), gl_source=gl.get("source"),
                            gl_error=gl.get("error_code"))
                if stmt.get("ok") and gl.get("ok"):
                    _results, summary = bank_matching.reconcile(stmt["rows"], gl["rows"],
                        stmt_opening=float(stmt.get("opening") or 0), gl_opening=float(gl.get("opening") or 0),
                        stmt_closing=float(stmt.get("closing") or 0), gl_closing=float(gl.get("closing") or 0))
                    item["summary"] = {k: round(v, 2) if isinstance(v, float) else v for k, v in summary.__dict__.items()
                                       if k in ("matched_count", "stmt_deposit_only_count", "stmt_withdrawal_only_count",
                                                "gl_debit_only_count", "gl_credit_only_count", "stmt_opening", "stmt_closing",
                                                "gl_opening", "gl_closing", "formula_diff")}
            else:
                path = CORPUS / "recon" / parts[1]
                source = sources.report_source(path.read_bytes(), path.name, read=claude_read)
                decoded = vat_parse.decode(source) or {}
                rows = decoded.get("rows") or []
                item.update(ok=bool(rows), rows=len(rows), method=decoded.get("method"),
                            pre_vat=round(sum(float(r.get("report_amount_pre_vat") or 0) for r in rows), 2),
                            entries=[{k: r.get(k) for k in ("report_invoice_no", "report_date", "report_amount_pre_vat",
                                                            "report_vat_amount", "report_buyer_tax_id")} for r in rows])
        except Exception as exc:  # noqa: BLE001
            item.update(error=f"{type(exc).__name__}: {str(exc)[:300]}")
        outcomes = list(seen())
        item.update(seconds=round(time.monotonic() - started, 2), usd=round(sum(o.get("usd") or 0 for o in outcomes), 6),
                    pages_read=len(outcomes), escalated=sum(1 for o in outcomes if o.get("escalated")))
        with LOCK:
            budget["spent"] += item["usd"]
            with open(RUNS / name, "a") as fh:
                fh.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        print(json.dumps(item, ensure_ascii=False, default=str)[:400], flush=True)

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, [parts for parts in lines if "\t".join(parts) not in done]))
    print(json.dumps({"set": "recon", "usd": round(budget["spent"], 4)}))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("invoices")
    one.add_argument("--set", choices=("test", "sm", "ex", "cases", "dense"), required=True)
    one.add_argument("--ids")
    one.add_argument("--year", type=int, default=2026)
    one.add_argument("--cap", type=float, default=3.0)
    one.add_argument("--workers", type=int, default=6)
    one.add_argument("--policy", choices=("skip", "none"), default="skip")
    one.add_argument("--name", default="prod", help="结果文件名中间那段：<set>-<name>-cowork.jsonl / -erp.jsonl")
    one.add_argument("--record", help="回放基准目录：读两遍（Haiku、Opus）存下")
    one.add_argument("--haiku-from", help="录制时 Haiku 首读取这个基准目录里同一次请求的存档，只读 Opus")
    one.add_argument("--opus", help="Opus 用这个型号（默认引擎里的；价目按引擎里 Opus 那一档估）")
    one.add_argument("--replay", help="回放基准目录：不调模型，按 --escalation 选读法")
    one.add_argument("--escalation", default="current", help="legacy | current | 检查代码逗号分隔")
    one.add_argument("--fill", action="store_true", help="回放 / 录制时也做明细补读（与生产一致；走真实 Haiku，付费）")
    one.add_argument("--fill-cap", type=float, default=0.5, help="明细补读的花费上限（美元）")
    one.add_argument("--own-tax", help="JSON 文件 {编号: 本公司税号}：按本公司税号判票种（不给 = 不传，同旧口径）")
    one.add_argument("--own-name", help="JSON 文件 {编号: 本公司名称}：识别后规整的本方名称（不给 = 不换）")
    one.add_argument("--day-cap", type=float, default=eval_guard.DAY_CAP, help="当日累计上限（美元，所有窗口合计）")
    two = sub.add_parser("recon")
    two.add_argument("--day-cap", type=float, default=eval_guard.DAY_CAP, help="当日累计上限（美元，所有窗口合计）")
    two.add_argument("--list", required=True)
    two.add_argument("--cap", type=float, default=3.0)
    two.add_argument("--workers", type=int, default=4)
    two.add_argument("--out", default="recon-prod.jsonl")
    args = parser.parse_args()
    # 不走生产识别服务（``eval_guard``，12-15）：回放拿掉服务地址与真密钥，真读带着生产服务那条路就拒绝（12-14 误经服务真读 5.19 美元）
    eval_guard.check(os.environ, replay=bool(getattr(args, "replay", None)))
    RUNS.mkdir(parents=True, exist_ok=True)
    if getattr(args, "policy", "skip") == "none":
        POLICY.clear()
    if getattr(args, "own_tax", None):
        OWN_TAX.update(json.loads(Path(args.own_tax).read_text(encoding="utf-8")))
    if getattr(args, "own_name", None):
        OWN_NAME.update(json.loads(Path(args.own_name).read_text(encoding="utf-8")))
    if getattr(args, "opus", None) and args.opus != claude_engine.OPUS:
        claude_engine.PRICE[args.opus] = claude_engine.PRICE[claude_engine.OPUS]
        claude_engine.OPUS = args.opus
    if not getattr(args, "replay", None):  # 真读：先试一次最小请求，每次调用核单次与当日上限（余额与线上共用，见 ``eval_guard``）
        import anthropic

        eval_guard.preflight(anthropic.Anthropic(api_key=os.environ["PEARNLY_ANTHROPIC_API_KEY"], max_retries=1, timeout=60), claude_engine.HAIKU)
        claude_engine._call = eval_guard.Meter(eval_guard.day_file(RUNS), args.cap, args.day_cap).wrap(claude_engine._call)
    {"invoices": invoices, "recon": recon}[args.cmd](args)


if __name__ == "__main__":
    main()
