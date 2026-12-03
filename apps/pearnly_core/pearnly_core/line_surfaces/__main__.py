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
    from pearnly_core.line_surfaces import prune

    from pearnly_core import line

    def facts():
        if frappe.conf.get("pearnly_product") != args.product:
            return None
        module, = line_surfaces.declared(args.product)
        if not line.can_send():
            return None  # 没有频道凭据：这个站点不管任何频道（没发布过、缺 LIFF 的照样算进它频道的保留集合）
        return prune.site_facts(args.product, module)

    # 保留集合要看同频道的全部站点，所以总是读全部站点；--site 只限定清理哪些站点所在的频道
    found, sites = {}, list(_sites([]))
    for site in sites:
        try:
            row = _in_site(site, facts)  # loop-query: 逐站——每个站点是自己的库与自己的频道令牌
        except Exception as exc:
            row = {"error": repr(exc)[:200]}
        if row is not None:
            found[site] = row
    plans = prune.plan(args.product, found)
    if args.site:
        plans = {channel: row for channel, row in plans.items() if set(row["sites"]) & set(args.site)}
    summary = {"product": args.product, "mode": "prune", "apply": args.apply, "unreadable": sorted(
        site for site, row in found.items() if "error" in row), "channels": {}, "deleted": 0, "failed": {}, "drift": []}
    for channel, row in sorted(plans.items()):
        print("CHANNEL " + json.dumps({"channel": channel[:10], **row, "deletable": [name for _, name in row["deletable"]]},
                                      ensure_ascii=False, sort_keys=True), flush=True)
        summary["channels"][channel[:10]] = {"sites": row["sites"], "total": row["total"], "kept": row["kept"],
                                             "deletable": len(row["deletable"]), "skip": row["skip"]}
        if not args.apply or row["skip"] or not row["deletable"]:
            continue
        done = _in_site(row["sites"][0], lambda: prune.delete([menu_id for menu_id, _ in row["deletable"]]))
        summary["deleted"] += done["deleted"]
        summary["failed"].update(done["failed"])
        for site in row["sites"]:
            # 删完逐站回读：现在该挂的每一套都还在
            state = _in_site(site, lambda: line_surfaces.declared(args.product)[0].drift())  # loop-query: 同上，逐站
            if not line_surfaces.clean(state):
                summary["drift"].append(site)
    print("SUMMARY " + json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)
    skipped = any(row["skip"] for row in plans.values()) or summary["unreadable"]
    return 1 if summary["failed"] or summary["drift"] or skipped else 0


if __name__ == "__main__":
    sys.exit(main())
