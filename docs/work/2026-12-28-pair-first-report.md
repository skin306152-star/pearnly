# CC 接上站点先报到，不等账套读完（D-200）

基线 df376e061b（H4c）。只动 `companion/src/companion/pairing.py`，不碰写账、领单、接口、载荷；服务端不改。

**现象**（12-28 真机，测试机 2，18 个数据根、593 份账套）：CC 登录 Cowork 后马上能出二维码，手机绑上，却约一分钟显示「离线」，之后自己好。

**根因**：配对（`pairing.pair`）要把这台电脑授权的数据根逐个 `probe_account_sets` 读完、凑齐整份名单，才第一次向站点报到；这时取任务线程还没起来。
登记 14:09:19 → 第一次报到 14:10:04。期间页面重开、换了密钥，那次报到被拒，按新密钥又读一遍，14:10:22 才成功。ERP 走同一段代码。

**改法**：配对只用默认账套所在的那个根（选默认账套时已经读过），别的根不读；报到时说「名单没变」，整份名单交给取任务线程的心跳。
授权的只有这一个根时，名单本来就齐，照旧整份报。

**为什么别的根不必在配对时读**

| 说法 | 代码依据 |
| --- | --- |
| 后台扫描不挡报到 | `master_refresh.request_master` 另起线程扫，没好就回 `None`；`worker._run_periodic` 照样报到 |
| 成员一存好就马上报到 | `desktop_settings` 回 `profiles_changed` → 重启取任务线程，`run_loop` 起步 `last_heartbeat = 0` |
| 名单随后会报全 | 接过的连接先用本机存的上次清单（`projection_refresh.load_account_sets`，按连接存）；第一次接的没有，扫完一批报一批（「进行中」快照），全部扫完马上整份报（`_snapshot_waiting`） |
| 空着时不会把服务端的名单抹掉 | `_run_periodic` 的 `held`：名单空、又没扫完，只说「没变」（D-107） |
| 服务端认这种报法 | 账套读不到时的 `pair_waiting` 一直这么报；Cowork `connections/reports.py` 的 `unchanged`、ERP `cc_desktop/machine.py` 的 `full` |

**看得见的变化**：第一次接入时，电脑先「在线」，账套名单晚一会儿出来（原来是一起出来，之前一直离线）。

**同类核对**：首次接入、断开后重连、换密钥都走 `pair()`，用例各一条；账套读不到（`pair_waiting`）、没有 Express 的只读成员（`pair_folder`）
本来就不读别的根。
