#!/usr/bin/env bash
# 生产机上只留最近几版产品镜像（在生产机上跑；deploy-run.sh 回读通过之后调用）。每次部署拉一份，以前从不删（12-24：97 份、可收 6 GB）。
# 用法：prune-old-images.sh [一定要留的镜像 …]
# 留：按生成时间最近 KEEP 份；任何容器（含停着的）在用的；active-image*.json 里记着的（开户用它）；参数点名的（部署前在跑的那版，退回用）。
# 只看本产品的镜像仓库，别的镜像（数据库、Redis、Keycloak）不碰；不带 --force，Docker 自己也会拒绝删在用的。
# 删掉的仍可从 GHCR 重新拉。退出码：0 都收了，1 有没删成的。
set -uo pipefail
REPO=${PEARNLY_IMAGE_REPO:-ghcr.io/skin306152-star/pearnly/frappe}
ROOT=${PEARNLY_DEPLOY_ROOT:-/opt/pearnly/deploy}
KEEP=${PEARNLY_KEEP_IMAGES:-10}

ids=$(docker image ls --no-trunc -q "$REPO" | sort -u) || exit 1
[[ -n "$ids" ]] || { echo "  no $REPO images"; exit 0; }
# shellcheck disable=SC2086  # 每个编号一个参数
newest=$(docker image inspect -f '{{.Created}} {{.Id}}' $ids | sort -r | awk -v keep="$KEEP" 'NR <= keep {print $2}') || exit 1
records=
for record in "$ROOT"/active-image*.json; do
  [[ -e "$record" ]] || continue
  records+=$(cat "$record")$'\n' || { echo "  cannot read $record; nothing was removed" >&2; exit 1; }
done
named=$(grep -oE "$REPO@sha256:[0-9a-f]{64}" <<< "$records"; [[ $# -eq 0 ]] || printf '%s\n' "$@")
used=$(docker ps -aq | xargs -r docker inspect -f '{{.Image}}') || exit 1
kept=$newest$'\n'$used
# 点名要留的在这台机器上却读不出编号：不能当成「没有这份」，漏留了它就会被删（退回要用的可能就是它）
here=$(docker image ls --digests --format '{{.Repository}}@{{.Digest}}' "$REPO") || exit 1
for image in $named; do
  if id=$(docker image inspect -f '{{.Id}}' "$image" 2>/dev/null) && [[ -n "$id" ]]; then kept+=$'\n'$id
  elif grep -qxF "$image" <<< "$here"; then echo "  cannot read $image; nothing was removed" >&2; exit 1; fi
done

removed=0 failed=0
for id in $ids; do
  grep -qxF "$id" <<< "$kept" && continue
  # 只有摘要、没有标签的镜像，按「仓库@摘要」删；同一份挂着几个名字就逐个删
  # shellcheck disable=SC2046
  if docker image rm $(docker image inspect -f '{{range .RepoTags}}{{println .}}{{end}}{{range .RepoDigests}}{{println .}}{{end}}' "$id") >/dev/null 2>&1; then
    removed=$((removed + 1))
  else
    failed=$((failed + 1))
  fi
done
echo "  product images: removed $removed, failed $failed, $(docker image ls --no-trunc -q "$REPO" | sort -u | wc -l | tr -d ' ') left"
[[ $failed -eq 0 ]]
