# -*- coding: utf-8 -*-
"""LINE 传输层（租户站点侧）。三个产品共用这一层。

隔离模型（用户 2026-09-18）：**每个租户一个域名一个 app 一条 LINE**。
凭据在开通时由控制面推到本站点，本文件只读本站点自己的那份。所以：

- 验签用的是**本租户自己的** channel secret → 别的租户的签名必然验不过；
- 发消息用的是**本租户自己的** access token → 消息只会从本租户的官方号发出。

隔离靠凭据本身，不靠路由里写 if —— 少一处判断就少一处写错的机会。

三个产品的差异不在这层：这层只做"收事件 → 交给产品处理 → 回执"。
产品通过 hooks 的 `pearnly_line_handlers` 注册自己的处理器，所以：
- DMS 现在就能接（旧系统已跑通的那条）；
- ERP / Cowork 以后注册一个处理器即可，不用改本文件；
- 新事件类型、新产品都属于"加一个 handler"，不动传输层。
"""

import base64
import hashlib
import hmac
import io
import json
import logging
import threading
import time
import uuid
from datetime import timedelta
from urllib.parse import quote

import frappe
import requests
from frappe import _

logger = logging.getLogger(__name__)

TIMEOUT = 15
# 下载媒体比发消息慢得多（图片可能好几 MB），单独给一个更宽的超时
DOWNLOAD_TIMEOUT = 60
# LIFF `id_token` 的验签端点（见 `verify_id_token`）
_VERIFY_ENDPOINT = "https://api.line.me/oauth2/v2.1/verify"
EVENT = "Pearnly LINE Event"
# "还没连上 LINE 就失败"（域名解析不到、连接被拒）时重试的间隔。这种失败请求根本没发出去，重发不会让
# 用户收到两条。2026-10 宿主机 DNS 偶尔超时，回复撞上就改推送、推送同一瞬间也失败，消息就丢了。
# 建连超时、读超时、对方断开都不在内：那些情况请求可能已经到了 LINE。
CONNECT_RETRY_DELAYS = (0.5, 1.5)
# 取原件只读、没有副作用：断线、读超时、LINE 那边 5xx 都再取（见 `download_message_content`）。取一份最长约两分钟（两次读超时），
# 过了这个时刻不再开始新的一次：识别任务自己的硬时限是 600 秒，要留够读票的时间。
DOWNLOAD_RETRY_UNTIL = 75


def _conf(key: str, default: str = "") -> str:
    return str(frappe.conf.get(f"pearnly_line_{key}") or default).strip()


def is_configured() -> bool:
    """有密钥（收消息验签要它），并且能发消息（见 `can_send`）。"""
    return bool(_conf("channel_secret") and can_send())


def can_send() -> bool:
    """能拿到发消息的令牌：存着长期令牌，或有频道号 + 密钥可以现取（见 `access_token`）。"""
    return bool(_conf("channel_access_token") or (_conf("channel_id") and _conf("channel_secret")))


# 开户不再手抄长期令牌（2026-10-05）：只拿频道号 + 密钥，发消息时向 LINE 现取短时令牌。
# 短时令牌 15 分钟有效、不限发放次数；按站点缓存 10 分钟，多个进程共用一张。
# 站点配置里有长期令牌（10-05 之前开的租户、本机样板）就照旧用它。
_TOKEN_API = "https://api.line.me/oauth2/v3/token"
_TOKEN_TTL = 600


def access_token() -> str:
    """本站发消息用的令牌；没配渠道返回空串，向 LINE 取令牌失败抛 `requests.RequestException`。"""
    token = _conf("channel_access_token")
    if token:
        return token
    channel, secret = _conf("channel_id"), _conf("channel_secret")
    if not (channel and secret):
        return ""
    # 键里带密钥的摘要：后台重发密钥后不会继续用旧密钥换来的令牌。
    key = "pearnly:line:channel-token:%s:%s" % (channel, hashlib.sha256(secret.encode()).hexdigest()[:16])
    try:
        cached = frappe.cache.get_value(key)
    except Exception:
        cached = None
    if cached:
        return cached
    try:
        response = _retry_unsent(lambda: requests.post(
            _TOKEN_API, data={"grant_type": "client_credentials", "client_id": channel,
                              "client_secret": secret}, timeout=TIMEOUT))
    except requests.RequestException as exc:
        raise _without_request(exc) from None
    token = ""
    if response.status_code == 200:
        try:
            token = str(response.json().get("access_token") or "")
        except ValueError:
            token = ""
    if not token:
        raise requests.HTTPError(f"LINE did not issue a channel token: HTTP {response.status_code}")
    try:
        frappe.cache.set_value(key, token, expires_in_sec=_TOKEN_TTL)
    except Exception:
        pass
    return token


def channel_id() -> str:
    return _conf("channel_id")


def liff_id() -> str:
    """本站点的 LIFF ID（开通时由开通流程写进站点配置）。

    用途是"把用户带回本站点页面"的深链前缀（见 `dms_edit_link.py`）。
    没配就是空串 —— 调用方据此**省略按钮**，而不是给一个打不开的链接。
    """
    return _conf("liff_id")


class LineUnreachable(Exception):
    """LINE 这会儿核不了身份（连不上、限流、对方出错）：令牌好坏不知道，重新登录也没用，稍后再试。"""


def verify_id_token(id_token: str) -> "dict | None":
    """LINE 内 LIFF 页拿到的 `id_token` → 验签后的 claims；**验不过一律 None**（过期、签名不对、不是本频道的）。

    LINE 核不了时抛 `LineUnreachable`，不当成"验不过"：验不过的页面会重新登录一次
    （`public/line/sign-in.js`），LINE 出问题时让人反复登录没有用。

    照搬老产品 `services/line_platform/liff.verify_id_token`（线上基准 501589f0），
    但**去掉了多 OA 那层**：老产品一个 LIFF 服务好几个官方号，所以要按 `liff_env` 查
    渠道注册表、还要处理"这个 OA 没有自己的 LIFF 就借共享 Provider 的"。新平台
    一站一渠道，渠道 id 只有一个来源：本站点配置。

    client_id 来自本站 LIFF 所属的 LINE Login 频道；Messaging API 频道只用于 OA，
    不能拿来验证 LIFF 身份。缺失/无效 LIFF 配置时拒绝，不借用其他频道。
    """
    channel, separator, app_id = liff_id().partition("-")
    if not id_token or not separator or not app_id or not channel.isdigit():
        return None
    try:
        response = requests.post(
            _VERIFY_ENDPOINT,
            data={"id_token": id_token, "client_id": channel},
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        # 不带原异常：它带着请求内容（身份令牌），会进错误日志
        logger.warning("[line] id_token 验签请求失败：%s", type(exc).__name__)
        raise LineUnreachable(type(exc).__name__) from None
    if response.status_code == 429 or response.status_code >= 500:
        raise LineUnreachable(f"HTTP {response.status_code}")
    try:
        claims = response.json()
    except ValueError:
        claims = None
    if response.status_code != 200:
        # 只记 LINE 的原因（如 "IdToken expired."），不记令牌
        reason = claims.get("error_description") if isinstance(claims, dict) else ""
        logger.info("[line] id_token 未通过验签：HTTP %s %s", response.status_code, str(reason or "")[:80])
        return None
    if not isinstance(claims, dict) or str(claims.get("aud") or "") != channel:
        return None
    return claims if claims.get("sub") and claims.get("iss") == "https://access.line.me" else None


# ── 验签 ────────────────────────────────────────────────────────────────────


def verify_signature(body: bytes, signature: str) -> bool:
    """HMAC-SHA256(body, 本租户的 channel secret) 对比 X-Line-Signature。"""
    secret = _conf("channel_secret")
    if not secret or not signature:
        return False
    mac = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode("utf-8")
    # 用 compare_digest 防时序攻击
    return hmac.compare_digest(expected, signature)


# ── 发消息 ──────────────────────────────────────────────────────────────────


def _headers() -> dict:
    token = access_token()
    if not token:
        frappe.throw(_("This site has no LINE access token configured, so it cannot send messages"))
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def request(method: str, url: str, *, headers: dict | None = None, session=None, **kwargs):
    """调 LINE 接口；出错时错误日志里不带频道令牌。

    Frappe 记错误时会打印每一层的变量，只按变量名 / 键名含 token、key 等词打码，请求头的 `Authorization` 不在其中
    （2026-10-03 菜单同步的错误日志里存了令牌）。所以这里不把带令牌的请求头放进任何变量；requests 的异常换成同类、
    不带原异常链的新异常，requests 内部各层（带着请求头）就不会进错误日志。`headers` 只放额外的头（如图片类型）。
    """
    try:
        return _retry_unsent(lambda: (session or requests).request(
            method, url, headers={**_headers(), **(headers or {})}, **kwargs))
    except requests.RequestException as exc:
        raise _without_request(exc) from None


def rich_menu_has_image(menu_id: str, session=None) -> bool:
    """富菜单现在有没有图（三个产品的菜单发布共用）：200 = 有，只看状态、不下图。

    为什么要问：LINE 拒绝给已有图的菜单再传图（400），发布是幂等重跑的，所以每套都先问一次。
    LINE 没有「是否已上传」的字段，只能 GET 内容；以前整张图（约 100–300 KB）读下来，生产到 api-data.line.me
    慢的时段 20 秒读不完就超时，整次发布记失败（11-13 testerp）。改成流式取：响应头到了就知道状态，正文不读、
    立刻关连接。发布本身按内容散列命名复用已建的菜单、只补没图的那几套，所以中途失败后重跑就是接着做。
    """
    if not can_send():
        raise RuntimeError("LINE channel unavailable")
    response = request("GET", "https://api-data.line.me/v2/bot/richmenu/" + quote(menu_id, safe="") + "/content",
                       timeout=20, stream=True, session=session)
    try:
        return response.status_code == 200
    finally:
        response.close()


def _never_sent(exc) -> bool:
    """这次失败是不是发生在连上 LINE 之前（解析不到域名、连接被拒），请求一个字节都没发出去。"""
    if not isinstance(exc, requests.exceptions.ConnectionError) or not exc.args:
        return False
    from urllib3.exceptions import NewConnectionError  # requests 自带的依赖；用到时才导入（离线检查替换了 requests）

    return isinstance(getattr(exc.args[0], "reason", None), NewConnectionError)


def _retry_unsent(send):
    """调 `send()` 发一次请求；只有"还没连上就失败"才隔一会儿再试（见 `CONNECT_RETRY_DELAYS`）。"""
    for delay in CONNECT_RETRY_DELAYS:
        try:
            return send()
        except requests.RequestException as exc:
            if not _never_sent(exc):
                raise
            logger.warning("[line] 还没连上 LINE（%s），%.1f 秒后重试", type(exc).__name__, delay)
            time.sleep(delay)
    return send()


def _without_request(exc):
    try:
        return type(exc)(str(exc))
    except Exception:  # noqa: BLE001 —— 构造不了同类就退回基类，原因文字不丢
        return requests.RequestException(f"{type(exc).__name__}: {exc}")


def mirroring() -> bool:
    """本机样例站点的**本地镜像**是否开启（见 `_mirror`）。

    两个条件**同时**成立才算开：站点开了 `pearnly_line_mirror`，**并且**这个站点根本没配
    LINE 凭据。第二个条件是安全绳：真有 LINE 通道的站点永远走真实发送 ——
    哪怕开关被误写进生产配置，也不会把消息吞进日志了事。
    """
    return _conf("mirror") == "1" and not is_configured()


def _mirror(kind: str, target: str, messages: list) -> bool:
    """把"本该发到 LINE"的消息交给产品记账，返回**已投递**。

    为什么要有它：本机样例站点没有 LINE 通道，可编辑器的保存那一步**必须确认卡片送达**
    才算成功（`dms_booking_edit.save`）—— 没有镜像的话，本机点一次保存永远是
    `preview_send_failed`，用户没法在本机验收任何一条涉及 LINE 的闭环。

    共用层不知道谁记账：推送台账归产品（ADR-009，今天是 DMS 的 records 域），所以这里
    只按 `pearnly_line_mirror` 派发，产品自己决定记到哪。没装那个产品的站点不记账，
    但发送结果仍是"已投递"—— 镜像的语义就是"当作发出去了"，与谁留痕无关。
    """
    logger.info("[line] 本地镜像 %s → %s（未发往 LINE）", kind, target or "-")
    for path in frappe.get_hooks("pearnly_line_mirror") or []:
        try:
            frappe.get_attr(path)(kind=kind, target=target, messages=messages)
        except Exception:
            # 记账失败不能把发送结果翻成失败：卡片该"发"还是发了（镜像里）。
            logger.warning("[line] 本地镜像记账失败", exc_info=True)
    return True


# ── 一次反应，一次发送（2026-09-25 省额度） ─────────────────────────────────
#
# LINE 的账是这么算的（官方定价页）：回覆**免费**；推播按"发给几个人"计数，一次请求里
# 带 1～5 个气泡**都只算 1 条**。而一张回覆令牌只能用一次。
#
# 所以"同一次反应里先回一句、再发一张卡"是最贵的写法：第一条用掉了令牌，第二条只能推播。
# `batch` 把一次反应里发给**同一个人**的所有消息攒起来，结束时一次发出：有令牌就整批
# 免费回覆，没令牌也只算一条推播。消息内容、顺序都不变，只是合成一次调用。
#
# 只有调用方显式 `with line.batch(...)` 才生效 —— 没开的产品行为逐字节不变。

_BATCH_LIMIT = 5  # LINE 单次请求最多 5 个消息对象

# ── 主动推送（计费）只许这几类（用户 12-18「按不产生额度做，尽量做成触发式」+ 当天定的两条例外）────────────────
# 其余一律不推：回复令牌用不了时进本人的待取箱（`line_ui.outbox`），等他下一次在 LINE 里有动作时用那次的令牌回。
# 逐个发送点登记（主会话 12-18：按具体发送点逐条，不写笼统一句）。调 :func:`push` 要带 ``allow=`` 这里的一个名字；不带或不在表里的
# 照样不推、进待取箱。`tests/test_line_no_push.py` 静态核对全仓带 ``allow`` 的调用点与这张表一一对应，新加一处推送先红。
PUSH_ALLOWED = {
    # ── 理由一：晚出的失败 / 结果不明（人已经走了，不推就没人知道，代价是漏账；失败很少、额度可忽略）────────────────
    # Cowork / ERP 卡片「保存」、ERP 收款放行 / 撤回：回过「录入中」之后结论晚于 55 秒，而且是失败或结果不明
    # （等结果回执的欠条 `resume_owed`；12-03 NLT 收款事故；用户 12-18 定保留）。成功不在这里：进待取箱
    "saved-result-late": "late failure or unknown result after save (ERP / Cowork save, ERP collection)",
    # DMS 建单执行体崩溃、结果不明：扫描补告一次「结果不明 · 单号」（`booking/recovery.py`）
    "dms-booking-unknown": "DMS booking: unknown result notice",
    # DMS 确认建单超过 660 秒没有结果（处理进程没了）：还回【重试】卡（`booking/claim_recovery.py`）
    "dms-booking-retry": "DMS booking: retry card after a stalled confirmation",
    # DMS 订车附件补发多次仍失败：提示业务员（`booking/delivery.py` 附件提示）
    "dms-attachment-failed": "DMS booking: attachment resend failed notice",
    # ── 理由二：正式回执 ─────────────────────────────────────────────────────────────────────────
    # DMS 订车成功的回执（单号 · 车 · 交车日 · 顾问 / 差异卡），带去重键台账记「已送达」（`booking/delivery.py`）
    "dms-booking-receipt": "DMS booking receipt",
    # ── 理由三：用户单独定的 ───────────────────────────────────────────────────────────────────────
    # DMS 的 LINE 页面（订车 / 客户编辑、差异卡改单、扫身份证）在电脑版 LINE 上做完后的结果（电脑版不能替业务员发话，拿不到回复令牌）：
    # 每次 1 条，用户 12-22 定三种都推；手机不推。推不出去照旧进待取箱（`line/page_reply.py`）
    "dms-page-done": "DMS page finished on LINE for PC: its result",
}


def _batch():
    return getattr(frappe.local, "pearnly_line_batch", None)


class batch:
    """`with line.batch(用户, 令牌):` —— 块内发给该用户的消息攒到块结束一次发出。

    · 嵌套同一用户：并入外层（外层没令牌、内层有，就接过令牌）；
    · 块内发给**别人**的（例如通知另一个人）照常立即发送；
    · 需要真实送达结果的发送（带 `retry_key` 的回执）会当场连同已攒的消息一起发出，
      并返回真实结果；其余发送在块内返回 True（已接收，块结束时发）。
    """

    def __init__(self, to: str, reply_token: str = ""):
        self.to = to or ""
        self.token = reply_token or ""
        self._owner = False

    def __enter__(self):
        current = _batch()
        if current is not None:
            if current["to"] == self.to and self.token and not current["token"] and not current["used"]:
                current["token"] = current["origin"] = self.token
            return self
        if not self.to:
            return self
        frappe.local.pearnly_line_batch = {"to": self.to, "token": self.token,
                                           "origin": self.token, "used": False, "messages": [], "since": time.time()}
        self._owner = True
        return self

    def __exit__(self, *exc):
        if not self._owner:
            return False
        try:
            _with_outbox(frappe.local.pearnly_line_batch)
            flush()
        except Exception:
            # 块内的业务异常优先上抛；发送失败只记日志，不能把它盖掉
            logger.warning("[line] 合并发送失败", exc_info=True)
        finally:
            frappe.local.pearnly_line_batch = None
        return False


def _with_outbox(current) -> None:
    """这次反应本来就要用令牌回话：回话前面按先后补上本人待取箱里放得下的几整条（`line_ui.outbox.take`；回话本身排最后，
    它的按钮才看得见；和这次回话一模一样的那条当已告诉、不重复）。不回话的反应不动箱子（令牌可能留给慢动作的兜底）。"""
    if not current or not current.get("token") or current.get("used") or not current.get("messages")             or current.get("outbox_shown"):
        return
    own = current["messages"]
    if len(own) >= _BATCH_LIMIT:
        return
    try:
        from pearnly_core.line_ui import outbox

        taken = []
        extra = outbox.take(current["to"], _BATCH_LIMIT - len(own), skip=own, entries=taken, since=current.get("since"))
    except Exception:  # noqa: BLE001 —— 补不上就这次不补，箱子里的留着
        logger.warning("[line] outbox unavailable", exc_info=True)
        return
    if extra:
        current["messages"] = extra + own
        current["taken"] = (len(extra), taken)  # 回复没发出去时原样放回（:func:`flush`）：期限、操作账号不变
    _offer_view(current, outbox)


def _offer_view(current, outbox) -> None:
    """箱子里还有这次补不出来的（以按钮收尾的题 / 卡、放不下的）：回话最后一条没带快捷按钮时挂上【查看结果】，让人看得见入口
    （12-18 主会话：没有入口的结果等于永远看不到——如 DMS 编辑页 / 扫描页回落存进来的卡，当时没回过「录入中」）。最后一条已带按钮
    （题、【继续】）不动，答完那题的下一次回话再挂。"""
    last = current["messages"][-1] if current["messages"] else None
    if not isinstance(last, dict) or last.get("quickReply"):
        return
    try:
        if outbox.count(current["to"]):
            current["messages"][-1] = {**last, "quickReply": outbox.button()}
    except Exception:  # noqa: BLE001 —— 挂不上就这次不挂，箱子里的留着
        logger.warning("[line] outbox view button unavailable", exc_info=True)


def _collects(to: str = "", reply_token: str = "") -> "dict | None":
    """当前块是否接收这条消息：按用户认，或按本块的（原始）令牌认。"""
    current = _batch()
    if current is None:
        return None
    if to and to == current["to"]:
        return current
    if reply_token and reply_token == current["origin"]:
        return current
    return None


def flush(*, retry_key: str = "", allow: str = "") -> bool:
    """把攒着的消息现在发出去（每 5 条一次请求）。令牌只给第一次请求用。"""
    current = _batch()
    if current is None or not current["messages"]:
        return True
    messages, current["messages"] = current["messages"], []
    frappe.local.pearnly_line_batch = None  # 发送本身不能再被自己收集
    try:
        ok = True
        for start in range(0, len(messages), _BATCH_LIMIT):
            chunk = messages[start:start + _BATCH_LIMIT]
            token = "" if current["used"] else current["token"]
            key = retry_key if start + _BATCH_LIMIT >= len(messages) else ""
            # 与 `reply_or_push` 同一口径：回覆不成（被拒或不确定）就推播。
            # 走公开的 `reply` / `push`，替换它们的调用方（测试记录器）同样能拦住。
            sent = bool(token) and reply(token, chunk)
            if token:
                current["used"] = True
            taken = current.pop("taken", None) if start == 0 else None
            if not sent and taken:
                # 前面补的是从待取箱取出的原条：原样放回最前面（不经 :func:`push` 重建，期限与操作账号照旧），只把这次的回话交下去
                from pearnly_core.line_ui import outbox

                outbox.restore(current["to"], taken[1])
                chunk = chunk[taken[0]:]
            if not sent:
                # 令牌用不了：登记的例外照推，其余进待取箱（:func:`push` 判，12-18）
                sent = push(current["to"], chunk, retry_key=key, allow=allow) if chunk else True
            ok = sent and ok
        return ok
    finally:
        frappe.local.pearnly_line_batch = current


def _hold(to: str, messages: list) -> bool:
    """不推送：进本人的待取箱（`line_ui.outbox`），他下一次在 LINE 里有动作时用那次的令牌回（12-18）。"""
    from pearnly_core.line_ui import outbox

    if not to or not messages:
        return bool(to)
    _count("push_held")
    return outbox.hold(to, list(messages))


def _in_chunks(to: str, messages: list, reply_token: str = "", retry_key: str = "", allow: str = "") -> bool:
    """超过一次请求上限（5 个消息对象）的：每 5 条一次请求，令牌只给第一次（被拒 / 不确定转推送，同 `reply_or_push`），其余推送；
    去重键只给最后一次。全仓「超 5 条拆开发」只在这里与 :func:`flush`（产品不再各写一份，12-18）。这是兜底：出卡的入口一次放不下时
    已翻页（共用翻页件「还有 N 张」+【继续】），正常不会走到这里的推送。
    第一次之后的：登记的例外（``allow``）照推，其余整段进本人的待取箱（12-18：不再推）。"""
    if not allow:
        first = reply_or_push(to, messages[:_BATCH_LIMIT], reply_token, retry_key=retry_key) if reply_token else \
            _hold(to, messages[:_BATCH_LIMIT])
        return _hold(to, messages[_BATCH_LIMIT:]) and first
    ok = True
    for start in range(0, len(messages), _BATCH_LIMIT):
        chunk = messages[start:start + _BATCH_LIMIT]
        key = retry_key if start + _BATCH_LIMIT >= len(messages) else ""
        if start == 0 and reply_token:
            sent = reply_or_push(to, chunk, reply_token, retry_key=key)
        else:
            sent = push(to, chunk, retry_key=key, allow=allow)
        ok = sent and ok
    return ok


def reply(reply_token: str, messages: list) -> bool:
    """用 reply token 回复（免费、一次有效、60 秒内）。"""
    if not reply_token:
        return False
    current = _collects(reply_token=reply_token)
    if current is not None:
        current["messages"].extend(messages)
        return True
    return _post_reply(reply_token, messages)[0]


def _lane_sent(to: str = "") -> None:
    """道里正在处理的事件要发给本人了（`line_lane`）：先落「回过本人」标记再发，宁可多记不可漏记。推给别人的不算。"""
    current = getattr(frappe.local, "pearnly_line_lane_mark", None)
    if current and (not to or to == current["user"]):
        current["mark"]()


def _post_reply(reply_token: str, messages: list):
    """发一次回覆。返回 `(成功?, HTTP 状态码, 摘要)`；网络层失败时状态码为 0。

    为什么要返回状态码：**"令牌被明确拒绝"和"网络不知道通没通"要分开处理** ——
    前者可以放心改用推播，后者改了就可能重复发一条（见 `reply_or_push`）。
    记账也在这里做（`reply_ok` / `reply_rejected` / `reply_failed` / `reply_unknown`）。
    """
    _lane_sent()  # 回复令牌只属于发事件的本人
    if mirroring():
        return bool(_mirror("reply", reply_token, messages)), 200, "mirror"
    _feedback_settle()
    try:
        resp = _retry_unsent(lambda: requests.post(
            "https://api.line.me/v2/bot/message/reply",
            headers=_headers(),
            json={"replyToken": reply_token, "messages": messages},
            timeout=TIMEOUT,
        ))
    except Exception as exc:  # noqa: BLE001 —— 超时/连接失败：**不知道发出去没有**
        _count("reply_unknown")
        logger.warning("[line] reply 请求异常（不确定是否送达）: %s", type(exc).__name__)
        return False, 0, type(exc).__name__
    if resp.status_code == 200:
        _count("reply_ok")
        return True, 200, ""
    # 400/401/403 = 令牌本身不被接受（过期、已被用过、无效）→ 明确被拒，**不含糊**
    _count("reply_rejected" if resp.status_code in (400, 401, 403) else "reply_failed")
    frappe.log_error(title="LINE reply 失败", message=f"{resp.status_code} {resp.text[:400]}")
    return False, resp.status_code, resp.text[:200]


def push(to: str, messages: list, *, retry_key: str = "", allow: str = "") -> bool:
    """主动推送（计费）：只给 :data:`PUSH_ALLOWED` 里登记的（``allow`` 是那个名字）；其余进本人的待取箱、不推（12-18）。"""
    if not to:
        return False
    current = _collects(to=to)
    if current is not None:
        current["messages"].extend(messages)
        # 回执类要真实结果（台账按它记"已送达"），当场连同已攒的一起发
        return flush(retry_key=retry_key, allow=allow) if retry_key else True
    if allow not in PUSH_ALLOWED:
        return _hold(to, messages)  # 不在例外里：不推，进本人的待取箱（12-18）
    if len(messages) > _BATCH_LIMIT:
        return _in_chunks(to, messages, "", retry_key, allow)
    _lane_sent(to)
    if mirroring():
        return _mirror("push", to, messages)
    _feedback_settle(to)
    try:
        headers = _headers()
        if retry_key:
            headers["X-Line-Retry-Key"] = retry_key
        resp = _retry_unsent(lambda: requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers=headers,
            json={"to": to, "messages": messages},
            timeout=TIMEOUT,
        ))
    except Exception as exc:  # noqa: BLE001
        _count("push_failed")
        logger.warning("[line] push 请求异常: %s", type(exc).__name__)
        return False
    if retry_key and resp.status_code == 409 and resp.headers.get("x-line-accepted-request-id"):
        # LINE 按 `X-Line-Retry-Key` 去重：这条它已经收过了，**不算新的一条**
        _count("push_deduped")
        return True
    if resp.status_code != 200:
        _count("push_failed")
        frappe.log_error(
            title="LINE push 失败",
            message=f"{resp.status_code} {resp.text[:400]}",
        )
        return False
    _count("push_ok")
    return True


def reply_or_push(to: str, messages: list, reply_token: str = "", *,
                  retry_key: str = "") -> bool:
    """**先试免费回覆，不行才推播** —— 省 LINE 额度的主开关（2026-09-23）。

    LINE 的规则：拿用户刚发消息时那张令牌回覆是**免费、不限量**的；主动推播才吃
    每月额度（我们那个 `144 / 300`）。而我们的流程有个天然毛病：**重活都丢后台**，
    后台跑完时手上有令牌却不用（或者干脆没把令牌带进来），于是每条结果都成了计费推播。

    三条规则，每条都对应一次真实的坑：

    1. **没令牌 → 直接推播**（老行为不变）；
    2. **令牌被明确拒绝**（400/401/403：过期、已被用过、无效）→ 转推播。这是免费没戏了，
       老老实实花一条；
    3. **超时 / 5xx（不知道到底发出去没有）→ 仍然推播**。代价是极小概率出现一条重复消息；
       反过来选"不推播"的代价是**消息彻底丢掉** —— 我们的流程是"要等这张卡才能往下走"，
       丢一条会让操作员卡住、再重发一次，浪费更多，而且他会以为系统坏了。
       这种"不确定"单独记成 `reply_unknown`：比例一高就说明 LINE 或网络在抖。
    """
    current = _collects(to=to, reply_token=reply_token)
    if current is not None:
        if reply_token and not current["token"] and not current["used"]:
            current["token"] = current["origin"] = reply_token  # 块开时没令牌，块内拿到了就用它
        current["messages"].extend(messages)
        return flush(retry_key=retry_key) if retry_key else True
    if not reply_token:
        return _hold(to, messages)  # 没有令牌：不推，进待取箱（12-18）
    if len(messages) > _BATCH_LIMIT:
        return _in_chunks(to, messages, reply_token, retry_key)
    ok, status, _why = _post_reply(reply_token, messages)
    if ok:
        return True
    # 走到这里只有两种可能：令牌明确不被接受（400/401/403），或者**不确定送达**
    # （超时=0 / 5xx）。两种都转推播 —— 前者的免费机会已经没了，后者宁可冒极小概率
    # 重复也不让消息丢掉（理由见上）。比例分别记在 `reply_rejected` 与 `reply_unknown`。
    _ = status
    return _hold(to, messages)  # 令牌被拒或不确定：不推，进待取箱，本人下次有动作时回（12-18；不确定送达时可能重复一条，不会丢）


# ── 用量记账（免费回覆 vs 计费推播） ─────────────────────────────────────────

#: Redis 里的哈希键：`{日期}|{种类}` → 条数。只计数，不发消息、不写数据库。
USAGE_HASH = "pearnly:line:usage"
USAGE_KINDS = ("reply_ok", "reply_rejected", "reply_failed", "reply_unknown",
               "push_ok", "push_failed", "push_deduped",
               # 不推、进了待取箱（12-18：令牌用不了、不在推送例外里）
               "push_held",
               # 按用户的道（line_lane）：排队超时才轮到 / 处理到一半进程没了（都是罕见的真故障）
               "lane_expired", "lane_interrupted",
               # 同一个人连点同一个按钮 / 连发同一句：没等到上一次的回复就又点了，静默丢掉的那几下（`line_lane` 连点一节）
               "lane_repeat",
               # 群聊、多人聊天里的事件：不处理（用户 12-26），只记有几条
               "group_skipped")


def _count(kind: str) -> None:
    """按天记一笔：这一次是**免费回覆**还是**计费推播**，以及失败是哪一种。

    为什么要有它：2026-09-23 用户问"几百人用，这个额度开销得起吗"，而当时**没有任何数据**
    能回答 —— 只有发送失败才写日志，成功的什么都不留。这里只往 Redis 记一个计数。
    """
    try:
        cache = frappe.cache()
        day = str(frappe.utils.now())[:10]
        cache.hincrby(cache.make_key(USAGE_HASH), f"{day}|{kind}", 1)
    except Exception:
        # 记账失败绝不能影响发送本身
        logger.warning("[line] 用量记账失败（不影响发送）", exc_info=True)


def usage(days: int = 31) -> dict:
    """读用量账：`{"2026-09-23": {"reply_ok": 12, "push_ok": 3, ...}}`。**只读**。

    `days<=0` 表示全给。给排查/估算用：免费回覆与计费推播的真实比例、令牌被拒的比例
    （那句"令牌到底多久过期"的疑问，答案就在 `reply_rejected` 上）。
    """
    try:
        cache = frappe.cache()
        # HINCRBY stores raw integers. RedisWrapper.hgetall would namespace the
        # key again and unpickle values, so use its native command counterpart.
        raw = cache.execute_command("HGETALL", cache.make_key(USAGE_HASH)) or {}
    except Exception:
        logger.warning("[line] 读用量账失败", exc_info=True)
        return {}
    out: dict = {}
    for key, value in raw.items():
        key = key.decode() if isinstance(key, bytes) else str(key)
        day, _sep, kind = key.partition("|")
        out.setdefault(day, {})[kind or "unknown"] = int(value or 0)
    if days and days > 0:
        keep = sorted(out)[-days:]
        out = {day: out[day] for day in keep}
    return out


def start_loading(user_id: str, seconds: int = 30) -> bool:
    """给对方看"正在输入"动画。短超时且失败不影响业务入队。

    重活（识别身份证、建单）开始之前叫一次，用户才知道系统在动 —— 老产品同一处也这么做。
    ⚠️ LINE 只接受 5~60 秒、且以 5 秒为步长的值；别的会被接口拒。这里先夹再对齐步长。
    """
    if not user_id or not can_send():
        return False
    step = int(seconds or 0) or 30
    step = max(5, min(60, step))
    step = min(60, max(5, (step // 5) * 5))
    try:
        resp = requests.post(
            "https://api.line.me/v2/bot/chat/loading/start",
            headers=_headers(),
            json={"chatId": user_id, "loadingSeconds": step},
            timeout=(1, 1),
        )
    except requests.RequestException:
        logger.warning("[line] loading animation unavailable", exc_info=True)
        return False
    if resp.status_code not in (200, 202):
        frappe.log_error(
            title="LINE loading 动画失败",
            message=f"{resp.status_code} {resp.text[:300]}",
        )
        return False
    return True


def start_loading_background(user_id: str, seconds: int = 30):
    """与 `start_loading` 发同一个请求，但在一个短线程里发，调用方不用等 LINE 来回（实测 0.3–0.7 秒）。

    返回 `wait()`：调用方在发出任何回复**之前**调用它（最多等 3 秒），免得动画请求晚于回复到达、
    回复之后又显示"正在输入"。令牌在调用线程里取好再交给线程，线程里不碰站点上下文与数据库。
    """
    if not user_id or not can_send():
        return lambda: False
    step = int(seconds or 0) or 30
    step = max(5, min(60, step))
    step = min(60, max(5, (step // 5) * 5))
    try:
        headers = _headers()
    except requests.RequestException:
        logger.warning("[line] loading animation unavailable: no channel token")
        return lambda: False
    outcome = {}

    def send():
        try:
            resp = requests.post(
                "https://api.line.me/v2/bot/chat/loading/start",
                headers=headers,
                json={"chatId": user_id, "loadingSeconds": step},
                timeout=(1, 1),
            )
            outcome["status"], outcome["text"] = resp.status_code, resp.text[:300]
        except requests.RequestException:
            outcome["status"] = 0

    thread = threading.Thread(target=send, name="line-loading", daemon=True)
    thread.start()

    def wait() -> bool:
        thread.join(3)
        status = outcome.get("status")
        if status in (200, 202):
            return True
        if not status:
            logger.warning("[line] loading animation unavailable")
            return False
        frappe.log_error(title="LINE loading 动画失败", message=f"{status} {outcome.get('text', '')}")
        return False

    return wait


# ── 等结果时的"正在输入"（用户 2026-10-24：要等结果的消息都显示 LINE 官方三个点，立即能回的不显示） ──
#
# 统一在 webhook 这一层做，不靠各处理器逐个记得调用（逐处排查会漏）：每个一对一的消息 / 按钮事件
# 开始处理时起一个计时，`FEEDBACK_DELAY` 秒内回了话就什么都不发；过了还没回，计时线程发一次
# loading 请求。发回复 / 推送之前先等这次请求落地，免得三个点出现在回复之后。
# 交给后台的活（识别）照旧在入队处自己叫 `start_loading`：webhook 返回之后的等待计时管不到。
# 按钮（富菜单、卡片）也走这个计时，不一到就发（12-16 实验栈实测，LINE 来回按线上反推 0.55 秒）：三个点本身要一个来回才
# 显示，回复又得等它落地，一到就发时秒回的菜单从 0.58 秒变 1.11 秒、三个点也不比原来的回复早；点菜单慢的那次是当场问 LINE
# 语言（`user_language` 现在不挡回复）。

FEEDBACK_DELAY = 0.6
FEEDBACK_SECONDS = 60
FEEDBACK_EVENTS = ("message", "postback")


def _feedback_begin(event: dict, delay: float = FEEDBACK_DELAY):
    """给这个事件起"超时才显示三个点"的计时；不需要（群组、没渠道、本机镜像）返回 None。

    `delay` 是还要等多久：在道里排过队的事件（`line_lane`）已经等过的那段要扣掉，排久了一开始就显示。"""
    source = event.get("source") or {}
    user_id = source.get("userId") or ""
    if event.get("type") not in FEEDBACK_EVENTS or source.get("type", "user") != "user" or not user_id:
        return None
    if not can_send() or mirroring():
        return None
    try:
        headers = _headers()
    except Exception:  # noqa: BLE001 —— 取不到令牌就不显示，不影响处理
        return None
    state = {"to": user_id, "lock": threading.Lock(), "settled": False, "sent": threading.Event(), "started": False}

    def fire():
        with state["lock"]:
            if state["settled"]:
                return
            state["started"] = True
        try:
            requests.post(
                "https://api.line.me/v2/bot/chat/loading/start",
                headers=headers,
                json={"chatId": user_id, "loadingSeconds": FEEDBACK_SECONDS},
                timeout=(1, 1),
            )
        except requests.RequestException:
            pass
        finally:
            state["sent"].set()

    state["timer"] = threading.Timer(max(0.0, delay), fire)
    state["timer"].daemon = True
    state["timer"].start()
    return state


def _feedback_settle(to: str = "") -> None:
    """要给这个人发消息了：没到时间就取消三个点；已经在发就等它落地（最多 3 秒），保证回复在三个点之后到。

    `to` 是推送对象：推给别人（通知另一位成员）不算回了这个人。回覆令牌只属于发事件的人，不用传。"""
    state = getattr(frappe.local, "pearnly_line_feedback", None)
    if not state or (to and to != state["to"]):
        return
    with state["lock"]:
        state["settled"] = True
        started = state["started"]
    state["timer"].cancel()
    if started:
        state["sent"].wait(3)


def _dispatch_with_feedback(event: dict, waited: float = 0.0) -> bool:
    """`waited`：这条事件在道里排了多少秒（三个点的计时从到达算起）。"""
    state = _feedback_begin(event, delay=FEEDBACK_DELAY - max(0.0, waited or 0.0))
    frappe.local.pearnly_line_feedback = state
    try:
        return _dispatch(event)
    finally:
        _feedback_settle()
        frappe.local.pearnly_line_feedback = None


def reply_sender(reply_token: str):
    """给后台线程用的回覆：令牌与请求头在调用线程里取好，返回 `send(messages) -> bool`，可在任何线程调用、只能用一次。

    用在"任务跑得久、免费回覆令牌快过期"时由计时线程先回一句（LINE：令牌收到后 1 分钟内有效、只能用一次）。
    线程里不碰站点上下文与数据库，也不记用量（`_count` 要站点上下文）。没有令牌或没配渠道 → 返回恒为 False 的 `send`。
    """
    if not reply_token or not can_send():
        return lambda messages: False
    try:
        headers = _headers()
    except requests.RequestException:
        logger.warning("[line] background reply unavailable: no channel token")
        return lambda messages: False
    lane = getattr(frappe.local, "pearnly_line_lane_mark", None)
    mark = lane["mark"] if lane else (lambda: None)

    def send(messages: list) -> bool:
        mark()  # 道里那条事件的「回过本人」（计时线程里发的兜底也算）
        try:
            resp = requests.post(
                "https://api.line.me/v2/bot/message/reply",
                headers=headers,
                json={"replyToken": reply_token, "messages": messages[:_BATCH_LIMIT]},
                timeout=TIMEOUT,
            )
        except requests.RequestException:
            logger.warning("[line] background reply failed")
            return False
        return resp.status_code == 200

    return send


def get_profile(user_id: str) -> dict:
    resp = requests.get(
        f"https://api.line.me/v2/bot/profile/{user_id}",
        headers=_headers(), timeout=TIMEOUT,
    )
    return resp.json() if resp.status_code == 200 else {}


# 平台有翻译的语言；LINE 给的是 BCP 47（`th`、`zh-Hant`、`en-US`、`ja`）。
USER_LANGUAGES = ("th", "zh", "en", "ja")
_LANGUAGE_TTL = 3600


def user_language(user_id: str, default: str | None = None) -> str:
    """这个 LINE 用户手机上 LINE App 的语言（用户 2026-09-26：LINE 里的字段与按钮跟着手机语言走）。

    问 LINE 的 profile（没同意隐私政策的用户不给这个字段），按一小时缓存，免得每个事件都多一次
    外部请求。问不到或不是平台有翻译的语言（如韩文）：已绑定账号的用账号语言（网页个人资料里选的，
    用户 2026-11-08），没绑定的退回 `default`，再没有就用站点系统语言。

    一小时过了不挡回复（12-16：隔一阵再点菜单，处理要多等一次 LINE 来回）：问过的语言另存 30 天，过期时先用它，
    同时排一个短任务去 LINE 重问（:func:`refresh_language`），下一条就用新的。从没问过的人照旧当场问。
    """
    if not user_id:
        return _fallback_language("", default)
    key = _LANGUAGE_KEY + user_id
    try:
        cached = frappe.cache.get_value(key)
        if cached:
            return cached if cached in USER_LANGUAGES else _fallback_language(user_id, default)
        known = frappe.cache.get_value(_LANGUAGE_KNOWN_KEY + user_id)
    except Exception:
        known = None
    if known:
        _refresh_language_later(user_id)
        return known if known in USER_LANGUAGES else _fallback_language(user_id, default)
    language = _ask_language(user_id)
    if language is None:
        return _fallback_language(user_id, default)  # 没问到（限流、网络）不记缓存，下一次再问。
    return language or _fallback_language(user_id, default)


_LANGUAGE_KEY = "pearnly:line:user-language:"
_LANGUAGE_KNOWN_KEY = "pearnly:line:user-language-known:"
_LANGUAGE_KEEP = 30 * 86400


def _ask_language(user_id: str):
    """问 LINE 这个人手机的语言并记缓存：平台有翻译的回语言码、没有的回 ""，问不到回 None（不记）。"""
    try:
        response = requests.get(f"https://api.line.me/v2/bot/profile/{user_id}",
                                headers=_headers(), timeout=TIMEOUT)
    except Exception:
        return None
    if response.status_code != 200:
        return None
    try:
        tag = str(response.json().get("language") or "").strip().lower()
    except ValueError:
        return None
    code = tag.split("-")[0]
    language = code if code in USER_LANGUAGES else ""
    try:
        frappe.cache.set_value(_LANGUAGE_KEY + user_id, language or "-", expires_in_sec=_LANGUAGE_TTL)
        frappe.cache.set_value(_LANGUAGE_KNOWN_KEY + user_id, language or "-", expires_in_sec=_LANGUAGE_KEEP)
    except Exception:
        pass
    return language


def _refresh_language_later(user_id: str) -> None:
    """排短任务重问语言；一个人同时只排一个。排不上就算了（下一条再排，最坏是当场问）。"""
    try:
        from pearnly_core.transaction.queue import enqueue_once

        enqueue_once("pearnly_core.line.refresh_language", queue="short", user_id=user_id,
                     job_id="pearnly-line-language:" + str(uuid.uuid5(uuid.NAMESPACE_URL, user_id)))
    except Exception:  # noqa: BLE001
        logger.warning("[line] 语言重问没排上", exc_info=True)


def refresh_language(user_id: str) -> None:
    """短队列任务：一小时缓存过了，去 LINE 重问这个人手机的语言（:func:`user_language`）。"""
    if user_id:
        _ask_language(user_id)


def _fallback_language(user_id: str, default: str | None) -> str:
    """手机语言用不上时：绑定账号的语言 → `default` → 站点系统语言 → 泰文。"""
    if user_id:
        try:
            from pearnly_core import line_binding

            account = line_binding.user_of(user_id)
            language = frappe.db.get_value("User", account, "language") if account else ""
        except Exception:
            logger.warning("[line] 读绑定账号的语言失败", exc_info=True)
            language = ""
        code = str(language or "").strip().lower().split("-")[0]
        if code in USER_LANGUAGES:
            return code
    return default or frappe.db.get_single_value("System Settings", "language") or "th"


def public_account() -> dict:
    """本站点这个官方号对外的身份：名字、Basic ID、加好友链接。

    为什么要问 LINE 而不是写进配置：Basic ID 是 LINE 那边的东西，抄进配置就会
    与真实账号漂移（换了官方号、改了 ID，页面还显示旧的，用户扫码加错人）。

    未配置渠道或问不到时**直接抛错**，不返回空壳 —— 一个 basic_id 为空的二维码
    比没有更糟：用户会以为是自己扫错了。

    注意：`pearnly_dms/operators/line_account.py` 里有一份面向花名册的同类实现
    （多一个本地生成的二维码，错误话术按 DMS 的键）。那份属于 DMS 的窗口，
    本次不动它；下次动 DMS 时把它改成调用本函数 + 自己补二维码。
    """
    if not is_configured():
        frappe.throw(_("The LINE channel is not configured for this account"))
    try:
        resp = requests.get("https://api.line.me/v2/bot/info",
                            headers=_headers(), timeout=TIMEOUT)
        resp.raise_for_status()
        info = resp.json()
    except (requests.RequestException, ValueError):
        frappe.throw(_("LINE could not be reached; please try again"))
    basic_id = str((info or {}).get("basicId") or "").strip()
    if not basic_id.startswith("@"):
        frappe.throw(_("LINE could not be reached; please try again"))
    return {
        "name": str(info.get("displayName") or basic_id),
        "basic_id": basic_id,
        "url": "https://line.me/R/ti/p/" + quote(basic_id, safe=""),
    }


class MediaTooLarge(ValueError):
    """The LINE media exceeds the caller's bounded download size."""


def download_message_content(message_id: str, *, max_bytes=20 * 1024 * 1024, session=None) -> bytes:
    """Stream media with a hard byte bound before buffering or decoding it.

    `session`：调用方自己持有的 `requests.Session`，用来复用到 LINE 下载服务器的连接（DMS 用）；不传照旧每次新建连接。

    偶发的断线、超时、5xx 隔一会儿再取（次数同 `CONNECT_RETRY_DELAYS`，时限见 `DOWNLOAD_RETRY_UNTIL`），不为一次抖动叫人重发
    （10 月 DNS 抖动，一次发 20 张常断一张）；再取一律用新连接，复用的空闲连接可能刚被 LINE 关掉。过期、无权（4xx）、超过大小、
    建连超时不再取。三个产品（收单、收款凭证、身份证）共用这一处。"""
    if not message_id:
        return b""
    started = time.monotonic()
    for delay in (*CONNECT_RETRY_DELAYS, None):
        last = delay is None
        try:
            content = _download_once(message_id, max_bytes, session)
            why = "HTTP 5xx"
        except requests.exceptions.ConnectTimeout:
            raise  # 已经等满一次建连时限：那边此刻连不上，再等一遍只会让人多等一分钟
        except requests.RequestException as exc:
            if last or time.monotonic() - started > DOWNLOAD_RETRY_UNTIL:
                raise
            content, why = None, type(exc).__name__
        if content is not None:
            return content
        if last or time.monotonic() - started > DOWNLOAD_RETRY_UNTIL:
            break
        logger.warning("[line] 取原件中断（%s），%.1f 秒后再取", why, delay)
        session = None
        time.sleep(delay)
    return b""  # 一直 5xx：同 4xx，取不到回空，由调用方照实说


def _download_once(message_id, max_bytes, session) -> "bytes | None":
    """取一次。4xx 回空；5xx 回 ``None``（过一会儿再取）；断线、超时照原样抛。"""
    with (session or requests).get(
        f"https://api-data.line.me/v2/bot/message/{message_id}/content",
        headers=_headers(), timeout=DOWNLOAD_TIMEOUT, stream=True,
    ) as resp:
        if resp.status_code >= 500:
            return None
        if resp.status_code != 200:
            frappe.logger("pearnly.line").warning("LINE media unavailable: HTTP %s", resp.status_code)
            return b""
        declared = resp.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise MediaTooLarge("LINE media size limit exceeded")
        # BytesIO 取值不再复制一份（原来 bytearray → bytes 两份）：生产镜像实测 40MB 峰值 +81MB → +41MB（11-11）
        data, size = io.BytesIO(), 0
        for chunk in resp.iter_content(65536):
            size += len(chunk)
            if size > max_bytes:
                raise MediaTooLarge("LINE media size limit exceeded")
            data.write(chunk)
        return data.getvalue()


# ── 事件幂等 ────────────────────────────────────────────────────────────────


def _claim_event(event_id: str, source: str) -> bool:
    """占坑。已经有这条事件就返回 False（不重复处理）。"""
    if not event_id:
        return True
    if frappe.db.exists(EVENT, event_id):
        return False
    doc = frappe.get_doc({
        "doctype": EVENT,
        "event_id": event_id,
        "source": source,
        "status": "processing",
    })
    doc.insert(ignore_permissions=True, set_name=event_id)
    frappe.db.commit()
    return True


def _finish_event(event_id: str, status: str, detail: str = "") -> None:
    if not event_id or not frappe.db.exists(EVENT, event_id):
        return
    frappe.db.set_value(EVENT, event_id, {"status": status, "detail": (detail or "")[:500]})
    frappe.db.commit()


# ── webhook 入口 ────────────────────────────────────────────────────────────


@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook():
    """租户站点自己的 LINE webhook 地址。

    地址形如 `http://<租户域名>:<端口>/api/method/pearnly_core.line.webhook`，
    填到该租户 LINE 后台的 Webhook URL。

    行为约定（照抄旧 DMS 已验证的经验）：
    - 验签失败 → 400（不是我们的渠道，直接拒）
    - 处理中出错 → **仍然回 200**。LINE 的重投是控制台开关、不归我们控，
      回非 200 只会让 LINE 判定 webhook 挂了并降级投递，救不回这一条；
      补救靠产品处理器自己回"请重发"。
    """
    body = frappe.request.get_data()
    signature = frappe.get_request_header("X-Line-Signature") or ""

    if not verify_signature(body, signature):
        frappe.log_error(title="LINE webhook 验签失败", message=f"channel={channel_id()}")
        frappe.local.response.http_status_code = 400
        return {"ok": False, "error": "bad_signature"}

    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as e:
        frappe.log_error(title="LINE webhook JSON 解析失败", message=str(e)[:400])
        frappe.local.response.http_status_code = 400
        return {"ok": False, "error": "bad_json"}

    from pearnly_core.line_lane import lane as line_lane

    # 一对一的事件只收件：落一行排进本人的道，提交后回 200，由道按到达序逐条处理（line_lane 模块头）。
    # 没有用户的事件（如账号关联失败）照旧当场处理。
    # 群聊、多人聊天里的一律不处理（用户 12-26）：不答话、不收图、不识别、不进任何产品流程，被拉进 / 移出群也一样。三个产品都从
    # 这里收件，只在这里拦；什么都不做就不怕重投，不落事件行（群里每句话都会来一条）。
    arrived = line_lane.utcnow()
    users: list = []
    for index, event in enumerate(payload.get("events") or []):
        if not line_lane.one_to_one(event):
            _count("group_skipped")
            continue
        user = line_lane.user_of(event)
        if user:
            # 同一请求里的几条差 1 微秒，保住请求内的先后；当场提交，后面当场处理的事件失败回滚时不冲掉它
            if line_lane.store(event, user, arrived + timedelta(microseconds=index)):  # loop-query: 一个 webhook 请求里的事件（LINE 一次投递有界，通常 1 条），每条各自幂等占坑
                frappe.db.commit()
                if user not in users:
                    users.append(user)
            continue
        event_id = event.get("webhookEventId") or ""
        if not _claim_event(event_id, source="line_webhook"):  # loop-query: 一个 webhook 请求里的事件（LINE 一次投递有界，通常 1 条），每条各自幂等占坑
            continue  # 重投的旧事件，跳过
        try:
            handled = _dispatch_with_feedback(event)
            _finish_event(event_id, "done" if handled else "ignored")  # loop-query: 一个 webhook 请求里的事件（LINE 一次投递有界，通常 1 条），每条各自幂等占坑
        except Exception as e:
            # 先回滚处理器做了一半的库内写，再记日志、记 failed（log_error 不提交，回滚在后会把它冲掉）
            frappe.db.rollback()
            frappe.log_error(
                title="LINE 事件处理失败",
                message=f"event={event_id}\nhandler={getattr(e, 'pearnly_line_handler', '')}\n{str(e)[:600]}",
            )
            _finish_event(event_id, "failed", str(e)[:400])  # loop-query: 一个 webhook 请求里的事件（LINE 一次投递有界，通常 1 条），每条各自幂等占坑
    for user in users:
        line_lane.start(user)  # loop-query: 这个请求里出现过的用户（有界），每人抢一次道

    return {"ok": True}


def _outbox_view(event: dict) -> bool:
    """【查看结果】（``a=line_outbox``，`line_ui.outbox`，三产品共用）：在产品处理器之前接，按先后翻页回本人待取箱里的。"""
    from pearnly_core.line_ui import outbox

    data = (event.get("postback") or {}).get("data") or ""
    user = (event.get("source") or {}).get("userId") or ""
    if event.get("type") != "postback" or not user or not outbox.is_view(data):
        return False
    previous = getattr(frappe.local, "lang", None)
    frappe.local.lang = user_language(user)
    try:
        with batch(user, event.get("replyToken") or ""):
            _batch()["outbox_shown"] = True  # 这一页就是箱子里按先后放出的：不再往前补（顺序不乱）
            reply(event.get("replyToken") or "", outbox.view(user))
    finally:
        frappe.local.lang = previous
    return True


def _dispatch(event: dict) -> bool:
    """把事件交给产品注册的处理器。**没有处理器就当作未处理**，不报错。

    产品通过 hooks 注册：
        pearnly_line_handlers = ["pearnly_dms.line.handlers.handle"]
    每个处理器签名 `handle(event: dict) -> bool`，返回 True 表示"这个事件我处理了"。
    多个处理器按注册顺序尝试，第一个返回 True 的就结束。
    """
    if _outbox_view(event):
        return True
    for path in frappe.get_hooks("pearnly_line_handlers") or []:
        try:
            handler = frappe.get_attr(path)
        except Exception as e:
            frappe.log_error(title="LINE 处理器加载失败", message=f"{path}: {e}"[:400])
            continue
        try:
            if handler(event):
                return True
        except Exception as e:
            # 不在这里记日志：调用方要先回滚处理器做了一半的写，日志在回滚之后记（log_error 不提交）
            try:
                e.pearnly_line_handler = path
            except Exception:  # noqa: BLE001
                pass
            raise  # The event receipt must record failure, never an ignored success.
    return False
