# -*- coding: utf-8 -*-
"""云端 CC 停了、会话还在时，「重新连接」把它拉起来的计划任务（``cloud_link/cloud_task.py``，D-64 ③）。

守：只建一条、只在我们装的那份里建、建不成不影响别的；移除时先删它再删快捷方式；安装脚本里的名字与标记同一份。
真建真删只在 Windows 上跑；「接回旧会话触不触发」要在云端主机上看（夜间步骤 C3）。
"""
from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from companion.cloud_link import cloud_self, cloud_task

ROOT = Path(cloud_self.__file__).resolve().parents[3]


def _installed(tmp_path):
    exe = tmp_path / "Pearnly" / "CC-Cloud" / "1.12.69" / "companion.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return exe.parents[1], exe


@pytest.mark.parametrize("said, code", [("task=created\r\n", "created"), ("x\r\ntask=present\r\n", "present"),
                                        ("task=failed 0x80070005\r\n", "failed"), ("", "failed")])
def test_the_installed_copy_adds_the_task_and_reports_what_happened(tmp_path, said, code):
    base, exe = _installed(tmp_path)
    ran = []
    assert cloud_task.ensure(base, exe, run=lambda command: ran.append(command) or said) == code
    assert len(ran) == 1 and ran[0][0] == "powershell.exe"


def test_a_host_that_forbids_it_changes_nothing_else(tmp_path):
    base, exe = _installed(tmp_path)

    def refused(_command):
        raise PermissionError("blocked by policy")

    assert cloud_task.ensure(base, exe, run=refused) == cloud_task.FAILED


def test_a_copy_we_did_not_install_adds_nothing(tmp_path):
    base, _exe = _installed(tmp_path)
    ran = []
    assert cloud_task.ensure(base, tmp_path / "dev" / "companion.exe", run=ran.append) == cloud_task.NOT_INSTALLED and ran == []


def test_the_task_only_opens_our_shortcut_for_this_account_without_extra_rights(tmp_path):
    script = cloud_task.creation_script(tmp_path / "CC-Cloud")
    assert "$g.StateChange = 3" in script and "$g.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name" in script
    assert "$d.Principal.LogonType = 3; $d.Principal.RunLevel = 0" in script
    assert script.count("Actions.Create") == 1 and "$a.Arguments = [string][char]34 + $p + [char]34" in script
    assert "RegisterTaskDefinition($tn, $d, 2, $null, $null, 3)" in script   # 只新建、不覆盖已有的
    assert '"' not in script                                                  # 整段走 -Command 参数，不带双引号


def test_removing_deletes_the_task_before_the_shortcut_and_records_it(tmp_path):
    script = cloud_self.uninstall_script(7, tmp_path / "CC-Cloud")
    assert script.index("Wait-Process") < script.index("DeleteTask") < script.index("Remove-Item -LiteralPath $p")
    assert "if ($tm) { try { $tf.DeleteTask($tn, 0) }" in script              # 不带我们标记的不删
    assert "' task=' + $task" in script


def test_the_install_script_uses_the_same_name_and_mark():
    text = (ROOT / "packaging" / "cloud_install.ps1").read_text(encoding="utf-8-sig")
    assert cloud_task.FIND[0].split(" = ", 1)[1] in text and cloud_task.MARK in text
    assert text.index("            Remove-ConnectTask") < text.index("            Remove-Item -LiteralPath $linkPath -Force")


def test_the_cloud_loop_adds_the_task_in_the_background(monkeypatch):
    from companion import main
    from companion.cloud_link import cloud_side

    asked = []
    monkeypatch.setattr(cloud_task, "ensure_later", lambda: asked.append(1))
    monkeypatch.setattr(cloud_side, "check_ctl", lambda _link: monkeypatch.setattr(main, "_STOP", True))
    monkeypatch.setattr(main, "_STOP", False)
    from test_cloud_mode import _Link

    monkeypatch.setattr(cloud_side, "start", lambda stop: type("T", (), {"link": _Link(), "stop": lambda self: None})())
    main.step_cloud_loop()
    assert asked == [1]


@pytest.mark.skipif(sys.platform != "win32", reason="uses the real Task Scheduler")
def test_an_ordinary_account_can_add_and_remove_the_task_on_windows(tmp_path):
    unique = f"Pearnly CC test {uuid.uuid4().hex[:8]} ("
    base = tmp_path / "CC-Cloud"

    def run(script):
        script = script.replace("Pearnly CC (", unique).replace(
            "$p = Join-Path ([Environment]::GetFolderPath('Startup')) 'CC.lnk'", "$p = Join-Path " + cloud_self._ps(tmp_path) + " 'CC.lnk'")
        done = subprocess.run(cloud_self.helper_command(script), capture_output=True, text=True, timeout=120)
        assert not done.stderr.strip(), done.stderr
        return done.stdout.strip()

    create = cloud_task.creation_script(base)
    remove = "; ".join([*cloud_task.removal_lines(), "'left=' + $task"])
    try:
        assert run(create) == "task=no_link"
        run("$s = New-Object -ComObject WScript.Shell; $l = $s.CreateShortcut(" + cloud_self._ps(tmp_path / "CC.lnk") + "); "
            "$l.TargetPath = " + cloud_self._ps(base / "1.12.69" / "companion.exe") + "; $l.Save()")
        assert run(create) == "task=created" and run(create) == "task=present"
        look = "; ".join([*cloud_task.FIND, "$d = $tt.Definition",
                          "'' + $d.Triggers.Item(1).StateChange + ' ' + $d.Principal.RunLevel + ' ' + $d.Actions.Item(1).Arguments"])
        assert run(look) == f'3 0 "{tmp_path / "CC.lnk"}"'
    finally:
        assert run(remove) == "left=False"
