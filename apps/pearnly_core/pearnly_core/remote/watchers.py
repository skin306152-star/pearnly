"""哪些账号在一台电脑上开过「远程控制」那一页：绑定或连接变了要告诉它们。只记账号，一天没人再开就自己没了。"""
from pearnly_core.execution import state

KEEP_SECONDS = 24 * 3600


_NAME = "remote-watchers:"


def add(device, user) -> None:
    store = state.store()
    store.sadd(_NAME + device, user)  # sadd / smembers 自己加站点前缀，expire 不加
    store.expire(store.make_key(_NAME + device), KEEP_SECONDS)


def of(device) -> set:
    store = state.store()
    return {user.decode() if isinstance(user, bytes) else user for user in store.smembers(_NAME + device)}
