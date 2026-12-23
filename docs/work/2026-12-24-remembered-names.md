# CC 右栏「记住的选择」直接显示内部名（D-76，2026-12-24）

起点 `afb161658`（批三头，原从 `48c0c6736` 开，已变基），分支 `pearnly/remembered-names-1224`。

## 原因

这份清单的名字没有跟出题共用一份：页面只认自己的一张标题表，没列到的把类名原样写出来；服务端只替几类题换了对象的写法，其余原样给归类键与值。

- 实测（实验栈，旧代码 `48c0c6736`，中文 / 泰文 / 日文各读一遍）：ERP 出 `exempt_mode`、`company`、`service_vat`、`accrual`、`purchase|0105…`、`pos_refund`、`__new__`、`purchase_expense`、`ap_account`；Cowork 出 `service_vat`、`revenue`、`__new__`、`__none__`。
- `main` 上一样（读代码：同一段、同一张表）。
- LINE 与网页没有这份清单（读代码：取它的只有 ERP、Cowork 的 CC 公司栏）。
- 真机截图里 MR.ERP 公司那几行（`purchase`、`purchase_expense`、`expense_account`、`ap_account`）是测试脚本直接写进这张表的，正常使用记在公司资料上，ERP 清单不列。写法一并认得。

## 改法

- 共用 `pearnly_core/write_precheck/remembered.py`：归类键拆成对方、品名、账套、词条，拼成一句；固定选项用出题那道题的词条 `guide.option.*`。认不出的不出内部键。ERP、Cowork 都用它。
- 页面标题：清单自己的叫法优先，没有的沿用出题那张卡的标题，再没有写「其他」。收入科目、存货科目不再归在「费用科目」下。整家公司一个答案的没有对象，直接写答案。
- 对方只记了税号的，ERP 按税号补上名称（Cowork 原来就补）。
- 固定选项按看的人的语言翻，不再停在当时选的人的语言。
- 收入对账预设的答案以前显示 `yes` / `no`，改用对账页同一句。
- MR.ERP 库存单要选菜单时，单据弹窗上的题目以前是 `stock_in`、`stock_out.damage`，现在写「入库」「出库 · 报损」（同一张项目名表）。
- 「明细怎么录」只管一张单，Cowork 原来就不列，ERP 改成也不列。
- 没有新增文案，已有文案一条没改。记下的归类键与值不动，写账判定不受影响。

## 防再漏

`tests/test_remembered_names.py`：能记住的每一类都要有四语标题、真实归类键的写法、固定选项的四语词条。新加一类题而没登记，测试不过。

## 同类核对

核的是右栏这份清单和它用到的名字表，别的界面没有逐个核。

| 处 | 结果 |
| --- | --- |
| ERP CC 右栏 | 本次修 |
| Cowork CC 右栏（账套记忆、公司规则、对账预设、MR.ERP 设置） | 本次修，同一份写法；MR.ERP 那几行原来就对 |
| ERP 单据弹窗、题目上的 MR.ERP 项目名 | 并成同一份 |
| DMS | 没有这份清单 |

## 验证

- 流程 `erp.cc.remembered-names`、`cowork.cc.remembered-names`：旧代码红，新代码结果见合入小表。
- 没测到：真机上再看一眼右栏。步骤：testerp、testcowork 各开一家记过选择的公司，中文与泰文各看一遍，没有英文内部名。
