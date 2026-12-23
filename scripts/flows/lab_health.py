"""跑流程时看实验室本身还好不好：bench 容器里有没有进程因内存不够被系统杀掉、三个网页进程还在不在、常驻 Python 有几个。

12-24：一趟 `--changed` 跑到一半，常驻 Python 堆到 19 个、把 bench 的 3G 占满，三个网页进程全被杀；之后 80 多格都连不上网页，
却一格一格记成「不通过」，又白跑了两个多小时。环境坏了的格不是产品不通过：标出来、停下这一趟。
"""
from __future__ import annotations

import threading
import time

WEB_PORTS = (8000, 8001, 8002)  # 容器里的三个网页进程（infrastructure/compose/regression-lab.yml 的 bench command）
START_SECONDS = 120             # 开跑前等网页进程都起来的上限（刚重启过时三个口有先后）
# 看容器自己的记录，不从本机请求网页：Docker 转发的口在网页进程没了之后照样接连接，网页忙时又会答得慢，两样都会看错。
# `[l]ab_worker`：不把这条命令自己数进去
PROBE = ("echo oom_kill $(sed -n 's/^oom_kill //p' /sys/fs/cgroup/memory.events 2>/dev/null); "
         "echo workers $(grep -l '[l]ab_worker\\.py' /proc/[0-9]*/cmdline 2>/dev/null | wc -l); "
         "cat /proc/net/tcp /proc/net/tcp6 2>/dev/null")


def parse(text):
    """``PROBE`` 的输出 → {oom_kill: 次数或 None（读不到）, workers: 几个常驻 Python, ports: 在听的网页口}。"""
    found = {"oom_kill": None, "workers": 0, "ports": []}
    for line in text.splitlines():
        words = line.split()
        if len(words) == 2 and words[0] in ("oom_kill", "workers") and words[1].isdigit():
            found[words[0]] = int(words[1])
        elif len(words) > 3 and words[3] == "0A" and ":" in words[1]:  # 0A = LISTEN
            port = int(words[1].rsplit(":", 1)[1], 16)
            if port in WEB_PORTS and port not in found["ports"]:
                found["ports"].append(port)
    found["ports"].sort()
    return found


def broken(before, now):
    """和开跑时比，环境坏了就回一句原因，好的回空。``now`` 为 None = 容器连不上。"""
    if now is None:
        return "bench 容器连不上"
    reasons = []
    killed = (now["oom_kill"] or 0) - (before["oom_kill"] or 0)
    if killed > 0:
        reasons.append(f"bench 内存不够，系统杀了 {killed} 个进程（常驻 Python {now['workers']} 个）")
    gone = [port for port in before["ports"] if port not in now["ports"]]
    if gone:
        reasons.append(f"网页进程没了：{', '.join(map(str, gone))}")
    return "；".join(reasons)


class Watch:
    """一趟流程看一次开头、每格结束再看一次；坏过就一直算坏（并行的几路看到的是同一个结论）。``read`` 回 :func:`parse` 的结果或 None。"""

    def __init__(self, read):
        self.read, self.before, self.reason, self._lock = read, None, "", threading.Lock()

    def start(self, seconds=START_SECONDS):
        """开跑前三个网页进程都要在；等不到就不跑（跑了也是一片假的不通过）。"""
        end = time.monotonic() + seconds
        while True:
            self.before = self.read()
            if self.before and len(self.before["ports"]) == len(WEB_PORTS):
                return
            if time.monotonic() >= end:
                raise SystemExit(f"实验室网页进程没起齐（在听的口：{(self.before or {}).get('ports', '容器连不上')}），先重启 bench 容器再跑")
            time.sleep(2)

    def check(self):
        with self._lock:
            if not self.reason:
                self.reason = broken(self.before, self.read())
            return self.reason


def invalid(result, reason):
    """这一格标成「环境坏了、结果无效」。``ok`` 仍为假：不算通过、不放行部署，环境修好后 `--rerun-failed` 会补跑它。"""
    said = f"环境坏了，结果无效：{reason}"
    return {**result, "ok": False, "invalid": True, "error": f"{said}；{result['error']}" if result.get("error") else said}


def verdict(ok, results):
    """结束那一行开头的结论。"""
    if ok:
        return "流程用例：通过 "
    return "流程用例：环境坏了、结果无效 " if any(r.get("invalid") for r in results) else "流程用例：不通过 "


def count(results):
    """汇总里的一段：有几格结果无效（没有就是空）。"""
    bad = sum(1 for r in results if r.get("invalid"))
    return f"; {bad} invalid (lab broke)" if bad else ""
