# 搜索统一第二步：打几个词怎么算、搜公司认哪些字段（2026-12-22）

用户 12-22 对 S1、S2、C1 回「都按建议」；主会话 12-22 定口径与范围（只做 ERP 与 Cowork，DMS 不动）。评估：`~/pearnly-devtools/1222/web2/评估-search-step2.md`。
分支 `pearnly/search-step2-1222`，叠在网页批二集成头 5a70cf354 上（分支名 `pearnly/search-step2-web2-1222`）。

## 规则（一处：`pearnly_core/desk/text_search.py`）

打的每个词都要有。先按先后找（几个词按顺序出现在同一栏），找不到再不论先后（每个词出现在任一栏）。

- 选择框、引导卡、LINE、公司名单：两种都列，顺序对的排前面。
- 单据和主档的列表页：人选了排序，不能混着排；先只按先后，一条都没有才放宽（`document_search.searched`，多查一次，只在打两个词以上时）。
- 物料、税号里「词之间隔着字」也算，和主档、单据页原来的规则一样。

## 换过来的入口

| 类 | 入口 |
|---|---|
| 引导卡的小选项 | ERP、Cowork、共用层共 10 处 |
| 账本读回的科目、存货、对方、MR.ERP 默认值 | 网页弹窗长选项（C1）、Cowork 判定卡与 LINE 同一个 `write_precheck.contracts.searched`；ERP 判定卡，Cowork 按行选物料，收款选客户 |
| 公司 | ERP、Cowork 的 CC 公司列表与选公司弹窗，「从连接添加」，MR.ERP 目录，收款引导，LINE（ERP、Cowork 选账套） |
| 单据、主档 | ERP 记录页、导出、CC、引导、选台、盘点；Cowork 收单记录、盘点 |
| 待处理 | ERP、Cowork |

## 搜公司认的字段

编号、名称、简称（Cowork 是法定名称）、税号、分店号、账套目录名（名称）与键、年度。

## 不动

DMS 的搜索；看板、团队页、仓位（对象不同，只登记）。
自己写搜索条件的登记从 70 处减到 50 处。

## 验证

`tests/test_text_search.py` 与各入口原有测试；流程 `erp.search.documents`（加了词序颠倒、跨两栏）、`erp.search.parties`、`cc.companies`、两份盘点引导。
