#!/usr/bin/env bash
# 生产统一部署的服务器端（在生产机上跑）：同步部署工具 → 核对 → ERP / Cowork / DMS 依次激活 → 站外 LINE 表面同步 → 基础层 → 回读。
#
# 由本机 `scripts/production/deploy.sh` 经一次 SSH 后台启动（nohup，日志不经 SSH 回传）；也可在服务器上手工跑：
#   nohup bash deploy-run.sh ghcr.io/skin306152-star/pearnly/frappe@sha256:<64位> <main 完整 SHA> </dev/null >/dev/null 2>&1 &
# 续跑（12-03）：同一次部署停在三个产品都激活之后的某一步（状态 failed surfaces / foundation / readback）时，
#   deploy-run.sh <镜像> <SHA> --from <那一步>
# 只从那一步接着做：照旧核镜像 revision、同步并核对部署工具，先核三个产品网页容器确实已是这份镜像（不是就停），
# 跳过租户配置对比、新镜像预览和三个产品激活（不再进维护模式）；回读的时间窗沿用原部署那次的开始时间。
# 步骤、顺序与 10-16 之后的人工模板（deploy-template.sh）相同，不改激活脚本本身：
#   - 镜像 revision 标签必须等于要部署的 SHA；
#   - 激活前从镜像同步 /opt/pearnly/deploy、移走上一版留下的旧文件，check-deploy-image.py 必须通过；本脚本也必须与镜像里那份一致；
#   - 激活前租户配置对比（check-tenant-config.py，按这一版产品地图的配置分类）：正式租户「应一致」的键与测试租户不同、
#     或「形状规则」不满足就停下，生产服务不动；没有绕过开关；
#   - 产品逐个激活、不并行；每个产品和基础层开始前等整机可用内存回到 8 GB 以上（每 10 秒看一次，最多 10 分钟）；
#   - 全程每 10 秒记一次内存到 mem-<短SHA>.log；
#   - 激活脚本自带的维护模式、迁移前备份、失败边界都照旧；任何一步失败立刻停下，不自动回滚。
# 输出：deploy-<短SHA>.log（总日志）、activate-<产品>-<短SHA>.log、deploy-<短SHA>.status（running <步骤> / ok / failed <步骤>）。
# 同一时间只允许一次部署（锁目录 deploy.lock，记 pid 与 SHA）。退出码：0 成功，1 失败，3 已有部署在跑。
set -u

image=${1:-}
sha=${2:-}
from=
if [[ "${3:-}" == --from ]]; then from=${4:-}; fi
if [[ ! "$image" =~ ^ghcr\.io/skin306152-star/pearnly/frappe@sha256:[0-9a-f]{64}$ || ! "$sha" =~ ^[0-9a-f]{40}$ \
      || ( -n "${3:-}" && ! "$from" =~ ^(surfaces|foundation|readback)$ ) ]]; then
  printf 'usage: deploy-run.sh ghcr.io/skin306152-star/pearnly/frappe@sha256:<digest> <40-char sha> [--from surfaces|foundation|readback]\n' >&2
  exit 2
fi
STATE=${PEARNLY_STATE_DIR:-/opt/pearnly/state}
ROOT=${PEARNLY_DEPLOY_ROOT:-/opt/pearnly/deploy}
MEM_WAIT_SECONDS=${PEARNLY_DEPLOY_MEM_WAIT_SECONDS:-10}
short=${sha:0:8}
log=$STATE/deploy-$short.log
status=$STATE/deploy-$short.status
lock=$STATE/deploy.lock
self=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")

if ! mkdir "$lock" 2>/dev/null; then
  holder=$(cat "$lock/pid" 2>/dev/null || true)
  if [[ -n "$holder" ]] && kill -0 "$holder" 2>/dev/null; then
    printf 'Another deployment is running: pid %s, %s\n' "$holder" "$(cat "$lock/sha" 2>/dev/null)" >&2
    exit 3
  fi
  # 上一次部署的进程已经不在（被杀或机器重启），锁是残留
  rm -rf "$lock" && mkdir "$lock" || exit 3
fi
printf '%s\n' "$$" > "$lock/pid"
printf '%s\n' "$sha" > "$lock/sha"

previous=$(cat "$status" 2>/dev/null || true)
exec >>"$log" 2>&1
step=start
set_status() { printf '%s\n' "$1" > "$status"; }
log() { printf '== %s %s\n' "$(date -u +%FT%TZ)" "$*"; }
# 续跑在走到要续的那一步之前就停下（被拒、镜像 / 工具核对没过）：状态文件放回原来的「failed <步骤>」，修好后还能再续
started=
fail() {
  log "FAILED $step: $*"
  if [[ -n "$from" && -z "$started" ]]; then set_status "$previous"; else set_status "failed $step"; fi
  exit 1
}
refuse() { fail "RESUME REFUSED: $*"; }

( while true; do
    printf '%s %s\n' "$(date '+%T')" "$(free -m | awk '/Mem:/{print "avail="$7" used="$3} /Swap:/{print "swap_used="$3}' | tr '\n' ' ')"
    sleep 10
  done ) >> "$STATE/mem-$short.log" 2>&1 &
sampler=$!
trap 'kill $sampler 2>/dev/null; rm -rf "$lock"' EXIT

if [[ -n "$from" ]]; then
  # 只接同一次部署停下的那一步：三个产品都已激活之后才停的（failed surfaces / foundation / readback）
  [[ "$previous" == "failed $from" ]] || refuse "--from $from needs this deployment's status to be 'failed $from' (it is '${previous:-none}')"
  since=$(cat "$STATE/deploy-$short.since" 2>/dev/null) || refuse "no deploy-$short.since from the original run"
  log "resume image=$image sha=$sha from=$from (original start $since)"
else
  since=$(date +%s)
  printf '%s\n' "$since" > "$STATE/deploy-$short.since"
fi
set_status "running $step"
log "start image=$image sha=$sha"
log "free before"; free -m
log "non-production containers"; docker ps --format '{{.Names}}' | grep -v '^pearnly-production-' || echo "(none)"

# 部署前在跑的镜像：退回要用，收旧镜像时一定留着。续跑时网页已经换过，照原来那次记下的
if [[ -z "$from" ]]; then
  # 同一个提交整套重来时并进原来记的：前一次已经换上新镜像的，不能把真正的上一版冲掉
  # 读不出就停（线上还没动），不当成「没有在跑的」：记漏了，部署完收旧镜像时会把退回要用的那份删掉（D-250）
  names=$(docker ps -a --format '{{.Names}}') || fail "cannot list the containers; production is unchanged"
  recorded=
  if [[ -e "$STATE/deploy-$short.before" ]]; then
    recorded=$(cat "$STATE/deploy-$short.before") || fail "cannot read deploy-$short.before; production is unchanged"
  fi
  for product in erp cowork dms billing; do
    web=pearnly-production-$product-web-1
    if ! grep -qxF "$web" <<< "$names"; then log "$web is not on this host"; continue; fi
    current=$(docker inspect -f '{{.Config.Image}}' "$web") && [[ -n "$current" ]] || fail "cannot read which image $web runs; production is unchanged"
    recorded+=$'\n'$current
  done
  { grep . <<< "$recorded" || true; } | sort -u > "$STATE/deploy-$short.before.tmp" && mv -f "$STATE/deploy-$short.before.tmp" "$STATE/deploy-$short.before" \
    || fail "cannot record the images running before this deployment; production is unchanged"
fi
before_images=()
if [[ -e "$STATE/deploy-$short.before" ]]; then
  recorded=$(cat "$STATE/deploy-$short.before") || fail "cannot read deploy-$short.before"
  while read -r line; do [[ -z "$line" ]] || before_images+=("$line"); done <<< "$recorded"
fi

step=revision; set_status "running $step"
revision=$(docker image inspect "$image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') \
  || fail "image is not on this host (stage it first)"
log "image revision $revision"
[[ "$revision" == "$sha" ]] || fail "image revision $revision is not $sha"

step=sync-tooling; set_status "running $step"
log "sync deploy tooling"
# 删临时容器都带 -v：镜像声明了两个卷，不带就每次留下没人用的匿名卷（12-24 攒了一千多个）
docker rm -fv pearnly-deploy-sync >/dev/null 2>&1 || true
docker create --name pearnly-deploy-sync "$image" >/dev/null || fail "docker create"
docker cp pearnly-deploy-sync:/opt/pearnly/deploy-src/. "$ROOT/" || { docker rm -fv pearnly-deploy-sync >/dev/null 2>&1; fail "docker cp"; }
docker rm -v pearnly-deploy-sync >/dev/null
# `docker cp` 只加不删：上一版留下、这一版没有的先移到 retired-tooling 再核对（登录主题的等基础层重启登录服务时移）
python3 "$ROOT/scripts/production/check-deploy-image.py" "$image" "$ROOT" --retire "$STATE/retired-tooling" || fail "deploy tooling does not match this image"
cmp -s "$self" "$ROOT/scripts/production/deploy-run.sh" || fail "this runner is not the copy inside the image"

if [[ -n "$from" ]]; then
  step=resume-check; set_status "running $step"
  for product in erp cowork dms; do
    current=$(docker inspect -f '{{.Config.Image}}' "pearnly-production-$product-web-1" 2>/dev/null)
    [[ "$current" == "$image" ]] || refuse "pearnly-production-$product-web-1 runs '${current:-nothing}', not this image; resume only after all three products are activated"
  done
  log "all three products already run this image; skip config, preview and activation"
fi

step=config
if [[ -z "$from" ]]; then
set_status "running $step"
log "tenant config: formal tenants against the test tenant (product map classes)"
python3 "$ROOT/scripts/production/check-tenant-config.py" --map "$ROOT/scripts/production/product-map.json" \
  || fail "tenant config check found differences that block the deployment (BLOCK lines above)"

# 站外 LINE 表面预览（11-28）：激活前用**新镜像**起一次性只读容器逐站对照，PLAN 逐套写进日志（改了哪些文字字段、图变没变）；
# 只发 LINE GET、不写库不发布、缓存与线上隔开（surfaces-plan.sh 文件头）。没跑成 → 部署失败，此时线上没动。
step=plan; set_status "running $step"
log "LINE surfaces preview with the new image (read-only one-off containers)"
PEARNLY_PLAN_REQUIRED=1 bash "$ROOT/scripts/production/surfaces-plan.sh" "$image" || fail "LINE surfaces preview did not run (PLAN-FAILED lines above); production is unchanged"
fi

wait_mem() {
  local i avail
  for i in $(seq 1 60); do
    avail=$(free -m | awk '/Mem:/{print $7}')
    if [[ "$avail" -ge 8192 ]]; then log "available ${avail} MB"; return 0; fi
    log "available ${avail} MB < 8192, waiting ($i)"
    sleep "$MEM_WAIT_SECONDS"
  done
  return 1
}

for product in erp cowork dms; do
  [[ -z "$from" ]] || break
  step=$product; set_status "running $step"
  wait_mem || fail "memory did not recover to 8 GB in 10 minutes"
  log "activate $product"
  bash "$ROOT/scripts/production/activate-product.sh" "$image" "$product" > "$STATE/activate-$product-$short.log" 2>&1
  rc=$?
  tail -2 "$STATE/activate-$product-$short.log"
  if [[ $rc -ne 0 ]]; then tail -25 "$STATE/activate-$product-$short.log"; fail "activate-product.sh $product exited $rc"; fi
done

# 站外 LINE 表面（11-26 ris 富菜单 9 月后从没更新的事故）：三个产品都换上新镜像后，每个产品网页容器里对这个产品的
# 全部站点逐站对照「LINE 上现挂的 / 这一版代码应有的」，有漂移才发布、发布后回读；没有渠道凭据的站点跳过并列出。
# 发布前打 PLAN 行（每套改了哪些文字字段、图变没变）与 BEFORE 行（原配置，可原样交回 restore 回退，旧菜单从不删）；
# 发布后给有效绑定的人当场重挂并回读（发布前挂着的一个不少、都挂到这一版）；任何一站出错或回读不一致 → 部署失败。
# 12-03：三个产品都跑完再判定（以前 ERP 一站失败 Cowork / DMS 就不跑）；LINE 偶发 5xx 已在发布里有限次重试。
# 12-03 用户定：同步回读一致后自动删本产品在各频道以前建的、没在用的旧富菜单（测试租户的频道先删；PRUNE 行写删前删后套数）。
# 失败后修好（或 LINE 恢复）用 deploy.sh --resume 从这一步续跑：已发布的站点没有漂移、自动跳过。
reach() { [[ -n "$started" || -z "$from" || "$from" == "$1" ]] && started=1; }
if reach surfaces; then
step=surfaces; set_status "running $step"
surface_failed=
for product in erp cowork dms; do
  log "LINE surfaces $product: publish where this release differs, then read back"
  docker exec -w /home/frappe/frappe-bench/sites "pearnly-production-$product-web-1" \
    /home/frappe/frappe-bench/env/bin/python -m pearnly_core.line_surfaces sync --product "$product" \
    </dev/null > "$STATE/surfaces-$product-$short.log" 2>&1
  rc=$?
  grep -E '^(PLAN|BEFORE|ROLLBACK|SITE|PRUNE|SUMMARY) ' "$STATE/surfaces-$product-$short.log"
  if [[ $rc -ne 0 ]]; then
    tail -25 "$STATE/surfaces-$product-$short.log"
    log "LINE surfaces $product exited $rc (SUMMARY above names the site; roll a published site back with: docker exec -w /home/frappe/frappe-bench/sites pearnly-production-$product-web-1 /home/frappe/frappe-bench/env/bin/python -m pearnly_core.line_surfaces restore --product $product --site <site> --surface <surface> --before '<config JSON of its BEFORE line>')"
    surface_failed+=" $product"
  fi
done
[[ -z "$surface_failed" ]] || fail "LINE surfaces failed for:$surface_failed (see the lines above; resume with deploy.sh --resume once fixed)"
fi

if reach foundation; then
step=foundation; set_status "running $step"
wait_mem || fail "memory did not recover to 8 GB in 10 minutes"
log "activate foundation"
bash "$ROOT/scripts/production/activate-foundation.sh" "$image" > "$STATE/activate-foundation-$short.log" 2>&1
rc=$?
tail -2 "$STATE/activate-foundation-$short.log"
if [[ $rc -ne 0 ]]; then tail -25 "$STATE/activate-foundation-$short.log"; fail "activate-foundation.sh exited $rc"; fi
log "free after"; free -m
fi

reach readback
step=readback; set_status "running $step"
log "readback"
bash "$ROOT/scripts/production/deploy-readback.sh" "$image" "$since" || fail "readback found problems (activation itself finished)"
set_status ok
log "DEPLOY DONE"

# 旧镜像只留最近几版（prune-old-images.sh）：部署已经算完成才做；没做成只告警，下次部署再收
log "old images"
if [[ ${#before_images[@]} -eq 0 ]]; then
  log "WARNING no record of the images that ran before this deployment; old images were kept"
  exit 0
fi
timeout 300 bash "$ROOT/scripts/production/prune-old-images.sh" "${before_images[@]+"${before_images[@]}"}" || log "WARNING old images were not all removed; the next deployment tries again"
exit 0
