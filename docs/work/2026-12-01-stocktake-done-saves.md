# 盘点：点「完成」也保存当前这一条（2026-12-01）

用户 12-01：「任何时候点完成都保存」。ERP / Cowork 盘点录入弹窗的第二颗按钮（连续盘点叫「完成」，单条录入 / 修改叫「查看差异」）
原来直接关弹窗、不存已认出的那一件；改为与「继续」同一套校验、接口、request_id 先存，存成功再去差异页，存不成停在弹窗（原生提示）。
没认出物料直接走；修改已录记录没改任何值直接走、不写；右上角关闭仍是不存就走。文案新增 0、改动 0。

- 代码：`apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/stocktake-entry.js`、`apps/pearnly_cowork/pearnly_cowork/public/desk/stocktake-entry.js`
- 流程：`erp.stocktake.done-saves`、`cowork.stocktake.done-saves`（电脑 + 手机，new + old）
- 后续项：两份同构弹窗收成一份共用（接口前缀、字段不同，另做机械搬移），本次不做。

## 真机

产品代码在 b7b415087 与变基后的头上内容相同（变基到 af0479cfd 只换了基线）。

真机记录 | erp.scan.line.stocktake.liff-camera | 2026-12-01 | b7b415087 | Samsung SM-A146P · LINE 内置浏览器 · testerp 测试环境 | 通过 | ERP-TEST 富菜单「盘点」→ 测试盘点 → 开始盘点 → 扫码 → LINE 原生相机授权「仅允许本次」→ 读 Code128 物料编码认出物料 → 填 2 直接点「完成」已保存、落到差异页（记录 +1）；空数量点完成停在弹窗原生提示，× 离开不增加；不扫点完成直接离开；连点两下只多 1 条
真机记录 | cowork.scan.line.stocktake.liff-camera | 2026-12-01 | b7b415087 | Samsung SM-A146P · LINE 内置浏览器 · testcowork 测试环境 | 通过 | Cowork-test 富菜单「库存盘点」→ 测试盘点 → 开始盘点 → 扫码 → 原生授权 → 读 Code128 物料编码认出物料 → 填 2 直接点「完成」已保存、落到差异页（记录 +1）；空数量点完成停在弹窗原生提示，× 离开不增加；不扫点完成直接离开；连点两下只多 1 条

手机网页（三星 Chrome，testerp）：输码认出一件填 1 直接点「完成」差异页计入 1；修改已录记录不改值点「查看差异」直接走、不提示保存，改成 4 后提示已保存、差异页 4。通过。

附注（与本改动无关，未查）：ERP 扫某测试物料条码栏里的 EAN-13 回「未找到」，改扫物料编码正常，可能是识读偏差。
