"""在某个产品网页容器的 sites 目录里，对这个产品的全部站点跑一遍站外表面对照 / 同步 / 回退。

    python -m pearnly_core.line_surfaces check   --product dms        只读对照（演练、部署后回读）
    python -m pearnly_core.line_surfaces sync    --product dms        有漂移才发布，发布后回读（部署）
    python -m pearnly_core.line_surfaces restore --product dms --site ris.pearnly.com --surface rich_menu --before '<JSON>'
    python -m pearnly_core.line_surfaces prune   --product erp [--apply]   旧富菜单清理：默认只读演练（``prune`` 模块文件头）

输出：每站一行 ``SITE <JSON>``，发布前 ``PLAN`` / ``BEFORE <JSON>``（BEFORE 可原样交回 restore），最后 ``SUMMARY <JSON>``。
站点顺序：测试租户（test 开头）在前、正式租户在后。sync 时**测试租户**出错就停（它是正式租户之前的真实演练：代码或图有问题
在这里拦住），后面的站点列进 ``SUMMARY.not_run``、一个都不动；测试租户都过了之后，其余站点（正式、演示）**逐站独立**——
某站出错（LINE 偶发 5xx 已在 ``rich_menu.call`` 里重试过）只记进 ``failed``，接着跑下一站（12-02：一个演示频道 500 挡住了
后面 5 家正式租户）。出错的站点没切换配置（发布只在整组菜单建好后才切），用户看到的仍是完整旧菜单；``ROLLBACK`` 行给出
已发布站点的回退命令。check 照常逐站全跑。
sync 末尾（用户 12-03 定）：全部站点走完后按频道自动删本产品以前建的、没在用的旧套（``prune_channels``；测试租户的频道先删，
同步没走完的站点所在频道不删），每个频道一行 ``PRUNE``（删前 / 删后套数、正在用几套、删了几套）。
退出码：0 全部一致（跳过的照列）；1 有站点出错、发布后仍不一致，或 check 发现漂移；2 用法错。
"""
import argparse
import json
import os
import sys

import frappe

from pearnly_core import line_surfaces


def _rehearsal(site) -> bool:
    return site.startswith("test")


def _sites(only):
    """测试租户（test 开头）排在正式租户前面：同步时 testcowork 的发布就是 erpcowork 之前的真实演练。"""
    names = [site for site in os.listdir(".")
             if os.path.isfile(os.path.join(site, "site_config.json")) and (not only or site in only)]
    yield from sorted(names, key=lambda site: (not _rehearsal(site), site))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pearnly_core.line_surfaces")
    parser.add_argument("mode", choices=("check", "sync", "restore", "prune"))
    parser.add_argument("--product", required=True, choices=("erp", "cowork", "dms"))
    parser.add_argument("--site", action="append", default=[])
    parser.add_argument("--surface", default="")
    parser.add_argument("--before", default="")
    parser.add_argument("--apply", action="store_true", help="prune: really delete (default is a read-only rehearsal)")
    args = parser.parse_args(argv)
    if args.mode == "restore" and not (len(args.site) == 1 and args.surface and args.before):
        parser.error("restore needs one --site, --surface and --before")

    if args.mode == "prune":
        return _prune(args)
    if args.apply:
        parser.error("--apply only goes with prune")
    summary = {"product": args.product, "mode": args.mode, "ok": [], "drift": [], "published": [],
               "skipped": {}, "failed": {}, "changes": {}, "not_run": []}
    sites = list(_sites(args.site))
    for index, site in enumerate(sites):
        if args.mode == "sync" and any(_rehearsal(failed) for failed in summary["failed"]):
            # 测试租户（演练）发布或回读不过就停：后面的站点（正式租户排在测试租户后面）一个都不动
            summary["not_run"] = sites[index:]
            break
        try:
            frappe.init(site=site, sites_path=".")
            frappe.connect()
        except Exception as exc:
            summary["failed"][site] = "connect: " + repr(exc)[:200]
            continue
        try:
            if frappe.conf.get("pearnly_product") != args.product:
                continue
            if args.mode == "restore":
                rows = {args.surface: line_surfaces.restore_site(args.product, args.surface, json.loads(args.before))}
            elif args.mode == "sync":
                rows = line_surfaces.sync_site(args.product, emit=lambda text: print(text, flush=True))  # loop-query: 逐站——每个站点是自己的库，只能 init 进去查本站
            else:
                rows = line_surfaces.check_site(args.product)
            print("SITE " + json.dumps({"site": site, "surfaces": rows}, ensure_ascii=False, sort_keys=True), flush=True)
            for surface, row in rows.items():
                label = f"{site} {surface}"
                if row.get("changes"):
                    summary["changes"][label] = row["changes"]
                if "skip" in row:
                    summary["skipped"][label] = row["skip"]
                elif args.mode == "restore" or row.get("ok"):
                    summary["ok"].append(label)
                    if row.get("published"):
                        summary["published"].append(label)
                else:
                    summary["drift"].append(label)
            if not rows:
                # 三个产品都声明了富菜单：一条都没有说明声明丢了（hooks 改坏 / 被删），不能当跳过让回读静默通过
                summary["failed"][site] = f"no {line_surfaces.HOOK} declared for {args.product}"
        except Exception as exc:
            frappe.db.rollback()
            summary["failed"][site] = repr(exc)[:400]
            if args.mode == "sync":
                print(f"ROLLBACK {site}: python -m pearnly_core.line_surfaces restore --product {args.product} --site {site} "
                      "--surface <surface> --before '<config of this site's BEFORE line above>'"
                      " (no BEFORE line for this site = nothing was published there)", flush=True)
        finally:
            frappe.destroy()
    if args.mode == "sync":
        # 用户 12-03：每次发布（含这次没漂移的站点）回读一致之后，自动删掉本产品在这个频道里以前建的、没在用的旧套；
        # 同步没走完的站点所在的频道不删。删除的失败 / 删后回读不一致算本次同步失败（部署停在 surfaces，可 --resume）。
        blocked = set(summary["failed"]) | set(summary["not_run"]) | {label.split()[0] for label in summary["drift"]}
        # 这次真发布了菜单的站点：它们所在的频道配额已用掉一部分，只删 PER_RUN；其余频道删 PER_IDLE
        published = {label.split()[0] for label in summary["published"]}
        pruned = prune_channels(args.product, apply=True, only_sites=args.site, blocked=blocked, published=published)
        summary["pruned"] = {key: pruned[key] for key in ("channels", "deleted", "skipped", "unreadable")}
        for label, why in pruned["failed"].items():
            summary["failed"]["prune " + label] = why if isinstance(why, str) else f"{len(why)} deletes failed"
        summary["drift"] += [f"{site} after prune" for site in pruned["drift"]]
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
    return 1 if summary["failed"] or summary["drift"] else 0


def _in_site(site, work):
    """在 ``site`` 里跑 ``work()``；不是这个产品的站点返回 None。"""
    frappe.init(site=site, sites_path=".")
    try:
        frappe.connect()
        return work()
    finally:
        frappe.destroy()


def _prune(args) -> int:
    """``prune`` 子命令：默认只读演练，``--apply`` 才删。"""
    summary = prune_channels(args.product, apply=args.apply, only_sites=args.site)
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
    return 1 if summary["failed"] or summary["drift"] or summary["skipped"] or summary["unreadable"] else 0


def prune_channels(product, *, apply, only_sites=(), blocked=(), published=(), emit=None) -> dict:
    """按频道清旧套（``prune`` 子命令与部署 ``sync`` 末尾共用；规则见 ``prune`` 模块文件头）。

    ``blocked``：这次同步没走完的站点（失败 / 没跑 / 回读不一致），它们所在的频道一套都不删。
    ``published``：这次同步真发布了菜单的站点，它们所在的频道最多删 ``prune.PER_RUN`` 套，其余频道 ``prune.PER_IDLE``（限流见 ``prune``）。
    测试租户所在的频道先删（演练）；演练频道里任何一处删除失败或删后回读不一致，正式租户的频道一个都不动。
    每个频道打一行 ``PRUNE``：删除前后的套数、正在用的套数、删了几套、失败几套。
    """
    from pearnly_core import line
    from pearnly_core.line_surfaces import prune

    emit = emit or (lambda text: print(text, flush=True))

    def facts():
        if frappe.conf.get("pearnly_product") != product:
            return None
        module, = line_surfaces.declared(product)
        if not line.can_send():
            return None  # 没有频道凭据：这个站点不管任何频道（没发布过、缺 LIFF 的照样算进它频道的保留集合）
        return prune.site_facts(product, module)

    # 保留集合要看同频道的全部站点，所以总是读全部站点；only_sites 只限定清理哪些站点所在的频道
    found = {}
    for site in _sites([]):
        try:
            row = _in_site(site, facts)  # loop-query: 逐站——每个站点是自己的库与自己的频道令牌
        except Exception as exc:
            row = {"error": repr(exc)[:200]}
        if row is not None:
            found[site] = row
    plans = prune.plan(product, found)
    if only_sites:
        plans = {channel: row for channel, row in plans.items() if set(row["sites"]) & set(only_sites)}
    summary = {"product": product, "apply": apply, "unreadable": sorted(site for site, row in found.items() if "error" in row),
               "channels": {}, "deleted": 0, "failed": {}, "drift": [], "skipped": {}}
    rehearsal_failed = False
    # 测试租户的频道排前面（演练），正式租户的在后
    ordered = sorted(plans.items(), key=lambda item: (not any(_rehearsal(s) for s in item[1]["sites"]), item[0]))
    for channel, row in ordered:
        label = channel[:10]
        rehearsal = any(_rehearsal(s) for s in row["sites"])
        stuck = sorted(set(row["sites"]) & set(blocked))
        skip = row["skip"] or (f"sync did not finish on {stuck}" if stuck else "") \
            or ("" if rehearsal or not rehearsal_failed else "the test tenants' cleanup did not pass")
        line_row = {"channel": label, "sites": row["sites"], "before": row["total"], "in_use": row["in_use"],
                    "deletable": len(row["deletable"]), "apply": apply, "skip": skip}
        if not apply:
            line_row["names"] = [name for _, name in row["deletable"]]
        if skip:
            summary["skipped"][label] = skip
        elif apply and row["deletable"]:
            # 上限保护：一次删的不能超过「总数 − 正在用的」；正在用的一套都没有也停（多半是读漏了，删下去就是全删）
            # 当前配置引用的编号有不在列表里的：列表读漏了，照它删不安全
            if row["in_use"] == 0 or row["missing_current"] or len(row["deletable"]) > row["total"] - row["in_use"]:
                summary["failed"][label] = (f"guard: {len(row['deletable'])} to delete, {row['total']} total, "
                                            f"{row['in_use']} in use, {len(row['missing_current'])} referenced but not listed")
                rehearsal_failed |= rehearsal
                line_row["guard"] = summary["failed"][label]
                summary["channels"][label] = line_row
                emit("PRUNE " + json.dumps(line_row, ensure_ascii=False, sort_keys=True))
                continue
            try:
                ids = [menu_id for menu_id, _ in row["deletable"]]
                limit = prune.PER_RUN if set(row["sites"]) & set(published) else prune.PER_IDLE
                line_row["limit"] = limit
                done = _in_site(row["sites"][0],
                                lambda: prune.delete_unused(product, line_surfaces.declared(product)[0], ids, limit=limit))
                line_row["after"] = _in_site(row["sites"][0], lambda: prune.count(product))
                # left：这次没删、留给下次部署的（每次限额，或碰到 LINE 429 停下）
                line_row.update(deleted=done["deleted"], failed=len(done["failed"]),
                                left=len(row["deletable"]) - done["deleted"] - len(done["failed"]),
                                rate_limited=done.get("rate_limited", False))
                summary["deleted"] += done["deleted"]
                if done["failed"]:
                    summary["failed"][label] = done["failed"]
                    rehearsal_failed |= rehearsal
                if done.get("lock_error"):
                    line_row["lock_error"] = done["lock_error"]
                for site in row["sites"]:
                    # 删完逐站回读：现在该挂的每一套都还在
                    state = _in_site(site, lambda: line_surfaces.declared(product)[0].drift())  # loop-query: 同上，逐站
                    if not line_surfaces.clean(state):
                        summary["drift"].append(site)
                        rehearsal_failed |= rehearsal
            except Exception as exc:
                # 连不上站点、回读报错：记成这个频道失败，别的频道照常（演练频道失败则正式的不动）
                summary["failed"][label] = repr(exc)[:200]
                line_row["error"] = summary["failed"][label]
                rehearsal_failed |= rehearsal
        summary["channels"][label] = line_row
        emit("PRUNE " + json.dumps(line_row, ensure_ascii=False, sort_keys=True))
    return summary


if __name__ == "__main__":
    sys.exit(main())
