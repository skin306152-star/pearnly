# 同税号几个档：选过的答案一律按这一张单记（2026-12-22，第一批补齐）

分支 `pearnly/party-per-ticket-1222`，从 `deb81ac0d` 开。用户 12-14 已定：「同税号几个档每批必选、不预选、不记忆」；主会话 12-22 定按这一张单记。

## 改了什么

| 入口 | 原来按什么记 | 现在 |
|---|---|---|
| ERP 销售（LINE、CC、网页） | 第一批那笔已改成按单 | 按单 |
| ERP 采购（LINE、CC） | 票面号 | 按单：提交前按收单记录，提交时转到单据上 |
| Cowork 采购、销售（网页、LINE、CC 直写与代录） | 票面号 | 按单：这张票自己的记录 |

- 同一张票再传一次，照样再问一次；原来采购和 Cowork 会不问、直接用上次选的。
- 没有票号的几张票不再共用一个答案，改一张不带动别张。
- 对方同一个号开了两张不同的票，第二张也会问。
- 一批里同一组仍只问一次（12-14 的并题不变），答案落到每一张。

## 行为变化

上线那一刻已经选过、还没写账的票，要再选一次。ERP 销售已提交的单不受影响。

## 验证

流程 `cowork.party.no-number`（网页、LINE、CC；同一张票再传一次）、`erp.line.sales-several`；离线 `tests/test_party_several_gate.py`、
`tests/test_erp_write_precheck.py`、`tests/test_cowork_party_review_cell.py`、`express/test_operator_intake.py`。
