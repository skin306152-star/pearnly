# CC 首页选了公司仍不出库存四项（12-02 真机）

- 分支：`pearnly/cc-home-stock-menu`，基线 origin/main = 587b7b06b。
- 现象：手机 CC 首页（还没发第一句）在下巴里选了接 Express 的公司，「…」里仍没有入库 / 出库 / 调拨 / 物料调整
  （用户原话：「我只是在找这个，所以我点了点，但是还是没找到这4个功能」）。生产只读：权限齐全；同一账号在挂了公司的对话里四项都有。

## 根因（证实，代码）

前端 `lib/business.ts` 新建页只取一次 `businesses`（不带参数）；服务端 `assistant/api.businesses` → `guided.offered_for("")` 固定按
「没挂公司」过滤（11-19 口径：没选公司只出不挑账本的业务）；ERP 的账本判定钩子 `express/conversation.guide_ledger` 只认对话。
首页选了公司也不会重取、也没法按公司判，要等发出第一句、对话建好。

## 修法

- 共用层：`businesses(session_id, project)` 加可选参数；`guided.offered_for(session_id, project)` 新建页带公司时先核本人能用
  （`projects.allowed`，同建对话挂公司的核对），能用就 `registry.ledger_of("", project=…)` 交产品判，不能用当没选；有对话号时不看 project。
- ERP：`guide_ledger(session_id, project=None)`。Cowork 没有声明账本判定钩子，菜单不按账本过滤，没有同样的问题。
- 前端：新建页按首页下巴的草稿公司取菜单（按公司记，换公司即时重取）；模式不用传（服务端两种模式一次回）。
- 选择公司弹窗：选即建要几秒，这期间窗口被关掉时建好的公司原来交不回去（去处随关窗清掉）→ 选的那一刻先记下去处。
  真机截图里按钮只写「公司」是不是这个原因：推断，未复现（本机没有手机端复现条件）；这是防住这种情况的修法。

## 验证

- 单测：`tests/test_cc_guide_registry.py`（新建页按公司判、不能用当没选、有对话号只看对话）、`express/test_guide_ledger.py`（候选离线）、
  `tests/test_cc_guide_menu.py`（按公司取、记在公司名下）、`tests/test_cc_company_picker.py`（建档期间关窗照样交回）。
- 流程 `erp.cc.home-stock-menu`（电脑 / 手机）：没选公司没有四项；选 Express 公司（直写）有四项与库存单；代录没有；下巴显示公司名。
