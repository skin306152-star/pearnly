"""一批单一起判定时，同样的读取与整理只做一次（纯函数层，不依赖框架；写账前置判定 ``write_precheck.products.check`` 打开）。

一张引导卡上一百多张票通常写同一份账套：每张各读一遍连接与主档、把上万条主档复制几遍、把几千个对方名称重新归一一遍，
176 张要 50 多秒（12-22 实验栈，主档按真实规模）。判定规则不变，只是同一批里复用。

- :func:`reading`：打开这一批的范围，只看不写的判定才开；范围结束就全丢，不跨请求、不跨线程、不常留内存；
- :func:`once`：``key`` 相同只算一次；不在范围里照常现算；
- :func:`derived`：从一份主档（列表或整份）整理出来的东西（有效行、按税号的索引……）按那个对象记；不在范围里照常现算。

复用的主档各张票共用同一份：范围里只许读，不许改（`tests/test_precheck_batch.py` 判完核主档原样）。
"""
import contextlib
import threading
from copy import deepcopy

_HERE = threading.local()


@contextlib.contextmanager
def reading():
    """嵌套时共用外面那一层。"""
    if getattr(_HERE, "memo", None) is not None:
        yield
        return
    _HERE.memo = {}
    try:
        yield
    finally:
        _HERE.memo = None


def active() -> bool:
    return getattr(_HERE, "memo", None) is not None


def once(key, load):
    """出错不记（下一张照常现算）。"""
    memo = getattr(_HERE, "memo", None)
    if memo is None:
        return load()
    if key not in memo:
        memo[key] = load()
    return memo[key]


def forget(kind):
    """这一类（``key`` 的第一项）记下的不再算数：读到一半对方改了。"""
    memo = getattr(_HERE, "memo", None) or {}
    for key in [key for key in memo if key[0] == kind]:
        del memo[key]


def copied(endpoint):
    """推送目标的深拷贝；一批单一起判定时，配置里的整份主档（``reported_*``）各张共用、不复制。"""
    config = endpoint.get("config") if active() and isinstance(endpoint, dict) else None
    shared = {id(value): value for key, value in (config or {}).items() if str(key).startswith("reported_")}
    return deepcopy(endpoint, shared)


def derived(value, what, build):
    """``value`` 一并记住：范围里它不会被回收，编号不会被别的列表顶用。"""
    if not active() or not isinstance(value, (list, dict)):
        return build()
    return once(("derived", what, id(value)), lambda: (value, build()))[1]
