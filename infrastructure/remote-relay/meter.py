#!/usr/bin/env python3
"""远程控制的中转（iroh-relay）加计量与月度上限（ADR-030）。

一个容器里就这两样：本程序带起中转，每分钟读一次它自己报的发送字节，按月累加记进 ``/data/usage.json``。

- ``RELAY_SOFT_GB``：到了就报 ``open: false``。站点据此不再让新的连接走中转（握手照常，直连不受影响），走着中转的由手机停下说明；
- ``RELAY_HARD_GB``：到了就停掉中转，下个月自动恢复。站点那边出什么差错也不会超出云厂商的免费额度。

中转自己不验人，只在内网收：每条连接先由反向代理问 ``GET /allow``，通行证（站点用总钥匙签的，`pearnly_core/remote/rules.py`
``relay_pass``）对、没过期才放进来。总钥匙（``RELAY_TOKEN``）不发给手机和电脑。

``GET /usage``（``Authorization: Bearer <总钥匙>``）回 ``{month, sent_gb, soft_gb, hard_gb, open, running}``，另留最近 12 个月。
"""
import hashlib
import hmac
import json
import os
import pathlib
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GB = 1000 ** 3  # 云厂商按十进制 GB 计
BLIND_READS = 3  # 连着这么多次读不到计数就停掉中转：看不见用量就不让它跑
BLIND_WAIT = 600
METRICS = "http://127.0.0.1:9090/metrics"
SENT = re.compile(r"^relayserver_bytes_sent_total (\d+)", re.M)


def month_now():
    return datetime.now(timezone.utc).strftime("%Y-%m")


class Meter:
    """累加纯逻辑：中转重启后计数从 0 重来，按差值加。"""

    def __init__(self, path, soft, hard, month=month_now):
        self.path, self.soft, self.hard, self.month = pathlib.Path(path), soft * GB, hard * GB, month
        self.last = 0
        try:
            self.months = {key: int(value) for key, value in json.loads(self.path.read_text())["months"].items()}
        except FileNotFoundError:
            self.months = {}

    @property
    def sent(self):
        return self.months.get(self.month(), 0)

    def seen(self, counter):
        """中转此刻报的总数。"""
        added, self.last = counter - self.last if counter >= self.last else counter, counter
        if added:
            self.months[self.month()] = self.sent + added
            self.months = dict(sorted(self.months.items())[-12:])
            part = self.path.with_suffix(".part")
            part.write_text(json.dumps({"months": self.months}))
            part.replace(self.path)

    def restarted(self):
        self.last = 0

    def state(self, running=True):
        return {"month": self.month(), "sent_gb": round(self.sent / GB, 3), "sent_bytes": self.sent, "soft_gb": self.soft / GB, "hard_gb": self.hard / GB,
                "open": self.sent < self.soft, "running": running, "months": {key: round(value / GB, 3) for key, value in self.months.items()}}

    def may_run(self):
        return self.sent < self.hard


def pass_ok(master, value, now=time.time):
    parts = value.split(".") if isinstance(value, str) and len(value) < 200 else []
    if len(parts) != 4 or parts[0] != "p1" or not parts[1].isascii() or not parts[1].isdigit():
        return False
    made = hmac.new(master.encode(), ".".join(parts[:3]).encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(made.encode(), parts[3].encode()) and int(parts[1]) > now()


def shown_pass(headers):
    """连接带来的通行证：电脑放在 Authorization 里，浏览器放在网址的 ?token=（反向代理用 X-Forwarded-Uri 转来）。"""
    kind, _, value = (headers.get("Authorization") or "").partition(" ")
    if kind == "Bearer" and value:
        return value
    return (urllib.parse.parse_qs(urllib.parse.urlsplit(headers.get("X-Forwarded-Uri") or "").query).get("token") or [""])[0]


def config():
    return "\n".join(['http_bind_addr = "0.0.0.0:3340"', "enable_metrics = true", 'metrics_bind_addr = "127.0.0.1:9090"',
                      'access = "everyone"', ""])


def handler(token, state):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if urllib.parse.urlsplit(self.path).path == "/allow":  # 反向代理会把原来的 ?token= 一起带来
                self.send_response(200 if pass_ok(token, shown_pass(self.headers)) else 401)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            allowed = hmac.compare_digest(self.headers.get("Authorization") or "", f"Bearer {token}")
            body = json.dumps(state()).encode() if allowed and self.path == "/usage" else b"{}"
            self.send_response(200 if allowed and self.path == "/usage" else 401 if not allowed else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    return Handler


def main():
    token = os.environ["RELAY_TOKEN"]
    if len(token) < 24:
        raise SystemExit("RELAY_TOKEN 太短")
    soft, hard = float(os.environ["RELAY_SOFT_GB"]), float(os.environ["RELAY_HARD_GB"])
    if not 0 < soft < hard:
        raise SystemExit("要 0 < RELAY_SOFT_GB < RELAY_HARD_GB")
    meter = Meter("/data/usage.json", soft, hard)
    pathlib.Path("/tmp/relay.toml").write_text(config())
    box = {"relay": None}

    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", 9180), handler(token, lambda: meter.state(box["relay"] is not None))).serve_forever, daemon=True).start()
    missed, wait_until = 0, 0.0
    every = float(os.environ.get("RELAY_METER_SECONDS", "60"))
    while True:
        relay = box["relay"]
        if relay is not None and relay.poll() is not None:
            print("relay exited", relay.returncode, flush=True)
            box["relay"] = relay = None
            time.sleep(2)
        if relay is None and meter.may_run() and time.monotonic() >= wait_until:
            meter.restarted()
            box["relay"] = relay = subprocess.Popen(["/iroh-relay", "--config-path", "/tmp/relay.toml", *os.environ.get("RELAY_ARGS", "").split()])
            time.sleep(1)
        if relay is not None:
            try:
                found = SENT.search(urllib.request.urlopen(METRICS, timeout=5).read().decode())
                meter.seen(int(found.group(1)))
                missed = 0
            except (OSError, AttributeError) as error:
                missed += 1
                print("metrics not read", missed, repr(error), flush=True)
            if missed >= BLIND_READS or not meter.may_run():
                print("relay stopped:", "usage cannot be read" if missed >= BLIND_READS else "monthly limit reached", meter.state(), flush=True)
                if missed >= BLIND_READS:
                    missed, wait_until = 0, time.monotonic() + BLIND_WAIT
                relay.terminate()
                relay.wait(20)
                box["relay"] = None
        time.sleep(every)


if __name__ == "__main__":
    main()
