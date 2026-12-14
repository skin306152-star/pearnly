"""LINE 里先发了文件、后选类型（多产品共用：ERP、Cowork 的 LINE 收单都按这一条做）。

上传前的几步没选完就发了图片 / PDF：以前只回「请先选择类型」一类的话，文件不留，选完还要再发一次（12-10 线上走查 O1）。
现在把这条消息的编号记进本人同一个上传会话（不下载、不识别、不扣费）；选完走到「上传」那一步时，由各产品按这组选择
逐张交识别，不再请用户上传。LINE 的原件按消息号取，会话 30 分钟有效，在 LINE 保存原件的期限之内。

会话正归别的流程（收款、识别后的追问之外的其他状态）时不动它，照旧不留：发一张图不能把正在做的另一件事冲掉。
"""
from typing import Optional

from pearnly_core import line_session

KEY = "held_files"
# 一次最多留这么多张：连发一整组照片照样都留；再多的按最后发的留（防一个会话无限变大）
LIMIT = 20
_MEDIA = ("image", "file")


def entry(message: dict) -> Optional[dict]:
    """LINE 消息里留得住的那几项；不是图片 / 文件、没有消息号 → None。"""
    message = message or {}
    if message.get("type") not in _MEDIA or not message.get("id"):
        return None
    item = {"id": str(message["id"]), "type": message["type"]}
    if message.get("fileName"):
        item["fileName"] = str(message["fileName"])
    return item


def hold(line_user_id: str, state: str, ttl_minutes: int, message: dict) -> Optional[dict]:
    """把这条文件记进本人 ``state`` 那个会话，返回记好后的载荷；会话归别的流程、或这条不是文件 → None（什么都不写）。"""
    item = entry(message)
    if not line_user_id or item is None:
        return None

    def change(current):
        if current and current.get("state") != state:
            return None
        payload = dict((current or {}).get("payload") or {})
        held = [old for old in payload.get(KEY) or [] if isinstance(old, dict) and old.get("id") != item["id"]]
        payload[KEY] = (held + [item])[-LIMIT:]
        return state, payload

    written = line_session.update_session(line_user_id, change, ttl_minutes=ttl_minutes)
    if not written or written.get("state") != state or not any(
            held.get("id") == item["id"] for held in (written.get("payload") or {}).get(KEY) or []):
        return None
    return dict(written.get("payload") or {})


def carry(old: dict, new: dict) -> dict:
    """从头问起（新载荷）时带上已经留着的文件。"""
    held = (old or {}).get(KEY)
    if held:
        new[KEY] = list(held)
    return new


def merge(payload: dict, current: dict) -> dict:
    """``payload`` 是早先读出的选择（如等账套目录时记下的那份）：把会话里此刻留着、它还没有的文件按先后补上，免得存回时盖掉。"""
    mine = [item for item in (payload or {}).get(KEY) or [] if isinstance(item, dict)]
    seen = {item.get("id") for item in mine}
    extra = [item for item in (current or {}).get(KEY) or [] if isinstance(item, dict) and item.get("id") not in seen]
    if mine or extra:
        payload[KEY] = (mine + extra)[-LIMIT:]
    return payload


def has(payload: dict) -> bool:
    return bool((payload or {}).get(KEY))


def take(payload: dict) -> list:
    """取走留着的文件（从载荷里删掉），按发来的先后，每项是交识别用的 LINE 消息 ``{id, type, fileName?}``。"""
    return [dict(item) for item in (payload.pop(KEY, None) or []) if isinstance(item, dict) and item.get("id")]
