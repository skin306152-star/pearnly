"""流程用例：Cowork 版 CC「单据」引导在没定月份的对话里打开（D-96）。走法见 `cc_guide_no_month_lib.py`，备数见 `cowork_cc_guide_maint_lib.py`。"""
from __future__ import annotations

import cc_guide_no_month_lib as lib
import cowork_cc_guide_maint_lib as documents

TITLE = "Cowork 版 CC「单据」引导：对话没定月份时在卡上问，答了选择器跟着变、清单与搜索都有单；中途改月份，清单跟着换（D-96）"


def prepare(lab, manifest):
    params = documents.prepare(lab, manifest, "documents", "chat")
    lib.blank(lab, manifest, params["session"])
    return {**params, "month": documents.MONTH}


def steps(params, camera_code=None):
    return lib.steps(params, params["number"])


judge = lib.judge


def verify(lab, manifest, params, camera_code=None):
    return lib.verify(lab, manifest, params["session"])


cleanup = documents.cleanup
