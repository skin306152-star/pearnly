#!/usr/bin/env bash
# 生产部署后的回读（在生产机上跑，只读）：deploy-run.sh 最后一步调用，也可单独重跑：
#   bash /opt/pearnly/deploy/scripts/production/deploy-readback.sh <镜像@sha256:…> <部署开始的 Unix 秒>
# 检查项同 production-deploy-steps 第 3 步：
#   - pearnly-production- 下的 Frappe 容器全在新镜像，三个产品的 active-image-<产品>.json 是新镜像；
#   - 识别进程带 FRAPPE_BACKGROUND_WORKERS_NOFORK=1；
#   - 三个产品网页容器里的全部站点 maintenance_mode=0、部署开始后 Error Log 为 0（按各站点自己的时区换算）；
#     维护中定时任务被拒的「Scheduled jobs can't run in maintenance mode」与网页请求被挡的 SessionStopped 单独列出、不算问题（10-25 人工回读同样判定）；
#     每个租户另列页面报错回传（Error Log「Browser error」）：部署后的条数（算在 Error Log 里、非 0 即问题）和部署前 24 小时的条数（对照）；
#   - mrerp / erpcowork / ris 的 /api/method/ping 200，fatcc.com 首页 200（它的 ping 本来就 403；刚换完基础层会 502 十几秒，每个域名最多重试 6 次）；
#   - 配了 LIFF 的每个站点（站点配置 pearnly_line_liff_id）：LIFF 落地地址是规定的（ERP / Cowork 站点根，DMS /liff/dms-booking），
#     ERP / Cowork 从 LINE 打开的入口不登录走一遍不出 404（check-liff-endpoints.py，只读、不要密钥；11-03 子路径落地 404 事故）；
#   - 产品地图里标了上线必验的入口：每个正式租户 × 每一行的探针走一遍（check-tenant-entries.py，只读、不登录；
#     导出 product-map.json 在镜像构建时生成、随部署工具同步过来；11-04 产品地图 E 块）；
#   - 站外 LINE 表面（富菜单）：三个产品每个站点 LINE 上现挂的与这一版代码应有的一致（pearnly_core.line_surfaces check；没渠道凭据的跳过并列出）；
#   - mariadb 内存只用 docker stats 看，不 exec 进数据库容器。
# 这一批特有的表、字段、补丁检查不在这里，按发布记录另做。退出码：0 全部通过，1 有问题（逐项打印）。
set -u

image=${1:?image}
since=${2:?since}
ROOT=${PEARNLY_DEPLOY_ROOT:-/opt/pearnly/deploy}
PING_WAIT_SECONDS=${PEARNLY_DEPLOY_PING_WAIT_SECONDS:-10}
problems=0
problem() { printf '  PROBLEM %s\n' "$*"; problems=$((problems + 1)); }

echo "-- containers on the new image"
# 容器清单只列一次；列不出、一个都没有都是问题：空清单会让下面几项一个都没查就算过（D-250）
names=$(docker ps --format '{{.Names}}') || problem "cannot list the containers"
production=$(grep '^pearnly-production-' <<< "$names")
[[ -n "$production" ]] || problem "no pearnly-production containers found"
# 该在跑的服务名单取自 compose：少了的、停了的不在 `docker ps` 里，光查在跑的发现不了
services=$(grep -oE '^  ((erp|cowork|dms)-[a-z-]+|billing-web):$' "$ROOT/infrastructure/production/compose.yml" | tr -d ' :')
[[ -n "$services" ]] || problem "cannot read the services from compose.yml"
for service in $services; do
  grep -qxF "pearnly-production-$service-1" <<< "$production" || problem "pearnly-production-$service-1 is not running"
done
for c in $production; do
  current=$(docker inspect -f '{{.Config.Image}}' "$c") && [[ -n "$current" ]] || { problem "$c: cannot read its image"; continue; }
  case "$current" in
    *pearnly/frappe*) [[ "$current" == "$image" ]] || problem "$c runs $current" ;;
  esac
done
for product in erp cowork dms; do
  grep -qF "\"$image\"" "$ROOT/active-image-$product.json" 2>/dev/null || problem "active-image-$product.json is not the new image"
done

echo "-- ocr-worker NOFORK"
workers=$(grep 'ocr-worker' <<< "$production")
[[ -n "$workers" ]] || problem "no ocr-worker containers found for the NOFORK check"
for c in $workers; do
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" | grep -qx 'FRAPPE_BACKGROUND_WORKERS_NOFORK=1' \
    && echo "  $c ok" || problem "$c has no FRAPPE_BACKGROUND_WORKERS_NOFORK=1"
done

echo "-- PEARNLY_DEPLOYMENT=production on every Frappe container (CC agent: unset ones only reuse the production agent)"
checked=0
for c in $(grep -E '^pearnly-production-.*-(web|worker|scheduler|dispatch)-[0-9]+$' <<< "$production"); do
  checked=$((checked + 1))
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$c" | grep -qx 'PEARNLY_DEPLOYMENT=production' \
    || problem "$c has no PEARNLY_DEPLOYMENT=production"
done
[[ $checked -gt 0 ]] && echo "  $checked containers checked" || problem "no Frappe containers found for the PEARNLY_DEPLOYMENT check"

echo "-- sites: maintenance and Error Log since $(date -u -r "$since" +%FT%TZ 2>/dev/null || date -u -d "@$since" +%FT%TZ)"
list_sites='import json, os
for s in sorted(os.listdir("sites")):
    path = os.path.join("sites", s, "site_config.json")
    if os.path.isfile(path):
        conf = json.load(open(path))
        print(s, conf.get("maintenance_mode", 0), str(conf.get("pearnly_line_liff_id") or "").strip() or "-")'
# 停服那一段本来就会记下的两种，单独列出、不算问题：定时任务被拒，网页请求被挡（SessionStopped，Frappe 只在维护中抛）。
# 每个站都关站以后（D-251）每站都会有，算成新报错的话部署必停在回读、续跑也过不去
in_maintenance="(error like '%Scheduled jobs can''t run in maintenance mode%' or error like '%SessionStopped%')"
liff_rows=""
for product in erp cowork dms; do
  web=pearnly-production-$product-web-1
  sites=$(docker exec -w /home/frappe/frappe-bench "$web" python3 -c "$list_sites" </dev/null) || { problem "$web: cannot list sites"; continue; }
  [[ -n "$sites" ]] || problem "$web: no sites"
  while read -r site maintenance liff; do
    [[ -n "$site" ]] || continue
    [[ -n "$liff" && "$liff" != - ]] && liff_rows+="$product $site $liff"$'\n'
    [[ "$maintenance" == 0 ]] || problem "$site maintenance_mode=$maintenance"
    # 没设时区按曼谷；读不出是问题：时区猜错，下面数的就不是部署之后的报错
    zone=$(docker exec -w /home/frappe/frappe-bench "$web" bench --site "$site" mariadb -N -e \
      "select defvalue from tabDefaultValue where parent='__default' and defkey='time_zone'" </dev/null 2>/dev/null) \
      || { problem "$site: cannot read its time zone, Error Log not checked"; continue; }
    zone=${zone##*$'\n'}
    local_since=$(python3 -c 'import datetime, sys, zoneinfo
print(datetime.datetime.fromtimestamp(int(sys.argv[1]), zoneinfo.ZoneInfo(sys.argv[2] or "Asia/Bangkok")).strftime("%Y-%m-%d %H:%M:%S"))' "$since" "${zone:-Asia/Bangkok}")
    counts=$(docker exec -w /home/frappe/frappe-bench "$web" bench --site "$site" mariadb -N -e \
      "select sum(not $in_maintenance), sum($in_maintenance), sum(method like 'Browser error%'),
              (select count(*) from \`tabError Log\` where method like 'Browser error%' and creation >= '$local_since' - interval 1 day and creation < '$local_since')
       from \`tabError Log\` where creation >= '$local_since'" \
      </dev/null 2>/dev/null | tail -1)
    read -r errors rejected browser browser_before <<< "$counts"
    [[ "$errors" == NULL ]] && errors=0
    [[ "$rejected" == NULL ]] && rejected=0
    [[ "$browser" == NULL ]] && browser=0
    echo "  $site maintenance=$maintenance errors_since=${errors:-?} rejected_in_maintenance=${rejected:-?} browser_errors_since=${browser:-?} browser_errors_24h_before=${browser_before:-?} (${zone:-Asia/Bangkok} $local_since)"
    if [[ "$errors" != 0 ]]; then
      problem "$site Error Log since deploy: ${errors:-unreadable}"
      docker exec -w /home/frappe/frappe-bench "$web" bench --site "$site" mariadb -N -e \
        "select creation, left(error, 160) from \`tabError Log\` where creation >= '$local_since' and not $in_maintenance order by creation desc limit 3" </dev/null 2>/dev/null | sed 's/^/    /'
    fi
  done <<< "$sites"
done

echo "-- upload limits: one file of originals.rules.UPLOAD_MAX_BYTES gets through tenant nginx, frontend nginx and Frappe"
# 11-10 压测：Frappe 没配 max_file_size 只收 25MB 请求体，CC 一份 27.7MB 的 50 页扫描件被回 413。数从镜像里的共用层取，
# bench 配置、宿主机租户站 nginx 各核一次；再对三个测试租户本机直连 nginx 不登录交一份正好上限大小的文件：
# 表单解析过了才轮到验登录（回 403），回 413 就是哪一层没跟上。只读：不登录什么都不写。
NGINX_CONF=${PEARNLY_NGINX_CONF_DIR:-/etc/nginx/conf.d}
read_limits='import json
from pearnly_core.originals.rules import UPLOAD_MAX_BYTES, UPLOAD_REQUEST_MAX_BYTES
conf = json.load(open("sites/common_site_config.json"))
print(UPLOAD_MAX_BYTES, UPLOAD_REQUEST_MAX_BYTES, conf.get("max_file_size") or 0)'
upload_max= request_limit=
for product in erp cowork dms; do
  web=pearnly-production-$product-web-1
  limits=$(docker exec -w /home/frappe/frappe-bench "$web" env/bin/python -c "$read_limits" </dev/null) \
    || { problem "$web: cannot read upload limits"; continue; }
  read -r file_max request_max bench_max <<< "$limits"
  if [[ ! "$file_max $request_max $bench_max" =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]]; then
    problem "$web: upload limits are unreadable ('$limits')"; request_max=; continue
  fi
  upload_max=$file_max request_limit=$request_max
  echo "  $product file_max=$file_max request_max=$request_max bench max_file_size=$bench_max"
  [[ "$bench_max" == "$request_max" ]] || problem "$product bench max_file_size=$bench_max, expected $request_max"
done
# 目录读不了、一份租户站配置都没有是问题，不是「没有可查的」
tenant_confs=$(ls "$NGINX_CONF") || { problem "cannot read $NGINX_CONF"; tenant_confs=; }
grep -q '^pearnly-tenant-.*\.conf$' <<< "$tenant_confs" || problem "no tenant nginx configuration under $NGINX_CONF"
if [[ -n "$request_limit" ]]; then
  want_mib=$((request_limit / 1048576))
  for conf in "$NGINX_CONF"/pearnly-tenant-*.conf; do
    [[ -e "$conf" ]] || continue
    got=$(sed -n 's/.*client_max_body_size \([0-9]*\)m;.*/\1/p' "$conf" | head -1)
    [[ "${got:-0}" -ge "$want_mib" ]] || problem "$(basename "$conf") client_max_body_size ${got:-none}m < ${want_mib}m"
  done
fi
if [[ -n "$upload_max" ]]; then
  probe=$(mktemp) && head -c "$upload_max" /dev/zero > "$probe" && [[ $(wc -c < "$probe") -eq "$upload_max" ]] \
    || problem "cannot make the $upload_max-byte probe file"
  probed=0
  # 测试租户（站名以 test 开头）的租户站配置：在宿主机上有配置的才探（切到测试机的不在这台）
  for conf in "$NGINX_CONF"/pearnly-tenant-test*.conf; do
    [[ -e "$conf" ]] || continue
    probed=$((probed + 1))
    site=$(basename "$conf" .conf); site=${site#pearnly-tenant-}
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 120 --resolve "$site:443:127.0.0.1" -F session_id=readback \
      -F "file=@$probe;filename=readback.pdf;type=application/pdf" "https://$site/api/method/pearnly_core.assistant.api.upload")
    echo "  $site upload of $upload_max bytes as a guest: HTTP $code (403 = body accepted, then sign-in refused)"
    [[ "$code" == 403 ]] || problem "$site refused a $upload_max-byte upload body with HTTP $code"
  done
  [[ $probed -gt 0 ]] || echo "  no test tenant is served by this host; the upload probe was not run"
  rm -f "$probe"
fi

echo "-- domains"
for url in https://mrerp.pearnly.com/api/method/ping https://erpcowork.pearnly.com/api/method/ping \
           https://ris.pearnly.com/api/method/ping https://fatcc.com/; do
  code=000
  for attempt in 1 2 3 4 5 6; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$url")
    [[ "$code" == 200 ]] && break
    sleep "$PING_WAIT_SECONDS"
  done
  echo "  $url $code"
  [[ "$code" == 200 ]] || problem "$url answered $code"
done

echo "-- LINE: LIFF endpoints and entries"
if [[ -z "$liff_rows" ]]; then
  problem "no site has pearnly_line_liff_id"
else
  printf '%s' "$liff_rows" | python3 "$ROOT/scripts/production/check-liff-endpoints.py" --stdin \
    || problem "LIFF endpoint or LINE entry check failed (lines above)"
fi

echo "-- LINE surfaces: what LINE shows equals this release (rich menus; pearnly_core.line_surfaces check)"
for product in erp cowork dms; do
  out=$(docker exec -w /home/frappe/frappe-bench/sites "pearnly-production-$product-web-1" \
    /home/frappe/frappe-bench/env/bin/python -m pearnly_core.line_surfaces check --product "$product" </dev/null 2>&1)
  rc=$?
  summary=$(printf '%s\n' "$out" | sed -n 's/^SUMMARY //p' | tail -1)
  echo "  $product ${summary:-（没有 SUMMARY）}"
  [[ $rc == 0 && -n "$summary" ]] || { printf '%s\n' "$out" | tail -8 | sed 's/^/    /'; problem "LINE surfaces $product differ from this release or could not be read"; }
done

echo "-- product map: must-verify entries on every formal tenant"
map_export="$ROOT/scripts/production/product-map.json"
if [[ ! -f "$map_export" ]]; then
  problem "no product map export $map_export (the image should carry it)"
else
  python3 "$ROOT/scripts/production/check-tenant-entries.py" --map "$map_export" \
    || problem "a must-verify entry failed on a formal tenant (lines above)"
fi

echo "-- mariadb memory (docker stats)"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep -i mariadb | sed 's/^/  /'
echo "-- non-production containers"
others=$(grep -v '^pearnly-production-' <<< "$names")
printf '%s\n' "${others:-(none)}" | sed 's/^/  /'

if [[ $problems -ne 0 ]]; then
  printf 'Readback found %s problem(s).\n' "$problems"
  exit 1
fi
# 回读通过的时间：deploy.sh 部署前那次只读 SSH 用它列出之后被手工重启 / 重建过的容器（workflow.md「手工动过生产」）
printf '%s\n' "$(date +%s)" > "${PEARNLY_STATE_DIR:-/opt/pearnly/state}/last-readback-ok" 2>/dev/null || true
printf 'Readback passed.\n'
