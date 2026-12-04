# -*- coding: utf-8 -*-
"""写入撞上时本机立即重新计划（write_retry）：比对后改撞上也算（A层接手6，主会话 12-05）。"""
from __future__ import annotations

import pytest

from companion import dbf_writer, write_retry
from companion.express_operator.masters import Prepared


def _res(error, code=dbf_writer.ERR_WAITING_LOCK, ok=False):
    return dbf_writer.DbfWriteResult(ok, error_code=code, error=error)


@pytest.mark.parametrize("error", [
    "STMAS:1:MREMBAL",                                                                # 进货 / 销售：runner 冲突原样
    "the account set changed while writing (STLOC:3:MREMVAL), nothing kept",          # 收款 / 库存单：包在括号里
    "the account set changed while writing (STCRD:812:NETVAL), nothing kept",         # 作废原单那一栏被改
    "ISRUN:25:DOCNUM",                                                                # 单号计数器（原有）
    "STLOC:7:STKCOD+LOCCOD taken",                                                    # 多栏键首建（原有）
])
def test_a_compare_and_swap_conflict_is_re_planned_on_this_machine(error):
    assert write_retry.number_conflict(_res(error))


@pytest.mark.parametrize("error", [
    "row busy STMAS:1",                                                               # 行正被人锁着（Express 打开在改）
    "index busy GLJNLIT",
    "header or index busy GLJNL",
    "append lock APTRN",
    "the account set is held exclusively in Express (STMAS), nothing touched",       # 被独占
])
def test_locks_held_by_someone_still_go_back_to_the_server(error):
    assert not write_retry.number_conflict(_res(error))


def test_only_a_waiting_result_is_retried():
    assert not write_retry.number_conflict(_res("STMAS:1:MREMBAL", code=dbf_writer.ERR_UNDO_INCOMPLETE))
    assert not write_retry.number_conflict(_res("", code=None, ok=True))


def test_a_balance_changed_meanwhile_is_re_planned_until_it_writes():
    answers = [_res("STMAS:1:MREMBAL"), _res("the account set changed while writing (STLOC:1:MREMBAL), nothing kept"),
               _res("", code=None, ok=True)]
    calls, pauses = [], []

    def once():
        calls.append(1)
        return answers[len(calls) - 1]

    res, _unmarked = write_retry.quick_retry(once, "T1", sleep=pauses.append)
    assert res.ok and len(calls) == 3 and len(pauses) == 2
    assert all(write_retry.QUICK_RETRY_SECONDS[0] <= p <= write_retry.QUICK_RETRY_SECONDS[1] for p in pauses)


def test_retries_stop_at_the_limit_and_the_last_result_goes_back():
    calls = []

    def once():
        calls.append(1)
        return _res("STMAS:1:MREMBAL")

    res, _ = write_retry.quick_retry(once, "T2", sleep=lambda _s: None)
    assert not res.ok and len(calls) == write_retry.QUICK_RETRIES + 1


def test_operator_master_creation_uses_the_same_retry():
    """代录开工前建主档（express_operator.masters.prepare 回 Prepared）撞上也本机立即重新计划。"""
    answers = [Prepared(False, {}, error_code=dbf_writer.ERR_WAITING_LOCK, error="STMAS:4:MREMBAL"), Prepared(True, {"x": 1})]
    res, _ = write_retry.quick_retry(lambda: answers.pop(0), "T3", sleep=lambda _s: None)
    assert res.ok and res.payload == {"x": 1}
