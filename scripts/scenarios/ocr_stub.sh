#!/usr/bin/env bash
# 本机实验栈接 / 拆假识别（见 ocr_stub.py）。on 会重起这套栈的 bench 并起识别进程与派发进程；只动给的这一套栈。
#   bash scripts/scenarios/ocr_stub.sh on|off <栈名，如 pearnly-xxx-lab> <网页端口，如 18901> [读法目录]
set -euo pipefail
act=${1:-} lab=${2:-} port=${3:-}
[[ $act =~ ^(on|off)$ && -n $lab && -n $port ]] || { sed -n 2,3p "$0"; exit 2; }
root=$(cd "$(dirname "$0")/../.." && pwd)
readings=$(cd "${4:-$root/scripts/scenarios/ocr-readings}" && pwd)
docker rm -f "$lab-ocr" >/dev/null 2>&1 || true
if [[ $act == on ]]; then
  docker run -d --name "$lab-ocr" --network "${lab}_default" --network-alias ocr --memory 128m \
    -v "$root/scripts/scenarios/ocr_stub.py:/stub.py:ro" -v "$readings:/readings:ro" \
    python:3.12-alpine python /stub.py --readings /readings --upstream http://agents:18780 >/dev/null
fi
cd "$root"
PEARNLY_REGRESSION_SRC=$root PEARNLY_FLOWS_LAB=$lab REGRESSION_LAB_PORT=$port python3 - "$act" "$root" <<'P'
import sys

sys.path.insert(0, "scripts/scenarios")
import real_run_preflight as preflight

preflight.AGENTS_URL = "http://ocr:18790"
preflight.engine(preflight.lab_module().Lab(), sys.argv[2], "fake" if sys.argv[1] == "on" else "off")
P
echo "$act 完成；看读了哪份：docker logs -f $lab-ocr"
