"""测试环境几套产品栈同时跑（12-03 真机拼车：ERP 与 Cowork 同时挂在测试机1 上，各挂各的被测源码）。

infrastructure/testenv/run.sh：`up` 不再停别的产品的栈；账本宿主端口先起的占 8184、后起的用 8185；有别的栈在跑时本栈收小。
scripts/testenv.sh：被测源码的 compose 按产品解到 deploy/src-<产品>/，临时包名带产品名，lab-stop 还有别的栈在跑就不停保活进程。

No Docker, SSH or test PC: docker is a stand-in on PATH.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "infrastructure/testenv/run.sh"
DRIVER = ROOT / "scripts/testenv.sh"
OVERRIDE = ROOT / "infrastructure/testenv/override.yml"


class Stack(unittest.TestCase):
    def run_sh(self, app, command, projects=(), on_8184=()):
        with tempfile.TemporaryDirectory() as folder:
            root, bin_dir = Path(folder), Path(folder) / "bin"
            bin_dir.mkdir()
            (root / "env").write_text("PEARNLY_IMAGE=x\n")
            docker = bin_dir / "docker"
            docker.write_text("#!/usr/bin/env bash\n"
                              'case "$*" in\n'
                              f'  *"publish=8184"*) printf "%s\\n" {" ".join(on_8184) or "\"\""} ;;\n'
                              f'  "ps --format"*) printf "%s\\n" {" ".join(projects) or "\"\""} ;;\n'
                              "esac\n")
            docker.chmod(0o755)
            env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", TESTENV_ROOT=str(root),
                       TESTENV_APP=app)
            for key in ("TESTENV_COWORK_PROCS", "PEARNLY_MARIADB_MEM", "PEARNLY_MARIADB_BUFFER_POOL"):
                env.pop(key, None)
            result = subprocess.run(["bash", str(RUN), command], env=env, text=True, capture_output=True, timeout=30)
            files = {name: (root / name).read_text() for name in (f"stack-{app}.yml", f"stack-{app}.env")
                     if (root / name).exists()}
            return result, files

    def test_alone_keeps_8184_and_full_size(self):
        result, files = self.run_sh("erp", "stack")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("'127.0.0.1:8184:8000'", files["stack-erp.yml"])
        self.assertIn("!override", files["stack-erp.yml"])
        self.assertIn("TESTENV_COWORK_PROCS=4", files["stack-erp.env"])
        self.assertNotIn("PEARNLY_MARIADB_MEM", files["stack-erp.env"])
        self.assertIn("承接 testai", result.stdout)

    def test_second_stack_takes_8185_and_shrinks(self):
        result, files = self.run_sh("cowork", "stack", projects=["pearnly-testenv-erp"], on_8184=["pearnly-testenv-erp"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("'127.0.0.1:8185:8000'", files["stack-cowork.yml"])
        self.assertIn("TESTENV_COWORK_PROCS=2", files["stack-cowork.env"])
        self.assertIn("PEARNLY_MARIADB_MEM=1g", files["stack-cowork.env"])
        self.assertIn("pearnly-testenv-erp", result.stdout)

    def test_8184_free_again_is_taken_even_with_another_stack(self):
        result, files = self.run_sh("erp", "stack", projects=["pearnly-testenv-cowork", "pearnly-testenv-erp"])
        self.assertIn("'127.0.0.1:8184:8000'", files["stack-erp.yml"])
        self.assertIn("TESTENV_COWORK_PROCS=2", files["stack-erp.env"])

    def test_others_lists_other_product_stacks_only(self):
        result, _ = self.run_sh("erp", "others", projects=["pearnly-testenv-erp", "pearnly-testenv-cowork", "pearnly-testenv",
                                                             "something-else"])
        self.assertEqual(result.stdout.split(), ["pearnly-testenv-cowork"])
        result, _ = self.run_sh("erp", "others", projects=["pearnly-testenv-erp"])
        self.assertEqual(result.stdout.split(), [])


class Source(unittest.TestCase):
    """读源码的守卫：这几处回退了就又变回「同时只能跑一套」。"""

    def test_up_no_longer_stops_other_product_stacks(self):
        text = RUN.read_text()
        body = text[text.index("stop_other_stacks() {"):text.index("write_stack_files() {")]
        self.assertNotIn("pearnly-testenv-*", body)
        self.assertIn("pearnly-testenv)", body)

    def test_each_product_reads_its_own_compose_and_stack_files(self):
        text = RUN.read_text()
        self.assertIn('deploy/src-${TESTENV_APP:-dms}/infrastructure/production/compose.yml', text)
        self.assertIn('files+=(-f "$stack_override")', text)
        self.assertIn('envs+=(--env-file "$stack_env")', text)

    def test_driver_keeps_products_apart(self):
        text = DRIVER.read_text()
        self.assertIn('local archive=pearnly-testenv-deploy-$target_app.tgz', text)
        self.assertIn('"$remote_deploy/src-$target_app"', text)
        self.assertIn("pearnly-testenv-live-$target_app.tgz", text)
        stop = text[text.index("lab_stop() {"):text.index("lab_apps() {")]
        self.assertIn('" others ', stop)
        self.assertLess(stop.index('" others '), stop.index("keepalive stop"))
        self.assertNotIn('sync\n', text[text.index("live() {"):text.index("lab_refresh() {")])

    def test_second_stack_waits_for_free_memory_on_the_test_pc(self):
        text = DRIVER.read_text()
        guard = text[text.index("second_stack_guard() {"):text.index("lab_start() {")]
        self.assertIn("FreePhysicalMemory", guard)
        self.assertIn("PEARNLY_TESTENV_MIN_FREE_MB:-2048", guard)
        self.assertIn('[[ -n "$others" ]] || return 0', guard, "a lone stack never waits on memory")
        self.assertIn('sync "$app"; second_stack_guard "$app"; write_env; bash_remote_migrating "$app" up', text)

    def test_write_env_keeps_keys_it_does_not_manage(self):
        """12-03：起 ERP 栈重写了测试机的 env，把手工追加的 Claude 识别变量冲掉，两套栈识别都成了「繁忙」。"""
        text = DRIVER.read_text()
        body = text[text.index("write_env() {"):text.index("urls() {")]
        self.assertIn("wsl cat /opt/pearnly-testenv/env", body)
        self.assertIn('grep -vE "^($managed)="', body)
        self.assertLess(body.index('cat "$state"'), body.index("wsl cat /opt/pearnly-testenv/env"))

    def test_cowork_worker_count_follows_the_stack(self):
        text = OVERRIDE.read_text()
        self.assertEqual(text.count("'${TESTENV_COWORK_PROCS:-4}'"), 2)

    def test_scripts_parse(self):
        for script in (RUN, DRIVER):
            self.assertEqual(subprocess.run(["bash", "-n", str(script)]).returncode, 0, script)


if __name__ == "__main__":
    unittest.main()
