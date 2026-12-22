"""我们自己取一台电脑的 CC 桌面版日志（NLT #9）：不用进客户网页，也不用远程上客户电脑。在那个产品的 web 容器里跑：

    docker compose ... exec <产品>-web env/bin/python /opt/pearnly/deploy-src/scripts/production/cc-logs.py <站点> list
    ... cc-logs.py <站点> start <电脑编号> [6|24|72]        # 回 {request, status} 或 {reason: offline / update_needed}
    ... cc-logs.py <站点> status <请求号>
    ... cc-logs.py <站点> fetch <请求号> <输出.zip>          # 写到容器里的文件，再 docker cp 出来

以站点管理员 Administrator 的身份跑，权限、只派给那台电脑、7 天后删、下载记审计，都和网页「设置 → 连接 → 取日志」同一份
（`pearnly_core.cc_desktop.logs`；Cowork 站点走 `pearnly_cowork.folder_intake.logs_api`）。只读客户的日志，不改任何业务数据。
"""
import json
import sys
from pathlib import Path

USAGE = "usage: cc-logs.py <site> list | start <device> [hours] | status <request> | fetch <request> <out.zip>"


def backend(installed):
    """Cowork 站点走 Cowork 的连接通道；其余（ERP 等）走共用机器通道。"""
    if "pearnly_cowork" in installed:
        from pearnly_cowork.folder_intake import logs_api

        return {"list": logs_api.computers, "start": lambda device, hours: logs_api.start(device, hours),
                "status": logs_api.status, "taken": logs_api.taken}
    from pearnly_core.cc_desktop import logs

    return {"list": logs.computers, "start": logs.start, "status": logs.status, "taken": logs.taken}


def run(calls, argv):
    if not argv:
        raise SystemExit(USAGE)
    action, rest = argv[0], argv[1:]
    if action == "list" and not rest:
        return calls["list"]()
    if action == "start" and len(rest) in (1, 2):
        return calls["start"](rest[0], int(rest[1]) if len(rest) == 2 else 24)
    if action == "status" and len(rest) == 1:
        return calls["status"](rest[0])
    if action == "fetch" and len(rest) == 2:
        content, name = calls["taken"](rest[0])
        Path(rest[1]).write_bytes(content)
        return {"file": rest[1], "name": name, "bytes": len(content)}
    raise SystemExit(USAGE)


def main():
    if len(sys.argv) < 3:
        raise SystemExit(USAGE)
    sys.path.insert(0, "/home/frappe/frappe-bench/apps/frappe")
    import bench_site

    argv = sys.argv[2:]
    if argv[0] == "fetch" and len(argv) == 3:
        argv[2] = str(Path(argv[2]).absolute())  # 起步会换目录：写到哪按执行时所在的目录算
    frappe = bench_site.start(sys.argv[1])
    frappe.set_user("Administrator")
    try:
        result = run(backend(frappe.get_installed_apps()), argv)
        frappe.db.commit()
    finally:
        frappe.destroy()
    print(json.dumps(result, ensure_ascii=False, default=str, indent=1))


if __name__ == "__main__":
    main()
