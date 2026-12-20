#!/usr/bin/env python3
"""新服务端 + 线上旧版 CC 桌面版的过渡期（12-20 主会话：test_companion_contract.py 只拿仓库里当前的 companion 比，
从不拿线上正式版比；含服务行的销项单盖载荷 26，线上 1.12.27 最高认 23，默认路径被转人工「CC 桌面版版本过旧」）。

拿线上正式版（``scripts/release-live-cc.json`` 登记的发版提交）的 ``payload_contract`` 与本提交服务端会盖的载荷版本比：
- 服务端 ``apps/`` 里定义的每个 ``*PAYLOAD_VERSION = N``（盖版本的唯一来源，见 express_rules / express_operator / ERP 各契约）；
- 线上版 ``SUPPORTED_PAYLOAD_VERSIONS`` 不认的 → 「部署服务端后、CC 发版前，带这个版本的单会被拒收（转人工）」，列出常量、
  在哪盖（调用处）、是不是这批（上一个发布标记之后）新加的；
- 引导录入的键名单（``GUIDED_KEYS``）服务端比线上版多出来的键也列出（版本号相同、键不认，会被照旧写或拒收）。

处置在合入小表里写（先发 CC / 服务端按对端版本降级 / 接受并告知），定了的登记进 release-live-cc.json 的 ``accepted``。

    python3 scripts/check-cc-version-skew.py [--ref <提交>] [--web] [--report]
        默认：有没登记处置的差距 → 退回码 1；--report：只报告（分支检查用，GitHub 上出警告），登记表本身错了才 1
        --web：另读 pearnly.com 的 latest.json（公开下载清单，只读），登记的线上版落后就提醒更新登记
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "scripts" / "release-live-cc.json"
CONTRACT = "companion/src/companion/payload_contract.py"
SERVER_GUIDED = "apps/pearnly_core/pearnly_core/express_rules/push/common.py"
LATEST_JSON = "https://pearnly.com/downloads/companion/latest.json"


def git(*args, check=True) -> str:
    out = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout if out.returncode == 0 else ""


def _is_test(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") or "/tests/" in path


def server_versions(ref: str) -> dict:
    """{版本号: [(文件, 常量名)]}：服务端定义的每个载荷版本常量（测试文件除外）。"""
    out: dict = {}
    for line in git("grep", "-n", "-E", r"^[A-Z_]*PAYLOAD_VERSION *= *[0-9]+", ref, "--", "apps", check=False).splitlines():
        _, path, _, code = line.split(":", 3)
        if _is_test(path):
            continue
        m = re.match(r"^([A-Z_]*PAYLOAD_VERSION) *= *(\d+)", code)
        out.setdefault(int(m.group(2)), []).append((path, m.group(1)))
    return out


def stamp_sites(ref: str, const: str, limit=3) -> list:
    """常量在哪被用来盖版本（定义处除外），最多 limit 处：文件:行 代码。"""
    rows = []
    for line in git("grep", "-n", "-w", "-F", const, ref, "--", "apps", check=False).splitlines():
        _, path, num, code = line.split(":", 3)
        if _is_test(path) or re.match(rf"^\s*{const} *=", code) or code.strip().startswith("#"):
            continue
        rows.append(f"{path}:{num} {code.strip()[:110]}")
    return rows[:limit]


def cc_supported(sha: str) -> set:
    text = git("show", f"{sha}:{CONTRACT}", check=False)
    m = re.search(r"SUPPORTED_PAYLOAD_VERSIONS\s*=\s*frozenset\(\{([^}]*)\}\)", text)
    if not m:
        raise SystemExit(f"读不到 {sha[:9]} 的 SUPPORTED_PAYLOAD_VERSIONS（{CONTRACT}）")
    return {int(x) for x in re.findall(r"\d+", m.group(1))}


def guided_keys(ref: str, path: str) -> dict:
    text = git("show", f"{ref}:{path}", check=False)
    for node in ast.parse(text or "").body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "GUIDED_KEYS" for t in node.targets):
            return {k: set(v) for k, v in ast.literal_eval(node.value).items()}
    return {}


def version_notes(ref: str) -> dict:
    """CC 桌面版 payload_contract 里「# N：…」说明（每个版本号的第一句），用来说明这个版本是什么单。"""
    notes = {}
    for line in git("show", f"{ref}:{CONTRACT}", check=False).splitlines():
        m = re.match(r"^# (\d+)(?:（[^）]*）)?[:：](.*)$", line)
        if m and int(m.group(1)) not in notes:
            notes[int(m.group(1))] = m.group(2).strip()[:90]
    return notes


def previous_release(ref: str):
    sha = git("rev-parse", f"{ref}^{{commit}}").strip()
    for row in git("for-each-ref", "--sort=-creatordate", "--format=%(refname:short) %(objectname) %(*objectname)",
                   "refs/tags/release-*").splitlines():
        parts = row.split()
        tag, commit = parts[0], parts[-1]
        if commit != sha and subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "merge-base", "--is-ancestor",
                                             commit, sha], capture_output=True).returncode == 0:
            return tag, commit
    return None


def load_registry(path: Path = REGISTRY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def registry_problems(reg: dict) -> list:
    out = []
    sha = str(reg.get("source_sha") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return [f"release-live-cc.json：source_sha 要写 40 位提交号（现在是 {sha!r}）"]
    if not git("cat-file", "-t", sha, check=False).strip():
        return [f"release-live-cc.json：提交 {sha[:9]} 在本仓找不到（git fetch 后再试）"]
    got = re.search(r'VERSION\s*=\s*"([^"]+)"', git("show", f"{sha}:companion/src/companion/version.py", check=False) or "")
    if not got or got.group(1) != reg.get("version"):
        out.append(f"release-live-cc.json：提交 {sha[:9]} 的 version.py 是 {got.group(1) if got else '读不到'}，登记的是 {reg.get('version')}")
    for key in reg.get("accepted", {}):
        if not str(key).isdigit():
            out.append(f"release-live-cc.json：accepted 的键要写载荷版本号（{key!r}）")
    return out


def skew(ref: str = "HEAD", reg: dict = None) -> dict:
    """{'live', 'gaps': [{version, consts, sites, new, note, accepted}], 'keys': {块: 多出来的键}}。"""
    reg = reg or load_registry()
    live = reg["source_sha"]
    supported = cc_supported(live)
    server = server_versions(ref)
    base = previous_release(ref)
    before = server_versions(base[1]) if base else {}
    notes = version_notes(ref)
    accepted = {int(k): v for k, v in reg.get("accepted", {}).items()}
    gaps = []
    for version in sorted(set(server) - supported):
        consts = server[version]
        gaps.append({"version": version, "consts": consts,
                     "sites": [s for _, const in consts for s in stamp_sites(ref, const)][:4],
                     "new": version not in before, "note": notes.get(version, ""), "accepted": accepted.get(version)})
    mine, theirs = guided_keys(ref, SERVER_GUIDED), guided_keys(live, CONTRACT)
    keys = {block: sorted(mine[block] - theirs.get(block, set())) for block in mine if mine[block] - theirs.get(block, set())}
    return {"live": reg.get("version"), "live_sha": live, "supported_max": max(supported), "gaps": gaps, "keys": keys,
            "base": base}


def render(result: dict) -> list:
    lines = []
    head = f"线上正式版 CC {result['live']}（{result['live_sha'][:9]}，最高认载荷 {result['supported_max']}）"
    if not result["gaps"] and not result["keys"]:
        return [f"{head}：本提交服务端会盖的载荷版本它都认，部署服务端不会让线上 CC 拒收"]
    lines.append(f"{head}：部署服务端后、CC 发版前，下面这些单会被线上 CC 拒收（服务端转人工「CC 桌面版版本过旧」）：")
    for gap in result["gaps"]:
        names = "、".join(f"{const}（{path.split('/')[1] if path.count('/') > 1 else path}）" for path, const in gap["consts"])
        base = result["base"][0] if result["base"] else "上一个发布标记"
        tag = f"{base} 之后新加" if gap["new"] else f"{base} 已在盖"
        state = f"已登记处置：{gap['accepted']}" if gap["accepted"] else "未登记处置"
        lines.append(f"  载荷 {gap['version']}（{tag}；{state}）：{names}" + (f" —— {gap['note']}" if gap["note"] else ""))
        for site in gap["sites"]:
            lines.append(f"      盖在 {site}")
    for block, keys in result["keys"].items():
        lines.append(f"  引导录入 {block} 键线上版不认：{'、'.join(keys)}")
    lines.append("  处置写进合入小表（先发 CC / 服务端按对端版本降级 / 接受并告知），定了登记进 scripts/release-live-cc.json 的 accepted")
    return lines


def web_note(reg: dict):
    try:
        with urllib.request.urlopen(urllib.request.Request(LATEST_JSON, headers={"User-Agent": "Pearnly-Release-Check/1.0"}),
                                    timeout=15) as resp:
            latest = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # 只是提醒，读不到不影响结论
        return f"latest.json 读不到（{type(exc).__name__}），按登记的 {reg.get('version')} 判"
    if latest.get("source_sha") and latest.get("source_sha") != reg.get("source_sha"):
        return (f"登记的线上正式版过期：latest.json 是 {latest.get('version')}（{str(latest.get('source_sha'))[:9]}），"
                f"登记的是 {reg.get('version')}；更新 scripts/release-live-cc.json")
    return None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="新服务端 + 线上旧版 CC 桌面版：哪些载荷版本会被拒收")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--web", action="store_true", help="另读 pearnly.com 的 latest.json 核对登记的线上版")
    p.add_argument("--report", action="store_true", help="只报告（分支检查用）")
    a = p.parse_args(argv)
    reg = load_registry()
    bad = registry_problems(reg)
    for line in bad:
        print(line)
    if bad:
        return 1
    if a.web:
        note = web_note(reg)
        if note:
            print(note)
    result = skew(a.ref, reg)
    lines = render(result)
    print("\n".join(lines))
    open_gaps = [g for g in result["gaps"] if not g["accepted"]] or ([1] if result["keys"] else [])
    if open_gaps and os.environ.get("GITHUB_ACTIONS"):
        print(f"::warning title=新服务端 + 线上旧版 CC::{lines[0]}（见运行日志；处置写进合入小表）")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("### 新服务端 + 线上旧版 CC\n\n```\n" + "\n".join(lines) + "\n```\n")
    if a.report:
        return 0
    return 1 if open_gaps else 0


if __name__ == "__main__":
    sys.exit(main())
