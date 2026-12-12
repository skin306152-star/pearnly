"""旧富菜单清理（多产品共用；方案见 12-01「LINE 富菜单旧套清理」，12-03 窗口 7 施工）。

富菜单按内容散列命名、发布只建不删：ERP 每次改图每个频道 +60 套，LINE 每个频道上限 1000 套（12-03 读数：ERP 各频道
177–210 套，正在用的 60 套）。**用户 12-03 定：每次部署发布并回读一致之后自动删掉旧套，三个产品共用这一处，进部署流程，
以后不再每次问用户**（主会话转达，复述后用户回「对，按这个做」）。所以部署 ``sync`` 末尾自动跑（``__main__.prune_channels``），
测试租户的频道先删、过了才删正式租户的；也可以单独跑：

    python -m pearnly_core.line_surfaces prune --product erp            只读演练：逐频道列出共几套 / 正在用几套 / 可删几套 + 名字
    python -m pearnly_core.line_surfaces prune --product erp --apply    真删，删完逐站回读 drift() 必须仍一致

上限保护：一个频道一次要删的超过「总数 − 正在用的」，或正在用的一套都读不到，就停下报错、这个频道不删。
LINE 配额（每频道每小时建 + 删合计 100 次）：一次部署每个频道最多删 ``PER_RUN`` 套，碰到 429 就停，积压分几次部署删完。

只删同时满足的：① 名字是本产品前缀（``pearnly-<产品>-``）——LINE 控制台手建的、别的产品的一律不碰；② 不在保留集合里。
保留集合**按频道汇总**（两个站点可能共用一个 LINE 频道，例如 testalpha 与 testerp）：该频道所有站点的当前配置与上一版配置
（``PREVIOUS``，``rich_menu.save`` 写）∪ 官方号默认菜单 ∪ 这些站点全部有效绑定用户身上挂着的个人菜单。
任何一项读不出（站点连不上、读配置 / 列表 / 默认菜单 / 某人的菜单失败）→ 该频道整体跳过、一套都不删。
删除逐套 ``DELETE richmenu/{id}``，失败只记数不中断。
"""
from urllib.parse import quote

import frappe

from pearnly_core.line_surfaces import rich_menu


def prefix(product: str) -> str:
    return f"pearnly-{product}-"


def site_facts(product: str, module) -> dict:
    """当前站点（已 init / connect）的一份：频道、它要保留的编号、频道上本产品前缀的菜单。读不全抛错（调用方让整个频道跳过）。"""
    from pearnly_core import line_surfaces

    channel = rich_menu.call("GET", "info").get("userId")
    if not channel:
        raise RuntimeError("LINE bot info has no userId")
    keep = set()
    for key in (module.CONFIG, module.PREVIOUS):
        keep.update(value for value in (frappe.conf.get(key) or {}).values() if value)
    current = {value for value in (frappe.conf.get(module.CONFIG) or {}).values() if value}
    default = (rich_menu.call("GET", "user/all/richmenu", missing_ok=True) or {}).get("richMenuId")
    if default:
        keep.add(default)
    # 有效绑定的人身上挂着的（LINE 说 ID 无效的跳过：那人看不到任何菜单）；别的读失败直接抛
    keep.update(line_surfaces._mounts(module, set()).values())
    menus = {item["richMenuId"]: item["name"] for item in rich_menu.call("GET", "richmenu/list").get("richmenus", [])
             if str(item.get("name") or "").startswith(prefix(product))}
    # current：本站配置当前引用的编号（上限保护用：它们必须都在频道列表里，否则列表读漏了）；
    # published：开户还没发布过的站点（正在 set_line 也可能是这样）所在的频道不删，免得删掉它刚建、还没记进配置的菜单
    return {"channel": channel, "keep": keep, "menus": menus, "current": current, "published": bool(current)}


def plan(product: str, facts: dict) -> dict:
    """``facts``：{站点: site_facts 的结果，或 {"error": 原因}}。按频道汇总，返回 {频道: 计划}；站点读不全的频道整体跳过。

    读不出频道的站点（连不上 / 报错）不知道属于哪个频道，所以只要有这样的站点，**全部频道**都跳过——
    宁可这次一套不删，也不删掉可能是它正在用的菜单。
    """
    broken = sorted(site for site, row in facts.items() if "error" in row)
    channels = {}
    for site, row in sorted(facts.items()):
        if "error" in row:
            continue
        group = channels.setdefault(row["channel"], {"sites": [], "keep": set(), "menus": {}, "current": set(),
                                                     "unpublished": []})
        group["sites"].append(site)
        group["keep"] |= row["keep"]
        group["menus"].update(row["menus"])
        group["current"] |= row.get("current", set())
        if not row.get("published", True):
            group["unpublished"].append(site)
    out = {}
    for channel, group in channels.items():
        deletable = sorted((menu_id, name) for menu_id, name in group["menus"].items() if menu_id not in group["keep"])
        in_use = sum(1 for menu_id in group["menus"] if menu_id in group["keep"])
        skip = (f"unreadable sites: {broken}" if broken else "") \
            or (f"not published yet: {group['unpublished']}" if group["unpublished"] else "")
        out[channel] = {"sites": group["sites"], "total": len(group["menus"]), "in_use": in_use,
                        "kept": len(group["menus"]) - len(deletable), "deletable": deletable, "skip": skip,
                        # 当前配置引用、却不在频道列表里的编号：列表读漏了（或配置指着已删的），不能照这份列表删
                        "missing_current": sorted(group["current"] - set(group["menus"]))}
    return out


def count(product: str) -> int:
    """当前站点频道上本产品前缀的菜单还有几套（删完回读写进 PRUNE 行）。"""
    return sum(1 for item in rich_menu.call("GET", "richmenu/list").get("richmenus", [])
               if str(item.get("name") or "").startswith(prefix(product)))


def _lock(product: str):
    """与这个产品的 ``publish()`` 同一把锁（``pearnly:<产品>:publish-menu``）：发布正在建菜单、还没把编号记进配置时不删。"""
    from pearnly_core.execution import state

    store = state.store()
    return store.lock(store.make_key(f"pearnly:{product}:publish-menu"), timeout=900, blocking_timeout=120)


# 一次部署每个频道最多删几套。LINE 限流（Messaging API reference「Rate limits」，12-12 核对）：建富菜单、删富菜单各是每频道每小时
# 100 次，超了回 429（12-03 窗口 5 实测一口气删 149 套，过了 100 套就 429；12-03 按「建删合算」保守处理）。
# - 这次部署在这个频道**发布了**（可能刚建了 60 套，ERP 一版）：最多删 ``PER_RUN``，给发布留出余量；
# - 这次**没有发布**（配额没动）：最多删 ``PER_IDLE``，在 100 次以内留 10 次余量。12-05、12-10 两次部署 ERP 都没发布却仍只删 35，
#   7 个正式频道的积压要四次部署才删完（12-10 走查 O8）。
# 碰到 429 照旧停下、不算失败，剩下的留给下次。
PER_RUN = 35
PER_IDLE = 90


def delete_unused(product: str, module, menu_ids, limit=PER_RUN) -> dict:
    """拿着发布锁、按此刻重新读的保留集合再筛一遍，然后删前 ``limit`` 套（计划与真删之间若有发布切了配置，新引用的不会被删）。"""
    result = None
    try:
        with _lock(product):
            keep = site_facts(product, module)["keep"]
            result = delete([menu_id for menu_id in menu_ids if menu_id not in keep][:limit])
    except Exception as exc:
        # 删完了、只是释放锁出错（12-03 窗口 5：LockNotOwnedError，汇总因此写成删了 0 套、实际删了 129 套）：如实报删了几套，并记下锁的问题
        if result is None:
            raise
        result["lock_error"] = repr(exc)[:160]
    return result


def delete(menu_ids) -> dict:
    """在当前站点（频道里任一站点）逐套删；LINE 回 429（这一小时的配额用完）就停，剩下的留给下次，不算失败；别的失败只记数不中断。"""
    done, failed, limited = 0, {}, False
    for menu_id in menu_ids:
        try:
            rich_menu.call("DELETE", "richmenu/" + quote(menu_id, safe=""), missing_ok=True, patient=False)
            done += 1
        except rich_menu.RichMenuError as exc:
            if exc.status == 429:
                limited = True
                break
            failed[menu_id] = repr(exc)[:160]
        except Exception as exc:
            failed[menu_id] = repr(exc)[:160]
    return {"deleted": done, "failed": failed, "rate_limited": limited}
