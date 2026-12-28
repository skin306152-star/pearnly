# -*- coding: utf-8 -*-
"""LINE 上要等结果的动作：先显示 LINE 自带的三个点，结果到了用这次的回复令牌回结果；等不到回兜底（用户 11-22）。

多产品共用（ERP、Cowork、DMS；DMS 11-23 起由 `pearnly_dms.line.out` 接入，原来的 `_SlowReply` 已删）。用户 11-22：「LINE 这边全部会触发执行状态
的指令都要优先用 LINE 原生的状态，我们的文案才是兜底」。评估：docs/work/2026-11-22-line-save-result-评估.md。

一个动作一个键（产品自己起，如 ``erp:doc:<单据>``）：

- :func:`start`（webhook 里、交单之后）：发 loading（`line.start_loading`，开满 LINE 允许的 60 秒），在不淘汰的
  Redis（`execution.state`，键按站点加前缀）记「待回」（带回复令牌，约 70 秒过期），再起一个 :data:`Timer` 计时线程；到点原子取走
  「待回」（GETDEL），取到才用这张令牌回兜底消息（「录入中」+【查看结果】之类）。兜底消息在 start 时、请求上下文里翻译好建好，
  计时线程里不碰站点上下文与数据库。
- :func:`settle`（结果落库那一刻，请求或后台任务里都行）：原子取走「待回」，取到就用同一张令牌回结果；取不到（计时线程已回过兜底、
  或没在等）回 False。同一动作只回一次，令牌只用一次：两边都靠同一个 GETDEL，谁先取到谁回。
- 结果落库的地方常常不在发起人的身份里（电脑的回执请求、每分钟的轮询），也拼不出这个人那句话：:func:`start` 带 ``resume``（产品
  的函数路径与参数）与 ``topics``，落库处调 :func:`wake`（按键）或 :func:`wake_topic`（按主题，如共用机器通道的请求号）；有人在等
  就排一个短任务 :func:`resume`：按发起人的身份与语言调产品的函数，回了消息就 :func:`settle`，回 None（还没好）就继续等。
- 结果可能就在登记的前后落库（12-28 D-198：保存后立刻停下的单等满 55 秒）。两头各守一条，才不会都错过：落库处**提交之后**才看有没有人在等
  （:func:`wake`）；登记的一方 :func:`start` 之后必须接 :func:`recheck`，**登记之后**另起读视图再看一次。于是要么落库处看得到登记，要么再看的
  这一次看得到结果。`tests/test_line_receipt.py` 守住每个登记了 ``resume`` 的 ``start`` 都接了它。

为什么不用 ``frappe.enqueue`` 排一个睡等的任务、或排一个延时任务：锁定版 Frappe 的 worker 关了 RQ 的定时投递
（``background_jobs.py`` 的 ``with_scheduler=False``），调度器最快按分钟轮询，做不了秒级的兜底；睡等又要占一个 short 进程
（原来收款放行就是这样占着等）。计时线程只占一个线程栈，不占请求槽与队列；网页进程在等待期间重启，计时线程丢失 → 这一单不回兜底，
结果仍在落库时回（令牌还有效时），否则人在网页 / 下次操作看到状态（评估第 8 栏，记录、不另补）。

LINE 规则（官方文档）：回复令牌只能用一次（用过的会被拒），收到后约 1 分钟内有效；loading 只在一对一聊天里显示，新消息到达或到时
就消失。

兜底之后（12-03 NLT #6：收款写了 331 秒，兜底「录入中」之后失败了也没人知道，收款员以为已入账）：:func:`start` 带 ``owed``（产品的
函数路径，参数同 ``resume``）的，回了兜底就记一张「欠条」（:data:`OWED_SECONDS`）。之后落库处 :func:`wake` 时没人在等、但欠着，
就排 :func:`resume_owed`：按发起人的身份与语言调 ``owed``——回消息就**推送**一次（计费，只给失败 / 结果不明 / 退回这类要人知道的，
由产品判；带按键算的 ``X-Line-Retry-Key`` 去重；登记在 `line.PUSH_ALLOWED` 的 ``saved-result-late``，用户 12-18 定的例外）并销账；
回 ``{"hold": [...]}`` 是有结论不用推（如成功，12-18）：进本人的待取箱（`line_ui.outbox`），下次在 LINE 里有动作时告诉，销账；
回 ``[]`` 是有结论、别处会告诉（如收款下次进入时列），销账；回 None 是还没结论，欠条留着。欠条与「待回」各取各的（GETDEL），同一个结果不会既回复又推送。
"""
import contextlib
import json
import logging
import secrets
import threading
import time

import frappe

logger = logging.getLogger(__name__)

# 原生动画到头前才兜底（用户 11-23：「到达官方原生动画还未结果才触发我们的兜底」）。LINE 不通知动画结束，计时仍由这里做：
# loading 开满 60 秒，兜底在第 55 秒发——11-23 三星真机同一回复令牌 55 秒仍送达，是实测最晚点
WAIT_SECONDS = 55
LOADING_SECONDS = 60  # LINE loading 的上限（5–60、步长 5）
LIFE_SECONDS = 70  # 「待回」在 Redis 里留多久：比令牌有效期略长，过了就当没在等
WATCH_SECONDS = 10 * 60  # :func:`watch` 的等待留多久（没有令牌，不受 1 分钟限制）
_KEY = "pearnly:line:receipt:"
_TOPIC = "pearnly:line:receipt-topic:"
_OWED = "pearnly:line:receipt-owed:"
_TURN = "pearnly:line:receipt-turn:"  # 此刻谁在算这个动作的结果（:func:`_turn`）
TURN_SECONDS, TURN_WAIT_SECONDS = 60, 15
OWED_SECONDS = 7 * 86400  # 欠着的结果最多等多久（同收款「上次之后的结果」只看 7 天）
# 计时器可注入（离线测试换成不睡的假计时器）：签名同 ``threading.Timer(seconds, function)``，要有 ``daemon`` 与 ``start()``
Timer = threading.Timer


def _store():
    from pearnly_core.execution import state

    return state.store()


def _line():
    from pearnly_core import line

    return line


def _decode(raw):
    if raw is None:
        return None
    try:
        return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except (ValueError, AttributeError):
        return None


def start(key, line_user_id, reply_token, fallback_messages, wait=None, *, resume="", args=None,
          topics=(), user=None, owed="", expect=False) -> bool:
    """开始等这个动作的结果（见模块说明）。没有令牌或没有键回 False，什么都不做（调用方照旧当场回）。

    ``resume``：产品的函数路径（``fn(**args) -> list | None``，在发起人 ``user``（缺省当前会话用户）的身份与当前语言里跑），
    结果落库时 :func:`wake` / :func:`wake_topic` 排它；``topics``：落库处按主题叫醒用的名字；``owed``：回了兜底之后结论才到时
    调的产品函数（同签名，回要推送的消息 / ``[]`` 不推 / None 还没结论，见模块说明）。"""
    if not key or not reply_token:
        return False
    wait = int(wait or WAIT_SECONDS)
    if expect:
        from pearnly_core.line_ui import outbox

        outbox.expect(line_user_id, key)  # 期间点【查看结果】回「录入中」（12-18）
    line = _line()
    try:
        line.start_loading(line_user_id, LOADING_SECONDS)
    except Exception:  # noqa: BLE001 —— 三个点出不来只是少了等待的样子，不挡后面
        logger.warning("[line receipt] loading unavailable", exc_info=True)
    try:
        client = _store()
        full = client.make_key(_KEY + key)
        owed_full = client.make_key(_OWED + key)
        mark = secrets.token_hex(8)
        client.delete(owed_full)  # 同一个动作重新开始：上一轮的欠条作废（这一轮自己回或自己欠）
        client.set(full, json.dumps({
            "token": reply_token, "to": line_user_id or "", "mark": mark, "resume": resume or "", "args": args or {},
            "user": user or getattr(getattr(frappe, "session", None), "user", "") or "", "owed": owed or "",
            "lang": getattr(frappe.local, "lang", None) or ""}, ensure_ascii=False, default=str), ex=LIFE_SECONDS)
        for topic in topics or ():
            _join(client, _TOPIC + topic, key, LIFE_SECONDS)
    except Exception:  # noqa: BLE001 —— 记不下就当场回兜底：不能让人什么都收不到
        logger.warning("[line receipt] could not note the wait", exc_info=True)
        return line.reply(reply_token, list(fallback_messages or ()))
    send = line.reply_sender(reply_token)
    messages = list(fallback_messages or ())

    def fire():
        if owed:
            # 先记欠条、再取「待回」：结论恰在这一刻落库时，落库处看得到欠条（:func:`resume` 取不到「待回」就按欠条推）
            try:
                peeked = _decode(client.get(full))
                if peeked and peeked.get("mark") == mark:
                    client.set(owed_full, json.dumps({**peeked, "token": ""}, ensure_ascii=False, default=str),
                               ex=OWED_SECONDS)
            except Exception:  # noqa: BLE001 —— 记不下就和以前一样：下次进入或点【查看结果】时告诉
                logger.warning("[line receipt] could not note the owed result")
        try:
            raw = client.getdel(full)
        except Exception:  # noqa: BLE001
            logger.warning("[line receipt] fallback could not read the wait")
            return
        found = _decode(raw)
        if not found:
            if owed:
                _drop(client, owed_full)  # 结果先到、已由 settle 回过：不欠
            return  # 结果先到、已由 settle 回过
        if found.get("mark") != mark:
            # 同一个键又开始了一轮（又点了一次）：那一轮的「待回」还给它，由它自己的计时器或结果去回
            try:
                client.set(full, raw, ex=LIFE_SECONDS, nx=True)
            except Exception:  # noqa: BLE001
                pass
            return
        send(messages)  # 回了兜底：欠条（上面先记的，令牌已去掉）留着，结论到了由 :func:`resume_owed` 推一次

    timer = Timer(wait, fire)
    timer.daemon = True
    timer.start()
    return True


def _join(client, name, key, life) -> None:
    """把这个动作挂到主题下：主题集合只延长、不缩短过期（同一主题上既有 10 分钟的 :func:`watch`，又有 70 秒的 :func:`start`，
    后来的短的不能把前面长的挤掉，12-03 审查）。"""
    # Frappe `RedisWrapper` 的 sadd / smembers 自己加站点前缀（传不带前缀的名）；expire / ttl 是 redis 原生的，要传完整键
    # （12-04 窗口12 查出：原来都传 make_key 后的键，集合加了两层前缀、过期落在另一个键上，从没真设上）
    client.sadd(name, key)
    full = client.make_key(name)
    ttl = getattr(client, "ttl", None)
    left = ttl(full) if callable(ttl) else None
    if not isinstance(left, int) or left < life:
        client.expire(full, life)


def watch(key, line_user_id, *, resume, args=None, topics=(), user=None, life=WATCH_SECONDS) -> bool:
    """不回复的等待（12-03 E11-B：识别完那一刻手里没有回复令牌）：记下 ``resume`` 与 ``topics``，落库处 :func:`wake` /
    :func:`wake_topic` 照样排 :func:`resume`；没有令牌，:func:`settle` 不回，产品的函数自己推送并 :func:`forget`、回 None。
    不显示三个点、没有兜底计时：兜底由产品自己做（下次这个人有动作时）。记不下回 False（调用方照旧当场出）。"""
    if not key or not resume:
        return False
    try:
        client = _store()
        client.set(client.make_key(_KEY + key), json.dumps({
            "token": "", "to": line_user_id or "", "mark": secrets.token_hex(8), "resume": resume, "args": args or {},
            "user": user or getattr(getattr(frappe, "session", None), "user", "") or "",
            "lang": getattr(frappe.local, "lang", None) or ""}, ensure_ascii=False, default=str), ex=int(life))
        for topic in topics or ():
            _join(client, _TOPIC + topic, key, int(life))
    except Exception:  # noqa: BLE001
        logger.warning("[line receipt] could not note the watch", exc_info=True)
        return False
    return True


def _take(key):
    try:
        client = _store()
        return _decode(client.getdel(client.make_key(_KEY + key)))
    except Exception:  # noqa: BLE001
        logger.warning("[line receipt] could not take the wait", exc_info=True)
        return None


def _peek(key):
    try:
        client = _store()
        return _decode(client.get(client.make_key(_KEY + key)))
    except Exception:  # noqa: BLE001
        return None


def pending(key) -> bool:
    """这个动作此刻还在等结果（还没回过结果、也没回过兜底）。"""
    return bool(key) and _peek(key) is not None


def settle(key, messages) -> bool:
    """结果到了：原子取走「待回」，取到就用同一张令牌回 ``messages``（回复成功回 True）；取不到回 False（已回过兜底或没在等）。"""
    if not key or not messages:
        return False
    found = _take(key)
    if not found or not found.get("token"):
        return False
    return bool(_line().reply(found["token"], _with_question(found.get("to"), list(messages)[:5])))


def _with_question(line_user_id, messages) -> list:
    """后台结果末尾重带这个人在等答的题（`line_ui.question`）。"""
    from pearnly_core.line_ui import question

    return question.attach(line_user_id, messages)


def claim(key, line_user_id="") -> str:
    """结果到了、要自己拼回复的（后台任务里要按原样走产品的问答）：原子取走「待回」，回还能用的回复令牌（计时线程已回过兜底、
    没在等回 ``""``）。同时销掉 :func:`start` ``expect`` 的「在做」登记。"""
    found = _take(key) if key else None
    from pearnly_core.line_ui import outbox

    outbox.done(line_user_id or (found or {}).get("to") or "", key)
    return str((found or {}).get("token") or "")


def deliver(key, line_user_id, messages, reply_token="", *, lasting=True) -> bool:
    """结果到了（12-18 触发式）：还在等就用那次的回复令牌回（:func:`claim`）；兜底已回过、没在等的进本人的待取箱（`line_ui.outbox`），
    不推送。这次回了、本人还有别的在做（几张共用一张令牌时），回话末尾带上「录入中」+【查看结果】。``reply_token``：没开始等的旧任务带来的令牌。
    ``lasting=False``：同一结果在网页列表里看得到（Cowork 识别），箱子里的过期规则见 `line_ui.outbox` 文件头；默认不过期。"""
    from pearnly_core.line_ui import outbox

    messages = [message for message in (messages or ()) if message]
    token = claim(key, line_user_id) if key else reply_token
    if not messages:
        return True
    first, rest = messages[:5], messages[5:]
    if token and not rest:
        first = _with_question(line_user_id, first)  # 进待取箱的不带：放出时那次回复自己重带
    if token and not rest and len(first) < 5 and not (isinstance(first[-1], dict) and first[-1].get("quickReply")) \
            and outbox.expecting(line_user_id):
        first = first + outbox.waiting_messages()
    if token and _line().reply(token, first):
        return outbox.hold(line_user_id, rest, lasting=lasting) if rest else True
    return outbox.hold(line_user_id, messages, lasting=lasting)


def forget(key) -> bool:
    """这个动作做完了、没有要回的话（产品自己什么都不说）：取走「待回」，计时线程到点取不到就不回兜底。取到回 True。"""
    return bool(key) and _take(key) is not None


def recheck(key, look=None) -> None:
    """:func:`start` 登记好之后必须接着调：结果可能就在登记前后落了库，那时叫醒的一方还看不到有人在等（D-198）。

    先提交，结束登记之前就开着的读视图（可重复读：不结束就还是看到「排队中」）。``look``：当场再看一次的产品函数，回消息就用这张令牌回，
    回 None / 空接着等；出错记日志、照旧等叫醒或兜底（要等的那件事已经落库，不让这一步把整条事件弄失败）。不给 ``look``（接着回的那一步
    要在本人的串行块里从头走）就排一次 :func:`resume`，由它判好没好。调用方保证此刻没有不该提交的写。"""
    frappe.db.commit()
    if look is None:
        _wake(key)
        return
    # 不等：叫醒的短任务已经在算的，由它回（它看得到的不比这里旧）；这里可能拿着本人的串行锁，等它会互相等
    with _turn(key, wait=0) as mine:
        if not mine or not pending(key):
            return
        try:
            messages = look()
        except Exception:  # noqa: BLE001
            frappe.db.rollback()
            frappe.log_error(title="LINE receipt recheck failed", message=frappe.get_traceback()[-1500:])
            return
        if messages:
            settle(key, messages)


@contextlib.contextmanager
def _turn(key, wait=TURN_WAIT_SECONDS):
    """同一个动作的结果同一时刻只让一边算（登记的一方再看一次、叫醒排的短任务，可能几件）：算结果会出新卡、出题，两边各出一份，回出去的
    那份可能已被另一份作废。拿到回 True；``wait`` 秒内拿不到回 False。Redis 出错当拿到了（同没有这一层时）。"""
    mark, held = secrets.token_hex(8), True
    try:
        client = _store()
        full = client.make_key(_TURN + key)
        until = time.monotonic() + wait
        while not client.set(full, mark, ex=TURN_SECONDS, nx=True):
            if time.monotonic() >= until:
                held = False
                break
            time.sleep(0.1)
    except Exception:  # noqa: BLE001
        logger.warning("[line receipt] could not take the turn", exc_info=True)
        yield True
        return
    try:
        yield held
    finally:
        try:
            raw = client.get(full) if held else None
            if (raw.decode() if isinstance(raw, bytes) else raw) == mark:
                client.delete(full)
        except Exception:  # noqa: BLE001 —— 到点自己消失
            pass


def wake(key) -> None:
    """结果落库处叫（同一事务里即可）：**提交之后**才看有没有人在等（提交之前看，看过之后、提交之前登记的人就两头都错过，D-198）。
    有人在等、登记了 ``resume`` 就排短任务 :func:`resume`；没人在等、但回过兜底欠着结果（:func:`owes`）就排 :func:`resume_owed`。"""
    if key:
        after_commit(lambda: _wake(key))


def _wake(key) -> None:
    found = _peek(key)
    if found and found.get("resume"):
        job = "resume"
    elif owes(key):
        job = "resume_owed"
    else:
        return
    try:
        frappe.enqueue(f"pearnly_core.line_ui.receipt.{job}", queue="short", enqueue_after_commit=True, key=key)
    except Exception:  # noqa: BLE001 —— 结果已经落库：叫不醒只是等到兜底，不让落库的一方报错
        logger.warning("[line receipt] could not queue the answer", exc_info=True)


def _drop(client, name):
    try:
        client.delete(name)
    except Exception:  # noqa: BLE001
        pass


def owes(key) -> bool:
    """这个动作回过兜底、结论还没告诉（欠条在）。"""
    try:
        client = _store()
        # 不用 ``exists``：Frappe 的 ``RedisWrapper.exists`` 自己再加一次站点前缀，传完整键永远查不到（12-04 真机 #5）
        return bool(key) and client.get(client.make_key(_OWED + key)) is not None
    except Exception:  # noqa: BLE001
        return False


def drop_owed(key) -> bool:
    """结论已经用别的方式告诉了本人（点了【查看结果】、进入时列了「上次之后的结果」）：销掉欠条，不再推送。"""
    try:
        client = _store()
        return bool(key) and bool(client.delete(client.make_key(_OWED + key)))
    except Exception:  # noqa: BLE001
        return False


def retry_key(key, messages) -> str:
    """推送的去重键（LINE 要 UUID）：同一个动作、同样的消息只算一条（短任务重跑、回执重发）。"""
    import uuid

    body = json.dumps(list(messages or ()), ensure_ascii=False, sort_keys=True, default=str)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"pearnly-line-owed:{key}:{body}"))


def resume_owed(key):
    """（短任务）回过兜底、欠着结果：原子取走欠条，按发起人的身份与语言调产品的 ``owed``——回消息就推送并销账，回 ``[]`` 销账，
    回 None（还没结论）或出错把欠条放回去。"""
    from pearnly_core.execution import language

    if not key:
        return
    try:
        client = _store()
        full = client.make_key(_OWED + key)
        raw = client.getdel(full)
    except Exception:  # noqa: BLE001
        logger.warning("[line receipt] could not take the owed result", exc_info=True)
        return
    found = _decode(raw)
    if not found or not found.get("owed") or not found.get("to"):
        return
    previous = frappe.session.user
    done = False
    try:
        if found.get("user"):
            frappe.set_user(found["user"])
        with language.use(found.get("lang") or ""):
            messages = frappe.get_attr(found["owed"])(**(found.get("args") or {}))
            if messages is None:
                return
            if isinstance(messages, dict):
                # 有结论、不用推（成功等，12-18）：进本人的待取箱，他下次在 LINE 里有动作时告诉。保存过的单据 / 收款在网页列表里
                # 看得到同一结论，所以会过期（`line_ui.outbox` 文件头）
                from pearnly_core.line_ui import outbox

                done = outbox.hold(found["to"], list(messages.get("hold") or ()), lasting=False)
                return
            # 失败 / 结果不明：推送一次（登记的例外，`line.PUSH_ALLOWED`）。推不出去（网络）：欠条放回去，下次落库再推（去重键相同）
            done = not messages or bool(_line().push(found["to"], _with_question(found["to"], list(messages)[:5]),
                                                     retry_key=retry_key(key, messages), allow="saved-result-late"))
    except Exception:  # noqa: BLE001 —— 拼不出就留着欠条，下次落库再试；记日志
        frappe.db.rollback()
        frappe.log_error(title="LINE owed result failed", message=frappe.get_traceback()[-1500:])
    finally:
        frappe.set_user(previous)
        if not done:
            try:
                client.set(full, raw, ex=OWED_SECONDS, nx=True)
            except Exception:  # noqa: BLE001
                logger.warning("[line receipt] could not put the owed result back")


def wake_topic(topic) -> None:
    """按主题叫醒（如共用机器通道读好了一件请求）：提交之后主题下还在等的动作逐个叫（同 :func:`wake`）。"""
    if topic:
        after_commit(lambda: _wake_topic(topic))


def _wake_topic(topic) -> None:
    try:
        client = _store()
        keys = client.smembers(_TOPIC + topic) or ()  # RedisWrapper 自己加站点前缀（同 :func:`_join`）
    except Exception:  # noqa: BLE001 —— 叫不醒只是等到兜底，不影响落库本身
        logger.warning("[line receipt] could not read the topic", exc_info=True)
        return
    for key in keys:
        _wake(key.decode() if isinstance(key, bytes) else key)


def resume(key):
    """（短任务）按发起人的身份与语言调产品的函数；回了消息就 :func:`settle`，回 None 就继续等（落库处下次再叫，或到点回兜底）。
    别的一边正在算（:func:`_turn`）就等它算完：它回了的，这里就没有在等的了。"""
    with _turn(key):
        frappe.db.commit()  # 等的这会儿别的一边可能刚落了库：从新的读视图开始（短任务开头，没有没提交的写）
        _resume(key)


def _resume(key):
    from pearnly_core.execution import language

    found = _peek(key)
    if not found or not found.get("resume"):
        if owes(key):
            resume_owed(key)  # 排队这会儿计时线程回了兜底、记了欠条：按欠条走
        return
    previous = frappe.session.user
    late = False
    try:
        if found.get("user"):
            frappe.set_user(found["user"])
        with language.use(found.get("lang") or ""):
            messages = frappe.get_attr(found["resume"])(**(found.get("args") or {}))
            if messages:
                late = not settle(key, messages)  # 取不到「待回」：刚回过兜底
                if late and not owes(key):
                    from pearnly_core.line_ui import outbox

                    outbox.hold(found.get("to") or "", list(messages))  # 兜底之后才好、又不欠：进待取箱，下次动作时告诉（12-18）
    except Exception:  # noqa: BLE001 —— 拼不出结果就等兜底；记日志
        frappe.db.rollback()
        frappe.log_error(title="LINE receipt resume failed", message=frappe.get_traceback()[-1500:])
    finally:
        frappe.set_user(previous)
    if late and owes(key):
        resume_owed(key)


def after_commit(function) -> None:
    """落库处用：事务提交之后再做（回执还没提交就回了「成功」，回滚了就错了）。没有提交钩子（离线替身）就当场做。"""
    hooks = getattr(getattr(frappe, "db", None), "after_commit", None)
    if hooks is not None and hasattr(hooks, "add"):
        hooks.add(function)
    else:
        function()


__all__ = ["LIFE_SECONDS", "OWED_SECONDS", "Timer", "WAIT_SECONDS", "LOADING_SECONDS", "after_commit", "claim", "deliver", "drop_owed",
           "forget", "owes",
           "pending", "recheck", "resume", "resume_owed", "retry_key", "settle", "start", "wake", "wake_topic", "watch", "WATCH_SECONDS"]
