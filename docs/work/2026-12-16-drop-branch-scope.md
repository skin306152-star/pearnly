# 取消 CC 对话页的分店选择器（12-16）

- **来由**：用户 12-16「这个选择器到底有没有用，没用的话是不是可以取消掉了」；主会话生产只读（12-16 15:00）：正式 Cowork 租户 erpcowork、ccdemo 里拥有 ≥2 个本方分店的公司 0 家、带分店范围的会话 0 个；只有 testcowork 有 2 家、10-15 测试时 1 个会话选过。主会话定：取消。
- **事实（取消前）**：分店范围只收窄「本对话可选账套」与写入允许名单；写入一律写对话选定的那本账套，票面本方分店没人看（`route_branch` 无调用方）；给模型的「Work branch … 票面别的分店属于那个分店」与服务端判据矛盾（模型照做会被以 `not_this_company_book` 拒）。核实全文：`~/pearnly-devtools/readback-busy-1216/分店选择器核实-1216.md`。
- **改了什么**：
  - 入口：新建页下巴、已有对话下巴、手机「…」里的分店胶囊 / 子菜单；右栏公司卡的「分店」一行；`BranchChip` / `BranchChoices` / `useBranches` / 词条 `noBranch`（四语）删掉。
  - 服务端：Cowork provider `SCOPE = False`（同 ERP）→ 共用层 `projects.placement` 把传来的 `scope` 丢掉（公开接口参数保留、忽略，即薄兼容）；`valid_scope` 删；`ledgers` / `book_of` / `context` / `service.work_sets` / `write_scope.allowed` / `company_tools.default_scope` 不再按分店收窄；公司说明删「Work branch」一段；`identity.route_branch` / `scoped` / `scope_value` 删。
  - 不动：会话表 `project_scope` 列（存量不迁移、不删列，读时不再起作用）；公司 / 月份 / 账套选择器；公司页按分店分组的账套与草稿；ERP（本来 `SCOPE = False`）。
- **同类核对**：ERP 本来没有；公司、月份、账套选择器不动；产品地图、功能目录无此项；共用层 `scope` 管道保留给别的产品（现在没有产品声明 `SCOPE = True`）。
- **文案**：新增 0 · 改动 0 · 删除 1（`noBranch`「不指定分店」四语）。
