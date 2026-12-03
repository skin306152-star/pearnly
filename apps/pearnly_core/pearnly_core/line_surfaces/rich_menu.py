"""LINE 富菜单接口的调用与发布循环（多产品共用：ERP / Cowork / DMS 的富菜单都经这里）。

12-02 部署事故：发 ERP 富菜单时 erprec 频道 LINE 回 ``HTTP 500 Internal Server Error``，部署停下；同一频道同一操作一小时后
一次通过——LINE 端偶发（LINE 官方「Retry failed API requests」：500 可重试）。我们这边让它变成部署失败的是：
请求只在「没发出去」时重试、LINE 回 5xx / 读超时直接抛；报错不带方法与路径，查不出是哪一次调用。所以：

- ``call()``：所有富菜单接口（发布、只读对照、个人菜单挂载 / 摘除）都经它。5xx、429、读超时、连上后被断开 → 隔
  ``RETRY_DELAYS`` 再试（这些写都是幂等的：按名字建、按编号挂、传图前先问）；其余 4xx 不重试。报错 ``RichMenuError``
  带方法、路径、状态码、LINE 请求号（``x-line-request-id``，可交 LINE 支持查）与正文。
- ``publish_set()``：按内容散列名建 / 补图的那段循环，三个产品同一份；出错时说清是第几套、哪个键。
- 令牌：走 ``pearnly_core.line.request``（令牌不进本层变量，见那里的说明）。
"""
import logging
import time
from urllib.parse import quote

import requests

from pearnly_core import line

logger = logging.getLogger(__name__)

# 第一次失败后依次等这么久再试；一次调用最多 1 + len(RETRY_DELAYS) 次，最坏多等约 22 秒
RETRY_DELAYS = (2, 5, 15)
# 429：LINE「建 / 删富菜单」每个频道每小时 100 次（两者合算，令牌桶约每 36 秒补 1 个；Messaging API reference 的 rate limits 表）。
# 2/5/15 秒等不到补令牌，所以 429 另按补令牌的速度等。删旧套（prune）不等：碰到 429 就停，剩下的留给下次部署。
RATE_DELAYS = (40, 60, 90)
TIMEOUT = 20
API = "https://api.line.me/v2/bot/"
DATA_API = "https://api-data.line.me/v2/bot/"
# 传图时 LINE 回 5xx 但其实已经传上：重试会得到这句 400，当作成功
_ALREADY_UPLOADED = "already been uploaded"


class RichMenuError(RuntimeError):
    """LINE 富菜单接口回了非 200（重试用尽或不可重试）。"""

    def __init__(self, method, path, status, text, request_id=""):
        self.method, self.path, self.status, self.text, self.request_id = method, path, status, text, request_id
        rid = f" request {request_id}" if request_id else ""
        # 网络错误（读超时、断开）没有状态码，``status`` 是异常名，不写成 HTTP
        code = f"HTTP {status}" if isinstance(status, int) else str(status)
        super().__init__(f"LINE rich menu {method} {path} {code}{rid}: {text[:200]}")


class UserRejected(RichMenuError):
    """LINE 说这个用户 ID 本身无效（例如部署回读留下的假身份）：重试也不会好。"""


def _retryable_status(status) -> bool:
    return status >= 500 or status == 429


def _retryable_error(exc) -> bool:
    # 读超时、连上后被断开：请求可能已到 LINE，但富菜单这几个写都是幂等的，再发一次安全
    return isinstance(exc, (requests.Timeout, requests.ConnectionError))


def _send(method, path, *, body=None, image=None, session=None, patient=True):
    """发一次（含有限次重试），返回最后一次的响应；网络错误用尽后原样抛（已不带令牌）。``patient=False``：429 立即返回不等。"""
    url = (DATA_API if image is not None or path.endswith("/content") else API) + path
    for attempt, (delay, rate_delay) in enumerate(zip(RETRY_DELAYS + (None,), RATE_DELAYS + (None,)), 1):
        try:
            response = line.request(method, url, json=body, data=image, timeout=TIMEOUT,
                                    headers={"Content-Type": "image/png"} if image is not None else None, session=session)
        except requests.RequestException as exc:
            if delay is None or not _retryable_error(exc):
                raise RichMenuError(method, path, type(exc).__name__, str(exc)) from None
            logger.warning("[line] rich menu %s %s %s, retry %d in %ss", method, path, type(exc).__name__, attempt, delay)
            time.sleep(delay)
            continue
        if delay is None or not _retryable_status(response.status_code):
            return response
        if response.status_code == 429:
            if not patient:
                return response
            delay = rate_delay
        logger.warning("[line] rich menu %s %s HTTP %s, retry %d in %ss", method, path, response.status_code, attempt, delay)
        time.sleep(delay)
    raise AssertionError("unreachable")


def call(method, path, *, body=None, image=None, missing_ok=False, session=None, patient=True) -> dict:
    """调一个富菜单接口（``path`` 是 ``/v2/bot/`` 之后那段），返回 JSON（没有正文时 ``{}``）。"""
    if not line.can_send():
        raise RuntimeError("LINE channel unavailable")
    response = _send(method, path, body=body, image=image, session=session, patient=patient)
    status = response.status_code
    if status == 404 and missing_ok:
        return {}
    if status == 200:
        return response.json() if response.content else {}
    text = response.text or ""
    request_id = (getattr(response, "headers", None) or {}).get("x-line-request-id", "")
    if image is not None and status == 400 and _ALREADY_UPLOADED in text:
        return {}
    if status == 400 and path.startswith("user/") and "'userId'" in text:
        raise UserRejected(method, path, status, text, request_id)
    raise RichMenuError(method, path, status, text, request_id)


def has_image(menu_id, session=None) -> bool:
    """富菜单现在有没有图（``pearnly_core.line.rich_menu_has_image``：流式取、只看状态），读超时 / 断开有限次重试。

    LINE 回 5xx 时它答「没有」：随后的传图若撞上「已经有图」的 400，``call`` 当成功，所以不会因此失败。
    """
    for attempt, delay in enumerate(RETRY_DELAYS + (None,), 1):
        try:
            return line.rich_menu_has_image(menu_id, session=session)
        except requests.RequestException as exc:
            path = f"richmenu/{menu_id}/content"
            if delay is None or not _retryable_error(exc):
                raise RichMenuError("GET", path, type(exc).__name__, str(exc)) from None
            logger.warning("[line] rich menu GET %s %s, retry %d in %ss", path, type(exc).__name__, attempt, delay)
            time.sleep(delay)
    raise AssertionError("unreachable")


def listed(session=None) -> dict:
    """频道上现有的富菜单：名字 → 编号。"""
    return {item["name"]: item["richMenuId"] for item in call("GET", "richmenu/list", session=session).get("richmenus", [])}


def publish_set(releases, *, session=None) -> dict:
    """幂等发布一组菜单。``releases`` 是 ``[(键, body（带内容散列名 name）, 图), ...]``，返回 ``{键: 菜单编号}``。

    按名字复用已建的；新建的必然没图，直接传、不再问；已有的先问有没有图（上次可能建了没传完）。不删任何菜单。
    """
    releases = list(releases)
    existing = listed(session)
    result = {}
    for index, (key, body, image) in enumerate(releases, 1):
        try:
            menu_id = existing.get(body["name"])
            fresh = not menu_id
            if fresh:
                menu_id = call("POST", "richmenu", body=body, session=session)["richMenuId"]
                existing[body["name"]] = menu_id
            if fresh or not has_image(menu_id, session=session):
                call("POST", f"richmenu/{quote(menu_id, safe='')}/content", image=image, session=session)
        except Exception as exc:
            raise RuntimeError(f"rich menu {index}/{len(releases)} {key}: {exc}") from exc
        result[key] = menu_id
    return result


def save(config_key, previous_key, result) -> None:
    """把这次发布的 ``{键: 菜单编号}`` 写进站点配置；换了版本时把原来那份存进 ``previous_key``（只留最近一版）。

    旧套清理（``python -m pearnly_core.line_surfaces prune``）保留「当前 + 上一版」，所以部署日志里最近一次 BEFORE 行
    交回 ``restore`` 永远有效；更早的回退点在清理后失效（12-01 方案的取舍）。
    """
    import frappe
    from frappe.installer import update_site_config

    current = frappe.conf.get(config_key)
    if current and current != result:
        update_site_config(previous_key, current)
        frappe.conf[previous_key] = current
    update_site_config(config_key, result)
    frappe.conf[config_key] = result

