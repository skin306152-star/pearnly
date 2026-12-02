"""长事务分段提交（多产品共用，不依赖任何业务域；12-02 取号等锁）。

锁定版本 Frappe 的 ``format:XXX-{#####}`` 让 30 个 DocType 共用 ``tabSeries`` 里 ``name=''`` 一行计数器，取号是 ``SELECT … FOR UPDATE``、
锁到事务提交。一个事务里逐条新建几百上千条（主档同步的库存对齐流水、盘点上传导入、期初批量）就一直拿着这把锁，全站建单排队，
等满 50 秒报 1205（12-02 生产 CO-198854 引导调拨；评估 ``docs/work/2026-12-02-series-lock-评估.md``，复现
``scripts/regression/series_lock_stress.py``）。

用法：循环里每写完一条调一次 :meth:`Segments.advance`；攒满 ``rows`` 条、或这一段已拿锁 ``seconds`` 秒就提交、开始下一段
（先到为准：生产写一笔比实验栈慢好几倍，只按条数一段仍要拿锁好几秒）。``after``：提交之后要重新拿的锁（比如期初批量重新锁住
剩下的物料）。

前提（调用方负责）：每一段都是可重入的一部分——中途失败（进程被杀、撞上冲突）时已提交的段留着，再跑一次只补剩下的、不重复记
（主档按编码认领、库存按「目标 − 当前结存」算差、盘点导入按行的幂等锚、期初按「一个位置只放一次」）。一张单据的明细不分段
（一张单要么全过要么全不过）。防复发：``scripts/check-series-lock.py`` 拦新增的「循环里取号写库、循环内不提交也不预留号段」。
"""
import time

import frappe

ROWS = 200
SECONDS = 0.5


class Segments:
    def __init__(self, rows=ROWS, seconds=SECONDS, after=None):
        self.rows, self.seconds, self.after = rows, seconds, after
        self.count = 0
        self.started = time.monotonic()

    def advance(self, full=False) -> bool:
        """写完一条。到了一段的头（``full``、攒满条数或超时）就提交并回 True。"""
        self.count += 1
        if full or self.count % self.rows == 0 or time.monotonic() - self.started >= self.seconds:
            self.commit()
            return True
        return False

    def commit(self):
        frappe.db.commit()
        self.started = time.monotonic()
        if self.after is not None:
            self.after()
