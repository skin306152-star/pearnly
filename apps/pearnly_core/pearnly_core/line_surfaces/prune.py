"""旧富菜单清理（多产品共用；方案见 12-01「LINE 富菜单旧套清理」，12-03 窗口 7 施工）。

富菜单按内容散列命名、发布只建不删：ERP 每次改图每个频道 +60 套，LINE 每个频道上限 1000 套。所以单独一个命令清理，
**不进部署自动流程**，由主会话在部署回读通过后手动跑：

    python -m pearnly_core.line_surfaces prune --product erp            只读演练：逐频道列出共几套 / 保留几套 / 可删几套 + 名字
    python -m pearnly_core.line_surfaces prune --product erp --apply    真删，删完逐站回读 drift() 必须仍一致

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
    default = (rich_menu.call("GET", "user/all/richmenu", missing_ok=True) or {}).get("richMenuId")
    if default:
        keep.add(default)
    # 有效绑定的人身上挂着的（LINE 说 ID 无效的跳过：那人看不到任何菜单）；别的读失败直接抛
    keep.update(line_surfaces._mounts(module, set()).values())
    menus = {item["richMenuId"]: item["name"] for item in rich_menu.call("GET", "richmenu/list").get("richmenus", [])
             if str(item.get("name") or "").startswith(prefix(product))}
    return {"channel": channel, "keep": keep, "menus": menus}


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
        group = channels.setdefault(row["channel"], {"sites": [], "keep": set(), "menus": {}})
        group["sites"].append(site)
        group["keep"] |= row["keep"]
        group["menus"].update(row["menus"])
    out = {}
    for channel, group in channels.items():
        deletable = sorted((menu_id, name) for menu_id, name in group["menus"].items() if menu_id not in group["keep"])
        out[channel] = {"sites": group["sites"], "total": len(group["menus"]),
                        "kept": len(group["menus"]) - len(deletable), "deletable": deletable,
                        "skip": f"unreadable sites: {broken}" if broken else ""}
    return out


def delete(menu_ids) -> dict:
    """在当前站点（频道里任一站点）逐套删；失败只记数不中断。"""
    done, failed = 0, {}
    for menu_id in menu_ids:
        try:
            rich_menu.call("DELETE", "richmenu/" + quote(menu_id, safe=""), missing_ok=True)
            done += 1
        except Exception as exc:
            failed[menu_id] = repr(exc)[:160]
    return {"deleted": done, "failed": failed}
