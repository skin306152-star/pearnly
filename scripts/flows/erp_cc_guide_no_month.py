"""流程用例：ERP 版 CC「单据」引导在没定月份的对话里打开（D-96）。走法见 `cc_guide_no_month_lib.py`，备数见 `erp_cc_guide_documents_lib.py`。"""
from __future__ import annotations

import cc_guide_no_month_lib as lib
import erp_cc_guide_documents_lib as documents

TITLE = "ERP 版 CC「单据」引导：对话没定月份时在卡上问，答了选择器跟着变、清单与搜索都有单；中途改月份，清单跟着换（D-96）"


def prepare(lab, manifest):
    params = documents.prepare(lab, manifest)
    lib.blank(lab, manifest, params["clean"])
    return params


def steps(params, camera_code=None):
    return lib.steps(params, params["system_no"], {"direction": "sales"})


judge = lib.judge


def verify(lab, manifest, params, camera_code=None):
    return lib.verify(lab, manifest, params["clean"])


cleanup = documents.cleanup
