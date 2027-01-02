#!/usr/bin/env python3
"""出「性能与量大」的入口清单与十张待跑表（清单从代码生成，结果从结果文件并进来，可以反复生成）。

    python3 scripts/scale/report.py --out <目录>            # 重新生成；目录里已有的 结果.tsv 原样保留并填进表
    python3 scripts/scale/report.py --out <目录> --strict   # 还有没跑过的格就失败（一类盘点完时用）

跑的人只往 `结果.tsv` 末尾加行，不改生成的表。一格一行，制表符分开：
入口、档（小 / 中 / 大）、结果（通过 / 不通过 / 没跑到）、秒数、原因或说明、提交号、日期。
同一格以最后一行为准。「通过 / 不通过」必须有秒数——读代码得出的不许写通过。「没跑到」必须写原因，而且要有着落：还要跑的写
``去处：`` 哪一类、哪个窗口、什么时候；照设计不会有这一格的（超过产品上限当场拒）写 ``不用跑：`` 为什么。

生成的表每次整份重写。要手写进某一类表里的话（指到这一类的缺陷等），写在同目录 ``补充-<两位类号>.md``，每次出表接在表后面。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entries as scale  # noqa: E402

TIERS = ("小", "中", "大")
RESULTS = "结果.tsv"
HEADER = "入口\t档\t结果\t秒数\t原因或说明\t提交号\t日期\n"
WAITING = "没跑到（待跑）"
SETTLED = ("去处：", "不用跑：")
HINTS = (("loop-query", "循环查库"), ("unbounded", "没上限取数"), ("parse", "解析表格"), ("job", "排后台"), ("export-shared", "走共用导出"),
         ("job-no-id", "任务没名字"), ("job-no-timeout", "任务没写时限"), ("upload", "收上传"))


def read_results(path: Path) -> tuple[dict, list[str]]:
    """``{(入口, 档): (结果, 秒数, 说明, 提交号, 日期)}`` 与写得不对的行。"""
    done, wrong = {}, []
    if not path.exists():
        return done, wrong
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line + "\n" == HEADER:
            continue
        cells = [c.strip() for c in line.split("\t")] + [""] * 7
        entry, tier, result, seconds, note, commit, day = cells[:7]
        if tier not in TIERS or result not in ("通过", "不通过", "没跑到"):
            wrong.append(f"{path.name} 第 {number} 行：档只有小 / 中 / 大，结果只有 通过 / 不通过 / 没跑到")
        elif result == "没跑到" and not any(mark in note for mark in SETTLED):
            wrong.append(f"{path.name} 第 {number} 行：没跑到要写原因，并写「去处：」（哪一类、哪个窗口、什么时候）或「不用跑：」")
        elif result != "没跑到" and not (_number(seconds) and commit):
            wrong.append(f"{path.name} 第 {number} 行：{result} 要有秒数和提交号")
        else:
            done[(entry, tier)] = (result, seconds, note, commit, day)
    return done, wrong


def _number(text: str) -> bool:
    try:
        return float(text) >= 0
    except ValueError:
        return False


def cell(done: dict, entry: str, tier: str) -> str:
    found = done.get((entry, tier))
    if not found:
        return WAITING
    result, seconds, note, _, _ = found
    return f"没跑到（{note}）" if result == "没跑到" else f"{result}：{seconds} 秒" + (f"（{note}）" if note else "")


def hints(entry) -> str:
    """读代码看到的线索，离入口越近越靠前；只供排先后。"""
    near = [name for mark, name in HINTS if entry.marks.get(mark, 99) <= scale.NEAR]
    if "paged" in entry.marks:
        near.append("收分页参数")
    return "、".join(near) or "—"


def weight(entry) -> tuple:
    marks = entry.marks
    risky = 3 * (marks.get("parse", 99) <= 3 and "job" not in marks) + 2 * (marks.get("loop-query", 99) <= scale.NEAR) \
        + 2 * (marks.get("unbounded", 99) <= scale.NEAR and "paged" not in marks)
    return -risky, entry.kind, entry.id


def escape(text: str) -> str:
    return text.replace("|", "／").replace("\n", " ")


def hours(klass: dict, count: int) -> float:
    return klass["prepare_hours"] + count * klass["minutes"] / 60


def table(klass: dict, members: list, done: dict, commit: str) -> str:
    sizes = " / ".join(f"{size:,}" for size in klass["sizes"])
    budget = klass["budget"]
    kinds = "、".join(f"{kind} {n}" for kind, n in Counter(e.kind for e in members).most_common())
    lines = [f"# 第 {klass['id']} 类　{klass['name']}", "",
             f"- 入口 {len(members)} 个（{kinds}），清单取自 `{commit}`。",
             f"- 三档（小 / 中 / 大）：{sizes}，单位：{klass['unit']}。在哪跑：{klass['how']}。",
             f"- 建议第 {klass['order']} 个做：{klass['order_why']}。",
             f"- 预计机器时间约 {hours(klass, len(members)):.0f} 小时（估的：备数据 {klass['prepare_hours']} 小时，每个入口三档约 {klass['minutes']} 分钟，一条线跑）。",
             f"- 预算{'草案' if budget['state'] == 'draft' else ''}：{budget['case']}，{budget['size']:,} {klass['unit'].split(' /')[0]}不超过 {budget['seconds']} 秒。",
             f"- 「线索」是读代码得出的，只用来排先后（越可能慢的越靠前），不是结论。结果写进 `结果.tsv`、手写的话写进 `补充-{klass['id']:02d}.md` 再重新生成，不手改本表。", "",
             "| # | 入口 | 产品 | 谁在用 | 是什么 | 线索 | 小 | 中 | 大 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for number, entry in enumerate(sorted(members, key=weight), 1):
        place = entry.file + (f":{entry.line}" if entry.line else "")
        lines.append(f"| {number} | `{escape(entry.id)}`<br>{place} | {entry.product} | {entry.channel} | {escape(entry.where)} | {hints(entry)} | "
                     + " | ".join(escape(cell(done, entry.id, tier)) for tier in TIERS) + " |")
    return "\n".join(lines) + "\n"


def overview(found: list, config: dict, done: dict, commit: str) -> str:
    lines = ["# 全站入口总览（性能与量大）", "", f"清单取自 `{commit}`，由 `scripts/scale/report.py` 生成。入口共 {len(found)} 个，十类加单列合计等于总数。", "",
             "| 建议先后 | 类 | 入口 | 已跑格 / 总格 | 没通过 | 在哪跑 | 预计机器小时 | 为什么这个先后 |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    total = 0.0
    for klass in sorted(config["class"], key=lambda c: (c["order"], c["id"])):
        ids = [e.id for e in found if e.klass == klass["id"]]
        cells = [done.get((i, t)) for i in ids for t in TIERS]
        total += hours(klass, len(ids))
        lines.append(f"| {klass['order']} | {klass['id']} {klass['name']} | {len(ids)} | {sum(1 for c in cells if c and c[0] != '没跑到')} / {len(cells)} | "
                     f"{sum(1 for c in cells if c and c[0] == '不通过')} | {klass['how']} | {hours(klass, len(ids)):.0f} | {klass['order_why']} |")
    alone = [e for e in found if not e.klass]
    lines += [f"| — | 单列（不属于十类） | {len(alone)} | — | — | — | — | 见 `单列.md` |", "",
              f"机器时间合计约 {total:.0f} 小时，是按「每个入口三档几分钟」估的、单线跑；没有实测依据，跑完第一类后按实数改 `classes.toml`。", "",
              "## 按产品", "", "| 产品 | 入口 |", "| --- | --- |"]
    lines += [f"| {name} | {n} |" for name, n in Counter(e.product for e in found).most_common()]
    return "\n".join(lines) + "\n"


def write(out: Path, found: list, config: dict, commit: str) -> tuple[int, list[str]]:
    """写全部文件，回（还没跑的格数，结果文件里的问题）。"""
    out.mkdir(parents=True, exist_ok=True)
    done, wrong = read_results(out / RESULTS)
    known = {e.id for e in found}
    wrong += [f"{RESULTS}：清单里没有这个入口了 {name}" for name in sorted({key[0] for key in done} - known)]
    if not (out / RESULTS).exists():
        (out / RESULTS).write_text(HEADER, encoding="utf-8")
    rows = ["类\t归类理由\t入口\t来源\t产品\t谁在用\t文件\t行\t是什么\t线索\t调用方"]
    rows += ["\t".join([str(e.klass or "单列"), e.rule, e.id, e.kind, e.product, e.channel, e.file, str(e.line or ""), e.where.replace("\t", " "),
                        hints(e), " ".join(e.callers)]) for e in found]
    (out / "入口清单.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (out / "总览.md").write_text(overview(found, config, done, commit), encoding="utf-8")
    for klass in config["class"]:
        short = klass["name"].split("（")[0].replace(" ", "")
        extra = out / f"补充-{klass['id']:02d}.md"
        text = table(klass, [e for e in found if e.klass == klass["id"]], done, commit)
        if extra.exists():
            text += "\n" + extra.read_text(encoding="utf-8").strip() + "\n"
        (out / f"待跑表-{klass['id']:02d}-{short}.md").write_text(text, encoding="utf-8")
    alone = ["# 单列：不属于十类的入口", "", "| 入口 | 为什么单列 | 是什么 |", "| --- | --- | --- |"]
    alone += [f"| `{e.id}` | {e.rule or '**没归类**'} | {escape(e.where)} |" for e in found if not e.klass]
    (out / "单列.md").write_text("\n".join(alone) + "\n", encoding="utf-8")
    left = sum(1 for e in found if e.klass for tier in TIERS if (e.id, tier) not in done)
    return left, wrong


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    commit = subprocess.run(["git", "-c", "core.quotepath=off", "describe", "--always", "--dirty", "--abbrev=10", "--exclude=*"], cwd=scale.ROOT, capture_output=True,
                            text=True, check=True).stdout.strip()
    found, _ = scale.collect()
    left, wrong = write(args.out, found, scale.rules(), commit)
    print("\n".join(wrong))
    print(f"入口 {len(found)} 个，还没跑的格 {left} 个，写在 {args.out}")
    return 1 if wrong or (args.strict and left) else 0


if __name__ == "__main__":
    sys.exit(main())
