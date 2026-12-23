"""智能体入口站点 fatcc.com 的登录流程（ADR-019，只在 `pearnly_assistant_entry` 站点运行）。

1. 用户填用户名或邮箱 → 问计费服务这个账号在哪个账号池（不透露公司与站点；查不到就用默认账号池，
   照常进密码页、登录失败，不提示「没有这个账号」）。
2. 先静默确认这个账号池里有没有人登着（`start`）：有就先结束那次登录（`_end_session`），再跳到该账号池的登录服务，
   用入口专用的公开客户端（PKCE，不带密钥）与 ai 专用密码页样式，账号已填好。谁输账号密码就核对谁的，不沿用旧登录。
3. 回调：校验 state、nonce、签名、签发方、受众 → 用已验证的身份问计费服务能进哪些站点。
4. 一个站点直接进；多个让用户选一次。最后交给站点自己的统一登录口：账号池里已有登录状态，不再要密码。

记住上次：浏览器里留账号池与站点（不是登录凭据）。下次打开先静默确认登录状态，还在就直接进。
"""
import json
import secrets
import time
from urllib.parse import unquote

import frappe
import jwt
import requests
from frappe import _

from pearnly_control.assistant_entry import contracts

STATE_TTL = 600
PICK_TTL = 600
DISCOVERY_TTL = 3600
REMEMBER_DAYS = 180
ISSUER_COOKIE = "pearnly_ai_issuer"
SITE_COOKIE = "pearnly_ai_site"
# 这台设备登录过的地方（最近的在前）：[[站点, 产品, 账号], …]，只用来列「切换账号」和同名时先去哪个产品，不是登录凭据
PLACES_COOKIE = "pearnly_ai_places"
PLACES_MAX = 8
# 这次在登录的账号；登进去就删。同一个账号再来一次而它还在，说明上次没登成：同名的要再问一次，不能一直送去记住的那个产品
TRIED_COOKIE = "pearnly_ai_tried"
LANG_COOKIE = "pearnly_locale"
# 用户在入口页上点了语言才有（30 分钟，用过一次就删）：这次登录算用户在这台设备上自己选的语言
LANG_PICKED_COOKIE = "pearnly_locale_picked"
_jwks: dict = {}


def enabled() -> bool:
    return bool(frappe.conf.get("pearnly_assistant_entry"))


# 入口站点只开放这几个地址：入口页、三个登录接口与引擎回调（`webhook`，验签后转给租户站点）。
# Frappe 自带的登录页、后台、通用接口一律拒绝（同计费站点的做法）。
ALLOWED_PATHS = frozenset({"/", "/ai", "/api/method/pearnly_control.assistant_entry.webhook.receive"}
                          | {f"/api/method/pearnly_control.assistant_entry.api.{name}"
                             for name in ("start", "callback", "choose")})


def allowed(path: str) -> bool:
    return str(path or "") in ALLOWED_PATHS


def guard_entry_site():
    if not enabled():
        return
    request = getattr(frappe.local, "request", None)
    if request and (not allowed(request.path) or frappe.form_dict.get("cmd")):
        frappe.throw(_("Not permitted"), frappe.PermissionError)


def _require():
    if not enabled():
        frappe.throw(_("Not permitted"), frappe.PermissionError)


def base_url() -> str:
    return str(frappe.conf.get("pearnly_assistant_entry_url") or "").rstrip("/")


def redirect_uri() -> str:
    return base_url() + "/api/method/pearnly_control.assistant_entry.api.callback"


def lang() -> str:
    request = getattr(frappe.local, "request", None)
    cookie = request.cookies.get(LANG_COOKIE) if request else ""
    header = request.headers.get("Accept-Language") if request else ""
    return contracts.lang(cookie or header)


def _billing(action: str, **payload) -> dict:
    url = str(frappe.conf.get("pearnly_assistant_entry_billing_url") or "").rstrip("/")
    token = frappe.conf.get("pearnly_assistant_entry_token") or ""
    if not url or not token:
        frappe.throw(_("The sign-in service is not available. Try again later."))
    try:
        response = requests.post(url + "/api/method/pearnly_control.assistant_entry.billing.resolve",
                                 json={"action": action, "payload": payload}, timeout=10, allow_redirects=False,
                                 headers={"X-Pearnly-Assistant-Entry": token,
                                          "Host": frappe.conf.get("pearnly_assistant_entry_billing_host") or "billing.internal"})
        response.raise_for_status()
        return response.json()["message"]
    except (requests.RequestException, ValueError, KeyError):
        frappe.throw(_("The sign-in service is not available. Try again later."))


def _discovery(issuer: str) -> dict:
    key = f"pearnly_ai_discovery:{issuer}"
    cached = frappe.cache.get_value(key)
    if cached:
        return cached
    doc = requests.get(issuer + "/.well-known/openid-configuration", timeout=10).json()
    frappe.cache.set_value(key, doc, expires_in_sec=DISCOVERY_TTL)
    return doc


def _store():
    from pearnly_core.execution import state as pearnly_state

    return pearnly_state.store()


def _authorize(issuer: str, *, login_hint="", silent=False, site="", login="", ended=False, came="", typed="") -> str:
    """`site`：登进去后要进的站点（静默确认用）。`came`：填账号的人是从哪家来的，只在登录中途断了、要回登录页时带上。
    `typed`：在密码页登的是哪个账号，登进去后记住（`_entered`）。"""
    from pearnly_core.identity import _pkce_pair

    verifier, challenge = _pkce_pair()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    _store().set_value(f"pearnly_ai_state:{state}", {"issuer": issuer, "verifier": verifier, "nonce": nonce,
                                                    "silent": silent, "site": site, "login": login,
                                                    "ended": ended, "came": came, "typed": typed},
                       expires_in_sec=STATE_TTL)
    return contracts.authorize_url(issuer, redirect_uri=redirect_uri(), state=state, nonce=nonce, challenge=challenge,
                                   login_hint=login_hint, locale=lang(), silent=silent)


def _take(key: str) -> dict:
    store = _store()
    with store.lock(key + ":take", timeout=30, blocking_timeout=10):
        saved = store.get_value(key)
        if saved:
            store.delete_value(key)
    return saved or {}


def _remembered(name: str) -> str:
    # Frappe 写 Cookie 时把值 URL 编码（frappe/auth.py CookieManager.flush_cookies 的 quote：账号池地址成了
    # https%3A//auth.pearnly.com/...），自己读时再 unquote（同文件 delete_cookie 前的比对）；这里照它先解码再用，
    # 否则上次的账号池过不了 contracts.issuer，「记住上次、先静默确认登录」就不生效。浏览器里已有的旧 Cookie 解码后即原值。
    request = getattr(frappe.local, "request", None)
    return unquote(request.cookies.get(name) or "") if request else ""


def _remember(name: str, value: str) -> None:
    frappe.local.cookie_manager.set_cookie(name, value, max_age=REMEMBER_DAYS * 86400, secure=True, httponly=True)


def _redirect(location: str) -> None:
    # 入口第一页把密码放在 # 后面（浏览器不发给服务器），跳转时浏览器会把它一路带到密码页，密码页读出来就抹掉。
    # 填了账号的登录一定停在密码页（`start`），所以密码不会跟到公司页面的地址栏里。
    frappe.local.response["type"] = "redirect"
    frappe.local.response["location"] = location


def known_site(value) -> str:
    """访客是从哪家公司站点来的（``?site=``）；不合形状的当没给。"""
    try:
        return contracts.site(value) if value else ""
    except contracts.ContractError:
        return ""


def places() -> list[dict]:
    """`site` 是空的：同一个账号名在别的产品里也有、这台设备还没登过（登进去那一刻由计费服务按已验证的账号给，`_entered`）。"""
    try:
        rows = json.loads(_remembered(PLACES_COOKIE) or "[]")
        return [{"site": contracts.site(site) if site else "", "product": str(product), "login": contracts.login(login)}
                for site, product, login in rows if product in contracts.PRODUCTS][:2 * PLACES_MAX]
    except (ValueError, TypeError):   # 改坏的、旧的一律当没有
        return []


def _forget_try() -> None:
    if _remembered(TRIED_COOKIE):
        frappe.local.cookie_manager.delete_cookie(TRIED_COOKIE)


def _entered(row: dict, login: dict, sites: list) -> None:
    """登进去了：记下这个地方，同一个身份能进的别家也记在后面；同一个站点只留最近那个账号；这次登录算成了。`login`：这次填的
    账号（`typed`）；没填（静默确认通过）时留着上次记的，没记过用身份里的用户名；`others` 是同名的号所在的别的产品（每个账号池一组）。"""
    before = places()
    known = next((p["login"] for p in before if p["site"] == row["site"]), "")
    name = login.get("typed") or known or login.get("username")
    if not name:
        return
    been = [{"site": s["site"], "product": s["product"], "login": name} for s in (row, *sites)]
    been = list({p["site"]: p for p in reversed(been + [p for p in before if p["site"]])}.values())[::-1]
    order = list(dict.fromkeys([row["site"], *(s["site"] for s in sites), *(p["site"] for p in before if p["site"])]))
    been = sorted(been, key=lambda p: order.index(p["site"]))[:PLACES_MAX]
    seen = {p["product"] for p in been if p["login"] == name}
    fresh = [{"site": "", "product": products[0], "login": name} for products in login.get("others") or [] if not seen & set(products)]
    kept = [p for p in before if not p["site"] and p["login"] != name]
    _remember(PLACES_COOKIE, json.dumps([[p["site"], p["product"], p["login"]] for p in been + (fresh + kept)[:PLACES_MAX]],
                                        separators=(",", ":")))
    _forget_try()


def _sign_in_page(site="") -> str:
    """入口登录页；知道是从哪家站点来的就一直带着，填了账号按那家的账号池登（`start`）。"""
    return base_url() + "/?fresh=1" + (f"&site={site}" if site else "")


def _choose_pool(pools, login, site, product):
    """同一个账号名在两个池都有时去哪个：用户点的产品 → 从哪家站点来的 → 这台设备上次用这个名字登进的产品；都没有回 None（问一次）。
    同一个名字上次没登成（`TRIED_COOKIE` 还在）就一定再问：可能点错了，也可能这台设备上现在是另一个同名的人，不能一直送去同一边。"""
    if len(pools) < 2:
        return pools[0] if pools else None
    if product:
        return next((p for p in pools if product in p["products"]), None)
    if _remembered(TRIED_COOKIE) == login:
        return None
    if site and pools[0].get("here"):
        return pools[0]
    last = next((p["product"] for p in places() if p["site"] and p["login"] == login), "")
    return next((p for p in pools if last and last in p["products"]), None)


def start(login: str, site: str = "", product: str = "") -> dict:
    """第一步：返回该账号所在账号池的地址 `{url}`，先静默确认那里有没有人登着（结果在 `_sign_in_as`）。

    不同产品的账号池里可以有同名的两个人（2026-12-24），见 `_choose_pool`；定不了回 `{choices: [[产品, …], …]}`，页面让用户点一下
    产品再带着 `product` 来，登进去就记住。

    不能直接去密码页：账号池里还有别人的登录时，登录服务不看输入的账号密码、直接沿用旧身份（2026-12-20 两台测试机：
    输 A 进了 B，错密码也进；退出只结束当前账号池，另一个账号池里上一个人的登录还在，照样串）。也不能只加
    prompt=login：旧登录还在时它忽略新账号，拿旧账号去核对密码（Keycloak 26.7.4 实测）。"""
    _require()
    login = contracts.login(login)
    site = known_site(site)
    pools = _billing("issuers", login=login, site=site).get("pools") or []
    pool = _choose_pool(pools, login, site, product)
    if pools and not pool:
        return {"choices": [p["products"] for p in pools]}
    issuer = pool["issuer"] if pool else contracts.issuer(frappe.conf.get("pearnly_assistant_entry_default_issuer"))
    frappe.local.cookie_manager.set_cookie(TRIED_COOKIE, login, max_age=STATE_TTL, secure=True, httponly=True)
    return {"url": _authorize(issuer, silent=True, login=login, came=site)}


def resume_url(site="") -> str:
    """打开入口时：记得上次的账号池就先静默确认登录状态；不记得返回空串（显示登录页）。

    `site`：是哪家公司站点的对话页把访客送来的（`login_redirect.assistant_gate` 带的 ``?site=``，CC 里切换站点就是这样来的）。
    静默确认只说明这个账号池里谁登着，能不能进这家以回调里已验证身份能进的站点为准（`callback`）；不合形状的当没给。"""
    try:
        return _authorize(contracts.issuer(_remembered(ISSUER_COOKIE)), silent=True, site=known_site(site))
    except contracts.ContractError:
        return ""


def _verify(code: str, saved: dict) -> tuple[dict, str]:
    """换取并核对 ID token：返回声明与原文（原文只用来结束这次登录）。"""
    disc = _discovery(saved["issuer"])
    response = requests.post(disc["token_endpoint"], timeout=15, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
        "client_id": contracts.CLIENT_ID, "code_verifier": saved["verifier"]})
    if response.status_code != 200 or not response.json().get("id_token"):
        frappe.throw(_("Sign-in failed. Try again."))
    id_token = response.json()["id_token"]
    client = _jwks.get(saved["issuer"]) or _jwks.setdefault(saved["issuer"], jwt.PyJWKClient(disc["jwks_uri"]))
    claims = jwt.decode(id_token, client.get_signing_key_from_jwt(id_token).key, algorithms=["RS256"],
                        audience=contracts.CLIENT_ID, issuer=saved["issuer"],
                        options={"require": ["exp", "iat", "sub", "iss"]})
    if claims.get("nonce") != saved["nonce"]:
        frappe.throw(_("Sign-in failed. Try again."))
    return claims, id_token


def _sign_in_as(saved: dict, code, error) -> None:
    """`start` 的静默确认回来了：没人登着就去密码页；有人登着（不管是谁）先结束那次登录，再去密码页。"""
    issuer, login, came = saved["issuer"], saved["login"], saved.get("came") or ""
    if error == "login_required":
        return _redirect(_authorize(issuer, login_hint=login, came=came, typed=login))
    if saved.get("ended"):
        # 刚结束过还有人登着：不来回跳，也绝不沿用旧身份，回登录页重新填
        return _redirect(_sign_in_page(came))
    # 没给 code 的其他结果（如旧登录还有没做完的必需操作）拿不到凭据，由登录服务的退出确认页自动确认。换不到凭据也这样走：
    # 地址里带着密码（# 后面），停在本站的报错页上就露出来了，要一路跳到会抹掉它的页面。
    id_token = ""
    if code and not error:
        try:
            id_token = _verify(code, saved)[1]
        except Exception:
            frappe.logger("pearnly.identity").warning("entry: could not read the kept sign-in; ending it without a hint")
    return _redirect(_end_session(issuer, login, id_token, came))


def _end_session(issuer: str, login: str, id_token: str, came: str = "") -> str:
    """结束账号池里现有的登录，结束后回入口 `/?state=…` 接着登 `login`（`after_sign_out`）。"""
    token = secrets.token_urlsafe(24)
    _store().set_value(f"pearnly_ai_switch:{token}", {"issuer": issuer, "login": login, "came": came}, expires_in_sec=STATE_TTL)
    return contracts.end_session_url(_discovery(issuer)["end_session_endpoint"], back=base_url() + "/", state=token,
                                     id_token=id_token)


def after_sign_out(token: str) -> str:
    """旧登录结束后回到入口：接着去登录；记号不认得（过期、重复打开）返回空串，显示登录页。
    再静默确认一次而不是直接去密码页：万一没结束成，也不会沿用旧身份。"""
    saved = _take(f"pearnly_ai_switch:{token}")
    return _authorize(saved["issuer"], silent=True, login=saved["login"], ended=True,
                      came=saved.get("came") or "") if saved else ""


def _own_issuer(value) -> str:
    """回跳带的签发方是不是本平台登录服务上的账号池；不是就回空串（不能被带去别的网站）。"""
    try:
        issuer = contracts.issuer(value)
        own = contracts.issuer(frappe.conf.get("pearnly_assistant_entry_default_issuer"))
    except contracts.ContractError:
        return ""
    return issuer if issuer.split("/realms/")[0] == own.split("/realms/")[0] else ""


def callback(code=None, state=None, error=None, iss=None) -> None:
    _require()
    saved = _take(f"pearnly_ai_state:{state}") if state else {}
    if not saved:
        # 密码页停了超过 STATE_TTL，或浏览器把回调发了两次：刚登的人在 `iss` 这个账号池里，到那里静默确认。
        # 不能回首页按上次记住的账号池确认：那可能是另一个池，里面留着的是别人（2026-12-22）。
        issuer = _own_issuer(iss) if code and not error else ""
        return _redirect(_authorize(issuer, silent=True) if issuer else base_url() + "/?fresh=1")
    if saved.get("login"):
        return _sign_in_as(saved, code, error)
    if error or not code:
        # 静默确认没过（登录状态已过期）或用户在登录页返回：回到入口重新填账号。
        if saved.get("typed"):   # 填过账号、中途断了：不是密码不对，下次不用再问是哪个产品
            _forget_try()
        return _redirect(_sign_in_page(saved.get("site") or saved.get("came") or ""))
    claims, _id_token = _verify(code, saved)
    username = str(claims.get("preferred_username") or "").strip().lower()
    found = _billing("sites", issuer=saved["issuer"], subject=claims["sub"], username=claims.get("preferred_username") or "",
                     login=saved.get("typed") or username)
    sites = found.get("sites") or []
    _remember(ISSUER_COOKIE, saved["issuer"])
    want = saved.get("site") or ""
    login = {"typed": saved.get("typed") or "", "username": username, "others": found.get("others") or []}
    by_site = {s["site"]: s for s in sites}
    if want:
        # 某家站点送来的：这个身份进得了就进那家；进不了（上次是另一个产品的账号，2026-11-03 CC 里切换站点先被送回原站、
        # 再点落到那家自己的登录页）就回入口登录页换账号
        return go(by_site[want], login, sites) if want in by_site else _redirect(_sign_in_page(want))
    if not sites:
        return _redirect(base_url() + "/?none=1")
    if len(sites) == 1:
        return go(sites[0], login, sites)
    last = _remembered(SITE_COOKIE)
    if saved.get("silent") and last in by_site:
        return go(by_site[last], login, sites)  # 打开入口时静默确认通过：回到上次进的公司
    token = secrets.token_urlsafe(24)
    _store().set_value(f"pearnly_ai_pick:{token}", {"sites": sites, "login": login, "at": time.time()}, expires_in_sec=PICK_TTL)
    return _redirect(base_url() + f"/?pick={token}")


def picks(token: str) -> list[dict]:
    if not token:
        return []
    return (_store().get_value(f"pearnly_ai_pick:{token}") or {}).get("sites") or []


def choose(pick: str, site: str) -> None:
    _require()
    site = contracts.site(site)
    row = next((s for s in picks(pick) if s["site"] == site), None)
    if not row:
        return _redirect(base_url() + "/?fresh=1")
    chosen = _take(f"pearnly_ai_pick:{pick}")
    return go(row, chosen.get("login") or {}, chosen.get("sites") or [])


def go(row: dict, login: dict, sites: list) -> None:
    """交给公司站点登录，带上入口页这次显示的语言（点选的还是按系统语言自动显示的都带，另注明是不是点的）：
    这台设备第一次登录时它就是界面语言（用户 2026-10-13：泰文系统的新电脑，登录页是泰文，进去不能变成账号里存的中文）。"""
    site = row["site"]
    _remember(SITE_COOKIE, site)
    _entered(row, login, sites)
    picked = bool(_remembered(LANG_PICKED_COOKIE))
    if picked:
        frappe.local.cookie_manager.delete_cookie(LANG_PICKED_COOKIE)  # 只算这一次登录
    return _redirect(contracts.site_entry_url(site, lang(), picked))
