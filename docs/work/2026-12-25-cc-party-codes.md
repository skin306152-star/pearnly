# CC 选项不出内部记录号和标记码（12-25，D-110）

起点：第二批头 `a320e01d4`（本地分支 `pearnly/d105-effect-card` / `pearnly/ocr-b2-4-next`），分支 `pearnly/d110-party-codes-1225`。
交 ocr-b2-4，排在第二批推送之后（与 D-104、D-112 同一趟）。

## 现象（device-line-1d 真机）

ERP CC 引导销售，正式税票没读到客户：固定选项写成「@any · 散客」；点「其他」搜 ท001，出来的是「CUS-230895 บริษัท …」，不是 Express 客户编码。
Cowork 同一道题显示「ท001 · 名称」，正常。

## 原因（读代码 + 实验栈）

- ERP 出题（`express/operator.py` 收单「客户」题，12-23 f92ce1ed3 加）和它的搜索（`intake_search` 的 `own_customers`）把 ERP 客户的**记录号**和散客标记码 `@any` 当选项 code。
- 对方题的字在两处拼：共用层 `assistant/guide/documents.py` 的 `_option_label` 与前端 `guide-card.tsx` 的 `optionText`，都写成「code · 名称」——它们假定 code 就是 Express 编码（Cowork 是），对 ERP 不成立。
- 前端还有一套 `operator-words.ts` 的 `optionLabel`（提问卡、待处理页）：主档类一律「code 名称」。

## 改法（共用层定一条规矩）

对方、物料、仓库选项上只写人认得的编号：

- 选项可以带 `ref`：写给人看的编号。带了就写 `ref`（空 = 只写名称），不带照旧写 `code`。Cowork 交的 code 就是 Express 编码，不带 `ref`，显示不变。
- 标记码（`@any`、`__new__` 一类）和与名称相同的编号不写。
- 三处同一条：`_option_label`、`optionText`（新函数 `partyCode`）、`optionLabel`。
- ERP 收单：客户题的散客和搜索结果带 `ref`（客户的 `express_code`，没接 Express 的空着）；物料推荐项、物料搜索、仓库选项交的都是记录号，带 `ref: ""` 只写名称（物料搜索的名称本来就是「物料编码 名称」）。

与 d111-guide（同在动 `guide/documents.py`、`guide-card.tsx`）：本件只改 `_option_label`、`optionText` 两个函数里几行，加一个小函数，不重排。

## 同类核对

| 题 | 产品 | code 是什么 | 本次 |
|---|---|---|---|
| 收单「客户」（没读到客户的税票） | ERP | 记录号 / `@any` | 一起修：带 ref |
| 收单「ERP 物料」推荐项、搜索 | ERP | 物料记录号 | 一起修：ref 空，只写名称（引导卡本来就不拼；提问卡那套会拼） |
| 收单「仓库」 | ERP | 仓库记录号 | 一起修：ref 空 |
| 收单「单位」 | ERP | 单位名本身 | 已一致 |
| 写账题对方档 / 物料 / 科目（Express） | ERP、Cowork | Express 编码 | 已一致，不带 ref，显示不变（断言守住） |
| 复核卡「部门」 | ERP | 部门记录号，名称是「部门编号 · 名称」 | 已一致（只写名称） |
| 声明式引导：收款客户、往来单位维护、库存仓 / 部门 / 物料 | ERP | 各自主档 | 不走对方拼法，只写名称，已一致 |
| Cowork 文件夹任务部门 / 科目 | Cowork | 账套编码 | 已一致 |
| 已定值显示（`company-cards.tsx` 的 CODE_KINDS） | 两边 | 写账规则记住的 Express 编码 | 不在这条路径上（ERP 收单答案不进这里），没改 |

## 验证

- 单测：`tests/test_cc_guide_documents.py` 新加 `PartyLabels`（Cowork 编码照旧、ERP 写 ref、散客与没编码的只写名称），121 条过；`tests/test_cc_guide_card.py` 前端 `optionText`、`optionLabel` 同样几条，过；`tests/test_cc_operator.py`、`tests/test_cowork_guide_documents.py` 过；前端类型检查过。
- 实验栈（本机 `pearnly-kb-lab`，挂本分支 555f2db63）探测：新建一个带 Express 编码 ท110 的客户、一个没编码的，调 ERP 客户搜索再经共用层出字——散客「Walk-in customer」，有编码的「ท110 · 名称」，没编码的只写名称，不出 CUS-；事务回滚。
- 流程（实验栈挂 555f2db63）：erp.cc.guide.sales、erp.cc.guide.purchase、cowork.cc.guide.sales、cowork.cc.guide.purchase、erp.cc.operator.intake.sales、erp.cc.operator.intake.new-item、cowork.cc.guide.item-warehouse、cowork.cc.guide.wait-parties、erp.undecided、cc.operator.unknown-asks，电脑与手机 18/18 过（Cowork 显示不变）。没有专门造「没读到客户的税票」这一张走页面，页面上的字由前端单测与上面的探测覆盖。
- 代码审查（medium）两条，都修了：① ERP 客户搜索去掉记录号后同名两条分不出 → 按 LINE 选客户同一份同名区分（`masters.labels.party_labels`）补税号、分店号，不补记录号；
  连税号、分店都没有的完全同名两条只能同名显示（主档本身分不出）。② 前端同名去重原来补 code（会把 WH- / CUS- 补回来）→ 改补给人看的编号，没有就补序号「(2)」；Cowork 补 Express 编码照旧（断言守住）。
  这两处改动没再上实验栈：同名区分是纯函数，按客户行的字段验过；前端由单测覆盖。
- 真机：留白天真机线（ERP CC 引导销售，正式税票没读到客户，看固定选项与「其他」搜索结果）。
