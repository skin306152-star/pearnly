#!/usr/bin/env bash
# 让本机 Docker 虚拟机（colima）放掉不再用的文件：只清它的目录与 inode 缓存，不重启、不停容器，别的窗口照常跑。
#
# 虚拟机共享整个家目录，容器扫过的源码副本它会一直开着（一份工作树几千个），只增不减。2026-12-31 21:11 占到 14.5 万个，
# 系统的 vnode 表（kern.maxvnodes 263168，不是 kern.maxfiles）用光，图形会话崩溃，所有窗口一起断。
#
# 用法：scripts/docker-vm-release.sh [colima 名，默认 pearnly]。实验栈停掉、候选检查跑完后调用；不是 colima 的机器（GitHub、
# 测试机）什么都不做。清不成只提示，不影响调用方的结果。
set -uo pipefail
profile=${1:-${MACLAB_COLIMA_PROFILE:-pearnly}}
command -v colima >/dev/null 2>&1 || exit 0
colima status -p "$profile" >/dev/null 2>&1 || exit 0
if colima ssh -p "$profile" -- sudo -n sh -c 'echo 2 > /proc/sys/vm/drop_caches' >/dev/null 2>&1 </dev/null; then
  echo "· colima $profile 已放掉不用的文件（本机打开文件 $(sysctl -n kern.num_files 2>/dev/null || echo '?')）"
else
  echo "· colima $profile 的文件缓存没清成，稍后可再跑 scripts/docker-vm-release.sh" >&2
fi
exit 0
