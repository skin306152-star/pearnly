#!/usr/bin/env bash
# Candidate-image checks for build-production.yml, run after the image is built and before it is published.
#
# Three independent lanes: offline checks in throwaway containers, the DMS flow laboratory and the DMS
# snapshot laboratory. The two laboratories use separate compose projects with no host ports, shared
# volumes or networks, so `parallel` runs all three at once: the stage takes as long as the slowest lane
# instead of the sum. The image is still published only when every lane passes (the publish step comes
# after this one), and the workflow's `always()` steps remove both laboratories.
#
# A fourth lane, sites (server tests that need a real ERP / Cowork / DMS / billing Site, 12-24), is on trial: branch
# pushes run it on a machine of its own (candidate-offline.yml), `parallel` and the production build do not, so it
# cannot hold back a release yet. Once three GitHub runs in a row on the integration head are green, add it to
# `parallel` and register it in scripts/release-gates.json and scripts/release-preflight.py.
#
# Usage: IMAGE=<candidate tag> scripts/ci-candidate-checks.sh parallel|offline|flow|snapshot|sites
#        CANDIDATE_APPS=1 scripts/ci-candidate-checks.sh parallel   本机 / 分支：不给 IMAGE 时用回归实验室登记的线上镜像（要先 docker pull），
#                                                                   挂本工作树源码跑三条车道，与生产构建同一套（12-20 起分支推送也跑三条）
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -z "${IMAGE:-}" ] && [ "${CANDIDATE_APPS:-}" = 1 ]; then
  IMAGE=$(grep -oE 'ghcr\.io/[a-z0-9./_-]+@sha256:[0-9a-f]{64}' infrastructure/compose/regression-lab.yml | head -1)
fi
: "${IMAGE:?set IMAGE to the candidate image (or CANDIDATE_APPS=1 to use the production image from regression-lab.yml)}"
PY=/home/frappe/frappe-bench/env/bin/python
FLOW=(docker compose -p pearnly-dms-flow-lab -f infrastructure/compose/dms-flow-lab.yml)
SNAPSHOT=(docker compose -p pearnly-dms-snapshot-lab -f infrastructure/compose/dms-snapshot-lab.yml)
SITES=(docker compose -p pearnly-site-tests-lab -f infrastructure/compose/regression-lab.yml)
export PEARNLY_FLOW_LAB_IMAGE="$IMAGE" PEARNLY_SNAPSHOT_LAB_IMAGE="$IMAGE"

# Every command is timed, so a slow lane shows where its time went.
run() { local start=$SECONDS; "$@"; echo "  (+$((SECONDS - start))s) ${*: -1}"; }

# CANDIDATE_APPS=1：镜像是线上那版（不是这次构建的候选），把本工作树五个 App 的源码挂进镜像，测到的才是这个提交
# （分支与列车用生产镜像跑，见 .github/workflows/candidate-offline.yml；build-production.yml 不设，测的就是候选镜像本身）
APP_MOUNTS=()
if [ "${CANDIDATE_APPS:-}" = 1 ]; then
  for app in pearnly_core pearnly_cowork pearnly_dms pearnly_erp_portal pearnly_control; do
    [ -d "apps/$app/$app" ] && APP_MOUNTS+=(-v "$PWD/apps/$app/$app:/home/frappe/frappe-bench/apps/$app/$app:ro")
  done
fi
offline_py() { run docker run --rm --network none ${APP_MOUNTS[@]+"${APP_MOUNTS[@]}"} --entrypoint "$PY" "$@"; }

offline() {
  # CC 工具一致检查（ADR-027 标准二）：要导入两个产品的工具声明，只能在镜像里跑
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/scripts/check-cc-tools.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_cloud_onboarding.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_channel_setup.py
  # 11-09 清点出没人跑、要镜像依赖的存量单测（清单在脚本里）
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/scripts/run-offline-tests.py --image
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_menu_publish_lock.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_surfaces.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_unbound_text.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_book_choice.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_core_line_token.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_core_line_chunks.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_no_push.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_web_multipart.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_upload_files_on_disk.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_search_and_loading.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_lane.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_line_lane_phase2.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_codes_per_company.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_gs1_codes.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_stocktake_photos.py
  # Stock count export: photos kept in the originals store are drawn, an unreadable one leaves a note instead of failing the file (12-21).
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_stock_count_export_photos.py
  # The Desk reloads itself when a Frappe startup script is missing: the names it looks for exist in the pinned bundles.
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_desk_startup_scripts.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_stock_count_search.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_count_import.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_products_batch.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_sheet_import.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_large_lists.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_party_search.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_equal_rows.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_item_symbol_keys.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_default_company_warehouse.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_terminal_main_warehouse.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_product_origin_backfill.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_product_category_master.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_report_menu_roles.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_stock_count_workbook.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_stock_card_export.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_excel_print_setup.py
  # 00:30 in Bangkok on a container whose clock is UTC: every product still takes the new day.
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_site_time_runtime.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_printing.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_print_security.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_pdf_css_threads.py
  offline_py -v "$PWD:/candidate:ro" "$IMAGE" /candidate/tests/test_erp_purchase_voucher.py
  offline_py -v "$PWD:/candidate:ro" \
    -e PYTHONPATH=/candidate/apps/pearnly_dms:/candidate/apps/pearnly_core:/candidate/apps/pearnly_control \
    "$IMAGE" /candidate/tests/test_dms_entrypoints.py
  offline_py "$IMAGE" -m unittest pearnly_erp_portal.integrations.test_line_intake pearnly_erp_portal.recognition.test_payment pearnly_erp_portal.integrations.test_cc_intake pearnly_erp_portal.express.test_operator_intake pearnly_erp_portal.express.test_walk_in pearnly_erp_portal.express.test_book_match pearnly_erp_portal.express.test_party_identity pearnly_erp_portal.express.test_guide_ledger pearnly_erp_portal.team.test_identity \
    pearnly_control.account.test_member_service pearnly_control.account.test_repool pearnly_control.account.test_identity_pools.TestPools pearnly_core.account.test_line_login pearnly_core.account.test_identity_callback pearnly_core.account.test_names pearnly_core.account.test_languages pearnly_core.account.test_oidc_session_hint pearnly_core.account.test_oidc_http pearnly_core.account.test_after_response pearnly_core.ocr_models.test_orient pearnly_core.execution.test_job_language \
    pearnly_core.execution.test_pool pearnly_core.execution.test_recycle pearnly_core.execution.test_provider_wait \
    pearnly_core.execution.test_vertex_overflow pearnly_core.execution.test_admission pearnly_core.execution.test_pages \
    pearnly_core.execution.test_call_progress pearnly_core.execution.test_wake pearnly_core.execution.test_run_timing pearnly_core.execution.test_reasons pearnly_core.execution.test_notify_result pearnly_core.execution.test_replay pearnly_core.execution.test_worker \
    pearnly_core.account.test_native_account_password pearnly_core.account.test_preferences \
    pearnly_core.execution.test_permit_lease pearnly_core.execution.test_region_budget pearnly_core.execution.test_resume_unknown \
    pearnly_dms.operators.test_line_account
  for script in scripts/test-dms-line-runtime.py scripts/test-dms-session-reuse.py scripts/test-dms-first-read.py scripts/test-dms-id-card-reads.py scripts/test-session-lock.py scripts/test-dms-line-language.py scripts/test-dms-intake-queue.py scripts/test-dms-query-output.py scripts/test-dms-customer-write-flow.py \
                tests/test_teardown_members.py scripts/test-dms-query-snapshots.py scripts/test-dms-snapshot-consumers.py \
                tests/test_cowork_no_company_scope.py tests/test_cowork_line_intake.py tests/test_cowork_line_ask.py \
                tests/test_cowork_remote_ocr.py tests/test_cowork_remote_forward.py tests/test_cowork_direct_upload.py \
                tests/test_claude_ocr_products.py tests/test_claude_ocr_held.py tests/test_cowork_originals_edge.py tests/test_originals_store.py tests/test_recon_originals.py tests/test_originals_registered.py \
                tests/test_cowork_ocr_tasks.py \
                tests/test_cowork_recon_scanned_docs.py tests/test_cowork_recon_progress.py \
                tests/test_cowork_recon_waiting.py tests/test_cowork_recon_slots.py tests/test_cowork_recon_resume.py tests/test_cowork_recon_result_conflict.py \
                tests/test_cowork_recon_presets.py tests/test_cowork_recon_scale.py tests/test_cowork_recon_pdf_account.py tests/test_cowork_recon_bank_name.py tests/test_cowork_bank_sheets.py tests/test_cowork_reconciliation_gl_sheets.py \
                tests/test_cowork_core_notifications.py tests/test_control_billing_gate.py \
                tests/test_control_billing_usage_counter.py tests/test_cowork_recon_bulk_rows.py tests/test_control_billing_price.py tests/test_cowork_bank_page_checks.py \
                tests/test_desk_first_load.py tests/test_cowork_source_lock_scope.py \
                tests/test_cowork_recon_speed.py tests/test_cowork_intake_live.py \
                tests/test_cowork_billing_wait.py tests/test_cowork_recon_view_store.py tests/test_cowork_bank_warnings.py tests/test_cowork_recon_failure_text.py \
                tests/test_cowork_recognized_names.py tests/test_cowork_document_manifest.py tests/test_cowork_pdf_text_cache.py \
                tests/test_cowork_history_indexes.py tests/test_cowork_provider_runtime.py tests/test_cowork_intake_pages.py tests/test_cowork_history_total.py \
                tests/test_dms_query_push.py tests/test_dms_stock_report.py tests/test_erp_recognise_background.py tests/test_cowork_ocr_replay.py tests/test_heic_uploads.py tests/test_multipage_tiff.py tests/test_dms_account_check_background.py tests/test_exports.py tests/test_export_choices.py tests/test_exports_stepped.py tests/test_erp_collection_slips.py tests/test_erp_stock_sheet.py tests/test_cowork_bank_day_month.py \
                tests/test_cowork_report_writes.py tests/test_cowork_companion_liveness.py tests/test_cowork_companion_reports.py tests/test_cowork_companion_register.py tests/test_cowork_folder_computers.py \
                tests/test_cowork_roundtrip_language.py tests/test_cowork_bank_net_settlement.py tests/test_assistant_push.py tests/test_cowork_push_account.py \
                tests/test_cowork_readback_workbooks.py tests/test_cowork_tax_workbook.py tests/test_cowork_pos_xlsx.py \
                tests/test_cowork_mrerp_push.py tests/test_mrerp_push_again.py tests/test_mrerp_account_session.py tests/test_mrerp_ledger_check.py tests/test_ledger_guard.py tests/test_cowork_into_document.py tests/test_cowork_mrerp_collector.py tests/test_cowork_mrerp_catalog.py \
                tests/test_cowork_mrerp_menus.py tests/test_mrerp_rules_golden.py tests/test_mrerp_item_units_import.py tests/test_cowork_mrerp_cc_login.py \
                tests/test_erp_mrerp_golden.py tests/test_erp_mrerp_collection.py tests/test_cowork_mrerp_operator.py tests/test_cowork_mrerp_operator_channel.py tests/test_party_several_migrate.py \
                tests/test_mrerp_known_parties.py tests/test_mrerp_duplicate_parties.py; do
    offline_py -v "$PWD:/candidate:ro" "$IMAGE" "/candidate/$script"
  done
}

flow() {
  run "${FLOW[@]}" up -d --wait db redis bench
  for script in dms-flow-lab-init.py test-line-usage-redis.py test-dms-native-flow.py test-dms-native-recovery.py \
                test-dms-state-store-native.py; do
    run "${FLOW[@]}" exec -T bench env/bin/python "/workspace/scripts/$script"
  done
  run "${FLOW[@]}" exec -T -w /home/frappe/frappe-bench/sites bench "$PY" -c 'import frappe,runpy; frappe.init(site="dms-flow-lab.localhost"); frappe.connect(); frappe.set_user("Administrator"); runpy.run_path("/workspace/scripts/sample-verify-dms-booking-flow.py")["main"]()'
}

snapshot() {
  run "${SNAPSHOT[@]}" up -d --wait db redis bench
  for script in dms-snapshot-lab-init.py test-dms-snapshot-store-native.py test-dms-snapshot-reads-native.py \
                test-dms-manual-native.py test-dms-snapshot-queue-native.py \
                test-dms-customer-attempt-native.py test-dms-ocr-timing-native.py test-dms-operator-advisors-native.py \
                test-worker-tracking-native.py test-finalize-site-native.py; do
    run "${SNAPSHOT[@]}" exec -T bench env/bin/python "/workspace/scripts/$script"
  done
  run "${SNAPSHOT[@]}" exec -T bench env/bin/python /workspace/scripts/regression/site_tests.py dms-snapshot
}

# 要真实站点的服务端测试（12-24 清点出没人跑的）：回归实验栈建 ERP、Cowork 与计费控制面三个站点，清单在 site_tests.py。
# 端口避开回归实验栈的默认口，本机可以和别的栈一起起
sites() {
  export PEARNLY_REGRESSION_LAB_IMAGE="$IMAGE" REGRESSION_LAB_PORT="${REGRESSION_LAB_PORT:-18761}" \
    REGRESSION_LAB_PORT_COWORK="${REGRESSION_LAB_PORT_COWORK:-18762}" REGRESSION_LAB_PORT_DMS="${REGRESSION_LAB_PORT_DMS:-18763}"
  run "${SITES[@]}" up -d --wait
  run "${SITES[@]}" exec -T bench env/bin/python /workspace/scripts/regression/lab_init.py erp.regression.localhost cowork.regression.localhost dms.regression.localhost
  run "${SITES[@]}" exec -T bench env/bin/python /workspace/scripts/regression/site_tests.py regression
}

parallel() {
  local logs lane i status=0 result
  local lanes=(offline flow snapshot) pids=()
  logs=$(mktemp -d)
  for lane in "${lanes[@]}"; do
    ( SECONDS=0; bash "$0" "$lane"; echo "[$lane] finished in ${SECONDS}s" ) > "$logs/$lane.log" 2>&1 &
    pids+=("$!")
  done
  for i in "${!lanes[@]}"; do
    lane=${lanes[$i]}
    if wait "${pids[$i]}"; then result=passed; else result=FAILED; status=1; fi
    echo "::group::$lane lane $result"
    cat "$logs/$lane.log"
    echo "::endgroup::"
    [ "$result" = passed ] || echo "::error::candidate check lane '$lane' failed (log above)"
  done
  rm -rf "$logs"
  return "$status"
}

case "${1:-}" in
  parallel|offline|flow|snapshot|sites) "$1" ;;
  *) echo "usage: IMAGE=<image> $0 parallel|offline|flow|snapshot|sites" >&2; exit 2 ;;
esac
