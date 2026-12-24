# MR.ERP 新物料多出同名一件（D-71）、连了账本的公司查不了登记户（D-72）

底：批三集成头 `51c57621f`。写入时停下的票（D-70）另有一份记录，单独交。实测 = 自己的实验栈，不连真 MR.ERP、不写真账本。

## D-71

**main 上就这样**（实测，`a6c21dce2` 与现头同一脚本，结果相同），和 D-41 无关。写进 MR.ERP 后没有把代码挂回 ERP 那件物料；租户有几家公司时，同步不认领没挂码的本地件，就另建一件同名的。只有一家公司时会认领，不重复。

**改法**：导入结果带出这次实际用的物料、对方代码（`mrerp/push/used_codes.py`），记「已写入」后用写 Express 那两个函数挂回（`link_party`、`link_products`），再排同步。没写过单位的，人选的单位写回物料与单据行，和 Express 一样。流程 `erp.mrerp.new-item-unit` 加了一段核它。

- 原来只挂「只被这张单用过」的本地件：同一件新物料在第一张写成之前已经开了几张单的，仍会多出一件，写 Express 也一样。**12-24 下午一起改了**（`push._used_by_others`）：
  - 原意是别把几家公司共用的本地件挂成某一家的码，条件却写成了「别的单用过就不挂」。改成只看**别家公司**用没用过：单据、收银、出入库、盘点、期初、库存流水。
  - 采购、销售、出入库、盘点、收银日汇总现在同一条。后三种原来只看别家公司的库存流水，现在连别家的单据、盘点、期初也看，比原来严。
  - 第二张单照旧写：账套里已有同名的那件，电脑按品名用它，不另建（读代码）。
- Cowork 不同步 MR.ERP 主档，没有这个问题（读代码）。

**已经多出来的怎么认**：同一家公司里名称相同的两件，一件有账本代码、来源是 MR.ERP，一件没有代码。

```sql
select a.name as 旧件, b.name as 同步来的, b.express_company, b.express_code, a.product_name
from `tabERP Product` a join `tabERP Product` b on b.product_name = a.product_name and b.name != a.name
where a.is_active = 1 and b.is_active = 1 and coalesce(a.express_code, '') = '' and b.ledger = 'mrerp'
  and (coalesce(a.express_company, '') = '' or a.express_company = b.express_company);
```

建议：先数有几件，再逐件给用户看。旧件没被别家公司用过的，停用旧件就行，以后开单用同步来的那件；旧件上记着的库存要先核。不自动合并。

## D-72

这类公司的「增值税登记户」从哪来（夜间那一步实测，流程 `erp.pos.day-vat-state`）：
- 没记的：夜里合日汇总前按税号问税务局，查得到就自动记「是」。
- 查不到：不替人记「不是」，日汇总停下问人一次，答了记在公司上，以后不问。
- 账本里没有这一项，同步不带（读代码）。
- 公司页一直能手工选。

**改法**：连了账本的公司也有「查询」，只回填登记户那一格；名称、地址、电话、税号、分店都不动，流程 `erp.company.settings` 守着。用现有按钮和文案。

## 没核到

真 MR.ERP、手机宽度。结果不明、由人记成「已入账」的单不挂代码，同步仍会多出一件，原来就这样，这次没改。
