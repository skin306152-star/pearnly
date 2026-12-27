#!/usr/bin/env python3
"""换密钥以前建的远端对话：用户已经删掉、远端还留着的，用旧密钥删掉（用户 2026-12-27 定：旧密钥放开只用于删除，清完停用）。

产品里旧密钥只读（`pearnly_core/assistant/engine.ReadOnly`），删对话时当前密钥看不到旧密钥建的那几段，远端就一直留着。产品不改，
存量由这个脚本清。三步，前两步只读：

    python3 old-key-sessions.py known > known.jsonl                                      # 生产机上，经主会话：各站还在用哪几段
    ANTHROPIC_API_KEY=<旧密钥> python3 old-key-sessions.py list --known known.jsonl --out 清单.tsv
    ANTHROPIC_API_KEY=<旧密钥> python3 old-key-sessions.py delete --known known.jsonl --from 清单.tsv --expect <段数>     # 演练
    … delete … --limit 200 --yes --audit 记录.jsonl                                       # 真删，不可恢复：先经主会话批准

- `known` 只进产品 web 容器、会话只读：每站一行 JSON（站点名、远端会话编号、密钥指纹，没有密钥、标题、用户）。真删前要重新取一份，
  取了超过 `KNOWN_HOURS` 小时的不认；有一个站没读全就整份不能用。
- 密钥核对：`list` / `delete` 用的密钥必须是某站配置里「以前用过的」，且不是任何一站当前在用的，否则拒绝。脚本只调列会话、
  删会话两种接口。
- 每段判一档：``kept`` 对话还在（留着给人看历史）；``elsewhere`` 会话上记的站点不在 known 里（别的环境建的，不归这里管），
  或是 test 开头的测试站点（同名站点会切到测试机上用，会话分不出是哪边建的，生产库里没有不等于已删）；
  ``running`` 还在跑（官方不许删）；``gone`` 其余 = 对话已经删了，只有这一档进清单。
- 会话删了，它产出的文件跟着没；用户传的附件不跟着没，之后用同一把旧密钥跑 `assistant-files.py`。
- 停用旧密钥之前看 ``kept``：不是 0，停用后那些对话的老历史就显示不出来（页面上那一句「此对话之前的消息无法显示」）。
费用：官方价目页写 Managed Agents 只按 token 与会话运行时长收费；删会话两样都没有，但「删除免费」这句原文没有查到（2026-12-27）。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

WEB = "pearnly-production-{}-web-1"
PRODUCTS = ("erp", "cowork", "dms")
KNOWN_HOURS = 6
PAGE = 100
READER = r'''
import datetime, hashlib, json, os
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
tag = lambda key: hashlib.sha256(str(key).strip().encode()).hexdigest()[:16]
for site in sorted(os.listdir(".")):
    if not os.path.isfile(os.path.join(site, "site_config.json")):
        continue
    out = {"site": site, "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        frappe.init(site=site, sites_path=".")
        frappe.connect()
        frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
        frappe.db.rollback()
        key, old = frappe.conf.get("pearnly_assistant_api_key"), frappe.conf.get("pearnly_assistant_previous_api_keys") or []
        old = [old] if isinstance(old, str) else old
        ids = set()
        if frappe.db.sql("SHOW TABLES LIKE 'tabPearnly Assistant Session'"):
            for sid, remote in frappe.db.sql("SELECT session_id, remote_ids FROM `tabPearnly Assistant Session`"):
                ids.update([sid, *json.loads(remote or "[]")])
        out.update(current=tag(key) if key else "", previous=[tag(one) for one in old if str(one or "").strip()], ids=sorted(ids))
    except Exception as error:
        out["error"] = type(error).__name__
    finally:
        frappe.destroy()
    print("__KNOWN " + json.dumps(out))
'''


class Refused(RuntimeError):
    """名单或密钥不对：不往下做。"""


def _files_script():
    """与附件那个脚本共用逐个删除与记录（`purge`）。"""
    spec = importlib.util.spec_from_file_location("assistant_files", Path(__file__).resolve().parent / "assistant-files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def known(containers, run=subprocess.run) -> int:
    failed = 0
    for name in containers:
        done = run(["docker", "exec", "-w", "/home/frappe/frappe-bench", name, "env/bin/python", "-c", READER],
                   capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        lines = [line[len("__KNOWN "):] for line in done.stdout.splitlines() if line.startswith("__KNOWN ")]
        if done.returncode or not lines:
            failed = 1
            lines.append(json.dumps({"site": name, "error": "container not read"}))
        print("\n".join(lines))
    return failed


def sites(path, now=None) -> dict:
    """读 known 的输出，回 {站点: 行}；有没读全的站、太旧、是空的都拒绝。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    with open(path, encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    bad = [row["site"] for row in rows if "error" in row]
    if bad or not rows:
        raise Refused("没读全的站：" + "、".join(bad) if bad else "名单是空的")
    if any(now - datetime.datetime.fromisoformat(row["at"]) > datetime.timedelta(hours=KNOWN_HOURS) for row in rows):
        raise Refused(f"名单超过 {KNOWN_HOURS} 小时，重新取一份")
    return {row["site"]: row for row in rows}


def check_key(key, found) -> None:
    tag = hashlib.sha256((key or "").strip().encode()).hexdigest()[:16]
    if any(row["current"] == tag for row in found.values()):
        raise Refused("这是在用的密钥，不是旧密钥")
    if not any(tag in row["previous"] for row in found.values()):
        raise Refused("没有哪个站把这把密钥记成以前用过的")


def graded(client, found) -> list:
    """[(档, 会话)]。"""
    ids = {one for row in found.values() for one in row["ids"]}
    out = []
    for session in client.beta.sessions.list(include_archived=True, limit=PAGE):
        site = (session.metadata or {}).get("pearnly_site")
        out.append(("kept" if session.id in ids else "elsewhere" if site not in found or site.startswith("test")
                    else "running" if session.status in ("running", "rescheduling") else "gone", session))
    return out


def listing(client, found, out) -> int:
    rows = graded(client, found)
    count = Counter(kind for kind, _session in rows)
    for kind in ("kept", "elsewhere", "running", "gone"):
        print(f"{kind}\t{count[kind]} 段")
    print(f"合计\t{len(rows)} 段")
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            for kind, session in rows:
                if kind == "gone":
                    handle.write(f"{session.id}\t{session.created_at.isoformat()}\n")
    return 0


def delete(client, found, source, expect, missing, limit, yes=False, audit=None) -> int:
    with open(source, encoding="utf-8") as handle:
        wanted = [line.split("\t")[0].strip() for line in handle if line.strip()]
    if len(wanted) != expect or len(set(wanted)) != len(wanted):
        print(f"清单里有 {len(wanted)} 段，与 --expect {expect} 不符（或有重复），一段没删", file=sys.stderr)
        return 2
    now = {session.id: (kind, session) for kind, session in graded(client, found)}
    changed = [name for name in wanted if name in now and now[name][0] != "gone"]
    if changed:
        print(f"{len(changed)} 段此刻已经不是 gone，一段没删；重新 list 一次", file=sys.stderr)
        return 2
    left = [name for name in wanted if name in now]
    batch = left[:limit]
    print(f"清单 {len(wanted)} 段，已经没有的 {len(wanted) - len(left)} 段；这一趟 {len(batch)} 段，删完还剩 {len(left) - len(batch)} 段")
    if not yes:
        print("演练：一段没删。真删加 --yes --audit <记录文件>")
        return 0
    if not audit:
        print("真删要给 --audit，一段没删", file=sys.stderr)
        return 2
    return _files_script().purge(batch, client.beta.sessions.delete, missing, audit, lambda name: {
        "created": now[name][1].created_at.isoformat(), "site": now[name][1].metadata.get("pearnly_site")})


def main(argv=None) -> int:
    files = _files_script()
    parser = argparse.ArgumentParser(description="旧密钥名下、对话已删的远端会话（默认只读）")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("known").add_argument("containers", nargs="*")
    for name in ("list", "delete"):
        command = commands.add_parser(name)
        command.add_argument("--known", required=True)
        if name == "list":
            command.add_argument("--out", help="把 gone 的编号写进这个文件")
        else:
            command.add_argument("--from", dest="source", required=True)
            command.add_argument("--expect", type=int, required=True)
            command.add_argument("--limit", type=files.limited, default=files.LIMIT)
            command.add_argument("--yes", action="store_true", help="真删；不带就是演练")
            command.add_argument("--audit", help="逐段记录写到这个文件（只追加）")
    args = parser.parse_args(argv)
    if args.command == "known":
        return known(args.containers or [WEB.format(product) for product in PRODUCTS])
    try:
        found = sites(args.known)
        check_key(os.environ.get("ANTHROPIC_API_KEY"), found)
    except Refused as error:
        print(f"没有往下做：{error}", file=sys.stderr)
        return 2
    import anthropic

    client = anthropic.Anthropic()  # 只从环境变量 ANTHROPIC_API_KEY 读
    if args.command == "list":
        return listing(client, found, args.out)
    return delete(client, found, args.source, args.expect, anthropic.NotFoundError, args.limit, args.yes, args.audit)


if __name__ == "__main__":
    sys.exit(main())
