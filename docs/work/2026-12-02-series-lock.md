# 取号等锁：长事务分段提交 + 建单入口等锁重来（施工记录）

- 评估（已审定）：`pearnly/series-lock-assessment` dd4b31ced 的 `docs/work/2026-12-02-series-lock-评估.md`（第 15、16 节）；证据 `~/pearnly-devtools/handoff-1202/调拨失败-生产只读.txt`。
- 分支 `pearnly/series-lock`，基线 origin/main = 587b7b06b。只做第一步（分段提交 / 预留号段）+ 三层交互闭环 + 防复发闸门；不做「30 个 DocType 分计数器」。

## 复现与前后对比（本机实验栈 pearnly-lock-erp，线上镜像 328ff208 + 本分支实时源码）

脚本 `scripts/regression/series_lock_stress.py`（只在实验栈跑，跑前跑后删自建的两家 LAB 公司）：一家新公司首次主档同步（或一张 1000 行调整单），
同时 10 个人在另一家公司轮流建入库 / 出库 / 调拨 / 调整 / 销售 / 采购 / 新建物料（各自一行结存，人与人只共用编号计数器）。
「进行中」= 与同步 / 大单那段有重叠的建单。结果 JSON 在 `~/pearnly-devtools/handoff-1202/series-lock-runs2/`。

| 档 | 修前：同步 / 大单 | 修前：进行中建单 p95 / 最长 / 1205 | 修后：同步 / 大单 | 修后：进行中建单 p95 / 最长 / 1205 |
|---|---|---|---|---|
| 2000 件 × 20 新仓（对齐 CO-198854） | 10.2 秒 | 8.30 / 8.34 秒 / 0 | 11.4 秒 | 0.84 / 2.22 秒 / 0 |
| 15000 件 × 20 新仓（本机打出 1205 的规模） | 168 秒 | 1.75 / 99.9 秒 / **25** | 109 秒 | 0.86 / 4.94 秒 / **0** |
| 1000 行调整单一次过账 | 9.7 秒 | 6.94 / 7.30 秒 / 0 | 9.9 秒 | 7.11 / 7.47 秒 / 0 |

- 本机写一笔约 4 毫秒，生产 1753 笔就超过 50 秒（约 30 毫秒以上一笔）：等待 = 持锁时长，所以本机要到 15000 件才打出 1205；分段按时间封顶（0.5 秒）就是为了生产慢机也只拿锁一小段。
- 修后最长的几秒在销售 / 采购：两者本来就有全站一把「提交锁」（`erp-sales-post` / `erp-purchase-post`）串行，加上分段的 0.5 秒。
- **单张大单**（第三行）第一步不管（一张单一个事务不拆）：别的类型建单仍等约 7 秒（同为共用计数器）。要不要做第二步（按前缀分计数器）由主会话定。
- 顺带看到的存量问题（不在本任务）：多人同时新建物料偶尔撞 `code_key` 唯一（自动编码 `P-0000xx` 并发撞号，`products.service._allocate_code`），修前修后都有。

## 改动（第一步 + 闸门 + 入口第一层）

1. 共用 `pearnly_core/transaction/segments.py`：长事务分段提交（满条数或拿锁满 0.5 秒先到为准，提交后可重新拿锁）。
2. 主档同步 `express/masters.py`：`_written`（主档、仓库）与 `_stock`（库存对齐，每段 ≤200 笔）经它分段；MR.ERP 同一个 `apply`。可重入：按编码认领、按「目标 − 当前结存」算差。
3. 盘点上传导入 `inventory/count.apply_import`：每段提交后重新锁住这份盘点；行按幂等锚覆盖，中途失败再传一次补齐。
4. 期初批量 `inventory/opening_batch._submit(segmented=True)`（只网页批量；建商品顺手放的期初、旧报表接口照旧一个事务）：每段提交后重新锁住剩下的物料、开新保存点；中途失败重新预览，已放的显示为已有（跳过），再交只放剩下的。
5. `express/bulk.reserve` 认带年份的 `XXX-{YYYY}-{#####}`（库存流水 / 库存单 / 序列号）。
6. 共用 `transaction/conflicts`：`busy=True` 认 1205——本次调用锁等待 8 秒、整笔回滚重来最多 3 次（封顶约 25 秒）、结束复原；不带的照旧不重来。
7. 入口第一层：网页采购 / 销售 / 收款（`_fresh`）、收款 LINE / CC（`collection.service._retried`）、网页库存单。
8. 网页库存单：打开时生成幂等键 `web:<号>`（弹窗与整页），服务端按 `dedupe_key` 加锁读查重；建单与挂附件同一事务、只提交一次；整页防连点。收款网页新建查重改加锁读。
9. 防复发 `scripts/check-series-lock.py` + `scripts/series-lock-baseline.json`（15 处、13 个文件，只许减少），接进 Development checks；`inventory/stock.py` 三处一张单的明细标 `series-ok`。

## 同步做到一半的可见状态（结论）

- 分段后同步途中结存逐段对齐；公司页沿用 `express_sync_state`「落库中」，不加文案。
- 落库中照常能开单：开单按当时结存核，对齐写的是调整流水；同一物料 × 仓的结存行锁保证不串，最多等一段（≤0.5 秒 + 一笔）。
- 同步中途失败：已对齐的段留着，下一次同步只补剩下的（按「目标 − 当前结存」算差，天然可重入）。断言：压测脚本修后每次都把 15000 件全部对齐（`heavy.counts.stock`），建单无 1205。

## 还没做（等列车与 E 合入后变基）

- ④ CC 引导卡 1205 不记 FAILED、留在确认步、同版本再确定（`assistant/guide/run.py` + 前端 `guide-review.tsx`）；
- ⑤ LINE（ERP `integrations/handlers.py`、Cowork `line/save.py`）回「失败 · 请稍后重试」+ 快捷回复「บันทึก」；
- ⑥ `express/push.poll` 逐单接异常（E 先合）、代录交单接 1205、Cowork 自动推 1205 不记 failed、对话直写回「录入中」。
- 检查：全闸门、完整候选离线、共用件逐入口实测（`check-impact.py` 命中 transaction 12 个入口 + 盘点 / 库存一批）、code-review medium。
