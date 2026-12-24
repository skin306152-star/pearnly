# -*- coding: utf-8 -*-
"""添加成员 / 更换配对码的流程（不碰界面；Tomo 设置页经 tomo_bridge 调用，2026-10-10 起取代原配对窗）。

- 先问这个配对码是哪种连接：MR.ERP → 只读文件夹的成员（不需要 Express）；Express 而这台电脑没有 Express → 同样当只读
  文件夹的成员加入池（多台电脑，ADR-021）；
- Express → 用这台电脑的 Express 数据根读账套名单，定内部默认账套与科目（不让人选，账套由网页第一步选），
  再配对（连 Pearnly 校验密钥并上报账套）。
- 更换配对码只换密钥：用这个成员自己原来的数据根，默认账套、人工改过的科目、授权年度都不变。
- 配对不看账套读不读得到（D-107，12-25）：账套所在的服务器关着、登记表正被占着时照样连上（pairing.pair_waiting），
  成员原来的账套不换，新成员的默认账套等心跳读到了再定；读到了却没有一份可用的才报错。
- 两种都先去掉确实没了的数据根（express_machine.live_roots：所在盘 / 共享访问得到、文件夹却不在），暂时访问不到的照旧授权。
"""
from __future__ import annotations

from typing import List, Optional

from . import channel, pairing, scan_pace
from .account_probe import probe_account_sets, probe_default_accounts
from .express_machine import authorized_order, live_roots, member_roots, place_away, places_roots, root_gone, same_root
from .logger import get_logger
from .profile_store import ProfileStore, ProfileStoreError

log = get_logger(__name__)

NEED_ROOTS = "browse_hint"  # Express 配对码、但这台电脑还没找到 Express 数据根


def config_for(store: ProfileStore, profile_id: Optional[str]):
    if profile_id is None:
        return store.new_runtime_config()
    cfg = next((c for c in store.runtime_configs(include_paused=True) if c.profile_id == profile_id), None)
    if cfg is None:
        raise ProfileStoreError("profile not found")
    return cfg


def prefill_account_index(cfg, sets, prefill: bool) -> int:
    """内部默认账套：已配过且还在 → 沿用；否则取第一个。"""
    want = (cfg.account_set or cfg.account_dir or "").strip() if prefill else ""
    for i, acc in enumerate(sets):
        if want and str(getattr(acc, "path", "") or "").strip() == want:
            return i
    return 0 if sets else -1


def auto_mapping(cfg, chosen, defaults: dict, prefill: bool) -> dict:
    """科目映射全自动：同一账套重配沿用存值（保住人工改过的码），换账套用其 ISINFO 默认。"""
    want = (cfg.account_set or cfg.account_dir or "").strip()
    same_set = bool(prefill and want and str(getattr(chosen, "path", "") or "").strip() == want)
    out = {}
    for key in pairing.ACCOUNT_MAP_KEYS:
        stored = (getattr(cfg, key, "") or "").strip() if same_set else ""
        out[key] = stored or str((defaults or {}).get(key, "") or "")
    return out


def _account_sets(root: str) -> Optional[list]:
    """这个数据根的账套名单；服务器不在、登记表读不到回 None（与「读到了、一份都没有」分开）。"""
    if not scan_pace.GATE.reachable(root):
        return None
    try:
        return probe_account_sets(root)
    except Exception:
        log.warning("配对时读不到登记表：%s", root, exc_info=True)
        return None


def run(store: ProfileStore, token: str, *, roots: List[str], profile_id: Optional[str] = None,
        lang: str = "") -> Optional[pairing.PairResult]:
    """配对一次（在后台线程跑：读共享盘、连网）。返回 PairResult；账套名单读到了却没有一份账套返回 None。"""
    cfg = config_for(store, profile_id)
    prefill = bool(cfg.paired)
    if profile_id is not None:
        roots = member_roots(cfg) or roots
    roots = [str(root) for root in (roots or []) if str(root or "").strip()]
    autostart = bool(getattr(store.global_settings, "autostart", True))
    if pairing.connection_kind(token, cfg) == "mrerp":
        return pairing.pair_folder(token=token, enable_autostart=autostart, lang=lang, config=cfg, profile_store=store)
    # 新成员照抄这台电脑的数据根、换配对码沿用自己的：确实没了的先去掉（暂时访问不到的保留），主根没了就由下一个当主根
    roots = live_roots(roots)
    core = channel.of_token(str(token or "").strip().partition("@")[0] or getattr(cfg, "bearer_token", "")) == channel.CORE

    def waiting(why: str) -> pairing.PairResult:
        log.info("账套这会儿读不到，先把电脑连上：%s", why)
        return pairing.pair_waiting(token=token, express_root=roots[0] if roots else "",
                                    authorized_roots=authorized_order(roots), enable_autostart=autostart, lang=lang,
                                    config=cfg, profile_store=store)

    places = [] if roots else [place for place in getattr(store.global_settings, "express_places", None) or ()]
    was_away = [place for place in places if scan_pace.GATE.down(place)]
    away = [place for place in places if place_away(place, retry=True)]
    back = [place for place in was_away if place not in away]
    if back:
        roots = places_roots(back)  # 刚才查找时服务器还不在、这会儿回来了：再找一遍，不当成这台电脑没有 Express
    if not roots:
        # 位置在关着的服务器上，或共用机器通道（ERP 站点没有只读文件夹的成员）：连上再说，账套等心跳找到
        if core or away or getattr(cfg, "kind", "") == "express" and prefill and not cfg.account_dir:
            return waiting("还没有 Express 数据根")
        if profile_id is None or getattr(cfg, "kind", "express") == "folder":
            # 这台电脑没有 Express（多台电脑 ADR-021「无 Express 也能加入」）：加入事务所的 Express 池当只读文件夹的成员——
            # 读文件夹、做按需请求，永远领不到写账（服务端只把写账交给报过够得到账套的电脑）。以后找到 Express 再按
            # Express 重新配对（desktop_settings._upgrade_pool_members）。
            return pairing.pair_folder(token=token, enable_autostart=autostart, lang=lang, config=cfg,
                                       profile_store=store, pool=True)
        return pairing.PairResult(False, error_key=NEED_ROOTS)
    known = str(cfg.account_set or cfg.account_dir or "").strip() if prefill else ""
    sets, chosen, root = [], None, roots[0]
    unread = ""
    for root in roots[:1] if known else roots:
        sets = _account_sets(root)
        if sets is None:
            unread = unread or root
            continue
        listed = next((item for item in sets if same_root(item.path, known)), None)
        if known and (not scan_pace.GATE.reachable(listed.path) if listed else not root_gone(known)):
            # 原来的默认账套这会儿核不了，或不在这份登记表里而文件夹还在：只换密钥，不换成别的账套
            unread = known
            break
        there = [item for item in sets if scan_pace.GATE.reachable(item.path)]
        if len(there) < len(sets):
            unread = unread or root
        index = prefill_account_index(cfg, there, prefill)
        chosen = there[index] if index >= 0 else None
        if chosen is not None:
            break
    if chosen is None:
        return waiting(unread) if unread else None
    try:
        defaults = probe_default_accounts(chosen.path) if chosen.path else {}
    except Exception:
        defaults = {}
    return pairing.pair(
        token=token,
        chosen=chosen,
        all_sets=sets,
        express_root=root,
        enable_autostart=autostart,
        mapping=auto_mapping(cfg, chosen, defaults, prefill),
        authorized_roots=authorized_order(roots),
        lang=lang,
        config=cfg,
        profile_store=store,
    )
