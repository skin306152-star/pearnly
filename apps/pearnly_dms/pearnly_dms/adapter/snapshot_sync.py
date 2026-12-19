"""Manual groups: complete native forms plus compatible LINE projections."""
import logging
import math
import time

import frappe

from pearnly_dms.adapter import parallel_reads
from pearnly_dms.adapter.operations import run_logged_in
from pearnly_dms.client.catalogue_reader import start_catalogues, advance_catalogues
from pearnly_dms.client.snapshot_reader import (
    advance_customers, start_customers, collect_vehicle_options, collect_company_options, SnapshotLimits,
)
from pearnly_dms.masters.company_banks import fetch_payment_bank_masters
from pearnly_dms.snapshots import manual, store

logger = logging.getLogger(__name__)

#: 客户组一步最多处理的节点数（列表页 / 客户详情各算一个）。
CUSTOMER_STEP_NODES = 400


def refresh(endpoint, *, request_id=None, dataset="directory", params=None):
    # Old scheduled jobs and the retired three-group contract cannot acquire IO.
    if not request_id or dataset not in {"vehicles", "company", "customers"}:
        return {"ok": False, "retired": True}
    manual.assert_active(endpoint, dataset, request_id)
    expected = store.scope(endpoint)
    started = time.time()
    checkpoint = store.stage(endpoint, dataset)
    if checkpoint is not None and (not isinstance(checkpoint, dict)
            or checkpoint.get("version") != 2
            or not {"version", "started_at", "phase", "tree"} <= set(checkpoint)
            or set(checkpoint) - {"version", "started_at", "phase", "tree", "customers", "index_published"}
            or checkpoint["phase"] not in {"catalogues", "projection"}
            or isinstance(checkpoint["started_at"], bool)
            or not isinstance(checkpoint["started_at"], (int, float))
            or not math.isfinite(checkpoint["started_at"])
            or not 0 < checkpoint["started_at"] <= started + 1
            or started - checkpoint["started_at"] > manual.REQUEST_AGE):
        checkpoint = None
    # 单步读取租约。车型颜色是逐个车型读的（rayong 有 457 个车型），收尾投影要 30 多秒，
    # 旧的 30 秒必然把它掐断；队列给这一步的硬上限是 420 秒，取 120 秒足够又安全。
    limits = SnapshotLimits(max_seconds=120)
    # 失败时打印用：客户组读到哪一段（阶段、原生计数、列表与详情各读了多少）。
    customer_progress = {}

    def capture(client, adapter):
        nonlocal checkpoint
        if checkpoint is None:
            checkpoint = {"version": 2, "started_at": started, "phase": "catalogues",
                "tree": start_catalogues(client, "customer_aux" if dataset == "customers" else dataset,
                                         limits=limits)}
        stage = dict(checkpoint)
        if stage["phase"] == "catalogues":
            tree = advance_catalogues(client, stage["tree"], max_nodes=100, limits=limits)
            stage["tree"] = tree
            if tree["done"]:
                stage["phase"] = "projection"
            return {"ok": True, "stage": stage, "processed": tree["processed"], "total": tree["total"]}
        # A projection resumes in a new process: revalidate the completed private
        # catalogue before trusting it. A done checkpoint performs no HTTP here.
        checked = advance_catalogues(client, stage["tree"], max_nodes=1, limits=limits)
        if not checked["done"] or checked["dataset"] != ("customer_aux" if dataset == "customers" else dataset):
            raise store.SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
        catalogues = checked["data"]["catalogues"]
        if dataset == "vehicles":
            projection = collect_vehicle_options(client, catalogues=catalogues, limits=limits)
        elif dataset == "company":
            projection = collect_company_options(client, catalogues=catalogues,
                bank_reader=lambda: fetch_payment_bank_masters(adapter, client=client), limits=limits)
        else:
            if "customers" not in stage:
                customer_progress["phase"] = "start"
                stage["customers"] = start_customers(client,
                    extra_customer_ids=store.overlay_customer_ids(endpoint), limits=limits)
            # 每步尽量多做：每一步都要排一次队、恢复会话、存一次检查点。详情并行读（同一会话 4 个并发，
            # `adapter/parallel_reads`）后一步 400 个客户约二三十秒，远在 120 秒租约内；
            # ris 15,155 个客户由 156 步降到约 38 步（2026-09-27）。
            before = stage["customers"]
            customer_progress.update(phase=before.get("phase"), count=before.get("count"),
                                     listed=len(before.get("ids") or ()),
                                     detailed=len(before.get("customers") or {}))
            with parallel_reads.attached(client):
                tree = advance_customers(client, stage["customers"], max_nodes=CUSTOMER_STEP_NODES,
                                         limits=limits)
            stage["customers"] = tree
            prefixes = [[cid, row["fields"]["txtprefixname"]] for cid, row in catalogues["prefix"].items()]
            # 列表读完就先发布客户索引（编号/姓名/证号 + 称谓）：LINE 查重马上能用，
            # 逐个客户的详情再慢慢读（用户 2026-09-27；ris 详情一次约 69 分钟）。
            index = _ready_index(tree, prefixes) if not stage.get("index_published") else None
            if index is not None:
                stage["index_published"] = True
            if tree["phase"] != "done":
                out = {"ok": True, "stage": stage, "processed": len(tree["customers"]), "total": tree["count"],
                       "usable": bool(stage.get("index_published"))}
                if index is not None:
                    out["index"] = index
                return out
            if not prefixes:
                raise store.SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
            projection = {"customers": tree["customers"], "prefixes": prefixes}
        return {"ok": True, "data": {"catalogues": catalogues, **projection},
                "count": sum(stage["tree"]["counts"].values()) + len(projection.get("customers", {}))}

    result = run_logged_in(endpoint, capture, authoritative_read=True, background=True, read_only_batch=True)
    frappe.db.commit()
    with manual.publish_guard(endpoint, dataset, request_id):
        if not result.get("ok"):
            if result.get("error_code") == "ERR_DMS_SNAPSHOT_BUSY":
                return {**result, "busy": True}
            code = result.get("error_code")
            # 只有"这一代不算数"的失败才丢断点。可续读的失败（传输抖动、单步时间
            # 租约用完）保留检查点，下一步接着读；否则数据量大的租户永远读不完。
            if code == "ERR_DMS_SNAPSHOT_INCOMPLETE":
                store.checkpoint(endpoint, None, dataset=dataset, expected_scope=expected)
            # 留痕：只记计数、阶段和采集器的原因短语，不记响应体、也不记客户字段。
            # `catalogue_*` 是基础目录树；客户组另记客户这一步**开始时**读到哪里（`customers_step_start_*`）。
            # 2026-12-10：以前只打印目录树，`done=True seconds=4.x` 被误读成"客户列表 5 秒就失败"，
            # 真正的原因（`raw_error`）没有落日志，ris 的客户组因此静默失败了 47 天。
            tree = (checkpoint or {}).get("tree") or {}
            logger.warning(
                "DMS snapshot read failed dataset=%s endpoint=%s code=%s reason=%s "
                "catalogue_phase=%s catalogue_done=%s catalogue_requests=%s customers_step_start_phase=%s "
                "customers_step_start_count=%s customers_step_start_listed=%s customers_step_start_detailed=%s resumes=%s",
                dataset, endpoint, code, " ".join(str(result.get("raw_error") or "").split())[:300],
                tree.get("phase"), tree.get("done"), (tree.get("usage") or {}).get("requests"),
                customer_progress.get("phase"), customer_progress.get("count"),
                customer_progress.get("listed"), customer_progress.get("detailed"),
                code != "ERR_DMS_SNAPSHOT_INCOMPLETE")
            store.failed(endpoint, dataset, code, expected_scope=expected)
            frappe.db.commit()
            return result
        complete = "data" in result
        if result.get("index") is not None:
            store.publish(endpoint, "customer_index", result["index"], checkpoint["started_at"],
                          expected_scope=expected)
        if complete:
            store.publish(endpoint, dataset, result["data"], checkpoint["started_at"], expected_scope=expected)
            store.checkpoint(endpoint, None, dataset=dataset, expected_scope=expected)
        else:
            store.checkpoint(endpoint, result["stage"], dataset=dataset, expected_scope=expected)
    frappe.db.commit()
    count = result.get("count", result.get("processed", 0))
    return {"ok": True, "complete": complete, "count": count, "processed": count,
            "total": count if complete else result.get("total"),
            "usable": complete or bool(result.get("usable"))}


def _ready_index(tree, prefixes):
    """列表阶段已经读完、索引完整时返回要发布的客户索引；否则 None（不发布半份）。"""
    index = tree.get("index")
    if tree["phase"] == "list" or not isinstance(index, dict) or not prefixes:
        return None
    if len(index) != tree["count"] or set(index) != set(tree["ids"]):
        return None
    return {"index": index, "prefixes": prefixes}


# ── 客户组小表（称谓、客户分店、客户银行）白天单独重读（12-19 G4/G5，由 `change_sync` 排队） ──────
#: 最多翻几步目录（每步至多 `AUX_STEP_NODES` 个原生读取）；读不完就作罢，凌晨照读。
AUX_STEPS = 10
AUX_STEP_NODES = 50


def refresh_customer_aux(endpoint):
    """后台任务：读一遍客户组小表（称谓、客户分店、客户银行），只换掉本地快照里的这几张表与称谓下拉。

    同一个读档会话、只读批次（遇到操作员交互就让路）；读不完整就什么都不换（凌晨照读）。"""
    def work(client, adapter):
        state = start_catalogues(client, "customer_aux")
        for _ in range(AUX_STEPS):
            state = advance_catalogues(client, state, max_nodes=AUX_STEP_NODES)
            if state["done"]:
                return {"ok": True, "catalogues": state["data"]["catalogues"]}
        return {"ok": False, "error_code": "ERR_DMS_SNAPSHOT_INCOMPLETE"}

    try:
        expected_scope = store.scope(endpoint)
        result = run_logged_in(endpoint, work, authoritative_read=True, background=True, read_only_batch=True)
        if not result.get("ok"):
            logger.warning("[dms changes] 客户组小表没读完（%s），留给凌晨", result.get("error_code"))
            return {"ok": False}
        replaced = store.replace_customer_aux(endpoint, result["catalogues"], expected_scope=expected_scope)
        logger.info("[dms changes] 客户组小表已更新：%s", ", ".join(replaced) or "无")
        return {"ok": True, "datasets": replaced}
    except Exception:
        logger.warning("[dms changes] 客户组小表重读失败，留给凌晨", exc_info=True)
        return {"ok": False}
