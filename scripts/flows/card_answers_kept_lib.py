"""引导卡答了没交、离开再回来的页面脚本（`cowork_cc_guide_answers_kept`、`erp_cc_guide_answers_kept` 共用）。

两种离开：``AWAY`` 在侧栏点「新建」再点回这段对话（电脑宽度；手机上侧栏收着，不点，``away`` 回 null）；``RELOAD`` 刷新页面（地址不变）。
"""

AWAY = (
    "const away=async tag=>{ const fresh=qa('[data-slot=\"aui_thread-list-new\"]').find(seen); if(!fresh||innerWidth<768) return null; "
    "const row=()=>qa('[data-slot=\"aui_thread-list-item\"]').filter(seen).find(e=>e.innerText.includes(tag)); if(!row()) return {row:false, rows:rows().slice(0,8)}; "
    "fresh.click(); const left=await until(()=>!card(),60); await sleep(800); "
    "(row().querySelector('[data-slot=\"aui_thread-list-item-trigger\"]')||row()).click(); const back=await until(()=>!!card(),120); await sleep(1500); return {row:true, left, back}; }; "
)
RELOAD = "setTimeout(()=>location.reload(),0); return true;"
# 键名带着这张卡是按哪本账套画的（``guide:<运行>@<账套>``，D-201）；账套没定的不带。「已定」那份另有 ``+decided`` 尾巴，不数
KEPT = "const kept=()=>Object.keys(localStorage).filter(k=>k.startsWith('cc.card:')&&(k.split('guide:'+RUN)[1]??'+').match(/^(@[^+]*)?$/)).length; "


def came_back(seen) -> bool:
    """离开又回来：手机宽度不点侧栏（null）；电脑宽度要真的离开过、又回到这张卡。"""
    return seen is None or bool(seen.get("row") and seen.get("left") and seen.get("back"))
