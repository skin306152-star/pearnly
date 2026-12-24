# ERP：正式税票只读到总额，停下交人（D-51 补件）

底：第二批 `af7c63631`。

**现象**：正式税票只读到总额，Cowork 写账前停下交人；ERP 只核总额，按没有税写进账本，不问。

**根因**：判据在共用层早就有（`tax_documents.ledger_guard`），ERP 的单据没带票面写的种类（正式税票、发票在平台码里是同一个），判不了。

**改法**
- 识别结果带上票面种类 `voucher_kind`；`recognition.checks.marks` 用共用判据，在识别标记里记 `vat_unread`。
- 写账前的核对（`express.printed.hold`）多一条：有这个标记、单据上也没有税额就停，原因 `express.printed_vat_missing`。Express 直写、代录、MR.ERP 走同一处。
- 出口：补了税额的照写；票上确实没有税的，单据的 Express 弹窗点「按无增值税录入」。改票面合计、「修改」别的栏都不算确认。
- 按票面改判成简易税票 / 收据的（没印买方、没有卖方税号）只印总额是正常的，两个产品都不拦（Cowork 原来会拦，`express_rules.push.ledger`）。

读法、提示词、别的字段都没变；`recognition/claude.py` 在识别指纹范围里，只多带一个键。

**和 Cowork 仍不同的一处**：票面写明含税的销售单，ERP 照含税算出了税额，照写；Cowork 停。单据上已有税额，不会漏记。
