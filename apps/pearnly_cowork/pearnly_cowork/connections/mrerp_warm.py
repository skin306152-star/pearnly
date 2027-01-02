"""Cowork 的 MR.ERP 用时再核（12-15 账套盯守）：有人打开这份账套的 MR.ERP 选项时，会话还热就在后台重读一次菜单与主档默认值
（`mrerp_menu_reader.run(warm=True)`，只用热会话、**不登录**，没读成什么都不写）。单独成一个小模块：网页接口 `service.mrerp_menu`
调它时不必载入读取本身（网络库）。"""
import frappe

JOB_TIMEOUT_SECONDS = 240  # 读 MR.ERP 导入菜单与主档默认值的后台任务时限（人点的与用时再核同一个，mrerp_menu_reader 引用这里）
WARM_GAP = 120  # 秒：同一条连接同一份账套用时再核的最小间隔（同 ERP `express.live.TOUCH_GAP`）
WARM_KEY = "cowork-mrerp-warm:"


def warm_soon(connection, account_set_key, actor):
    """用时再核（12-15 账套盯守，同 ERP `mrerp.masters.probe_soon` 的口径）：有人打开这份账套的 MR.ERP 选项时，会话还热就在后台
    重读一次菜单与主档默认值，读回的下次打开就是新的；没有热会话什么都不做（**不登录**，不踢会计）。:data:`WARM_GAP` 秒内只排一次。
    在 GET 请求里调（不提交），所以直接入队、不挂在提交之后。出错不影响调用方。"""
    try:
        key = f"{WARM_KEY}{connection}:{account_set_key}"
        if frappe.cache.get_value(key):
            return
        from pearnly_core.transaction import queue

        queue.enqueue_once("pearnly_cowork.connections.mrerp_menu_reader.run", queue="short",
                           job_id=f"cowork-mrerp-warm::{connection}::{account_set_key}", timeout=JOB_TIMEOUT_SECONDS,
                           connection=connection, account_set_key=account_set_key, actor=actor, manual=False, warm=True)
        frappe.cache.set_value(key, 1, expires_in_sec=WARM_GAP)  # 排上了才占这 120 秒（没排上下次打开再试）
    except Exception:  # noqa: BLE001 — 只是顺手核一次
        frappe.log_error(title="Cowork MR.ERP check-at-use not queued")



def read_topic(connection) -> str:
    """这条 MR.ERP 连接的导入菜单与主档读完一次的主题（LINE 等着出题时叫醒）。"""
    return f"cowork:mrerp-masters:{connection}"


def read_soon(connection, account_set_key, actor):
    """这份账套还没读到过、出题要它（D-301）：排一次读取，与人点的「读取」同一件（同一连接同一账套只排一件）；不算人点的，账号带被踢标记时
    不登录。直接入队、不挂在提交之后：判定只看不写，这一步会回滚。"""
    from pearnly_core.transaction import queue

    queue.enqueue_once("pearnly_cowork.connections.mrerp_menu_reader.run", queue="short",
                       job_id=f"cowork-mrerp-menus::{connection}::{account_set_key}", timeout=JOB_TIMEOUT_SECONDS,
                       connection=connection, account_set_key=account_set_key, actor=actor, manual=False)


__all__ = ["WARM_GAP", "read_soon", "read_topic", "warm_soon"]
