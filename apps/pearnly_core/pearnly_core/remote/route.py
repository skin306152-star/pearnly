"""一台电脑走哪条线：产品的机器通道（`remote.channel`），或只能远程控制的那张表（`remote.computers`）。按电脑编号的前缀分。"""
import frappe

from pearnly_core.remote import channel, computers


def _way(device):
    return computers if computers.ours(device) else channel.current()


def device_of(device_key) -> str:
    """这台电脑现在归哪条线。产品通道上用得了就用它的（顺手把只能远程控制的那一行转正）；用不了才用后者。会写库，只在 POST 里叫。"""
    proper = channel.current().device_of(device_key)
    own = computers.find(device_key)
    if proper and channel.current().usable(proper):
        computers.move(own, proper)
        return proper
    return own


def settle(row) -> bool:
    """只能远程控制的这台，是不是已经在产品通道上登记好了：是就转正，回 True。"""
    proper = channel.current().by_digest(row.channel_digest) if row.channel_digest else ""
    if not proper or not channel.current().usable(proper):
        return False
    computers.move(row.name, proper)
    return True


def register(device_key, label, moment) -> dict:
    """没有别的登记可用时，把这台电脑登记成只能远程控制。被管理员从「电脑」列表移除过的不收：那是有意移除的。"""
    way = channel.current()
    if device_of(device_key) and not computers.find(device_key):
        return {"status": "ready"}
    digest = way.digest_of(device_key)
    if not digest or way.retired(digest):
        return {"status": "removed"}
    made = computers.register(device_key, label, user=frappe.session.user, channel_digest=digest, moment=moment)
    computers.move(way.by_digest(digest), made["device"])  # 正式的那份登记失效了（登记的人都没了权限）：手机跟过来
    return {"status": "created", **made}


def info(names) -> dict:
    names = list(names)
    return {**channel.current().info([name for name in names if not computers.ours(name)]), **computers.info([name for name in names if computers.ours(name)])}


def send(device, request_key, params, actor) -> str:
    return computers.send(device, params, actor) if computers.ours(device) else channel.current().send(device, request_key, params, actor)


def state(device, request) -> tuple:
    return _way(device).state(request)


def take(device, request):
    return _way(device).take(request)


def drop(device, request) -> None:
    _way(device).drop(request)
