# ERP 随单新建的对方档带上地址、电话（D-112）

底：叠在 D-104 那条分支上（第二批头之上）。

## 现象与定因

真机：接 Express 的公司，LINE 采购一张新供应商的票（地址很长）写成后，Express 新供应商档的地址三栏与邮编全空；卡片和 ERP 采购单上都有完整地址，写账件里 `supplier.address` 是空串。

写账规则从票面的 `seller_addr` / `buyer_addr` 取新档地址（`express_rules.push.mapper` / `sales_mapper`），Cowork 的识别票面有这两个键。ERP 交给写账规则的对方块（`express.push.party_of`）只带码、名称、税号、分店，单据体（`express.contracts.document`）也只留这几样，`pages()` 没有放这两个键，所以 ERP 建的新供应商、新客户在 Express 里一律没有地址。ERP 推 MR.ERP 的票面（`mrerp.contracts.history`）同样没给地址、电话。

## 改法

- 对方块带地址、电话、邮箱：单头写的地址优先（采购单 `supplier_address`、销售单 `address`），没有用对方档的；电话取供应商档 `phone`、客户档 `contact_phone`，邮箱取客户档 `contact_email`。存下的单、提交前的表单同一个 `party_of`。
- 单据体留住这三样；Express 票面放 `seller_addr` / `buyer_addr`（与 Cowork 同名的键）；MR.ERP 票面放地址、电话、邮箱（`autocreate` 认的键）。
- 地址整段交，服务端不截断；放不下 Express 栏位的由桌面端截断并回一句说明（第三批已做）。

## 同类核对

| 同类 | 结论 |
| --- | --- |
| 供应商 / 客户 | 一起改 |
| ERP / Cowork | Cowork 的识别票面本来就带 `seller_addr` / `buyer_addr`，已一致 |
| 直写 / 代录 | 同一份写账件，一起好 |
| Express / MR.ERP | 两条票面一起改 |
| 分店、税号 | 原来就交，不变 |
| 电话、邮箱 | Express 新档写账件没有这两栏，不交；MR.ERP 自建档认，交 |
| 联系人 | 两本账的新档都没有对应栏，有意不交 |

## 验证

- 单测：写账件里新供应商、新客户带完整长地址（超过 120 字）；单据体、两条票面、`party_of` 的取法（单头优先、档上兜底、空的不放）。
- 没测到：写进 Express 后 APMAS / ARMAS 的地址栏真机读回（要测试机与 CC 桌面版，由集成窗口排真机）；ERP 自己的供应商档地址写完后变空，推断是同步回 Express 空档时盖掉的，地址交过去后应随之好，没单独核。
