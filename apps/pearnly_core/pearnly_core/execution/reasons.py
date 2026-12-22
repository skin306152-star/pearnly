"""识别没成的原因码 → 给人看的那一句（多产品共用；词条 ``intake.error.<码>``，同录入工作台 ``intake-upload.js`` 的 ``code_text``）。

产品的识别记录上记的可能是一句话（识别时已按收单时的语言写好），也可能是识别队列的原因码（程序出错、排队超时……）。码不给人看：
有词条的说词条，没有的统一说「识别失败，请重试。」。
"""
import re

from frappe import _

# 模型账户被拒（没有额度、密钥失效、模型不可用）：我们这边的事，重试、重新上传都没用
UNAVAILABLE = "recognition_unavailable"
BALANCE = "insufficient_balance"
FAILED = "workflow_error"
_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*$")


def known(code) -> str:
    """这个码的词条；没有词条回空串。"""
    code = str(code or "").strip()
    for key in (f"intake.error.{code}", f"intake.error.{code.lower()}", code):
        text = _(key) if code else key
        if code and text != key:
            return str(text)
    return ""


def text(reason) -> str:
    """记下的原因（一句话或码）→ 给人看的一句；没有原因回空串。"""
    reason = str(reason or "").strip()
    if not reason:
        return ""
    return known(reason) or (str(_(f"intake.error.{FAILED}")) if _CODE.match(reason) else reason)
