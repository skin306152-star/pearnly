"""收款含抵减（ADR-029 覆盖矩阵）：账套里没有这种客户（small 多本只有发票）就先在 pristine 副本里垫一张没抵完的减项
（``receipt_seed_offset``，真 runner 写）再测，不跳过。同一客户一张没收清的赊销发票 + 一张没抵完的减项（RECTYP 5）或定金（RECTYP 0），
收款时先抵掉一部分、其余现金收。共用收款回归的逐行读与 CALSTA 读回；写入函数同收款（``dbf_receipt.write_receipt``）。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import importlib.util as _util

_spec = _util.spec_from_file_location("regtype_receipt_for_offsets", Path(__file__).resolve().parent / "receipt.py")
_receipt = _util.module_from_spec(_spec)
_spec.loader.exec_module(_receipt)
TABLES, READBACK, _receipt_regression = _receipt.TABLES, _receipt.READBACK, _receipt._receipt_regression   # 同收款

_CENT = Decimal("0.01")


def plan(acct: Path, seeded: bool = False):
    from companion import account_rules
    from companion import dbf_receipt as R

    reg = _receipt_regression()
    if R.run_row(acct) is None:
        return None, "no RE book in ISRUN"
    cash = account_rules.default_account(acct, "ACCNUM00")
    if not cash or not account_rules.postable_account(acct, cash):
        return None, "no postable cash account (ISINFO.ACCNUM00)"
    customers = {reg.text(r["CUSCOD"]) for r in reg.rows(acct, "ARMAS")}
    invoices, offsets = {}, {}
    for r in reg.rows(acct, "ARTRN"):
        rectyp, cuscod = reg.text(r["RECTYP"]), reg.text(r["CUSCOD"])
        if cuscod not in customers or reg.text(r.get("DOCSTAT")) == R.CANCELLED or not r["DOCDAT"] \
                or reg.text(r.get("SRV_VATTYP")) == R.CASH_BASIS_VAT:
            continue
        left = Decimal(repr(float(r["REMAMT"] or 0))).quantize(_CENT)
        if left <= 0:
            continue
        if rectyp == R.INVOICE_RECTYP:
            invoices.setdefault(cuscod, (r, left))
        elif rectyp in R.OFFSET_RECTYPS:
            offsets.setdefault(cuscod, (r, left))
    if not any(cuscod in offsets for cuscod in invoices) and invoices and not seeded:
        cuscod, (inv, _left) = sorted(invoices.items())[0]
        made, why = _seed_offset(acct, reg.text(inv["DOCNUM"]))
        if not made:
            return None, f"no customer with both an open invoice and an open credit or deposit; {why}"
        return plan(acct, seeded=True)
    for cuscod, (inv, inv_left) in invoices.items():
        if cuscod not in offsets:
            continue
        off, off_left = offsets[cuscod]
        amount = min(inv_left, Decimal("1000.00"))
        take = min(off_left, (amount / 2).quantize(_CENT))
        if take <= 0 or amount - take <= 0:
            continue
        return {"direction": "receipt", "payload_version": 20, "account_set": acct.name, "ref_no": "REG-RE-OFF1",
                "company": {"tax_id": "", "branch": ""}, "doc_date": inv["DOCDAT"].isoformat(), "customer": cuscod,
                "salesman": "", "department": "",
                "invoices": [{"docnum": reg.text(inv["DOCNUM"]), "amount": format(amount, "f")}],
                "offsets": [{"docnum": reg.text(off["DOCNUM"]), "rectyp": reg.text(off["RECTYP"]), "amount": format(take, "f")}],
                "cash": format(amount - take, "f"), "methods": [], "user": "REG"}, None
    return None, f"no customer with both an open invoice and an open credit or deposit ({len(invoices)} with invoices, {len(offsets)} with offsets)"


def _argv(name: str) -> str:
    """回归主进程的命令行参数（``--new`` 新源码、``--runner``）：垫单要用同一份新源码与 runner。"""
    args = sys.argv
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else ""


def _seed_offset(acct: Path, invoice: str, docnum: str = "REGCN0001"):
    """账套里没有可抵的减项 / 定金（small 多本只有发票）：用新源码 + 真 runner 在 pristine 副本里给这张发票的客户先追加一张没抵完的
    减项（``receipt_seed_offset``），回 (单号, "")；垫不了回 ("", 原因)。只在回归主进程给了 ``--runner`` 时垫（开发回落写的不更新
    CDX，收款按 DOCNUM 索引找不到它）。"""
    runner = os.environ.get("PEARNLY_REGRESSION_RUNNER") or _argv("--runner")
    companion = _argv("--new")
    if not runner or not companion:
        return "", "no runner to write an open credit first"
    payload_file = Path(tempfile.mkdtemp(prefix="seed-offset-")) / "seed_offset.json"   # 不放账套旁边：大账套那里是共享目录
    payload_file.write_text(json.dumps({"invoice": invoice, "docnum": docnum, "amount": "300.00"}), encoding="utf-8")
    harness = Path(__file__).resolve().parent.parent / "express-shared-write-regression.py"
    done = subprocess.run([sys.executable, "-I", str(harness), "--one", "--type", "receipt_seed_offset", "--companion", companion,
                           "--book", str(acct), "--payload", str(payload_file), "--runner", runner],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    shutil.rmtree(payload_file.parent, ignore_errors=True)
    last = (done.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        got = json.loads(last)
    except ValueError:
        got = {}
    if not got.get("ok"):
        return "", f"writing an open credit first failed: {got or (done.stderr or done.stdout)[-300:]}"
    return got["docnum"], ""


def write(payload: dict, book: Path):
    from companion import dbf_receipt as R

    return R.write_receipt(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
