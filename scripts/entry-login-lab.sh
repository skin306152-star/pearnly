#!/bin/sh
# Sign-in mix-up laboratory (docs/work/2026-12-22-login-mixup.md): who types is who gets in, at every sign-in entry.
#
# Real Frappe sites (the CC entry, billing, two ERP, one DMS, two Cowork tenants), a real Keycloak 26.7.4 with both
# account pools set up by the production scripts, a fake LINE. Own compose project and volumes, synthetic data only;
# publishes 127.0.0.1:8449 (TLS) and nothing else. `verify` drives a real Chromium on the host:
#   PEARNLY_PLAYWRIGHT_PYTHON=~/pearnly-devtools/e2e-venv/bin/python sh scripts/entry-login-lab.sh all
set -eu
cd "$(dirname "$0")/.."
dc() { docker compose -f infrastructure/compose/entry-login-lab.yml "$@"; }
in_bench() { dc exec -T bench sh -c "cd /home/frappe/frappe-bench && $1" </dev/null; }
py() { dc exec -T bench /home/frappe/frappe-bench/env/bin/python "/lab/scripts/$1" </dev/null; }

up() {
  dc up -d
  in_bench 'printf "frappe\nerpnext\npearnly_core\npearnly_dms\npearnly_cowork\npearnly_erp_portal\npearnly_control\n" > sites/apps.txt
    env/bin/python -c "import json;p=\"sites/common_site_config.json\";d=json.load(open(p));d.update(db_host=\"mariadb\",db_port=3306,redis_cache=\"redis://redis-cache:6379\",redis_queue=\"redis://redis-queue:6379\",redis_socketio=\"redis://redis-queue:6379\",serve_default_site=False);json.dump(d,open(p,\"w\"))"
    for s in erp.lab erp2.lab dms.lab cowork.lab cowork2.lab billing.lab cc.lab control.lab; do [ -d sites/$s ] || bench new-site $s --db-root-password lab-root-only --admin-password lab-admin-only --mariadb-user-host-login-scope=% --install-app pearnly_core; done
    for s in billing.lab cc.lab control.lab; do bench --site $s list-apps | grep -q pearnly_control || bench --site $s install-app pearnly_control; done
    mkdir -p sites/assets && { [ -f sites/assets/assets.json ] || echo "{}" > sites/assets/assets.json; }
    for a in frappe pearnly_core; do ln -sfn /home/frappe/frappe-bench/apps/$a/$a/public sites/assets/$a; done'
}
serve() {
  dc restart -t 3 bench  # the web process is started below, so this is how it picks up changed code
  dc exec -T -d bench sh -c 'cd /home/frappe/frappe-bench/sites && exec ../env/bin/gunicorn -b 0.0.0.0:8000 -w 3 --threads 4 -t 120 frappe.app:application > /tmp/web.log 2>&1'
  sleep 6
}
verify() {
  "${PEARNLY_PLAYWRIGHT_PYTHON:-python3}" scripts/entry-login-lab-verify.py "$@"
}
command=${1:-all}
[ $# -gt 0 ] && shift
case "$command" in
  up) up ;;
  setup) py entry-login-lab-keycloak.py && py entry-login-lab-sites.py ;;
  serve) serve ;;
  members) py entry-login-lab-members.py ;;
  verify) verify "$@" ;;
  callback) python3 scripts/entry-login-lab-callback.py "$@" ;;
  all) up && py entry-login-lab-keycloak.py && py entry-login-lab-sites.py && serve && py entry-login-lab-members.py && verify "$@" ;;
  down) dc down --volumes ;;
  *) echo "usage: $0 up|setup|serve|members|verify|all|down" >&2; exit 2 ;;
esac
