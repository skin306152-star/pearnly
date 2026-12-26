#!/usr/bin/env python3
"""Run only audited zero-I/O DMS regressions; old scripts report via RESULT.

Do not glob sample-verify scripts: many other samples perform real business writes.
"""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CASES = ("client", "booking-foundation", "booking-payments", "booking-readback", "retry", "quota")
# Explicitly audited stdlib suites use unittest's exit status, not the legacy
# RESULT marker. Frappe-dependent snapshot suites run in the candidate image.
UNIT_TESTS = (
    "scripts/test-dms-snapshot-reader.py",
    "tests/test_dms_catalogue_reader.py",
    "tests/test_dms_company_catalogue_schema.py",
    "tests/test_dms_geo_list_reader.py",
    "tests/test_dms_eventlog_reader.py",
    "tests/test_dms_change_sync.py",
    "tests/test_dms_nightly_refresh.py",
    "tests/test_dms_connection_snapshots.py",
    "tests/test_dms_operator_advisors.py",
    "tests/test_dms_snapshot_storage.py",
    "tests/test_dms_manual_busy_retry.py",
    "tests/test_dms_read_priority_wait.py",
    "tests/test_dms_recording_fixes.py",
    "tests/test_dms_scan_retention.py",
    "tests/test_dms_snapshot_row_widths.py",
    "tests/test_dms_menu_manual.py",
    "tests/test_dms_customer_update_rules.py",
    "tests/test_dms_read_scope.py",
    "tests/test_dms_geo_near_match.py",
    "scripts/test-dms-customer-conflicts.py",
    "tests/test_dms_customer_reconcile.py",
    "tests/test_dms_customer_code_taken.py",
    "tests/test_dms_existing_customer_kept.py",
    "tests/test_dms_claim_legacy_customer.py",
    "tests/test_dms_booking_customer_gapfill.py",
    "tests/test_dms_booking_outcome.py",
    "tests/test_dms_booking_review.py",
    "tests/test_dms_card_address_line.py",
    "tests/test_dms_candidates_listed.py",
    "tests/test_dms_ask_missing.py",
    "tests/test_dms_customer_diff_normalize.py",
    "tests/test_dms_booking_review_fix.py",
    "tests/test_dms_booking_attach_repair.py",
    "tests/test_dms_login_retry.py",
    "tests/test_dms_input_checks.py",
    "tests/test_dms_line_button_labels.py",
    "tests/test_dms_car_freebies.py",
    "tests/test_dms_booking_freebies_write.py",
    "tests/test_dms_roster_search.py",
)

if __name__ == "__main__":
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(ROOT / "apps" / app) for app in ("pearnly_dms", "pearnly_core")))
    failed = False
    for case in CASES:
        result = subprocess.run([sys.executable, str(ROOT / f"scripts/sample-verify-dms-{case}.py")],
                                env=env, capture_output=True, text=True)
        passed = result.returncode == 0 and "RESULT: ALL PASS" in result.stdout and "RESULT: FAIL" not in result.stdout
        print(f"{case}: {'PASS' if passed else 'FAIL'}")
        print("\n".join(line for line in result.stdout.splitlines() if line.startswith("合计:")))
        if not passed:
            print(result.stdout); print(result.stderr)
            failed = True
    for script in UNIT_TESTS:
        result = subprocess.run([sys.executable, str(ROOT / script)],
                                env=env, capture_output=True, text=True)
        passed = result.returncode == 0
        print(f"{script}: {'PASS' if passed else 'FAIL'}")
        print("\n".join(line for line in result.stderr.splitlines() if line.startswith("Ran ")))
        if not passed:
            print(result.stdout); print(result.stderr)
            failed = True
    raise SystemExit(failed)
