"""ERP 官方号的富菜单：**按岗位、按手机语言**给每个绑定用户挂一套（用户 2026-09-25 / 09-26）。

6 格，照旧线上 `pearnly-erp-v1`（旧线上 `services/line_erp/rich_menu.py`）的版式：左上采购、中上销售、
右上盘点（09-26 新增，点下去在 LINE 内置浏览器打开网页端原生盘点页）、左下收款（11-11，收款员录收款写进 Express RE，
`line_collection`）；没有那项权限的格子只画锁、不可点，其余两格一直是锁（09-26：不写「เร็ว ๆ นี้」）。采购 / 销售按钮数据仍是 `a=mode:purchase|sales`，
所以旧菜单（官方号上仍是默认菜单，未绑定的人看到它）点下去也照样走新流程。

图由 `scripts/render-line-menu-tiles.py` 预先画好的格子在发布时拼成（产品镜像里不需要字体）；
语言跟手机上 LINE 的语言（`pearnly_core.line.user_language`），换了语言下一次发消息时重挂。

发布是一次明确的部署动作（`publish()`，写 LINE 官方号），挂载只挂已发布的菜单；
没发布过就什么都不做，不会在半路替换官方号的菜单。
"""
import hashlib
import io
import itertools
import json
from pathlib import Path
from urllib.parse import quote

import frappe
import requests
from frappe import _
from pearnly_core.execution import state as pearnly_state

from pearnly_core import line, line_binding
from pearnly_core.account import line_login
from pearnly_core.line_ui import tutorials

CONFIG = "pearnly_erp_line_menus"
# 格子顺序即位置（3 列 2 行，左上起）；第 5 格恒为锁，第 6 格是「使用手册」（`MANUAL`）。
FUNCTIONS = ("purchase", "sales", "stocktake", "collection")
# 每格的标题、说明（四语词条）：底部富菜单的格子图（`scripts/render-line-menu-tiles.py`）与聊天里的菜单卡（`line_chat_menu`）
# 都只从这里取（用户 2026-12-01：副菜单和卡片菜单同步更新）；改了要重画格子图，`tests/test_line_menu_card.py` 拦走样。
TEXT = {"purchase": ("Record purchases", "Receive documents and add stock"),
        "sales": ("Record sales", "Issue documents and deduct stock"),
        "stocktake": ("Stock count", "Count stock on the web"),
        "collection": ("Record collections", "Record customer payments"),
        "manual": ("User manual", "Tutorial videos")}
# 每格的主色与描边：格子图与菜单卡同一份（卡片行的描边、箭头、图标圆底都按它）
COLORS = {"purchase": ("#198C6A", "#CCE6DE"), "sales": ("#7656D6", "#E1DAF6"),
          "stocktake": ("#D9731F", "#F6DEC8"), "collection": ("#2F6FCB", "#D3E2F6"), "manual": ("#0F7C8C", "#CDEAEE")}
# 「使用手册」（用户 12-01，同 DMS 最后一格）：右下第 6 格，已绑定、开了 LINE 的人人都有，不进权限组合（`VARIANTS` 不变）；
# 点下去是共用的教程目录（`pearnly_core.line_ui.tutorials`，加 / 换视频不部署）。改成 False：第 6 格回到锁、卡片不画第 6 行。
MANUAL = "manual"
MANUAL_SHOWN = True
MANUAL_INDEX = 5
CAPABILITY = {"purchase": "purchase.write", "sales": "sales.write", "stocktake": "count.write",
              "collection": "collection.write"}
VARIANTS = tuple("+".join(combo) for size in range(1, len(FUNCTIONS) + 1)
                 for combo in itertools.combinations(FUNCTIONS, size))
LANGUAGES = line.USER_LANGUAGES
SIZE, CELL = (2500, 1686), (833, 843)
BACKGROUND = "#FAF9FC"
# 12-01 以前富菜单点下去聊天里显示的字（旧菜单图上的按钮字）。现在显示格子 / 卡片标题（`TEXT`，用户 12-01「统一」）；
# 这组旧字只用来认用户手打的旧叫法（`line_chat_menu.chosen`），不再显示
LABELS = {"purchase": "Buy", "sales": "Sell", "collection": "Collections"}
# 收款那格点下去的按钮数据（`line_collection.answer` 的第一步）
COLLECTION_DATA = "a=col&s=start"
STOCKTAKE_ROUTE = "/desk/pearnly-stock-count"
_APPLIED = "pearnly:erp:line-menu:"


# 新频道第一次发布要建全部菜单并逐张传图（ERP 28 套约 85 次 LINE 请求）：2026-10-27 polymer 开户用了约 145 秒，
# 超过原来 120 秒的锁，锁先过期、释放时 LockNotOwnedError，整步记失败。锁要盖住最慢的首次发布；
# 同一次发布共用一个连接，省掉每次请求重新握手（服务器到 LINE 的握手是慢的那段）。
PUBLISH_LOCK_SECONDS = 900


def key(language, variant) -> str:
    return f"{language}:{variant}"


def _request(method, path, *, body=None, image=None, missing_ok=False, session=None):
    if not line.can_send():
        raise RuntimeError("LINE channel unavailable")
    # 走 `line.request`：令牌不进本层变量，网络错误不带 requests 内部各层，错误日志里就没有令牌。
    origin = "https://api-data.line.me" if image is not None else "https://api.line.me"
    response = line.request(method, origin + "/v2/bot/" + path, json=body, data=image, timeout=20,
                            headers={"Content-Type": "image/png"} if image is not None else None, session=session)
    if response.status_code == 404 and missing_ok:
        return {}
    if response.status_code != 200:
        raise RuntimeError(f"LINE rich menu HTTP {response.status_code}: {response.text[:200]}")
    return response.json() if response.content else {}


def _cell(index):
    column, row = index % 3, index // 3
    return {"x": column * CELL[0], "y": row * CELL[1],
            "width": SIZE[0] - column * CELL[0] if column == 2 else CELL[0], "height": CELL[1]}


def payload(variant, language) -> dict:
    present = variant.split("+")
    areas = []
    for index, name in enumerate(FUNCTIONS):
        if name not in present:
            continue
        # 点下去聊天里显示的字、按钮 label（读屏用，最多 20 字）都是这一格的标题，与格子图、卡片同一份声明（用户 12-01「统一」）
        title = _(TEXT[name][0], lang=language)
        if name == "stocktake":
            action = {"type": "uri", "label": title[:20], "uri": line_login.entry_url(STOCKTAKE_ROUTE)}
        else:
            data = COLLECTION_DATA if name == "collection" else "a=mode:" + name
            action = {"type": "postback", "data": data, "displayText": title, "label": title[:20]}
        areas.append({"bounds": _cell(index), "action": action})
    if MANUAL_SHOWN:
        title = _(TEXT[MANUAL][0], lang=language)
        areas.append({"bounds": _cell(MANUAL_INDEX), "action": {"type": "postback", "data": tutorials.OPEN, "displayText": title,
                                                                 "label": title[:20]}})
    return {"size": {"width": SIZE[0], "height": SIZE[1]}, "selected": False,
            "chatBarText": _("ERP menu", lang=language)[:14], "areas": areas}


def _image(variant, language) -> bytes:
    """把预先画好的格子拼成一张菜单（无字体依赖；同样的格子拼出同样的字节）。"""
    from PIL import Image

    tiles = Path(frappe.get_app_path("pearnly_erp_portal", "public", "images", "line-menu", "tiles"))
    present = variant.split("+")
    canvas = Image.new("RGB", SIZE, BACKGROUND)
    for index in range(6):
        name = FUNCTIONS[index] if index < len(FUNCTIONS) else None
        if MANUAL_SHOWN and index == MANUAL_INDEX:
            name, present = MANUAL, present + [MANUAL]
        tile = f"{name}-{language}.png" if name in present else "locked.png"
        cell = _cell(index)
        canvas.paste(Image.open(tiles / tile).convert("RGB"), (cell["x"], cell["y"]))
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def _has_image(menu_id, session=None) -> bool:
    return line.rich_menu_has_image(menu_id, session=session)


def publish() -> dict:
    """幂等发布「语言 × 岗位组合」的菜单（内容散列命名，重跑复用），并把已绑定用户挂上。

    不删任何旧菜单、不改官方号默认菜单（未绑定的人仍看到默认那套）。
    """
    from frappe.installer import update_site_config

    cache = pearnly_state.store()
    with cache.lock(cache.make_key("pearnly:erp:publish-menu"), timeout=PUBLISH_LOCK_SECONDS,
                    blocking_timeout=5), requests.Session() as http:
        existing = {item["name"]: item["richMenuId"]
                    for item in _request("GET", "richmenu/list", session=http).get("richmenus", [])}
        result = {}
        for language, variant in itertools.product(LANGUAGES, VARIANTS):
            body, image = payload(variant, language), _image(variant, language)
            revision = hashlib.sha256(json.dumps(body, sort_keys=True).encode() + image).hexdigest()[:12]
            body["name"] = f"pearnly-erp-{language}-{variant.replace('+', '-')}-{revision}"[:300]
            menu_id = existing.get(body["name"]) or _request("POST", "richmenu", body=body, session=http)["richMenuId"]
            if not _has_image(menu_id, session=http):
                _request("POST", f"richmenu/{quote(menu_id, safe='')}/content", image=image, session=http)
            result[key(language, variant)] = menu_id
        update_site_config(CONFIG, result)
        frappe.conf[CONFIG] = result
    reconcile()
    return result


def wanted_variant(user) -> str:
    """这个账号该看到哪套：按「LINE 开了没有」+ 采购 / 销售录入岗位 + 盘点录入 + 收款员。"""
    from pearnly_erp_portal.access import guard

    if not user or not guard.has("integration.read", user=user):
        return ""
    return "+".join(name for name in FUNCTIONS if guard.has(CAPABILITY[name], user=user))


def _published():
    menus = frappe.conf.get(CONFIG) or {}
    return menus if all(menus.get(key(language, variant)) for language in LANGUAGES
                        for variant in VARIANTS) else None


def wanted_menu(line_user_id, language=None):
    menus = _published()
    bound = line_binding.binding_of(line_user_id) if menus else None
    variant = wanted_variant(bound.user) if bound else ""
    if not variant:
        return menus, ""
    return menus, menus[key(language or line.user_language(line_user_id), variant)]


def sync(line_user_id):
    menus, wanted = wanted_menu(line_user_id)
    if not menus:
        return  # 没发布过（或还是只有泰文三套的旧发布）：不碰官方号。
    path = "user/" + quote(line_user_id, safe="") + "/richmenu"
    if not wanted:
        # 解绑 / 没有岗位：摘掉个人菜单，回落官方号默认菜单（点下去会提示先绑定或没有权限）。
        _request("DELETE", path, missing_ok=True)
    elif _request("GET", path, missing_ok=True).get("richMenuId") != wanted:
        _request("POST", path + "/" + wanted)
    try:
        frappe.cache.set_value(_APPLIED + line_user_id, wanted or "-", expires_in_sec=86400)
    except Exception:
        pass


def ensure(line_user_id, language):
    """每个事件顺手核一下：手机换了语言、岗位变了而菜单没跟上，就排一次重挂（不直接写 LINE）。"""
    try:
        menus, wanted = wanted_menu(line_user_id, language)
        if menus and frappe.cache.get_value(_APPLIED + line_user_id) != (wanted or "-"):
            request_sync(line_user_id)
    except Exception:
        # 菜单核对失败不能挡住这条消息本身的处理；记下来就好。
        try:
            frappe.log_error(title="ERP LINE menu check failed", message=frappe.get_traceback()[-1500:])
        except Exception:
            pass


def request_sync(line_user_id):
    if line_user_id and frappe.conf.get(CONFIG):
        frappe.enqueue("pearnly_erp_portal.integrations.line_menu.sync", line_user_id=line_user_id,
                       queue="short", enqueue_after_commit=True, deduplicate=True,
                       job_id="erp-menu-" + hashlib.sha256(line_user_id.encode()).hexdigest())


def user_changed(user):
    """岗位 / LINE 开关变了：这个账号名下（含刚被解绑）的 LINE 都重挂一次。"""
    for line_user_id in frappe.get_all("Pearnly LINE Binding", filters={"user": user},
                                       pluck="line_user_id"):
        request_sync(line_user_id)


def reconcile():
    for line_user_id in frappe.get_all("Pearnly LINE Binding", filters={"status": "active"},
                                       pluck="line_user_id"):
        request_sync(line_user_id)
