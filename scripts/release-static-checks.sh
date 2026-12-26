#!/usr/bin/env bash
# 发版构建打镜像之前的静态检查。Development checks 与 build-production.yml 都只调用这一个入口，跑的是同一组命令。
#
# 起因（12-26）：开发检查经 check-dms-offline.py 跑 test-dms-snapshot-reader.py，那个入口替它带上了 pearnly_core 的
# 路径；发版构建直接跑同一个文件，少了那条路径，打了发布标记才红。
#
# 每条都在不带 PYTHONPATH 的环境里直接执行，要用哪个 App 的代码由脚本自己加路径。加减检查只改这里，
# 不在工作流里另写（check-release-gates.py 会拦）。最后一条要先 npm ci --prefix frontend。
set -euo pipefail
cd "$(dirname "$0")/.."
unset PYTHONPATH

run() { echo "== $*"; "$@"; }

run python3 scripts/check-architecture.py
run python3 scripts/test-dms-call-contracts.py
run python3 scripts/test-dms-customer-identity.py
run python3 scripts/test-dms-snapshot-reader.py
run node scripts/production/test-issue-actions.cjs
run node tests/test-line-stocktake.cjs
run node --test tests/test_pos_lifecycle.js
run node --test scripts/test-dms-editor-snapshot.cjs
