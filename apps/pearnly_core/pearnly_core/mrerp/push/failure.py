"""导入（保存）抛出的错误 → 结论（四个执行器同一份，12-26 收成一处：`execute` / `receipt` / `stock` / `stock_form`）。

``sent``（导入请求发出过没有）为真时一律结果不明；为假才可能带 ``again``（怎么再试见 `push.again`）。
"""
from __future__ import annotations

from typing import Any, Dict

from pearnly_core.mrerp.push import again
from pearnly_core.mrerp.push.models import MRERPAccountInUseError, MRERPAuthError, MRERPBusinessError, MRERPTechnicalError
from pearnly_core.mrerp.session import SessionError
from pearnly_core.session_lock import SessionLockUnavailable

_CODES = {MRERPAccountInUseError: "ERR_MRERP_ACCOUNT_IN_USE", MRERPAuthError: "ERR_AUTH",
          MRERPBusinessError: "ERR_BUSINESS", MRERPTechnicalError: "ERR_TECHNICAL"}
KNOWN = (*_CODES, SessionLockUnavailable, SessionError)  # 其余是程序没料到的，执行器另记日志


def reason(error) -> str:
    """原因「码: 细节」（细节自己带着同一个码的不重复写）。"""
    if isinstance(error, SessionError):
        code = "ERR_MRERP_ACCOUNT_IN_USE" if error.code == "ERR_ACCOUNT_IN_USE" else error.code
    elif isinstance(error, SessionLockUnavailable):
        code = "ERR_SESSION_LOCK"
    else:
        code = _CODES.get(type(error)) or f"ERR_UNEXPECTED: {type(error).__name__}"
    text = str(error)
    return (text if text.startswith(code) else f"{code}: {text}")[:500]


def outcome(error, *, sent, menus=None, masters=None, recheck=None) -> Dict[str, Any]:
    out = {"status": "unknown" if sent else "failed", "reason": reason(error), "menus": menus or {}, "masters": masters or {}}
    if sent and recheck:
        out["recheck"] = recheck  # 去哪里找这一张（`push.recheck`）
    if not sent:
        if isinstance(error, SessionLockUnavailable):
            out["again"] = again.WAIT
        elif getattr(error, "temporary", False) is True:  # 出错处标的（`session.SessionError`）
            out["again"] = again.RETRY
    return out


__all__ = ["KNOWN", "outcome", "reason"]
