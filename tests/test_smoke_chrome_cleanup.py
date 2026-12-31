"""冒烟开的本机无头 Chrome 一律收干净（主会话 10-26：本机留下 9 个跑了 1 天半的孤儿 Chrome、102 个临时 profile）。

用一个假 Chrome（记下自己的 pid、一直睡）代替真的跑 ``scripts/smoke/drive.mjs``：
- 驱动超时：run_driver 整组收掉，假 Chrome 不在、临时 profile 删掉；
- 驱动中途被 SIGTERM 打断：它自己关掉 Chrome、删 profile；
- 启动时的清理只认运行标记（profile / 工作目录里记的进程号）：那次运行已经结束的才结掉它的 Chrome、删它的目录，还在跑的、没有标记的
  一律不碰（主会话 10-26：别按进程名或父进程缺失猜）。
没有 node 时跳过。
"""
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chrome_reaper", ROOT / "scripts/smoke/chrome_reaper.py")
reaper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reaper)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # 已经结束、等着被收的僵尸不算活着
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith("Z")
    except OSError:
        return True


def wait_for(path: Path, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        if path.exists() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.05)
    raise AssertionError(f"{path} never appeared")


@unittest.skipUnless(shutil.which("node"), "needs node")
class SmokeChromeCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pidfile = self.tmp / "chrome.pid"
        fake = self.tmp / "fake-chrome"
        fake.write_text(textwrap.dedent(f"""\
            #!{sys.executable}
            import os, time
            open({str(self.pidfile)!r}, "w").write(str(os.getpid()))
            time.sleep(120)
            """))
        fake.chmod(0o755)
        self.env = {**os.environ, "SMOKE_CHROME": str(fake), "TMPDIR": str(self.tmp)}
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def profiles(self):
        return sorted(path.name for path in self.tmp.glob("smoke-*"))

    def test_a_driver_that_times_out_leaves_no_chrome_and_no_profile(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            reaper.run_driver(["node", str(ROOT / "scripts/smoke/drive.mjs"), '{"url": "about:blank"}'], timeout=2, env=self.env)
        pid = wait_for(self.pidfile)
        time.sleep(0.5)
        self.assertFalse(alive(pid), "fake Chrome still running after the driver timed out")
        self.assertEqual(self.profiles(), [])

    def test_a_driver_interrupted_midway_closes_chrome_and_removes_its_profile(self):
        proc = subprocess.Popen(["node", str(ROOT / "scripts/smoke/drive.mjs"), '{"url": "about:blank"}'], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        pid = wait_for(self.pidfile)
        self.assertEqual(len(self.profiles()), 1)
        proc.send_signal(signal.SIGTERM)   # 只打断驱动本身，看它自己收不收
        proc.wait(10)
        time.sleep(0.5)
        self.assertFalse(alive(pid), "fake Chrome left running after the driver was interrupted")
        self.assertEqual(self.profiles(), [])

    def _gone_pid(self):
        """一个已经结束的进程号：当作以前那次冒烟（已经退出）的运行标记。"""
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        return proc.pid

    def _chrome(self, profile, *flags):
        """假 Chrome（命令行带 --headless 与这个 profile），外壳退出后父进程不是驱动。回它的进程号。"""
        pidfile = self.tmp / f"{profile.name}-{len(flags)}.pid"
        subprocess.run(["sh", "-c", f"{sys.executable} -c 'import time; time.sleep(120)' --headless=new {' '.join(flags)} "
                                    f"--user-data-dir={profile} & echo $! > {pidfile}"], check=True)
        pid = wait_for(pidfile)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        return pid

    def test_the_startup_sweep_takes_only_chrome_and_directories_of_runs_that_have_ended(self):
        """主会话 10-26：只认运行标记——profile 里记的那次运行已经结束的，主进程与 GPU 子进程都结掉、目录删掉；那次运行还在跑的
        （别的窗口、跑超过 1 小时的冒烟）、没有标记的，一律不碰；不按进程名或父进程缺失猜。"""
        ended, running, unmarked = self.tmp / "smoke-ended", self.tmp / "smoke-running", self.tmp / "smoke-unmarked"
        for path in (ended, running, unmarked):
            path.mkdir()
        (ended / reaper.OWNER_FILE).write_text(str(self._gone_pid()))
        reaper.claim(running)   # 还在跑：标记是本进程
        dead_root, dead_gpu = self._chrome(ended), self._chrome(ended, "--type=gpu-process")
        live_root, live_gpu = self._chrome(running), self._chrome(running, "--type=gpu-process")
        stranger = self._chrome(unmarked)
        workdir_ended, workdir_running = self.tmp / "scan-selftest-ended", self.tmp / "smoke-work-running"
        workdir_ended.mkdir(), workdir_running.mkdir()
        (workdir_ended / reaper.OWNER_FILE).write_text(str(self._gone_pid()))
        reaper.claim(workdir_running)
        time.sleep(0.3)
        swept = reaper.reap_orphans(self.tmp)
        time.sleep(0.3)
        self.assertEqual(sorted(swept["killed"]), sorted([dead_root, dead_gpu]))
        self.assertFalse(alive(dead_root) or alive(dead_gpu))
        self.assertTrue(alive(live_root) and alive(live_gpu) and alive(stranger))
        self.assertEqual(sorted(swept["removed"]), ["scan-selftest-ended", "smoke-ended"])
        self.assertTrue(running.exists() and unmarked.exists() and workdir_running.exists())

    #: 起 Chrome 的全部驱动 → 它的临时 profile 前缀
    DRIVERS = {"scripts/smoke/drive.mjs": "smoke-", "scripts/smoke/inventory.mjs": "smoke-",
               "scripts/perf/pages.mjs": "perf-", "scripts/regression/ui_steps.mjs": "steps-"}
    JOB = '{"url": "about:blank", "base": "http://127.0.0.1:9", "start": "/", "pages": [], "steps": []}'

    def _left(self, prefix):
        return [path.name for path in self.tmp.glob(prefix + "*")]

    def _wait_gone(self, pid, prefix, seconds=6.0):
        end = time.time() + seconds
        while time.time() < end and (alive(pid) or self._left(prefix)):
            time.sleep(0.1)

    def test_every_driver_closes_chrome_when_it_is_interrupted_or_its_parent_is_killed(self):
        """2026-12-31：本机清出 10 组跑了三天的孤儿 Chrome，都是流程步骤驱动留下的——它没有信号收尾，又在自己的进程组里，
        起它的程序被杀时收不到信号。两种打断都要收：驱动自己收到 SIGTERM；起它的程序被 SIGKILL（不转发任何信号）。"""
        for script, prefix in self.DRIVERS.items():
            for how in ("sigterm", "parent-killed"):
                with self.subTest(script=script, how=how):
                    self.pidfile.unlink(missing_ok=True)
                    cmd = ["node", str(ROOT / script), self.JOB]
                    if how == "parent-killed":
                        cmd = [sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:], start_new_session=True)", *cmd]
                    proc = subprocess.Popen(cmd, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            start_new_session=True)
                    pid = wait_for(self.pidfile)
                    self.addCleanup(lambda pid=pid: alive(pid) and os.kill(pid, signal.SIGKILL))
                    self.assertEqual(len(self._left(prefix)), 1)
                    time.sleep(0.3)
                    proc.send_signal(signal.SIGTERM if how == "sigterm" else signal.SIGKILL)
                    proc.wait(10)
                    self._wait_gone(pid, prefix)
                    self.assertFalse(alive(pid), "fake Chrome left running")
                    self.assertEqual(self._left(prefix), [])

    def test_every_script_that_spawns_chrome_uses_the_shared_cleanup(self):
        """新加的驱动直接 spawn Chrome 又不接共用收尾，就会再留孤儿：全仓按写法找，逐个要有 closeWithDriver 或 dieWithParent。"""
        spawning = [path for path in (ROOT / "scripts").rglob("*.mjs")
                    if "node_modules" not in path.parts and "spawn(chrome" in path.read_text(encoding="utf-8")
                    and path.name != "devtools.mjs"]
        self.assertGreaterEqual(len(spawning), 5)
        for path in spawning:
            text = path.read_text(encoding="utf-8")
            self.assertTrue("closeWithDriver(chrome, profile)" in text or "dieWithParent(" in text, str(path.relative_to(ROOT)))

    def test_the_driver_marks_its_profile_with_its_own_pid(self):
        proc = subprocess.Popen(["node", str(ROOT / "scripts/smoke/drive.mjs"), '{"url": "about:blank"}'], env=self.env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            wait_for(self.pidfile)
            (profile,) = self.tmp.glob("smoke-*")
            self.assertEqual(int((profile / reaper.OWNER_FILE).read_text()), proc.pid)
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(10)

if __name__ == "__main__":
    unittest.main()
