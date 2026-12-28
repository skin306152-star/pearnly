# 转人工以后不再写「将自动重试」（D-187，12-28）

底：pearnly/tail-next-1228 = 2c507f1ff5。真机：ERP LINE（a99140cdb6，线上原有）。

- **现象**：电脑写 4 次都没写成、转人工，提示仍写「将自动重试」，之后不会再试。
- **定因**：句子按原因码取。两个产品都只在转人工以后才显示原因（ERP `job_changed` 排队时原因存空；Cowork `push_state.mirror` 只抄转人工的原因），
  排队重试时不显示，所以这半句每次出现都不对。
- **改法**：四句去掉「将自动重试」，前面不动。重试规则不变。

| 词条 | 中 | 英 | 泰 | 日 |
| --- | --- | --- | --- | --- |
| `express.error.` / `intake.error.` DBF_WRITE_FAILED | 写入 Express 失败，已撤回 | Writing to Express failed and was undone | บันทึกลง Express ไม่สำเร็จ ระบบยกเลิกรายการแล้ว | Express への書き込みに失敗し、元に戻しました |
| 同上 READBACK_VERIFY_FAILED | 写入后校验不一致，已撤回 | Express did not read back what was written, so it was undone | ข้อมูลที่ตรวจสอบหลังบันทึกไม่ตรงกัน ระบบยกเลิกรายการแล้ว | 書き込み後の確認が合わず元に戻しました |
| 同上 CDX_REINDEX_FAILED | Express 索引重建失败，已撤回 | Express could not index the invoice, so it was undone | Express สร้างดัชนีไม่สำเร็จ จึงยกเลิกแล้ว | Express の索引を作れず元に戻しました |
| `intake.error.agent_failed`（只有 Cowork） | CC 桌面版写入失败 | CC Desktop could not write this invoice | CC เดสก์ท็อปไม่สามารถบันทึกเอกสารนี้ได้ | CC デスクトップが書き込めませんでした |

**同类核对**：网页、LINE、CC、待处理、收款、结果表格都从这几条取，一处改全改。DMS 的「将稍后自动重试」说的是主档读取，另一回事，没动。
**用户同意**：用户 12-28 看过四语对照全文后原话「同意，售价维持现状」（经主会话）。
