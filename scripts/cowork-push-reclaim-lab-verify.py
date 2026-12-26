"""Cowork 推送账本：CC 被结束后写者锁的回收（ADR-021 11-02 修订第 59–61 条），在本机回归实验室的真实站点事务里验。

用产品自己的函数造数据（`scripts/flows/cowork_operator_lib.py`：一条合成 Express 连接、一家公司、识别单据、准备 → 激活）与实验室的
合成写入端（`native.trusted_adapter_context`，带电脑编号），不连 Express、不发 LINE、不调模型。每个场景跑完按连接清掉数据
（`cleanup`），站点回到跑之前的样子。

    PEARNLY_FLOWS_LAB=<实验室项目> python3 scripts/cowork-push-reclaim-lab-verify.py [--site cowork-new.regression.localhost]

场景：
1. 丢在电脑手里、还领取中的单只重发给原来那台、写者锁一直归它（同账套下一张等着），丢了的那次领单的回执不再算数，重发后的回执记成功、放锁；
2. 过期转成结果不明的放开写者锁（用户 12-26），重发给原电脑时重新取，满 3 次不再重发、留给人核对；
3. 电脑还在：续租约连同写者锁，续过的租约到期前回收不动它；电脑自己说丢了（重发次数满）时不等到期就转人工 + 结果不明，迟到的
   回执照收；
4. 结果不明的不挡后面的单（用户 12-26）：别的电脑照常领走下一张；这时原电脑回来，不明的那张等它写完，写完重发、记成功；迟到回执与人核对都不动
   别人正写着的锁；升级补丁放开以前留下的锁。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "flows"))

from cowork_operator_lib import BASE, CLEANUP  # noqa: E402
from run import Lab  # noqa: E402

COMMON = CLEANUP + BASE + r'''
from pearnly_cowork.push.native import service as native
now = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
pc_a = native.trusted_adapter_context(conn["name"], "synthetic-writer", device="PC-A")
pc_b = native.trusted_adapter_context(conn["name"], "synthetic-writer", device="PC-B")
def locks(record):  # 账本表不许通用读取（`push.native.documents`）：直接读库
    return frappe.db.sql("SELECT holder_fence, lease_expires_at FROM `tabCowork Push Writer Lock` WHERE holder=%s",
                         (record,), as_dict=True)
def state(record):
    return frappe.db.get_value("Cowork Push Record", record, ["status", "result_unknown", "fence", "reason"], as_dict=True)
def refused(call):
    try:
        call()
    except frappe.ValidationError as error:
        frappe.db.rollback()
        return type(error).__name__
    return ""
out = {}
'''

SCENARIOS = {
    "lost_goes_back_only_to_its_own_computer": r'''
a = prepared(recognized("RECLAIM-A1"))
b = prepared(recognized("RECLAIM-B1"))
first = native.lease(a, context=context_of(a), adapter=pc_a, now=now); frappe.db.commit()
out["b_waits"] = native.lease(b, context=context_of(b), adapter=pc_a, now=now)["reason"]
out["other_computer"] = refused(lambda: native.lease(a, context=context_of(a), adapter=pc_b, now=now, redeliver=True))
again = native.lease(a, context=context_of(a), adapter=pc_a, now=now, redeliver=True); frappe.db.commit()
out["again"] = {"leased": again["leased"], "fence": again["fence"], "first_fence": first["fence"]}
out["locks"] = [row.holder_fence for row in locks(a)]
out["old_attempt"] = frappe.db.get_value("Cowork Push Attempt", {"push_record": a, "fence": first["fence"]}, "status")
out["b_still_waits"] = native.lease(b, context=context_of(b), adapter=pc_a, now=now)["reason"]
out["old_receipt"] = refused(lambda: native.ack(a, context=context_of(a), adapter=pc_a, fence=first["fence"],
                                                attempt_token=first["attempt_token"], success=True, express_docnum="OLD"))
done = native.ack(a, context=context_of(a), adapter=pc_a, fence=again["fence"], attempt_token=again["attempt_token"],
                  success=True, express_docnum="RR-ONCE"); frappe.db.commit()
out["done"] = [done["status"], done["external_docnum"], len(locks(a))]
out["b_after"] = native.lease(b, context=context_of(b), adapter=pc_a, now=now)["leased"]; frappe.db.commit()
''',
    "unknown_goes_back_until_the_limit": r'''
a = prepared(recognized("RECLAIM-A2"))
claim = native.lease(a, context=context_of(a), adapter=pc_a, now=now); frappe.db.commit()
rounds = []
for number in range(1, native.MAX_REDELIVERIES + 1):
    later = now + timedelta(seconds=121 * number)
    native.recover_expired(a, context=context_of(a), adapter=pc_a, now=later); frappe.db.commit()
    row = state(a)
    rounds.append([row.status, row.result_unknown, len(locks(a))])
    if number == native.MAX_REDELIVERIES:
        break
    again = native.lease(a, context=context_of(a), adapter=pc_a, now=later, redeliver=True); frappe.db.commit()
    rounds.append(["redelivered", again["leased"], state(a).result_unknown])
out["rounds"] = rounds
out["locks_kept"] = len(locks(a))
out["after_limit"] = refused(lambda: native.lease(a, context=context_of(a), adapter=pc_a, now=now, redeliver=True))
native.resolve_unknown(a, context=context_of(a), entered=False); frappe.db.commit()
out["resolved"] = [state(a).status, state(a).reason, len(locks(a))]
''',
    "a_present_computer_keeps_its_lease": r'''
a = prepared(recognized("RECLAIM-A3"))
claim = native.lease(a, context=context_of(a), adapter=pc_a, now=now); frappe.db.commit()
later = now + timedelta(seconds=300)
native.extend(a, context=context_of(a), adapter=pc_a, now=later); frappe.db.commit()
expiry = frappe.db.get_value("Cowork Push Record", a, "lease_expires_at")
out["extended"] = [str(expiry), str((later + timedelta(seconds=120)).replace(tzinfo=None))]
out["locks_follow"] = sorted({str(row.lease_expires_at) for row in locks(a)})
out["early_recover"] = native.recover_expired(a, context=context_of(a), adapter=pc_a, now=later + timedelta(seconds=60))["status"]
frappe.db.commit()
lost = native.recover_expired(a, context=context_of(a), adapter=pc_a, now=later, lost=True); frappe.db.commit()
out["lost"] = [lost["status"], lost["result_unknown"], len(locks(a))]
late = native.ack(a, context=context_of(a), adapter=pc_a, fence=claim["fence"], attempt_token=claim["attempt_token"],
                  success=True, express_docnum="LATE"); frappe.db.commit()
out["late"] = [late["status"], len(locks(a))]
''',
    "an_unknown_write_does_not_hold_up_the_next_one": r'''
from pearnly_cowork.patches import v0_0_36_unknown_releases_writer_lock as patch
a, b, c = (prepared(recognized("RECLAIM-" + n)) for n in ("A4", "B4", "C4"))
def lose(record, pc, at):
    claim = native.lease(record, context=context_of(record), adapter=pc, now=at)
    native.recover_expired(record, context=context_of(record), adapter=pc, now=at + timedelta(seconds=121)); frappe.db.commit()
    return claim
first = lose(a, pc_a, now)
at = now + timedelta(seconds=130)
writing = native.lease(b, context=context_of(b), adapter=pc_b, now=at); frappe.db.commit()
out["b"] = [state(a).status, state(a).result_unknown, writing["leased"], len(locks(b)) > 0]
back = native.lease(a, context=context_of(a), adapter=pc_a, now=at, redeliver=True); frappe.db.commit()
out["a_waits"] = [back["leased"], back["reason"], state(a).status, state(a).result_unknown]
native.ack(b, context=context_of(b), adapter=pc_b, fence=writing["fence"], attempt_token=writing["attempt_token"], success=True, express_docnum="RR-B")
frappe.db.commit()
again = native.lease(a, context=context_of(a), adapter=pc_a, now=at, redeliver=True); frappe.db.commit()
out["c_waits"] = native.lease(c, context=context_of(c), adapter=pc_b, now=at)["reason"]
done = native.ack(a, context=context_of(a), adapter=pc_a, fence=again["fence"], attempt_token=again["attempt_token"], success=True, express_docnum="RR-A")
frappe.db.commit()
out["a"] = [again["leased"], done["status"], done["external_docnum"], len(locks(a))]
out["attempts"] = frappe.db.count("Cowork Push Attempt", {"push_record": a})
# 别人正写着时：不明的那张迟到回执、人来核对，都不动人家的锁
held = {}
for how, name in (("receipt", "D4"), ("person", "E4")):
    lost = prepared(recognized("RECLAIM-" + name)); claim = lose(lost, pc_a, at)
    other = prepared(recognized("RECLAIM-X" + name)); busy = native.lease(other, context=context_of(other), adapter=pc_b, now=at); frappe.db.commit()
    before = [row.holder_fence for row in locks(other)]
    if how == "receipt":
        native.ack(lost, context=context_of(lost), adapter=pc_a, fence=claim["fence"], attempt_token=claim["attempt_token"], success=True, express_docnum="RR-D")
    else:
        native.resolve_unknown(lost, context=context_of(lost), entered=False)
    frappe.db.commit()
    held[how] = [busy["leased"], state(lost).status, state(lost).result_unknown, before == [row.holder_fence for row in locks(other)] and len(before) > 0]
    native.ack(other, context=context_of(other), adapter=pc_b, fence=busy["fence"], attempt_token=busy["attempt_token"], success=True, express_docnum="RR-X")
    frappe.db.commit()
out["held"] = held
# 升级前留下的：结果不明的还占着锁
f = prepared(recognized("RECLAIM-F4")); lose(f, pc_a, at)
frappe.db.sql("UPDATE `tabCowork Push Writer Lock` SET holder=%s, holder_fence=1 WHERE account_key='flowop'", (f,)); frappe.db.commit()
out["old"] = [native.lease(c, context=context_of(c), adapter=pc_b, now=at)["reason"], len(locks(f)) > 0]
patch.execute(); frappe.db.commit()
out["upgraded"] = [len(locks(f)), state(f).result_unknown, native.lease(c, context=context_of(c), adapter=pc_b, now=at)["leased"]]; frappe.db.commit()
''',
}

EXPECT = {
    "lost_goes_back_only_to_its_own_computer": lambda o: (
        o["b_waits"] == "waiting_lock" and o["other_computer"] == "LeaseUnavailable"
        and o["again"]["leased"] and o["again"]["fence"] == o["again"]["first_fence"] + 1
        and o["locks"] == [o["again"]["fence"]] * len(o["locks"]) and o["locks"]
        and o["old_attempt"] == "unknown" and o["b_still_waits"] == "waiting_lock" and o["old_receipt"]
        and o["done"] == ["success", "RR-ONCE", 0] and o["b_after"] is True),
    "unknown_goes_back_until_the_limit": lambda o: (
        o["rounds"] == [["manual", 1, 0], ["redelivered", True, 0]] * 2 + [["manual", 1, 0]]
        and o["locks_kept"] == 0 and o["after_limit"] == "LeaseUnavailable"
        and o["resolved"] == ["manual", "confirmed_not_entered", 0]),
    "a_present_computer_keeps_its_lease": lambda o: (
        o["extended"][0] == o["extended"][1] and o["locks_follow"] == [o["extended"][0]]
        and o["early_recover"] == "leased" and o["lost"] == ["manual", True, 0]
        and o["late"] == ["success", 0]),
    "an_unknown_write_does_not_hold_up_the_next_one": lambda o: (
        o["b"] == ["manual", 1, True, True] and o["a_waits"] == [False, "waiting_lock", "manual", 1] and o["c_waits"] == "waiting_lock"
        and o["a"] == [True, "success", "RR-A", 0] and o["attempts"] == 2
        and o["held"] == {"receipt": [True, "success", 0, True], "person": [True, "manual", 0, True]}
        and o["old"] == ["waiting_lock", True] and o["upgraded"] == [0, 1, True]),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", default="cowork-new.regression.localhost")
    site = parser.parse_args().site
    lab, failed = Lab(), 0
    for name, body in SCENARIOS.items():
        seen = lab.python(site, COMMON + body + '\nout["cleanup"] = cleanup()\nprint(json.dumps(out, default=str))')
        ok = bool(EXPECT[name](seen))
        failed += not ok
        print(("ok   " if ok else "FAIL ") + name + "  " + json.dumps(seen, ensure_ascii=False, default=str))
    left = lab.python(site, CLEANUP + 'print(json.dumps(leftovers()))')
    print("leftovers", json.dumps(left))
    return 1 if failed or any(left.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
