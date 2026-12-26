"""LINE 没取走的消息留 90 天（用户 12-26）：给没期限的旧箱子补期限的补丁，对真 Redis 走一遍。只写自己的键，结束时删掉。

用法（bench 容器、站点目录下）：../env/bin/python <本脚本> <站点>
"""
import json
import sys
import time
import uuid

import frappe


def line_box():
    """真 Redis：没期限的旧箱子从放进那一刻补 90 天；重跑不延长；全过期的箱子没了；待出卡名单不动。"""
    from pearnly_core.line_ui import outbox
    from pearnly_core.patches import v0_0_14_line_outbox_expiry as patch_module

    client, day = outbox._store(), 86400
    keys = {label: client.make_key(prefix + "Uret" + uuid.uuid4().hex) for label, prefix in (
        ("mixed", outbox._BOX), ("dead", outbox._BOX), ("web", outbox._BOX), ("waiting", "pearnly:line:waiting:erp:"))}
    entry = lambda age_days, until=None: json.dumps({"messages": [{"type": "text", "text": "x"}], "by": "",  # noqa: E731
                                                     "at": time.time() - age_days * day, "until": until})
    try:
        for age_days in (91, 89, 10):
            client.execute_command("RPUSH", keys["mixed"], entry(age_days))
        client.execute_command("RPUSH", keys["dead"], entry(91))
        client.execute_command("RPUSH", keys["web"], entry(1, time.time() + 6 * day))
        client.execute_command("SET", keys["waiting"], "[]")
        ttl = lambda label: client.execute_command("TTL", keys[label])  # noqa: E731
        for _again in range(2):
            patch_module.execute()
            assert client.execute_command("LLEN", keys["mixed"]) == 2
            assert abs(ttl("mixed") - 80 * day) < 60, ttl("mixed")
            assert ttl("dead") == -2 and ttl("waiting") == -1
            assert abs(ttl("web") - 6 * day) < 60
    finally:
        for key in keys.values():
            client.execute_command("DEL", key)


def main(site):
    frappe.init(site=site)
    frappe.connect()
    try:
        line_box()
        print("RESULT: PASS")
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main(sys.argv[1])
