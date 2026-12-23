#!/usr/bin/env bash
# 测试机（WSL 内）执行入口。Mac 侧 scripts/testenv.sh 只负责同步与转发到这里，
# 避免多层引号把命令打散。
#
# **一个 app 一套栈**：`TESTENV_APP=dms` 时项目名是 `pearnly-testenv-dms`，它有自己的
# MariaDB、Redis、站点卷、网络与容器；ERP / Cowork 同理。这样测一个产品不会碰到另一个
# （改坏 DMS 不影响 ERP），也不会因为共用一套库互相拖累。
# **几套可以同时跑**（12-03 真机拼车：ERP 与 Cowork 同时挂在测试机上，各挂各的被测源码）：前端端口本来就分开
# （8183 / 8182 / 8181），唯一共用的宿主端口是账本 8184——先起的那套占 8184（也承接 testai），后起的用 8185；
# 被测源码的 compose 解在 deploy/src-<产品>/，两条分支互不覆盖；`up` 不再停别的产品的栈。
# 有别的测试栈在跑时，本栈自动收小（MariaDB 1G、Cowork 识别 / 长任务进程各 2 个），见 write_stack_files。
#
# 起栈会自动做三件以前要人工补的事（见 finish-start.py）：升级站点库、清 Frappe 缓存、
# 写 OCR 容量与队列配置。缺前两件会表现为"新功能看不见 / 表不存在"。
set -euo pipefail

root=${TESTENV_ROOT:-/opt/pearnly-testenv}  # 离线测试换成临时目录（tests/test_testenv_dual.py）
env_file=$root/env
compose="$root/deploy/infrastructure/production/compose.yml"
# 被测源码的 compose 按产品放（testenv.sh sync 解到 deploy/src-<产品>/）；没有就用旧的共用那份
[[ -f "$root/deploy/src-${TESTENV_APP:-dms}/infrastructure/production/compose.yml" ]] \
  && compose="$root/deploy/src-${TESTENV_APP:-dms}/infrastructure/production/compose.yml"
override="$root/deploy/infrastructure/testenv/override.yml"
site_suffix=${TESTENV_SITE_SUFFIX:-test.localhost}

# 一个 app 一套栈：项目名带 app 名，卷、网络、库、Redis 全部独立。
# 目的：测一个产品不会碰到另一个（改坏 DMS 不影响 ERP，反之亦然）。
app=${TESTENV_APP:-dms}
case "$app" in dms|erp|cowork) ;; *) echo "unknown app $app (expected dms|erp|cowork)" >&2; exit 2 ;; esac
project=${TESTENV_PROJECT:-pearnly-testenv-$app}
export TESTENV_PROJECT="$project"
# 测试机导入的是线上租户的 site_config（同一把 Anthropic 密钥）：容器里标成 testenv，CC 用测试机自己的智能体，
# 不更新线上那个（production/compose.yml 的 PEARNLY_DEPLOYMENT，11-07）。
export PEARNLY_DEPLOYMENT=testenv

[[ -s "$env_file" ]] || { echo "Missing $env_file"; exit 2; }
# 实时源码（用户 2026-09-27：改了马上能试）：镜像仍是线上那份（底座与依赖一致），产品代码取被测工作树，
# 挂在镜像里的 App 目录上面。`live` 同步并挂上，`live-off` 摘掉回到纯镜像。见 docs/development/test-environment.md。
live_dir=$root/live/$app
live_override=$root/live-$app.yml
live_stamp=$root/live/$app.migrate      # 库已迁移到哪份 DocType / 补丁 / hooks
live_manifest=$root/live/$app.sha256    # 挂着的源码的逐文件清单（核对通过才写）
live_source=$root/live/$app.source      # 是谁的：提交号与工作树
live_log=$root/live/$app.log            # 每次迁移用的哪份代码
# 本栈自己的端口与规模（up 时按「此刻还有没有别的测试栈」写，之后每次 dc 都带上，重建容器不会变回去）
stack_override=$root/stack-$app.yml
stack_env=$root/stack-$app.env
LIVE_APPS=(pearnly_core pearnly_cowork pearnly_dms pearnly_erp_portal pearnly_control)
dc() {
  local files=(-f "$compose" -f "$override")
  [[ -f "$live_override" ]] && files+=(-f "$live_override")
  [[ -f "$stack_override" ]] && files+=(-f "$stack_override")
  local envs=(--env-file "$env_file")
  [[ -f "$stack_env" ]] && envs+=(--env-file "$stack_env")
  docker compose --project-name "$project" "${envs[@]}" "${files[@]}" --profile "$app" "$@"
}

ensure_volumes() {
  # 正式 compose 把这些卷声明为 external；只建本栈要用的那两个（站点 + 账本）。
  for v in sites-billing "sites-$app"; do
    docker volume create "${project}_${v}" >/dev/null
  done
}

finish_start() {
  # 换镜像之后有两件事必须自动做，否则用户看到的是"新功能不见了"或"表不存在"：
  #   ① 把站点库升级到当前镜像的 DocType（新表、新字段）
  #   ② 清掉 Frappe 的 hooks/资源缓存（缓存里存着旧的资源版本号，页面会一直加载旧 JS）
  # 顺带写入运行配置：OCR 容量存储与专用队列，缺了会让 LINE 识别在入队处直接失败。
  # 详见 docs/development/test-environment.md 的"开始测试前自动完成的事"。
  dc run --rm --no-deps -T -e TESTENV_GROUP="$app" "$app-web" \
    /home/frappe/frappe-bench/env/bin/python /workspace/testenv/finish-start.py
}

other_stacks() {
  # 此刻在跑的别的产品测试栈（项目名 pearnly-testenv-<产品>）
  docker ps --format '{{.Label "com.docker.compose.project"}}' | sort -u \
    | grep -E '^pearnly-testenv-(dms|erp|cowork)$' | grep -vx "$project" || true
}

stop_other_stacks() {
  # 只停旧的、不带产品名的单栈项目 pearnly-testenv（它的端口与各产品栈全撞）。各产品栈可以同时跑（12-03），不再互相停。
  # 停的时候容器删掉、**卷保留**，数据不丢。
  local name
  for name in $(docker ps --format '{{.Label "com.docker.compose.project"}}' | sort -u); do
    [[ -z "$name" || "$name" == "$project" ]] && continue
    case "$name" in
      pearnly-testenv)
        echo "· 先停旧的单栈 ${name}（卷保留，数据不丢）"
        docker ps -aq --filter "label=com.docker.compose.project=$name" | xargs -r docker rm -f >/dev/null
        docker network rm "${name}_runtime" >/dev/null 2>&1 || true
        ;;
    esac
  done
}

write_stack_files() {
  # 账本宿主端口：8184 没被别的测试栈占就用 8184（也承接 testai），占了用 8185。
  # 规模：有别的测试栈在跑时收小，两套加起来放得进测试机（WSL 11G、整机空闲约 7G；评估 docs/work/2026-12-03-testenv-erp-cowork-dual-评估.md）；
  # 显式设了 TESTENV_COWORK_PROCS / PEARNLY_MARIADB_MEM 的照设的来（压测时开回去）。
  local port=8184 others
  others=$(other_stacks)
  if [[ -n "$others" ]] && docker ps --filter publish=8184 --format '{{.Label "com.docker.compose.project"}}' \
      | grep -v '^$' | grep -qvx "$project"; then
    port=8185
  fi
  {
    echo "# 由 run.sh up 生成：本栈账本的宿主端口（几套测试栈同时跑时不撞）。"
    echo "services:"
    echo "  billing-web:"
    echo "    ports: !override ['127.0.0.1:$port:8000']"
  } > "$stack_override"
  {
    if [[ -n "$others" ]]; then
      echo "TESTENV_COWORK_PROCS=${TESTENV_COWORK_PROCS:-2}"
      echo "PEARNLY_MARIADB_MEM=${PEARNLY_MARIADB_MEM:-1g}"
      echo "PEARNLY_MARIADB_BUFFER_POOL=${PEARNLY_MARIADB_BUFFER_POOL:-512M}"
    else
      echo "TESTENV_COWORK_PROCS=${TESTENV_COWORK_PROCS:-4}"
      [[ -z "${PEARNLY_MARIADB_MEM:-}" ]] || echo "PEARNLY_MARIADB_MEM=$PEARNLY_MARIADB_MEM"
    fi
  } > "$stack_env"
  echo "· 账本端口 $port$([[ $port == 8184 ]] && echo '（承接 testai）')；同时在跑的别的测试栈：${others:-无}"
}

wait_healthy() {
  local deadline=$((SECONDS + 300))
  while (( SECONDS < deadline )); do
    local bad
    bad=$(dc ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null \
      | awk '$2 != "running" || ($3 != "" && $3 != "healthy")')
    [[ -z "$bad" ]] && { echo 'all services running and healthy'; return 0; }
    sleep 5
  done
  echo 'timed out waiting for services'; dc ps; return 1
}

init_sites() {
  for group in "$@"; do
    case "$group" in
      # 用局部变量：`app` 是本脚本的顶层「产品名」，这里再赋值会把它覆盖成 Frappe 应用名，
      # 后面的 finish_start / dc（--profile）就全找错对象。
      dms) local frappe_app=pearnly_dms ;;
      erp) local frappe_app=pearnly_erp_portal ;;
      cowork) local frappe_app=pearnly_cowork ;;
      *) echo "unknown group $group"; exit 2 ;;
    esac
    site="${group}.${site_suffix}"
    echo "== $group -> $site"
    dc run --rm --no-deps -T \
      -e TESTENV_SITE="$site" -e TESTENV_GROUP="$group" -e TESTENV_APP="$frappe_app" \
      -e TESTENV_DB_ROOT_PASSWORD="$(grep -E '^DB_ROOT_PASSWORD=' "$env_file" | cut -d= -f2-)" \
      -e TESTENV_ADMIN_PASSWORD="${TESTENV_ADMIN_PASSWORD:-testenv-admin}" \
      "$group-web" \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/site-init.py
  done
}

# 本产品的容器，加上同一套栈的账本（billing-web）：智能体入口与站点登记的代码在账本上跑（ADR-019），实时源码也要挂到它。
app_services() { dc config --services | grep -E "^($app-|billing-web$)"; }

billing_sites() {
  dc exec -T billing-web bash -c 'cd /home/frappe/frappe-bench/sites && ls -d */site_config.json 2>/dev/null | cut -d/ -f1'
}

write_live_override() {
  # 本产品的每个应用容器（web / worker / 识别 / 定时 / socketio / 前端）都挂同一份源码（只读）。
  {
    echo "# 由 run.sh live 生成：把 $live_dir 下的产品代码挂到镜像的 App 目录上（只读）。"
    echo "services:"
    local service pkg
    for service in $(app_services); do
      echo "  $service:"
      echo "    volumes:"
      for pkg in "${LIVE_APPS[@]}"; do
        echo "      - $live_dir/$pkg/$pkg:/home/frappe/frappe-bench/apps/$pkg/$pkg:ro"
      done
    done
  } > "$live_override.tmp"
  mv "$live_override.tmp" "$live_override"
}

copies_scheduler() {
  # 导入的测试租户副本（*.pearnly.com）默认暂停定时任务（11-28）：副本与线上那份共用同一个 LINE 频道和线上 Keycloak，
  # 副本的定时任务会拿副本里**旧的**配置写真实 LINE——11-28 `up dms` 后 1 分钟内，副本的菜单对账按导入时的旧菜单编号
  # 给测试官方号上两位绑定用户重挂了菜单。lab-start 只暂停线上那份，管不到副本。要测定时任务时显式打开：
  # PEARNLY_TESTENV_SCHEDULER=on bash scripts/testenv.sh up|live|lab-start <app>（经 TESTENV_SCHEDULER 传进来）。
  # 在容器起来之前直接改卷里的 site_config.json（Frappe 按站点配置的 pause_scheduler 判断），空白站点 *.test.localhost 不动。
  local dir
  dir=$(docker volume inspect -f '{{.Mountpoint}}' "${project}_sites-$app" 2>/dev/null) || return 0
  python3 - "$dir" "${TESTENV_SCHEDULER:-}" <<'PY'
import json, os, sys
from pathlib import Path
root, mode = Path(sys.argv[1]), sys.argv[2]
for conf in sorted(root.glob("*.pearnly.com/site_config.json")):
    data, stat = json.loads(conf.read_text()), conf.stat()
    before = data.get("pause_scheduler")
    if mode == "on":
        data.pop("pause_scheduler", None)
    else:
        data["pause_scheduler"] = 1
    if data.get("pause_scheduler") != before:
        conf.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        os.chown(conf, stat.st_uid, stat.st_gid)
    print(f"· 副本 {conf.parent.name} 定时任务：{'开' if mode == 'on' else '暂停'}（PEARNLY_TESTENV_SCHEDULER=on 才开）")
PY
}

# 镜像里有、仓库不跟踪的构建产物：不在源码清单里，核对时放过这几处
LIVE_BUILT='^\./pearnly_core/pearnly_core/public/(pearnly-app|assistant)/|^\./pearnly_control/pearnly_control/public/icons/'

check_tree() {
  # $1 = 目录，$2 = 逐文件清单：清单里的每个文件内容一致，且没有清单外的文件（别人留下的补丁也算）
  local dir=$1 manifest=$2 extra
  (cd "$dir" && sha256sum --quiet --strict -c "$manifest") >&2 || return 1
  extra=$(cd "$dir" && find . \( -type f -o -type l \) | grep -vE "$LIVE_BUILT" | sed 's|^\./||' | LC_ALL=C sort \
    | LC_ALL=C comm -23 - <(sed -E 's/^\\?[0-9a-f]{64} [ *]//' "$manifest" | LC_ALL=C sort) | head -5)
  [[ -z "$extra" ]] || { echo "清单外的文件：$extra" >&2; return 1; }
}

mounted_label() { cat "$live_source" 2>/dev/null || echo '没有登记（旧工具放的，或上次没放完）'; }

own_source() {
  # 挂着的就是本次的源码吗：清单指纹等于 Mac 侧这次算的，且目录逐文件与清单一致
  [[ -n "${TESTENV_SOURCE:-}" && -s "$live_manifest" ]] || return 1
  [[ "$(sha256sum < "$live_manifest" | cut -c1-64)" == "$TESTENV_SOURCE" ]] || return 1
  check_tree "$live_dir" "$live_manifest"
}

require_source() {
  # 会迁移的动作先过这里（12-23）：上一个窗口的源码留在 live/<产品>/，`up` 会带着它的挂载把它的补丁跑进库。
  local action=$1 used
  if [[ ! -f "$live_override" ]]; then
    used="镜像里的代码（没挂实时源码）$(grep -E '^PEARNLY_IMAGE=' "$env_file" | grep -oE 'sha256:.{12}' || true)"
  elif own_source; then
    used="$(mounted_label)，$(wc -l < "$live_manifest" | tr -d ' ') 个文件逐个核过"
  else
    {
      echo "停下：$app 挂着的实时源码不是本次的，不带着它迁移（$action 没有执行）。"
      echo "  测试机上现在是：$(mounted_label)"
      echo "  用 PEARNLY_TESTENV_SRC=<被测工作树> 跑 lab-start（会先换上本次源码），或先 live 再重跑本命令；"
      echo "  要用镜像本身就先 live-off。"
    } >&2
    exit 4
  fi
  mkdir -p "$root/live"
  echo "$(date '+%m-%d %H:%M:%S') ${action}：$used" >> "$live_log"
  echo "· 迁移用的代码：$used"
}

show_source() {
  # 只读：挂着哪份、是不是本次的、最近几次迁移用的哪份
  if [[ ! -f "$live_override" ]]; then echo "· $app 没挂实时源码，用镜像里的代码"
  elif own_source; then echo "· $app 挂着的是本次源码：$(mounted_label)"
  else echo "· $app 挂着的**不是**本次源码，是：$(mounted_label)"; fi
  [[ -s "$live_log" ]] && tail -8 "$live_log" | sed 's/^/  /' || echo '  还没有迁移登记'
}

place_source() {
  # $1 = Mac 侧打好的源码包（含逐文件清单）。换上、逐文件核对、写好挂载定义；不碰容器和数据库。
  local tarball=${1:?tarball} staging image
  staging=$(mktemp -d)
  tar --warning=no-unknown-keyword -xzf "$tarball" -C "$staging"  # 苹果扩展属性的提示一个文件一行，会盖住核对结果
  rm -f "$tarball"
  [[ "$(sha256sum < "$staging/.pearnly-source.sha256" | cut -c1-64)" == "${TESTENV_SOURCE:-}" ]] || {
    echo '送到的源码包不是本次打的那份，停下（没有换源码）' >&2; rm -rf "$staging"; exit 4; }
  mkdir -p "$live_dir"
  # 登记先作废、核对通过再写：中途断了留下的目录不会被当成本次源码
  rm -f "$live_manifest" "$live_source"
  mv "$staging/.pearnly-source.sha256" "$live_manifest.new"
  mv "$staging/.pearnly-source.txt" "$live_source.new"
  # 镜像里有、仓库不跟踪的构建产物（前端 SPA、构建时生成的图标）：从镜像补进来，挂载后不能把它们盖没。
  # 源码包里已带的（PEARNLY_TESTENV_LOCAL_SPA=1 时本地构建的 SPA）优先：--skip-old-files 不覆盖已有文件。
  image=$(grep -E '^PEARNLY_IMAGE=' "$env_file" | cut -d= -f2-)
  # 智能体对话页（ADR-019）的产物 public/assistant 同样不进仓库；老镜像里没有这个目录，只打包镜像里实际存在的路径。
  docker run --rm --entrypoint sh "$image" -c 'cd /home/frappe/frappe-bench/apps && tar -cf - $(ls -d \
    pearnly_core/pearnly_core/public/pearnly-app pearnly_core/pearnly_core/public/assistant \
    pearnly_control/pearnly_control/public/icons 2>/dev/null)' \
    | tar -xf - -C "$staging" --skip-old-files
  # 原地同步（不换目录）：运行中的容器挂的是这个目录本身，换掉它容器就看不到新代码。
  rsync -a --delete "$staging/" "$live_dir/"
  rm -rf "$staging"
  chmod -R a+rX "$live_dir"
  check_tree "$live_dir" "$live_manifest.new" || { echo '同步后的源码与清单不一致，停下' >&2; exit 4; }
  write_live_override
  mv "$live_manifest.new" "$live_manifest"
  mv "$live_source.new" "$live_source"
  echo "· 已换上本次源码：$(mounted_label)，$(wc -l < "$live_manifest" | tr -d ' ') 个文件逐个核过"
}

live_sync() {
  # $1 = 源码包，$2 = DocType / 补丁 / hooks 的指纹（变了才迁移）。
  local migrate_hash=${2:-} fresh=0
  [[ -f "$live_override" ]] || fresh=1
  place_source "${1:?tarball}"
  copies_scheduler
  if (( fresh )) || ! docker inspect "${project}-${app}-web-1" --format '{{range .Mounts}}{{.Source}} {{end}}' 2>/dev/null | grep -q "$live_dir"; then
    echo "· 首次挂上实时源码：重建本产品容器"
    dc up -d --no-deps $(app_services)
  else
    echo "· 重启本产品容器（新代码生效）"
    # 先按被测树的 compose 补建新服务、重建定义变了的容器（只 restart 不会：2026-09-29 新加的
    # cowork-long-worker 没建出来，cowork-worker 还是旧命令）；没变的容器 up 不动它，再统一 restart。
    dc up -d --no-deps $(app_services) >/dev/null
    dc restart $(app_services) >/dev/null
    # 一起重启时 web 可能换了 IP，而前端 nginx 在自己启动那一刻解析 upstream：若它先起，会一直连旧 IP、
    # 整站 502（2026-09-27 测试机实测）。等其他容器都起来后再单独重启一次前端，让它解析到当前地址。
    dc restart "$app-frontend" >/dev/null 2>&1 || true
  fi
  # 前端（nginx）启动时就解析好了应用容器的地址；应用容器一起重启时可能换了内部 IP，
  # 前端还连旧地址，页面一直 502（2026-09-27 实测）。应用都起来后再单独重启一次前端。
  dc restart "$app-frontend" >/dev/null
  local stamp=$live_stamp
  if [[ -n "$migrate_hash" && "$(cat "$stamp" 2>/dev/null)" == "$migrate_hash" ]]; then
    echo "· 表结构 / 补丁 / hooks 没变：只清缓存"
    local site
    for site in $(dc exec -T "$app-web" bash -c 'cd /home/frappe/frappe-bench/sites && ls -d */site_config.json 2>/dev/null | cut -d/ -f1'); do
      dc exec -T -w /home/frappe/frappe-bench "$app-web" bench --site "$site" clear-cache >/dev/null && echo "  clear-cache $site"
    done
    for site in $(billing_sites); do
      dc exec -T -w /home/frappe/frappe-bench billing-web bench --site "$site" clear-cache >/dev/null && echo "  clear-cache $site"
    done
  else
    echo "· 表结构 / 补丁 / hooks 有变化：迁移 + 清缓存"
    require_source live
    finish_start
    local billing
    for billing in $(billing_sites); do
      if dc exec -T -w /home/frappe/frappe-bench billing-web bench --site "$billing" migrate >/dev/null \
        && dc exec -T -w /home/frappe/frappe-bench billing-web bench --site "$billing" clear-cache >/dev/null; then
        echo "· $billing migrate：ok"
      else
        echo "· $billing migrate：失败（没有登记成已迁移，下次 live 会重跑）"
        migrate_hash=
      fi
    done
    if [[ -n "$migrate_hash" ]]; then echo "$migrate_hash" > "$stamp"; else rm -f "$stamp"; fi
  fi
  wait_healthy
}

case "${1:-}" in
  live) shift; live_sync "$@" ;;
  # 起栈前：只换上本次源码并核对（testenv.sh lab-start 先跑它再 up）
  place) shift; place_source "$1" ;;
  source) show_source ;;
  live-off)
    # 摘掉实时源码，回到纯镜像（验证“镜像本身”时用）。
    rm -f "$live_override" "$live_stamp" "$live_manifest" "$live_source"
    dc up -d --no-deps $(app_services)
    require_source live-off
    finish_start
    wait_healthy
    ;;
  ai-entry)
    # 智能体入口站点（ADR-019）：建在本栈账本容器里，只接受 testai.* 站点名。
    require_source ai-entry
    dc run --rm --no-deps -T -e TESTENV_SITE="${2:-testai.pearnly.com}" \
      -e TESTENV_DB_ROOT_PASSWORD="$(grep -E '^DB_ROOT_PASSWORD=' "$env_file" | cut -d= -f2-)" \
      -e TESTENV_ADMIN_PASSWORD="${TESTENV_ADMIN_PASSWORD:-testenv-admin}" \
      billing-web /home/frappe/frappe-bench/env/bin/python /workspace/testenv/ai-entry-init.py
    ;;
  volumes)
    ensure_volumes
    docker volume ls --filter "name=${project}_" --format '{{.Name}}'
    ;;
  pull)
    image=$(grep -E '^PEARNLY_IMAGE=' "$env_file" | cut -d= -f2-)
    [[ "$image" == *@sha256:* ]] || { echo "PEARNLY_IMAGE must be a digest, got: $image"; exit 2; }
    docker pull "$image"
    docker image inspect "$image" --format 'revision={{index .Config.Labels "org.opencontainers.image.revision"}}'
    ;;
  config)
    dc config --quiet && echo 'compose config OK'
    ;;
  base)
    # 基础层只用公共镜像，用来单独验证卷、网络与健康检查。
    dc up -d --wait mariadb redis-cache redis-queue
    dc ps
    ;;
  up)
    require_source up
    # 卷可能被还原过，旧登记不能证明库已迁移：删掉，挂实时源码那步会连账本一起再迁移一次
    rm -f "$live_stamp"
    stop_other_stacks
    write_stack_files
    ensure_volumes
    copies_scheduler
    # keycloak 在 keycloak profile 里，本命令不带它（测试租户的身份用线上 Keycloak）。
    dc up -d --wait mariadb redis-cache redis-queue billing-web
    dc up -d
    # 产品容器需要站点存在才能常驻；先建/迁移站点，再等健康。
    init_sites "$app"
    finish_start
    wait_healthy
    dc ps
    ;;
  ps) dc ps -a ;;
  lab-init)
    # Cowork 线上没有租户可导入：给空白站点建本栈自己的账本、开通功能、建管理员（见 cowork-lab.py）。
    [[ "$app" == cowork ]] || { echo "lab-init is only for cowork" >&2; exit 2; }
    require_source lab-init
    site="cowork.${site_suffix}"
    db_pw=$(grep -E '^DB_ROOT_PASSWORD=' "$env_file" | cut -d= -f2-)
    admin_pw=$(grep -E '^COWORK_LAB_ADMIN_PASSWORD=' "$env_file" | cut -d= -f2-)
    [[ -n "$admin_pw" ]] || { echo "missing COWORK_LAB_ADMIN_PASSWORD in $env_file" >&2; exit 2; }
    dc run --rm --no-deps -T billing-web \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/billing-init.py
    # 租户令牌只在这里从一个容器进程传给另一个，不回显。
    out=$(dc run --rm --no-deps -T -e TESTENV_DB_ROOT_PASSWORD="$db_pw" billing-web \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/cowork-lab.py billing)
    printf '%s\n' "$out" | grep -v '^LAB_BILLING '
    lab=$(printf '%s\n' "$out" | sed -n 's/^LAB_BILLING //p' | tail -1)
    [[ -n "$lab" ]] || { echo 'billing lab init failed' >&2; exit 1; }
    dc run --rm --no-deps -T -e TESTENV_SITE="$site" -e LAB_BILLING="$lab" \
      -e LAB_ADMIN_EMAIL=labadmin@testcowork.local -e LAB_ADMIN_PASSWORD="$admin_pw" cowork-web \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/cowork-lab.py site
    dc restart billing-web cowork-web cowork-worker >/dev/null
    finish_start
    ;;
  # 导入/换镜像之后单独再跑一次收尾（升级站点库 + 清缓存）。见 finish-start.py。
  finish) require_source finish; finish_start ;;
  check)
    # 本栈的站点在自己的容器里读（每个 app 一套卷，不能跨栈看）。
    echo "== $app"
    dc run --rm --no-deps -T "$app-web" \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/check.py
    dc ps -a
    ;;
  smoke)
    # 在测试机内部按 Host 头访问前端入口，证明应用真的在应答（不经过 Mac 侧）。
    case "$app" in
      dms) entries=("dms.${site_suffix}:8183" "testdms.pearnly.com:8183") ;;
      erp) entries=("erp.${site_suffix}:8182" "testerp.pearnly.com:8182") ;;
      cowork) entries=("cowork.${site_suffix}:8181" "testcowork.pearnly.com:8181") ;;
    esac
    billing_port=$(sed -n 's/.*127\.0\.0\.1:\([0-9]*\):8000.*/\1/p' "$stack_override" 2>/dev/null)
    for entry in "${entries[@]}" "billing.internal:${billing_port:-8184}"; do
      host_name=${entry%%:*}; port=${entry##*:}
      echo "== $host_name:$port"
      for path in / /login /api/method/ping; do
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 \
          -H "Host: $host_name" "http://127.0.0.1:$port$path" || true)
        echo "   $path -> ${code:-no-response}"
        [[ "$code" == 2* || "$code" == 3* ]] || curl -s --max-time 30 -H "Host: $host_name" \
          "http://127.0.0.1:$port$path" | tail -c 120 | tr -d '\n' | sed 's/^/      /'
      done
    done
    ;;
  tunnel)
    shift
    # 传参给设备侧脚本：tunnel.sh <站点> <端口>
    bash "$(dirname "$0")/tunnel.sh" "$@"
    ;;
  logs) shift; dc logs --tail "${TESTENV_LOG_LINES:-100}" "$@" ;;
  down) dc down; rm -f "$stack_override" "$stack_env" ;;
  # 还有别的测试栈在跑吗（testenv.sh lab-stop 据此决定停不停保活进程）
  others) other_stacks ;;
  # 只算本栈的端口与规模（up 第一步就是它；单独可看会怎么分）
  stack) write_stack_files; cat "$stack_override" "$stack_env" ;;
  reset)
    dc down --remove-orphans || true
    for v in sites-billing "sites-$app"; do
      docker volume rm "${project}_${v}" 2>/dev/null || true
    done
    docker volume rm "${project}_database" "${project}_queue" 2>/dev/null || true
    echo "reset done: $project volumes removed"
    ;;
  sites)
    require_source sites
    init_sites "$app"
    ;;
  import)
    group=${2:?group}
    site=${3:?site}
    require_source "import $site"
    # 账本站点（billing.internal）住在每套栈自己的 billing-web 里，不属于任何产品。
    if [[ "$group" == "billing" ]]; then
      service=billing-web
    else
      [[ "$group" == "$app" ]] || { echo "this stack serves $app, not $group" >&2; exit 2; }
      service="$group-web"
    fi
    dc run --rm --no-deps -T \
      -e TESTENV_SITE="$site" -e TESTENV_GROUP="$group" \
      -e TESTENV_IMPORT_DIR="/workspace/import/$site" \
      -e TESTENV_DB_ROOT_PASSWORD="$(grep -E '^DB_ROOT_PASSWORD=' "$env_file" | cut -d= -f2-)" \
      "$service" \
      /home/frappe/frappe-bench/env/bin/python /workspace/testenv/import-test-tenant.py
    [[ "$group" == billing ]] || copies_scheduler   # 导入换成线上的站点配置（不带暂停），容器重启前再暂停
    # 账本站点是导入进一个**新卷**的：sites 卷上的公共配置与应用清单没人生成过，
    # 少了它们 bench 会说 redis 没在跑、计费接口直接 404。补上再继续。
    if [[ "$group" == "billing" ]]; then
      dc run --rm --no-deps -T "$service" \
        /home/frappe/frappe-bench/env/bin/python /workspace/testenv/billing-init.py
    fi
    ;;
  migrate)
    group=${2:?group}
    site=${3:?site}
    require_source "migrate $site"
    if [[ "$group" == "billing" ]]; then
      dc run --rm --no-deps -T billing-web bench --site "$site" migrate
    else
      [[ "$group" == "$app" ]] || { echo "this stack serves $app, not $group" >&2; exit 2; }
      dc run --rm --no-deps -T "$group-web" bench --site "$site" migrate
    fi
    ;;
  sh)
    shift
    dc exec "$@" bash
    ;;
  *)
    echo "usage: TESTENV_APP=<dms|erp|cowork> run.sh {live|live-off|place|source|volumes|pull|config|up|ps|logs|down|reset|sites|sh|lab-init}"; exit 2 ;;
esac
