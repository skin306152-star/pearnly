"""流程用例：ERP 版 CC **直写**对话里**不点业务**、直接用输入框 + 上传一张票只发文件（12-03 用户：直接传票也开引导卡）——服务端先按采购
开卡、交识别不定方向（识别完按票面改投，实验栈没有识别，改投那一步由单测与真机守）。12-04 B2：这条只带票的消息不交给模型
（原来照样交、模型仍用提问卡问「采购还是销售」），重新打开后用户这条还在、对话里没有模型的回复或提问。做法见 `cc_guide_composer_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_composer_lib as lib

TITLE = "ERP 版 CC 直写不点业务直接用输入框上传：开采购引导卡（不定方向）并交进识别；这条消息不交模型、刷新后还在、没有模型提问"
BUSINESS = "purchase"


def prepare(lab, manifest):
    return {**lib.prepare(lab, manifest, BUSINESS), "guessed": True}


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
