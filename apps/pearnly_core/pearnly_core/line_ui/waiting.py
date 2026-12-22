"""LINE 识别完、还没给本人看过卡的票：名单留到出卡为止，不跟着 30 分钟的会话一起没（多产品共用：ERP `integrations.line_questions`、
Cowork `line.ask`；12-22 限制整改 H10）。

为什么：排队与出卡进度只存在 LINE 会话里——会话到点，或中途点了收款（同一个会话换成别的流程），排着的票就永远不出卡，ERP 的网页和
CC 也列不出来，用户只能重发、再扣一次识别费。会话照旧 30 分钟（上传前的选择、在问的题过期重来），名单另存一份：

- 存在不淘汰的 Redis（`execution.state`，同待取箱 `line_ui.outbox`），一个 LINE 用户每个产品一份，不设期限、不设张数：每一张都是本人
  自己发的、已扣过费，出了卡（或取消、别处处理掉）就从名单里去掉。
- 产品在处理这个人的会话时先 :func:`listed` 把名单里会话没有的接回排队，存完会话再 :func:`save` 写成此刻还没出卡的那几张。
- 记下放进时的操作账号；这个 LINE 号换绑 / 解绑后不给新主人看（同待取箱）。
- 读写不成只记日志：名单是兜底，不挡这次回复。
"""
import json
import logging

from pearnly_core.line_ui import outbox

logger = logging.getLogger(__name__)

_KEY = "pearnly:line:waiting:"


def _full(client, flow, line_user_id) -> str:
    return client.make_key(f"{_KEY}{flow}:{line_user_id}")


def _rows(flow, line_user_id) -> list:
    raw = None
    if line_user_id:
        client = outbox._store()
        raw = client.execute_command("GET", _full(client, flow, line_user_id))
    found = json.loads(raw.decode() if isinstance(raw, bytes) else raw) if raw else []
    return [row for row in found if isinstance(row, dict) and row.get("name")]


def listed(flow, line_user_id) -> list:
    """这个人还没出卡的票 ``[{"name", …放进时带的}]``，按先后；放进时的账号不是此刻绑定的那个的不列。"""
    try:
        rows = _rows(flow, line_user_id)
        if not rows:
            return []
        account = outbox._account(line_user_id)
        return [row for row in rows if not row.get("by") or row["by"] == account]
    except Exception:  # noqa: BLE001 —— 读不到就这次不接，名单还在
        logger.warning("[line waiting] could not read", exc_info=True)
        return []


def save(flow, line_user_id, rows) -> bool:
    """名单写成 ``rows``（``[{"name", …}]``）：此刻还没出卡的全部；空的删掉。会话存好之后调。"""
    if not line_user_id:
        return False
    try:
        client = outbox._store()
        full = _full(client, flow, line_user_id)
        by = outbox._acting()
        kept = [{**row, "by": row.get("by") or by} for row in rows or () if row.get("name")]
        if kept:
            client.execute_command("SET", full, json.dumps(kept, ensure_ascii=False, default=str))
        else:
            client.execute_command("DEL", full)
        return True
    except Exception:  # noqa: BLE001 —— 写不成：旧名单留着，最多把出过的卡再出一次，不会丢
        logger.warning("[line waiting] could not save", exc_info=True)
        return False


__all__ = ["listed", "save"]
