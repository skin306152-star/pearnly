#!/usr/bin/env bash
# Run after staging a verified image. Back up and migrate only this product.
set -euo pipefail
image=${1:?Pass verified image digest}
product=${2:?Pass product}
[[ "$image" =~ ^ghcr\.io/skin306152-star/pearnly/frappe@sha256:[0-9a-f]{64}$ ]] || exit 2
[[ "$product" =~ ^(dms|erp|cowork)$ && "$EUID" == 0 ]] || exit 2
exec 9>/opt/pearnly/state/provision.lock
flock 9
export PEARNLY_IMAGE="$image"
compose=(docker compose --env-file /opt/pearnly/state/sizing.env --env-file /opt/pearnly/secrets/runtime.env -f /opt/pearnly/deploy/infrastructure/production/compose.yml --profile "$product")
# 先核对"服务器上这套部署脚本"和"这个镜像自带的副本"是同一份：不同源就停在这里，
# 不要出现"站点已经跑新代码、开户还在用旧脚本"这种当时不报错的错配。上一版留下的旧文件在这里移走（单独激活时也一样）。
python3 /opt/pearnly/deploy/scripts/production/check-deploy-image.py "$image" /opt/pearnly/deploy --retire /opt/pearnly/state/retired-tooling
# 按机器核数与内存算的容量参数（sizing.py，配置对照表的公式版）：compose 在 runtime.env 之前读它，runtime.env 写死的照旧以它为准；
# 算不出（低于最小支持的机器等）就留空，全按 runtime.env，与没有这一步时相同。
python3 /opt/pearnly/deploy/infrastructure/production/sizing.py --write /opt/pearnly/state/sizing.env >/dev/null \
  || { echo "sizing skipped; using runtime.env only" >&2; : > /opt/pearnly/state/sizing.env; }
docker image inspect "$image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'
# 开户代理的维护容器（provision-agent.py `ensure_maintenance`，只跑 sleep、最多占 1 GiB）还是本产品的旧镜像：激活时收掉，
# 下一张开户工单按新镜像重建。放在容量等待之前，腾出的内存算进余量（2026-10-18 生产上 10-12 起的
# pearnly-maintenance-cowork 一直留着：改已有站点的工单不收，之后没再来工单；残留的还挡过一次 set_ocr 的容量准入）。
# 只收本产品组的、确认是维护容器的那一个：名字对、标签 pearnly.role=maintenance 且 pearnly.group=本产品（ensure_maintenance 建时打的）。
# 占用按开户代理现有机制判：开户代理整张工单持着 provision.lock，这里上面已 flock 同一把锁，此刻没有工单在跑；
# 另外容器里还有 site-step.py 进程（上一张工单的 SSH 断了、步骤还在跑完）也算在用，留着并告警，不中途杀掉。
maintenance="pearnly-maintenance-$product"
# 先列出来再读：列不出、读不出就停（这时线上什么都没动），不当成「没有这个容器」「没有步骤在跑」（D-250：读不出进程表就删，会把跑到一半的开户步骤杀掉）。
maintenance_unread() { printf 'Could not read %s (%s); no service was stopped and no site was changed.\n' "$maintenance" "$1" >&2; exit 1; }
maintenance_found=$(docker ps -a --filter "name=^/$maintenance\$" --format '{{.Names}}') || maintenance_unread "container list"
maintenance_labels=
if [[ -n "$maintenance_found" ]]; then
  maintenance_labels=$(docker inspect --format '{{index .Config.Labels "pearnly.role"}}/{{index .Config.Labels "pearnly.group"}} {{.State.Running}}' "$maintenance") \
    || maintenance_unread "labels"
fi
if [[ "${maintenance_labels% *}" == "maintenance/$product" ]]; then
  maintenance_processes=
  if [[ "${maintenance_labels##* }" != false ]]; then  # 已经停了的容器没有进程表可读，也就没有步骤在跑
    # 先存下再匹配：管道接 grep -q 在 pipefail 下会因 SIGPIPE 误判成「没在用」
    maintenance_processes=$(docker top "$maintenance" -o pid,args) || maintenance_unread "process list"
  fi
  if [[ "$maintenance_processes" == *site-step.py* ]]; then
    printf '%s is still running a provisioning step; kept.\n' "$maintenance" >&2
  else
    docker rm -fv "$maintenance" >/dev/null || printf '%s could not be removed; capacity check continues.\n' "$maintenance" >&2
  fi
elif [[ -n "$maintenance_labels" ]]; then
  printf '%s is not a provisioning maintenance container for %s; kept.\n' "$maintenance" "$product" >&2
fi
# 超配的内存上限要有 swap 兜着（capacity.py 核「上限之和 ≤ 物理内存 + swap」）；幂等，已有就不改。
bash /opt/pearnly/deploy/scripts/production/ensure-swap.sh >/dev/null
# 余量不够时最多等 10 分钟：上一个产品刚激活，迁移后的后台任务还在涨内存，等它回落再叠下一个，而不是马上叠上去或直接失败。
python3 /opt/pearnly/deploy/infrastructure/production/capacity.py --product "$product" --wait-seconds 600
previous_container=$("${compose[@]}" ps --quiet "$product-web")
previous_image=$(docker inspect "$previous_container" --format '{{.Image}}')
# 站点清单在关站之前读，读不全就停在这里（线上还没动）：下面按它逐站关站、迁移、开站，漏一个就是没迁移却照样开放（D-249）。
# 在还跑着的旧网页容器里读：新镜像的一次性容器一启动就往共享目录里链接静态文件，关站前不能用。每站一行 `site <名字>`，末行 `end <总数>`。
list_command='cd /home/frappe/frappe-bench/sites && n=0 && for d in */; do if [ -f "$d/site_config.json" ]; then echo "site ${d%/}"; n=$((n+1)); fi; done && echo "end $n"'
parsed=
parse_sites() {  # parse_sites <清单输出>：站点放进 parsed；不全或名字不对就说明并回 1
  local line listed=0 expected=
  parsed=
  while IFS= read -r line; do
    line=${line%$'\r'}
    case "$line" in
      "site "*)
        if [[ ! "${line#site }" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]]; then
          printf 'Unexpected %s site directory name "%s".\n' "$product" "${line#site }" >&2; return 1
        fi
        parsed+="${line#site } "; listed=$((listed + 1)) ;;
      "end "*) expected=${line#end } ;;
    esac
  done <<<"$1"
  if [[ "$listed" == 0 || "$listed" != "$expected" ]]; then
    printf 'The %s site list is incomplete (%s listed, %s counted).\n' "$product" "$listed" "${expected:-none}" >&2; return 1
  fi
}
listing=$("${compose[@]}" exec -T "$product-web" sh -c "$list_command" </dev/null) && parse_sites "$listing" \
  || { printf 'Could not list the %s sites; no service was stopped and no site was changed.\n' "$product" >&2; exit 1; }
sites=$parsed
# 维护状态逐站从站点配置读回（D-251：`bench --site all set-maintenance-mode` 只作用于排第一的站点，所以逐站做、逐站回读）。
maintenance_reader='import json, sys
for site in sys.argv[1:]:
    with open(f"/home/frappe/frappe-bench/sites/{site}/site_config.json") as f:
        print("state", site, "on" if json.load(f).get("maintenance_mode") else "off")'
sites_in() {  # sites_in <on|off>：印出处在这个状态的站点（一行、空格隔开）；有一个站读不出就回 1
  local rows site found=
  # shellcheck disable=SC2086  # 每个站点一个参数，名字在 parse_sites 核过
  rows=$("${compose[@]}" exec -T "$product-web" python3 -c "$maintenance_reader" $sites </dev/null) || return 1
  rows=$'\n'${rows//$'\r'/}$'\n'
  for site in $sites; do
    case "$rows" in
      *$'\n'"state $site $1"$'\n'*) found+="$site " ;;
      *$'\n'"state $site on"$'\n'*|*$'\n'"state $site off"$'\n'*) ;;
      *) return 1 ;;
    esac
  done
  printf '%s' "$found"
}
# 关站、开站与回读的写法全仓只有一份（site_maintenance.py，退版脚本用的也是它）：从宿主机经标准输入送进容器，关站时跑着的旧镜像里没有这个文件。
# 目录里的站点与给的名单不一样就一站都不动（退出 2）；有一站没改成退出 1，末行 `wrong <名字…>`。
site_maintenance=/opt/pearnly/deploy/scripts/production/site_maintenance.py
[[ -s "$site_maintenance" ]] || { printf '%s is missing; no service was stopped and no site was changed.\n' "$site_maintenance" >&2; exit 1; }
set_maintenance() {  # set_maintenance <on|off> <站点 …>
  "${compose[@]}" exec -T "$product-web" sh -c "cd /home/frappe/frappe-bench/sites && /home/frappe/frappe-bench/env/bin/python - $*" < "$site_maintenance"
}
# 关站前本来就开着的：关到一半出错只把这些开回去。原来就在维护里的（上次激活停在半路）不能顺手开放
open_before=$(sites_in off) \
  || { printf 'Could not read the maintenance state of every %s site; no service was stopped and no site was changed.\n' "$product" >&2; exit 1; }
if [[ "$open_before" != "$sites" ]]; then
  printf 'Some %s sites were already in maintenance; open before this activation: %s\n' "$product" "${open_before:-none}" >&2
fi
# 长任务的后台先收：停掉它就不再接新的，在跑的那一件给 15 分钟跑完（ERP 主档落库、Cowork 对账常超过下面别的后台那 660 秒；中途
# 杀掉不丢数据，但主档要从头再读一遍、大账套多花约一小时）。放在关站之前，等的这段时间用户照常用；排着的留在队列里，新版起来接着做。
long_worker=
if [[ "$product" == cowork ]]; then long_worker=cowork-long-worker; fi
if [[ "$product" == erp ]]; then long_worker=erp-masters-worker; fi
# 到全部站点关好为止出任何错：数据库还没动，把已经关了的站点开回去、把停掉的长任务后台照旧版起回来（做不到就明说要手动做）。
# 关站之后换成下面那句 trap。
closing=
undo_close() {
  trap - ERR
  # shellcheck disable=SC2086
  if [[ -n "$closing" && "$open_before" != "$sites" ]]; then
    printf 'Activation failed before anything was migrated. Sites that were open before may be closed now; some others were already in maintenance, so none was reopened. Open before: %s; reopen each by hand: bench --site <site> set-maintenance-mode off\n' "${open_before:-none}" >&2
  elif [[ -n "$closing" ]] && ! set_maintenance off $sites; then
    printf 'Activation failed before anything was migrated, and not every site was reopened (the wrong line above names those still in maintenance; without one, check all of: %s); reopen each by hand: bench --site <site> set-maintenance-mode off\n' "$sites" >&2
  else
    printf 'Activation failed before anything was migrated; every site is as it was.\n' >&2
  fi
  if [[ -n "$long_worker" ]]; then
    "${compose[@]}" start "$long_worker" && printf '%s was started again.\n' "$long_worker" >&2 \
      || printf '%s is stopped and could not be started: start it by hand.\n' "$long_worker" >&2
  fi
}
trap undo_close ERR
if [[ -n "$long_worker" ]]; then
  long_container=$("${compose[@]}" ps --quiet "$long_worker")
  "${compose[@]}" stop -t 900 "$long_worker"
  if [[ -n "$long_container" && "$(docker inspect "$long_container" --format '{{.State.ExitCode}}')" == 137 ]]; then
    printf '%s was still working after 15 minutes and was stopped; its task runs again after activation.\n' "$long_worker" >&2
  fi
fi
# Close admission before draining. Use the still-running version to back up its
# own schema. An interrupted migration must never automatically reopen traffic
# or start an old worker against a partially upgraded database.
closing=1
# shellcheck disable=SC2086
set_maintenance on $sites || false  # 函数里失败不走 ERR 那句，要在这一层再失败一次
image_record_temp=
trap '[[ -z "$image_record_temp" ]] || rm -f "$image_record_temp"; printf "Activation failed; inspect maintenance status, migration and backups before recovery.\n" >&2' ERR
"${compose[@]}" stop -t 30 "$product-ocr-dispatch" "$product-scheduler"
"${compose[@]}" stop -t 130 "$product-web" "$product-socketio"
workers=("$product-worker" "$product-ocr-worker")
if [[ "$product" == dms ]]; then workers+=(dms-sync-worker); fi
"${compose[@]}" stop -t 660 "${workers[@]}"
if [[ -n "$long_worker" ]]; then workers+=("$long_worker"); fi  # 上面已停；起新版时一起起
PEARNLY_IMAGE="$previous_image" "${compose[@]}" run --rm --no-deps "$product-web" bench --site all backup --with-files
"${compose[@]}" run --rm --no-deps "$product-web" env/bin/python -m pearnly_core.execution.configuration --redis-url redis://redis-queue:6379/6
# 请求体上限（Frappe 没配时 25MB，CC 一份 30MB 的附件在约 25MB 处被回 413；11-10）：三个产品同一个值，幂等
"${compose[@]}" run --rm --no-deps "$product-web" env/bin/python -m pearnly_core.originals.upload_limits
if [[ "$product" == dms ]]; then
  "${compose[@]}" run --rm --no-deps dms-web env/bin/python /opt/pearnly/deploy-src/scripts/production/configure-dms-runtime.py
fi
if [[ "$product" == erp ]]; then
  "${compose[@]}" run --rm --no-deps erp-web env/bin/python /opt/pearnly/deploy-src/scripts/production/configure-erp-runtime.py
fi
# 逐站迁移（2026-10-28 发布 fcb65cca：`--site all migrate` 在一个开户卡在半路的新租户上中断，已开户的站点跟着停在维护里约 10 分钟）。
# 开户没做完的站点（站点配置里还没有 `pearnly_features`，那是开户 `set_workspace` 才写的）迁移失败：告警、记进清单留给开户重试，
# 不挡其它站点；已开户的站点迁移失败照旧整次激活失败（停在维护、不放开流量、不起旧 worker）。
unfinished() {
  "${compose[@]}" run --rm --no-deps -T "$product-web" sh -c "cd /home/frappe/frappe-bench/sites && python3 -c 'import json, sys; sys.exit(0 if not json.load(open(\"$1/site_config.json\")).get(\"pearnly_features\") else 1)'"
}
: > "/opt/pearnly/state/unfinished-sites-$product.txt"
# 每站迁移前后各数一次 DocType（doctype_guard.py），变少就停在这里：保持维护、不放开流量、后面的站点不再迁移，打印少了哪些。
# 起因：10-31 本机实验栈迁移时一个控制器导入失败，Frappe 把一批 DocType 当孤儿删了 75 个，迁移本身照样成功退出。
# 有意删掉的 DocType 登记在 scripts/production/doctype-removals.txt。开户没做完的站点数不了（还没建表）就不数，照旧交给下面的规则。
guard="/opt/pearnly/deploy-src/scripts/production/doctype_guard.py"
census() {  # census <站点> <输出文件>
  "${compose[@]}" run --rm --no-deps -T "$product-web" env/bin/python "$guard" snapshot "$1" > "$2"
}
for site in $sites; do
  counted="/opt/pearnly/state/doctypes-$product-$site"
  guarded=1
  if ! census "$site" "$counted.before"; then
    if unfinished "$site"; then
      guarded=0
    else
      printf '%s: could not count DocTypes before migrating.\n' "$site" >&2
      false
    fi
  fi
  if "${compose[@]}" run --rm --no-deps "$product-web" bench --site "$site" migrate; then
    if [[ $guarded == 1 ]]; then
      if ! census "$site" "$counted.after"; then
        printf '%s: could not count DocTypes after migrating; activation stopped with maintenance kept on.\n' "$site" >&2
        false
      fi
      if ! python3 /opt/pearnly/deploy/scripts/production/doctype_guard.py compare "$counted.before" "$counted.after"; then
        printf '%s: DocTypes disappeared during migration; activation stopped with maintenance kept on, later sites not migrated.\n' "$site" >&2
        false
      fi
    fi
    continue
  fi
  if unfinished "$site"; then
    printf '%s: provisioning is unfinished and its migration failed; kept for the provisioning retry, other sites continue.\n' "$site" >&2
    printf '%s\n' "$site" >> "/opt/pearnly/state/unfinished-sites-$product.txt"
    continue
  fi
  printf '%s: migration failed.\n' "$site" >&2
  false
done
# 开站前再列一次：上面留着没杀的开户步骤可能在读清单之后建了或删了站点。多出来的没迁移过：开户还没做完的记下来留给开户重试
# （同上面迁移失败的规则），别的一律停在维护里；读不全、少了站点也停。
listing=$("${compose[@]}" run --rm --no-deps -T "$product-web" sh -c "$list_command" </dev/null) && parse_sites "$listing" \
  || { printf 'Could not list the %s sites again before reopening; activation stopped with maintenance kept on.\n' "$product" >&2; false; }
for site in $sites; do
  if [[ " $parsed" != *" $site "* ]]; then
    printf '%s disappeared during the activation; activation stopped with maintenance kept on.\n' "$site" >&2
    false
  fi
done
for site in $parsed; do
  [[ " $sites" != *" $site "* ]] || continue
  if unfinished "$site"; then
    printf '%s: created during the activation, not migrated; kept for the provisioning retry.\n' "$site" >&2
    printf '%s\n' "$site" >> "/opt/pearnly/state/unfinished-sites-$product.txt"
  else
    printf '%s appeared during the activation and was not migrated; activation stopped with maintenance kept on.\n' "$site" >&2
    false
  fi
done
"${compose[@]}" run --rm --no-deps "$product-web" bench --site all enable-scheduler
"${compose[@]}" up -d --no-deps --force-recreate "$product-web" "${workers[@]}" "$product-ocr-dispatch" "$product-scheduler" "$product-socketio" "$product-frontend"
# Pin only this product. Keep the legacy shared record unchanged for products
# that have not been activated separately; their next provisioning job must not
# silently upgrade them. Write the exact verified input, not an arbitrary first
# RepoDigest, and publish the record only after activation has fully succeeded.
image_record_temp=$(mktemp "/opt/pearnly/deploy/.active-image-$product.XXXXXX")
printf '["%s"]\n' "$image" > "$image_record_temp"
# 一站没开成不拖着别的站；没开成再试一次，还不行就停下（版本记录不写），上面 wrong 那行是还关着的。名单用刚才再列的那份
# shellcheck disable=SC2086
if ! set_maintenance off $parsed && ! set_maintenance off $parsed; then
  printf 'The new version is running, but not every site was reopened (the wrong line above names those still in maintenance; without one, all of: %s). Reopen each by hand: bench --site <site> set-maintenance-mode off\n' "$parsed" >&2
  false
fi
mv -f "$image_record_temp" "/opt/pearnly/deploy/active-image-$product.json"
image_record_temp=
trap - ERR
# migrate 清空了缓存：替最近活跃的用户把启动信息、本产品表结构先算好，免得每人第一次打开都
# 多等几秒（pearnly_core/desk/warmup.py）。已经切回正常服务、版本记录也已写好，这一步失败
# 只告警，不算激活失败；它有总时长上限，是一次性的，不是定时任务。
"${compose[@]}" run --rm --no-deps "$product-web" bench --site all execute pearnly_core.desk.warmup.run \
  || printf 'Desk warm-up failed; each user computes their own first boot as before.\n' >&2
# Cowork：对账结果页的存档按新代码补一遍（pearnly_cowork/recon_center/view_store.py backfill）。后台低权重进程、分离运行，
# 不让激活等它；没补到的那几套打开时先给旧存档、后台再重建一份，不会让人等现算。一次性，不是定时任务。
if [[ "$product" == cowork ]]; then
  "${compose[@]}" run -d --rm --no-deps cowork-worker bench --site all execute pearnly_cowork.recon_center.view_store.backfill \
    || printf 'Reconciliation view backfill did not start; stale views refresh in the background on open.\n' >&2
fi
# 已开通租户站的宿主机 nginx 配置按 provision-agent 当前模板重写（幂等，只改内容不同的；nginx -t 不过就全部还原）。
# 模板改了（例如 2026-10-02 真实客户端 IP）时旧站点也跟上；失败只告警，不影响已切好的产品。
python3 /opt/pearnly/deploy/scripts/production/refresh-tenant-nginx.py \
  || printf 'Tenant nginx refresh failed; existing host configs were kept.\n' >&2
printf 'Product %s activated with verified image.\n' "$product"
