# 导出打好后权限变窄，原来那份不再给（D-66）

- 现象（12-23 实验栈实跑，线上现在就这样）：勾着「看全部记录」导出全公司的单，取消勾选后一小时内仍能下到原来那份；移出公司、限定到别家公司也一样（收款凭证包带着公司，后两种会拒）。
- 定因：下载前只重跑数行函数看有没有功能权限，不看能看的范围变没变。
- 改法：`pearnly_core/exports/scope.py` 记下发起时的角色与 User Permission，`service.own` 比一次，少了就拒并请重新导出；分段导出找「同一条」时也带上它。`Pearnly Export` 加一列 `scope`，要迁移。
- 取舍：收掉与这份导出无关的岗位也会拒。不猜哪个岗位管哪份导出，重新导出一次就有。
- 同类：停用账号框架当场踢下线；收掉功能原来就拒；Cowork 对账按任务重查归属，原来就拒。
- 守住：流程 `erp.exports.narrowed`、`cowork.exports.narrowed`，单测 `tests/test_exports.py`、`tests/test_exports_stepped.py`。
