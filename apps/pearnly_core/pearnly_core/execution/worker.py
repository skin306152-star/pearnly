"""后台 worker 入口：先在父进程里把常用模块导入好，再交给 Frappe 原生 worker（2026-10-02，生产压测 q3）。

Frappe 的 worker 每个任务 fork 一个子进程去跑；父进程没导入过的模块，每个子进程都要重新导入一遍。
压测 py-spy：`bench worker` 的 short/default 进程 88% 的样本在导入（Frappe 自己的 `database.query`、`safe_exec`
占了大头 —— 原生 worker-pool 会预先导入它们，`bench worker` 不会）；Cowork 长任务进程 28% 在导入对账模块。
这里在父进程按清单导入一次、`gc.freeze()` 后再起原生 worker，fork 出的任务进程直接继承，任务照旧每次 fork
（内存随任务结束释放、任务之间互不污染），只是不再重复导入。给了 `--num-workers` 起原生 worker-pool（同 `bench worker-pool`），
没给起原生单 worker（同 `bench worker`，不在 worker 里带定时器线程），行为与原命令一致。

清单 = 下面这份 Frappe 公共模块 + `--preload <app>` 指定的产品在自己 `hooks.py` 里声明的 `pearnly_worker_preload`。
导入失败只记一行、跳过，不影响 worker 启动；导入时不开数据库 / Redis 连接（父进程没有 Site）。
识别队列（`--queue ocr --num-workers N`，不 fork 且开了多线程）用 `ocr_worker.OcrWorker`：取到识别任务直接交线程。
用法：`python -m pearnly_core.execution.worker --queue long [--num-workers 2] [--preload pearnly_cowork]`
"""
import argparse
import gc
import importlib
import os

# 任务里几乎都会用到、但 `bench worker` 不预先导入的 Frappe 模块（按压测 py-spy 的导入热点）。
FRAPPE_PRELOAD = (
    "frappe.database.query",
    "frappe.query_builder",
    "frappe.utils.safe_exec",
    "frappe.utils.scheduler",
    "frappe.utils.typing_validations",
    "frappe.website.path_resolver",
    "frappe.database.mariadb.database",
    "frappe.database.mariadb.mysqlclient",
    "frappe.utils.redis_wrapper",
    "frappe.recorder",
    "frappe.model.create_new",
    "frappe.core.doctype.user.user",
    "frappe.core.doctype.scheduled_job_type.scheduled_job_type",
    "frappe.email.doctype.notification.notification",
    "frappe.email.doctype.email_queue.email_queue",
    "frappe.email.doctype.email_account.email_account",
    "frappe.integrations.doctype.google_calendar.google_calendar",
)


def modules(apps):
    """Frappe 公共清单 + 各产品 `hooks.pearnly_worker_preload`（去重、保持顺序）。"""
    names = list(FRAPPE_PRELOAD)
    for app in apps:
        try:
            hooks = importlib.import_module(f"{app}.hooks")
        except Exception as exc:
            print(f"worker preload: {app}.hooks not importable ({type(exc).__name__})", flush=True)
            continue
        names += list(getattr(hooks, "pearnly_worker_preload", ()))
    return list(dict.fromkeys(names))


def preload(names):
    loaded = 0
    for name in names:
        try:
            importlib.import_module(name)
            loaded += 1
        except Exception as exc:
            print(f"worker preload skipped {name}: {type(exc).__name__}: {exc}", flush=True)
    gc.freeze()  # 导入的对象移出 GC 追踪，fork 后少触碰共享页
    return loaded


class _Broadcast:
    """把原生那条 ``CLIENT TRACKING ON …`` 加上 ``BCAST`` 再发，其余（读回应、报错处理）仍由原生代码做。"""

    def __init__(self, conn):
        self._conn = conn

    def send_command(self, *args):
        return self._conn.send_command(*args, "BCAST")

    def read_response(self):
        return self._conn.read_response()


def broadcast_tracking():
    """fork 型 worker：任务子进程的 ``frappe.client_cache`` 用 Redis 的广播跟踪，不用默认的逐键登记（2026-12-24）。

    默认方式下 Redis 记着「哪个连接读过哪个键」，连接断了不清，留到那个键被改写为止（Redis 6.2 ``tracking.c`` disableTracking）。
    每个任务都是新进程、新连接，``app_hooks`` 这类几乎不改的键上就只增不减（实测每个空任务 5 条，活着的连接始终 3 个），
    挤占 redis-cache 的上限，把各站点的缓存淘汰掉。广播方式服务端不记键（redis.conf「no memory is used in the server side」），
    任何键改了都通知、连接断了自动注销；进程内缓存、失效处理都是原生那一套，别的进程改了照样看得到新值。
    只在本模块起的 fork 型 worker 里生效；网页等常驻进程连接少、不会越积越多，不动。"""
    from frappe.utils import redis_wrapper

    mixin = redis_wrapper._ClientTrackingMixin
    native = mixin._enable_client_tracking
    mixin._enable_client_tracking = lambda self, conn: native(self, _Broadcast(conn))


def forks():
    """任务是不是每个 fork 一个子进程（同 Frappe ``start_worker_pool`` 的判断）；不 fork 的进程常驻，照旧用默认方式。"""
    return os.environ.get("FRAPPE_BACKGROUND_WORKERS_NOFORK", "").lower() not in ("1", "true", "yes", "y", "t", "on")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pearnly_core.execution.worker")
    parser.add_argument("--queue", required=True)
    parser.add_argument("--num-workers", type=int)
    parser.add_argument("--preload", action="append", default=[], help="产品 App 名，可重复")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--burst", action="store_true", help="队列空了就退出（部署前自检用）")
    args = parser.parse_args(argv)
    os.chdir(os.path.join(os.environ.get("FRAPPE_BENCH", "/home/frappe/frappe-bench"), "sites"))
    names = modules(args.preload)
    print(f"worker preload: {preload(names)}/{len(names)} modules", flush=True)
    from frappe.utils import background_jobs

    if args.num_workers is None or forks():
        broadcast_tracking()
    if args.num_workers is None:
        background_jobs.start_worker(queue=args.queue, quiet=args.quiet, burst=args.burst)
    else:
        if args.queue == "ocr":
            from pearnly_core.execution import pool

            if pool.threads() > 1 and pool.no_fork():
                from pearnly_core.execution.ocr_worker import OcrWorker

                # 原生 start_worker_pool 不 fork 时用 FrappeWorkerNoFork：识别队列换成只换执行体的子类（见 ocr_worker）
                background_jobs.FrappeWorkerNoFork = OcrWorker
        background_jobs.start_worker_pool(queue=args.queue, num_workers=args.num_workers, quiet=args.quiet,
                                          burst=args.burst)


if __name__ == "__main__":
    main()
