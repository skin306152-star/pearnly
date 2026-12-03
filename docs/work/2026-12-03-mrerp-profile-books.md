# MR.ERP 公司的公司资料列出 MR.ERP 账套（12-03 拼车 E10）

- 现象（拼车 E10，19:3x）：MR.ERP 公司 ทดสอบการใช้ 的 CC 开场白说有两本 MR.ERP 账套，同一回答里公司资料工具却说账套列表为空，前后不一致；公司页右栏「全部账套」也是空的。
- 原因：`masters/cc_service.account_sets` 只列 Express 账套，MR.ERP 公司的 MR.ERP 账套没进来。
- 修法：MR.ERP 公司的账套列表给它的 MR.ERP 账套（adapter mrerp），标出覆盖本月的那本并当作本月账套；开场白、公司资料工具、公司页同一份。
- 测试：`tests/test_erp_cc_companies.py`。
- 拼车实测（12-03 晚，窗口 5，ERP 车 9c2ea374e，testerp）：读公司资料后答本月账套是哪一本（与开场白一致），不再说资料为空；右栏「全部账套」2 本（修前空）。**通过**。
- 合入顺序：与 guide-qty-label 没有文件交叠（主会话 12-03 定：不等它），从链上挪到 cowork-posting-answer 之后，提交内容不变。
