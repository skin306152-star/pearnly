"""取这台电脑的日志（按需请求 companion_logs，NLT #9）：按时间截、堆栈跟着上一行、密钥在本机抹掉、超限只留最近的。"""

import io
import zipfile
from datetime import datetime

import pytest

from companion import log_bundle
from companion.request_contract import MAX_BYTES, RequestFailed

NOW = datetime(2026, 12, 3, 18, 0, 0)


def _files(tmp_path):
    (tmp_path / "companion.log.1").write_text(
        "2026-12-01 09:00:00,001 [INFO] pearnly_companion :: too old\n"
        "2026-12-03 13:00:00,001 [ERROR] pearnly_companion.writer :: write failed Z:\\NLT2565 บริษัท ทดสอบ จำกัด\n"
        "Traceback (most recent call last):\n"
        "  File \"x.py\", line 1\n", encoding="utf-8")
    (tmp_path / "companion.log").write_text(
        "2026-12-03 17:59:00,001 [INFO] pearnly_companion :: paired pcc_AbCdEf123456@erp.example.test\n"
        "2026-12-03 17:59:01,001 [INFO] pearnly_companion :: Authorization: Bearer abcdefghijklmnop password=hunter2\n"
        "2026-12-03 17:59:02,001 [INFO] pearnly_companion :: key sk-ant-api03-xxxxxxxxxxxx {\"token\": \"t0ps3cret\"}\n"
        "2026-12-03 17:59:03,001 [INFO] pearnly_companion :: device_secret=dEv1ceS {\"bearer_token\": \"exp_C1_b3arer\"} x_api_key: k3yv4l\n",
        encoding="utf-8")
    (tmp_path / "activity.log").write_text("2026-12-02 08:00  old\n2026-12-03 17:00  CC started.\n", encoding="utf-8")
    (tmp_path / "other.log").write_text("2026-12-03 17:00:00 not ours\n", encoding="utf-8")


def _read(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def test_only_recent_lines_of_our_own_logs_with_their_stack_lines(tmp_path):
    _files(tmp_path)
    content, meta = log_bundle.bundle(tmp_path, 6, now=NOW)
    files = _read(content)
    assert set(files) == {"companion.log", "activity.log"}  # 别的文件不读
    text = files["companion.log"]
    assert "too old" not in text
    assert "Traceback (most recent call last):" in text and "line 1" in text  # 堆栈跟着上一行
    assert "Z:\\NLT2565" in text and "บริษัท ทดสอบ จำกัด" in text  # 路径、公司名照留
    assert files["activity.log"].strip() == "2026-12-03 17:00  CC started."
    assert meta == {"hours": 6, "files": ["companion.log", "activity.log"], "truncated": False,
                    "since": "2026-12-03 12:00", "until": "2026-12-03 18:00"}


def test_secrets_are_wiped_on_this_computer(tmp_path):
    _files(tmp_path)
    text = _read(log_bundle.bundle(tmp_path, 6, now=NOW)[0])["companion.log"]
    for secret in ("AbCdEf123456", "abcdefghijklmnop", "hunter2", "sk-ant-api03-xxxxxxxxxxxx", "t0ps3cret", "dEv1ceS",
                   "exp_C1_b3arer", "k3yv4l"):
        assert secret not in text
    assert "pcc_***@erp.example.test" in text  # 看得出连的是哪个站点


def test_every_kind_of_machine_key_is_wiped_even_without_a_name_before_it():
    """D-204：Cowork 的 exp_、只远程控制的 prc_ 原来不在列表里，光写在句子里时会原样带出去。前缀与 `channel.PREFIXES` 对着验。"""
    from companion.channel import PREFIXES
    from companion.remote_control.line import TOKEN_PREFIX

    for prefix in (*PREFIXES, TOKEN_PREFIX, "rcb_", "mrl_"):
        assert log_bundle.redact(f"code {prefix}AbCdEf0123456789@site.example refused") == f"code {prefix}***@site.example refused"
    assert log_bundle.redact("S:\\exp_2568\\TEST express_read") == "S:\\exp_2568\\TEST express_read"   # 账套路径不当密钥


def test_what_opens_a_remote_session_is_wiped():
    """D-204 同类：组件回的连接票、连接密码，交给组件的中转通行证（`remote_control.host`）。现在没有地方写它们，写了也不带出去。"""
    line = ("{'host_ticket': 'openuu://eyJhIjoxfQ', 'host_pin': 'Q7-strong-1', \"relay_auth_token\": \"r3layPass\"} pin=Q7-strong-1 "
            "ticket=t1cketValue opened openuu://eyJhIjoxfQ now")
    text = log_bundle.redact(line)
    for secret in ("eyJhIjoxfQ", "Q7-strong-1", "r3layPass", "t1cketValue"):
        assert secret not in text, text
    kept = "mapping: 5 shipping=3 pinned: yes S:\\TICKET\\DATA"
    assert log_bundle.redact(kept) == kept


def test_too_much_keeps_the_most_recent_part(tmp_path):
    lines = [f"2026-12-03 17:{i // 60:02d}:{i % 60:02d},000 [INFO] x :: line {i} " + "y" * 40 for i in range(3000)]
    (tmp_path / "companion.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    content, meta = log_bundle.bundle(tmp_path, 6, now=NOW, limit=8 * 1024)
    assert len(content) <= 8 * 1024 and meta["truncated"]
    files = _read(content)
    assert "line 2999" in files["companion.log"] and "line 0 " not in files["companion.log"]
    assert "TRUNCATED.txt" in files


def test_the_handler_checks_hours_and_notes_the_upload(tmp_path):
    _files(tmp_path)
    noted = []
    result = log_bundle.read_logs(None, {"hours": 24}, folder=tmp_path, noted=lambda key, **kw: noted.append((key, kw)))
    assert len(result.content) <= MAX_BYTES["companion_logs"] and result.meta["hours"] == 24
    assert noted == [("log_uploaded", {"hours": 24})]
    for bad in ({}, {"hours": 5}, {"hours": "24"}, None):
        with pytest.raises(RequestFailed):
            log_bundle.read_logs(None, bad, folder=tmp_path, noted=lambda *a, **k: None)


def test_the_handler_is_registered_and_the_activity_line_is_in_every_language():
    from companion import i18n, request_worker

    assert request_worker.HANDLERS["companion_logs"] is log_bundle.read_logs
    assert len(i18n._M["log_uploaded"]) == 4
    assert i18n.t("log_uploaded", "zh", hours=24) == "已上传最近 24 小时的日志。"
