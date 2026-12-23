#!/usr/bin/env python3
"""产品地图闸门（评估与审定 docs/work/2026-11-04-product-map.md；地图 scripts/impact/product-map/）。

规则（离线、只读）：
1. 未登记：代码里发现的入口（锚点）不在任何地图行、也不在 not_entries.toml → 失败；site_config 键没在 config.toml 分类 → 失败；
   白名单接口找不到调用方（前端、Python、CC 桌面版、站外配置、部署脚本都没调它）又没在 not_entries.toml 登记 → 失败。
2. 已过期：地图行的锚点在代码里找不到、引用的流程 / 入口 / 共用件 / 单测 / e2e 场景不存在 → 失败；not_entries 里的锚点已不在代码里也失败；
   站外设置引用（kc: / line: / liff: / ext: / dns: / tls:）不在 config.toml 的 [ext] → 失败（部署前对比按 [ext] 读，11-05 G 块）。
   e2e 场景（tests/e2e/registry.toml，部署后对测试租户跑登录后的流程）写了 since 才算绿，影响清单标「部署后跑」。
3. 没有测试：某行某端不是绿（流程 / 单测 / 离线入口 / 业务探针）也不是真机（标了只能真机、写了理由与清单）→ 失败，
   除非「行 id@端」在 untested_baseline.txt。基线只许减少：新加的条目、已经有测试或已不存在的条目都失败。
   「上线必验」的行每端都要有测试，或者有探针。
4. 影响清单：相对 merge-base 的改动命中的行（入口文件、它调用的接口函数——按函数算，拿不准按整个文件——、共用件、读到的配置键）：要跑的流程、要点的入口、真机单、
   部署后要逐租户核的上线必验行、同组兄弟入口与各自的测试强弱。只出清单，不判失败。
5. 对照组：同一 group 里 ERP / Cowork 缺一边又没写 na，或同一端某行的测试比兄弟弱 → 失败，
   除非在 sibling_baseline.txt（只许减少）。
6. 命中要补测试（主会话 11-04）：这次改动命中的「上线必验」行、带共用件（parts）的行或出过事（incidents）的行，某端是红 / 黄 → 失败，
   同一提交补绿测试；只能真机的行要同一提交在 docs/work/ 附固定格式的真机记录（一行六栏：标记、行 id、日期、被测提交 SHA、设备、结果）；
   被测提交要已包含触发要求的那次改动才算数，同一行以最新一条为准（12-22，`TestedCommits`）。存量不追溯，只管命中的。
7. 真机不通过（主会话 12-23）：命中的行，全部真机记录里最新一条是「不通过」→ 失败，有没有自动测试、记录是不是这次写的都一样，有更新的「通过」才消；
   没命中的行只提醒，发版预检拦（release-preflight.py）。开头写了「真机记录 |」而格式认不出 → 失败，指到文件和行。
本机任务分支可以加 --onto <集成分支>（12-24）：起点上本来就有、本分支没碰的真机缺口（只限规则 6、7 等真机的三类）单独列成「继承」、不让这一步红；
在 GitHub 上、集成分支上不生效，默认判法不变（`onto_start`、`split_inherited`）。

    python3 scripts/check-product-map.py                      # 闸门 + 影响清单（相对 origin/main 的分叉点，含未提交）
    python3 scripts/check-product-map.py --markdown --out F   # 清单按 Markdown 写进 F（CI 摘要）
    python3 scripts/check-product-map.py --files a.py b.js    # 按给定文件算影响（演练、审查用）
    python3 scripts/check-product-map.py --suggest            # 打印没登记的入口的起草行（自动推断测试），人工核过再贴进地图
    python3 scripts/check-product-map.py --export F.json      # 部署用的导出（镜像构建时生成，随部署工具同步到生产机）：
                                                              # 配置分类、上线必验行与探针、只能真机的行；只读地图文件，不扫代码
    python3 scripts/check-product-map.py --batch --files …    # 本批（上次放上生产到这次）命中的上线必验行与真机单，给 deploy.sh 打印

退出码：0 = 地图与代码一致；1 = 有问题（逐条打印）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "impact"))
import product_map as pm  # noqa: E402

END_NAMES = {"desktop": "电脑", "mobile": "手机"}


# 按入口类型说清楚怎么改（CC 前端会大改：删一块界面就同一提交删注释、删行、删基线条目）
HOW_NEW = {
    "cc-action": "CC 前端新加了 `// map: <动作>` 注释：在 erp.toml / cowork.toml 各加一行（kind = \"cc-action\"，anchor 照这里，"
                 "只有一个产品的注释写成 `<动作>@cowork`），写测试；注释是误加的就删掉",
    "cc-nav": "CC 前端这一处页面跳转没带注释：是产品入口就在它上面加 `// map: <动作>` 并登记行；不是入口（安装引导、被动回跳）就在 "
              "not_entries.toml 按原文登记 anchor，kind = \"internal\"，写原因",
}
HOW_STALE = {
    "cc-action": "CC 前端删了或改名了这条 `// map:` 注释：界面删了就同一提交删掉 erp.toml / cowork.toml 里这一行（两个产品各一行），"
                 "并删掉 untested_baseline.txt、sibling_baseline.txt 里带这个行 id 的条目；改名就把行的 anchor（和 id）改成新名字",
}


def check(product_map: pm.Map, repo: pm.Repo, found: dict, keys: dict, families: dict, flows, impact, parts,
          endpoints: dict | None = None) -> list[str]:
    errors = list(product_map.errors)
    errors += pm.validate(product_map, repo, flows, impact, parts)
    anchors = {row.anchor: row for row in product_map.rows.values()}
    # 1. 未登记
    for anchor, item in sorted(found.items()):
        if anchor not in anchors and anchor not in product_map.not_entries:
            how = HOW_NEW.get(item.kind, "在 scripts/impact/product-map/ 加一行并写测试（--suggest 出草稿），或写进 not_entries.toml 并说明原因")
            errors.append(f"未登记：{item.product} {item.kind} {anchor}（{item.where}；{', '.join(item.files[:2])}）—— {how}")
    for key in sorted(keys):
        if key not in product_map.config:
            errors.append(f"未登记：site_config 键 {key}（{', '.join(keys[key][:2])}）—— 在 config.toml 的 [key.{key}] 写 class")
    for prefix in sorted(families):
        if prefix + "*" not in product_map.config:
            errors.append(f"未登记：site_config 前缀族 {prefix}*（{', '.join(families[prefix][:2])}）—— 在 config.toml 的 [family.{prefix}] 写 class")
    # 2. 已过期
    for row in product_map.rows.values():
        if row.kind not in pm.UNSCANNED_KINDS and row.anchor not in found:
            how = HOW_STALE.get(row.kind, "入口删了就删这一行（连同两个基线文件里带这个行 id 的条目），改了就改锚点")
            errors.append(f"已过期：行 {row.id} 的锚点 {row.anchor} 在代码里找不到 —— {how}")
        for ref in row.config:
            kind, _, name = ref.partition(":")
            if kind == "site" and name not in product_map.config and not any(
                    name.startswith(spec[:-1]) for spec in product_map.config if spec.endswith("*")):
                errors.append(f"已过期：行 {row.id} 的配置依赖 {ref} 不在 config.toml")
            elif kind != "site" and ref not in product_map.ext:
                errors.append(f"已过期：行 {row.id} 的站外设置依赖 {ref} 不在 config.toml 的 [ext] —— 写 class、check、reads、where，"
                              "部署前对比才会去读它")
    endpoints = endpoints or {}
    for dotted, endpoint in sorted(endpoints.items()):
        if not endpoint.callers and f"endpoint:{dotted}" not in product_map.not_entries:
            errors.append(f"未登记：白名单接口 {dotted}（{endpoint.file}）找不到调用方 —— 用不到就删掉；"
                          "在用但扫描器认不出（拼名、站外调用）或只给内部用，写进 not_entries.toml 的 endpoint:{dotted} 并说明原因")
    for anchor in sorted(product_map.not_entries):
        if anchor.startswith("endpoint:"):
            endpoint = endpoints.get(anchor[len("endpoint:"):])
            if endpoint is None:
                errors.append(f"已过期：not_entries.toml 里的 {anchor} 接口已经不在了，删掉这一条")
            elif endpoint.callers:
                errors.append(f"已过期：not_entries.toml 里的 {anchor} 现在有调用方（{endpoint.callers[0]}），删掉这一条")
        elif anchor not in found:
            errors.append(f"已过期：not_entries.toml 里的 {anchor} 在代码里找不到，删掉这一条")
    for name in sorted(product_map.config):
        base = name[:-1] if name.endswith("*") else name
        if (name.endswith("*") and base not in families) or (not name.endswith("*") and base not in keys):
            errors.append(f"已过期：config.toml 里的 {name} 代码里已经不读了，删掉这一条")
    # 3. 没有测试
    gaps = set()
    for row in product_map.rows.values():
        levels = pm.status(row, flows, impact)
        for end, level in levels.items():
            if not pm.tested(level):
                gaps.add(f"{row.id}@{end}")
        if row.must_verify and not row.probe and not all(pm.tested(level) for level in levels.values()):
            errors.append(f"没有测试：行 {row.id} 标了上线必验，要每端都有测试，或者写 probe（正式租户只读探针）")
    baseline = set(product_map.baseline)
    if len(baseline) != len(product_map.baseline):
        errors.append("untested_baseline.txt 有重复条目")
    for cell in sorted(gaps - baseline):
        row_id, end = cell.rsplit("@", 1)
        row = product_map.rows[row_id]
        errors.append(f"没有测试：{row.product} {row.where}（行 {row_id}，{END_NAMES[end]}）—— 补流程 / 单测 / 业务冒烟；"
                      "确实只能真机的写 device_only（理由）与 device（步骤与预期）")
    for cell in sorted(baseline - gaps):
        errors.append(f"基线该删：untested_baseline.txt 里的 {cell} 已经有测试或行已不在，删掉这一条（基线只许减少）")
    return errors


SIBLING_BASELINE = ROOT / "scripts" / "impact" / "product-map" / "sibling_baseline.txt"
GROUP_PRODUCTS = ("ERP", "Cowork")
RANK = {pm.RED: 0, pm.YELLOW: 1, pm.DEVICE: 2, pm.GREEN: 2}   # 绿与真机都算有测试，强弱相同


def sibling_gaps(product_map: pm.Map, flows, impact) -> dict:
    """对照组（group）里的缺口：{键: 说明}。
    - `<组>@<产品>`：这一组 ERP / Cowork 有一边没有入口，也没有任何一行写 na 说明为什么不适用；
    - `<行 id>@<端>`：同一组里同一端，这一行的测试比组里最强的兄弟弱（红 / 黄 对 绿 / 真机，红 对 黄）。"""
    groups = {}
    for row in product_map.rows.values():
        if row.group:
            groups.setdefault(row.group, []).append(row)
    gaps = {}
    for group, rows in sorted(groups.items()):
        products = {row.product for row in rows}
        na = {key for row in rows for key in row.na}
        for product in GROUP_PRODUCTS:
            if product not in products and product not in na:
                gaps[f"{group}@{product}"] = f"对照组 {group} 没有 {product} 的入口，也没写 na"
        levels = {row.id: pm.status(row, flows, impact) for row in rows}
        for end in pm.ENDS:
            best = max((RANK[levels[row.id][end]] for row in rows if end in levels[row.id]), default=None)
            for row in rows:
                level = levels[row.id].get(end)
                if level and best is not None and RANK[level] < best:
                    strongest = next(r.id for r in rows if RANK.get(levels[r.id].get(end, pm.RED), -1) == best)
                    gaps[f"{row.id}@{end}"] = (f"对照组 {group}：{row.id}（{END_NAMES[end]}{level}）比兄弟 {strongest} 弱")
    return gaps


def sibling_baseline(path=SIBLING_BASELINE) -> list:
    if not Path(path).exists():
        return []
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]


def check_siblings(gaps: dict, baseline: list) -> list[str]:
    errors = []
    known = set(baseline)
    if len(known) != len(baseline):
        errors.append("sibling_baseline.txt 有重复条目")
    for key in sorted(set(gaps) - known):
        errors.append(f"对照组：{gaps[key]}（{key}）—— 补上那一边的入口或测试；确实不适用的在组里一行写 na")
    for key in sorted(known - set(gaps)):
        errors.append(f"基线该删：sibling_baseline.txt 里的 {key} 已经补齐或不在了，删掉这一条（基线只许减少）")
    return errors


# CC 覆盖（ADR-027 标准一，2026-11-08）：ERP、Cowork 的网页动作（页头按钮、侧栏页面）每一行对上一个 CC 工具（`cc`），
# 或写明不适用（`cc_na`，如收银台当面收款、改成员密码）。两个都没写的进 cc_baseline.txt（只许减少）；新加的网页动作没配就拦。
CC_KINDS = {"page-action", "nav-page"}
CC_PRODUCTS = {"ERP": "erp", "Cowork": "cowork"}
CC_BASELINE = ROOT / "scripts" / "impact" / "product-map" / "cc_baseline.txt"


def cc_baseline(path=CC_BASELINE) -> list:
    if not Path(path).exists():
        return []
    return [line.strip() for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]


def check_cc(product_map, baseline: list) -> list[str]:
    """网页动作 ↔ CC 工具：写了的工具要真有（地图里这个产品的 cc-tool 行），`cc` 与 `cc_na` 只写一个；两个都没写的要在基线里。"""
    errors, gaps = [], set()
    tools = {}
    for row in product_map.rows.values():
        if row.kind == "cc-tool" and row.anchor.startswith("tool:"):
            _tag, product, name = row.anchor.split(":", 2)
            tools.setdefault(product, set()).add(name)
    for row in product_map.rows.values():
        if row.cc and row.cc_na.strip():
            errors.append(f"CC 覆盖：行 {row.id} 的 cc 与 cc_na 只写一个")
        product = CC_PRODUCTS.get(row.product)
        for name in row.cc:
            if name not in tools.get(product or "", set()):
                errors.append(f"CC 覆盖：行 {row.id} 写的工具 {name} 不在地图里（{row.product} 没有这个 CC 工具）")
        if row.kind in CC_KINDS and product and not row.cc and not row.cc_na.strip():
            gaps.add(row.id)
        elif (row.cc or row.cc_na) and row.kind not in CC_KINDS:
            errors.append(f"CC 覆盖：cc / cc_na 只写在网页动作行（{sorted(CC_KINDS)}），行 {row.id} 是 {row.kind}")
    known = set(baseline)
    if len(known) != len(baseline):
        errors.append("cc_baseline.txt 有重复条目")
    for row_id in sorted(gaps - known):
        row = product_map.rows[row_id]
        errors.append(f"CC 覆盖：{row.product} {row.where}（行 {row_id}）没有对上 CC 工具 —— 在行上写 cc = [\"<工具>\"]，"
                      "确实不适合对话的写 cc_na = \"<原因>\"（ADR-027）")
    for row_id in sorted(known - gaps):
        errors.append(f"基线该删：cc_baseline.txt 里的 {row_id} 已经对上 CC 工具或写了不适用、或行已不在，删掉这一条（基线只许减少）")
    return errors


RECORD_SHA = re.compile(r"[0-9a-f]{7,40}")
RECORD_DATE = re.compile(r"20\d\d-\d\d-\d\d")
RECORD_MARK = "真机记录"
RECORD_LEAD = re.compile(r"^\s*(?:(?:[-*+>]+|\d+[.、)）])\s*)*")   # 列表、编号、引用的开头符号：写成哪种都认
RECORD_RESULTS = ("通过", "不通过", "没测到")
RECORD_FORMAT = "真机记录 | <行 id> | <日期 YYYY-MM-DD> | <被测提交 SHA> | <设备> | <通过 / 不通过：原因 / 没测到：原因> | <步骤与看到的结果，可省>"


def device_records(text: str) -> dict[str, list[dict]]:
    """记录文件里的真机记录条目 → {行 id: [条目]}。一条记录是**同一行**里按固定顺序写的六栏（`RECORD_FORMAT`，竖线分隔，
    可以是表格行或列表项）：标记、行 id、日期、被测提交 SHA、设备、结果。结果只认「通过」「不通过：原因」「没测到：原因」。
    栏目不全、顺序不对、日期或 SHA 不成形、不通过 / 没测到没写原因的行不算条目——提到行 id 的句子、待办、散落在别处的 SHA 都不算
    （11-14：一句「剩 … 要真机记录」的待办因为同文件别处有日期和十六进制串被当成了记录）。"""
    found: dict[str, list[dict]] = {}
    for row_id, item, _problem in record_lines(text):
        if item:
            found.setdefault(row_id, []).append(item)
    return found


def record_lines(text: str):
    """逐行读「真机记录 | …」：给出（行 id, 条目, ""），不成条目的给（行 id, None, 为什么）——闸门报红时照说，不悄悄丢掉（12-22）。"""
    for line in text.splitlines():
        cells = [cell.strip().strip("`*").strip() for cell in re.split(r"[|｜]", RECORD_LEAD.sub("", line).strip())]
        while cells and not cells[0]:
            cells.pop(0)
        if len(cells) < 2 or cells[0] != RECORD_MARK or not cells[1]:
            continue
        row_id = cells[1]
        if len(cells) < 4 or not RECORD_SHA.fullmatch(cells[3]):
            yield row_id, None, "没写被测提交号（第 4 栏）"
            continue
        if len(cells) < 6:
            yield row_id, None, "栏目不全"
            continue
        date, sha, device, result = cells[2:6]
        verdict, _, reason = re.sub(r"[:：（(]", "：", result, count=1).partition("：")
        verdict, reason = verdict.strip(), reason.strip("）) 　")
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            yield row_id, None, "日期不成立"
            continue
        if not (device and RECORD_DATE.fullmatch(date) and verdict in RECORD_RESULTS):
            yield row_id, None, "日期、设备或结果写法不对"
            continue
        if verdict != "通过" and not reason:
            yield row_id, None, f"「{verdict}」没写原因"
            continue
        yield row_id, {"date": date, "sha": sha, "device": device, "result": verdict, "reason": reason}, ""


def all_records(root=ROOT) -> tuple[dict[str, list[dict]], list[str]]:
    """`docs/work/` 下全部真机记录：({行 id: [条目，带 file 与 line]}, [认不出格式的，写明文件、行号与原因])。
    开头写了「真机记录 |」而认不出的一律报错，不当作不存在（12-23：19 条写坏的里有一条「不通过」）。"""
    texts = ((path.relative_to(root).as_posix(), path.read_text(encoding="utf-8", errors="ignore"))
             for path in sorted((root / "docs/work").glob("**/*.md")))
    return records_in((name, number, line) for name, text in texts for number, line in enumerate(text.splitlines(), 1))


def records_in(lines) -> tuple[dict[str, list[dict]], list[str]]:
    """逐行的 (文件, 行号, 文字) → 同 `all_records`；发版预检按提交取行时也用它。"""
    entries: dict[str, list[dict]] = {}
    unread = []
    for name, number, line in lines:
        for row_id, item, problem in record_lines(line):
            if item:
                entries.setdefault(row_id, []).append({**item, "file": name, "line": number})
            else:
                unread.append(f"真机记录认不出：{name}:{number}（{row_id}）：{problem} —— 一行一条：{RECORD_FORMAT}；"
                              "表头、待办、格式示例不要用「真机记录 |」开头")
    return entries, unread


def failing(entries: dict[str, list[dict]], commits: "TestedCommits | None") -> dict[str, dict]:
    """最新一条是「不通过」的行：{行 id: 那一条}。"""
    last = {row_id: latest_record(items, commits) for row_id, items in entries.items()}
    return {row_id: item for row_id, item in sorted(last.items()) if item and item["result"] == "不通过"}


def record_reminders(product_map: pm.Map, hits: dict, entries: dict[str, list[dict]], commits: "TestedCommits | None", markdown=False) -> str:
    """只提醒、不拦的两种：没改到的行最新一条是「不通过」（发版预检会拦）；记录写的入口名不在地图里，哪一关都管不到。"""
    failed = failing(entries, commits)
    tick = "`" if markdown else ""
    lines = []
    others = [row_id for row_id in failed if row_id in product_map.rows and row_id not in hits]
    if others:
        lines += ["", "真机记录最新一条是「不通过」、这次没改到的入口（合入不拦，发版预检会拦）："]
        lines += [f"- {tick}{row_id}{tick}：{failed[row_id]['file']}:{failed[row_id]['line']}，{failed[row_id]['date']}：{failed[row_id]['reason']}" for row_id in others]
    unknown = sorted(set(entries) - set(product_map.rows))
    if unknown:
        lines += ["", f"真机记录里有 {len(unknown)} 个入口名不在地图里，检查管不到（写成地图里的行 id 才管得到）：{'；'.join(unknown)}"]
        lines += [f"- 其中最新一条是「不通过」：{row_id}（{failed[row_id]['file']}:{failed[row_id]['line']}，{failed[row_id]['date']}：{failed[row_id]['reason']}）"
                  for row_id in unknown if row_id in failed]
    return "\n".join(lines)


class TestedCommits:
    """真机记录的「被测提交」算不算数（12-22：线上旧版的记录随文档分支进了集成分支，「通过」把本批刚改的入口顶绿，「不通过」又一直压着）。

    `triggers`：{行 id: {触发要求的文件: 改到的函数名集合，None = 整个文件}}（`impact_rows` 填）。分叉点 `fork` 到 HEAD 之间改到这些文件的提交，
    被测提交要全部已经包含，记录才算数。包含 = 是它的祖先；或它里面有改法相同的提交（变基、逐个搬进集成分支后提交号会变，
    `git rev-list --cherry-pick` 按改动内容认）。搬的时候解过冲突、改法变了的不算，要重测。"""

    def __init__(self, triggers: dict, fork: str | None, root=ROOT):
        self.triggers, self.fork, self.root, self.cache = triggers, fork, root, {}

    def git(self, *args) -> str | None:
        result = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=self.root, capture_output=True, text=True)
        return result.stdout if result.returncode == 0 else None

    def _once(self, *key):
        if key not in self.cache:
            self.cache[key] = self.git(*key)
        return self.cache[key]

    def time(self, sha: str) -> int:
        """提交时间：同一天的几条记录按被测提交的先后排。"""
        return int((self._once("show", "-s", "--format=%ct", sha + "^{commit}") or "0").strip() or 0)

    def known(self, sha: str) -> bool:
        return self._once("rev-parse", "--verify", "--quiet", sha + "^{commit}") is not None

    def _touches(self, commit: str, path: str, names) -> bool:
        if names is None:
            return True
        diff = self._once("diff", "-U0", commit + "^", commit, "--", path)
        if diff is None:
            return True
        changed_names = pm.function_changes(self._once("show", f"{commit}^:{path}"), self._once("show", f"{commit}:{path}"), diff) if diff else set()
        return changed_names is None or bool(changed_names & names)

    def missing(self, row_id: str, sha: str) -> str:
        """空 = 算数；否则为什么不算。"""
        if not self.known(sha):
            return f"被测提交 {sha} 在仓库里找不到"
        files = self.triggers.get(row_id) or {}
        if not files:
            return ""
        if not self.fork:
            return "取不到分叉点，核不了被测提交"
        paths = sorted(files)
        dirty = (self._once("diff", "--name-only", "HEAD", "--", *paths) or "") + (self._once("ls-files", "--others", "--exclude-standard", "--", *paths) or "")
        if dirty.strip():
            return f"{dirty.split()[0]} 还有没提交的改动"
        for path in paths:
            commits = self._once("rev-list", "--cherry-pick", "--right-only", f"{sha}...HEAD", "^" + self.fork, "--", path)
            if commits is None:
                return f"核不了被测提交 {sha}"
            for commit in commits.split():
                if self._touches(commit, path, files[path]):
                    return f"被测提交 {sha} 还没有 {commit[:9]} 对 {path} 的改动"
        return ""


def latest_record(items: list, commits: "TestedCommits | None") -> dict | None:
    """同一行的几条记录以最新一条为准：先比日期，同一天比被测提交的先后；「没测到」不是测试结果，不盖掉别的。
    同一份记录里同一台设备测同一个提交，后写的顶掉先写的；日期与提交都相同、测了几台设备，有一条不通过就算不通过。
    同一天的「不通过」而被测提交在仓库里找不到：分不出先后，按不通过算（主会话 12-23）。"""
    tested = [item for item in items if item["result"] != "没测到"] or items
    if not tested:
        return None
    day = max(item["date"] for item in tested)
    age = lambda item: commits.time(item["sha"]) if commits else 0
    by_device = {}
    for item in (item for item in tested if item["date"] == day):   # 只有最后那一天的才要问提交的先后
        lost = commits and not commits.known(item["sha"])
        by_device[(item.get("file"), item["device"], item["sha"] if lost else age(item), bool(lost))] = item
    for (*_, lost), item in by_device.items():
        if lost and item["result"] == "不通过":
            return item
    newest = max(map(age, by_device.values()))
    latest = [item for item in by_device.values() if age(item) == newest]
    return next((item for item in latest if item["result"] == "不通过"), latest[-1])


def enforce_hits(product_map: pm.Map, hits: dict, flows, impact, changes: list, root=ROOT, commits: TestedCommits | None = None) -> list[str]:
    """规则 6（主会话 11-04）：这次改动命中的「上线必验」行、带共用件（parts）的行或出过事（incidents）的行，某端是红 / 黄就失败——同一提交补上该端的绿测试。
    只能真机的行（device_only）要同一提交附真机记录：docs/work/ 下改到的 .md 里有这一行的固定格式条目（`device_records`）。
    被测提交已包含触发要求的改动的条目才算数（`commits`），其中最新一条是「通过」才放行；「不通过」「没测到」都失败（主会话 11-14：只能真机的入口没测不进 main，这类改动进集成分支、
    由拼车窗口安排真机，做完带着记录一起进）。
    「不通过」另按全部记录看（主会话 12-23）：命中的行不管有没有自动测试、记录是不是这次写的，最新一条是「不通过」就失败，有更新的「通过」才消——
    不看被测提交含不含这次改动，不然修复一提交，旧的「不通过」就被当成不算数，不重测也变绿。没命中的行只提醒（`record_reminders`），发版预检拦。"""
    records = [path for path in changes if path.startswith("docs/work/") and path.endswith(".md") and (root / path).is_file()]
    entries: dict[str, list[dict]] = {}
    unread: dict[str, list[str]] = {}
    for path in records:
        for row_id, item, problem in record_lines((root / path).read_text(encoding="utf-8", errors="ignore")):
            if item:
                entries.setdefault(row_id, []).append({**item, "file": path})
            else:
                unread.setdefault(row_id, []).append(f"{path}：{problem}")
    errors = []
    failed = failing({row_id: items for row_id, items in all_records(root)[0].items() if row_id in hits}, commits)
    for row_id in sorted(hits):
        row = product_map.rows[row_id]
        if last := failed.get(row_id):
            errors.append(f"真机不通过：{row_id}（{last['file']}，{last['date']} {last['device']}：{last['reason']}）"
                          f"—— 修好后在真机上重测并补一条新的记录")
        if not (row.must_verify or row.parts or row.incidents):
            continue
        levels = pm.status(row, flows, impact)
        gaps = [END_NAMES[end] + level for end, level in levels.items() if not pm.tested(level)]
        why = "上线必验" if row.must_verify else "出过事" if row.incidents else "共用件 " + "、".join(row.parts)
        if gaps:
            errors.append(f"命中要补测试：{row_id}（{why}；{row.where}）这次被改到（{'；'.join(hits[row_id])}），"
                          f"{'、'.join(gaps)} —— 同一提交给这一端补绿测试（流程 / 单测 / 业务冒烟）；确实只能真机的写 device_only 与 device")
        elif row.device_only and row_id not in failed:
            mine, ignored = [], list(unread.get(row_id, []))
            for item in entries.get(row_id, []):
                problem = commits.missing(row_id, item["sha"]) if commits else ""
                if problem:
                    ignored.append(f"{item['file']}，{item['date']}「{item['result']}」：{problem}")
                else:
                    mine.append(item)
            last = latest_record(mine, commits)
            way_out = "此改动需真机记录：进集成分支，由拼车窗口安排真机，做完带着记录一起进 main"
            if last and last["result"] == "不通过":
                errors.append(f"真机不通过：{row_id}（{last['file']}，{last['date']} {last['device']}：{last['reason']}）"
                              f"—— 修好后在真机上重测并补一条新的记录")
            elif last and last["result"] == "没测到":
                errors.append(f"真机没测到：{row_id}（{last['file']}，{last['date']} {last['device']}：{last['reason']}）"
                              f"—— 只能真机的入口没测不进 main。{way_out}")
            elif not last:
                errors.append(f"命中要附真机记录：{row_id}（只能真机：{row.device_only}）这次被改到 —— 同一提交在 docs/work/ 下的记录里按固定格式"
                              f"写一行：{RECORD_FORMAT}；提到这一行的句子、待办、只在提交说明里写「已真机」都不算。{way_out}"
                              + (f"。已有的记录不算数，按没测处理：{'；'.join(ignored)}" if ignored else ""))
    return errors


def merge_base(base: str, root=ROOT) -> str | None:
    base = base if base != "auto" else (os.environ.get("PRODUCT_MAP_BASE") or "origin/main")
    result = subprocess.run(["git", "-c", "core.quotepath=off", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def git_show(base: str, path: str, root=ROOT) -> str | None:
    result = subprocess.run(["git", "-c", "core.quotepath=off", "show", f"{base}:{path}"], cwd=root, capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def changed(base: str, root=ROOT) -> list[str]:
    def git(*args):
        return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, check=True, capture_output=True, text=True).stdout
    base = base if base != "auto" else (os.environ.get("PRODUCT_MAP_BASE") or "origin/main")
    try:
        merge_base = git("merge-base", base, "HEAD").strip()
    except subprocess.CalledProcessError:
        print(f"（取不到 {base} 与 HEAD 的 merge-base，只核地图）", file=sys.stderr)
        return []
    names = set(git("diff", "--name-only", merge_base).splitlines()) | set(git("ls-files", "--others", "--exclude-standard").splitlines())
    return sorted(name for name in names if name)


def impact_rows(product_map, found, keys, changes, root=ROOT, endpoints=None, functions=None, removed=None, triggers=None):
    """改动 → 命中的行与原因（入口文件、它调用的接口、共用件、读到的配置键）。

    「改到它调用的接口」按函数算（主会话 11-05）：`functions` 是 {改到的 .py: 函数体有 diff 的函数名，None = 整个文件算}，
    只有这一行调用的那个接口函数被改动才命中，同文件里别的函数删改不算；没给 `functions`（`--files`、测试）就按整个文件算。
    `removed` 是 {文件: 这次删掉的白名单接口名}：页面还提到这个名字（同模块）的行照样命中。
    `triggers` 给一个空字典就填上 {行 id: {命中它的文件: 改到的函数名集合，None = 整个文件}}，真机记录按它核被测提交（`TestedCommits`）。"""
    called = {}
    for endpoint in (endpoints or {}).values():
        for caller in endpoint.callers:
            called.setdefault(caller, set()).add((endpoint.file, endpoint.dotted.rsplit(".", 1)[1]))
    functions = functions or {}
    changed_set = set(changes)

    def endpoint_changed(file, name):
        return file in changed_set and (functions.get(file) is None or name in functions[file])

    def calls_removed(files, only=None):
        for path, names in (removed if only is None else {only: removed[only]}).items():
            module = pm.module_of(path) if path.startswith("apps/") else ""
            for caller in files:
                text = (root / caller).read_text(encoding="utf-8", errors="ignore") if (root / caller).is_file() else ""
                folder = (root / caller).parent
                near = module and (module in text or any(module in sibling.read_text(encoding="utf-8", errors="ignore")
                                                         for sibling in folder.glob("*.js") if sibling.is_file()))
                if near and any(re.search(r"\b" + re.escape(name) + r"\b", text) for name in names):
                    return True
        return False
    shared = tomllib.loads((root / "scripts/impact/shared-parts.toml").read_text(encoding="utf-8"))
    part_paths = {p["id"]: p["paths"] for p in shared["part"]}
    hit_parts = {pid for pid, paths in part_paths.items() if any(pm._match(c, p) for c in changes for p in paths)}
    read_keys = {key for key, files in keys.items() if set(files) & set(changes)}
    hits = {}
    for row in product_map.rows.values():
        why = []
        files = found[row.anchor].files if row.anchor in found else []
        if set(files) & set(changes):
            why.append("改到入口文件")
        elif any(endpoint_changed(file, name) for path in files for file, name in called.get(path, ())) \
                or (removed and calls_removed(files)):
            why.append("改到它调用的接口")
        if hit_parts & set(row.parts):
            why.append("改到共用件 " + "、".join(sorted(hit_parts & set(row.parts))))
        if read_keys & {ref.partition(":")[2] for ref in row.config if ref.startswith("site:")}:
            why.append("改到读这项配置的代码")
        if why:
            hits[row.id] = why
            if triggers is not None:  # 每一种原因都算，不只写进 why 的第一种
                mine = triggers.setdefault(row.id, {})
                for path in files:
                    for file, name in called.get(path, ()):
                        if endpoint_changed(file, name):
                            mine[file] = None if functions.get(file) is None else (mine.get(file) or set()) | {name}
                whole = changed_set & set(files)
                whole |= {path for path in removed or {} if calls_removed(files, path)}
                whole |= {c for c in changes for pid in hit_parts & set(row.parts) for p in part_paths[pid] if pm._match(c, p)}
                whole |= {f for ref in row.config if ref.startswith("site:") for f in keys.get(ref.partition(":")[2], ()) if f in changed_set}
                mine.update(dict.fromkeys(whole))
    return hits, hit_parts


def flows_of(rows) -> list[str]:
    """命中的行登记的流程（`tests` 里的 `flow:<id>[@宽度]`）：影响清单的「要跑的流程」。"""
    return sorted({ref.partition(":")[2].partition("@")[0] for row in rows for ref in row.tests if ref.startswith("flow:")})


def hits_for(base="auto", files=None, root=ROOT, triggers=None):
    """改动 → 命中的地图行（同 main 的算法：相对 base 的分叉点，接口按函数算；给了 files 就按整个文件算）。"""
    repo = pm.Repo(root)
    product_map = pm.load()
    found = pm.discover(repo)
    keys, _ = pm.discover_config(repo)
    endpoints = pm.discover_endpoints(repo)
    changes, hits = hits_since(product_map, found, keys, endpoints, base, files, root, triggers)
    return product_map, found, keys, endpoints, changes, hits


def hits_since(product_map, found, keys, endpoints, base="auto", files=None, root=ROOT, triggers=None):
    """地图与代码已经扫好，只按 `base` 的分叉点算改动与命中（同一次检查里换一个基线再算，不用重扫）。"""
    changes = files if files is not None else changed(base, root)
    functions, removed = {}, {}
    if files is None:
        fork = merge_base(base, root)
        if fork:
            functions = pm.changed_functions(root, fork, changes)
            removed = {path: names for path in changes if path.endswith(".py") and path.startswith("apps/")
                       and (names := pm.deleted_whitelisted(git_show(fork, path, root), _read(root / path)))}
        else:
            functions = {path: None for path in changes}
    hits, _ = impact_rows(product_map, found, keys, changes, root=root, endpoints=endpoints, functions=functions, removed=removed, triggers=triggers)
    return changes, hits


# ── 任务分支：起点上本来就有的真机缺口单独列，不算本分支的（主会话 12-24）──────────────────────────────
# 判法没有变松：默认（不给 --onto）、GitHub 上、集成分支上一律按 main 全量判；发版预检另看全部真机记录。
# 只管本机任务分支的噪声：集成头等着补真机的那几条，不再让从它开出去的每条任务分支各红一遍。
INTEGRATION = re.compile(r"^(?:origin/)?pearnly/integ-[\w.-]+$")
# 只有等真机的三类能算继承；「要补测试」、未登记、已过期、对照组、记录认不出等一律照红
WAITS_FOR_DEVICE = re.compile(r"^(?:真机不通过|真机没测到|命中要附真机记录)：([^（]+)（")


def onto_start(onto: str, root=ROOT, env=os.environ) -> tuple[str | None, str]:
    """(本分支从集成分支分出来的那个提交, "")；不该用时是 (None, 原因)，照旧全量判。"""
    def git(*args):
        result = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    if env.get("GITHUB_ACTIONS"):
        return None, "GitHub 上的检查一律全量判"
    if not INTEGRATION.match(onto):
        return None, f"{onto} 不是集成分支（pearnly/integ-*）"
    here = git("rev-parse", "--abbrev-ref", "HEAD") or ""
    if INTEGRATION.match(here):
        return None, f"当前就在集成分支 {here} 上"
    ref = ("refs/remotes/" if onto.startswith("origin/") else "refs/heads/") + onto
    start = git("merge-base", ref, "HEAD")
    if not start:
        return None, f"取不到 {onto} 与本分支的分叉点"
    if start == git("rev-parse", "HEAD"):
        return None, f"本分支在 {onto} 上没有自己的提交"
    return start, ""


def errors_at(start: str, main_fork: str, root=ROOT) -> set[str] | None:
    """在起点那个提交上把检查真的重跑一遍，回它报的全部条目；跑不成回 None（按没有继承算）。
    用共享对象库的临时克隆：不动本仓的工作树登记，记录里的提交号照样查得到。"""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "PRODUCT_MAP_"))}
    quiet = {"capture_output": True, "text": True, "env": env}
    with tempfile.TemporaryDirectory(prefix="product-map-") as tmp:
        for command in (["clone", "-q", "--shared", "--no-checkout", str(root), tmp], ["-C", tmp, "checkout", "-q", "--detach", start]):
            if subprocess.run(["git", "-c", "core.quotepath=off", "-c", "core.hooksPath=/dev/null", *command], **quiet).returncode:
                return None
        result = subprocess.run([sys.executable, "scripts/check-product-map.py", "--base", main_fork], cwd=tmp, **quiet)
    if result.returncode not in (0, 1) or "Traceback" in result.stderr:
        return None
    return {line[4:] for line in result.stderr.splitlines() if line.startswith("  - ")}


def split_inherited(errors: list[str], own_hits: dict, at_start: set[str]) -> tuple[list[str], list[str]]:
    """(算本分支的, 继承的)。三条都满足才算继承：只等真机的那三类、本分支没改到这个入口、起点上重跑有一字不差的同一条。"""
    inherited = [error for error in errors if (match := WAITS_FOR_DEVICE.match(error)) and match.group(1) not in own_hits and error in at_start]
    return [error for error in errors if error not in inherited], inherited


def map_flows(base="auto", files=None, root=ROOT) -> list[str]:
    """地图连带出的要跑的流程（入口文件、它调用的接口函数、共用件、读到的配置键）。`run.py --changed` 与它取并集（11-16）。"""
    product_map, *_, hits = hits_for(base, files, root)
    return flows_of([product_map.rows[row_id] for row_id in hits])


def render(product_map, hits, flows, impact, markdown: bool) -> str:
    if not hits:
        return "没有改到地图里的入口。"
    rows = [product_map.rows[row_id] for row_id in hits]
    lines = []
    flow_ids = flows_of(rows)
    entries = sorted({ref.partition(":")[2] for row in rows for ref in row.tests if ref.startswith("impact:")})
    e2e_ids = e2e_of(rows)
    must = [row for row in rows if row.must_verify]
    device = [row for row in rows if row.device_only]
    red = [row for row in rows if not all(pm.tested(v) for v in pm.status(row, flows, impact).values())]
    if markdown:
        lines += [f"命中地图入口 {len(rows)} 个，其中 {len(red)} 个至少一端没有测试（红 / 黄）：", "",
                  "| 入口 | 产品 | 渠道 | 位置 | 电脑 | 手机 | 为什么命中 |", "|---|---|---|---|---|---|---|"]
        for row in rows:
            levels = pm.status(row, flows, impact)
            lines.append(f"| `{row.id}` | {row.product} | {row.channel} | {row.where} | {levels.get('desktop', '—')} | "
                         f"{levels.get('mobile', '—')} | {'；'.join(hits[row.id])} |")
        lines.append("")
        if flow_ids:
            lines.append("要跑的流程：`python3 scripts/flows/run.py " + " ".join(f"--flow {f}" for f in flow_ids) + "`")
        if entries:
            lines.append("要点的共用件入口：" + "、".join(f"`{e}`" for e in entries))
        if e2e_ids:
            lines.append("部署后跑（测试租户登录后 e2e，合入前没有它兜底）：" + "、".join(f"`{e}`" for e in e2e_ids))
        if must:
            lines.append("部署后逐个正式租户核（上线必验）：" + "、".join(f"`{row.id}`" for row in must))
        if device:
            lines.append("")
            lines.append("本批真机单：")
            lines += [f"- `{row.id}`：{row.device}（只能真机：{row.device_only}）" for row in device]
    else:
        for row in rows:
            levels = pm.status(row, flows, impact)
            lines.append(f"  {row.id}  {row.product} · {row.where} · " + " ".join(f"{END_NAMES[e]}{v}" for e, v in levels.items())
                         + f"  ← {'；'.join(hits[row.id])}")
        if flow_ids:
            lines.append("要跑的流程：" + " ".join(flow_ids))
        if e2e_ids:
            lines.append("部署后跑（测试租户登录后 e2e）：" + " ".join(e2e_ids))
        if must:
            lines.append("部署后逐个正式租户核：" + " ".join(row.id for row in must))
    siblings = []
    for row in rows:
        for other in product_map.rows.values():
            if row.group and other.group == row.group and other.id != row.id and other.id not in hits:
                levels = pm.status(other, flows, impact)
                siblings.append((row.id, other, levels))
    if siblings:
        lines.append("")
        lines.append("同组兄弟入口（改了一边，另一边要不要一起改、测试是否一样强）：")
        for row_id, other, levels in siblings:
            shown = " ".join(f"{END_NAMES[e]}{v}" for e, v in levels.items())
            lines.append(f"- {'`' + row_id + '`' if markdown else row_id} 的兄弟 {'`' + other.id + '`' if markdown else other.id}"
                         f"（{other.product}，{other.where}）：{shown}")
    groups = {}
    for row in rows:
        if row.group:
            groups.setdefault(row.group, set())
    for row in product_map.rows.values():
        if row.group in groups:
            groups[row.group].add(row.product)
    gaps = [f"{group}（只有 {'、'.join(sorted(products))}）" for group, products in sorted(groups.items())
            if len(products) < 2 and not any(r.na for r in product_map.rows.values() if r.group == group)]
    if gaps:
        lines.append("")
        lines.append("对照组缺格（同一功能另一个产品没有登记，也没写 na）：" + "、".join(gaps))
    return "\n".join(lines)


def e2e_of(rows) -> list:
    return sorted({ref.partition(":")[2].partition("@")[0] for row in rows for ref in row.tests if ref.startswith("e2e:")})


def suggest(product_map, found) -> str:
    anchors = {row.anchor for row in product_map.rows.values()}
    out = []
    for anchor, item in sorted(found.items()):
        if anchor in anchors or anchor in product_map.not_entries:
            continue
        out.append("\n".join(["[[row]]", f'id = "{pm.CODE.get(item.product, "shared")}.TODO"', f'product = "{item.product}"',
                              f'channel = "{item.channel}"', "ends = [" + ", ".join(f'"{e}"' for e in item.ends) + "]",
                              f'kind = "{item.kind}"', f'anchor = "{anchor}"', f'where = "{item.where}"', "tests = []", ""]))
    return "\n".join(out) or "没有没登记的入口。"


EXPORT_VERSION = 1


def export(product_map: pm.Map) -> dict:
    """部署脚本读的那一份（scripts/production/check-tenant-config.py、check-tenant-entries.py）：只放生产机要用的。"""
    rows = [{"id": row.id, "product": row.product, "products": row.products, "channel": row.channel, "where": row.where,
             "config": row.config, "must_verify": row.must_verify, "probe": row.probe, "device_only": row.device_only,
             "device": row.device}
            for row in product_map.rows.values() if row.must_verify or row.device_only]
    return {"version": EXPORT_VERSION, "config": product_map.config, "ext": product_map.ext,
            "rows": sorted(rows, key=lambda row: row["id"])}


def batch(product_map, hits) -> str:
    """本批命中的上线必验行与真机单（deploy.sh 在回读之后打印）。"""
    rows = [product_map.rows[row_id] for row_id in sorted(hits)]
    must = [row for row in rows if row.must_verify]
    device = [row for row in rows if row.device_only]
    lines = [f"本批改到地图入口 {len(rows)} 个；上线必验 {len(must)} 个（回读已逐个正式租户走过探针），真机单 {len(device)} 项"]
    lines += [f"  上线必验 {row.id}：{row.where}" for row in must]
    lines += [f"  真机 {row.id}：{row.device}（只能真机：{row.device_only}）" for row in device]
    if not device:
        lines.append("  真机单：本批没有只能真机的入口")
    e2e_ids = e2e_of(rows)
    if e2e_ids:
        lines.append(f"  登录后 e2e（部署后对测试租户跑全套，其中本批命中）：{'、'.join(e2e_ids)}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="auto", help="影响清单的基线（默认 PRODUCT_MAP_BASE 或 origin/main 的分叉点）")
    parser.add_argument("--onto", default=os.environ.get("PRODUCT_MAP_ONTO") or "",
                        help="本机任务分支用：从哪个集成分支（pearnly/integ-*）开出来的；它起点上本来就有的真机缺口单独列出、不让这一步红")
    parser.add_argument("--files", nargs="*", help="不看 diff，按这些文件算影响")
    parser.add_argument("--markdown", action="store_true")
    parser.add_argument("--out", help="清单写到这个文件（GITHUB_STEP_SUMMARY 追加）")
    parser.add_argument("--suggest", action="store_true", help="打印没登记的入口的起草行")
    parser.add_argument("--export", metavar="FILE", help="写部署用的导出（只读地图文件，不扫代码、不判闸门）")
    parser.add_argument("--batch", action="store_true", help="只打印 --files 命中的上线必验行与真机单，不判闸门")
    args = parser.parse_args(argv)
    started = time.monotonic()
    if args.export:
        product_map = pm.load()
        if product_map.errors:
            for error in product_map.errors:
                print("  - " + error, file=sys.stderr)
            return 1
        Path(args.export).write_text(json.dumps(export(product_map), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 0
    repo = pm.Repo(ROOT)
    if args.suggest:
        print(suggest(pm.load(), pm.discover(repo)))
        return 0
    triggers = {}
    product_map, found, keys, endpoints, changes, hits = hits_for(args.base, args.files, triggers=triggers)
    _, families = pm.discover_config(repo)
    flows, impact, parts = pm.test_sources(ROOT)
    if args.batch:
        print(batch(product_map, hits))
        return 0
    errors = check(product_map, repo, found, keys, families, flows, impact, parts, endpoints)
    errors += pm.validate_e2e(pm.e2e_scenarios())
    errors += check_siblings(sibling_gaps(product_map, flows, impact), sibling_baseline())
    errors += check_cc(product_map, cc_baseline())
    commits = TestedCommits(triggers, merge_base(args.base))
    entries, unread = all_records()
    errors += unread + enforce_hits(product_map, hits, flows, impact, changes, commits=commits)
    report = render(product_map, hits, flows, impact, args.markdown)
    report += ("\n" + reminders if (reminders := record_reminders(product_map, hits, entries, commits, args.markdown)) else "")
    print(report)
    if args.out:
        mode = "a" if args.out == os.environ.get("GITHUB_STEP_SUMMARY") else "w"
        with open(args.out, mode, encoding="utf-8") as handle:
            handle.write("## 产品地图影响清单\n\n" + report + "\n")
    elapsed = time.monotonic() - started
    if errors and args.onto and args.files is None:
        start, reason = onto_start(args.onto)
        at_start = None
        if start:
            at_start = errors_at(start, merge_base(args.base) or args.base)
            reason = "" if at_start is not None else f"起点 {start[:9]} 上重跑检查没跑成"
        if at_start is None:
            print(f"\n--onto {args.onto} 不生效（{reason}），按全量判。", file=sys.stderr)
        else:
            _, own_hits = hits_since(product_map, found, keys, endpoints, start)
            errors, inherited = split_inherited(errors, own_hits, at_start)
            print(f"\n继承自 {args.onto}（起点 {start[:9]}）{len(inherited)} 条、本分支新增 {len(errors)} 条。"
                  "继承的：本分支没改到这个入口，起点上重跑检查也有一字不差的同一条；集成分支上、GitHub 上、进 main 照样拦：", file=sys.stderr)
            for error in inherited:
                print("  - [继承] " + error, file=sys.stderr)
    if errors:
        print(f"\n地图与代码对不上（共 {len(errors)} 处）：", file=sys.stderr)
        for error in errors:
            print("  - " + error, file=sys.stderr)
        return 1
    print(f"\n地图与代码一致：{len(product_map.rows)} 行、{len(found)} 个发现到的锚点、"
          f"没有测试的存量 {len(product_map.baseline)} 条（{elapsed:.2f} 秒）。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
