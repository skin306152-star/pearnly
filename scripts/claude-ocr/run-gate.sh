#!/usr/bin/env bash
# 在甲骨文上跑 Claude 识别闸门（ADR-022，scripts/claude-ocr/gate.py）：把这个工作树的 apps 同步过去，在 gate 容器
# （python 3.14 + 生产镜像同版本依赖）里跑；真读用评测密钥直连（GATE_DIRECT_KEY_FILE，必给；12-15 起不经生产 claude-ocr 服务，
# 见 eval_guard.py），回放不带任何密钥。语料与结果都在那台的 /opt/pearnly-claude-eval（不放这台 Mac）。
# 用法：GATE_DIRECT_KEY_FILE=/opt/pearnly-claude-eval/anthropic.key bash scripts/claude-ocr/run-gate.sh invoices --set test --cap 3 [--workers 6]
#       GATE_DIRECT_KEY_FILE=<甲骨文上的密钥文件> bash scripts/claude-ocr/run-gate.sh invoices --set test --name rec --record /runs/replay --cap 40
#       GATE_DIRECT_KEY_FILE=/opt/pearnly-claude-eval/anthropic.key bash scripts/claude-ocr/run-gate.sh recon --list /corpus/recon/list.tsv --cap 3
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
oracle=(ssh -i "$HOME/.ssh/oracle_free" -o BatchMode=yes -o ConnectTimeout=15 ubuntu@213.35.126.34)
# 不走生产 claude-ocr 服务（12-15，eval_guard.py）：不是回放就必须给评测密钥文件，在同步代码、连甲骨文之前就拒绝
case " $* " in
  *" --replay "*|*" --replay="*) ;;
  *) [[ -n "${GATE_DIRECT_KEY_FILE:-}" ]] || { printf '%s\n' \
       "refused: GATE_DIRECT_KEY_FILE is not set and this is not a replay -- without it the run would read through the production claude-ocr service, which evaluations never do (12-14: 5.19 USD)." \
       "  - to replay recorded readings (no model calls): add --replay <dir>" \
       "  - to read for real: GATE_DIRECT_KEY_FILE=/opt/pearnly-claude-eval/anthropic.key bash scripts/claude-ocr/run-gate.sh $*" >&2; exit 2; } ;;
esac

# GATE_SKIP_SYNC=1：几组同时跑时只同步一次（同步会换掉正在跑的容器底下的代码）。
[[ -n "${GATE_SKIP_SYNC:-}" ]] || COPYFILE_DISABLE=1 tar -C "$root" --exclude='__pycache__' --exclude='node_modules' --exclude='public' -czf - \
    apps/pearnly_core/pearnly_core apps/pearnly_cowork/pearnly_cowork apps/pearnly_erp_portal/pearnly_erp_portal \
    scripts/claude-ocr/gate.py scripts/claude-ocr/eval_guard.py \
  | "${oracle[@]}" 'sudo rm -rf /opt/pearnly-claude-gate/src && sudo install -d -m 755 /opt/pearnly-claude-gate/src \
       && sudo tar -C /opt/pearnly-claude-gate/src -xzf -'
args=$(printf ' %q' "$@")
"${oracle[@]}" "sudo bash -s" <<REMOTE
set -euo pipefail
umask 077
env=\$(mktemp)
trap 'rm -f \$env' EXIT
if [[ "$args" == *" --replay "* || "$args" == *" --replay="* ]]; then
  # 回放不调模型：不带任何密钥与服务地址（gate.py 也会拿掉；12-14 误经 claude-ocr 服务真读 549 份）
  : > \$env
elif [[ -n "${GATE_DIRECT_KEY_FILE:-}" ]]; then
  # 专项评测用指定的密钥直连 Anthropic（同一份引擎与提示词，不经 claude-ocr 服务，不花生产那把密钥的额度）
  printf 'PEARNLY_ANTHROPIC_API_KEY=%s\n' "\$(tr -d '\n' < ${GATE_DIRECT_KEY_FILE:-/dev/null})" > \$env
else
  # 不走生产 claude-ocr 服务（12-15，eval_guard）：真读必须显式给评测密钥文件直连
  echo "refused: GATE_DIRECT_KEY_FILE is not set and this is not a replay; give the evaluation key file (/opt/pearnly-claude-eval/anthropic.key)" >&2
  exit 2
fi
install -d -m 755 /opt/pearnly-claude-eval/runs-prod && chown ubuntu /opt/pearnly-claude-eval/runs-prod
docker run --rm --network host --memory 2g --env-file \$env -e PYTHONUNBUFFERED=1 \
  -v /opt/pearnly-claude-gate/src:/src:ro -v /opt/pearnly-claude-eval/corpus:/corpus:ro \
  -v /opt/pearnly-claude-eval/runs-prod:/runs pearnly-claude-gate python /src/scripts/claude-ocr/gate.py$args
REMOTE
