"""要真实站点（真 MariaDB / Redis、真权限）的服务端测试：在自有的一次性实验栈里逐个跑，任一不过退出 1。

候选检查（`scripts/ci-candidate-checks.sh`）的 sites 车道跑 ``regression`` 那组（回归实验栈，`lab_init.py` 建站点），
snapshot 车道跑 ``dms-snapshot`` 那组。12-24 清点出这些测试从来没人跑，见 docs/work/2026-12-24-orphan-tests-apps-scripts.md。
只写栈内的样例数据，不连外部、不调模型、不发消息；没有实验栈标记就拒绝跑。

    env/bin/python /workspace/scripts/regression/site_tests.py regression|dms-snapshot
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH = Path("/home/frappe/frappe-bench")
MARKS = {"regression": "PEARNLY_REGRESSION_LAB", "dms-snapshot": "PEARNLY_DMS_SNAPSHOT_LAB"}
# 组 → {站点: [脚本路径（自己接站点名）或点分模块名]}；同一站点依次跑，不同站点并行
GROUPS = {
    "regression": {
        "erp.regression.localhost": [
            "pearnly_erp_portal.access.test_entry_company_integrity",
            "pearnly_erp_portal.access.test_entry_flow_acceptance",
            "pearnly_erp_portal.access.test_entry_permissions",
            "pearnly_erp_portal.access.test_native_boundaries",
            "pearnly_erp_portal.access.test_opening_native",
            "pearnly_erp_portal.inventory.test_opening_flow",
            "pearnly_erp_portal.patches.test_item_symbol_keys_site",
            "pearnly_erp_portal.patches.test_choice_book_site",
            "pearnly_erp_portal.express.test_link_now_site",
            "pearnly_erp_portal.masters.test_search_sql_parity",
            "scripts/test-erp-work-native.py",
            "scripts/test-erp-work-boards-native.py",
            "scripts/test-erp-retention-native.py",
            "scripts/test-growth-cleanup-native.py",
            "scripts/test-heic-native.py",
            "scripts/test-ai-usage-retention-native.py",
        ],
        "cowork.regression.localhost": [
            "pearnly_cowork.patches.test_item_symbol_keys_site",
            "scripts/test-cowork-recon-intake-native.py",
            "scripts/test-cowork-work-native.py",
            "scripts/test-cowork-work-boards-native.py",
            "scripts/test-cowork-retention-native.py",
            "scripts/test-assistant-runs-native.py",
            "scripts/test-line-outbox-native.py",
            "scripts/test-growth-cleanup-native.py",
            "scripts/test-heic-native.py",
        ],
        "dms.regression.localhost": ["scripts/test-growth-cleanup-native.py", "scripts/test-heic-native.py"],
        "control.regression.localhost": ["pearnly_control.payments.test_history"],
    },
    "dms-snapshot": {"dms-snapshot-lab.localhost": ["pearnly_core.payments.test_history"]},
}
# 这几个 ERP 测试只认带这个标记的站点；它们要建几十个员工，框架默认一小时只准建 60 个用户
SITE_CONFIG = {"erp.regression.localhost": {"pearnly_erp_pos_lab": True, "throttle_user_limit": 5000}}


def one(site: str, module: str) -> int:
    """在站点里跑一个模块（子进程）。"""
    import unittest

    import frappe

    frappe.init(site=site)
    frappe.connect()
    frappe.set_user("Administrator")
    suite = unittest.defaultTestLoader.loadTestsFromName(module)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    frappe.destroy()
    return 0 if result.wasSuccessful() and result.testsRun else 1


def run_site(site: str, targets: list[str]) -> list[str]:
    config = BENCH / "sites" / site / "site_config.json"
    if SITE_CONFIG.get(site):
        config.write_text(json.dumps({**json.loads(config.read_text()), **SITE_CONFIG[site]}, indent=2) + "\n")
    failed = []
    for target in targets:
        command = [f"/workspace/{target}", site] if target.endswith(".py") else [__file__, "--one", site, target]
        started = time.monotonic()
        done = subprocess.run([str(BENCH / "env/bin/python"), *command], cwd=BENCH / "sites", capture_output=True, text=True, stdin=subprocess.DEVNULL)
        print(f"{'ok  ' if done.returncode == 0 else 'FAIL'} {site} {target} ({time.monotonic() - started:.0f}s)", flush=True)
        if done.returncode:
            failed.append(target)
            print((done.stdout + done.stderr)[-6000:], flush=True)
    return failed


def main(argv: list[str]) -> int:
    if argv[:1] == ["--one"]:
        return one(*argv[1:])
    if len(argv) != 1 or argv[0] not in GROUPS:
        print(__doc__, file=sys.stderr)
        return 2
    if os.environ.get(MARKS[argv[0]]) != "1":
        raise SystemExit("Requires the task-owned laboratory")
    sites = GROUPS[argv[0]]
    with ThreadPoolExecutor(len(sites)) as pool:
        failed = [target for group in pool.map(run_site, sites, sites.values()) for target in group]
    print(f"{sum(map(len, sites.values())) - len(failed)} passed, {len(failed)} failed", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
